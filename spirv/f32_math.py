"""Las cuentas de f32 que Vulkan no promete exactas, escritas con las que sí: `/`, `%`, sqrt, floor, exp, ln,
sin, cos y pow. Cada una da el f32 más cercano al valor exacto, como el C y el intérprete.

- `/` y sqrt: la estimación de la tarjeta (Vulkan le permite unos ulp de error) y el resto exacto en
  enteros de 32 bits, que entra aunque los productos no.
- exp, ln, sin, cos y pow: los polinomios en f64 de native/runtime/math_f32.c, con las mismas constantes y las
  mismas excepciones (scar_math_f32_tables.py). Una tarjeta sin f64 no arma ese programa y el launch
  corre en la CPU.
"""
import scar_math_f32_tables as T
from spirv.builder import CAP_FLOAT64, Function, GLSL_FIND_UMSB, GLSL_FLOOR, GLSL_SQRT, SC_PRIVATE

def _f32_parts(p, name, n_params=2):
    """Los bits de los parámetros y las cuentas sobre ellos: todo en uint/int, donde Vulkan es exacto."""
    m = p.m
    f = Function(m, p.float, (p.float,) * n_params, name)
    c, ci = m.c_uint, m.c_int

    def op(name_, a, b):
        return f.op(name_, p.uint, a, b)

    def iop(name_, a, b):
        return f.op(name_, p.int, a, b)

    def test(name_, a, b):
        return f.op(name_, p.bool, a, b)

    def give(cond, bits):
        then, merge = f.if_(cond)
        f.begin(then)
        f.emit("ReturnValue", f.op("Bitcast", p.float, bits))
        f.begin(merge)

    def split(x):
        """El exponente y la mantisa de 24 bits (2^23 <= m < 2^24) de |x| > 0 finito."""
        e = f.op("Bitcast", p.int, op("ShiftRightLogical", x, c(23)))
        frac = op("BitwiseAnd", x, c(0x7FFFFF))
        sub = test("IEqual", e, ci(0))
        top = f.ext(p.uint, GLSL_FIND_UMSB, op("BitwiseOr", frac, c(1)))
        k = op("ISub", c(23), top)
        k = f.op("Select", p.uint, sub, k, c(0))
        man = f.op("Select", p.uint, sub, op("ShiftLeftLogical", frac, k), op("BitwiseOr", frac, c(0x800000)))
        exp = f.op("Select", p.int, sub, iop("ISub", ci(1), f.op("Bitcast", p.int, k)), e)
        return exp, man

    return f, c, ci, op, iop, test, give, split


def _nan(c, op, test, give, ua, ub, A, B):
    """Un nan que entra sale (silencioso), como en la CPU: el de a, y si no el de b."""
    give(test("UGreaterThan", A, c(0x7F800000)), op("BitwiseOr", ua, c(0x400000)))
    give(test("UGreaterThan", B, c(0x7F800000)), op("BitwiseOr", ub, c(0x400000)))


