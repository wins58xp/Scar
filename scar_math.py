"""exp y ln de SCAR con redondeo correcto: cada uno devuelve el double más cercano al
valor exacto (en empate, el par), salvo con una probabilidad del orden de 1e-11 por
valor (ver abajo). Así no dependen de la libm del sistema: el intérprete (acá), el C
(native/runtime/exp_ln.c) y la GPU (native/gpu/shaders/exp_ln.glsl) hacen la misma
secuencia de cuentas y dan los mismos bits, en Linux, en Windows y en la GPU.

Cómo: todo en doble-double (un número = h + l, dos doubles), con sumas y productos
exactos sin FMA (two_sum de Knuth y two_prod de Dekker con la partición de Veltkamp), y
tablas de scripts/gen_exp_ln.py (scar_math_tables.py). El valor antes del último
redondeo tiene un error medido menor a 2^-36 ulp (exp) y 2^-37 ulp (ln); el resultado
solo puede no ser el redondeado correctamente si el valor exacto cae a menos de eso de la
mitad entre dos doubles. Aun así, los tres lados dan el mismo double: hacen las mismas
operaciones de IEEE-754 (Python como C compilado sin contracción a FMA, -ffp-contract=off).

- exp(x) = 2^k · 2^(j/128) · e^r con n = redondear(x·128/ln2), j = n mod 128, k = n div 128,
  r = x - n·ln2/128 (|r| <= ln2/256, en doble-double con ln2/128 en tres partes) y e^r por
  su serie: r, r²/2 y r³/6 en doble-double, desde r⁴/24 en double.
- ln(x) = e·ln2 + L_i + ln(1+t) con x = 2^e·m, m en [raíz(2)/2, raíz(2)), i =
  redondear((m-1)·256), t = m·r_i - 1 (exacto: el producto con two_prod) y ln(1+t) por su
  serie: hasta t⁴/4 en doble-double, desde t⁵/5 en double. Para i = 0, r_i = 1 y L_i = 0:
  cerca de 1 no se pierde nada al restar.
- Si exp da un subnormal (x < -708.4), redondear primero a 53 bits y después a la grilla
  subnormal se equivoca (doble redondeo; fdlibm lo hace): se redondea una sola vez, contando
  en enteros (N = (yh + yl)·2^(k+1074) redondeado al entero, y el resultado es N·2^-1074).
- Sin divisiones: t³/3 y r³/6 multiplican por 1/3 en doble-double (THIRD_H + THIRD_L). La
  división de doubles de una GPU no tiene por qué redondear bien (Vulkan solo les pide la
  precisión de los floats), y así el shader hace las mismas cuentas.

Cambiar una cuenta acá obliga a cambiarla igual en C y en la GPU: scripts/test_exp_ln.py
compara el intérprete, el C (5 compilaciones) y el valor exacto (con el módulo decimal, 60
dígitos), y scripts/test_gpu_exp_ln.py la GPU contra el intérprete.
"""
import math

from scar_math_tables import (C3, EXP_H, EXP_L, EXP_MAX, INV, L1, L2, L3, LN2H, LN2L, LN_FROM,
                              LN_H, LN_L, LN_R, P4, P5, P6, P7, P8, Q5, Q6, Q7, Q8, Q9, Q10, Q11, R3,
                              R4, R5, R6, R7, R8, SQRT2, THIRD_H, THIRD_L)

_INF = float("inf")
_SPLIT = 134217729.0          # 2^27 + 1 (partición de Veltkamp)
_TINY = 5.551115123125783e-17  # 2^-54: e^x redondea a 1
_HALF_SQRT2 = SQRT2 * 0.5
_ldexp = math.ldexp
_floor = math.floor
_frexp = math.frexp
_TWO1023 = 8.98846567431158e+307   # 2^1023


def _sure(yh, d):
    """El camino rápido: True si yh es seguro el redondeo correcto de yh + d con un error de
    a lo sumo 2^-11 ulp (el medido es menor a 2^-15: ver el comienzo). La distancia a la mitad
    entre yh y su vecino es media ulp, o un cuarto si yh es potencia de 2 y d va hacia el
    cero (abajo los doubles están el doble de juntos)."""
    m, e = _frexp(yh)
    u = _ldexp(1.0, e - 53)
    half = 0.5 * u
    if (m == 0.5 or m == -0.5) and ((d < 0.0) != (yh < 0.0)):
        half = 0.25 * u
    return abs(d) < half - _ldexp(u, -11)


