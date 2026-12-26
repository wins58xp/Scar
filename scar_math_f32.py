"""exp, ln, sin, cos y pow de un f32, en el intérprete: el f32 más cercano al valor exacto.

Ese es el resultado que SCAR define, así que los tres lados dan los mismos bits aunque cada uno llegue
por su camino. Acá: la libm en f64 (que se equivoca en mucho menos que lo que separa a dos f32) y, si el
valor cae tan cerca de la mitad entre dos f32 que ese error importa, la cuenta exacta con enteros
(`exact`). El C (native/runtime/math_f32.c) y la tarjeta (spirv/f32_math.py) usan polinomios en f64 y una
tabla con las excepciones. scripts/test_math_f32.py los compara; con --todos, en cada f32 que hay.
"""
import math
from fractions import Fraction

from types_ import round_f32

_P = 400                        # bits después de la coma en la cuenta exacta
_ONE = 1 << _P
_WIDE = 1.0 + 2.0 ** -45
_NARROW = 1.0 - 2.0 ** -45


def _pi(bits):
    """pi · 2^bits (Machin: 16 atan(1/5) - 4 atan(1/239))."""
    def atan_inv(n):
        total = term = (1 << (bits + 32)) // n
        k, sign = 3, -1
        while term:
            term //= n * n
            total += sign * (term // k)
            k, sign = k + 2, -sign
        return total
    return (16 * atan_inv(5) - 4 * atan_inv(239)) >> 32


def _atanh(z):
    """atanh(z) en punto fijo, |z| < 1/2."""
    if z < 0:                   # (>> de un negativo baja: no llegaría nunca a 0)
        return -_atanh(-z)
    total = power = z
    z2 = (z * z) >> _P
    k = 3
    while power:
        power = (power * z2) >> _P
        total += power // k
        k += 2
    return total


PI = _pi(_P + 160)              # con lugar para reducir un x de hasta 2^128
LN2 = 2 * _atanh(_ONE // 3)


def _series(r, start):
    """La suma de r^k/k! para k = start, start+2, ... con signos alternados (sin: 1; cos: 0)."""
    if start and r < 0:
        return -_series(-r, start)
    total = term = r if start else _ONE
    r2, k, sign = (r * r) >> _P, start, 1
    while term:
        term = ((term * r2) >> _P) // ((k + 1) * (k + 2))
        sign, k = -sign, k + 2
        total += sign * term
    return total


def _ln_fixed(x):
    m, e = math.frexp(x)
    if m < math.sqrt(0.5):
        m, e = m * 2.0, e - 1
    m = Fraction(m)
    z = ((m.numerator - m.denominator) << _P) // (m.numerator + m.denominator)
    return 2 * _atanh(z) + e * LN2


def _nearest(n, e):
    """El f32 más cercano a n·2^e (en empate, el par)."""
    if n == 0:
        return 0.0
    sign, n = (-1.0, -n) if n < 0 else (1.0, n)
    grid = max(e + n.bit_length() - 24, -149)
    drop = grid - e
    if drop > 0:
        q, rem = n >> drop, n & ((1 << drop) - 1)
        half = 1 << (drop - 1)
        q += rem > half or (rem == half and q & 1)
    else:
        q = n << -drop
    return sign * round_f32(math.ldexp(q, grid))


def _exp_nearest(fixed):
    """El f32 más cercano a e^(fixed/2^_P). Si cae a menos de 2^-300 de un número de pocos bits, es ese: solo pasa
    cuando el resultado es exacto (pow(4097, 2) está justo en la mitad entre dos f32)."""
    k = (2 * fixed + LN2) // (2 * LN2)
    r = fixed - k * LN2
    total = term = _ONE
    n = 1
    while term not in (0, -1):
        term = ((term * r) >> _P) // n
        total += term
        n += 1
    cell = 1 << (_P - 60)
    whole = (total + (cell >> 1)) // cell * cell
    return _nearest(whole if abs(total - whole) < 1 << (_P - 300) else total, k - _P)


def exact_pow(x, y):
    """x^y con x > 0 y finitos los dos."""
    ln_x = _ln_fixed(x)
    f = Fraction(y)
    z = ln_x * f.numerator // f.denominator
    if z > 90 * _ONE:
        return math.inf
    return 0.0 if z < -105 * _ONE else _exp_nearest(z)


def exact(name, x):
    """El resultado con `_P` bits, redondeado una sola vez. x finito (y mayor que 0 para ln)."""
    f = Fraction(x)
    fixed = (f.numerator << _P) // f.denominator     # exacto: un f32 no baja de 2^-149
    if name == "exp":
        return _exp_nearest(fixed)
    if name == "ln":
        return _nearest(_ln_fixed(x), -_P)
    big = fixed << 160
    q = (4 * big + PI) // (2 * PI)                   # al múltiplo de pi/2 más cercano
    r = (big - q * PI // 2) >> 160
    if name == "cos":
        q += 1
    y = _series(r, 0 if q & 1 else 1)
    return _nearest(-y if q & 2 else y, -_P)


def _sure(name, x, y):
    low, high = round_f32(y * _NARROW), round_f32(y * _WIDE)
    return low if low == high else exact(name, x)


def exp(x):
    if x != x:
        return x
    if x > 89.0:
        return math.inf
    if x < -104.0:
        return 0.0
    if x == 0.0:
        return 1.0
    return _sure("exp", x, math.exp(x))


def ln(x):
    if x <= 0.0 or x != x:
        return -math.inf if x == 0.0 else math.nan
    if x == math.inf or x == 1.0:
        return math.inf if x == math.inf else 0.0
    return _sure("ln", x, math.log(x))


def sin(x):
    if x - x != 0.0:            # inf o nan
        return math.nan
    return x if x == 0.0 else _sure("sin", x, math.sin(x))


def cos(x):
    if x - x != 0.0:
        return math.nan
    return 1.0 if x == 0.0 else _sure("cos", x, math.cos(x))


def pow(x, y):
    if y == 0.0 or x == 1.0:
        return 1.0
    if x != x or y != y:
        return x if x != x else y
    big = abs(x) > 1.0
    if math.isinf(y):
        return 1.0 if abs(x) == 1.0 else math.inf if big == (y > 0.0) else 0.0
    whole = y == math.floor(y)
    sign = -1.0 if whole and y % 2.0 == 1.0 and math.copysign(1.0, x) < 0.0 else 1.0
    if x == 0.0 or math.isinf(x):
        return sign * (math.inf if math.isinf(x) == (y > 0.0) else 0.0)
    if x < 0.0 and not whole:
        return math.nan
    x = abs(x)
    if x == 1.0:
        return sign
    try:
        near = math.pow(x, y)
    except OverflowError:
        return sign * math.inf
    if not 1e-60 < near < 1e60:
        return sign * (math.inf if near > 1.0 else 0.0)
    low, high = round_f32(near * _NARROW), round_f32(near * _WIDE)
    return sign * (low if low == high else exact_pow(x, y))
