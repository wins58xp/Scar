
static void scar_extern_report_crash(const char *fnname, int signum) {
    scar_panic(
        SCAR_TR("the extern function '%s' ended with %s -- the FFI boundary of "
        "SCAR cannot prevent this, only turn it into a panic instead of a "
        "silent crash", "la función extern '%s' terminó con %s -- la frontera FFI de "
        "SCAR no puede evitar esto, solo convertirlo en panic en vez de un "
        "crash mudo"),
        fnname, scar_extern_signame(signum));
}

