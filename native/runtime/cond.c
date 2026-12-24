// ScarCond: the runtime's condvar (channels, join, sleep). With one thread per
// task (SCAR_TASKS=threads, and always without the scheduler) it is a plain
// pthread_cond_t. With lightweight tasks, a fiber that waits signs up
// in the ScarCond's queue and leaves its thread to another one (scheduler.c); whoever
// signals makes it ready. Whatever does not run in a fiber waits on the usual
// pthread_cond_t.
typedef struct ScarCond {
    pthread_cond_t c;
#ifdef SCAR_SCHEDULER
    int mono;                   // deadlines come in CLOCK_MONOTONIC (otherwise REALTIME)
    ScarSpin lk;                // protects the queue
    ScarFiber *head, *ult;
    atomic_int n_os;            // waiting on `c` (not in a fiber)
#endif
} ScarCond;

static void scar_cond_init(ScarCond *cv, int mono) {
    if (mono) {
        pthread_condattr_t a;
        pthread_condattr_init(&a);
        pthread_condattr_setclock(&a, CLOCK_MONOTONIC);
        pthread_cond_init(&cv->c, &a);
        pthread_condattr_destroy(&a);
    } else {
        pthread_cond_init(&cv->c, NULL);
    }
#ifdef SCAR_SCHEDULER
    cv->mono = mono;
    atomic_init(&cv->lk.v, 0);
    cv->head = cv->ult = NULL;
    atomic_init(&cv->n_os, 0);
#endif
}

static inline void scar_cond_destroy(ScarCond *cv) { pthread_cond_destroy(&cv->c); }

#ifdef SCAR_SCHEDULER
static void scar_cond_queue_remove(ScarCond *cv, ScarFiber *f) {
    if (f->wait_prev) f->wait_prev->wait_next = f->wait_next; else cv->head = f->wait_next;
    if (f->wait_next) f->wait_next->wait_prev = f->wait_prev; else cv->ult = f->wait_prev;
    f->wait_next = f->wait_prev = NULL;
    f->wait_cv = NULL;
}

// an expired deadline (scar_deadlines_fire): the fiber leaves the queue. The
// ScarCond is still alive: the fiber was still waiting on it.
static void scar_cond_remove_expired(ScarFiber *f) {
    ScarCond *cv = f->wait_cv;
    if (!cv) return;
    scar_spin_take(&cv->lk);
    if (f->wait_cv == cv) scar_cond_queue_remove(cv, f);
    scar_spin_release(&cv->lk);
}

#endif

// Waits for a signal, releasing `mu` meanwhile (and taking it again), like
// pthread_cond_timedwait. `until` NULL: no deadline. Returns 0, ETIMEDOUT or,
// with lightweight tasks, SCAR_STUCK (the scheduler picked it to report the
// deadlock). `watch_only`: the deadline only looks again (a slice of join), it is
// not progress.
static int scar_cond_timedwait_k(ScarCond *cv, pthread_mutex_t *mu, const struct timespec *until, int watch_only) {
#ifdef SCAR_SCHEDULER
    ScarFiber *f = scar_lightweight ? scar_fiber_current() : NULL;
    if (f) {
        long long due = 0;
        if (until) {
            long long h = (long long)until->tv_sec * 1000000000LL + until->tv_nsec;
            if (cv->mono) {
                due = h;
            } else {
                struct timespec rt;
                clock_gettime(CLOCK_REALTIME, &rt);
                due = scar_mono_ns() + (h - ((long long)rt.tv_sec * 1000000000LL + rt.tv_nsec));
            }
        }
        atomic_store(&f->wait_state, 0);
        // `saving` before signing up: whoever signals it will wait until the
        // scheduler has it saved (see scheduler.c)
        atomic_store_explicit(&f->saving, 1, memory_order_relaxed);
        scar_spin_take(&cv->lk);
        f->wait_cv = cv;
        f->wait_next = NULL;
        f->wait_prev = cv->ult;
        if (cv->ult) cv->ult->wait_next = f; else cv->head = f;
        cv->ult = f;
        scar_spin_release(&cv->lk);
        if (until) scar_deadline_put(f, due, watch_only);
        else scar_park_put(f);   // candidate to report the deadlock
        pthread_mutex_unlock(mu);
        scar_yield_to_scheduler(NULL, NULL);
        if (!until) scar_park_remove(f);
        // awake: signaled (1), expired (2) or stuck (3)
        int e = atomic_load(&f->wait_state);
        int r = e == 2 ? ETIMEDOUT : e == 3 ? SCAR_STUCK : 0;
        if (until && e != 2) scar_deadline_remove(f);
        pthread_mutex_lock(mu);
        return r;
    }
    if (scar_lightweight) atomic_fetch_add(&cv->n_os, 1);
    int r = until ? pthread_cond_timedwait(&cv->c, mu, until) : pthread_cond_wait(&cv->c, mu);
    if (scar_lightweight) atomic_fetch_sub(&cv->n_os, 1);
    return r;
#else
    return until ? pthread_cond_timedwait(&cv->c, mu, until) : pthread_cond_wait(&cv->c, mu);
#endif
}

static inline int scar_cond_timedwait(ScarCond *cv, pthread_mutex_t *mu, const struct timespec *until) {
    return scar_cond_timedwait_k(cv, mu, until, 0);
}
static inline int scar_cond_wait(ScarCond *cv, pthread_mutex_t *mu) {
    return scar_cond_timedwait_k(cv, mu, NULL, 0);
}

static void scar_cond_signal(ScarCond *cv) {
#ifdef SCAR_SCHEDULER
    if (scar_lightweight) {
        ScarFiber *f = NULL;
        scar_spin_take(&cv->lk);
        while ((f = cv->head)) {
            scar_cond_queue_remove(cv, f);
            int e = 0;
            if (atomic_compare_exchange_strong(&f->wait_state, &e, 1)) break;
            f = NULL;   // its deadline won: the signal is for the next one
        }
        scar_spin_release(&cv->lk);
        if (f) scar_ready(f, 1);
        else if (atomic_load(&cv->n_os) > 0) pthread_cond_signal(&cv->c);
        return;
    }
#endif
    pthread_cond_signal(&cv->c);
}

static void scar_cond_broadcast(ScarCond *cv) {
#ifdef SCAR_SCHEDULER
    if (scar_lightweight) {
        ScarFiber *list = NULL, *f;
        scar_spin_take(&cv->lk);
        while ((f = cv->head)) {
            scar_cond_queue_remove(cv, f);
            int e = 0;
            if (atomic_compare_exchange_strong(&f->wait_state, &e, 1)) {
                f->wait_next = list;
                list = f;
            }
        }
        scar_spin_release(&cv->lk);
        while (list) {
            ScarFiber *sig = list->wait_next;
            list->wait_next = NULL;
            scar_ready(list, 0);
            list = sig;
        }
        if (atomic_load(&cv->n_os) > 0) pthread_cond_broadcast(&cv->c);
        return;
    }
#endif
    pthread_cond_broadcast(&cv->c);
}
