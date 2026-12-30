"""Representación de tipos para el verificador estático de SCAR."""
from i18n import tr
import math
import struct

PRIMITIVE_NAMES = {"i32", "i64", "i16", "i8", "u8", "u32", "u64", "f32", "f64", "str", "bool", "void"}

# Marcas de los tipos del lenguaje que no son primitivos (TypeAnn.name). Viven
# solo acá: type_checker.py y codegen/ las importan (paso C9).
RESULT = "Result"
OPTION_MARK = "Option"    # lo producen Some/None aunque el usuario no lo escriba
TASK_MARK = "Task"
CHAN_MARK = "Chan"
VEC_MARK = "Vec"          # Vec<T>: genérico por la anotación del let, todo por métodos
MAP_MARK = "Map"          # Map<K,V>: K primitivo; set() transfiere el valor
PIPE_MARK = "Pipe"        # pipe_new(): sus fds por métodos
FILE_MARK = "File"        # file_open(path, mode), mode "r"/"w"/"a"
SOCKET_MARK = "Socket"    # tcp_connect() y Listener.accept()
LISTENER_MARK = "Listener"  # tcp_listen(port): solo accept() y close()
# Shared: un arreglo de u64 de largo fijo que ven todas las tareas que lo
# tienen (no se copia al lanzar una: como un Chan, es una referencia contada).
# El único tipo compartido a propósito; solo guarda números, así que no puede
# dejar a nadie con memoria liberada. Se lee y escribe con atómicos relajados.
COMP_MARK = "Shared"
LEND_MARK = "__Lend"      # las tareas de un `lend`, solo en el generador de C (lend.c)
# La GPU. Gpu: la tarjeta, con una dueña a la vez (gpu_open(), g.close());
# un handle como Socket: se mueve, no se copia, así solo una tarea la tiene. GpuVec: números
# f32 en la memoria de la tarjeta; como Shared, una referencia contada que se suelta sola al
# salir de su alcance (puede ir en un campo de struct, un Option o un Result; no en un Vec, un
# Map, un Chan o una Task).
GPU_MARK = "Gpu"
GPUVEC_MARK = "GpuVec"
# Las referencias contadas (Chan, Shared y GpuVec): copiar una es contar una más, la última suelta
# lo que hay detrás. Una sola regla para las tres: cada variable, campo o dato es dueño de una
# referencia. El backend de C las trata igual; cambian los nombres de C (_rc_c, codegen/ownership.py).
RC_MARKS = (CHAN_MARK, COMP_MARK, GPUVEC_MARK)
# Array<T, N>: un arreglo de largo fijo, por valor. arrays.py convierte cada uno en un struct con el
# nombre de array_type_name(): el resto del compilador no ve esta marca.
ARRAY_MARK = "Array"


def array_type_name(elem, length):
    """El nombre del struct de un `Array<T, N>`: como se escribe."""
    return f"{ARRAY_MARK}<{elem.name}, {length}>"


def is_array_name(ty):
    """¿`ty` (o None) es un Array<T, N> ya convertido en struct? (antes de los nombres de C)"""
    return ty is not None and ty.name.startswith(ARRAY_MARK + "<")


# 'fn(T1, T2) -> U': args = [tipos de parámetro..., tipo de retorno]
FN_MARK = "__Fn"

# Los tipos escalares que cruzan la frontera de una extern fn tal cual. Un str
# cruza como const char*; quién libera lo que C reservó lo decide el backend.


