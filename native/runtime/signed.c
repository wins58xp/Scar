__attribute__((noinline, cold, noreturn))
static void scar_@@T@@_overflow(long long a, const char* op, long long b) {
    @@PANIC@@(SCAR_TR("@@T@@ overflow: %lld %s %lld", "desbordamiento de @@T@@: %lld %s %lld"), a, op, b);
    abort();
}
// the exact result and whether it fits in the type, with gcc and clang builtins (like
// i64.c); with an i16 the C arithmetic would be done in int anyway, but this way it does not depend on that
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
static inline @@CT@@ scar_@@T@@neg(@@CT@@ a) {
    if (__builtin_expect(a == @@MIN@@, 0)) scar_@@T@@_overflow(0, "-", a);
    return (@@CT@@)-a;
}
static inline @@CT@@ scar_@@T@@div(@@CT@@ a, @@CT@@ b) {
    if (b == 0) @@PANIC@@(SCAR_TR("division by zero (%lld / %lld)", "división por cero (%lld / %lld)"), (long long)a, (long long)b);
    if (a == @@MIN@@ && b == -1) scar_@@T@@_overflow(a, "/", b);
    return (@@CT@@)(a / b);
}
static inline @@CT@@ scar_@@T@@mod(@@CT@@ a, @@CT@@ b) {
    if (b == 0) @@PANIC@@(SCAR_TR("modulo by zero (%lld %% %lld)", "módulo por cero (%lld %% %lld)"), (long long)a, (long long)b);
    if (b == -1) return 0;  /* the minimum % -1: the result is 0 */
    return (@@CT@@)(a % b);
}
// signed: `<<` drops the bits that go out at the top (it may change the
// sign) and `>>` keeps the sign, without depending on the compiler
static inline @@CT@@ scar_@@T@@shl(@@CT@@ a, int64_t n) {
    if (n < 0 || n >= @@BITS@@) @@PANIC@@(SCAR_TR("shift out of range (%lld << %lld)", "corrimiento fuera de rango (%lld << %lld)"), (long long)a, (long long)n);
    return (@@CT@@)(@@UCT@@)((uint32_t)(@@UCT@@)a << n);
}
static inline @@CT@@ scar_@@T@@shr(@@CT@@ a, int64_t n) {
    if (n < 0 || n >= @@BITS@@) @@PANIC@@(SCAR_TR("shift out of range (%lld >> %lld)", "corrimiento fuera de rango (%lld >> %lld)"), (long long)a, (long long)n);
    return (@@CT@@)(a < 0 ? ~(~a >> n) : a >> n);
}
static inline __attribute__((unused)) @@CT@@ scar_abs_@@T@@(@@CT@@ x) {
    if (x == @@MIN@@) @@PANIC@@(SCAR_TR("abs: %lld has no absolute value in @@T@@", "abs: %lld no tiene valor absoluto en @@T@@"), (long long)x);
    return (@@CT@@)(x < 0 ? -x : x);
}
static inline __attribute__((unused)) @@CT@@ scar_@@T@@_from_i64(int64_t v) {
    if (v < @@MIN@@ || v > @@MAX@@) @@PANIC@@(SCAR_TR("to_@@T@@: %lld is out of the @@T@@ range", "to_@@T@@: %lld esta fuera del rango de @@T@@"), (long long)v);
    return (@@CT@@)v;
}
// from a u64 (to_@@T@@(x) with x: u64): without going through int64_t, where a big
// u64 would turn negative
static inline __attribute__((unused)) @@CT@@ scar_@@T@@_from_u64(uint64_t v) {
    if (v > (uint64_t)@@MAX@@) @@PANIC@@(SCAR_TR("to_@@T@@: %llu is out of the @@T@@ range", "to_@@T@@: %llu esta fuera del rango de @@T@@"), (unsigned long long)v);
    return (@@CT@@)v;
}
// both bounds are exact in a double (the minimum - 1 and the maximum + 1)
static inline @@CT@@ scar_to_@@T@@(double x) {
    if (!(x > @@MIN@@.0 - 1.0 && x < @@MAX@@.0 + 1.0)) @@PANIC@@(SCAR_TR("to_@@T@@: NaN or out of the @@T@@ range", "to_@@T@@: NaN o fuera del rango de @@T@@"));
    return (@@CT@@)x;
}
