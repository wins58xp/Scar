// exactly n bytes; Err("EOF") if the other end closes first,
// Err("timeout") if the I/O timeout passes without any new byte
static @@RES@@ scar_socket_@@METODO@@(ScarSocket __scar_h, int32_t n) {
    if (n < 0) @@PANIC@@("@@METODO@@: cantidad negativa (%d)", n);
    int sock;
    if (!scar_h_get(__scar_h, NULL, &sock)) return scar_bytes_err@@SUF@@("socket cerrado");
    int base = scar_n_live;
    @@VEC@@ v = scar_vec_new_@@T@@(n);
    scar_live_push(&v, scar_drop_bytes_tmp@@SUF@@, NULL);
    double deadline = @@AHORA@@ + SCAR_IO_TIMEOUT_SECONDS;
    while (v.len < n) {
@@CANCEL@@        double rem = deadline - @@AHORA@@;
        if (rem <= 0) {
            scar_live_drop(&v, base);
            scar_vec_free_@@T@@(v);
            return scar_bytes_err@@SUF@@("timeout");
        }
        double step = rem < 0.02 ? rem : 0.02;
        struct timeval tv;
        tv.tv_sec = (time_t)step;
        tv.tv_usec = (long)((step - (double)tv.tv_sec) * 1e6);
        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(sock, &fds);
        if (SCAR_BLOCKING(select(sock + 1, &fds, NULL, NULL, &tv)) > 0 && FD_ISSET(sock, &fds)) {
            unsigned char buf[4096];
            int32_t left = n - v.len;
            ssize_t k = SCAR_BLOCKING(recv(sock, buf, left < 4096 ? (size_t)left : 4096, 0));
            if (k <= 0) {
                scar_live_drop(&v, base);
                scar_vec_free_@@T@@(v);
                return scar_bytes_err@@SUF@@(k == 0 ? "EOF" : SCAR_TR("read error", "error de lectura"));
            }
            for (ssize_t i = 0; i < k; i++) scar_vec_push_@@T@@(&v, (@@CT@@)buf[i]);
            deadline = @@AHORA@@ + SCAR_IO_TIMEOUT_SECONDS;  // counts from the last byte
        }
    }
    scar_live_drop(&v, base);
    return @@RES@@_Ok(v);
}

