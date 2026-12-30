// Wait condvars with a monotonic clock (a change of the
// system time neither advances nor delays a sleep or a join).
static void scar_cond_init_mono(ScarCond *c) { scar_cond_init(c, 1); }

// absolute instant (CLOCK_MONOTONIC) 'secs' seconds from now
static struct timespec scar_abs_mono(double secs) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    if (secs < 0) secs = 0;
    time_t whole = (time_t)secs;
    long nsec = ts.tv_nsec + (long)((secs - (double)whole) * 1e9);
    ts.tv_sec += whole + nsec / 1000000000L;
    ts.tv_nsec = nsec % 1000000000L;
    return ts;
}

// The seats (see TaskHandle): in blocks that stay, as many as tasks were alive at once.
#define SCAR_SEATS 64
typedef struct ScarSeatBlock { struct ScarSeatBlock *next; ScarTaskSeat seats[SCAR_SEATS]; } ScarSeatBlock;
static ScarSeatBlock *scar_seat_blocks;
static ScarTaskSeat *scar_seats_free;
static pthread_mutex_t scar_seats_mu = PTHREAD_MUTEX_INITIALIZER;

static void scar_seat_take(TaskContext *ctx) {
    pthread_mutex_lock(&scar_seats_mu);
    if (!scar_seats_free) {
        ScarSeatBlock *b = calloc(1, sizeof *b);
        if (!b) {
            fputs(SCAR_TR("SCAR: out of memory launching a task\n", "SCAR: sin memoria para lanzar una tarea\n"), stderr);
            exit(1);
        }
        b->next = scar_seat_blocks;
        scar_seat_blocks = b;
        for (int i = SCAR_SEATS - 1; i >= 0; i--) {
            b->seats[i].next = scar_seats_free;
            scar_seats_free = &b->seats[i];
        }
    }
    ScarTaskSeat *seat = scar_seats_free;
    scar_seats_free = seat->next;
    pthread_mutex_unlock(&scar_seats_mu);
    seat->ctx = ctx;
    ctx->seat = seat;
    atomic_fetch_add_explicit(&seat->state, 1, memory_order_release);   // the task itself
}

// The task of a handle, that does not go until scar_task_unpin; NULL if it is already gone.
static TaskContext *scar_task_pin(TaskHandle h) {
    uint64_t s = atomic_load_explicit(&h.seat->state, memory_order_relaxed);
    do {
        if ((uint32_t)(s >> 32) != h.turn || (uint32_t)s == 0) return NULL;
    } while (!atomic_compare_exchange_weak_explicit(&h.seat->state, &s, s + 1, memory_order_acquire, memory_order_relaxed));
    return h.seat->ctx;
}

static void scar_ctx_free(TaskContext *ctx);
static void scar_task_unpin(TaskContext *ctx) {
    ScarTaskSeat *seat = ctx->seat;
    uint64_t s = atomic_load_explicit(&seat->state, memory_order_relaxed), after;
    do {   // the last one out leaves the seat for the next turn
        after = (uint32_t)s == 1 ? (uint64_t)((uint32_t)(s >> 32) + 1u) << 32 : s - 1;
    } while (!atomic_compare_exchange_weak_explicit(&seat->state, &s, after, memory_order_acq_rel, memory_order_relaxed));
    if ((uint32_t)s != 1) return;
    scar_ctx_free(ctx);
    pthread_mutex_lock(&scar_seats_mu);
    seat->next = scar_seats_free;
    scar_seats_free = seat;
    pthread_mutex_unlock(&scar_seats_mu);
}

__attribute__((unused))
static void scar_task_unpin_slot(void *slot) { scar_task_unpin(*(TaskContext **)slot); }

__attribute__((unused))
static TaskHandle scar_task_handle(TaskContext *ctx) {
    uint64_t s = atomic_load_explicit(&ctx->seat->state, memory_order_relaxed);
    return (TaskHandle){ ctx->seat, ctx->name, (uint32_t)(s >> 32) };
}

// Below this many children it is not worth looking for the ones that ended
#ifndef SCAR_SWEEP_MIN
#define SCAR_SWEEP_MIN 64
#endif
static TaskContext* scar_ctx_new(const char *name, TaskContext *parent) {
    TaskContext *ctx = malloc(sizeof(TaskContext));
    ctx->name = name;
    ctx->rand_seed = SCAR_RAND_CHILD_SEED();  // on the parent's thread
    atomic_init(&ctx->cancelled, 0);
    atomic_init(&ctx->panicked, 0);
    atomic_init(&ctx->joined, 0);
    atomic_init(&ctx->completed, 0);
    atomic_init(&ctx->finished, 0);
    pthread_mutex_init(&ctx->injected_lock, NULL);
    ctx->injected_slots = NULL;  // see TaskContext
    ctx->inject = NULL;
    ctx->panic_msg = NULL;
    ctx->free_retval = NULL;
    atomic_init(&ctx->parent, parent);
    ctx->first_child = ctx->last_child = NULL;
    ctx->n_children = 0;
    ctx->sweep_at = SCAR_SWEEP_MIN;
    ctx->prev = ctx->next = NULL;
    ctx->alone = 0;
    ctx->lent = 0;
    scar_seat_take(ctx);
    pthread_mutex_init(&ctx->children_mu, NULL);
    pthread_mutex_init(&ctx->wait_lock, NULL);
    ctx->wait_mu = NULL;
    ctx->wait_cond = NULL;
    pthread_mutex_init(&ctx->done_mu, NULL);
    scar_cond_init_mono(&ctx->done_cond);
    ctx->done = 0;
    pthread_mutex_init(&ctx->sleep_mu, NULL);
    scar_cond_init_mono(&ctx->sleep_cond);
    scar_arena_init(&ctx->arena);
    ctx->retval_fiber = NULL;
    atomic_init(&ctx->fiber_finished, 0);
    return ctx;
}

