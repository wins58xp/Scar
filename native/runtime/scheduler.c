// ---------------------------------------------------------------------------
// Lightweight tasks (SCAR_TASKS=light): many tasks on few threads.
//
// It is the default mode since 0.2.0. With SCAR_TASKS=threads none of this
// runs: each spawn is a system thread, as before. With lightweight tasks, each task (and main) is a
// fiber with its own stack, and one thread per core (a "worker") keeps
// running them. A task that waits (a channel, a join, a sleep) goes to sleep on
// a ScarCond (cond.c): its worker takes another one instead of sleeping itself.
//
// The design came from the prototype (bench/tasks/prototypes/planificador.c,
// measured): our own context switch in assembly (ucontext is 15 times
// slower), per-worker queues with stealing of half, the task that was woken up in
// "next_up" (it runs on the same thread as soon as the current one goes to sleep, like Go's
// runnext), and the stacks of stacks.c, reused.
//
// Going to sleep without a race: before signing up in a ScarCond's queue the fiber
// sets `saving`; it releases its locks itself, goes back to the scheduler, and
// only then (with its context already saved) the scheduler clears the mark.
// Whoever wakes it (scar_ready) waits for the mark to be cleared before
// putting it in a queue: that way nobody can run it on another worker while
// it is still being saved. (Releasing the locks from the scheduler, as
// the prototype did, confused TSan: the unlock was done by "another thread".)
//
// main is the only anchored fiber: it always runs on worker 0, the
// process's original thread (scar_ready leaves it in its slot, `anchored`, and nobody else
// takes it). The libraries that require the thread that initialized them (SDL, OpenGL)
// keep working from main without SCAR_TASKS=threads.
//
// What the runtime keeps "per thread" (__scar_ctx, the registry of live
// owners, the state of rand()) belongs to each task: the
// scheduler saves it in the fiber when leaving and restores it when entering
// (scar_tls_save / scar_tls_restore, at the end of the file, after
// all of that is declared).
// ---------------------------------------------------------------------------
// On Windows (MinGW) there is no mmap, sigaltstack or the %fs TLS this uses:
// there it is not compiled and each task is a thread, as before 0.2.0.
// (SCAR_NO_SCHEDULER does the same on any system, to test it.)
#if defined(_WIN32) || defined(SCAR_NO_SCHEDULER)
static int scar_run_main(int (*fn)(int, char **), int argc, char **argv) {
    return scar_main_on_stack(fn, argc, argv);
}
#else
#include <limits.h>
#include <sched.h>
#include <sys/mman.h>
#include <sys/resource.h>
#define SCAR_SCHEDULER 1
static int scar_lightweight = 0;

#define SCAR_SYM2(x) #x
#define SCAR_SYM(x) SCAR_SYM2(x)
#define SCAR_LABEL(n) SCAR_SYM(__USER_LABEL_PREFIX__) #n

#if !defined(__x86_64__) && !defined(__aarch64__)
#define SCAR_UCONTEXT_SWITCH 1
#include <ucontext.h>
#endif

#ifndef SCAR_UCONTEXT_SWITCH
void scar_switch(void **save_sp, void *new_sp);
void scar_trampoline(void);
#if defined(__x86_64__)
// saves the registers the convention requires to preserve (and the floating
// point state: mxcsr and the x87 control word), switches stacks and returns through the
// other one's ret
__asm__(
    ".text\n"
    ".globl " SCAR_LABEL(scar_switch) "\n"
    SCAR_LABEL(scar_switch) ":\n"
    "    pushq %rbp\n    pushq %rbx\n    pushq %r12\n"
    "    pushq %r13\n    pushq %r14\n    pushq %r15\n"
    "    subq $8, %rsp\n"
    "    stmxcsr (%rsp)\n    fnstcw 4(%rsp)\n"
    "    movq %rsp, (%rdi)\n"
    "    movq %rsi, %rsp\n"
    "    ldmxcsr (%rsp)\n    fldcw 4(%rsp)\n"
    "    addq $8, %rsp\n"
    "    popq %r15\n    popq %r14\n    popq %r13\n"
    "    popq %r12\n    popq %rbx\n    popq %rbp\n"
    "    ret\n"
    ".globl " SCAR_LABEL(scar_trampoline) "\n"
    SCAR_LABEL(scar_trampoline) ":\n"
    "    movq %r12, %rdi\n"
    "    call *%r13\n"
    "    ud2\n");
// the new stack, from top to bottom: trampoline (taken by the ret), rbp, rbx,
// r12 = arg, r13 = fn, r14, r15, mxcsr + x87 control word. After the
// ret the stack is aligned to 16, as the convention requires before a call.
static void *scar_stack_initial(char *top, void (*fn)(void *), void *arg) {
    uint64_t *p = (uint64_t *)((uintptr_t)top & ~(uintptr_t)15);
    *--p = (uint64_t)(uintptr_t)scar_trampoline;
    *--p = 0;                         /* rbp */
    *--p = 0;                         /* rbx */
    *--p = (uint64_t)(uintptr_t)arg;  /* r12 */
    *--p = (uint64_t)(uintptr_t)fn;   /* r13 */
    *--p = 0;                         /* r14 */
    *--p = 0;                         /* r15 */
    *--p = 0x037F00001F80ull;         /* mxcsr 0x1F80, fcw 0x037F */
    return p;
}
#else
__asm__(
    ".text\n"
    ".globl " SCAR_LABEL(scar_switch) "\n"
    SCAR_LABEL(scar_switch) ":\n"
    "    sub sp, sp, #160\n"
    "    stp x19, x20, [sp, #0]\n    stp x21, x22, [sp, #16]\n"
    "    stp x23, x24, [sp, #32]\n    stp x25, x26, [sp, #48]\n"
    "    stp x27, x28, [sp, #64]\n    stp x29, x30, [sp, #80]\n"
    "    stp d8, d9, [sp, #96]\n    stp d10, d11, [sp, #112]\n"
    "    stp d12, d13, [sp, #128]\n    stp d14, d15, [sp, #144]\n"
    "    mov x2, sp\n    str x2, [x0]\n"
    "    mov sp, x1\n"
    "    ldp x19, x20, [sp, #0]\n    ldp x21, x22, [sp, #16]\n"
    "    ldp x23, x24, [sp, #32]\n    ldp x25, x26, [sp, #48]\n"
    "    ldp x27, x28, [sp, #64]\n    ldp x29, x30, [sp, #80]\n"
    "    ldp d8, d9, [sp, #96]\n    ldp d10, d11, [sp, #112]\n"
    "    ldp d12, d13, [sp, #128]\n    ldp d14, d15, [sp, #144]\n"
    "    add sp, sp, #160\n"
    "    ret\n"
    ".globl " SCAR_LABEL(scar_trampoline) "\n"
    SCAR_LABEL(scar_trampoline) ":\n"
    "    mov x0, x19\n"
    "    blr x20\n"
    "    brk #0\n");
static void *scar_stack_initial(char *top, void (*fn)(void *), void *arg) {
    uint64_t *p = (uint64_t *)((uintptr_t)top & ~(uintptr_t)15);
    p -= 20;
    memset(p, 0, 160);
    p[0] = (uint64_t)(uintptr_t)arg;               /* x19 */
    p[1] = (uint64_t)(uintptr_t)fn;                /* x20 */
    p[11] = (uint64_t)(uintptr_t)scar_trampoline;   /* x30 */
    return p;
}
#endif
#endif

