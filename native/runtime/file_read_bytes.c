// up to n bytes; empty at the end of the file
static @@RES@@ scar_file_@@METODO@@(ScarFile __scar_h, int32_t n) {
    if (n < 0) @@PANIC@@("@@METODO@@: cantidad negativa (%d)", n);
    FILE* f;
    if (!scar_h_get(__scar_h, &f, NULL)) return scar_bytes_err@@SUF@@("archivo cerrado");
    @@VEC@@ v = scar_vec_new_@@T@@(n);
    unsigned char buf[4096];
    int32_t left = n;
    while (left > 0) {
        size_t k = SCAR_BLOCKING(fread(buf, 1, left < 4096 ? (size_t)left : 4096, f));
        for (size_t i = 0; i < k; i++) scar_vec_push_@@T@@(&v, (@@CT@@)buf[i]);
        left -= (int32_t)k;
        if (k == 0) break;
    }
    if (ferror(f)) {
        scar_vec_free_@@T@@(v);
        return scar_bytes_err@@SUF@@(SCAR_TR("read error", "error de lectura"));
    }
    return @@RES@@_Ok(v);
}

