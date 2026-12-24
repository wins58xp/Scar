static inline char* scar_str_index(const char* s, int32_t i) {
    ScarStrc* e = scar_strc_measure(s);
    int32_t len = e->len;
    if (i < 0 || i >= len) {
        @@PANIC@@(SCAR_TR("index out of range: %d (length %d)", "índice fuera de rango: %d (longitud %d)"), i, len);
    }
    const unsigned char* p;
    size_t n = 1;
    if (e->ascii) {
        p = (const unsigned char*)s + i;
    } else {
        // from the last visited character if i goes forward
        int32_t k = e->ci;
        size_t b = e->bi;
        if (i < k) { k = 0; b = e->b0; }
        p = (const unsigned char*)s + b;
        while (k < i) {
            p++;
            while ((*p & 0xC0) == 0x80) p++;
            k++;
        }
        e->ci = i;
        e->bi = (size_t)(p - (const unsigned char*)s);
        while (p[n] != 0 && (p[n] & 0xC0) == 0x80) n++;
    }
    char* out = scar_malloc(n + 1);
    memcpy(out, p, n);
    out[n] = '\0';
    return out;
}