// Small spin lock: protects sections of a few lines (a queue, the queue
// of a ScarCond). Never sleeps while holding one.
typedef struct { atomic_int v; } ScarSpin;
static inline void scar_spin_take(ScarSpin *g) {
    for (;;) {
        if (!atomic_exchange_explicit(&g->v, 1, memory_order_acquire)) return;
        while (atomic_load_explicit(&g->v, memory_order_relaxed)) {
#if defined(__x86_64__) || defined(__i386__)
            __builtin_ia32_pause();
#elif defined(__aarch64__)
            __asm__ __volatile__("yield");
#endif
        }
    }
}
static inline void scar_spin_release(ScarSpin *g) {
    atomic_store_explicit(&g->v, 0, memory_order_release);
}

struct ScarCond;
typedef struct ScarFiber {
    void *sp;
#ifdef SCAR_UCONTEXT_SWITCH
    ucontext_t uc;
#endif
    char *map;                 // the whole stack (stacks.c), without a guard
    size_t map_size;            // scar_stack_size
    void *(*fn)(void *);
    void *arg;
    void *result;
    void *task;                // the TaskContext (NULL for main)
    int anchored;                // 0: runs wherever it lands; k + 1: only on worker k
                                // (main: 1, worker 0; a pin_core task: its own)
    int off_zero;         // it is moving off worker 0 (scar_move_off_zero)
    struct ScarFiber *sig;      // in a ready queue
    atomic_int saving;       // it is leaving its thread: do not queue it yet
    // the wait on a ScarCond (one at a time)
    struct ScarCond *wait_cv;
    struct ScarFiber *wait_next, *wait_prev;
    atomic_int wait_state;      // 0 waiting, 1 signaled, 2 expired
    int wait_idx;                // in the deadline heap; -1 if it is not
    atomic_int wait_deadline_live;  // the heap may still touch it
    long long wait_due;        // ns of CLOCK_MONOTONIC
    int wait_watch;         // the deadline is a watch one (it does not count as progress)
    struct ScarWorker *park_worker; // in the sleeping list of which worker (NULL: none)
    struct ScarFiber *park_next, *park_prev;
    // the runtime's "per thread" state that really belongs to each task
    void *tls_ctx;
    ScarFrame *tls_frame;
    const ScarFnInfo *tls_leaf;
    int32_t tls_leaf_line;
    void *tls_live;
    int tls_n_live, tls_cap_live;
    uint64_t tls_rand[3];
#if defined(__SANITIZE_ADDRESS__)
    void *asan_fake;           // ASan's fake stack (detect_stack_use_after_return)
#endif
#if defined(__SANITIZE_THREAD__)
    void *tsan_fiber;
#endif
} ScarFiber;

typedef struct ScarWorker {
    pthread_t thread;
    int id;
    void *sp_plan;              // the context of the scheduler's loop
#ifdef SCAR_UCONTEXT_SWITCH
    ucontext_t uc_plan;
#endif
    ScarFiber *current;
    ScarSpin mu;
    ScarFiber *head, *tail;
    atomic_int n;
    _Atomic(ScarFiber *) next_up;
    // only on worker 0: main, ready to run (see scar_ready). Nobody
    // else takes it: it is not stolen and does not go to a queue
    _Atomic(ScarFiber *) anchored;
    // the task pin_core left on this worker (at most one, and never
    // on 0, which belongs to main): the owner of the `anchored` slot
    _Atomic(ScarFiber *) pinned;
    // main is in `anchored` because it yielded the turn itself (scar_yield): the
    // next time worker 0 looks for work, another fiber goes first
    // if there is one. Otherwise, a main loop that waits by yielding (the one of
    // scar_task_reap) always ran again and the child never ran.
    atomic_int anchored_yielded;
    _Atomic long long next_up_since;   // ns: since when the "next_up" one has been waiting
    int next_up_streak;                 // consecutive wakeups through "next_up" (fairness)
    atomic_int blocked;                // its task is in a blocking call (scar_lock_enter)
    void (*after)(void *);
    void *after_arg;
    void *after_arg2;
    // sleeping: each worker on its own lock (a global mutex for
    // signaling was a bottleneck with 12 cores and many tasks waking up)
    pthread_mutex_t sleep_mu;
    pthread_cond_t sleep_cv;
    atomic_int sleeping;
    // the fibers that went to sleep here on a ScarCond without a deadline (candidates to
    // report the deadlock). Each one removes itself when it wakes up, with park_mu: that way
    // a fiber in the list is never freed.
    ScarSpin park_mu;
    struct ScarFiber *park_head;
    // how many times this worker switched to running a fiber. Only its own
    // thread writes it (no RMW: the hot path pays nothing); the deadlock
    // detector adds up all of them to know whether something ran between two looks
    _Atomic unsigned long runs;
#if defined(__SANITIZE_THREAD__)
    void *tsan_plan;
#endif
} ScarWorker;

// A total-order barrier between "I put work" and "I check for sleepers" (and
// the other way around): a seq_cst RMW on an atomic and not atomic_thread_fence, which TSan
// cannot see.
static atomic_llong scar_next_deadline;   // (defined further below, with the deadlines)
static inline long long scar_mono_ns(void);
static atomic_int scar_barrier_v = 0;
static inline void scar_barrier(void) { atomic_fetch_add_explicit(&scar_barrier_v, 0, memory_order_seq_cst); }
static int scar_n_workers = 1;           // the ones that run at once: one per core
#define SCAR_MAX_WORKERS 1024            // plus the ones that are blocked in a call
static ScarWorker *scar_workers = NULL;
static atomic_int scar_workers_created = 0;
static atomic_int scar_workers_blocked = 0;
static pthread_mutex_t scar_worker_create_mu = PTHREAD_MUTEX_INITIALIZER;
// scar_me (this thread's worker): in ScarThread (tls.c)
static ScarSpin scar_global_mu;
static ScarFiber *scar_global_cab = NULL, *scar_global_queue = NULL;
static atomic_int scar_global_n = 0;
static atomic_int scar_n_sleepers = 0;
// workers already counted as sleeping that are still checking for work (the
// last look before sleeping, which may steal a fiber or fire a
// deadline): while there is any, a fiber may be in transit, outside
// every queue, and the deadlock detector cannot conclude anything
static atomic_int scar_searching = 0;
static atomic_int scar_workers_spinning = 0;          // idle workers spinning
static long long scar_spin_idle_ns = 5000;      // how long one spins without work before sleeping
// The sleeping worker that keeps the next deadline (it sleeps right until it
// expires); the others sleep without looking at the clock. -1: nobody. Before, each new
// closer deadline woke ALL the sleepers to recompute: with 12
// cores, 11 wakeups per join (crear_en_serie: 2.9 -> 12.9 us).
static atomic_int scar_keeper = -1;
static _Atomic uint64_t scar_sleepers_mask = 0;   // bit i: worker i is sleeping (the first 64)
static pthread_condattr_t scar_cond_mono_attr;
static size_t scar_page = 4096;

static void scar_tls_save(ScarFiber *f);
static void scar_tls_restore(ScarFiber *f);
static void scar_cond_remove_expired(ScarFiber *f);
static void scar_task_fiber_done(void *task, void *result);

// does this call run inside a fiber? (with threads: never)
static inline ScarFiber *scar_fiber_current(void) {
    ScarWorker *t = scar_me;
    return t ? t->current : NULL;
}

static inline long long scar_mono_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (long long)t.tv_sec * 1000000000LL + t.tv_nsec;
}

// ---- stacks: the ones of stacks.c (aligned, in blocks, reused) ----

// ---- notices to the sanitizers on each stack switch ----
#if defined(__SANITIZE_ADDRESS__)
void __sanitizer_start_switch_fiber(void **fake_stack_save, const void *bottom, size_t size);
void __sanitizer_finish_switch_fiber(void *fake_stack_save, const void **bottom_old, size_t *size_old);
#endif
#if defined(__SANITIZE_THREAD__)
void *__tsan_get_current_fiber(void);
void *__tsan_create_fiber(unsigned flags);
void __tsan_destroy_fiber(void *fiber);
void __tsan_switch_to_fiber(void *fiber, unsigned flags);
#endif