def div(p):
    """a / b redondeado al par más cercano. q0 = ma/mb según la tarjeta (Vulkan promete 2,5 ulp); el resto
    ma·2^24 - q0·mb entra en 32 bits aunque los productos no, así que se corrige exacto."""
    m = p.m
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_div")
    ua, ub = (f.op("Bitcast", p.uint, x) for x in f.params)
    A, B = (op("BitwiseAnd", x, c(0x7FFFFFFF)) for x in (ua, ub))
    s = op("BitwiseAnd", op("BitwiseXor", ua, ub), c(0x80000000))
    inf, zero = c(0x7F800000), c(0)
    _nan(c, op, test, give, ua, ub, A, B)
    a0, b0, ai, bi = (test("IEqual", x, y) for x, y in ((A, zero), (B, zero), (A, inf), (B, inf)))
    both = f.op("LogicalOr", p.bool, f.op("LogicalAnd", p.bool, a0, b0), f.op("LogicalAnd", p.bool, ai, bi))
    give(both, c(0xFFC00000))
    give(f.op("LogicalOr", p.bool, ai, b0), op("BitwiseOr", s, inf))
    give(f.op("LogicalOr", p.bool, a0, bi), s)
    ea, ma = split(A)
    eb, mb = split(B)
    e = iop("ISub", ea, eb)
    less = test("ULessThan", ma, mb)
    ma = f.op("Select", p.uint, less, op("ShiftLeftLogical", ma, c(1)), ma)
    e = f.op("Select", p.int, less, iop("ISub", e, ci(1)), e)
    fb = f.op("ConvertUToF", p.float, mb)
    est = f.fop("FMul", f.fop("FDiv", f.op("ConvertUToF", p.float, ma), fb), m.c_float(16777216.0))
    q = f.op("ConvertFToU", p.uint, est)
    r = f.op("Bitcast", p.int, op("ISub", op("ShiftLeftLogical", ma, c(24)), op("IMul", q, mb)))
    imb = f.op("Bitcast", p.int, mb)
    k = f.op("ConvertFToS", p.int, f.fop("FDiv", f.op("ConvertSToF", p.float, r), fb))
    r = iop("ISub", r, iop("IMul", k, imb))
    q = op("IAdd", q, f.op("Bitcast", p.uint, k))
    for _ in range(2):
        neg = test("SLessThan", r, ci(0))
        r = f.op("Select", p.int, neg, iop("IAdd", r, imb), r)
        q = f.op("Select", p.uint, neg, op("ISub", q, c(1)), q)
    over = test("SGreaterThanEqual", r, imb)
    r = f.op("Select", p.int, over, iop("ISub", r, imb), r)
    q = f.op("Select", p.uint, over, op("IAdd", q, c(1)), q)
    # a/b = (q + r/mb) · 2^(e-24), con 2^24 <= q < 2^25
    exp = iop("IAdd", e, ci(127))
    give(test("SGreaterThanEqual", exp, ci(255)), op("BitwiseOr", s, inf))
    normal = test("SGreaterThanEqual", exp, ci(1))
    far = iop("ISub", ci(2), exp)
    far = f.op("Select", p.int, test("SGreaterThan", far, ci(31)), ci(31), far)
    sh = f.op("Bitcast", p.uint, f.op("Select", p.int, normal, ci(1), far))
    man = op("ShiftRightLogical", q, sh)
    rem = op("BitwiseAnd", q, op("ISub", op("ShiftLeftLogical", c(1), sh), c(1)))
    half = op("ShiftLeftLogical", c(1), op("ISub", sh, c(1)))
    odd = test("INotEqual", op("BitwiseAnd", man, c(1)), zero)
    tie = f.op("LogicalAnd", p.bool, test("IEqual", rem, half),
               f.op("LogicalOr", p.bool, test("INotEqual", r, ci(0)), odd))
    up = f.op("Select", p.uint, f.op("LogicalOr", p.bool, test("UGreaterThan", rem, half), tie), c(1), zero)
    base = op("ShiftLeftLogical", f.op("Bitcast", p.uint, iop("ISub", exp, ci(1))), c(23))
    base = f.op("Select", p.uint, normal, base, zero)
    out = op("BitwiseOr", s, op("IAdd", op("IAdd", base, man), up))
    f.emit("ReturnValue", f.op("Bitcast", p.float, out))
    return f.id


def mod(p):
    """a % b como fmodf: exacto, con el signo de a. De a 8 bits del exponente por vuelta."""
    m = p.m
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_mod")
    ua, ub = (f.op("Bitcast", p.uint, x) for x in f.params)
    A, B = (op("BitwiseAnd", x, c(0x7FFFFFFF)) for x in (ua, ub))
    s = op("BitwiseAnd", ua, c(0x80000000))
    _nan(c, op, test, give, ua, ub, A, B)
    give(f.op("LogicalOr", p.bool, test("IEqual", A, c(0x7F800000)), test("IEqual", B, c(0))), c(0xFFC00000))
    give(test("ULessThan", A, B), ua)
    ea, ma = split(A)
    eb, mb = split(B)
    left, rest = f.local(p.int), f.local(p.uint)
    f.store(left, iop("ISub", ea, eb))
    f.store(rest, op("UMod", ma, mb))
    head, cond, body, cont, merge = f.loop()
    f.loop_header(head, cond, merge, cont)
    f.begin(cond)
    f.branch_cond(test("SGreaterThan", f.load(p.int, left), ci(0)), body, merge)
    f.begin(body)
    d = f.load(p.int, left)
    k = f.op("Select", p.int, test("SLessThan", d, ci(8)), d, ci(8))
    f.store(rest, op("UMod", op("ShiftLeftLogical", f.load(p.uint, rest), k), mb))
    f.store(left, iop("ISub", d, k))
    f.branch(cont)
    f.begin(cont)
    f.branch(head)
    f.begin(merge)
    r = f.load(p.uint, rest)
    give(test("IEqual", r, c(0)), s)
    k = op("ISub", c(23), f.ext(p.uint, GLSL_FIND_UMSB, r))
    man = op("ShiftLeftLogical", r, k)
    e = iop("ISub", eb, f.op("Bitcast", p.int, k))
    normal = test("SGreaterThanEqual", e, ci(1))
    big = op("IAdd", op("ShiftLeftLogical", f.op("Bitcast", p.uint, iop("ISub", e, ci(1))), c(23)), man)
    down = f.op("Select", p.uint, normal, c(0), f.op("Bitcast", p.uint, iop("ISub", ci(1), e)))
    out = f.op("Select", p.uint, normal, big, op("ShiftRightLogical", man, down))
    f.emit("ReturnValue", f.op("Bitcast", p.float, op("BitwiseOr", s, out)))
    return f.id


