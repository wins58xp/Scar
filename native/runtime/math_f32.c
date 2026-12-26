// exp, ln, sin and cos of an f32 (and pow, below): the f32 nearest to the exact value, in every f32 there is
// (scripts/test_math_f32.py --todos checks them all). The interpreter (scar_math_f32.py) and the card
// (spirv/f32_math.py) give the same bits. A polynomial in f64, with an error near 2^-51, is enough for
// all but ten inputs, which fall almost on the half between two f32: those are written down.
static inline uint32_t scar_f32_bits(float x) {
    uint32_t u;
    memcpy(&u, &x, sizeof u);
    return u;
}

static inline float scar_f32_from(uint32_t u) {
    float x;
    memcpy(&x, &u, sizeof x);
    return x;
}

static __attribute__((unused)) float scar_exp_f32(float x) {
    if (!(x <= 89.0f)) return x != x ? x : INFINITY;
    if (x < -104.0f) return 0.0f;
    double d = x, n = floor(d * SCAR_F32_INV_LN2 + 0.5);
    double r = (d - n * SCAR_F32_LN2_1) - n * SCAR_F32_LN2_2, p = scar_f32_exp_c[13];
    for (int k = 12; k >= 0; k--) p = p * r + scar_f32_exp_c[k];
    double y = 1.0 + (r + r * r * p), scale;
    uint64_t e = (uint64_t)(1023 + (int64_t)n) << 52;
    memcpy(&scale, &e, sizeof scale);
    return (float)(y * scale);   // the only rounding to f32, also in a subnormal
}

static __attribute__((unused)) float scar_ln_f32(float x) {
    if (!(x > 0.0f)) return x == 0.0f ? -INFINITY : x != x ? x : NAN;
    if (x > 3.4028235e38f) return x;
    uint32_t u = scar_f32_bits(x);
    switch (u) {
    SCAR_F32_LN_X_CASES
    default: break;
    }
    int e = -127;
    if (u < 0x800000u) {          // a subnormal: x·2^23 is exact
        u = scar_f32_bits(x * 8388608.0f);
        e -= 23;
    }
    e += (int)(u >> 23);
    uint32_t i = (u >> 18) & 31;
    double m = (double)scar_f32_from((u & 0x7fffffu) | 0x3f800000u);
    if (i >= 13) {                // m in [0.7, 1.41): near 1, e = 0 from both sides
        m *= 0.5;
        e++;
    }
    double t = m * scar_f32_ln_r[i] - 1.0, p = scar_f32_ln_c[12];   // t is exact
    for (int k = 11; k >= 0; k--) p = p * t + scar_f32_ln_c[k];
    double a = e * SCAR_F32_LN2_1 + scar_f32_ln_l[i], b = a + t, c = (a - b) + t;
    return (float)(b + (c + (t * t * p + e * SCAR_F32_LN2_2)));
}

// sin (quarter 0) or cos (1) of |x|, x finite
static double scar_f32_wave(uint32_t a, uint32_t quarter) {
    double r;
    uint32_t q;
    if (a < 0x49800000u) {        // up to 2^20: x - n·pi/2 with pi/2 in three parts (the first two are exact)
        double d = scar_f32_from(a), n = floor(d * SCAR_F32_INV_PIO2 + 0.5);
        q = (uint32_t)n;
        double one = d - n * SCAR_F32_PIO2_1, two = n * SCAR_F32_PIO2_2, s = one - two;
        r = s - (n * SCAR_F32_PIO2_3 - ((one - s) - two));
    } else {
        // x = m·2^e: m by the 128 bits of 2/pi that matter (the ones before give multiples of 4)
        uint32_t m = (a & 0x7fffffu) | 0x800000u, at = (a >> 23) - 120, k = at >> 5, s = at & 31, z[4];
        uint64_t carry = 0;
        for (int j = 3; j >= 0; j--) {
            uint64_t two = (uint64_t)scar_f32_two_over_pi[k + (uint32_t)j] << 32 | scar_f32_two_over_pi[k + (uint32_t)j + 1];
            carry += (uint64_t)(uint32_t)(two >> (32 - s)) * m;
            z[j] = (uint32_t)carry;
            carry >>= 32;
        }
        q = z[0] >> 30;
        uint32_t flip = z[0] & 0x20000000u ? 0xffffffffu : 0;   // over half a quarter: from the next one, down
        q += flip & 1;
        double f = (double)((z[0] ^ flip) & 0x3fffffffu) * 0x1p-30 + (double)(z[1] ^ flip) * 0x1p-62
                 + (double)(z[2] ^ flip) * 0x1p-94;
        r = (flip ? -f : f) * SCAR_F32_PIO2;
    }
    q += quarter;
    double s = r * r, y;
    if (q & 1) {
        double p = scar_f32_cos_c[8];
        for (int k = 7; k >= 0; k--) p = p * s + scar_f32_cos_c[k];
        y = 1.0 - (0.5 * s - s * s * p);
    } else {
        double p = scar_f32_sin_c[8];
        for (int k = 7; k >= 0; k--) p = p * s + scar_f32_sin_c[k];
        y = r + r * (s * p);
    }
    return q & 2 ? -y : y;
}