// A text built from three parts, stored only once per combination and never
// released (it lives as long as the program): the Errs of inject_chan on an unnamed
// Task<T> carry the task's name, which is only known at run time, and a
// Result keeps its text without copying it.
typedef struct ScarFixedText { struct ScarFixedText *sig; char text[]; } ScarFixedText;
static ScarFixedText *scar_texts_fixed = NULL;
static pthread_mutex_t scar_texts_fixed_mu = PTHREAD_MUTEX_INITIALIZER;
__attribute__((unused))
static const char *scar_text_pinned(const char *a, const char *b, const char *c) {
    size_t la = strlen(a), lb = strlen(b), lc = strlen(c);
    pthread_mutex_lock(&scar_texts_fixed_mu);
    for (ScarFixedText *t = scar_texts_fixed; t; t = t->sig) {
        if (strncmp(t->text, a, la) == 0 && strncmp(t->text + la, b, lb) == 0
                && strcmp(t->text + la + lb, c) == 0) {
            pthread_mutex_unlock(&scar_texts_fixed_mu);
            return t->text;
        }
    }
    ScarFixedText *t = malloc(sizeof(ScarFixedText) + la + lb + lc + 1);
    const char *r = SCAR_TR("inject_chan: out of memory", "inject_chan: sin memoria");
    if (t) {
        memcpy(t->text, a, la);
        memcpy(t->text + la, b, lb);
        memcpy(t->text + la + lb, c, lc + 1);
        t->sig = scar_texts_fixed;
        scar_texts_fixed = t;
        r = t->text;
    }
    pthread_mutex_unlock(&scar_texts_fixed_mu);
    return r;
}

static void scar_panic(const char *fmt, ...) __attribute__((noreturn));
static _Atomic int scar_threads_live;

// Starts the task: a system thread (SCAR_TASKS=threads) or a scheduler
// fiber (lightweight). If that is not possible (no threads or no memory for the
// stack), the task is left as finished without running (so no join and no
// cleanup of the parent waits for it) and it is a panic of whoever spawned it, with the
// cause: before, pthread_create failed silently and the join said "probable
// deadlock" after 8 s.
static void scar_task_spawn(TaskContext *ctx, void *(*fn)(void *), void *args) {
    int rc = 0;
#ifdef SCAR_SCHEDULER
    if (scar_lightweight) {
        ScarFiber *f = scar_fiber_new(fn, args, ctx);
        // the new task stays as "next_up" on this same worker (like Go's
        // runnext): a spawn followed by join runs without crossing cores.
        // If the parent keeps working, the child goes to the queue with the next
        // spawn or when the parent yields the turn, and then another worker takes it.
        if (f) { scar_ready(f, 1); return; }
        rc = errno ? errno : ENOMEM;
    } else
#endif
    rc = scar_thread_spawn(&ctx->thread, &ctx->stack, fn, args);
    if (rc == 0) return;
    atomic_fetch_sub(&scar_threads_live, 1);
    atomic_store(&ctx->joined, 1);
    atomic_store(&ctx->finished, 1);
    atomic_store(&ctx->fiber_finished, 1);
    pthread_mutex_lock(&ctx->done_mu);
    ctx->done = 1;
    pthread_mutex_unlock(&ctx->done_mu);
    free(args);
#ifdef SCAR_SCHEDULER
    if (scar_lightweight)
        scar_panic(SCAR_TR("could not spawn the task '%s': there is no memory for its stack (%s)", "no se pudo lanzar la tarea '%s': no hay memoria para su pila (%s)"),
                   ctx->name, strerror(rc));
#endif
    scar_panic(SCAR_TR("could not spawn the task '%s': the system gives no more threads (%s). "
               "Each task is a thread: the limit is ulimit -u; with "
               "SCAR_TASKS=light many tasks share few threads", "no se pudo lanzar la tarea '%s': el sistema no da más hilos (%s). "
               "Cada tarea es un hilo: el límite es ulimit -u; con "
               "SCAR_TASKS=light muchas tareas comparten pocos hilos"),
               ctx->name, strerror(rc));
}

// A task's fiber ended (it no longer runs on its stack): its result.
__attribute__((unused))
static void scar_task_fiber_done(void *task, void *result) {
    TaskContext *ctx = task;
    ctx->retval_fiber = result;
    atomic_store_explicit(&ctx->fiber_finished, 1, memory_order_release);
}

// The twin of pthread_join: waits until the task no longer runs (after
// scar_ctx_mark_done it has a few lines left) and gives its result.
static void scar_task_reap(TaskContext *ctx, void **retval) {
#ifdef SCAR_SCHEDULER
    if (scar_lightweight) {
        while (!atomic_load_explicit(&ctx->fiber_finished, memory_order_acquire)) scar_yield();
        *retval = ctx->retval_fiber;
        return;
    }
#endif
    pthread_join(ctx->thread, retval);
    scar_thread_stack_release(&ctx->stack);
}

// Last step of a task's wrapper (normal, panic or
// cancellation). Wakes up whoever is in join() on it.
static void scar_ctx_mark_done(TaskContext *ctx) {
    pthread_mutex_lock(&ctx->done_mu);
    ctx->done = 1;
    scar_cond_broadcast(&ctx->done_cond);
    pthread_mutex_unlock(&ctx->done_mu);
}

// Lets go of a child that already ended and was joined or reaped. Only the parent does it: nobody else
// takes tasks out of its list. A task that fails walks it (scar_cancel_siblings), so first it leaves the list.
static void scar_ctx_forget(TaskContext *child) {
    TaskContext *parent = child->parent;
    pthread_mutex_lock(&parent->children_mu);
    if (child->prev) child->prev->next = child->next; else parent->first_child = child->next;
    if (child->next) child->next->prev = child->prev; else parent->last_child = child->prev;
    parent->n_children--;
    pthread_mutex_unlock(&parent->children_mu);
    atomic_store(&child->parent, NULL);
    scar_task_unpin(child);
}

