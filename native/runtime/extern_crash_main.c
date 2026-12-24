
// Without tasks there is no TaskContext/scar_panic to fall back on (same
// approach as idiv_helper/imod_helper of the branch without tasks, above):
// report with a clear message and end the process right away.
static void scar_extern_report_crash(const char *fnname, int signum) {
    scar_panic_main(SCAR_TR("the extern function '%s' ended with %s", "la función extern '%s' terminó con %s"),
        fnname, scar_extern_signame(signum));
}

