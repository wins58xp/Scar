static Result_File scar_file_open(const char* path, const char* mode) {
    if (strcmp(mode, "r") != 0 && strcmp(mode, "w") != 0 && strcmp(mode, "a") != 0) {
        char* buf = scar_aprintf("mode invalido: '%s' (use 'r'/'w'/'a')", mode);
        return Result_File_Err(buf);
    }
    FILE* f = fopen(path, mode);
    if (f == NULL) {
        char* buf = scar_aprintf(SCAR_TR("could not open '%s': %s", "no se pudo abrir '%s': %s"), path, strerror(errno));
        return Result_File_Err(buf);
    }
    return Result_File_Ok(scar_h_new(f, -1));
}

// The buffer has the same header as a big block from
// scar_malloc (tag SIZE_MAX, see scar_free): it is a str like any
// other and is freed with scar_free(). It used to be bare malloc/realloc and
// dragged a second origin (libc_free) through the whole backend.
static Result_str scar_file_read_all(ScarFile __scar_h) {
    FILE* f;
    if (!scar_h_get(__scar_h, &f, NULL)) return Result_str_Err(scar_aprintf("archivo cerrado"));
    size_t __scar_cap = 4096, __scar_len = 0;
    size_t* __scar_base = malloc(sizeof(size_t) + __scar_cap);
    for (;;) {
        if (__scar_len == __scar_cap) {
            __scar_cap *= 2;
            __scar_base = realloc(__scar_base, sizeof(size_t) + __scar_cap);
        }
        char* __scar_buf = (char*)(__scar_base + 1);
        size_t __scar_n = SCAR_BLOCKING(fread(__scar_buf + __scar_len, 1, __scar_cap - __scar_len, f));
        __scar_len += __scar_n;
        if (__scar_n == 0) break;
    }
    if (ferror(f)) {
        free(__scar_base);
        char* err = scar_aprintf(SCAR_TR("read error: %s", "error de lectura: %s"), strerror(errno));
        return Result_str_Err(err);
    }
    __scar_base = realloc(__scar_base, sizeof(size_t) + __scar_len + 1);
    __scar_base[0] = (size_t)-1;
    char* __scar_buf = (char*)(__scar_base + 1);
    __scar_buf[__scar_len] = '\0';
    return Result_str_Ok(__scar_buf);
}

static Result_i32 scar_file_write(ScarFile __scar_h, const char* s) {
    FILE* f;
    if (!scar_h_get(__scar_h, &f, NULL)) return Result_i32_Err(scar_aprintf("archivo cerrado"));
    size_t __scar_len = strlen(s);
    size_t __scar_written = SCAR_BLOCKING(fwrite(s, 1, __scar_len, f));
    if (__scar_written < __scar_len) {
        char* err = scar_aprintf(SCAR_TR("write error: %s", "error de escritura: %s"), strerror(errno));
        return Result_i32_Err(err);
    }
    return Result_i32_Ok((int32_t)__scar_written);
}

// closing one that is already closed does nothing
static void scar_file_close(ScarFile __scar_h) {
    FILE* f;
    if (scar_h_release(__scar_h, &f, NULL)) fclose(f);
}