def exp(x):
    x = float(x)
    if not (-746.0 <= x <= EXP_MAX):   # por debajo de -746, e^x < 2^-1075: da 0
        if x != x:
            return x
        return _INF if x > 0.0 else 0.0
    if -_TINY < x < _TINY:
        return 1.0
    n = _floor(x * INV + 0.5)
    j = n & 127
    k = (n - j) // 128
    fn = float(n)
    # r = x - n·ln2/128 en doble-double (x - n·L1 es exacto, n·L2 también)
    a = x - fn * L1
    b = -(fn * L2)
    rh = a + b
    bb = rh - a
    rl = (a - (rh - bb)) + (b - bb)
    rl = rl - fn * L3
    a = rh
    rh = a + rl
    bb = rh - a
    rl = (a - (rh - bb)) + (rl - bb)
    c = _SPLIT * rh
    hh = c - (c - rh)
    hl = rh - hh
    if k > -1022:
        # camino rápido: e^r - 1 = r + w (w en double), y T·e^r = Th + Th·r (exacto) + lo
        th = EXP_H[j]
        tl = EXP_L[j]
        w = rh * rh * (0.5 + rh * (C3 + rh * (P4 + rh * (P5 + rh * P6))))
        pp = w + rl
        zh = th * rh
        c = _SPLIT * th
        ah = c - (c - th)
        al = th - ah
        zl = ((ah * hh - zh) + ah * hl + al * hh) + al * hl
        sh = th + zh
        sl = zh - (sh - th)
        lo = (((sl + zl) + th * pp) + tl) + tl * rh
        yh = sh + lo
        d = lo - (yh - sh)
        if _sure(yh, d):
            if k > 1023:
                return yh * 2.0 * _TWO1023
            return _ldexp(yh, k)
    # el camino exacto (y siempre para un resultado subnormal)
    # s = r²/2
    sh = rh * rh
    sl = ((hh * hh - sh) + hh * hl + hl * hh) + hl * hl
    sl = sl + 2.0 * rh * rl
    sh = 0.5 * sh
    sl = 0.5 * sl
    # c = r³/2 = s·r; d = r³/6 = c/3
    ch = sh * rh
    c = _SPLIT * sh
    ah = c - (c - sh)
    al = sh - ah
    cl = ((ah * hh - ch) + ah * hl + al * hh) + al * hl
    cl = cl + sl * rh + sh * rl
    dh, dl = _third(ch, cl)
    r2 = rh * rh
    tail = r2 * r2 * (P4 + rh * (P5 + rh * (P6 + rh * (P7 + rh * P8))))
    # q = r + s + d (+ lo de menor orden)
    qh = rh + sh
    bb = qh - rh
    ql = (rh - (qh - bb)) + (sh - bb)
    a = qh
    qh = a + dh
    bb = qh - a
    e2 = (a - (qh - bb)) + (dh - bb)
    ql = ql + e2 + (rl + sl + dl + tail)
    a = qh
    qh = a + ql
    bb = qh - a
    ql = (a - (qh - bb)) + (ql - bb)
    # T·(1 + q) = Th + (Th·q + Tl·q + Tl)
    th = EXP_H[j]
    tl = EXP_L[j]
    mh = th * qh
    c = _SPLIT * th
    ah = c - (c - th)
    al = th - ah
    c = _SPLIT * qh
    bh = c - (c - qh)
    bl = qh - bh
    ml = ((ah * bh - mh) + ah * bl + al * bh) + al * bl
    ml = ml + th * ql + tl * qh + tl
    yh = th + mh
    bb = yh - th
    yl = (th - (yh - bb)) + (mh - bb)
    yl = yl + ml
    if k > -1022:
        y = yh + yl
        if k > 1023:
            return y * 2.0 * _TWO1023   # k = 1024: y < 1, y·2·2^1023 no desborda de más
        return _ldexp(y, k)
    # subnormal (o el menor normal): redondear una sola vez a la grilla de 2^-1074,
    # contando en enteros: v + w = (yh + yl)·2^(k+1074), N = v + w redondeado al entero (par
    # en empate) y el resultado es N·2^-1074. Sin cuentas con subnormales (en una GPU que los
    # vuelve cero también da lo mismo).
    a = yh
    yh = a + yl
    yl = yl - (yh - a)                  # normalizado: |yl| <= ulp(yh)/2
    v = _ldexp(yh, k + 1074)            # exacto: k + 1074 está entre -3 y 52
    w = _ldexp(yl, k + 1074)
    f = _floor(v)
    frac = v - f                        # exacto
    if frac - 0.5 > -w or (frac - 0.5 == -w and f - 2.0 * _floor(f * 0.5) == 1.0):
        f = f + 1.0
    return _ldexp(f, -1074)