static float scar_f32_sin(uint32_t a) {
    switch (a) {
    SCAR_F32_SIN_X_CASES
    default: return (float)scar_f32_wave(a, 0);
    }
}

static __attribute__((unused)) float scar_sin_f32(float x) {
    uint32_t a = scar_f32_bits(x) & 0x7fffffffu;
    if (a >= 0x7f800000u) return NAN;
    if (a == 0) return x;
    float y = scar_f32_sin(a);
    return x < 0.0f ? -y : y;
}

static __attribute__((unused)) float scar_cos_f32(float x) {
    uint32_t a = scar_f32_bits(x) & 0x7fffffffu;
    if (a >= 0x7f800000u) return NAN;
    switch (a) {
    SCAR_F32_COS_X_CASES
    default: return (float)scar_f32_wave(a, 1);
    }
}

// pow of f32: the f32 nearest to the exact x^y, in two steps. The first gives e^(y ln x) in f64 with an error
// under 2^-50, which is enough unless it falls almost on the half between two f32 (one time in millions).
// The second does it again with twice the bits: the only values closer than 2^-95 to a half are the ones that
// are exactly there (4097^2). All with + - * of f64, so the card does the same (spirv/f32_math.py).
typedef struct { double h, t; } ScarF64Two;   // the sum of both, t under half a unit of h

static inline ScarF64Two scar_two_sum(double a, double b) {   // |a| >= |b|, or any if a is 0
    double h = a + b;
    return (ScarF64Two){ h, (a - h) + b };
}

static inline ScarF64Two scar_two_add(ScarF64Two a, ScarF64Two b) {
    double h = a.h + b.h, v = h - a.h, e = (a.h - (h - v)) + (b.h - v);
    double t = a.t + b.t, w = t - a.t, d = (a.t - (t - w)) + (b.t - w);
    ScarF64Two s = scar_two_sum(h, e + t);
    return scar_two_sum(s.h, s.t + d);
}

static inline ScarF64Two scar_two_mul(ScarF64Two a, ScarF64Two b) {
    double p = a.h * 134217729.0, q = b.h * 134217729.0;       // 2^27 + 1: each one in halves of 26 bits
    double a1 = p - (p - a.h), b1 = q - (q - b.h), a2 = a.h - a1, b2 = b.h - b1, h = a.h * b.h;
    double e = ((a1 * b1 - h) + a1 * b2 + a2 * b1) + a2 * b2;
    return scar_two_sum(h, e + (a.h * b.t + a.t * b.h));
}

// e^(y (e ln 2 + l + ln(1 + t))) with twice the bits
static __attribute__((noinline)) float scar_pow_f32_long(double e, uint32_t i, double t, double y) {
    ScarF64Two s = { scar_f32_pow_ln_c_h[21], scar_f32_pow_ln_c_t[21] }, ln2 = { scar_f32_pow_ln2_h[0], scar_f32_pow_ln2_t[0] };
    for (int k = 20; k >= 0; k--)
        s = scar_two_add(scar_two_mul(s, (ScarF64Two){ t, 0.0 }), (ScarF64Two){ scar_f32_pow_ln_c_h[k], scar_f32_pow_ln_c_t[k] });
    s = scar_two_mul(s, (ScarF64Two){ t, 0.0 });
    s = scar_two_add(scar_two_add(scar_two_mul(ln2, (ScarF64Two){ e, 0.0 }), (ScarF64Two){ scar_f32_pow_l_h[i], scar_f32_pow_l_t[i] }), s);
    ScarF64Two z = scar_two_mul(s, (ScarF64Two){ y, 0.0 });
    double n = floor(z.h * SCAR_F32_INV_LN2 + 0.5);
    ScarF64Two r = scar_two_add(z, scar_two_mul(ln2, (ScarF64Two){ -n, 0.0 }));
    r.h *= 0.00390625;
    r.t *= 0.00390625;
    s = (ScarF64Two){ scar_f32_pow_exp_c_h[10], scar_f32_pow_exp_c_t[10] };
    for (int k = 9; k >= 0; k--)
        s = scar_two_add(scar_two_mul(s, r), (ScarF64Two){ scar_f32_pow_exp_c_h[k], scar_f32_pow_exp_c_t[k] });
    s = scar_two_mul(s, r);                                    // e^r - 1, and 8 times (1 + s)^2 - 1
    for (int k = 0; k < 8; k++) s = scar_two_add((ScarF64Two){ 2.0 * s.h, 2.0 * s.t }, scar_two_mul(s, s));
    s = scar_two_add((ScarF64Two){ 1.0, 0.0 }, s);
    uint64_t u, up = (uint64_t)(1023 + (int64_t)n) << 52;
    memcpy(&u, &s.h, sizeof u);
    // the rounding to f32 is only one: what is left in t goes to the last bit of h, unless it is nothing
    if (!(u & 1) && fabs(s.t) > s.h * 0x1p-95) u = s.t > 0.0 ? u + 1 : u - 1;
    double v, scale;
    memcpy(&v, &u, sizeof v);
    memcpy(&scale, &up, sizeof scale);
    return (float)(v * scale);
}

