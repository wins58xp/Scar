
static void scar_ffi_worker_report_crash(const char *fnname, const char *libname, const char *reason) {
    scar_panic(
        SCAR_TR("the extern function '%s' of the library '%s' brought down its worker "
        "process (%s) -- the rest of the SCAR program keeps running, but "
        "that library is unusable for the rest of this run", "la función extern '%s' de la librería '%s' tumbó su proceso "
        "worker (%s) -- el resto del programa SCAR sigue corriendo, pero "
        "esa librería queda inutilizable por el resto de esta corrida"),
        fnname, libname, reason);
}