// ---- queues ----
static void scar_worker_create_if_needed(void);
static void scar_worker_create(int force);
static void scar_yield_to_scheduler(void (*after)(void *), void *arg);

// There is new work in a queue: if a worker is sleeping, it is woken up; if
// not and whoever put it is busy running a fiber (or is not a worker),
// one more is created, up to one per core.
// wakes up a sleeping worker (if there is one): the lowest numbered in the
// mask, with its own lock
static void scar_wake_sleeper(void) {
    uint64_t m = atomic_load_explicit(&scar_sleepers_mask, memory_order_relaxed);
    ScarWorker *v = NULL;
    if (m) {
        v = &scar_workers[__builtin_ctzll(m)];
    } else {
        // more than 64 workers (blocking calls): look for a sleeping one by hand
        int created = atomic_load(&scar_workers_created);
        for (int i = 64; i < created; i++)
            if (atomic_load_explicit(&scar_workers[i].sleeping, memory_order_relaxed)) { v = &scar_workers[i]; break; }
    }
    if (!v) return;
    pthread_mutex_lock(&v->sleep_mu);
    pthread_cond_signal(&v->sleep_cv);
    pthread_mutex_unlock(&v->sleep_mu);
}
static void scar_wake_one_worker(void) {
    if (atomic_load(&scar_n_sleepers) > 0) {
        scar_wake_sleeper();
    } else if (atomic_load_explicit(&scar_workers_created, memory_order_relaxed)
                   - atomic_load_explicit(&scar_workers_blocked, memory_order_relaxed) < scar_n_workers
               && (!scar_me || scar_me->current)) {
        scar_worker_create_if_needed();
    }
}

// A task is about to make a call that may block its thread (reading a
// file or the network, an extern fn that takes as long as it wants): it stops counting
// as a worker while it lasts, what it had queued goes to the global queue, and
// if needed another thread is created so the other tasks go on. When it comes back,
// the thread continues with its task (if for a while more threads run than cores, the
// extra one goes to sleep as soon as it runs out of work).
// A task that is about to block its thread and runs on worker 0 first moves
// to another one: worker 0 is the only one where main runs, and if it stayed there, main waited
// for the call to return (an extern fn that sleeps, a connect, an fread from
// a pipe: the chess window froze while the external engine was thinking).
// It goes to the global queue marked `off_zero`, which worker 0 does not take, and
// another worker is woken up (one is created if there is none). Afterwards it stays there: a
// task that calls often does not move every time. Only where the task has
// nothing tied to its thread: no C locks held (the FFI worker uses
// SCAR_BLOCKING_PINNED) and before setting up the guard of an extern fn, which is per
// thread (that is why the wrapper calls it first).
static void scar_to_other_worker(void *p) {
    ScarFiber *f = p;
    f->sig = NULL;
    scar_spin_take(&scar_global_mu);
    if (scar_global_queue) scar_global_queue->sig = f; else scar_global_cab = f;
    scar_global_queue = f;
    atomic_fetch_add_explicit(&scar_global_n, 1, memory_order_relaxed);
    scar_spin_release(&scar_global_mu);
    scar_barrier();
    // worker 0 is here, awake: the sleeper that gets woken up is another one
    if (atomic_load(&scar_n_sleepers) > 0) scar_wake_sleeper();
}
static void scar_move_off_zero_real(void) {
    ScarWorker *t = scar_me;
    if (!t || t->id != 0 || !t->current || t->current->anchored) return;
    if (atomic_load(&scar_workers_created) < 2) scar_worker_create(1);
    if (atomic_load(&scar_workers_created) < 2) return;   // there is no other thread: it stays
    ScarFiber *f = t->current;
    f->off_zero = 1;
    scar_yield_to_scheduler(scar_to_other_worker, f);
    f->off_zero = 0;   // it already runs on another worker
}

static void scar_lock_enter_real(int can_move) {
    if (can_move) scar_move_off_zero_real();
    ScarWorker *t = scar_me;
    if (!t || !t->current) return;
    atomic_fetch_add(&scar_workers_blocked, 1);
    atomic_store_explicit(&t->blocked, 1, memory_order_release);
    // what this worker had queued can be taken by the others
    // (scar_steal, which from a blocked one also steals the "next_up"); here
    // it only signals if needed, without moving anything: a small fwrite cannot
    // cost a queue move every time
    // (also if there is a pending deadline: while this task is in C nobody
    // on this thread is going to look at the clock)
    if (atomic_load_explicit(&t->n, memory_order_relaxed) > 0
        || atomic_load_explicit(&t->next_up, memory_order_relaxed)
        || atomic_load_explicit(&scar_next_deadline, memory_order_relaxed) != LLONG_MAX) {
        scar_barrier();
        if (atomic_load(&scar_n_sleepers) > 0) {
            scar_wake_sleeper();
        } else if (atomic_load(&scar_workers_created) - atomic_load(&scar_workers_blocked) < scar_n_workers) {
            scar_worker_create_if_needed();
        }
    }
}
static void scar_lock_exit_real(void) {
    ScarWorker *t = scar_me;
    if (!t || !t->current) return;
    atomic_store_explicit(&t->blocked, 0, memory_order_relaxed);
    atomic_fetch_sub(&scar_workers_blocked, 1);
}
#undef SCAR_BLOCKING
#undef SCAR_BLOCKING_PINNED
#undef scar_lock_enter
#undef scar_lock_exit
#undef scar_move_off_zero
// scar_lock_enter does not move the task: it is used by the wrapper of an extern fn,
// which already moved it before setting up its guard (scar_move_off_zero)
#define scar_lock_enter() do { if (scar_lightweight) scar_lock_enter_real(0); } while (0)
#define scar_lock_exit() do { if (scar_lightweight) scar_lock_exit_real(); } while (0)
#define scar_move_off_zero() do { if (scar_lightweight) scar_move_off_zero_real(); } while (0)
#define SCAR_BLOCKING(expr) __extension__ ({ if (scar_lightweight) scar_lock_enter_real(1); __typeof__(expr) __scar_r = (expr); scar_lock_exit(); __scar_r; })
#define SCAR_BLOCKING_PINNED(expr) __extension__ ({ scar_lock_enter(); __typeof__(expr) __scar_r = (expr); scar_lock_exit(); __scar_r; })

// Makes a fiber ready to run. From a fiber, with as_next: in its
// worker's "next_up" (the one that was there goes to the queue, where others
// can steal it). From the scheduler: in the worker's queue. From
// outside the workers: in the global queue.
static void scar_ready_anchored(ScarFiber *f, int yielded);
static void scar_ready(ScarFiber *f, int as_next) {
    // the fiber may still be saving its context on another thread (a few
    // hundred ns): wait for it to finish
    while (atomic_load_explicit(&f->saving, memory_order_acquire)) {
#if defined(__x86_64__) || defined(__i386__)
        __builtin_ia32_pause();
#elif defined(__aarch64__)
        __asm__ __volatile__("yield");
#endif
    }
    if (f->anchored) {
        scar_ready_anchored(f, 0);
        return;
    }
    ScarWorker *t = scar_me;
    if (t) {
        // Fairness: two tasks that pass messages to each other nonstop would always go through
        // "next_up" and the others in this worker's queue would never
        // run (there is nobody to interrupt them). Every 64 in a row, the woken one
        // goes to the end of the queue and the others get their turn.
        if (as_next && t->current
            && !(++t->next_up_streak >= 64 && atomic_load_explicit(&t->n, memory_order_relaxed) > 0)) {
            atomic_store_explicit(&t->next_up_since, scar_mono_ns(), memory_order_relaxed);
            ScarFiber *old = atomic_exchange(&t->next_up, f);
            if (!old) return;
            f = old;
        } else if (as_next) {
            t->next_up_streak = 0;
        }
        f->sig = NULL;
        scar_spin_take(&t->mu);
        if (t->tail) t->tail->sig = f; else t->head = f;
        t->tail = f;
        atomic_fetch_add_explicit(&t->n, 1, memory_order_relaxed);
        scar_spin_release(&t->mu);
    } else {
        f->sig = NULL;
        scar_spin_take(&scar_global_mu);
        if (scar_global_queue) scar_global_queue->sig = f; else scar_global_cab = f;
        scar_global_queue = f;
        atomic_fetch_add_explicit(&scar_global_n, 1, memory_order_relaxed);
        scar_spin_release(&scar_global_mu);
    }
    scar_barrier();
    scar_wake_one_worker();
}

