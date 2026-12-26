/* Exact sums of 64-bit numbers and products: what does not fit in an int64_t. With gcc and clang it
   is __int128; a compiler without it (tcc, the one of Stigma OS) uses two 64-bit halves, with the
   same results and the same overflows (scripts/test_int128.py compares both). The generated C
   never names __int128: it asks here. Only in a program that needs it. */
#if defined(__SIZEOF_INT128__)
typedef __int128 scar_i128;
static inline __attribute__((unused)) scar_i128 scar_i128_add(scar_i128 s, scar_i128 x) { return s + x; }
static inline __attribute__((unused)) scar_i128 scar_i128_i64(int64_t x) { return x; }
static inline __attribute__((unused)) scar_i128 scar_i128_u64(uint64_t x) { return x; }
/* s += a * b; 1 if the exact sum does not fit in 128 bits with sign */
static inline __attribute__((unused)) int scar_i128_add_mul(scar_i128 *s, int64_t a, int64_t b) {
    return __builtin_add_overflow(*s, (__int128)a * b, s);
}
static inline __attribute__((unused)) int scar_i128_add_umul(scar_i128 *s, uint64_t a, uint64_t b) {
    return __builtin_add_overflow(*s, (unsigned __int128)a * b, s);
}
/* *r = a + k * b; 1 if it does not fit in a uint64_t */
static inline __attribute__((unused)) int scar_u64_add_mul(uint64_t a, uint64_t k, uint64_t b, uint64_t *r) {
    unsigned __int128 x = (unsigned __int128)a + (unsigned __int128)k * b;
    *r = (uint64_t)x;
    return x > UINT64_MAX;
}
static inline __attribute__((unused)) uint64_t scar_i128_low(scar_i128 s) { return (uint64_t)s; }
static inline __attribute__((unused)) uint64_t scar_i128_high(scar_i128 s) { return (uint64_t)((unsigned __int128)s >> 64); }
static inline __attribute__((unused)) int scar_i128_fits_i64(scar_i128 s) { return s >= INT64_MIN && s <= INT64_MAX; }
static inline __attribute__((unused)) int scar_i128_fits_u64(scar_i128 s) { return s >= 0 && s <= UINT64_MAX; }
#else
/* two's complement: hi carries the sign */
typedef struct { uint64_t lo, hi; } scar_i128;
static inline __attribute__((unused)) scar_i128 scar_i128_add(scar_i128 s, scar_i128 x) {
    scar_i128 r;
    r.lo = s.lo + x.lo;
    r.hi = s.hi + x.hi + (r.lo < s.lo);
    return r;
}
static inline __attribute__((unused)) scar_i128 scar_i128_i64(int64_t x) {
    scar_i128 r;
    r.lo = (uint64_t)x;
    r.hi = x < 0 ? UINT64_MAX : 0;
    return r;
}
static inline __attribute__((unused)) scar_i128 scar_i128_u64(uint64_t x) {
    scar_i128 r;
    r.lo = x;
    r.hi = 0;
    return r;
}
/* the 128 bits of a * b without sign, from four products of 32 bits */
static inline __attribute__((unused)) scar_i128 scar_i128_umul(uint64_t a, uint64_t b) {
    uint64_t a0 = a & 0xFFFFFFFFu, a1 = a >> 32, b0 = b & 0xFFFFFFFFu, b1 = b >> 32;
    uint64_t low = a0 * b0, m = a1 * b0 + (low >> 32), n = a0 * b1 + (m & 0xFFFFFFFFu);
    scar_i128 r;
    r.lo = (n << 32) | (low & 0xFFFFFFFFu);
    r.hi = a1 * b1 + (m >> 32) + (n >> 32);
    return r;
}
static inline __attribute__((unused)) int scar_i128_add_mul(scar_i128 *s, int64_t a, int64_t b) {
    scar_i128 p = scar_i128_umul((uint64_t)a, (uint64_t)b), r;
    if (a < 0) p.hi -= (uint64_t)b;
    if (b < 0) p.hi -= (uint64_t)a;
    r = scar_i128_add(*s, p);
    /* it does not fit if both have the same sign and the sum has the other one */
    int bad = (int)(((s->hi ^ r.hi) & (p.hi ^ r.hi)) >> 63);
    *s = r;
    return bad;
}
/* (*s is never negative: it is a sum of numbers without sign) */
static inline __attribute__((unused)) int scar_i128_add_umul(scar_i128 *s, uint64_t a, uint64_t b) {
    scar_i128 p = scar_i128_umul(a, b), r = scar_i128_add(*s, p);
    int bad = (int)((p.hi | r.hi) >> 63);
    *s = r;
    return bad;
}
static inline __attribute__((unused)) int scar_u64_add_mul(uint64_t a, uint64_t k, uint64_t b, uint64_t *r) {
    scar_i128 x = scar_i128_add(scar_i128_umul(k, b), scar_i128_u64(a));
    *r = x.lo;
    return x.hi != 0;
}
static inline __attribute__((unused)) uint64_t scar_i128_low(scar_i128 s) { return s.lo; }
static inline __attribute__((unused)) uint64_t scar_i128_high(scar_i128 s) { return s.hi; }
static inline __attribute__((unused)) int scar_i128_fits_i64(scar_i128 s) {
    return s.hi == ((s.lo >> 63) ? UINT64_MAX : 0);
}
static inline __attribute__((unused)) int scar_i128_fits_u64(scar_i128 s) { return s.hi == 0; }
#endif
/* a number that is not negative, in decimal (out: 40 bytes) */
static __attribute__((unused)) void scar_i128_text(scar_i128 v, char *out) {
    uint64_t hi = scar_i128_high(v), lo = scar_i128_low(v);
    uint32_t w[4] = {(uint32_t)(hi >> 32), (uint32_t)hi, (uint32_t)(lo >> 32), (uint32_t)lo};
    char t[40];
    int k = 0, left;
    do {
        uint64_t rest = 0;
        left = 0;
        for (int i = 0; i < 4; i++) {
            uint64_t x = (rest << 32) | w[i];
            w[i] = (uint32_t)(x / 10);
            rest = x % 10;
            left |= w[i] != 0;
        }
        t[k++] = (char)('0' + (int)rest);
    } while (left);
    for (int i = 0; i < k; i++) out[i] = t[k - 1 - i];
    out[k] = 0;
}