class TypeAnn:
    """Una anotación de tipo tal como aparece en el código fuente: 'i32', 'Point',
    'Result<i32>', 'Chan<i32>', etc. args es una lista de TypeAnn (para genéricos)."""

    def __init__(self, name, args=None):
        self.name = name
        self.args = args or []

    def __eq__(self, other):
        return isinstance(other, TypeAnn) and self.name == other.name and self.args == other.args

    def __hash__(self):
        return hash((self.name, tuple(self.args)))

    def __repr__(self):
        if self.name == FN_MARK and self.args:
            # como lo escribe el usuario (`fn(i32) -> i32`), no el
            # nombre interno (`__Fn<i32, i32>`) que salía en los mensajes
            params = ", ".join(repr(a) for a in self.args[:-1])
            return f"fn({params}) -> {self.args[-1]!r}"
        if self.args:
            inner = ", ".join(repr(a) for a in self.args)
            return f"{self.name}<{inner}>"
        return self.name

    def is_numeric(self):
        return self.name in NUMERIC_TYPES

    def is_float(self):
        return self.name in ("f32", "f64")

    def is_integer(self):
        return self.name in INTEGER_TYPES

    def is_primitive(self):
        return self.name in PRIMITIVE_NAMES

    def is_copy(self):
        # Los tipos primitivos son Copy (se duplican, no se mueven). Todo lo
        # demás (structs de usuario) es no-Copy y se mueve al cruzar spawn.
        # Un valor función (FN_MARK) también es Copy -- es un puntero a
        # código estático del binario, nunca a memoria de una Region, así
        # que no hay nada que mover ni liberar. Verificado ahí que ningún
        # otro mecanismo de ownership (_move_if_needed/TypeEnv) necesita un
        # caso especial adicional para este tipo, a diferencia de 'str'.
        return (self.is_primitive() or self.name == FN_MARK
                or (not self.args and self.name in COPY_PARAMS))


# Los parámetros de tipo con cota Numeric de la fn que el checker está
# revisando (ver type_checker._check_fn): adentro de `fn f<T: Numeric>`, un T
# siempre es un número, así que se copia como uno (`let p = x` no mueve x).
COPY_PARAMS = set()

# Tipos primitivos reutilizables
T_I32 = TypeAnn("i32")
T_I64 = TypeAnn("i64")
T_U8 = TypeAnn("u8")
T_U32 = TypeAnn("u32")
T_U64 = TypeAnn("u64")
T_I16 = TypeAnn("i16")
T_I8 = TypeAnn("i8")
T_F32 = TypeAnn("f32")
T_F64 = TypeAnn("f64")
T_STR = TypeAnn("str")
T_BOOL = TypeAnn("bool")
T_VOID = TypeAnn("void")


# ---------------------------------------------------------------------------
# Reglas numéricas, UNA sola fuente para el checker, el intérprete y
# el codegen.
#
# Enteros i32 e i64; desbordar cualquiera de los dos es un panic. Ampliaciones
# implícitas solo si no pierden información: i32 -> i64, i32 -> f64 y
# f32 -> f64. i64 -> f64 pierde precisión por encima de 2**53, así que mezclar
# i64 con f64 es un error de tipo y se convierte a mano con to_f64() / to_i64().
# Un f32 guarda enteros exactos solo hasta 2**24: un entero no pasa solo a f32
# (to_f32()). Las conversiones explícitas (to_i32 / to_i64 / to_f32 / to_f64)
# hacen panic si el valor no cabe: nunca truncan en silencio un entero.
# Las reglas son las mismas para toda la familia de tipos numéricos.
# ---------------------------------------------------------------------------
# Las familias de tipos, en un solo lugar: un tipo numérico nuevo se agrega acá
# (y en INT_RANGES si es entero) y entra solo en cada regla que habla de "un
# entero", "un número" o "un escalar" (checker, intérprete, generador de C, FFI).
INTEGER_TYPES = ("i32", "i64", "i16", "i8", "u8", "u32", "u64")
UNSIGNED_TYPES = ("u8", "u32", "u64")      # enteros sin signo (tareas 3.3, 3.4 y 3.5)
# los enteros con signo más angostos que i32 (i16, tarea 3.6): sus cuentas van con
# la plantilla native/runtime/signed.c (i32 e i64 tienen su runtime propio)
SMALL_SIGNED_TYPES = ("i16", "i8")
FLOAT_TYPES = ("f32", "f64")
NUMERIC_TYPES = INTEGER_TYPES + FLOAT_TYPES
# a.dot_crelu(w, tope): el tipo del resultado según el del elemento (la suma
# exacta de clamp(a[i], 0, tope) * w[i] no cabe en el tipo del elemento)
CRELU_RESULT = {"i16": "i32", "i32": "i64"}

