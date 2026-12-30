static Result_i32 scar_file_write_bytes@@SUF@@(ScarFile __scar_h, @@VEC@@ v) {
    FILE* f;
    if (!scar_h_get(__scar_h, &f, NULL)) return Result_i32_Err(scar_aprintf("archivo cerrado"));
    unsigned char *b = @@BYTES@@;
    size_t k = SCAR_BLOCKING(fwrite(b, 1, (size_t)v.len, f));
    @@RELEASE@@
    if (k < (size_t)v.len) {
        char* err = scar_aprintf(SCAR_TR("write error: %s", "error de escritura: %s"), strerror(errno));
        return Result_i32_Err(err);
    }
    return Result_i32_Ok(v.len);
}