def _third(ch, cl):
    """(ch + cl)/3 en doble-double, multiplicando por 1/3 = THIRD_H + THIRD_L (sin dividir:
    la división de doubles de una GPU no tiene por qué redondear bien)."""
    dh = ch * THIRD_H
    c = _SPLIT * ch
    ah = c - (c - ch)
    al = ch - ah
    c = _SPLIT * THIRD_H
    bh = c - (c - THIRD_H)
    bl = THIRD_H - bh
    dl = ((ah * bh - dh) + ah * bl + al * bh) + al * bl
    dl = dl + ch * THIRD_L + cl * THIRD_H
    return dh, dl


def ln(x):
    x = float(x)
    if not (0.0 < x < _INF):
        if x != x:
            return x
        if x == 0.0:
            return -_INF
        return _INF if x > 0.0 else float("nan")
    if x == 1.0:
        return 0.0
    m, e = _frexp(x)              # x = m·2^e, m en [0.5, 1): exacto, también subnormales
    if m < _HALF_SQRT2:
        m = m + m
        e = e - 1
    i = _floor((m - 1.0) * 256.0 + 0.5)
    k = i - LN_FROM
    r = LN_R[k]
    # t = m·r - 1, exacto
    ph = m * r
    c = _SPLIT * m
    ah = c - (c - m)
    al = m - ah
    c = _SPLIT * r
    bh = c - (c - r)
    bl = r - bh
    pl = ((ah * bh - ph) + ah * bl + al * bh) + al * bl
    a = ph - 1.0
    th = a + pl
    bb = th - a
    tl = (a - (th - bb)) + (pl - bb)
    # s = t² (exacto)
    sh = th * th
    c = _SPLIT * th
    hh = c - (c - th)
    hl = th - hh
    sl = ((hh * hh - sh) + hh * hl + hl * hh) + hl * hl
    fe = float(e)
    # camino rápido: e·ln2 + L_i + t - t²/2 (exactos) + el resto en double
    w3 = th * sh * (R3 + th * (R4 + th * (R5 + th * (R6 + th * (R7 + th * R8)))))
    a = fe * LN2H
    b = LN_H[k]
    gh = a + b
    bb = gh - a
    gl = (a - (gh - bb)) + (b - bb)
    gl = gl + (LN_L[k] + fe * LN2L)
    y0 = gh + th
    bb = y0 - gh
    e0 = (gh - (y0 - bb)) + (th - bb)
    b = -0.5 * sh
    y1 = y0 + b
    bb = y1 - y0
    e1 = (y0 - (y1 - bb)) + (b - bb)
    lo = ((((e0 + e1) + gl) + (-0.5 * sl + tl)) - th * tl) + w3
    yh = y1 + lo
    d = lo - (yh - y1)
    if _sure(yh, d):
        return yh
    # el camino exacto
    sl = sl + 2.0 * th * tl
    # c = t³ = s·t; d = t³/3
    ch = sh * th
    c = _SPLIT * sh
    ah = c - (c - sh)
    al = sh - ah
    cl = ((ah * hh - ch) + ah * hl + al * hh) + al * hl
    cl = cl + sl * th + sh * tl
    dh, dl = _third(ch, cl)
    # f = t⁴/4 = s²/4
    fh = sh * sh
    c = _SPLIT * sh
    ah = c - (c - sh)
    al = sh - ah
    fl = ((ah * ah - fh) + ah * al + al * ah) + al * al
    fl = fl + 2.0 * sh * sl
    fh = 0.25 * fh
    fl = 0.25 * fl
    tail = fh * th * (Q5 + th * (Q6 + th * (Q7 + th * (Q8 + th * (Q9 + th * (Q10 + th * Q11))))))
    # a = t - s/2 + d - f
    b = -0.5 * sh
    qh = th + b
    bb = qh - th
    ql = (th - (qh - bb)) + (b - bb)
    ql = ql + (tl - 0.5 * sl)
    a = qh
    qh = a + dh
    bb = qh - a
    e2 = (a - (qh - bb)) + (dh - bb)
    a = qh
    b = -fh
    qh = a + b
    bb = qh - a
    e3 = (a - (qh - bb)) + (b - bb)
    ql = ql + e2 + e3 + (dl - fl + tail)
    a = qh
    qh = a + ql
    bb = qh - a
    ql = (a - (qh - bb)) + (ql - bb)
    # e·ln2 + L_i + a
    a = fe * LN2H
    b = LN_H[k]
    bh = a + b
    bb = bh - a
    bl = (a - (bh - bb)) + (b - bb)
    bl = bl + LN_L[k] + fe * LN2L
    a = bh
    bh = a + bl
    bb = bh - a
    bl = (a - (bh - bb)) + (bl - bb)
    yh = bh + qh
    bb = yh - bh
    yl = (bh - (yh - bb)) + (qh - bb)
    yl = yl + (bl + ql)
    return yh + yl
