// scar_extern_guard_active/signum/env/fnname: in ScarThread (tls.c), with the
// portable non-local jump layer (SCAR_SIGSETJMP / SCAR_SIGLONGJMP)

@@FFI_STR_PROPIA@@static void scar_extern_sig_handler(int signum) {
    if (scar_extern_guard_active) {
        scar_extern_guard_active = 0;
        scar_extern_guard_signum = signum;
        SCAR_SIGLONGJMP(scar_extern_guard_env, 1);
    }
    signal(signum, SIG_DFL);
    raise(signum);
}

static void scar_extern_install_guard(void) {
    signal(SIGSEGV, scar_extern_sig_handler);
#ifdef SIGBUS
    signal(SIGBUS, scar_extern_sig_handler);   /* does not exist on Windows */
#endif
    signal(SIGILL, scar_extern_sig_handler);
    signal(SIGFPE, scar_extern_sig_handler);
    signal(SIGABRT, scar_extern_sig_handler);
}

static const char *scar_extern_signame(int signum) {
    switch (signum) {
        case SIGSEGV: return "SIGSEGV (acceso invalido a memoria)";
#ifdef SIGBUS
        case SIGBUS:  return "SIGBUS (acceso a memoria invalido/mal alineado)";
#endif
        case SIGILL:  return "SIGILL (instruccion ilegal)";
        case SIGFPE:  return "SIGFPE (excepcion aritmetica)";
        case SIGABRT: return SCAR_TR("SIGABRT (assert/abort() of the C library)", "SIGABRT (assert/abort() de la librería C)");
        default:      return SCAR_TR("unknown fatal signal", "señal fatal desconocida");
    }
}
