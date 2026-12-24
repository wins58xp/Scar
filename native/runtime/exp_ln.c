// exp y ln de SCAR con redondeo correcto, sin la libm: las mismas cuentas que scar_math.py
// (el intérprete) y native/gpu/shaders/exp_ln.glsl, así los tres dan los mismos bits.
// Doble-double con sumas exactas (two_sum) y productos exactos; un camino rápido que se usa
// cuando ya se sabe el redondeo y uno exacto para los casos dudosos. El programa se compila
// con -ffp-contract=off: cada cuenta se redondea sola. Explicación y medidas: scar_math.py.
// Las tablas (exp_ln_tables.c) las genera scripts/gen_exp_ln.py.
//
// El error exacto de un producto, a·b - RN(a·b), sale con fma(): da el mismo double que la
// partición de Veltkamp-Dekker que usan el intérprete y la GPU, porque los dos son exactos.

// (ch + cl)/3 en doble-double, multiplicando por 1/3 en doble-double (sin dividir)
static inline void scar_expln_third(double ch, double cl, double *dh, double *dl) {
    double h = ch * SCAR_EXPLN_THIRD_H;
    double l = fma(ch, SCAR_EXPLN_THIRD_H, -h);
    l = l + ch * SCAR_EXPLN_THIRD_L + cl * SCAR_EXPLN_THIRD_H;
    *dh = h;
    *dl = l;
}

// 2^k exacto, para -1022 <= k <= 1023 (sin ldexp: es una llamada a la libm)
static inline double scar_expln_pow2(int k) {
    uint64_t u = (uint64_t)(k + 1023) << 52;
    double r;
    memcpy(&r, &u, sizeof r);
    return r;
}

// el camino rápido: ¿es yh seguro el redondeo correcto de yh + d, con un error de a lo sumo
// 2^-11 ulp? (ver _sure en scar_math.py; yh es normal y |yh| > 2^-960)
static inline int scar_expln_sure(double yh, double d) {
    uint64_t b;
    memcpy(&b, &yh, sizeof b);
    int be = (int)((b >> 52) & 0x7FF);                // exponente con su sesgo
    double u = scar_expln_pow2(be - 1023 - 52);        // ulp(yh)
    double half = 0.5 * u;
    if ((b & 0xFFFFFFFFFFFFFull) == 0 && ((d < 0.0) != (yh < 0.0))) half = 0.25 * u;
    return fabs(d) < half - u * 0x1p-11;
}

static double scar_exp(double x) {
    if (!(-746.0 <= x && x <= SCAR_EXPLN_EXP_MAX)) {
        if (x != x) return x;
        return x > 0.0 ? (double)INFINITY : 0.0;
    }
    if (-0x1p-54 < x && x < 0x1p-54) return 1.0;
    double fn = floor(x * SCAR_EXPLN_INV + 0.5);
    int n = (int)fn;
    int j = n & 127;
    int k = (n - j) / 128;
    double a, b, bb, rh, rl, sh, sl, ch, cl, dh, dl, r2, tail;
    double qh, ql, e2, th, tl, mh, ml, yh, yl;
    a = x - fn * SCAR_EXPLN_L1;
    b = -(fn * SCAR_EXPLN_L2);
    rh = a + b;
    bb = rh - a;
    rl = (a - (rh - bb)) + (b - bb);
    rl = rl - fn * SCAR_EXPLN_L3;
    a = rh;
    rh = a + rl;
    bb = rh - a;
    rl = (a - (rh - bb)) + (rl - bb);
    if (k > -1022) {
        // camino rápido
        th = scar_exp_th[j];
        tl = scar_exp_tl[j];
        double w = rh * rh * (0.5 + rh * (SCAR_EXPLN_C3 + rh * (SCAR_EXPLN_P4 + rh * (SCAR_EXPLN_P5 + rh * SCAR_EXPLN_P6))));
        double pp = w + rl;
        double zh = th * rh;
        double zl = fma(th, rh, -zh);
        sh = th + zh;
        sl = zh - (sh - th);
        double lo = (((sl + zl) + th * pp) + tl) + tl * rh;
        yh = sh + lo;
        double d = lo - (yh - sh);
        if (scar_expln_sure(yh, d)) {
            if (k > 1023) return yh * 2.0 * 0x1p1023;
            return yh * scar_expln_pow2(k);
        }
    }
    // el camino exacto (y siempre para un resultado subnormal)
    sh = rh * rh;
    sl = fma(rh, rh, -sh);
    sl = sl + 2.0 * rh * rl;
    sh = 0.5 * sh;
    sl = 0.5 * sl;
    ch = sh * rh;
    cl = fma(sh, rh, -ch);
    cl = cl + sl * rh + sh * rl;
    scar_expln_third(ch, cl, &dh, &dl);
    r2 = rh * rh;
    tail = r2 * r2 * (SCAR_EXPLN_P4 + rh * (SCAR_EXPLN_P5 + rh * (SCAR_EXPLN_P6 + rh * (SCAR_EXPLN_P7 + rh * SCAR_EXPLN_P8))));
    qh = rh + sh;
    bb = qh - rh;
    ql = (rh - (qh - bb)) + (sh - bb);
    a = qh;
    qh = a + dh;
    bb = qh - a;
    e2 = (a - (qh - bb)) + (dh - bb);
    ql = ql + e2 + (rl + sl + dl + tail);
    a = qh;
    qh = a + ql;
    bb = qh - a;
    ql = (a - (qh - bb)) + (ql - bb);
    th = scar_exp_th[j];
    tl = scar_exp_tl[j];
    mh = th * qh;
    ml = fma(th, qh, -mh);
    ml = ml + th * ql + tl * qh + tl;
    yh = th + mh;
    bb = yh - th;
    yl = (th - (yh - bb)) + (mh - bb);
    yl = yl + ml;
    if (k > -1022) {
        double y = yh + yl;
        if (k > 1023) return y * 2.0 * 0x1p1023;
        return y * scar_expln_pow2(k);
    }
    // subnormal (o el menor normal): un solo redondeo a la grilla de 2^-1074, contando en
    // enteros (ver scar_math.py)
    a = yh;
    yh = a + yl;
    yl = yl - (yh - a);
    double v = ldexp(yh, k + 1074);
    double w = ldexp(yl, k + 1074);
    double f = floor(v);
    double frac = v - f;
    if (frac - 0.5 > -w || (frac - 0.5 == -w && f - 2.0 * floor(f * 0.5) == 1.0)) f = f + 1.0;
    return ldexp(f, -1074);
}