static void scar_task_reap_alone(TaskContext *ctx) {
    void *retval = NULL;
    scar_task_reap(ctx, &retval);
    if (retval && ctx->free_retval) ctx->free_retval(retval);   // nobody else is going to see it
}

// The children that nobody is going to let go of before the parent ends: the ones launched without keeping
// their handle, and the ones joined by another task. Not the ones with a handle and no join, that may come.
static void scar_ctx_sweep(TaskContext *parent) {
    for (TaskContext *c = parent->first_child, *next; c; c = next) {
        next = c->next;   // only this thread changes the list
        if (c->lent) continue;
        if (!atomic_load(&c->joined)) {
            if (!c->alone) continue;
            pthread_mutex_lock(&c->done_mu);
            int done = c->done;
            pthread_mutex_unlock(&c->done_mu);
            if (!done) continue;
            atomic_store(&c->joined, 1);
            scar_task_reap_alone(c);
        }
        scar_ctx_forget(c);
    }
    // twice the ones left: walking them costs the same per launch however many there are
    parent->sweep_at = parent->n_children * 2 > SCAR_SWEEP_MIN ? parent->n_children * 2 : SCAR_SWEEP_MIN;
}

static void scar_ctx_add_child(TaskContext *parent, TaskContext *child) {
    if (parent->n_children >= parent->sweep_at) scar_ctx_sweep(parent);
    pthread_mutex_lock(&parent->children_mu);
    child->prev = parent->last_child;
    if (parent->last_child) parent->last_child->next = child; else parent->first_child = child;
    parent->last_child = child;
    parent->n_children++;
    pthread_mutex_unlock(&parent->children_mu);
}

// Frees a TaskContext when the last one using it leaves (scar_task_unpin). By then its thread has already
// ended (whoever joined or reaped it waited for that) and its own children were let go by its own
// scar_cancel_children: nobody else can touch it after this.
static void scar_ctx_free(TaskContext *ctx) {
    pthread_mutex_destroy(&ctx->children_mu);
    pthread_mutex_destroy(&ctx->wait_lock);
    pthread_mutex_destroy(&ctx->injected_lock);
    pthread_mutex_destroy(&ctx->done_mu);
    scar_cond_destroy(&ctx->done_cond);
    pthread_mutex_destroy(&ctx->sleep_mu);
    scar_cond_destroy(&ctx->sleep_cond);
    free(ctx->injected_slots);  // NULL if the task has no 'accepts'
    free(ctx->panic_msg);
    free(ctx);
}

// Single entry point to cancel a TaskContext (used by
// scar_cancel_siblings, scar_cancel_children and the timeout of
// scar_join_wait): besides setting 'cancelled', if that ctx
// is blocked RIGHT NOW in a scar_cond_wait() without timeout of
// scar_chan_send_*/recv_* (see wait_mu/wait_cond in TaskContext), it
// wakes it up at once instead of leaving it asleep until another
// send()/recv()/close() on that same channel wakes it on its own
// (which might never happen -- there is no longer a 200us backup deadline).
//
// The lock+broadcast+unlock below is done first under wait_lock (to
// read wait_mu/wait_cond safely) and then under the channel's own mutex
// pointed to by wait_mu (POSIX requirement for
// scar_cond_broadcast() to be guaranteed to wake whoever is in
// scar_cond_wait() on that same mutex/cond pair -- broadcasting without
// holding the mutex is a classic "lost signal" race).
// If the ctx is not blocked on any channel (wait_mu NULL, the common
// case), this is just the atomic_store from before plus a small lock/unlock
// of wait_lock that never has real contention.
// (a real race condition found by TSan in
// prototipo_router_verificado, 1 in ~40 runs): before, wait_mu/wait_cond
// were read under wait_lock, wait_lock was RELEASED and only
// then the channel's mutex was taken. In that gap the cancelled
// task could wake up, unregister, unwind and free the
// channel (decref): use-after-free on its mutex/condvar. Now
// wait_lock is held while signaling: the task cannot
// unregister (it needs wait_lock), so it cannot get to
// free the channel in between. The channel's mutex is taken with trylock:
// the task takes mu -> wait_lock when registering, and blocking here on
// wait_lock -> mu would be a lock-order deadlock. If it is
// busy, everything is released and retried.
static void scar_cancel_notify(TaskContext *ctx) {
    atomic_store(&ctx->cancelled, 1);
    for (;;) {
        pthread_mutex_lock(&ctx->wait_lock);
        pthread_mutex_t *mu = ctx->wait_mu;
        ScarCond *cond = ctx->wait_cond;
        if (!mu || !cond) {
            pthread_mutex_unlock(&ctx->wait_lock);
            return;
        }
        if (pthread_mutex_trylock(mu) == 0) {
            scar_cond_broadcast(cond);
            pthread_mutex_unlock(mu);
            pthread_mutex_unlock(&ctx->wait_lock);
            return;
        }
        pthread_mutex_unlock(&ctx->wait_lock);
        struct timespec wait = { .tv_sec = 0, .tv_nsec = 1000 };
        nanosleep(&wait, NULL);
    }
}

// "nursery" semantics: when 'ctx' panics, it immediately cancels
// its siblings (the other children of the same parent) -- there is no
// need to wait for the parent to end or to join() to stop
// working in vain.
static void scar_cancel_siblings(TaskContext *ctx) {
    if (!ctx->parent) return;
    TaskContext *parent = ctx->parent;
    pthread_mutex_lock(&parent->children_mu);
    for (TaskContext *sib = parent->first_child; sib; sib = sib->next)
        if (sib != ctx) scar_cancel_notify(sib);
    pthread_mutex_unlock(&parent->children_mu);
}