# los argumentos de los métodos de Vec que son otro Vec (o un pedazo) que el
# método solo lee: se prestan, no se mueven, y pueden ser pedazos
VEC_READ_ARGS = {
    "dot": (0,), "accumulate": (0,), "copy_from": (0,), "dot_crelu": (0,),
    # d.accumulate_from(origen, w1, s1, w2, s2, w3, s3)
    "accumulate_from": (0, 1, 3, 5),
    # a.dot_crelu2(wa, b, wb, tope)
    "dot_crelu2": (0, 1, 2),
    # c.accumulate_product(a, b, m, k, n)
    "accumulate_product": (0, 1),
}


def vec_arg_is_read(method_name, j):
    """¿El argumento j de v.metodo(...) es otro Vec que el método solo lee?"""
    return j in VEC_READ_ARGS.get(method_name, ())


# Los métodos de otras cosas (la Gpu, un File, un Socket) que usan un Vec mientras dura la llamada:
# lo leen o le cambian los números, no se quedan con él ni le cambian el largo.
VEC_LENT_ARGS = {"upload": (0,), "upload_into": (1,), "download_into": (1,),
                 "accumulate_product_strided": (3,), "write_bytes": (0,), "write_f32": (0,)}


def vec_arg_is_lent(method_name, j):
    """¿El argumento j de x.metodo(...) es un Vec que el método solo usa en la llamada? (los que
    lee otro Vec, y los de la Gpu, un File o un Socket). La fn que le pasa así un parámetro suyo no
    se queda con él."""
    return vec_arg_is_read(method_name, j) or j in VEC_LENT_ARGS.get(method_name, ())


SCALAR_TYPES = NUMERIC_TYPES + ("bool",)      # se copian: sin dueño ni memoria aparte
SCALAR_TYPES_STR = SCALAR_TYPES + ("str",)

# Los tipos escalares que cruzan la frontera de una extern fn tal cual: todos
# (f32 como float, u8 como uint8_t...). Un str cruza como const char*; quién
# libera lo que C reservó lo decide el backend.
FFI_SUPPORTED_TYPES = set(SCALAR_TYPES_STR)
I32_MIN, I32_MAX = -2 ** 31, 2 ** 31 - 1
I64_MIN, I64_MAX = -2 ** 63, 2 ** 63 - 1
INT_RANGES = {"i32": (I32_MIN, I32_MAX), "i64": (I64_MIN, I64_MAX), "u8": (0, 255),
              "u32": (0, 2 ** 32 - 1), "u64": (0, 2 ** 64 - 1), "i16": (-2 ** 15, 2 ** 15 - 1),
              "i8": (-2 ** 7, 2 ** 7 - 1)}
U64_MAX = 2 ** 64 - 1
INT_BITS = {"i32": 32, "i64": 64, "u8": 8, "u32": 32, "u64": 64, "i16": 16, "i8": 8}

# A qué tipos pasa solo cada uno, porque todos sus valores caben exactos ahí.
# Un entero con signo nunca pasa solo a uno sin
# signo, ni un i32 a f32 (un f32 guarda enteros exactos solo hasta 2**24).
WIDENS_TO = {
    "u8": ("i16", "i32", "i64", "u32", "u64", "f32", "f64"),
    "i16": ("i32", "i64", "f32", "f64"),
    "i8": ("i16", "i32", "i64", "f32", "f64"),
    "u32": ("i64", "u64", "f64"),
    "i32": ("i64", "f64"),
    "f32": ("f64",),
}


def widens_to(start_from, toward):
    """True si un número de tipo `desde` pasa solo a `hacia` (nombres)."""
    return toward in WIDENS_TO.get(start_from, ())