static double scar_ln(double x) {
    if (!(0.0 < x && x < (double)INFINITY)) {
        if (x != x) return x;
        if (x == 0.0) return -(double)INFINITY;
        return x > 0.0 ? (double)INFINITY : (double)NAN;
    }
    if (x == 1.0) return 0.0;
    // frexp con los bits (la de la libm es una llamada): x = m·2^e, m en [0.5, 1)
    int e = 0;
    uint64_t xb;
    memcpy(&xb, &x, sizeof xb);
    if (xb < 0x0010000000000000ull) {          // subnormal: se escala (exacto) para que sea normal
        x = x * 0x1p54;
        memcpy(&xb, &x, sizeof xb);
        e = -54;
    }
    e += (int)(xb >> 52) - 1022;
    xb = (xb & 0x000FFFFFFFFFFFFFull) | 0x3FE0000000000000ull;
    double m;
    memcpy(&m, &xb, sizeof m);
    if (m < SCAR_EXPLN_SQRT2 * 0.5) {
        m = m + m;
        e = e - 1;
    }
    int i = (int)floor((m - 1.0) * 256.0 + 0.5);
    int k = i - SCAR_EXPLN_LN_FROM;
    double r = scar_ln_r[k];
    double a, b, bb, ph, pl, th, tl, sh, sl, ch, cl, dh, dl, fh, fl, tail, qh, ql, e2, e3, yh, yl;
    ph = m * r;
    pl = fma(m, r, -ph);
    a = ph - 1.0;
    th = a + pl;
    bb = th - a;
    tl = (a - (th - bb)) + (pl - bb);
    sh = th * th;
    sl = fma(th, th, -sh);
    double fe = (double)e;
    {
        // camino rápido
        double w3 = th * sh * (SCAR_EXPLN_R3 + th * (SCAR_EXPLN_R4 + th * (SCAR_EXPLN_R5 + th * (SCAR_EXPLN_R6
                    + th * (SCAR_EXPLN_R7 + th * SCAR_EXPLN_R8)))));
        a = fe * SCAR_EXPLN_LN2H;
        b = scar_ln_h[k];
        double gh = a + b;
        bb = gh - a;
        double gl = (a - (gh - bb)) + (b - bb);
        gl = gl + (scar_ln_l[k] + fe * SCAR_EXPLN_LN2L);
        double y0 = gh + th;
        bb = y0 - gh;
        double e0 = (gh - (y0 - bb)) + (th - bb);
        b = -0.5 * sh;
        double y1 = y0 + b;
        bb = y1 - y0;
        double e1 = (y0 - (y1 - bb)) + (b - bb);
        double lo = ((((e0 + e1) + gl) + (-0.5 * sl + tl)) - th * tl) + w3;
        yh = y1 + lo;
        double d = lo - (yh - y1);
        if (scar_expln_sure(yh, d)) return yh;
    }
    // el camino exacto
    sl = sl + 2.0 * th * tl;
    ch = sh * th;
    cl = fma(sh, th, -ch);
    cl = cl + sl * th + sh * tl;
    scar_expln_third(ch, cl, &dh, &dl);
    fh = sh * sh;
    fl = fma(sh, sh, -fh);
    fl = fl + 2.0 * sh * sl;
    fh = 0.25 * fh;
    fl = 0.25 * fl;
    tail = fh * th * (SCAR_EXPLN_Q5 + th * (SCAR_EXPLN_Q6 + th * (SCAR_EXPLN_Q7 + th * (SCAR_EXPLN_Q8 + th * (SCAR_EXPLN_Q9
           + th * (SCAR_EXPLN_Q10 + th * SCAR_EXPLN_Q11))))));
    b = -0.5 * sh;
    qh = th + b;
    bb = qh - th;
    ql = (th - (qh - bb)) + (b - bb);
    ql = ql + (tl - 0.5 * sl);
    a = qh;
    qh = a + dh;
    bb = qh - a;
    e2 = (a - (qh - bb)) + (dh - bb);
    a = qh;
    b = -fh;
    qh = a + b;
    bb = qh - a;
    e3 = (a - (qh - bb)) + (b - bb);
    ql = ql + e2 + e3 + (dl - fl + tail);
    a = qh;
    qh = a + ql;
    bb = qh - a;
    ql = (a - (qh - bb)) + (ql - bb);
    a = fe * SCAR_EXPLN_LN2H;
    b = scar_ln_h[k];
    double bh = a + b;
    bb = bh - a;
    double bl = (a - (bh - bb)) + (b - bb);
    bl = bl + scar_ln_l[k] + fe * SCAR_EXPLN_LN2L;
    a = bh;
    bh = a + bl;
    bb = bh - a;
    bl = (a - (bh - bb)) + (bl - bb);
    yh = bh + qh;
    bb = yh - bh;
    yl = (bh - (yh - bb)) + (qh - bb);
    yl = yl + (bl + ql);
    return yh + yl;
}