// structured concurrency: when 'ctx' ends (for whatever reason),
// its children still alive without join() are cancelled and reaped here --
// they are never left orphaned working without supervision (see run_main()/
// spawn_task() in the interpreter).
static void scar_cancel_children(TaskContext *ctx) {
    pthread_mutex_lock(&ctx->children_mu);
    for (TaskContext *kid = ctx->first_child; kid; kid = kid->next) scar_cancel_notify(kid);
    pthread_mutex_unlock(&ctx->children_mu);
    for (TaskContext *kid = ctx->first_child; kid; kid = kid->next) {
        int expected = 0;
        // if it fails, someone joined it, and its result is its responsibility
        if (atomic_compare_exchange_strong(&kid->joined, &expected, 1)) scar_task_reap_alone(kid);
    }
    while (ctx->first_child) scar_ctx_forget(ctx->first_child);
}

// Deliberately NOT inline: it is the cold path (only taken when
// there really is something to cancel), so taking it out of the body of
// scar_cancel_check() keeps it small -- see the comment
// below on why that matters for the loop that calls it.
// Registry of the thread's live owners. Cancelling or panicking
// unwinds with siglongjmp up to the task's wrapper, and that skips
// the free() calls the codegen emits when closing each scope: every str/Vec/Map
// (and the fields of the arena's structs) that was alive was lost.
// Now each owner registers when born (address of its variable +
// how to release it) and unregisters when it dies (free, move, end of its scope;
// a return truncates the registry to what it had on entering the function).
// Before the siglongjmp, scar_live_release() releases everything registered,
// still from the deepest point, with all the frames alive.
@@LIVE_RUNTIME_C@@
static __attribute__((noinline)) void scar_cancel_unwind(void) {
    TaskContext *ctx = __scar_ctx;
    if (ctx) {
        scar_live_release();
        siglongjmp(ctx->panic_env, 2);
    }
}

// the safepoint: called on the back-edge of each loop, in
// the prologue of each task's thread, and in the prologue of each normal
// `fn` (covers recursion without loops). Never anywhere
// else.
//
// 'static inline': measured with Vec push/pop (16M iterations among 4
// tasks), gcc -O2 did not
// unroll the caller's loop when this check was a real
// out-of-line call -- even checking every 256 rounds instead of every
// one (see the comment in WhileStmt/WhileLetStmt further above),
// a real 'call' in the middle of the loop is enough for the compiler
// to treat everything that follows as opaque and not reorder/unroll
// around it. The body of this function is just a TLS read +
// comparison + a rarely taken branch (to the cold path above,
// which stays out of line on purpose) -- small on purpose so
// that 'inline' is a realistic suggestion, not just cosmetic.
static inline void scar_cancel_check(void) {
    TaskContext *ctx = __scar_ctx;
    if (ctx && atomic_load(&ctx->cancelled)) scar_cancel_unwind();
}

// Global progress of the program (twin of _PROGRESS in interpreter.py):
// every safepoint of real work (loop back-edge every 256 rounds,
// fn/task prologue, sleep step) increments it. scar_join_wait only
// declares 'probable deadlock' if NO task advanced during
// SCAR_JOIN_TIMEOUT_SECONDS in a row. Blocked waits (channel,
// join, I/O) use plain scar_cancel_check and do not count.
// The hot safepoints (loops, prologues) count in the thread's own
// counter and publish to the global one every 64: a global counter
// touched on every call was contended among threads (46_ took 1.16x).
// The rare events (passing a message, sleeping) always publish.
static _Atomic unsigned long scar_progress = 0;
// How many tasks are in sleep() right now. sleep() sleeps in one go (not
// in steps that count as progress), so join() considers there is progress while
// some task sleeps (it will wake up by itself).
static _Atomic int scar_sleeping = 0;
// scar_progress_local: in ScarThread (tls.c)
static inline void scar_mark_progress(void) {
    atomic_fetch_add_explicit(&scar_progress, 1, memory_order_relaxed);
}
static inline void scar_safepoint(void) {
    if ((++scar_progress_local & 0x3Fu) == 0) {
        scar_mark_progress();
#ifdef SCAR_SCHEDULER
        // with lightweight tasks nobody takes the thread away from a task that does not wait:
        // in a long loop, it yields the turn now and then if there are other ready ones
        // (and if a deadline expired -another task's sleep- and nobody else is going to
        // see it: deadlines fire when looking for work. Without this, a task
        // that never waits left the one that did a sleep asleep forever:
        // 39_cancellation_during_send filled the memory.)
        // a task waiting as "next_up" while this one keeps working: to the
        // queue and let another worker take it (see scar_release_next_old); that
        // time the turn is not yielded, to give the other one time to steal it
        int released = scar_lightweight && scar_release_next_old();
        if (!released && scar_lightweight && (scar_progress_local & 0xFFFu) == 0
            && (scar_has_others() || scar_deadline_expired())) scar_yield();
        // main is waiting for worker 0 (the only one where it runs): do not make it
        // wait 4096 safepoints, which shows in a window
        else if (!released) scar_yield_to_main();
#endif
    }
    scar_cancel_check();
}