static __attribute__((unused)) float scar_pow_f32(float x, float y) {
    uint32_t ux = scar_f32_bits(x), uy = scar_f32_bits(y), a = ux & 0x7fffffffu, b = uy & 0x7fffffffu;
    if (b == 0 || ux == 0x3f800000u) return 1.0f;
    if (a > 0x7f800000u) return scar_f32_from(ux | 0x400000u);
    if (b > 0x7f800000u) return scar_f32_from(uy | 0x400000u);
    uint32_t up = uy >> 31 ^ 1;                                // y > 0
    if (b == 0x7f800000u) return a == 0x3f800000u ? 1.0f : (a > 0x3f800000u) == up ? INFINITY : 0.0f;
    uint32_t whole = 1, odd = 0;                               // y is an integer; it is odd
    if (b < 0x3f800000u) whole = 0;
    else if (b < 0x4b800000u) {                                // (from 2^24 on, all are even)
        uint32_t m = (b & 0x7fffffu) | 0x800000u, k = 150 - (b >> 23);
        whole = (m & ((1u << k) - 1)) == 0;
        odd = whole & (m >> k);
    }
    uint32_t sign = ux & (odd & 1) << 31;
    if (a == 0 || a == 0x7f800000u) return scar_f32_from(sign | ((a != 0) == up ? 0x7f800000u : 0));
    if (ux >> 31 && !whole) return NAN;
    if (a == 0x3f800000u) return scar_f32_from(sign | a);
    // ln x = e ln 2 + l + ln(1 + t), as in scar_ln_f32, with its error under 2^-58 of it
    int e = -127;
    if (a < 0x800000u) {
        a = scar_f32_bits(scar_f32_from(a) * 8388608.0f);
        e -= 23;
    }
    e += (int)(a >> 23);
    uint32_t i = (a >> 18) & 31;
    double m = (double)scar_f32_from((a & 0x7fffffu) | 0x3f800000u);
    if (i >= 13) {
        m *= 0.5;
        e++;
    }
    double t = m * scar_f32_ln_r[i] - 1.0, p = scar_f32_ln_c[12], g = y;
    for (int k = 11; k >= 0; k--) p = p * t + scar_f32_ln_c[k];
    double l = e * SCAR_F32_LN2_1 + scar_f32_pow_l1[i], h = l + t;
    double rest = ((l - h) + t) + (t * t * p + (e * SCAR_F32_LN2_2 + scar_f32_pow_l2[i])), top;
    uint64_t u;
    memcpy(&u, &h, sizeof u);
    u &= 0xffffffff00000000u;                                  // 21 bits: times y it is exact
    memcpy(&top, &u, sizeof top);
    double z1 = g * top, z2 = g * (h - top) + g * rest, z = z1 + z2;
    if (z > 89.0) return scar_f32_from(sign | 0x7f800000u);
    if (z < -104.0) return scar_f32_from(sign);
    double n = floor(z * SCAR_F32_INV_LN2 + 0.5);
    double r = (z1 - n * SCAR_F32_LN2_1) + (z2 - n * SCAR_F32_LN2_2), q = scar_f32_exp_c[13], scale;
    for (int k = 12; k >= 0; k--) q = q * r + scar_f32_exp_c[k];
    double v = 1.0 + (r + r * r * q);
    u = (uint64_t)(1023 + (int64_t)n) << 52;
    memcpy(&scale, &u, sizeof scale);
    float low = (float)(v * (1.0 - 0x1p-47) * scale), high = (float)(v * (1.0 + 0x1p-47) * scale);
    if (low != high) low = scar_pow_f32_long(e, i, t, g);
    return scar_f32_from(sign | scar_f32_bits(low));
}
