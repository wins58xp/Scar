#define SCAR_IO_TIMEOUT_SECONDS (SCAR_JOIN_TIMEOUT_SECONDS - 0.5)

static Result_str scar_socket_read(ScarSocket __scar_h) {
    int sock;
    if (!scar_h_get(__scar_h, NULL, &sock)) return Result_str_Err(scar_aprintf("socket cerrado"));
    double __scar_deadline = scar_monotonic_now() + SCAR_IO_TIMEOUT_SECONDS;
    for (;;) {
        scar_cancel_check();
        #ifdef SCAR_SCHEDULER
        scar_yield_to_main();   // this wait cannot leave main without its thread
        #endif
        double __scar_remaining = __scar_deadline - scar_monotonic_now();
        if (__scar_remaining <= 0) {
            scar_panic(
                SCAR_TR("socket.read: I/O timeout (%.1fs) without data", "socket.read: timeout de I/O (%.1fs) sin datos"), (double)SCAR_IO_TIMEOUT_SECONDS);
        }
        double __scar_step = __scar_remaining < 0.02 ? __scar_remaining : 0.02;
        struct timeval __scar_tv;
        __scar_tv.tv_sec = (time_t)__scar_step;
        __scar_tv.tv_usec = (long)((__scar_step - (double)__scar_tv.tv_sec) * 1e6);
        fd_set __scar_fdset;
        FD_ZERO(&__scar_fdset);
        FD_SET(sock, &__scar_fdset);
        int __scar_rc = SCAR_BLOCKING(select(sock + 1, &__scar_fdset, NULL, NULL, &__scar_tv));
        if (__scar_rc > 0 && FD_ISSET(sock, &__scar_fdset)) {
            char __scar_buf[4096];
            ssize_t __scar_n = SCAR_BLOCKING(recv(sock, __scar_buf, sizeof(__scar_buf), 0));
            if (__scar_n <= 0) {
                char* __scar_eof = scar_malloc(4);
                memcpy(__scar_eof, "EOF", 4);
                return Result_str_Err(__scar_eof);
            }
            char* __scar_out = scar_malloc((size_t)__scar_n + 1);
            memcpy(__scar_out, __scar_buf, (size_t)__scar_n);
            __scar_out[__scar_n] = '\0';
            return Result_str_Ok(__scar_out);
        }
    }
}

static Result_Socket scar_listener_accept(ScarListener __scar_h) {
    int sock;
    if (!scar_h_get(__scar_h, NULL, &sock)) return Result_Socket_Err(scar_aprintf("listener cerrado"));
    double __scar_deadline = scar_monotonic_now() + SCAR_IO_TIMEOUT_SECONDS;
    for (;;) {
        scar_cancel_check();
        #ifdef SCAR_SCHEDULER
        scar_yield_to_main();   // this wait cannot leave main without its thread
        #endif
        double __scar_remaining = __scar_deadline - scar_monotonic_now();
        if (__scar_remaining <= 0) {
            scar_panic(
                SCAR_TR("listener.accept: I/O timeout (%.1fs) without an incoming connection", "listener.accept: timeout de I/O (%.1fs) sin conexión entrante"), (double)SCAR_IO_TIMEOUT_SECONDS);
        }
        double __scar_step = __scar_remaining < 0.02 ? __scar_remaining : 0.02;
        struct timeval __scar_tv;
        __scar_tv.tv_sec = (time_t)__scar_step;
        __scar_tv.tv_usec = (long)((__scar_step - (double)__scar_tv.tv_sec) * 1e6);
        fd_set __scar_fdset;
        FD_ZERO(&__scar_fdset);
        FD_SET(sock, &__scar_fdset);
        int __scar_rc = SCAR_BLOCKING(select(sock + 1, &__scar_fdset, NULL, NULL, &__scar_tv));
        if (__scar_rc > 0 && FD_ISSET(sock, &__scar_fdset)) {
            int __scar_conn = SCAR_BLOCKING(accept(sock, NULL, NULL));
            if (__scar_conn < 0) {
                char* err = scar_aprintf(SCAR_TR("accept error: %s", "error de accept: %s"), strerror(errno));
                return Result_Socket_Err(err);
            }
            return Result_Socket_Ok(scar_h_new(NULL, __scar_conn));
        }
    }
}
