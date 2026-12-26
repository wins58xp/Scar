
// Panic of main in a program without tasks. Releases everything alive
// (same registry scar_panic() uses with tasks) and ends the process.
static void scar_panic_main(const char *fmt, ...)
    __attribute__((noreturn, cold, noinline, format(printf, 1, 2)));
// With a message already built on the heap, which it takes ownership of
// (used by the user's panic(...); see scar_panic_own).
static void scar_panic_main_own(char *msg)
    __attribute__((noreturn, cold, noinline));
// A launch of a gpu fn adds where it was (gpu_launch.c); NULL without one.
static char *(*scar_panic_where)(char *msg);
static void scar_panic_main_own(char *msg) {
    if (scar_panic_where) msg = scar_panic_where(msg);
    fflush(stdout);
    fputs(SCAR_TR("[PANIC] main died: ", "[PANIC] main murió: "), stderr);
    fputs(msg, stderr);
    fputc('\n', stderr);
    fflush(stderr);
    free(msg);
    scar_live_release();
    scar_live_free_registry();
    exit(1);
}
static void scar_panic_main(const char *fmt, ...) {
    va_list ap;
    if (scar_panic_where) {   // the message is built, so the launch can add to it
        va_list ap2;
        va_start(ap, fmt);
        va_copy(ap2, ap);
        int n = vsnprintf(NULL, 0, fmt, ap);
        va_end(ap);
        char *msg = malloc(n > 0 ? (size_t)n + 1 : 1);
        if (msg) vsnprintf(msg, n > 0 ? (size_t)n + 1 : 1, fmt, ap2);
        va_end(ap2);
        if (msg) scar_panic_main_own(msg);
    }
    fflush(stdout);
    fputs(SCAR_TR("[PANIC] main died: ", "[PANIC] main murió: "), stderr);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    fflush(stderr);
    scar_live_release();
    scar_live_free_registry();
    exit(1);
}

