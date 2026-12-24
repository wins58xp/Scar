// the values of a Vec<i32> as bytes; one outside 0..255 is a panic
static unsigned char *scar_bytes_from_vec(@@VEC@@ v) {
    unsigned char *b = malloc(v.len > 0 ? (size_t)v.len : 1);
    if (!b) @@PANIC@@(SCAR_TR("write_bytes: out of memory", "write_bytes: sin memoria"));
    for (int32_t i = 0; i < v.len; i++) {
        if (v.data[i] < 0 || v.data[i] > 255) {
            int32_t x = v.data[i];
            free(b);
            @@PANIC@@(SCAR_TR("write_bytes: %d is not a byte (0..255)", "write_bytes: %d no es un byte (0..255)"), x);
        }
        b[i] = (unsigned char)v.data[i];
    }
    return b;
}