def sqrt(p):
    """La raíz redondeada al par más cercano. Con x = n·4^k y 2^46 <= n < 2^48, q = la parte entera de raíz(n)
    tiene 24 bits; el resto n - q² entra en 32 aunque n no, así que la estimación se corrige exacta."""
    m = p.m
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_sqrt", 1)
    x = f.op("Bitcast", p.uint, f.params[0])
    give(test("UGreaterThan", op("BitwiseAnd", x, c(0x7FFFFFFF)), c(0x7F800000)), op("BitwiseOr", x, c(0x400000)))
    give(test("IEqual", op("BitwiseAnd", x, c(0x7FFFFFFF)), c(0)), x)        # raíz(-0) es -0
    give(test("UGreaterThan", x, c(0x7FFFFFFF)), c(0xFFC00000))
    give(test("IEqual", x, c(0x7F800000)), x)
    e, man = split(x)                                                        # x = man·2^(e-150)
    odd = f.op("INotEqual", p.bool, iop("BitwiseAnd", e, ci(1)), ci(0))
    s = f.op("Select", p.uint, odd, c(23), c(24))                            # n = man·2^s, con e-150-s par
    v = f.op("Select", p.uint, odd, op("ShiftLeftLogical", man, c(1)), man)
    est = f.ext(p.float, GLSL_SQRT, f.op("ConvertUToF", p.float, v))
    est = f.fop("FMul", est, f.op("Select", p.float, odd, m.c_float(2048.0), m.c_float(4096.0)))
    q = f.op("ConvertFToU", p.uint, est)
    r = f.op("Bitcast", p.int, op("ISub", op("ShiftLeftLogical", man, s), op("IMul", q, q)))
    twice = op("ShiftLeftLogical", q, c(1))
    k = f.op("ConvertFToS", p.int, f.fop("FDiv", f.op("ConvertSToF", p.float, r), f.op("ConvertUToF", p.float, twice)))
    # (q + k)² = q² + k·(2q + k)
    r = iop("ISub", r, iop("IMul", k, iop("IAdd", f.op("Bitcast", p.int, twice), k)))
    q = op("IAdd", q, f.op("Bitcast", p.uint, k))
    one = c(1)
    for _ in range(2):                                                       # hasta que r >= 0
        neg = test("SLessThan", r, ci(0))
        less = op("ISub", q, one)
        back = f.op("Bitcast", p.int, op("IAdd", op("ShiftLeftLogical", less, one), one))
        r = f.op("Select", p.int, neg, iop("IAdd", r, back), r)
        q = f.op("Select", p.uint, neg, less, q)
    for _ in range(2):                                                       # y r <= 2q
        twice = f.op("Bitcast", p.int, op("ShiftLeftLogical", q, one))
        more = test("SGreaterThan", r, twice)
        r = f.op("Select", p.int, more, iop("ISub", r, iop("IAdd", twice, ci(1))), r)
        q = f.op("Select", p.uint, more, op("IAdd", q, one), q)
    # la mitad es (q + 1/2)² = q² + q + 1/4: sube si r > q, y nunca hay empate
    up = f.op("Select", p.uint, test("SGreaterThan", r, f.op("Bitcast", p.int, q)), one, c(0))
    half = iop("ShiftRightArithmetic", iop("ISub", iop("ISub", e, ci(150)), f.op("Bitcast", p.int, s)), c(1))
    exp_ = f.op("Bitcast", p.uint, iop("IAdd", half, ci(149)))
    out = op("IAdd", op("IAdd", op("ShiftLeftLogical", exp_, c(23)), q), up)
    f.emit("ReturnValue", f.op("Bitcast", p.float, out))
    return f.id


