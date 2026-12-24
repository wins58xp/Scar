// A single wait until the final instant, on the task's own
// condvar (registered in wait_mu/wait_cond like a recv()),
// so scar_cancel_notify() cuts it as soon as the task is cancelled. It used to sleep
// in 100 ms steps (10 wakeups per second per sleeping task) only
// to be able to see the cancellation. main has no ctx: nobody cancels it.
static void scar_sleep(double seconds) {
    scar_mark_progress();  // sleeping is progress: it ends by itself
    scar_cancel_check();
    if (!(seconds > 0)) return;
    struct timespec until = scar_abs_mono(seconds);
    TaskContext *ctx = __scar_ctx;
    atomic_fetch_add(&scar_sleeping, 1);
    if (!ctx) {
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &until, NULL) == EINTR) {}
    } else {
        pthread_mutex_lock(&ctx->sleep_mu);
        pthread_mutex_lock(&ctx->wait_lock);
        ctx->wait_mu = &ctx->sleep_mu;
        ctx->wait_cond = &ctx->sleep_cond;
        pthread_mutex_unlock(&ctx->wait_lock);
        while (!atomic_load(&ctx->cancelled)) {
            if (scar_cond_timedwait(&ctx->sleep_cond, &ctx->sleep_mu, &until) == ETIMEDOUT) break;
        }
        pthread_mutex_lock(&ctx->wait_lock);
        ctx->wait_mu = NULL;
        ctx->wait_cond = NULL;
        pthread_mutex_unlock(&ctx->wait_lock);
        pthread_mutex_unlock(&ctx->sleep_mu);
    }
    atomic_fetch_sub(&scar_sleeping, 1);
    scar_mark_progress();
    scar_cancel_check();
}
