// f.read_f32(n) y f.write_f32(v): un Vec<f32> entero desde y hacia un archivo, 4 bytes por
// número en little endian (el orden del formato, en cualquier máquina), copiados de a bloques.
// Mismo contrato que ScarFile.read_f32 / write_f32 del intérprete.
static inline void scar_f32_orden_archivo(float *d, int32_t n) {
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

// hasta n números; menos en el fin del archivo. Si el archivo termina a mitad de un número, Err.
static @@RES@@ scar_file_read_f32(ScarFile __scar_h, int32_t n) {
    if (n < 0) @@PANIC@@("read_f32: cantidad negativa (%d)", n);
    FILE* f;
    if (!scar_h_ver(__scar_h, &f, NULL)) return scar_f32_err("archivo cerrado");
    // la capacidad crece al leer (no se reserva n de entrada: n puede ser mucho más que el archivo)
    @@VEC@@ v = scar_vec_new_f32(n < 16384 ? n : 16384);
    size_t total = (size_t)n * 4, leidos = 0;
    while (leidos < total) {
        if (leidos / 4 >= (size_t)v.cap) scar_vec_grow_f32(&v);
        size_t hasta = (size_t)v.cap * 4 < total ? (size_t)v.cap * 4 : total;
        size_t k = SCAR_BLOQUEANDO(fread((unsigned char *)v.data + leidos, 1, hasta - leidos, f));
        leidos += k;
        if (k == 0) break;
    }
    if (ferror(f)) {
        scar_vec_free_f32(v);
        return scar_f32_err("error de lectura");
    }
    if (leidos % 4 != 0) {
        scar_vec_free_f32(v);
        return scar_f32_err("read_f32: el archivo termina a mitad de un f32");
    }
    v.len = (int32_t)(leidos / 4);
    scar_f32_orden_archivo(v.data, v.len);
    return @@RES@@_Ok(v);
}

// cuántos números escribió
static Result_i32 scar_file_write_f32(ScarFile __scar_h, @@VEC@@ v) {
    FILE* f;
    if (!scar_h_ver(__scar_h, &f, NULL)) return Result_i32_Err(scar_aprintf("archivo cerrado"));
    size_t k;
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
    float *copia = scar_malloc(v.len ? (size_t)v.len * 4 : 1);
    memcpy(copia, v.data, (size_t)v.len * 4);
    scar_f32_orden_archivo(copia, v.len);
    k = SCAR_BLOQUEANDO(fwrite(copia, 1, (size_t)v.len * 4, f));
    scar_free(copia);
#else
    k = v.len ? SCAR_BLOQUEANDO(fwrite(v.data, 1, (size_t)v.len * 4, f)) : 0;
#endif
    if (k < (size_t)v.len * 4) {
        char* err = scar_aprintf("error de escritura: %s", strerror(errno));
        return Result_i32_Err(err);
    }
    return Result_i32_Ok(v.len);
}