def floor(p):
    """El entero de abajo, por sus bits: de -0 es -0, y un infinito o un nan quedan igual."""
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_floor", 1)
    x = f.op("Bitcast", p.uint, f.params[0])
    a = op("BitwiseAnd", x, c(0x7FFFFFFF))
    give(f.op("LogicalOr", p.bool, test("UGreaterThanEqual", a, c(0x4B000000)), test("IEqual", a, c(0))), x)
    neg = test("UGreaterThan", x, c(0x7FFFFFFF))
    small = test("ULessThan", a, c(0x3F800000))
    # -1 o 0, con una multiplicación: Mesa reescribe "elegir entre -1.0 y 0.0" como -(1.0 o 0.0), que da -0
    give(small, op("IMul", op("ShiftRightLogical", x, c(31)), c(0xBF800000)))
    # 1 <= |x| < 2^23: los bits de abajo de la coma, afuera; de un negativo con alguno, uno más
    below = op("ShiftRightLogical", c(0x7FFFFF), op("ISub", op("ShiftRightLogical", a, c(23)), c(127)))
    some = f.op("LogicalAnd", p.bool, neg, test("INotEqual", op("BitwiseAnd", x, below), c(0)))
    x = op("IAdd", x, f.op("Select", p.uint, some, below, c(0)))
    f.emit("ReturnValue", f.op("Bitcast", p.float, op("BitwiseAnd", x, f.op("Not", p.uint, below))))
    return f.id


class _F64:
    """Las cuentas en f64 de una función."""

    def __init__(self, p, f):
        p.m.capability(CAP_FLOAT64)
        self.f, self.m, self.ty = f, p.m, p.m.t_double()

    def __call__(self, v):
        return self.m.c_double(v)

    def add(self, a, b):
        return self.f.fop("FAdd", a, b, self.ty)

    def sub(self, a, b):
        return self.f.fop("FSub", a, b, self.ty)

    def mul(self, a, b):
        return self.f.fop("FMul", a, b, self.ty)

    def poly(self, coeffs, x):
        y = self(coeffs[-1])
        for k in reversed(coeffs[:-1]):
            y = self.add(self.mul(y, x), self(k))
        return y

    def of(self, op, x):
        return self.f.op(op, self.ty, x)


def _exceptions(pairs, x, c, test, give):
    for u, r in pairs:
        give(test("IEqual", x, c(u)), c(r))


def exp(p):
    m = p.m
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_exp", 1)
    x = f.params[0]
    bits = f.op("Bitcast", p.uint, x)
    give(test("UGreaterThan", op("BitwiseAnd", bits, c(0x7FFFFFFF)), c(0x7F800000)), op("BitwiseOr", bits, c(0x400000)))
    give(test("FOrdGreaterThan", x, m.c_float(89.0)), c(0x7F800000))
    give(test("FOrdLessThan", x, m.c_float(-104.0)), c(0))
    _exceptions(T.EXP_X, bits, c, test, give)
    d = _F64(p, f)
    v = d.of("FConvert", x)
    n = f.ext(d.ty, GLSL_FLOOR, d.add(d.mul(v, d(T.INV_LN2)), d(0.5)))
    r = d.sub(d.sub(v, d.mul(n, d(T.LN2_1))), d.mul(n, d(T.LN2_2)))
    y = d.add(d(1.0), d.add(r, d.mul(d.mul(r, r), d.poly(T.EXP_C, r))))
    # 2^n, por sus bits
    high = f.op("Bitcast", p.uint, iop("ShiftLeftLogical", iop("IAdd", f.op("ConvertFToS", p.int, n), ci(1023)), c(20)))
    scale = d.of("Bitcast", f.op("CompositeConstruct", m.t_vec(p.uint, 2), c(0), high))
    f.emit("ReturnValue", f.op("FConvert", p.float, d.mul(y, scale)))
    return f.id