// A CERTAIN deadlock on channels. How many
// tasks are alive (main included) and how many are stuck waiting on a
// channel or a join(). If all of them wait, none sleeps and nothing advances in
// two consecutive rounds of 250 ms, none will ever be able to go on: the
// send()/recv() that notices it panics instead of hanging forever.
// A task that sleeps, reads the network or the keyboard, or runs code, does not
// count as waiting: there are no false positives. Twin of
// _ChanWait in interpreter.py.
static _Atomic int scar_threads_live = 1;  // declared above (scar_task_spawn)
static _Atomic int scar_threads_waiting = 0;
// Spinning before sleeping on a channel: before really going to sleep, the task
// checks for a while whether a message arrived (or room was freed). The while is measured in
// time, not in rounds: a CPU pause lasts very differently depending on the
// processor (measured: on a Ryzen the budget in pauses ran out almost
// instantly and the spin stopped being useful). SCAR_SPIN_US is the maximum, in
// microseconds (0 = no spinning, the old behavior); it is read once.
// Each channel adjusts its own budget within that maximum (see
// scar_spin_adjust). Measure it with scripts/measure_channels.py.
#ifndef SCAR_SPIN_DEFAULT_US
#define SCAR_SPIN_DEFAULT_US 20
#endif
static int scar_spin_us(void) {
    static _Atomic int us = -1;
    int v = atomic_load_explicit(&us, memory_order_relaxed);
    if (v < 0) {
        const char *e = scar_getenv_checked("SCAR_SPIN_US", "SCAR_GIRO");
        v = e ? atoi(e) : SCAR_SPIN_DEFAULT_US;
        if (v < 0) v = 0;
        if (v > 1000000) v = 1000000;   // at most 1 s
        atomic_store_explicit(&us, v, memory_order_relaxed);
    }
    return v;
}
static inline long long scar_now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (long long)t.tv_sec * 1000000000LL + t.tv_nsec;
}
// Spinning only helps if there is a free core for whoever is going to send the message:
// with more live threads than cores, the one spinning steals the processor from exactly
// that thread (measured: muchos_a_uno and pool got worse on a 2-core machine).
static int scar_cores(void) {
    static _Atomic int n = 0;
    int v = atomic_load_explicit(&n, memory_order_relaxed);
    if (v <= 0) {
        long c = sysconf(_SC_NPROCESSORS_ONLN);
        v = c > 0 ? (int)c : 1;
        atomic_store_explicit(&n, v, memory_order_relaxed);
    }
    return v;
}
static inline int scar_worth_spinning(void) {
    if (scar_spin_us() <= 0) return 0;
    if (atomic_load_explicit(&scar_threads_live, memory_order_relaxed) > scar_cores()) return 0;
#ifdef SCAR_SCHEDULER
    // with lightweight tasks, also only if this worker has no other ready
    // task: if it has one (the partner of a round trip, which just became
    // "next_up"), going to sleep and letting it run here costs less than spinning.
    // Without another ready one, the missing one is running on another core (several
    // producers and consumers): there spinning for a moment wins, as with threads.
    if (scar_lightweight) return !scar_has_others();
#endif
    return 1;
}
// while it spins a ready task may be left on its worker: it stops spinning
static inline int scar_stop_spinning(void) {
#ifdef SCAR_SCHEDULER
    return scar_lightweight && scar_has_others();
#else
    return 0;
#endif
}
// A channel's spin budget (in nanoseconds) learns from what happened:
// if the spin helped (something arrived while spinning) it doubles, up to SCAR_SPIN_US;
// if it did not help (it had to sleep anyway) it drops by half, down to a minimum of
// 10 µs. The minimum has to be bigger than what it takes to wake a sleeping
// thread: with 1 µs, a round trip that once fell into «both are asleep»
// stayed there forever (each reply took as long as waking the
// other one, more than the spin, so the spin failed and the budget did not go up:
// measured on 12 cores, runs of 0.3 µs and of 1-4 µs depending on how it started).
// With 10 µs, the one waiting gets to see the reply of the one that woke up and the
// round trip goes back to the fast mode by itself. Only the waiters write it,
// and only if it changes: the sender pays nothing, and in the fast mode (budget
// at the maximum) nobody writes that cache line.
//
// The two stable states only happen when waiting for a message (recv). When
// waiting for room in a full channel (send) the minimum is 1 µs, with a separate
// budget: with 10 µs, eight producers spinning on a full channel took the
// processor away from the consumer (measured: muchos_a_uno 8.7 % slower).
#define SCAR_SPIN_MIN_NS 10000
#define SCAR_SPIN_MIN_SEND_NS 1000
static inline void scar_spin_adjust(_Atomic int32_t *budget, int helped, long long min_ns) {
    int32_t v = atomic_load_explicit(budget, memory_order_relaxed);
    long long max_v = (long long)scar_spin_us() * 1000;
    if (max_v > 2000000000LL) max_v = 2000000000LL;
    long long min_v = max_v < min_ns ? max_v : min_ns;
    long long new_v = helped ? (long long)v * 2 : v / 2;
    if (new_v > max_v) new_v = max_v;
    if (new_v < min_v) new_v = min_v;
    if (new_v != v) atomic_store_explicit(budget, (int32_t)new_v, memory_order_relaxed);
}
static inline void scar_cpu_pause(void) {
#if defined(__x86_64__) || defined(__i386__)
    __builtin_ia32_pause();
#elif defined(__aarch64__)
    __asm__ __volatile__("yield");
#endif
}

// A channel wait (send to a full one, recv from an empty one). The first two
// fields belong to the deadlock confirmation; the rest, to the list of those
// waiting in threads mode (below). The codegen builds it with {~0UL, 0}: the rest at 0.
typedef struct ScarWait {
    unsigned long seen;
    int quiet;
    ScarCond *cv;
    pthread_mutex_t *mu;
    struct ScarWait *prev, *sig;
    int watch;  // it was woken up to volunteer as the watchdog
} ScarWait;