// A task spawned with spawn stays as "next_up" on this worker (scar_ready)
// without waking anyone: that is right if the parent joins right away, but if the
// parent keeps working (building the data of the next task, for example) the child
// waited, and at the next long safepoint the parent yielded the turn to it: both
// ran one after the other on the same thread and the other cores were left unused
// (the agent's entrenar.scar, with Vecs of millions of f32 per task). The
// safepoint calls it: if the "next_up" one has been waiting more than 50 us, it goes to the queue and
// another worker is woken up (or created) to steal it. Returns 1 if it released it.
static int scar_release_next_old(void) {
    ScarWorker *t = scar_me;
    if (!t || !atomic_load_explicit(&t->next_up, memory_order_relaxed)) return 0;
    if (scar_mono_ns() - atomic_load_explicit(&t->next_up_since, memory_order_relaxed) <= 50000) return 0;
    ScarFiber *f = atomic_exchange(&t->next_up, NULL);
    if (!f) return 0;
    f->sig = NULL;
    scar_spin_take(&t->mu);
    if (t->tail) t->tail->sig = f; else t->head = f;
    t->tail = f;
    atomic_fetch_add_explicit(&t->n, 1, memory_order_relaxed);
    scar_spin_release(&t->mu);
    scar_barrier();
    scar_wake_one_worker();
    return 1;
}

// main always goes back to worker 0, the thread of the process that started it: a
// library that requires being called from the thread that initialized it (SDL and its window,
// OpenGL) only kept working while no other worker stole it (bug 1
// of ajedrez-scar: with the GPU, the window stopped drawing). `yielded`: main gave up
// the turn itself (see anchored_yielded).
static void scar_ready_anchored(ScarFiber *f, int yielded) {
    // (main on worker 0; a task pinned with pin_core, on its own)
    ScarWorker *zero = &scar_workers[f->anchored - 1];
    atomic_store_explicit(&zero->anchored_yielded, yielded, memory_order_relaxed);
    atomic_store_explicit(&zero->anchored, f, memory_order_release);
    scar_barrier();
    if (atomic_load(&zero->sleeping)) {
        pthread_mutex_lock(&zero->sleep_mu);
        pthread_cond_signal(&zero->sleep_cv);
        pthread_mutex_unlock(&zero->sleep_mu);
    }
}

static ScarFiber *scar_queue_pop(ScarWorker *t) {
    if (atomic_load_explicit(&t->n, memory_order_relaxed) == 0) return NULL;
    scar_spin_take(&t->mu);
    ScarFiber *f = t->head;
    if (f) {
        t->head = f->sig;
        if (!t->head) t->tail = NULL;
        atomic_fetch_sub_explicit(&t->n, 1, memory_order_relaxed);
    }
    scar_spin_release(&t->mu);
    return f;
}

static ScarFiber *scar_global_pop(void) {
    if (atomic_load_explicit(&scar_global_n, memory_order_relaxed) == 0) return NULL;
    scar_spin_take(&scar_global_mu);
    ScarFiber *f = scar_global_cab;
    if (f && f->off_zero && scar_me && scar_me->id == 0) {
        // it is moving off worker 0 (scar_move_off_zero): another one takes it. Worker 0
        // takes the first one in the queue that is not moving (there may be several
        // moving in a row), if there is one
        ScarFiber *prev = f, *g = f->sig;
        while (g && g->off_zero) { prev = g; g = g->sig; }
        if (g) {
            prev->sig = g->sig;
            if (scar_global_queue == g) scar_global_queue = prev;
            g->sig = NULL;
            atomic_fetch_sub_explicit(&scar_global_n, 1, memory_order_relaxed);
        }
        scar_spin_release(&scar_global_mu);
        return g;
    }
    if (f) {
        scar_global_cab = f->sig;
        if (!scar_global_cab) scar_global_queue = NULL;
        atomic_fetch_sub_explicit(&scar_global_n, 1, memory_order_relaxed);
    }
    scar_spin_release(&scar_global_mu);
    return f;
}

// steal half of another worker's queue (one to run right away, the rest to
// mine); "next_up" only after a while without work: the task that
// woke it usually goes to sleep right away and its own thread runs it
static ScarFiber *scar_steal(ScarWorker *t, int also_next_up) {
    int created = atomic_load(&scar_workers_created);
    for (int k = 1; k < created; k++) {
        ScarWorker *v = &scar_workers[(t->id + k) % created];
        if (atomic_load_explicit(&v->n, memory_order_relaxed) > 0) {
            ScarFiber *rest[64];
            int nr = 0;
            scar_spin_take(&v->mu);
            int take = (atomic_load_explicit(&v->n, memory_order_relaxed) + 1) / 2;
            ScarFiber *first = v->head;
            if (first) {
                v->head = first->sig;
                atomic_fetch_sub_explicit(&v->n, 1, memory_order_relaxed);
                for (int i = 1; i < take && nr < 64 && v->head; i++) {
                    ScarFiber *x = v->head;
                    v->head = x->sig;
                    atomic_fetch_sub_explicit(&v->n, 1, memory_order_relaxed);
                    rest[nr++] = x;
                }
                if (!v->head) v->tail = NULL;
            }
            scar_spin_release(&v->mu);
            if (nr) {
                scar_spin_take(&t->mu);
                for (int i = 0; i < nr; i++) {
                    rest[i]->sig = NULL;
                    if (t->tail) t->tail->sig = rest[i]; else t->head = rest[i];
                    t->tail = rest[i];
                }
                atomic_fetch_add_explicit(&t->n, nr, memory_order_relaxed);
                scar_spin_release(&t->mu);
            }
            if (first) return first;
        }
        if (also_next_up && atomic_load_explicit(&v->next_up, memory_order_relaxed)
            // only if it has been there a while (the owner did not take it because it is still busy):
            // just woken up, its own worker runs it as soon as the
            // current one goes to sleep, without crossing cores. From a worker blocked
            // in a call it is stolen right away.
            && (atomic_load_explicit(&v->blocked, memory_order_relaxed)
                || scar_mono_ns() - atomic_load_explicit(&v->next_up_since, memory_order_relaxed) > 50000)) {
            ScarFiber *s = atomic_exchange(&v->next_up, NULL);
            if (s) return s;
        }
    }
    return NULL;
}

// ---- deadlines (waits with a time limit: sleep, the join with its deadline, the 250 ms
// of the deadlock detector): a heap of fibers ordered by expiry ----
static pthread_mutex_t scar_deadlines_mu = PTHREAD_MUTEX_INITIALIZER;
static ScarFiber **scar_deadlines = NULL;
static int scar_n_deadlines = 0, scar_cap_deadlines = 0;
static atomic_llong scar_next_deadline = LLONG_MAX;
// "progress" deadlines (a sleep: when it expires, something advances) versus "watch"
// deadlines (the slices of a join, which only look again): the deadlock detector
// (scar_detect_deadlock) ignores the watch ones
static atomic_int scar_deadlines_progress = 0;
#define SCAR_STUCK 0x7A6B  // what scar_cond_timedwait returns to the fiber chosen in a deadlock