def ln(p):
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_ln", 1)
    x = f.op("Bitcast", p.uint, f.params[0])
    a = op("BitwiseAnd", x, c(0x7FFFFFFF))
    give(test("UGreaterThan", a, c(0x7F800000)), op("BitwiseOr", x, c(0x400000)))
    give(test("IEqual", a, c(0)), c(0xFF800000))
    give(test("UGreaterThan", x, c(0x7FFFFFFF)), c(0x7FC00000))
    give(test("IEqual", x, c(0x7F800000)), x)
    _exceptions(T.LN_X, x, c, test, give)
    e, man = split(x)
    i = op("BitwiseAnd", op("ShiftRightLogical", man, c(18)), c(31))
    big = test("UGreaterThanEqual", i, c(13))
    e = iop("ISub", e, f.op("Select", p.int, big, ci(126), ci(127)))
    d = _F64(p, f)
    v = d.mul(d.of("ConvertUToF", man), f.op("Select", d.ty, big, d(2.0 ** -24), d(2.0 ** -23)))
    t = d.sub(d.mul(v, _item(p, f, d.ty, "LN_R", T.LN_R, d, i)), d(1.0))
    fe = d.of("ConvertSToF", e)
    a = d.add(d.mul(fe, d(T.LN2_1)), _item(p, f, d.ty, "LN_L", T.LN_L, d, i))
    b = d.add(a, t)
    lost = d.add(d.sub(a, b), t)
    rest = d.add(d.mul(d.mul(t, t), d.poly(T.LN_C, t)), d.mul(fe, d(T.LN2_2)))
    f.emit("ReturnValue", f.op("FConvert", p.float, d.add(b, d.add(lost, rest))))
    return f.id


def _item(p, f, ty, name, values, const, i):
    """values[i], de una tabla que comparten todas las funciones del módulo."""
    if name not in p.math_tables:
        t = p.m.t_array(ty, len(values))
        p.math_tables[name] = p.m.global_var(SC_PRIVATE, t, None, p.m.c_composite(t, [const(v) for v in values]))
    return f.load(ty, f.chain(SC_PRIVATE, ty, p.math_tables[name], i))


def _wave(p, name, quarter, exceptions):
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_" + name, 1)
    x = f.op("Bitcast", p.uint, f.params[0])
    a = op("BitwiseAnd", x, c(0x7FFFFFFF))
    give(test("UGreaterThanEqual", a, c(0x7F800000)), c(0x7FC00000))
    give(test("IEqual", a, c(0)), c(0x3F800000) if quarter else x)
    # el sin de un negativo es el del positivo con el otro signo
    sign = c(0) if quarter else op("BitwiseAnd", x, c(0x80000000))
    for u, r in exceptions:
        give(test("IEqual", a, c(u)), op("BitwiseXor", sign, c(r)))
    d = _F64(p, f)
    r_var, q_var = f.local(d.ty), f.local(p.uint)
    near, far, merge = f.if_else(test("ULessThan", a, c(0x49800000)))
    f.begin(near)
    v = d.of("FConvert", f.op("Bitcast", p.float, a))
    n = f.ext(d.ty, GLSL_FLOOR, d.add(d.mul(v, d(T.INV_PIO2)), d(0.5)))
    one = d.sub(v, d.mul(n, d(T.PIO2_1)))
    two = d.mul(n, d(T.PIO2_2))
    s = d.sub(one, two)
    f.store(r_var, d.sub(s, d.sub(d.mul(n, d(T.PIO2_3)), d.sub(d.sub(one, s), two))))
    f.store(q_var, f.op("ConvertFToU", p.uint, n))
    f.branch(merge)
    f.begin(far)
    man = op("BitwiseOr", op("BitwiseAnd", a, c(0x7FFFFF)), c(0x800000))
    at = op("ISub", op("ShiftRightLogical", a, c(23)), c(120))
    k, sh = op("ShiftRightLogical", at, c(5)), op("BitwiseAnd", at, c(31))
    w = [_item(p, f, p.uint, "TWO_OVER_PI", T.TWO_OVER_PI, c, op("IAdd", k, c(j))) for j in range(5)]
    z, carry = [None] * 4, c(0)
    pair = p.pair(p.uint)
    for j in (3, 2, 1, 0):
        # (el corrimiento a la derecha, en dos veces: correr 32 no está definido)
        low = op("ShiftRightLogical", op("ShiftRightLogical", w[j + 1], c(1)), op("ISub", c(31), sh))
        both = f.op("UMulExtended", pair, op("BitwiseOr", op("ShiftLeftLogical", w[j], sh), low), man)
        lo = op("IAdd", f.op("CompositeExtract", p.uint, both, 0), carry)
        over = f.op("Select", p.uint, test("ULessThan", lo, carry), c(1), c(0))
        z[j], carry = lo, op("IAdd", f.op("CompositeExtract", p.uint, both, 1), over)
    down = test("INotEqual", op("BitwiseAnd", z[0], c(0x20000000)), c(0))
    flip = f.op("Select", p.uint, down, c(0xFFFFFFFF), c(0))
    top = d.of("ConvertUToF", op("BitwiseAnd", op("BitwiseXor", z[0], flip), c(0x3FFFFFFF)))
    mid, low = (d.of("ConvertUToF", op("BitwiseXor", z[j], flip)) for j in (1, 2))
    v = d.add(d.add(d.mul(top, d(2.0 ** -30)), d.mul(mid, d(2.0 ** -62))), d.mul(low, d(2.0 ** -94)))
    f.store(r_var, d.mul(v, f.op("Select", d.ty, down, d(-T.PIO2), d(T.PIO2))))
    f.store(q_var, op("IAdd", op("ShiftRightLogical", z[0], c(30)), op("BitwiseAnd", flip, c(1))))
    f.branch(merge)
    f.begin(merge)
    r, q = f.load(d.ty, r_var), op("IAdd", f.load(p.uint, q_var), c(quarter))
    s = d.mul(r, r)
    cosine = d.sub(d(1.0), d.sub(d.mul(d(0.5), s), d.mul(d.mul(s, s), d.poly(T.COS_C, s))))
    sine = d.add(r, d.mul(r, d.mul(s, d.poly(T.SIN_C, s))))
    y = f.op("Select", d.ty, test("INotEqual", op("BitwiseAnd", q, c(1)), c(0)), cosine, sine)
    out = f.op("Bitcast", p.uint, f.op("FConvert", p.float, y))
    turn = op("ShiftLeftLogical", op("BitwiseAnd", q, c(2)), c(30))
    f.emit("ReturnValue", f.op("Bitcast", p.float, op("BitwiseXor", op("BitwiseXor", out, turn), sign)))
    return f.id