// Deadlock in threads mode (SCAR_TASKS=threads), event driven. Before, each thread that
// was waiting woke up every 250 ms to check whether everyone was stuck: with
// 10,000 waiting that was 40,000 wakeups per second, each one fighting over the
// lock of its channel, and the system did nothing else. Now only ONE watches:
// the one that, when starting to wait, sees that everyone is already waiting (scar_threads_waiting
// >= scar_threads_live). That one waits with a 250 ms deadline and confirms as always
// (two consecutive deadlines without progress, nobody sleeping, everyone waiting); if it is
// confirmed, it is the one that reports the deadlock. The others wait without a deadline: they are
// woken only by a message, a free slot, a cancellation or the handoff. If
// everyone ends up waiting because a task ENDED (and nobody started waiting
// afterwards), the one that ends wakes one from the list so it volunteers as
// watchdog (scar_watchdog_handoff). With few threads it is the same as before; with thousands,
// nobody wakes up by the clock except the watchdog.
#define SCAR_WAIT_DEADLINE_NS 250000000LL
static _Atomic int scar_watchdog = 0;          // 1 if someone is watching
static pthread_mutex_t scar_watchdog_mu = PTHREAD_MUTEX_INITIALIZER;
static ScarWait *scar_watchdog_head = NULL;   // those waiting without a deadline

static int scar_all_wait(void) {
    return atomic_load(&scar_sleeping) == 0
        && atomic_load(&scar_threads_waiting) >= atomic_load(&scar_threads_live);
}

// When everyone ends up waiting with nobody watching (a task that
// ends leaves it like that), wakes one from the list: it starts waiting again and, on
// seeing that everyone waits, takes over the watch. Its channel's lock is tried with
// trylock (whoever holds it may be waiting on scar_watchdog_mu to leave the
// list): if it cannot, everything is released and retried.
static void scar_watchdog_handoff(void) {
    for (;;) {
        if (!scar_all_wait() || atomic_load(&scar_watchdog) != 0) return;
        pthread_mutex_lock(&scar_watchdog_mu);
        ScarWait *e = scar_watchdog_head;
        if (!e) { pthread_mutex_unlock(&scar_watchdog_mu); return; }
        if (pthread_mutex_trylock(e->mu) == 0) {
            // while it is in the list it cannot leave its wait: its channel is alive
            e->watch = 1;
            scar_cond_broadcast(e->cv);
            pthread_mutex_unlock(e->mu);
            pthread_mutex_unlock(&scar_watchdog_mu);
            return;
        }
        pthread_mutex_unlock(&scar_watchdog_mu);
        struct timespec wait = { .tv_sec = 0, .tv_nsec = 1000 };
        nanosleep(&wait, NULL);
    }
}

static int scar_wait_cond(ScarCond *cv, pthread_mutex_t *mu, ScarWait *e) {
    atomic_fetch_add(&scar_threads_waiting, 1);
    int stuck = 0;
#ifdef SCAR_SCHEDULER
    // with lightweight tasks the wait has no deadline: the deadlock is seen by the
    // scheduler (scar_detect_deadlock), which wakes one as stuck
    if (scar_lightweight && scar_fiber_current()) {
        if (scar_cond_timedwait(cv, mu, NULL) == SCAR_STUCK) stuck = 1;
        atomic_fetch_sub(&scar_threads_waiting, 1);
        return stuck;
    }
#endif
    int free_flag = 0;
    if (scar_all_wait() && atomic_compare_exchange_strong(&scar_watchdog, &free_flag, 1)) {
        // the watchdog: waits with a deadline and confirms
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);  // the channel condvars use the default clock
        ts.tv_nsec += (long)SCAR_WAIT_DEADLINE_NS;
        if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
        if (scar_cond_timedwait(cv, mu, &ts) == ETIMEDOUT) {
            unsigned long p = atomic_load_explicit(&scar_progress, memory_order_relaxed);
            if (p == e->seen && scar_all_wait()) {
                if (++e->quiet >= 2) stuck = 1;
            } else {
                e->quiet = 0;
                e->seen = p;
            }
        } else {
            e->quiet = 0;  // something real woke it up
        }
        atomic_store(&scar_watchdog, 0);
    } else {
        // without a deadline: woken by a message, a free slot, a cancellation or
        // the handoff. It signs up under its lock (it holds it: nobody can
        // wake it before it is waiting).
        e->cv = cv;
        e->mu = mu;
        e->watch = 0;
        pthread_mutex_lock(&scar_watchdog_mu);
        e->prev = NULL;
        e->sig = scar_watchdog_head;
        if (scar_watchdog_head) scar_watchdog_head->prev = e;
        scar_watchdog_head = e;
        pthread_mutex_unlock(&scar_watchdog_mu);
        scar_cond_timedwait(cv, mu, NULL);
        pthread_mutex_lock(&scar_watchdog_mu);
        if (e->prev) e->prev->sig = e->sig; else scar_watchdog_head = e->sig;
        if (e->sig) e->sig->prev = e->prev;
        pthread_mutex_unlock(&scar_watchdog_mu);
        e->quiet = 0;
        e->seen = ~0UL;
    }
    atomic_fetch_sub(&scar_threads_waiting, 1);
    return stuck;
}

static void scar_panic_own(char *buf) __attribute__((noreturn));
// A launch of a gpu fn adds where it was (gpu_launch.c); NULL without one.
static char *(*scar_panic_where)(char *msg);
// gcc 13 with -fsanitize=undefined warns "null format string" in the vsnprintf calls
// below (a false positive of -Wformat-truncation: without UBSan it does not show up, and fmt
// is never NULL); it is turned off only here, same as in scar_aprintf.
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wformat-truncation"
#endif
static void scar_panic(const char *fmt, ...) {
    // without a cap (before, buf[256] cut the message). Measures, reserves
    // just enough and hands the block to scar_panic_own.
    va_list ap, ap2;
    char probe_buf[1];
    va_start(ap, fmt);
    va_copy(ap2, ap);
    int n = vsnprintf(probe_buf, sizeof probe_buf, fmt, ap);
    va_end(ap);
    if (n < 0) n = 0;
    char *buf = malloc((size_t)n + 1);
    if (!buf) { fputs(SCAR_TR("[PANIC] out of memory for the message\n", "[PANIC] sin memoria para el mensaje\n"), stderr); exit(1); }
    vsnprintf(buf, (size_t)n + 1, fmt, ap2);
    va_end(ap2);
    scar_panic_own(buf);
}
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic pop
#endif

