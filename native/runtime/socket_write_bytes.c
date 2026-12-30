static Result_i32 scar_socket_write_bytes@@SUF@@(ScarSocket __scar_h, @@VEC@@ v) {
    int sock;
    if (!scar_h_get(__scar_h, NULL, &sock)) return Result_i32_Err(scar_aprintf("socket cerrado"));
    unsigned char *b = @@BYTES@@;
    size_t sent_n = 0;
    while (sent_n < (size_t)v.len) {
        ssize_t k = SCAR_BLOCKING(send(sock, b + sent_n, (size_t)v.len - sent_n, MSG_NOSIGNAL));
        if (k < 0) {
            @@RELEASE@@
            char* err = scar_aprintf(SCAR_TR("write error: %s", "error de escritura: %s"), strerror(errno));
            return Result_i32_Err(err);
        }
        sent_n += (size_t)k;
    }
    @@RELEASE@@
    return Result_i32_Ok(v.len);
}

