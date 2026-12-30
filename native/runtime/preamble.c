#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdarg.h>
#include <malloc.h>
#if defined(__TINYC__)
/* tcc (the compiler inside Stigma OS): what gcc and clang bring without asking and it does not */
#include <stdatomic.h>           /* __ATOMIC_* */
#ifndef __USER_LABEL_PREFIX__
#define __USER_LABEL_PREFIX__    /* what C adds to a name in assembly: nothing on ELF */
#endif
#if defined(__x86_64__) && !defined(__builtin_ia32_pause)
#define __builtin_ia32_pause() __asm__ volatile("pause")
#endif
#ifndef __builtin_prefetch
#define __builtin_prefetch(...) ((void)0)   /* only a hint */
#endif
/* __builtin_{add,sub,mul}_overflow for each integer type of SCAR: *r is the result wrapped around, and
   they give 1 if the exact one does not fit. (Even if someone else defined them: a version that only
   knows int and long long would be wrong for the ones without sign and the small ones.) */
#define SCAR_TCC_SMALL(T, W, lo, hi) \
static inline int scar_add_o_##T(W a, W b, T *r) { W x = a + b; *r = (T)x; return x < lo || x > hi; } \
static inline int scar_sub_o_##T(W a, W b, T *r) { W x = a - b; *r = (T)x; return x < lo || x > hi; } \
static inline int scar_mul_o_##T(W a, W b, T *r) { W x = a * b; *r = (T)x; return x < lo || x > hi; }
SCAR_TCC_SMALL(int8_t, int64_t, INT8_MIN, INT8_MAX)
SCAR_TCC_SMALL(uint8_t, int64_t, 0, UINT8_MAX)
SCAR_TCC_SMALL(int16_t, int64_t, INT16_MIN, INT16_MAX)
SCAR_TCC_SMALL(int32_t, int64_t, INT32_MIN, INT32_MAX)
static inline int scar_add_o_uint32_t(uint32_t a, uint32_t b, uint32_t *r) { *r = a + b; return *r < a; }
static inline int scar_sub_o_uint32_t(uint32_t a, uint32_t b, uint32_t *r) { *r = a - b; return a < b; }
static inline int scar_mul_o_uint32_t(uint32_t a, uint32_t b, uint32_t *r) {
    uint64_t x = (uint64_t)a * b;
    *r = (uint32_t)x;
    return x > UINT32_MAX;
}
static inline int scar_add_o_uint64_t(uint64_t a, uint64_t b, uint64_t *r) { *r = a + b; return *r < a; }
static inline int scar_sub_o_uint64_t(uint64_t a, uint64_t b, uint64_t *r) { *r = a - b; return a < b; }
static inline int scar_mul_o_uint64_t(uint64_t a, uint64_t b, uint64_t *r) {
    *r = a * b;
    return a != 0 && *r / a != b;
}
static inline int scar_add_o_int64_t(int64_t a, int64_t b, int64_t *r) {
    uint64_t x = (uint64_t)a + (uint64_t)b;
    *r = (int64_t)x;
    return (int)((((uint64_t)a ^ x) & ((uint64_t)b ^ x)) >> 63);
}
static inline int scar_sub_o_int64_t(int64_t a, int64_t b, int64_t *r) {
    uint64_t x = (uint64_t)a - (uint64_t)b;
    *r = (int64_t)x;
    return (int)((((uint64_t)a ^ (uint64_t)b) & ((uint64_t)a ^ x)) >> 63);
}
static inline int scar_mul_o_int64_t(int64_t a, int64_t b, int64_t *r) {
    /* with the sizes, without sign: up to 2**63 if the result is negative, and 2**63 - 1 if not */
    uint64_t x = a < 0 ? -(uint64_t)a : (uint64_t)a, y = b < 0 ? -(uint64_t)b : (uint64_t)b, m = x * y;
    int neg = (a < 0) != (b < 0);
    *r = (int64_t)(neg ? -m : m);
    return (x != 0 && m / x != y) || m > (uint64_t)INT64_MAX + (neg ? 1 : 0);
}
#define SCAR_TCC_OVERFLOW(op, a, b, r) _Generic(*(r), \
    int8_t: scar_##op##_o_int8_t, uint8_t: scar_##op##_o_uint8_t, int16_t: scar_##op##_o_int16_t, \
    int32_t: scar_##op##_o_int32_t, uint32_t: scar_##op##_o_uint32_t, \
    int64_t: scar_##op##_o_int64_t, uint64_t: scar_##op##_o_uint64_t)((a), (b), (r))
#undef __builtin_add_overflow
#undef __builtin_sub_overflow
#undef __builtin_mul_overflow
#define __builtin_add_overflow(a, b, r) SCAR_TCC_OVERFLOW(add, a, b, r)
#define __builtin_sub_overflow(a, b, r) SCAR_TCC_OVERFLOW(sub, a, b, r)
#define __builtin_mul_overflow(a, b, r) SCAR_TCC_OVERFLOW(mul, a, b, r)
#endif
#if defined(__SANITIZE_ADDRESS__)
static volatile size_t scar_san_sink;
static inline const char *scar_san_str(const char *s) {
    if (s) scar_san_sink = strlen(s);
    return s;
}
#define SCAR_SAN_STR(s) scar_san_str(s)
#else
#define SCAR_SAN_STR(s) (s)
#endif

/* Language of the messages (i18n.py): SCAR_LANG=es or =en when running the
   binary; if it is not set (or is something else), SCAR_LANG_DEFAULT_ES, which the codegen
   sets the same as i18n.DEFAULT. It is read once and kept (atomic: several
   tasks may read it at once). That way the binary and the interpreter
   always print in the same language. */
#ifndef SCAR_LANG_DEFAULT_ES
#define SCAR_LANG_DEFAULT_ES 0
#endif
static int scar_lang_es_cache = -1;
static inline __attribute__((unused)) int scar_lang_es(void) {
    int v = __atomic_load_n(&scar_lang_es_cache, __ATOMIC_RELAXED);
    if (v < 0) {
        const char *l = getenv("SCAR_LANG");
        v = SCAR_LANG_DEFAULT_ES;
        if (l && (l[0] == 'e' || l[0] == 'E')) {
            if (l[1] == 's' || l[1] == 'S') v = 1;
            else if (l[1] == 'n' || l[1] == 'N') v = 0;
        }
        __atomic_store_n(&scar_lang_es_cache, v, __ATOMIC_RELAXED);
    }
    return v;
}
// scar build --fast: without the checks of integer overflow nor of indices (nor the
// panic's chain of calls, tls.c); --wrap: only without the integer one (they wrap around).
#ifdef SCAR_FAST
#define SCAR_NO_INT_CHECK
#define SCAR_NO_INDEX_CHECK
#endif
#define SCAR_TR(en, es) (scar_lang_es() ? (es) : (en))

/* An environment variable by its English name. The previous Spanish one
   (SCAR_TAREAS for SCAR_TASKS...) is no longer read since stage 6 of the
   English names: if it is set, a one-line notice says which one to use, so
   that a program run with the old name does not change behavior silently. */
static inline __attribute__((unused)) const char *scar_getenv_checked(const char *name, const char *old) {
    if (getenv(old))
        fprintf(stderr, SCAR_TR("SCAR: %s is the old name of %s and is no longer read: use %s\n",
                                "SCAR: %s es el nombre anterior de %s y ya no se lee: usa %s\n"),
                old, name, name);
    return getenv(name);
}

