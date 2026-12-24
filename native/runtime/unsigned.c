__attribute__((noinline, cold, noreturn))
static void scar_@@T@@_overflow(unsigned long long a, const char* op, unsigned long long b) {
    @@PANIC@@(SCAR_TR("@@T@@ overflow: %llu %s %llu", "desbordamiento de @@T@@: %llu %s %llu"), a, op, b);
    abort();
}
// the exact result and whether it fits in the type, with gcc and clang builtins: it works
// the same for u8, u32 and u64 (with u64 there is no wider C type to do it in)
static inline @@CT@@ scar_@@T@@add(@@CT@@ a, @@CT@@ b) {
    @@CT@@ r;
    if (__builtin_expect(__builtin_add_overflow(a, b, &r), 0)) scar_@@T@@_overflow(a, "+", b);
    return r;
}
static inline @@CT@@ scar_@@T@@sub(@@CT@@ a, @@CT@@ b) {
    @@CT@@ r;
    if (__builtin_expect(__builtin_sub_overflow(a, b, &r), 0)) scar_@@T@@_overflow(a, "-", b);
    return r;
}
static inline @@CT@@ scar_@@T@@mul(@@CT@@ a, @@CT@@ b) {
    @@CT@@ r;
    if (__builtin_expect(__builtin_mul_overflow(a, b, &r), 0)) scar_@@T@@_overflow(a, "*", b);
    return r;
}
static inline @@CT@@ scar_@@T@@div(@@CT@@ a, @@CT@@ b) {
    if (b == 0) @@PANIC@@(SCAR_TR("division by zero (%llu / %llu)", "división por cero (%llu / %llu)"), (unsigned long long)a, (unsigned long long)b);
    return (@@CT@@)(a / b);
}
static inline @@CT@@ scar_@@T@@mod(@@CT@@ a, @@CT@@ b) {
    if (b == 0) @@PANIC@@(SCAR_TR("modulo by zero (%llu %% %llu)", "módulo por cero (%llu %% %llu)"), (unsigned long long)a, (unsigned long long)b);
    return (@@CT@@)(a % b);
}
// unsigned: `<<` drops the bits that go out at the top and `>>` fills with zeros
static inline @@CT@@ scar_@@T@@shl(@@CT@@ a, int64_t n) {
    if (n < 0 || n >= @@BITS@@) @@PANIC@@(SCAR_TR("shift out of range (%llu << %lld)", "corrimiento fuera de rango (%llu << %lld)"), (unsigned long long)a, (long long)n);
    return (@@CT@@)((uint64_t)a << n);
}
static inline @@CT@@ scar_@@T@@shr(@@CT@@ a, int64_t n) {
    if (n < 0 || n >= @@BITS@@) @@PANIC@@(SCAR_TR("shift out of range (%llu >> %lld)", "corrimiento fuera de rango (%llu >> %lld)"), (unsigned long long)a, (long long)n);
    return (@@CT@@)(a >> n);
}
static inline @@CT@@ scar_@@T@@_from_i64(int64_t v) {
    if (v < 0 || (uint64_t)v > @@MAX@@ull) @@PANIC@@(SCAR_TR("to_@@T@@: %lld is out of the @@T@@ range", "to_@@T@@: %lld esta fuera del rango de @@T@@"), (long long)v);
    return (@@CT@@)v;
}
// from another wider unsigned type (a u64 to u32, for example): without going through
// int64_t, where a big u64 would turn negative
static inline __attribute__((unused)) @@CT@@ scar_@@T@@_from_u64(uint64_t v) {
    if (v > @@MAX@@ull) @@PANIC@@(SCAR_TR("to_@@T@@: %llu is out of the @@T@@ range", "to_@@T@@: %llu esta fuera del rango de @@T@@"), (unsigned long long)v);
    return (@@CT@@)v;
}
// to the signed integers: to_i32 and to_i64 of an unsigned that may not fit
static inline __attribute__((unused)) int32_t scar_@@T@@_to_i32(@@CT@@ v) {
    if ((uint64_t)v > INT32_MAX) @@PANIC@@(SCAR_TR("to_i32: %llu is out of the i32 range", "to_i32: %llu esta fuera del rango de i32"), (unsigned long long)v);
    return (int32_t)v;
}
static inline __attribute__((unused)) int64_t scar_@@T@@_to_i64(@@CT@@ v) {
    if ((uint64_t)v > INT64_MAX) @@PANIC@@(SCAR_TR("to_i64: %llu is out of the i64 range", "to_i64: %llu esta fuera del rango de i64"), (unsigned long long)v);
    return (int64_t)v;
}
// both bounds are exact in a double (-1 and the maximum + 1)
static inline @@CT@@ scar_to_@@T@@(double x) {
    if (!(x > -1.0 && x < @@MAX@@.0 + 1.0)) @@PANIC@@(SCAR_TR("to_@@T@@: NaN or out of the @@T@@ range", "to_@@T@@: NaN o fuera del rango de @@T@@"));
    return (@@CT@@)x;
}