// The panic with a message already built on the heap (malloc), which it
// takes ownership of: with ctx the context keeps it; without ctx it is freed
// before exiting. Also used by the user's panic(...) (without copying the
// message to the stack: a variable length array with a very long text
// could overflow the task's stack).
static void scar_panic_own(char *buf) {
    if (scar_panic_where) buf = scar_panic_where(buf);
    buf = scar_panic_trail(buf);
    TaskContext *ctx = __scar_ctx;
    fflush(stdout);
#ifndef SCAR_LIBRARY  // in a library scar_error() gives it
    // main (the root context, without a parent) is named the same as without tasks
    if (!ctx || !ctx->parent)
        fprintf(stderr, SCAR_TR("[PANIC] main died: %s\n", "[PANIC] main murió: %s\n"), buf);
    else
        fprintf(stderr, SCAR_TR("[PANIC] the task '%s' died: %s\n", "[PANIC] la tarea '%s' murió: %s\n"), ctx->name, buf);
    fflush(stderr);
#endif
    if (ctx) {
        free(ctx->panic_msg);
        ctx->panic_msg = buf;  // the context is the owner
        atomic_store(&ctx->panicked, 1);
        scar_cancel_siblings(ctx);
        scar_live_release();
        siglongjmp(ctx->panic_env, 1);
    } else {
        free(buf);
        exit(1);
    }
}

// join() on a task that panicked re-raises that panic in whoever
// joins it -- if 'whoever' is another task, this becomes a
// panic of that task too, and keeps going up the chain.
static void scar_propagate_panic(TaskContext *child_ctx) {
    TaskContext *ctx = __scar_ctx;
    fflush(stdout);
#ifndef SCAR_LIBRARY  // in a library scar_error() gives it
    if (!ctx || !ctx->parent)
        fprintf(stderr, SCAR_TR("[PANIC] main died because its child '%s' panicked: %s\n", "[PANIC] main murió porque su hija '%s' panickeó: %s\n"),
            child_ctx->name, child_ctx->panic_msg ? child_ctx->panic_msg : "");
    else
        fprintf(stderr,
            SCAR_TR("[PANIC] the task '%s' died because its child '%s' panicked: %s\n", "[PANIC] la tarea '%s' murió porque su hija '%s' panickeó: %s\n"),
            ctx->name, child_ctx->name, child_ctx->panic_msg ? child_ctx->panic_msg : "");
    fflush(stderr);
#endif
    if (ctx) {
        atomic_store(&ctx->panicked, 1);
        free(ctx->panic_msg);
        ctx->panic_msg = strdup(child_ctx->panic_msg ? child_ctx->panic_msg : "");
        scar_cancel_siblings(ctx);
        scar_live_release();
        siglongjmp(ctx->panic_env, 1);
    } else {
        exit(1);
    }
}

// same default value as the interpreter's (_read_join_timeout_env in interpreter.py, 8 s):
// deliberately generous so as not to give false positives with the sleep() calls
// of the examples (up to ~3s). It is adjusted with
// '-DSCAR_JOIN_TIMEOUT_SECONDS=<value>' -- compile_file() always passes that flag,
// with the same value the interpreter reads from
// SCAR_JOIN_TIMEOUT; the literal below is only the
// fallback if someone compiles the generated .c by hand, without going through cli.py.
#ifndef SCAR_JOIN_TIMEOUT_SECONDS
#define SCAR_JOIN_TIMEOUT_SECONDS 8.0
#endif

static double scar_monotonic_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