# Los tipos donde un número escrito toma el tipo de lo que tiene al lado o de lo
# que se espera, porque un i32 no pasa solo a ellos: `x * 0.5` con x: f32 es f32,
# `b + 1` con b: u8 es u8. (Con i64 o f64 no hace falta: el i32 pasa solo.)
LITERAL_ADAPTS = ("f32", "u8", "u32", "u64", "i16", "i8")


def int_literal_fits(v, kind):
    """True si el número escrito `v` (un int, ya con su signo) cabe en el tipo
    entero `tipo`."""
    lo, hi = INT_RANGES[kind]
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def wrap_around(v, kind):
    """`v` dado la vuelta en el entero sin signo `tipo` (suma_ciclica y las
    demás): los bits bajos, como en C con un unsigned."""
    return v % (INT_RANGES[kind][1] + 1)


def int_literal_type(v):
    """Tipo de un literal entero ya con su signo: i32 si cabe, si no i64, y si
    tampoco (un positivo de 2**63 a 2**64 - 1) u64 (tarea 3.5); None si no cabe
    en ninguno (error de compilación)."""
    if I32_MIN <= v <= I32_MAX:
        return T_I32
    if I64_MIN <= v <= I64_MAX:
        return T_I64
    if 0 <= v <= U64_MAX:
        return T_U64
    return None


# Las funciones de la matemática conservan el tipo decimal de lo que reciben: de un f32 dan un f32 (de
# cualquier otro número, un f64). exp, ln, sin, cos, sqrt y floor dan el más cercano al valor exacto.
MATH_F32 = ("sqrt", "floor", "exp", "ln", "sin", "cos", "tan", "atan", "log10", "pow")


def numeric_result(l, r):
    """Tipo de `l op r` (+, -, *, /, %) para dos operandos numéricos concretos:
    el mismo tipo, o el de uno de los dos si el otro pasa solo a él (AMPLIA).
    None si la mezcla no está permitida (i64 con f64; f32 con un entero que no
    sea u8; u8 con algo que no lo contiene)."""
    if l.name in NUMERIC_TYPES and r.name in NUMERIC_TYPES:
        if l.name == r.name:
            return l
        if widens_to(l.name, r.name):
            return r
        if widens_to(r.name, l.name):
            return l
        return None
    names = {l.name, r.name}
    if "f32" in names:
        if names == {"f32"}:
            return T_F32
        return T_F64 if names == {"f32", "f64"} else None
    if "f64" in names:
        return None if "i64" in names else T_F64
    if "i64" in names:
        return T_I64
    return T_I32


def numeric_mix_ok(l, r):
    """True si l y r se pueden comparar (misma regla que la aritmética: i64 y
    f64 no se mezclan sin una conversión explícita, ni f32 con un entero)."""
    return numeric_result(l, r) is not None


