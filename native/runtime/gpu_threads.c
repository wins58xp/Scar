// The threads that share a launch that runs in the CPU (gpu_launch.c). They are made the first time a
// launch is worth it and g.close() ends them. A job is open while there is work left: the launcher
// opens it, works on it too and closes it, and only waits for the ones that got in. One that wakes up
// late finds it closed, so a machine with its cores busy does not make the launcher wait for a thread
// that did nothing.
// SCAR_GPU_THREADS=n: how many, with the launcher (by default, one per core; 1: only the launcher).
#include <pthread.h>
#include <stdatomic.h>
#include <time.h>
#include <unistd.h>
#define SCAR_GPUH_MAX 256
#define SCAR_GPUH_SPIN_NS 50000   // launches come one after another: wait awake a little before sleeping

static struct {
    pthread_mutex_t m;
    pthread_cond_t go, out;
    pthread_t th[SCAR_GPUH_MAX];
    char *stack[SCAR_GPUH_MAX];
    int want;          // how many with the launcher (0: not looked up)
    int made, tried;
    unsigned first;    // the turn when they were made
    int asleep, quit;
    int open;
    atomic_int inside;
    atomic_uint turn;  // changes with each job (and to end)
    void (*work)(void *arg, int who);   // who: 0 the launcher; the others, always the same number
    void *arg;
} scar_gpuh = { .m = PTHREAD_MUTEX_INITIALIZER, .go = PTHREAD_COND_INITIALIZER, .out = PTHREAD_COND_INITIALIZER };

static int64_t scar_gpuh_now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static inline void scar_gpuh_pause(void) {
#if defined(__x86_64__) || defined(__i386__)
    __asm__ volatile("pause");
#elif defined(__aarch64__)
    __asm__ volatile("yield");
#endif
}

static int scar_gpuh_count(void) {
    if (scar_gpuh.want) return scar_gpuh.want;
    long n = 0;
    const char *t = getenv("SCAR_GPU_THREADS");
    if (t) n = atol(t);
    if (n < 1) {
#if defined(__linux__) && defined(_GNU_SOURCE)
        scar_cores_read();
        n = scar_cores_n;
#endif
#ifdef _SC_NPROCESSORS_ONLN
        if (n < 1) n = sysconf(_SC_NPROCESSORS_ONLN);
#endif
    }
    scar_gpuh.want = n < 1 ? 1 : n > SCAR_GPUH_MAX ? SCAR_GPUH_MAX : (int)n;
    return scar_gpuh.want;
}

static void *scar_gpuh_thread(void *me) {
    int who = (int)(intptr_t)me;
    unsigned seen = scar_gpuh.first;
    for (;;) {
        int64_t until = scar_gpuh_now() + SCAR_GPUH_SPIN_NS;
        while (atomic_load_explicit(&scar_gpuh.turn, memory_order_relaxed) == seen && scar_gpuh_now() < until)
            for (int k = 0; k < 32; k++) scar_gpuh_pause();
        pthread_mutex_lock(&scar_gpuh.m);
        while (atomic_load_explicit(&scar_gpuh.turn, memory_order_relaxed) == seen) {
            scar_gpuh.asleep++;
            pthread_cond_wait(&scar_gpuh.go, &scar_gpuh.m);
            scar_gpuh.asleep--;
        }
        seen = atomic_load_explicit(&scar_gpuh.turn, memory_order_relaxed);
        int quit = scar_gpuh.quit, in = scar_gpuh.open;
        void (*work)(void *, int) = scar_gpuh.work;
        void *arg = scar_gpuh.arg;
        if (in) atomic_fetch_add_explicit(&scar_gpuh.inside, 1, memory_order_relaxed);
        pthread_mutex_unlock(&scar_gpuh.m);
        if (quit) return NULL;
        if (!in) continue;
        work(arg, who);
        if (atomic_fetch_sub_explicit(&scar_gpuh.inside, 1, memory_order_acq_rel) == 1) {
            pthread_mutex_lock(&scar_gpuh.m);
            pthread_cond_signal(&scar_gpuh.out);
            pthread_mutex_unlock(&scar_gpuh.m);
        }
    }
}

// The others start work(arg, who); the launcher does its part and then calls scar_gpuh_close.
static void scar_gpuh_open(void (*work)(void *, int), void *arg) {
    int want = scar_gpuh_count() - 1;
    pthread_mutex_lock(&scar_gpuh.m);
    if (!scar_gpuh.tried) {
        scar_gpuh.tried = 1;   // without more threads (a limit of the system), with the ones there are
        scar_gpuh.first = atomic_load_explicit(&scar_gpuh.turn, memory_order_relaxed);
        while (scar_gpuh.made < want
               && scar_thread_spawn(&scar_gpuh.th[scar_gpuh.made], &scar_gpuh.stack[scar_gpuh.made], scar_gpuh_thread,
                                    (void *)(intptr_t)(scar_gpuh.made + 1)) == 0)
            scar_gpuh.made++;
    }
    scar_gpuh.work = work;
    scar_gpuh.arg = arg;
    scar_gpuh.open = 1;
    atomic_fetch_add_explicit(&scar_gpuh.turn, 1, memory_order_relaxed);
    if (scar_gpuh.asleep) pthread_cond_broadcast(&scar_gpuh.go);
    pthread_mutex_unlock(&scar_gpuh.m);
}

static void scar_gpuh_close(void) {
    pthread_mutex_lock(&scar_gpuh.m);
    scar_gpuh.open = 0;
    pthread_mutex_unlock(&scar_gpuh.m);
    int64_t until = scar_gpuh_now() + SCAR_GPUH_SPIN_NS;
    while (atomic_load_explicit(&scar_gpuh.inside, memory_order_acquire) && scar_gpuh_now() < until)
        for (int k = 0; k < 32; k++) scar_gpuh_pause();
    if (!atomic_load_explicit(&scar_gpuh.inside, memory_order_acquire)) return;
    pthread_mutex_lock(&scar_gpuh.m);
    while (atomic_load_explicit(&scar_gpuh.inside, memory_order_acquire)) pthread_cond_wait(&scar_gpuh.out, &scar_gpuh.m);
    pthread_mutex_unlock(&scar_gpuh.m);
}

// g.close(): no job is open.
static void scar_gpuh_end(void) {
    pthread_mutex_lock(&scar_gpuh.m);
    scar_gpuh.quit = 1;
    atomic_fetch_add_explicit(&scar_gpuh.turn, 1, memory_order_relaxed);
    pthread_cond_broadcast(&scar_gpuh.go);
    pthread_mutex_unlock(&scar_gpuh.m);
    for (int k = 0; k < scar_gpuh.made; k++) {
        pthread_join(scar_gpuh.th[k], NULL);
        scar_thread_stack_release(&scar_gpuh.stack[k]);
    }
    scar_gpuh.made = scar_gpuh.tried = scar_gpuh.quit = 0;
}
