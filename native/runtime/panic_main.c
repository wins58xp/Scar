
// Panic of main in a program without tasks. Releases everything alive
// (same registry scar_panic() uses with tasks) and ends the process.
static void scar_panic_main(const char *fmt, ...)
    __attribute__((noreturn, cold, noinline, format(printf, 1, 2)));
// With a message already built on the heap, which it takes ownership of
// (used by the user's panic(...); see scar_panic_own).
static void scar_panic_main_own(char *msg)
    __attribute__((noreturn, cold, noinline));
static void scar_panic_main_own(char *msg) {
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