# ---------------------------------------------------------------------------
# f32: un decimal de 32 bits (IEEE 754 binary32). En el intérprete un f32 es un
# float de Python (64 bits) que vale exactamente un f32; cada cuenta se hace en
# 64 bits y se redondea a 32, que da lo mismo que hacerla en 32 (sumar, restar,
# multiplicar, dividir y sqrt: 53 bits alcanzan para que redondear dos veces no
# cambie el resultado). El nativo usa `float` de C.
# ---------------------------------------------------------------------------
def round_f32(x):
    """El f32 más cercano a x (a par en el empate); lo que no cabe es ±inf."""
    try:
        return struct.unpack("f", struct.pack("f", x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


def f32_literal(v):
    """El valor de un literal usado como f32, o None si no sirve: un literal
    decimal se redondea al f32 más cercano (None si es más grande que el mayor
    f32); uno entero tiene que caber exacto."""
    if isinstance(v, float):
        r = round_f32(v)
        return None if math.isinf(r) else r
    try:
        r = round_f32(float(v))
    except OverflowError:
        return None
    return r if (not math.isinf(r) and int(r) == v) else None


def fmt_f32(v):
    """Un f32 como texto: el decimal más corto (de 1 a 9 cifras, bien
    redondeado) que vuelve al mismo f32, con la forma de un f64 (`0.1`, `2.0`,
    `1e+20`). Igual que scar_fmt_f32 del nativo (native/runtime/fmt_f32.c)."""
    v = float(v)
    if v != v:
        return "nan"
    if math.isinf(v):
        return "-inf" if v < 0 else "inf"
    if v == 0.0:
        return "-0.0" if math.copysign(1.0, v) < 0 else "0.0"
    a = abs(v)
    for p in range(1, 10):
        s = "%.*e" % (p - 1, a)
        if round_f32(float(s)) == a:
            break
    mant, _, e = s.partition("e")
    digits = mant.replace(".", "").rstrip("0") or "0"
    nd = len(digits)
    decpt = int(e) + 1
    o = "-" if v < 0 else ""
    if -4 < decpt <= 16:
        if decpt <= 0:
            return o + "0." + "0" * (-decpt) + digits
        if decpt >= nd:
            return o + digits + "0" * (decpt - nd) + ".0"
        return o + digits[:decpt] + "." + digits[decpt:]
    exp10 = decpt - 1
    o += digits[0] + ("." + digits[1:] if nd > 1 else "")
    return o + "e%s%02d" % ("-" if exp10 < 0 else "+", abs(exp10))



def ffi_type_ok(ty, structs, extern_types, excluded=()):
    """True si `ty` puede cruzar la frontera de una extern fn: un tipo de
    FFI_SUPPORTED_TYPES, un `extern type` (sin argumentos), una fn sin captura
    cuyos parámetros y retorno también crucen (el retorno puede ser void), o un
    struct no genérico con todos sus campos i32/i64/f64/bool, por valor (un str
    o un struct anidado de campo no cruza; f32 sí, como float). `structs`: nombre -> {campo: tipo};
    `excluidos`: nombres de `structs` que no cruzan (genéricos, enums). La usan
    el checker y el backend (paso C9)."""
    if ty.name in FFI_SUPPORTED_TYPES:
        return True
    if ty.name == FN_MARK:
        return all(t.name == "void" or ffi_type_ok(t, structs, extern_types, excluded)
                   for t in ty.args)
    if ty.name in structs and not ty.args:
        if ty.name in excluded:
            return False
        return all(fty.name in SCALAR_TYPES for fty in structs[ty.name].values())
    return ty.name in extern_types and not ty.args

# lo que puede guardar un GpuVec<T> (4 bytes cada uno, en la memoria de la tarjeta)
GPUVEC_ELEMS = (T_F32, T_U32, T_I32)


# Cuántos renglones de la cadena de llamadas muestra un panic (el resto se cuenta).
PANIC_TRAIL_MAX = 20


def panic_trail_lines(trail):
    """Los renglones que un panic agrega debajo del mensaje: dónde ocurrió y
    desde dónde se llamó. `trail` es [(fn, archivo, línea), ...], de adentro
    hacia afuera; las llamadas iguales seguidas (una recursión) van en un
    renglón. El mismo texto que arma el binario (scar_panic_trail, tls.c)."""
    out = []
    k, n = 0, len(trail)
    while k < n:
        if len(out) == PANIC_TRAIL_MAX:
            out.append(tr(f"  ... ({n - k} more)", f"  ... ({n - k} más)"))
            break
        fn, file, line = trail[k]
        same = 0
        while k + 1 + same < n and tuple(trail[k + 1 + same]) == tuple(trail[k]):
            same += 1
        place = f"{file}:{line}"
        if k == 0:
            out.append(tr(f"  at {fn} ({place})", f"  en {fn} ({place})"))
        else:
            out.append(tr(f"  called from {fn} ({place})", f"  llamada desde {fn} ({place})"))
        if same:
            out.append(tr(f"  ... (the same call {same} more times)", f"  ... (la misma llamada {same} veces más)"))
        k += 1 + same
    return out