// join() aware of the cancellation of whoever waits (a cascade
// of more than one level): instead of a blind pthread_join(), it waits in
// short steps checking at each step whether whoever is doing join() was
// cancelled meanwhile -- if so, scar_cancel_check() unwinds
// and this function never returns. If the joined task panicked,
// it re-raises that panic here.
//
// Deadlock timeout (copied from join_task()/ScarDeadlock in
// interpreter.py): if the child did not end within SCAR_JOIN_TIMEOUT_SECONDS,
// this is NOT proof that there is a deadlock (undecidable in general) --
// it is a timeout that says "this took too long, something is wrong". The child
// is cancelled (best-effort, it gets up to 1s to react at its own
// safepoint) and it is reported via scar_panic(), which makes THIS join()
// become a panic of whoever is waiting -- same mechanism as
// any other panic, we never hang silently.
// Waits until the child ends and leaves in *out what it returned (NULL if it did not get to the end): what
// a join() and the end of a 'lend' have in common. 0 if another join() got it first.
static int scar_child_wait(TaskContext *child_ctx, void **out) {
    // Waits on the child's 'done' condvar (see
    // scar_ctx_mark_done) instead of polling pthread_tryjoin_np every
    // 200us -- before, main woke up ~4000 times per second while
    // waiting. It registers in wait_mu/wait_cond like a channel recv(),
    // so scar_cancel_notify() wakes it up if it is cancelled. The wait
    // has a cap (a quarter of the deadline, at most 1 s) only to check the
    // program's progress: the 'probable deadlock' deadline is counted
    // from the last time some task advanced or while there is one
    // sleeping (scar_sleeping), same as before.
    double deadline = scar_monotonic_now() + SCAR_JOIN_TIMEOUT_SECONDS;
    unsigned long seen = atomic_load_explicit(&scar_progress, memory_order_relaxed);
    double slice_t = SCAR_JOIN_TIMEOUT_SECONDS / 4.0;
    if (slice_t > 1.0) slice_t = 1.0;
    TaskContext *self_f = __scar_ctx;
    scar_cancel_check();
    pthread_mutex_lock(&child_ctx->done_mu);
    while (!child_ctx->done) {
        double now_t = scar_monotonic_now();
        unsigned long now = atomic_load_explicit(&scar_progress, memory_order_relaxed);
        if (now != seen || atomic_load(&scar_sleeping) > 0) {
            // some task advanced (or sleeps, and will end by itself):
            // the deadline is counted from here
            seen = now;
            deadline = now_t + SCAR_JOIN_TIMEOUT_SECONDS;
        }
        if (now_t >= deadline) {
            pthread_mutex_unlock(&child_ctx->done_mu);
            scar_cancel_notify(child_ctx);
            struct timespec giveup = scar_abs_mono(1.0);
            pthread_mutex_lock(&child_ctx->done_mu);
            while (!child_ctx->done) {
                if (scar_cond_timedwait_k(&child_ctx->done_cond, &child_ctx->done_mu, &giveup, 1) == ETIMEDOUT) break;
            }
            int finished = child_ctx->done;
            pthread_mutex_unlock(&child_ctx->done_mu);
            int no = 0;
            if (finished && atomic_compare_exchange_strong(&child_ctx->joined, &no, 1)) scar_task_reap_alone(child_ctx);
            scar_panic(
                SCAR_TR("join() on '%s' did not finish after %.1fs - probable deadlock "
                "(task cancelled, the cause could not be confirmed)", "join() sobre '%s' no termino tras %.1fs - probable deadlock "
                "(tarea cancelada, no se pudo confirmar la causa)"),
                child_ctx->name, SCAR_JOIN_TIMEOUT_SECONDS);
        }
        double remaining_t = deadline - now_t;
        struct timespec until = scar_abs_mono(remaining_t < slice_t ? remaining_t : slice_t);
        if (self_f) {
            pthread_mutex_lock(&self_f->wait_lock);
            self_f->wait_mu = &child_ctx->done_mu;
            self_f->wait_cond = &child_ctx->done_cond;
            pthread_mutex_unlock(&self_f->wait_lock);
            // after registering: a cancellation before the
            // registration found nobody to wake up, it shows here
            if (atomic_load(&self_f->cancelled)) {
                pthread_mutex_lock(&self_f->wait_lock);
                self_f->wait_mu = NULL;
                self_f->wait_cond = NULL;
                pthread_mutex_unlock(&self_f->wait_lock);
                pthread_mutex_unlock(&child_ctx->done_mu);
                scar_cancel_unwind();
            }
        }
        atomic_fetch_add(&scar_threads_waiting, 1);  // Join() also waits
        // if with this join everyone ends up waiting and nobody is watching (the tasks
        // started waiting earlier, while this one was running), let someone watch:
        // otherwise only the join deadline would report the deadlock
        scar_watchdog_handoff();
        scar_cond_timedwait_k(&child_ctx->done_cond, &child_ctx->done_mu, &until, 1);
        atomic_fetch_sub(&scar_threads_waiting, 1);
        if (self_f) {
            pthread_mutex_lock(&self_f->wait_lock);
            self_f->wait_mu = NULL;
            self_f->wait_cond = NULL;
            pthread_mutex_unlock(&self_f->wait_lock);
        }
    }
    pthread_mutex_unlock(&child_ctx->done_mu);
    // the child already did its last step: this join is immediate
    int no = 0;
    if (!atomic_compare_exchange_strong(&child_ctx->joined, &no, 1)) return 0;
    scar_task_reap(child_ctx, out);
    return 1;
}

// The child did not get to the end: whoever waited for it does not go on either.
static void scar_child_check(TaskContext *child_ctx) {
    if (atomic_load(&child_ctx->panicked)) {
        scar_propagate_panic(child_ctx);
    } else if (!atomic_load(&child_ctx->completed)) {
        // The child never ran its body to the end: it did not panic
        // (that was already covered above) but it did not finish either -- it was
        // cancelled while in flight (typically by the
        // 'nursery' cascade of a sibling that panicked). 'retval'
        // is NULL/garbage in that case: there is no real i32/struct/Result
        // to return, so this can NOT be treated as a
        // successful join(). Instead of whoever calls .join() getting
        // that NULL and dereferencing it blindly, this join() becomes
        // a panic of whoever is waiting -- same mechanism
        // (scar_panic -> cascade to siblings -> siglongjmp) as
        // any other panic.
        scar_panic(
            SCAR_TR("join() on '%s' never completed -- it was cancelled before "
            "finishing (probably by the cascade of a sibling task "
            "that panicked)", "join() sobre '%s' nunca completo -- fue cancelada antes "
            "de terminar (probablemente por la cascada de una tarea "
            "hermana que panickeó)"),
            child_ctx->name);
    }
}

static void scar_joined_twice(const char *name) {
    scar_panic(
        SCAR_TR("join() called more than once on '%s' -- a task "
        "can only be joined once", "join() llamado más de una vez sobre '%s' -- una tarea "
        "solo puede joinearse una vez"),
        name);
}

static void* scar_join_wait(TaskHandle h) {
    // A second .join() on the same TaskHandle is not forbidden by the checker (a TaskHandle is not marked as
    // moved), and it is an error of the program: the first one took the result, and usually the task is gone.
    TaskContext *child_ctx = scar_task_pin(h);
    if (!child_ctx) scar_joined_twice(h.name);
    // a child of this same task goes only when this task lets go of it; one of another task (a handle that
    // was received) may go while this one waits, so it stays pinned until the end or until a panic
    int own = child_ctx->parent == __scar_ctx, base = scar_n_live;
    if (own) scar_task_unpin(child_ctx);
    else scar_live_push(&child_ctx, scar_task_unpin_slot, NULL);
    void *retval = NULL;
    if (atomic_load(&child_ctx->joined) || !scar_child_wait(child_ctx, &retval)) scar_joined_twice(h.name);
    scar_child_check(child_ctx);
    if (!own) {
        scar_live_drop(&child_ctx, base);
        scar_task_unpin(child_ctx);
    } else if (!child_ctx->lent) scar_ctx_forget(child_ctx);
    return retval;
}
