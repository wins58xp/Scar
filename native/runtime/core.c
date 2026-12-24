// pin_core(k) and pin_free_core(): the task that calls it stays on one
// processor core, so it does not jump from one to another and lose what it had in
// the cache (a parallel search like Lazy SMP).
//
// pin_core(k): the k-th of the cores the process may use (wrapping
// around if k is bigger). pin_free_core(): the first one that no
// other task or process has taken, and returns which one (0 to n - 1), or -1
// if none is left. For that each core has a lock file,
// /tmp/scar-nucleo-<n>.lock, with flock: the system releases it by itself when the
// process ends, even by a panic or a kill, so a core is never left
// taken by a dead process. This way 11 engines running at once,
// each in its own process, do not pile up on the same cores.
//
// With lightweight tasks (scheduler.c), the task first goes to a worker
// of its own (scar_pin_fiber: like main on worker 0, nobody steals it) and then the
// thread of that worker is pinned to the core. When the task ends, its
// core is released and the worker's thread may use all of them again
// (scar_on_finish_pinned). With SCAR_TASKS=threads the task's thread is pinned, and
// the core is released when that thread ends. Main and a program without tasks keep it
// until the process ends.
//
// It is a request: it does not change what the program computes, and in scar run it does
// nothing (pin_free_core gives -1).
#if defined(__linux__) && defined(_GNU_SOURCE)
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

// the CPU number of the q-th core the process may use, or -1
static int scar_core_cpu(int q) {
    scar_cores_read();
    if (scar_cores_n <= 0) return -1;
    q = (int)((((long long)q % scar_cores_n) + scar_cores_n) % scar_cores_n);
    for (int c = 0, seen = 0; c < CPU_SETSIZE; c++) {
        if (!CPU_ISSET(c, &scar_cores_all)) continue;
        if (seen++ == q) return c;
    }
    return -1;
}

static void scar_pin_thread(int32_t k) {
    int c = scar_core_cpu(k);
    if (c < 0) return;
    cpu_set_t one;
    CPU_ZERO(&one);
    CPU_SET(c, &one);
    // before pinning: the threads created afterwards get all of them again
    atomic_store_explicit(&scar_cores_any_pinned, 1, memory_order_release);
    sched_setaffinity(0, sizeof one, &one);   // 0: the calling thread
}

// the calling thread may use all the cores again
static __attribute__((unused)) void scar_release_thread(void) {
    scar_cores_read();
    if (scar_cores_n > 0) sched_setaffinity(0, sizeof scar_cores_all, &scar_cores_all);
}

// The cores this process took with pin_free_core: the lock file
// open and who holds it (the fiber, or the thread with SCAR_TASKS=threads).
// A small spin lock: the turn is never yielded while holding it.
static int scar_core_fd[CPU_SETSIZE];
static void *scar_core_owner[CPU_SETSIZE];
static atomic_int scar_core_mu;
static atomic_int scar_core_table_list;
static void scar_core_take_mu(void) {
    while (atomic_exchange_explicit(&scar_core_mu, 1, memory_order_acquire)) { }
}
static void scar_core_release_mu(void) {
    atomic_store_explicit(&scar_core_mu, 0, memory_order_release);
}
static void scar_core_table(void) {
    if (atomic_load_explicit(&scar_core_table_list, memory_order_acquire)) return;
    scar_core_take_mu();
    if (!atomic_load_explicit(&scar_core_table_list, memory_order_relaxed)) {
        for (int i = 0; i < CPU_SETSIZE; i++) scar_core_fd[i] = -1;
        atomic_store_explicit(&scar_core_table_list, 1, memory_order_release);
    }
    scar_core_release_mu();
}

// releases the core of `who` (if it has one): the flock and the file
static void scar_core_release_from(void *who) {
    scar_core_table();
    scar_core_take_mu();
    for (int c = 0; c < CPU_SETSIZE; c++) {
        if (scar_core_fd[c] >= 0 && scar_core_owner[c] == who) {
            close(scar_core_fd[c]);   // closing releases the flock
            scar_core_fd[c] = -1;
            scar_core_owner[c] = NULL;
        }
    }
    scar_core_release_mu();
}

