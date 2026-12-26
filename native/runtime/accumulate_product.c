// c.accumulate_product(a, b, m, k, n): c (m x n) += a (m x k) · b (k x n), all three row by row.
// Each c[i][j] adds its k products in order (p = 0, 1, ...), rounding each product and each sum
// (no FMA: scar build compiles with -ffp-contract=off), so it gives the same result, bit for bit, as
// the interpreter's loop. To go fast, a tile of 4 rows x 2W columns of c stays in registers
// while p runs, over a strip of b copied contiguously that stays in the L2 cache. The vectors are GCC/clang's (32 bytes):
// with AVX they fit in one ymm register, and without AVX the compiler splits them in two.
#if !defined(__TINYC__)
typedef @@T@@ scar_vp_@@NP@@ __attribute__((vector_size(32)));
static inline __attribute__((always_inline)) scar_vp_@@NP@@ scar_vp_cargar_@@NP@@(const @@T@@ *p) {
    scar_vp_@@NP@@ v;
    memcpy(&v, p, sizeof v);
    return v;
}
static inline __attribute__((always_inline)) void scar_vp_save_@@NP@@(@@T@@ *p, scar_vp_@@NP@@ v) {
    memcpy(p, &v, sizeof v);
}
#endif
static __attribute__((unused)) void scar_vec_accumulate_product_@@NP@@(@@VEC@@ c, @@VEC@@ a, @@VEC@@ b,
                                                                     int32_t m, int32_t k, int32_t n) {
    if (m < 0 || k < 0 || n < 0)
        @@PANIC@@(SCAR_TR("accumulate_product: m, k and n cannot be negative (%d, %d and %d)", "accumulate_product: m, k y n no pueden ser negativos (%d, %d y %d)"), m, k, n);
    if ((int64_t)c.len != (int64_t)m * n || (int64_t)a.len != (int64_t)m * k || (int64_t)b.len != (int64_t)k * n)
        @@PANIC@@(SCAR_TR("accumulate_product: the lengths do not match m = %d, k = %d and n = %d (c: %d, a: %d, b: %d)", "accumulate_product: los largos no calzan con m = %d, k = %d y n = %d (c: %d, a: %d, b: %d)"),
                  m, k, n, c.len, a.len, b.len);
    if (c.len > 0 && ((a.len > 0 && c.data < a.data + a.len && a.data < c.data + c.len) ||
                      (b.len > 0 && c.data < b.data + b.len && b.data < c.data + c.len)))
        @@PANIC@@(SCAR_TR("accumulate_product: c cannot overlap with a or b", "accumulate_product: c no puede pisarse con a ni con b"));
    @@T@@ *restrict C = c.data;
    const @@T@@ *A = a.data;
    const @@T@@ *B = b.data;
#if defined(__TINYC__)
    // tcc takes vector_size and ignores it (a "vector" of one number): everything through the plain
    // loop below, which gives the same bits
    int32_t m4 = 0, n2 = 0;
#else
    enum { W = 32 / sizeof(@@T@@) };
    int32_t m4 = m - m % 4, n2 = n - n % (2 * W);
    // The strip of b, 2W columns wide, copied contiguously (k x 2W): each round of p reads 64
    // contiguous bytes, and the strip (64 KB with k = 1024 in f32) stays in the L2 cache while
    // all the rows of c go through it. Copying changes no number and not the order of the sums.
    @@T@@ *strip = (m4 > 0 && n2 > 0 && k > 0) ? scar_malloc((size_t)k * 2 * W * sizeof(@@T@@)) : NULL;
    for (int32_t j = 0; strip && j < n2; j += 2 * W) {
        for (int32_t p = 0; p < k; p++) memcpy(strip + (size_t)p * 2 * W, B + (size_t)p * n + j, 2 * W * sizeof(@@T@@));
        for (int32_t i = 0; i < m4; i += 4) {
            const @@T@@ *a0 = A + (size_t)i * k, *a1 = a0 + k, *a2 = a1 + k, *a3 = a2 + k;
            @@T@@ *c0 = C + (size_t)i * n + j, *c1 = c0 + n, *c2 = c1 + n, *c3 = c2 + n;
            scar_vp_@@NP@@ s00 = scar_vp_cargar_@@NP@@(c0), s01 = scar_vp_cargar_@@NP@@(c0 + W);
            scar_vp_@@NP@@ s10 = scar_vp_cargar_@@NP@@(c1), s11 = scar_vp_cargar_@@NP@@(c1 + W);
            scar_vp_@@NP@@ s20 = scar_vp_cargar_@@NP@@(c2), s21 = scar_vp_cargar_@@NP@@(c2 + W);
            scar_vp_@@NP@@ s30 = scar_vp_cargar_@@NP@@(c3), s31 = scar_vp_cargar_@@NP@@(c3 + W);
            const @@T@@ *bp = strip;
            for (int32_t p = 0; p < k; p++, bp += 2 * W) {
                scar_vp_@@NP@@ b0 = scar_vp_cargar_@@NP@@(bp), b1 = scar_vp_cargar_@@NP@@(bp + W);
                @@T@@ x0 = a0[p], x1 = a1[p], x2 = a2[p], x3 = a3[p];
                s00 = s00 + b0 * x0; s01 = s01 + b1 * x0;
                s10 = s10 + b0 * x1; s11 = s11 + b1 * x1;
                s20 = s20 + b0 * x2; s21 = s21 + b1 * x2;
                s30 = s30 + b0 * x3; s31 = s31 + b1 * x3;
            }
            scar_vp_save_@@NP@@(c0, s00); scar_vp_save_@@NP@@(c0 + W, s01);
            scar_vp_save_@@NP@@(c1, s10); scar_vp_save_@@NP@@(c1 + W, s11);
            scar_vp_save_@@NP@@(c2, s20); scar_vp_save_@@NP@@(c2 + W, s21);
            scar_vp_save_@@NP@@(c3, s30); scar_vp_save_@@NP@@(c3 + W, s31);
        }
    }
    scar_free(strip);
#endif
    // the columns left over from the rows in groups of 4: each element with its k products, in order
    for (int32_t i = 0; i < m4; i++) {
        for (int32_t j = n2; j < n; j++) {
            @@T@@ s = C[(size_t)i * n + j];
            for (int32_t p = 0; p < k; p++) s = s + A[(size_t)i * k + p] * B[(size_t)p * n + j];
            C[(size_t)i * n + j] = s;
        }
    }
    int32_t i = m4;
    // the rows left over: row of c plus row of b times a number, p in order
    for (; i < m; i++) {
        @@T@@ *ci = C + (size_t)i * n;
        for (int32_t p = 0; p < k; p++) {
            @@T@@ x = A[(size_t)i * k + p];
            const @@T@@ *bp = B + (size_t)p * n;
            for (int32_t j = 0; j < n; j++) ci[j] = ci[j] + x * bp[j];
        }
    }
}