def sin(p):
    return _wave(p, "sin", 0, T.SIN_X)


def cos(p):
    return _wave(p, "cos", 1, T.COS_X)


class _Two(_F64):
    """Números que son la suma de dos f64 (ScarF64Two en math_f32.c): pares (h, t) de valores."""

    def sum(self, a, b):
        h = self.add(a, b)
        return h, self.add(self.sub(a, h), b)

    def add2(self, a, b):
        h = self.add(a[0], b[0])
        v = self.sub(h, a[0])
        e = self.add(self.sub(a[0], self.sub(h, v)), self.sub(b[0], v))
        t = self.add(a[1], b[1])
        w = self.sub(t, a[1])
        d = self.add(self.sub(a[1], self.sub(t, w)), self.sub(b[1], w))
        s = self.sum(h, self.add(e, t))
        return self.sum(s[0], self.add(s[1], d))

    def mul2(self, a, b):
        def halves(x):
            p = self.mul(x, self(134217729.0))
            big = self.sub(p, self.sub(p, x))
            return big, self.sub(x, big)
        (a1, a2), (b1, b2) = halves(a[0]), halves(b[0])
        h = self.mul(a[0], b[0])
        e = self.add(self.add(self.add(self.sub(self.mul(a1, b1), h), self.mul(a1, b2)), self.mul(a2, b1)), self.mul(a2, b2))
        return self.sum(h, self.add(e, self.add(self.mul(a[0], b[1]), self.mul(a[1], b[0]))))


def _scale(p, f, d, n):
    """2^n, por sus bits."""
    high = f.op("ShiftLeftLogical", p.int, f.op("IAdd", p.int, f.op("ConvertFToS", p.int, n), p.m.c_int(1023)), p.m.c_uint(20))
    return d.of("Bitcast", f.op("CompositeConstruct", p.m.t_vec(p.uint, 2), p.m.c_uint(0), f.op("Bitcast", p.uint, high)))