static void scar_deadlines_raise(int i) {
    while (i > 0) {
        int p = (i - 1) / 2;
        if (scar_deadlines[p]->wait_due <= scar_deadlines[i]->wait_due) break;
        ScarFiber *x = scar_deadlines[p];
        scar_deadlines[p] = scar_deadlines[i]; scar_deadlines[p]->wait_idx = p;
        scar_deadlines[i] = x; x->wait_idx = i;
        i = p;
    }
}
static void scar_deadlines_lower(int i) {
    for (;;) {
        int a = 2 * i + 1, b = a + 1, m = i;
        if (a < scar_n_deadlines && scar_deadlines[a]->wait_due < scar_deadlines[m]->wait_due) m = a;
        if (b < scar_n_deadlines && scar_deadlines[b]->wait_due < scar_deadlines[m]->wait_due) m = b;
        if (m == i) break;
        ScarFiber *x = scar_deadlines[m];
        scar_deadlines[m] = scar_deadlines[i]; scar_deadlines[m]->wait_idx = m;
        scar_deadlines[i] = x; x->wait_idx = i;
        i = m;
    }
}
static void scar_deadlines_remove_idx(int i) {
    ScarFiber *f = scar_deadlines[i];
    f->wait_idx = -1;
    if (!f->wait_watch) atomic_fetch_sub(&scar_deadlines_progress, 1);
    scar_n_deadlines--;
    if (i != scar_n_deadlines) {
        scar_deadlines[i] = scar_deadlines[scar_n_deadlines];
        scar_deadlines[i]->wait_idx = i;
        scar_deadlines_lower(i);
        scar_deadlines_raise(i);
    }
    atomic_store(&scar_next_deadline, scar_n_deadlines ? scar_deadlines[0]->wait_due : LLONG_MAX);
}
static void scar_deadline_put(ScarFiber *f, long long due, int watch_only) {
    f->wait_watch = watch_only;
    if (!watch_only) atomic_fetch_add(&scar_deadlines_progress, 1);
    pthread_mutex_lock(&scar_deadlines_mu);
    if (scar_n_deadlines == scar_cap_deadlines) {
        scar_cap_deadlines = scar_cap_deadlines ? scar_cap_deadlines * 2 : 64;
        scar_deadlines = realloc(scar_deadlines, sizeof(ScarFiber *) * (size_t)scar_cap_deadlines);
    }
    f->wait_due = due;
    atomic_store(&f->wait_deadline_live, 1);
    f->wait_idx = scar_n_deadlines;
    scar_deadlines[scar_n_deadlines++] = f;
    scar_deadlines_raise(f->wait_idx);
    long long before = atomic_load(&scar_next_deadline);
    atomic_store(&scar_next_deadline, scar_deadlines[0]->wait_due);
    pthread_mutex_unlock(&scar_deadlines_mu);
    // a deadline closer than the one the sleeping workers are waiting for: let
    // one of them wake up to recompute how long to sleep
    // A watch deadline (a slice of join) does not need precision: the
    // sleepers wake up by themselves every 50 ms. A progress one (a sleep): let
    // the keeper know, or let one become the keeper.
    if (!watch_only && due < before && atomic_load(&scar_n_sleepers) > 0) {
        int k = atomic_load(&scar_keeper);
        if (k >= 0) {
            pthread_mutex_lock(&scar_workers[k].sleep_mu);
            pthread_cond_signal(&scar_workers[k].sleep_cv);
            pthread_mutex_unlock(&scar_workers[k].sleep_mu);
        } else {
            scar_wake_sleeper();
        }
    }
}
// The fiber already woke up (signaled): removes its deadline, or waits until whoever is
// firing it is done touching it.
static void scar_deadline_remove(ScarFiber *f) {
    pthread_mutex_lock(&scar_deadlines_mu);
    if (f->wait_idx >= 0) {
        scar_deadlines_remove_idx(f->wait_idx);
        atomic_store(&f->wait_deadline_live, 0);
    }
    pthread_mutex_unlock(&scar_deadlines_mu);
    while (atomic_load(&f->wait_deadline_live)) sched_yield();
}
// the expired deadlines: the fiber that was still waiting wakes up "expired"
static void scar_deadlines_fire(void) {
    if (atomic_load_explicit(&scar_next_deadline, memory_order_relaxed) == LLONG_MAX) return;
    long long now = scar_mono_ns();
    if (now < atomic_load_explicit(&scar_next_deadline, memory_order_relaxed)) return;
    for (;;) {
        pthread_mutex_lock(&scar_deadlines_mu);
        if (scar_n_deadlines == 0 || scar_deadlines[0]->wait_due > now) {
            pthread_mutex_unlock(&scar_deadlines_mu);
            return;
        }
        ScarFiber *f = scar_deadlines[0];
        scar_deadlines_remove_idx(0);
        pthread_mutex_unlock(&scar_deadlines_mu);
        int e = 0;
        if (atomic_compare_exchange_strong(&f->wait_state, &e, 2)) {
            scar_cond_remove_expired(f);
            atomic_store(&f->wait_deadline_live, 0);
            scar_ready(f, 0);
        } else {
            atomic_store(&f->wait_deadline_live, 0);
        }
    }
}

// ---- context switches ----
static void scar_switch_to_fiber(ScarWorker *t, ScarFiber *f) {
    atomic_store_explicit(&t->runs,
        atomic_load_explicit(&t->runs, memory_order_relaxed) + 1, memory_order_relaxed);
    t->current = f;
    scar_tls_restore(f);
#if defined(__SANITIZE_ADDRESS__)
    void *fake = NULL;
    __sanitizer_start_switch_fiber(&fake, f->map, f->map_size);
#endif
#if defined(__SANITIZE_THREAD__)
    __tsan_switch_to_fiber(f->tsan_fiber, 0);
#endif
#ifdef SCAR_UCONTEXT_SWITCH
    swapcontext(&t->uc_plan, &f->uc);
#else
    scar_switch(&t->sp_plan, f->sp);
#endif
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_finish_switch_fiber(fake, NULL, NULL);
#endif
    scar_tls_save(f);
    t->current = NULL;
    // the fiber is already saved: from here on another thread may run it
    atomic_store_explicit(&f->saving, 0, memory_order_release);
    if (t->after) {
        void (*d)(void *) = t->after;
        t->after = NULL;
        d(t->after_arg);
    }
}

// The current fiber goes back to the scheduler. `after` runs already in the
// scheduler, with the fiber's context saved.
static void scar_yield_to_scheduler(void (*after)(void *), void *arg) {
    ScarWorker *t = scar_me;
    ScarFiber *f = t->current;
    atomic_store_explicit(&f->saving, 1, memory_order_relaxed);
    t->after = after;
    t->after_arg = arg;
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_start_switch_fiber(&f->asan_fake, NULL, 0);
#endif
#if defined(__SANITIZE_THREAD__)
    __tsan_switch_to_fiber(t->tsan_plan, 0);
#endif
#ifdef SCAR_UCONTEXT_SWITCH
    swapcontext(&f->uc, &t->uc_plan);
#else
    scar_switch(&f->sp, t->sp_plan);
#endif
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_finish_switch_fiber(f->asan_fake, NULL, NULL);
#endif
    // it came back: it may be on another worker
}

static void scar_restore(void *f) { scar_ready((ScarFiber *)f, 0); }
static void scar_restore_anchored(void *f) { scar_ready_anchored((ScarFiber *)f, 1); }

// yielding the turn: the fiber goes back to the queue only once it is saved
static void scar_yield(void) {
    ScarFiber *f = scar_fiber_current();
    if (f) scar_yield_to_scheduler(f->anchored ? scar_restore_anchored : scar_restore, f);
    else sched_yield();
}

