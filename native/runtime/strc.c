// Measures s once (length in UTF-8 characters = the bytes that
// are not continuation bytes 10xxxxxx, same as the interpreter's len(); and
// whether it is all ASCII). Each thread remembers the last two measured strs
// (two, to walk two at once: a[i] == b[i]); if s is one of
// them nothing is walked. Otherwise it takes the one used longest ago.
static inline ScarStrc* scar_strc_measure(const char* s) {
    if (s == scar_strc[0].p) { scar_strc_ult = 0; return &scar_strc[0]; }
    if (s == scar_strc[1].p) { scar_strc_ult = 1; return &scar_strc[1]; }
    int u = 1 - scar_strc_ult;
    ScarStrc* e = &scar_strc[u];
    e->p = NULL;
    const unsigned char* q = (const unsigned char*)s;
    size_t b0 = 0;
    while ((q[b0] & 0xC0) == 0x80) b0++;  // invalid UTF-8 at the start
    int32_t n = 0;
    int ascii = 1;
    for (; *q; q++) {
        if (*q < 0x80) n++;
        else { ascii = 0; if ((*q & 0xC0) != 0x80) n++; }
    }
    e->len = n;
    e->ascii = ascii;
    e->ci = 0;
    e->b0 = b0;
    e->bi = b0;
    e->p = s;
    scar_strc_ult = u;
    return e;
}
static inline int32_t scar_utf8_len(const char* s) {
    return scar_strc_measure(s)->len;
}