def pow_long(p):
    """scar_pow_f32_long: (e, i, t, y) -> f32."""
    m = p.m
    ty = m.t_double()
    f = Function(m, p.float, (ty, p.uint, ty, ty), "f32_pow_long")
    e, i, t, y = f.params
    d = _Two(p, f)
    c, zero = m.c_uint, d(0.0)
    s_var = f.local(ty), f.local(ty)

    def get():
        return f.load(ty, s_var[0]), f.load(ty, s_var[1])

    def put(v):
        f.store(s_var[0], v[0])
        f.store(s_var[1], v[1])

    def pair(name, k):
        return tuple(_item(p, f, ty, name + part, getattr(T, name + part), d, k) for part in ("_H", "_T"))

    def down(first, body):
        """body(k) para k = first .. 0."""
        k_var = f.local(p.uint)
        f.store(k_var, c(first + 1))
        header, cond, inside, cont, merge = f.loop()
        f.loop_header(header, cond, merge, cont)
        f.begin(cond)
        f.branch_cond(f.op("INotEqual", p.bool, f.load(p.uint, k_var), c(0)), inside, merge)
        f.begin(inside)
        k = f.op("ISub", p.uint, f.load(p.uint, k_var), c(1))
        f.store(k_var, k)
        body(k)
        f.branch(cont)
        f.begin(cont)
        f.branch(header)
        f.begin(merge)

    ln2 = d(T.POW_LN2_H[0]), d(T.POW_LN2_T[0])
    put((d(T.POW_LN_C_H[21]), d(T.POW_LN_C_T[21])))
    down(20, lambda k: put(d.add2(d.mul2(get(), (t, zero)), pair("POW_LN_C", k))))
    s = d.mul2(get(), (t, zero))
    s = d.add2(d.add2(d.mul2(ln2, (e, zero)), pair("POW_L", i)), s)
    z = d.mul2(s, (y, zero))
    n = f.ext(ty, GLSL_FLOOR, d.add(d.mul(z[0], d(T.INV_LN2)), d(0.5)))
    r = d.add2(z, d.mul2(ln2, (d.mul(n, d(-1.0)), zero)))
    r = tuple(d.mul(v, d(0.00390625)) for v in r)
    put((d(T.POW_EXP_C_H[10]), d(T.POW_EXP_C_T[10])))
    down(9, lambda k: put(d.add2(d.mul2(get(), r), pair("POW_EXP_C", k))))
    put(d.mul2(get(), r))

    def square(_):
        s = get()
        put(d.add2((d.mul(d(2.0), s[0]), d.mul(d(2.0), s[1])), d.mul2(s, s)))
    down(7, square)
    h, rest = d.add2((d(1.0), zero), get())
    # lo que queda en rest va al último bit de h (con dos enteros de 32 bits)
    words = f.op("Bitcast", m.t_vec(p.uint, 2), h)
    low, high = (f.op("CompositeExtract", p.uint, words, k) for k in (0, 1))
    least = d.mul(h, d(2.0 ** -95))
    more = f.op("FOrdGreaterThan", p.bool, rest, least)
    less = f.op("FOrdLessThan", p.bool, rest, d.mul(least, d(-1.0)))
    even = f.op("IEqual", p.bool, f.op("BitwiseAnd", p.uint, low, c(1)), c(0))
    more, less = (f.op("LogicalAnd", p.bool, even, v) for v in (more, less))
    borrow = f.op("LogicalAnd", p.bool, less, f.op("IEqual", p.bool, low, c(0)))
    step = f.op("Select", p.uint, more, c(1), f.op("Select", p.uint, less, c(0xFFFFFFFF), c(0)))
    v = d.of("Bitcast", f.op("CompositeConstruct", m.t_vec(p.uint, 2), f.op("IAdd", p.uint, low, step),
                             f.op("ISub", p.uint, high, f.op("Select", p.uint, borrow, c(1), c(0)))))
    f.emit("ReturnValue", f.op("FConvert", p.float, d.mul(v, _scale(p, f, d, n))))
    return f.id