// is this fiber taking worker 0 away from main, which is waiting to run?
// (main only runs there: see scar_ready)
static inline int scar_main_wait(void) {
    // (also a task pinned to this worker with pin_core)
    ScarWorker *t = scar_me;
    return t && t->current && t->current->anchored != t->id + 1
        && atomic_load_explicit(&t->anchored, memory_order_relaxed)
        && !atomic_load_explicit(&t->anchored_yielded, memory_order_relaxed);
}
// Gives worker 0 to main if main is waiting; this task goes back to the queue, from
// where another worker takes it. Only from a place where yielding is possible (without
// C locks held): the safepoints and the rounds of the I/O waits
// (socket, pipe), which wait in 20 ms slices without putting the fiber to sleep.
static inline void scar_yield_to_main(void) {
    if (scar_lightweight && scar_main_wait()) scar_yield();
}

// is there an expired deadline not fired yet? (checked by a task that never waits)
static inline int scar_deadline_expired(void) {
    long long p = atomic_load_explicit(&scar_next_deadline, memory_order_relaxed);
    return p != LLONG_MAX && p <= scar_mono_ns();
}

// is there another ready fiber on this worker or in the global queue? (to yield the
// turn in long loops without waits, see scar_safepoint)
static inline int scar_has_others(void) {
    ScarWorker *t = scar_me;
    return t && (atomic_load_explicit(&t->next_up, memory_order_relaxed)
                 || atomic_load_explicit(&t->anchored, memory_order_relaxed)
                 || atomic_load_explicit(&t->n, memory_order_relaxed) > 0
                 || atomic_load_explicit(&scar_global_n, memory_order_relaxed) > 0);
}

// core.c: what to do when a task pinned with
// pin_core ends (release its core and stop pinning the worker's thread, which
// is going to run others). Runs on that worker's thread.
static void (*_Atomic scar_on_finish_pinned)(void *f);

static void scar_fiber_end(void *p) {
    ScarFiber *f = p;
    if (f->anchored > 1) {
        // first it frees its worker and then its core (core.c): whoever
        // takes the core finds the worker free
        ScarFiber *self_f = f;
        atomic_compare_exchange_strong(&scar_workers[f->anchored - 1].pinned, &self_f, NULL);
        void (*end)(void *) = atomic_load(&scar_on_finish_pinned);
        if (end) end(f);
    }
    void *task = f->task, *res = f->result;
#if defined(__SANITIZE_THREAD__)
    __tsan_destroy_fiber(f->tsan_fiber);
#endif
    scar_stack_release(f->map);
    free(f);
    if (task) scar_task_fiber_done(task, res);
}

// pin_core(k) from a task (core.c): leaves it always running on a
// worker of its own (1 + k % (workers - 1) if it is free, otherwise the
// next free one; worker 0 belongs to main), like main on 0: nobody steals it and it does not
// go to any queue, only to the `anchored` slot of its worker. A worker
// has at most one pinned task (`pinned`); if none is left free, it is not pinned
// (returns 0). A task already pinned that pins again stays on its
// worker (only the core of its thread changes). Returns 1 if it got pinned, already running on
// its worker (the thread core.c pins to core k), and 2 if it is main (which
// is already pinned to 0).
static int scar_pin_fiber(int32_t k) {
    if (!scar_lightweight) return 2;   // SCAR_TASKS=threads: each task is its own thread
    ScarWorker *t = scar_me;
    if (!t || !t->current) return 0;
    ScarFiber *f = t->current;
    if (f->anchored == 1) return 2;
    int n = scar_n_workers;
    if (n < 2) return 0;
    if (f->anchored > 1) return 1;   // it already has its worker: the thread is pinned to the new core
    // a free worker: first 1 + k % (n - 1), otherwise the next free one
    int w0 = 1 + (int)((((long long)k % (n - 1)) + (n - 1)) % (n - 1)), w = -1;
    for (int i = 0; i < n - 1 && w < 0; i++) {
        int c = 1 + (w0 - 1 + i) % (n - 1);
        ScarFiber *nobody = NULL;
        if (atomic_compare_exchange_strong(&scar_workers[c].pinned, &nobody, f)) w = c;
    }
    if (w < 0) return 0;
    while (atomic_load(&scar_workers_created) <= w) {
        int before = atomic_load(&scar_workers_created);
        scar_worker_create(1);
        if (atomic_load(&scar_workers_created) == before) {
            ScarFiber *self_f = f;
            atomic_compare_exchange_strong(&scar_workers[w].pinned, &self_f, NULL);
            return 0;
        }
    }
    f->anchored = w + 1;
    // yield: goes back to the scheduler and from there to the `anchored` slot of worker
    // w, which runs it (if it was running another one, that one asks for the turn at the
    // next safepoint, like main)
    scar_yield();
    return 1;
}

static void scar_fiber_entry(void *p) {
    ScarFiber *f = p;
#if defined(__SANITIZE_ADDRESS__)
    __sanitizer_finish_switch_fiber(NULL, NULL, NULL);
#endif
    f->result = f->fn(f->arg);
    scar_yield_to_scheduler(scar_fiber_end, f);
}

#ifdef SCAR_UCONTEXT_SWITCH
static void scar_fiber_entry_uc(unsigned lo, unsigned hi) {
    scar_fiber_entry((void *)(((uintptr_t)hi << 32) | lo));
}
#endif

// a new fiber (not queued); NULL if there is no memory for its stack
static ScarFiber *scar_fiber_new(void *(*fn)(void *), void *arg, void *task) {
    ScarFiber *f = calloc(1, sizeof(ScarFiber));
    if (!f) return NULL;
    f->map = scar_stack_take();
    if (!f->map) { free(f); return NULL; }
    f->map_size = scar_stack_size;
    f->fn = fn;
    f->arg = arg;
    f->task = task;
    f->wait_idx = -1;
#ifdef SCAR_UCONTEXT_SWITCH
    getcontext(&f->uc);
    f->uc.uc_stack.ss_sp = f->map;
    f->uc.uc_stack.ss_size = f->map_size;
    f->uc.uc_link = NULL;
    uintptr_t u = (uintptr_t)f;
    makecontext(&f->uc, (void (*)(void))scar_fiber_entry_uc, 2, (unsigned)u, (unsigned)(u >> 32));
#else
    f->sp = scar_stack_initial(f->map + f->map_size, scar_fiber_entry, f);
#endif
#if defined(__SANITIZE_THREAD__)
    f->tsan_fiber = __tsan_create_fiber(0);
#endif
    return f;
}

// a worker's list of fibers sleeping without a deadline
static inline void scar_park_put(ScarFiber *f) {
    ScarWorker *t = scar_me;
    f->park_worker = t;
    scar_spin_take(&t->park_mu);
    f->park_prev = NULL;
    f->park_next = t->park_head;
    if (t->park_head) t->park_head->park_prev = f;
    t->park_head = f;
    scar_spin_release(&t->park_mu);
}
static inline void scar_park_remove(ScarFiber *f) {
    ScarWorker *t = f->park_worker;
    if (!t) return;
    scar_spin_take(&t->park_mu);
    if (f->park_prev) f->park_prev->park_next = f->park_next; else t->park_head = f->park_next;
    if (f->park_next) f->park_next->park_prev = f->park_prev;
    scar_spin_release(&t->park_mu);
    f->park_worker = NULL;
    f->park_next = f->park_prev = NULL;
}

