// f.read_f32(n) and f.write_f32(v): a whole Vec<f32> from and to a file, 4 bytes per
// number in little endian (the format's order, on any machine), copied in blocks.
// Same contract as the interpreter's ScarFile.read_f32 / write_f32.
static inline void scar_f32_order_file(float *d, int32_t n) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
    for (int32_t i = 0; i < n; i++) {
        uint32_t u;
        memcpy(&u, &d[i], 4);
        u = __builtin_bswap32(u);
        memcpy(&d[i], &u, 4);
    }
#else
    (void)d; (void)n;
#endif
}

// up to n numbers; fewer at the end of the file. If the file ends in the middle of a number, Err.
static @@RES@@ scar_file_read_f32(ScarFile __scar_h, int32_t n) {
    if (n < 0) @@PANIC@@("read_f32: cantidad negativa (%d)", n);
    FILE* f;
    if (!scar_h_get(__scar_h, &f, NULL)) return scar_f32_err("archivo cerrado");
    // the capacity grows while reading (n is not reserved up front: n may be much more than the file)
    @@VEC@@ v = scar_vec_new_f32(n < 16384 ? n : 16384);
    size_t total = (size_t)n * 4, read_n = 0;
    while (read_n < total) {
        if (read_n / 4 >= (size_t)v.cap) scar_vec_grow_f32(&v);
        size_t until = (size_t)v.cap * 4 < total ? (size_t)v.cap * 4 : total;
        size_t k = SCAR_BLOCKING(fread((unsigned char *)v.data + read_n, 1, until - read_n, f));
        read_n += k;
        if (k == 0) break;
    }
    if (ferror(f)) {
        scar_vec_free_f32(v);
        return scar_f32_err(SCAR_TR("read error", "error de lectura"));
    }
    if (read_n % 4 != 0) {
        scar_vec_free_f32(v);
        return scar_f32_err(SCAR_TR("read_f32: the file ends in the middle of an f32", "read_f32: el archivo termina a mitad de un f32"));
    }
    v.len = (int32_t)(read_n / 4);
    scar_f32_order_file(v.data, v.len);
    return @@RES@@_Ok(v);
}

// how many numbers it wrote
static Result_i32 scar_file_write_f32(ScarFile __scar_h, @@VEC@@ v) {
    FILE* f;
    if (!scar_h_get(__scar_h, &f, NULL)) return Result_i32_Err(scar_aprintf("archivo cerrado"));
    size_t k;
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
    float *copy = scar_malloc(v.len ? (size_t)v.len * 4 : 1);
    memcpy(copy, v.data, (size_t)v.len * 4);
    scar_f32_order_file(copy, v.len);
    k = SCAR_BLOCKING(fwrite(copy, 1, (size_t)v.len * 4, f));
    scar_free(copy);
#else
    k = v.len ? SCAR_BLOCKING(fwrite(v.data, 1, (size_t)v.len * 4, f)) : 0;
#endif
    if (k < (size_t)v.len * 4) {
        char* err = scar_aprintf(SCAR_TR("write error: %s", "error de escritura: %s"), strerror(errno));
        return Result_i32_Err(err);
    }
    return Result_i32_Ok(v.len);
}