def pow(p):
    long = p.f32_op("pow_long")
    f, c, ci, op, iop, test, give, split = _f32_parts(p, "f32_pow")
    ux, uy = (f.op("Bitcast", p.uint, v) for v in f.params)
    a, b = (op("BitwiseAnd", v, c(0x7FFFFFFF)) for v in (ux, uy))

    def both(x, y):
        return f.op("LogicalAnd", p.bool, x, y)

    def pick(cond, x, y):
        return f.op("Select", p.uint, cond, x, y)
    give(f.op("LogicalOr", p.bool, test("IEqual", b, c(0)), test("IEqual", ux, c(0x3F800000))), c(0x3F800000))
    give(test("UGreaterThan", a, c(0x7F800000)), op("BitwiseOr", ux, c(0x400000)))
    give(test("UGreaterThan", b, c(0x7F800000)), op("BitwiseOr", uy, c(0x400000)))
    up = test("IEqual", op("ShiftRightLogical", uy, c(31)), c(0))
    end = test("IEqual", b, c(0x7F800000))
    give(both(end, test("IEqual", a, c(0x3F800000))), c(0x3F800000))
    give(end, pick(f.op("LogicalEqual", p.bool, test("UGreaterThan", a, c(0x3F800000)), up), c(0x7F800000), c(0)))
    # ¿y es entero? ¿impar? (correr 32 o más no está definido: el lugar de la coma se acota y se corrige)
    man = op("BitwiseOr", op("BitwiseAnd", b, c(0x7FFFFF)), c(0x800000))
    small, large = test("ULessThan", b, c(0x3F800000)), test("UGreaterThanEqual", b, c(0x4B800000))
    k = op("BitwiseAnd", op("ISub", c(150), op("ShiftRightLogical", b, c(23))), c(31))
    none = test("IEqual", op("BitwiseAnd", man, op("ISub", op("ShiftLeftLogical", c(1), k), c(1))), c(0))
    whole = f.op("LogicalOr", p.bool, large, both(f.op("LogicalNot", p.bool, small), none))
    odd = pick(both(whole, f.op("LogicalNot", p.bool, large)), op("BitwiseAnd", op("ShiftRightLogical", man, k), c(1)), c(0))
    sign = op("BitwiseAnd", ux, op("ShiftLeftLogical", odd, c(31)))
    zero = test("IEqual", a, c(0))
    give(f.op("LogicalOr", p.bool, zero, test("IEqual", a, c(0x7F800000))),
         op("BitwiseOr", sign, pick(f.op("LogicalNotEqual", p.bool, zero, up), c(0x7F800000), c(0))))
    give(both(test("UGreaterThan", ux, c(0x7FFFFFFF)), f.op("LogicalNot", p.bool, whole)), c(0x7FC00000))
    give(test("IEqual", a, c(0x3F800000)), op("BitwiseOr", sign, a))
    e, man = split(a)
    i = op("BitwiseAnd", op("ShiftRightLogical", man, c(18)), c(31))
    big = test("UGreaterThanEqual", i, c(13))
    d = _F64(p, f)
    fe = d.of("ConvertSToF", iop("ISub", e, f.op("Select", p.int, big, ci(126), ci(127))))
    v = d.mul(d.of("ConvertUToF", man), f.op("Select", d.ty, big, d(2.0 ** -24), d(2.0 ** -23)))
    t, g = d.sub(d.mul(v, _item(p, f, d.ty, "LN_R", T.LN_R, d, i)), d(1.0)), d.of("FConvert", f.params[1])
    l = d.add(d.mul(fe, d(T.LN2_1)), _item(p, f, d.ty, "POW_L1", T.POW_L1, d, i))
    h = d.add(l, t)
    tail = d.add(d.mul(fe, d(T.LN2_2)), _item(p, f, d.ty, "POW_L2", T.POW_L2, d, i))
    rest = d.add(d.add(d.sub(l, h), t), d.add(d.mul(d.mul(t, t), d.poly(T.LN_C, t)), tail))
    pair = p.m.t_vec(p.uint, 2)
    top = d.of("Bitcast", f.op("CompositeConstruct", pair, c(0), f.op("CompositeExtract", p.uint, f.op("Bitcast", pair, h), 1)))
    z1, z2 = d.mul(g, top), d.add(d.mul(g, d.sub(h, top)), d.mul(g, rest))
    z = d.add(z1, z2)
    give(test("FOrdGreaterThan", z, d(89.0)), op("BitwiseOr", sign, c(0x7F800000)))
    give(test("FOrdLessThan", z, d(-104.0)), sign)
    n = f.ext(d.ty, GLSL_FLOOR, d.add(d.mul(z, d(T.INV_LN2)), d(0.5)))
    r = d.add(d.sub(z1, d.mul(n, d(T.LN2_1))), d.sub(z2, d.mul(n, d(T.LN2_2))))
    v = d.add(d(1.0), d.add(r, d.mul(d.mul(r, r), d.poly(T.EXP_C, r))))
    scale = _scale(p, f, d, n)
    below, above = (f.op("Bitcast", p.uint, f.op("FConvert", p.float, d.mul(d.mul(v, d(w)), scale)))
                    for w in (1.0 - 2.0 ** -47, 1.0 + 2.0 ** -47))
    give(test("IEqual", below, above), op("BitwiseOr", sign, below))
    y = f.op("Bitcast", p.uint, f.op("FunctionCall", p.float, long, fe, i, t, g))
    f.emit("ReturnValue", f.op("Bitcast", p.float, op("BitwiseOr", sign, y)))
    return f.id