// ---- deadlock ----
// With lightweight tasks the scheduler sees it by itself: all the workers
// sleeping, nothing in the queues, no task blocked in C and no
// progress deadline pending: nobody can run again. (With threads, each wait on
// a channel expires after 250 ms and checks whether there was progress; here the waits on a
// channel have no deadline, since with 12 cores the heap was a bottleneck.)
// It wakes up one parked fiber as "stuck": it comes back from its wait with
// SCAR_STUCK and panics with the usual deadlock message, along the usual
// path (cancels siblings, releases what is alive, join propagates it).
//
// A single look is not enough: with more threads than cores the system may
// suspend a worker in the middle of a handoff and the snapshot shows "all
// sleeping, empty queues" for an instant that is not a deadlock (it happened ~1 in
// 500 runs of the agents' room on a 2-core machine, with two
// programs at once). As in threads mode (two deadlines without progress), it is
// confirmed: the first positive look records the time and how many fibers had
// run; only a positive look SCAR_DEADLOCK_CONFIRM_NS later, without
// any fiber having run in between, reports the deadlock. A real
// deadlock stays just as still and is reported some 50 ms later (what
// an idle worker sleeps before looking again).
#define SCAR_DEADLOCK_CONFIRM_NS 20000000LL
static _Atomic long long scar_dl_from = 0;            // ns of the first positive look (0: none)
static _Atomic unsigned long long scar_dl_runs = 0; // fibers run up to that look
static unsigned long long scar_runs_total(int created) {
    unsigned long long s = 0;
    for (int i = 0; i < created; i++)
        s += atomic_load_explicit(&scar_workers[i].runs, memory_order_relaxed);
    return s;
}
static int scar_detect_deadlock(ScarWorker *t) {
    (void)t;
    if (atomic_load(&scar_workers_blocked) != 0) return 0;
    if (atomic_load_explicit(&scar_global_n, memory_order_relaxed) > 0) return 0;
    if (atomic_load(&scar_deadlines_progress) != 0) return 0;
    int created = atomic_load(&scar_workers_created);
    if (atomic_load(&scar_n_sleepers) != created) return 0;
    scar_barrier();
    // second look, in case something changed while we were counting
    if (atomic_load(&scar_workers_blocked) != 0 || atomic_load(&scar_deadlines_progress) != 0
        || atomic_load(&scar_n_sleepers) != atomic_load(&scar_workers_created)) return 0;
    for (int i = 0; i < created; i++) {
        if (atomic_load_explicit(&scar_workers[i].n, memory_order_relaxed) > 0
            || atomic_load_explicit(&scar_workers[i].next_up, memory_order_relaxed)
            || atomic_load_explicit(&scar_workers[i].anchored, memory_order_relaxed)) return 0;
    }
    // after looking at the queues: a worker that stole from a queue already
    // seen empty signed up in scar_searching before stealing, so it shows here
    // (a false deadlock: the stolen fiber was on its way to running)
    if (atomic_load(&scar_searching) != 0) return 0;
    // confirm: is everything still quiet since the first look, with nothing run?
    {
        unsigned long long c = scar_runs_total(created);
        long long now = scar_mono_ns();
        long long d = atomic_load(&scar_dl_from);
        if (d == 0 || atomic_load(&scar_dl_runs) != c) {
            atomic_store(&scar_dl_runs, c);
            atomic_store(&scar_dl_from, now);
            return 0;
        }
        if (now - d < SCAR_DEADLOCK_CONFIRM_NS) return 0;
        atomic_store(&scar_dl_from, 0);   // confirmed: next time it starts over
    }
    for (int i = 0; i < created; i++) {
        ScarWorker *v = &scar_workers[i];
        ScarFiber *chosen = NULL;
        scar_spin_take(&v->park_mu);
        for (ScarFiber *f = v->park_head; f; f = f->park_next) {
            int e = 0;
            if (atomic_compare_exchange_strong(&f->wait_state, &e, 3)) {
                // it was still waiting: its ScarCond is alive and nobody else wakes it
                scar_cond_remove_expired(f);
                chosen = f;
                break;
            }
        }
        scar_spin_release(&v->park_mu);
        if (chosen) { scar_ready(chosen, 0); return 1; }
    }
    // nobody to wake: it is not a channel deadlock (if it is a join one,
    // the join deadline reports it). The scheduler cannot panic.
    return 0;
}

// ---- workers ----
static ScarFiber *scar_find_other(ScarWorker *t, int round);
static ScarFiber *scar_find_work(ScarWorker *t, int round) {
    scar_deadlines_fire();
    // main before anything else (only worker 0 has it), unless it yielded
    // the turn itself: then one round for another fiber, and then main
    ScarFiber *f = NULL;
    if (atomic_load_explicit(&t->anchored, memory_order_relaxed)) {
        if (!atomic_load_explicit(&t->anchored_yielded, memory_order_relaxed)
            || !(f = scar_find_other(t, round))) {
            atomic_store_explicit(&t->anchored_yielded, 0, memory_order_relaxed);
            f = atomic_exchange(&t->anchored, NULL);
            if (f) return f;
        } else {
            // the other one runs now; main, as soon as this one yields
            atomic_store_explicit(&t->anchored_yielded, 0, memory_order_relaxed);
            return f;
        }
    }
    return scar_find_other(t, round);
}

static ScarFiber *scar_find_other(ScarWorker *t, int round) {
    ScarFiber *f = atomic_load_explicit(&t->next_up, memory_order_relaxed)
        ? atomic_exchange(&t->next_up, NULL) : NULL;
    if (f) return f;
    t->next_up_streak = 0;
    if ((f = scar_queue_pop(t))) return f;
    if ((f = scar_global_pop())) return f;
    return scar_steal(t, round > 200 || atomic_load_explicit(&scar_workers_blocked, memory_order_relaxed) > 0);
}