#ifdef SCAR_SCHEDULER
// a pinned task ends (scheduler.c, on its worker's thread)
static void scar_core_end_of_fiber(void *f) {
    scar_core_release_from(f);
    scar_release_thread();
}
#endif

// with SCAR_TASKS=threads: when a task's thread ends, its core
static pthread_key_t scar_core_key;
static pthread_once_t scar_core_key_once = PTHREAD_ONCE_INIT;
static void scar_core_end_of_thread(void *who) { scar_core_release_from(who); }
static void scar_core_make_key(void) { pthread_key_create(&scar_core_key, scar_core_end_of_thread); }

// who asks: the fiber (lightweight tasks, except main) or the thread; *fiber = 1 if
// it is a fiber (scar_on_finish_pinned releases it)
static void *scar_core_who(int *fiber) {
#ifdef SCAR_SCHEDULER
    if (scar_lightweight && scar_me && scar_me->current && scar_me->current->anchored != 1) {
        *fiber = 1;
        return scar_me->current;
    }
#endif
    *fiber = 0;
    return (void *)(uintptr_t)pthread_self();
}

static int scar_pin_fiber_or_thread(int32_t k);

static int32_t scar_pin_core_free(void) {
    scar_cores_read();
    scar_core_table();
    int fiber;
    void *who = scar_core_who(&fiber);
    // does it already have one? (another call from the same task): that one
    for (int q = 0; q < scar_cores_n; q++) {
        int c = scar_core_cpu(q);
        scar_core_take_mu();
        int mine = c >= 0 && scar_core_fd[c] >= 0 && scar_core_owner[c] == who;
        scar_core_release_mu();
        if (mine) return q;
    }
    for (int q = 0; q < scar_cores_n; q++) {
        int c = scar_core_cpu(q);
        if (c < 0) break;
        scar_core_take_mu();
        int busy = scar_core_fd[c] >= 0;   // from another task of this process
        scar_core_release_mu();
        if (busy) continue;
        char path[64];
        snprintf(path, sizeof path, "/tmp/scar-nucleo-%d.lock", c);
        int fd = open(path, O_RDONLY | O_CREAT | O_CLOEXEC, 0644);
        if (fd < 0) continue;
        if (flock(fd, LOCK_EX | LOCK_NB) != 0) { close(fd); continue; }   // from another process
        scar_core_take_mu();
        if (scar_core_fd[c] >= 0) {   // another task of this process won
            scar_core_release_mu();
            close(fd);
            continue;
        }
        scar_core_fd[c] = fd;
        scar_core_owner[c] = who;
        scar_core_release_mu();
        // pin (this may yield the turn: without holding the lock)
        if (!scar_pin_fiber_or_thread(q)) {
            scar_core_release_from(who);
            continue;
        }
        if (!fiber) {
            pthread_once(&scar_core_key_once, scar_core_make_key);
            pthread_setspecific(scar_core_key, who);
        }
        return q;
    }
    return -1;
}
#else
static void scar_pin_thread(int32_t k) { (void)k; }
static __attribute__((unused)) void scar_release_thread(void) { }
static int scar_pin_fiber_or_thread(int32_t k);
static int32_t scar_pin_core_free(void) { return -1; }
#endif

// 1 if it got pinned (the task on its worker and the thread on core k)
static int scar_pin_fiber_or_thread(int32_t k) {
#ifdef SCAR_SCHEDULER
    // when a pinned task ends: release its core and its thread
#if defined(__linux__) && defined(_GNU_SOURCE)
    atomic_store(&scar_on_finish_pinned, scar_core_end_of_fiber);
#endif
    // 0: another task is already pinned to that worker, or there is only one worker:
    // the thread is not pinned (any other task would run there)
    if (scar_pin_fiber(k) == 0) return 0;
#endif
    scar_pin_thread(k);
    return 1;
}

static void scar_pin_core(int32_t k) { (void)scar_pin_fiber_or_thread(k); }