static void *scar_loop_worker(void *p) {
    ScarWorker *t = p;
    scar_me = t;
#if defined(__SANITIZE_THREAD__)
    t->tsan_plan = __tsan_get_current_fiber();
#endif
    uint64_t my_bit = t->id < 64 ? (1ull << t->id) : 0;
    for (;;) {
        ScarFiber *f = NULL;
        // no work: spin for a while (SCAR_SPIN_IDLE_US, 5 us) before sleeping, since sleeping
        // and waking a thread costs much more than that. But not all at once:
        // at most a quarter of the workers (on a small machine, none),
        // since by spinning they take the core away from the tasks that do work
        long long t_spin = 0;
        int spinning = 0;
        for (int round = 0; !f; round++) {
            f = scar_find_work(t, round);
            if (f) break;
            if (round == 64) {
                if (atomic_fetch_add(&scar_workers_spinning, 1) < scar_n_workers / 4) { spinning = 1; t_spin = scar_mono_ns(); }
                else { atomic_fetch_sub(&scar_workers_spinning, 1); break; }
            }
            if (round > 64) {
                if ((round & 7) == 0 && scar_mono_ns() - t_spin > scar_spin_idle_ns) break;
                sched_yield();
            }
        }
        if (spinning) atomic_fetch_sub(&scar_workers_spinning, 1);
        if (f) { scar_switch_to_fiber(t, f); continue; }
        // nothing to do: sleep until the next deadline (or for a while). Sign up
        // first and look again afterwards: whoever puts work checks
        // scar_n_sleepers after putting it, so one of the two sees the other.
        // (the last look goes before taking the lock: firing a deadline
        // makes a fiber ready and that wants to wake a sleeper)
        atomic_fetch_add(&scar_n_sleepers, 1);
        if (my_bit) atomic_fetch_or(&scar_sleepers_mask, my_bit);
        atomic_store(&t->sleeping, 1);
        scar_barrier();
        atomic_fetch_add(&scar_searching, 1);
        f = scar_find_work(t, 1000);
        if (f) {
            // it found work: it stops counting as sleeping before it stops
            // counting as searching, so the detector never sees a gap
            atomic_store(&t->sleeping, 0);
            if (my_bit) atomic_fetch_and(&scar_sleepers_mask, ~my_bit);
            atomic_fetch_sub(&scar_n_sleepers, 1);
            atomic_fetch_sub(&scar_searching, 1);
            scar_switch_to_fiber(t, f);
            continue;
        }
        atomic_fetch_sub(&scar_searching, 1);
        if (scar_detect_deadlock(t)) {
            // it woke a fiber as stuck (or panicked): look again
            atomic_store(&t->sleeping, 0);
            if (my_bit) atomic_fetch_and(&scar_sleepers_mask, ~my_bit);
            atomic_fetch_sub(&scar_n_sleepers, 1);
            continue;
        }
        pthread_mutex_lock(&t->sleep_mu);
        // a signal that arrived between that look and the lock would have been lost:
        // look again (without firing deadlines or taking anything) with the lock held
        long long next_due = atomic_load(&scar_next_deadline);
        long long now = scar_mono_ns();
        if (!f && (atomic_load_explicit(&t->next_up, memory_order_relaxed)
                   || atomic_load_explicit(&t->anchored, memory_order_relaxed)
                   || atomic_load_explicit(&t->n, memory_order_relaxed) > 0
                   || atomic_load_explicit(&scar_global_n, memory_order_relaxed) > 0
                   || next_due <= now)) {
            atomic_store(&t->sleeping, 0);
            if (my_bit) atomic_fetch_and(&scar_sleepers_mask, ~my_bit);
            atomic_fetch_sub(&scar_n_sleepers, 1);
            pthread_mutex_unlock(&t->sleep_mu);
            continue;
        }
        int am_keeper = 0;
        if (!f) {
            long long wait = 50000000LL;   // 50 ms at most
            if (next_due != LLONG_MAX) {
                int nobody = -1;
                if (atomic_compare_exchange_strong(&scar_keeper, &nobody, t->id)) {
                    am_keeper = 1;
                    long long left = next_due - now;
                    if (left < wait) wait = left > 0 ? left : 0;
                }
            }
            if (wait > 0) {
                struct timespec ts;
                clock_gettime(CLOCK_MONOTONIC, &ts);
                long long ns = ts.tv_nsec + wait;
                ts.tv_sec += ns / 1000000000LL;
                ts.tv_nsec = ns % 1000000000LL;
                pthread_cond_timedwait(&t->sleep_cv, &t->sleep_mu, &ts);
            }
        }
        atomic_store(&t->sleeping, 0);
        if (my_bit) atomic_fetch_and(&scar_sleepers_mask, ~my_bit);
        atomic_fetch_sub(&scar_n_sleepers, 1);
        pthread_mutex_unlock(&t->sleep_mu);
        if (am_keeper) {
            atomic_store(&scar_keeper, -1);
            // I was woken up for work and a deadline is still pending: let another
            // sleeper become its keeper
            long long p2 = atomic_load(&scar_next_deadline);
            if (p2 != LLONG_MAX && p2 > scar_mono_ns() && atomic_load(&scar_n_sleepers) > 0)
                scar_wake_sleeper();
        }
        if (f) scar_switch_to_fiber(t, f);
    }
    return NULL;
}

static void scar_worker_create_if_needed(void) { scar_worker_create(0); }
// force: even if as many as cores are already running (used by the move off worker 0, which
// needs at least one other thread)
static void scar_worker_create(int force) {
    pthread_mutex_lock(&scar_worker_create_mu);
    int i = atomic_load(&scar_workers_created);
    if (i < SCAR_MAX_WORKERS && (force || i - atomic_load(&scar_workers_blocked) < scar_n_workers)) {
        scar_workers[i].id = i;
        pthread_mutex_init(&scar_workers[i].sleep_mu, NULL);
        pthread_cond_init(&scar_workers[i].sleep_cv, &scar_cond_mono_attr);
        pthread_attr_t a;
        pthread_attr_init(&a);
        pthread_attr_setstacksize(&a, 256 * 1024);  // the scheduler uses little stack
        scar_thread_all_cores(&a);   // not those of its creator, if that one is pinned
        // it is counted BEFORE creating it: the new thread may take a task
        // right away, and the deadlock detector compares sleepers against created ones
        // (counted afterwards, it saw "all sleeping" with this one running: a false
        // deadlock, 2 in 3,200 runs of 151_ under load)
        atomic_store(&scar_workers_created, i + 1);
        if (pthread_create(&scar_workers[i].thread, &a, scar_loop_worker, &scar_workers[i]) != 0)
            atomic_store(&scar_workers_created, i);
        pthread_attr_destroy(&a);
    }
    pthread_mutex_unlock(&scar_worker_create_mu);
}

typedef struct { int (*fn)(int, char **); int argc; char **argv; } ScarMainArgs;
static void *scar_main_fiber(void *p) {
    ScarMainArgs *m = p;
    exit(m->fn(m->argc, m->argv));
    return NULL;
}

// Runs main: with SCAR_TASKS=threads (formerly hilos), as is; with light (the default), as
// the first fiber, on this thread (worker 0). The other workers are
// created only when there is work for them: a program keeps a single
// thread until its first spawn (it matters for the fork() of the FFI worker).
static int scar_run_main(int (*fn)(int, char **), int argc, char **argv) {
#ifndef SCAR_LIBRARY
    // lightweight tasks by default (0.2.0); SCAR_TASKS=threads goes back to one system
    // thread per task
    const char *mode = scar_getenv_checked("SCAR_TASKS", "SCAR_TAREAS");
    // "threads": one thread per task; anything else, lightweight tasks. "hilos", its
    // previous Spanish value, is no longer read (stage 6): a notice says so.
    if (mode && strcmp(mode, "hilos") == 0)
        fprintf(stderr, SCAR_TR("SCAR: SCAR_TASKS=hilos is the old value and is no longer read: use SCAR_TASKS=threads\n",
                                "SCAR: SCAR_TASKS=hilos es el valor anterior y ya no se lee: usa SCAR_TASKS=threads\n"));
    scar_lightweight = !(mode && strcmp(mode, "threads") == 0);
#endif
    if (!scar_lightweight) return scar_main_on_stack(fn, argc, argv);
    long pg = sysconf(_SC_PAGESIZE);
    if (pg > 0) scar_page = (size_t)pg;
    long nc = sysconf(_SC_NPROCESSORS_ONLN);
    scar_n_workers = nc > 0 ? (int)nc : 1;
    const char *h = scar_getenv_checked("SCAR_TASK_THREADS", "SCAR_TAREAS_HILOS");
    if (h && atoi(h) > 0) scar_n_workers = atoi(h);
    const char *go = scar_getenv_checked("SCAR_SPIN_IDLE_US", "SCAR_GIRO_OCIOSO_US");
    if (go && atol(go) >= 0) scar_spin_idle_ns = atol(go) * 1000LL;
    scar_stacks_init();   // the size of all the stacks, the same for main and the tasks
    pthread_condattr_init(&scar_cond_mono_attr);
    pthread_condattr_setclock(&scar_cond_mono_attr, CLOCK_MONOTONIC);
    scar_workers = calloc(SCAR_MAX_WORKERS, sizeof(ScarWorker));
    scar_workers[0].id = 0;
    pthread_mutex_init(&scar_workers[0].sleep_mu, NULL);
    pthread_cond_init(&scar_workers[0].sleep_cv, &scar_cond_mono_attr);
    atomic_store(&scar_workers_created, 1);
    static ScarMainArgs m;
    m.fn = fn; m.argc = argc; m.argv = argv;
    ScarFiber *f = scar_fiber_new(scar_main_fiber, &m, NULL);
    if (!f) {
        fprintf(stderr, SCAR_TR("[PANIC] main died: there is no memory for its stack (SCAR_TASKS=light)\n", "[PANIC] main murió: no hay memoria para su pila (SCAR_TASKS=light)\n"));
        return 1;
    }
    f->anchored = 1;
    scar_me = &scar_workers[0];
    scar_ready(f, 0);
    scar_loop_worker(&scar_workers[0]);
    return 0;
}
#endif  /* without the scheduler */
