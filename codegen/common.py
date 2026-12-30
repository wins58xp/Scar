"""Lo que comparten los archivos de codegen/ (paso C6): las tablas de tipos y
marcas, BUILTIN_SIGS, CodegenError, los helpers que arman trozos de runtime
según el programa y las funciones sobre el AST que no dependen del estado de
un Codegen. Cada mixin importa de acá lo que usa.
"""

import re

from parser import FieldAccess, Ident, child_nodes
from types_ import T_U8, T_U32, T_U64, T_I16, T_I8, UNSIGNED_TYPES, SMALL_SIGNED_TYPES, INT_RANGES, INT_BITS  # tasks 3.3 a 3.6
from types_ import (TypeAnn, T_I32, T_I64, T_F32, T_F64, T_STR, T_VOID, TASK_MARK, CHAN_MARK, FN_MARK,
                    PIPE_MARK, FILE_MARK, SOCKET_MARK, LISTENER_MARK, VEC_MARK, MAP_MARK,
                    FFI_SUPPORTED_TYPES, COMP_MARK, GPU_MARK, GPUVEC_MARK, RC_MARKS)

from . import runtime as runtime_c


def strip_outer_parens(code):
    """`(a == b)` -> `a == b` si ese par de paréntesis envuelve toda la expresión
    (no en `(a) + (b)`), salteando strings y chars de C. Para la condición de un
    if o un while, que ya lleva sus paréntesis: `if ((a == b))` hace avisar a clang
    (-Wparentheses-equality) en cada comparación."""
    if len(code) < 2 or code[0] != "(" or code[-1] != ")":
        return code
    depth, i, n = 0, 0, len(code)
    while i < n:
        c = code[i]
        if c in "\"'":
            i += 1
            while i < n and code[i] != c:
                i += 2 if code[i] == "\\" else 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0 and i != n - 1:
                return code          # el primer paréntesis cierra antes del final
        i += 1
    if depth != 0:
        return code
    inner = code[1:-1]
    # `(x = f())` queda como está: sin el par, `if (x = f())` hace avisar a clang
    # que quizás era `==`. Se mira el nivel de afuera de `inner`, fuera de strings.
    d, i = 0, 0
    while i < len(inner):
        c = inner[i]
        if c in "\"'":
            i += 1
            while i < len(inner) and inner[i] != c:
                i += 2 if inner[i] == "\\" else 1
        elif c in "([{":
            d += 1
        elif c in ")]}":
            d -= 1
        elif c == "=" and d == 0:
            prev = inner[i - 1] if i else ""
            nxt = inner[i + 1] if i + 1 < len(inner) else ""
            shift_assign = inner[i - 2:i] in ("<<", ">>")      # <<= y >>= asignan
            if nxt != "=" and (prev not in "=!<>" or shift_assign):
                return code
            i += 1                       # el segundo carácter de ==, !=, <=, >=
        i += 1
    return strip_outer_parens(inner)


def literal_c(text):
    """Un str de SCAR como literal de C, byte por byte igual en el nativo.

    Cada '?' va como \\? para cortar los trigrafos de C (??( ??/ ...), que gcc
    aplica con -std=c11 y cambiaban el texto o rompían el literal (informe de
    seguridad). Los caracteres de control van en octal de 3
    dígitos, así un dígito que venga después no se pega al escape."""
    parts = []
    for ch in text:
        o = ord(ch)
        if ch == "\\":
            parts.append("\\\\")
        elif ch == '"':
            parts.append('\\"')
        elif ch == "?":
            parts.append("\\?")
        elif ch == "\n":
            parts.append("\\n")
        elif ch == "\t":
            parts.append("\\t")
        elif ch == "\r":
            parts.append("\\r")
        elif o < 0x20 or o == 0x7f:
            parts.append(f"\\{o:03o}")
        else:
            parts.append(ch)
    return '"' + "".join(parts) + '"'


# Una parte de una función partida que puede terminarla con `return`
# devuelve esto cuando no la terminó; la función hace
# `_r = self._parte(...)` / `if _r is not _SIGUE: return _r`. Un objeto propio,
# así ningún valor que el codegen devuelva (None incluido) se confunde con él.
_CONTINUES = object()


class CodegenError(Exception):
    pass


_RE_USES_POOL = re.compile(r"\bscar_(?:malloc|free|aprintf|sb_\w+|vbuf_\w+)\s*\(")

# Texto sin tope: scar_aprintf mide primero y reserva lo justo, y
# ScarSb es un texto que crece (para un Vec, que no tiene largo máximo). Nada
# se corta en un buffer fijo. Lo que devuelven se libera con scar_free.
_TEXT_UNCAPPED_C = runtime_c.template_text("text_uncapped")


C_TYPE = {
    "i32": "int32_t",
    "i64": "int64_t",
    "u8": "uint8_t",
    "u32": "uint32_t",
    "u64": "uint64_t",
    "i16": "int16_t",
    "i8": "int8_t",
    "f32": "float",
    "f64": "double",
    "str": "const char*",
    "bool": "bool",
    "void": "void",
}

# Los límites de cada entero en C, y el entero de C donde una cuenta exacta de
# dos de ellos (a + k * b) no desborda: así una plantilla que revisa si un
# resultado cabe sirve para todos (un tipo nuevo se agrega acá).
C_LIMITS = {"i32": ("INT32_MIN", "INT32_MAX"), "i64": ("INT64_MIN", "INT64_MAX"), "u8": ("0", "255"),
             "u32": ("0", "UINT32_MAX"), "u64": ("0", "UINT64_MAX"), "i16": ("INT16_MIN", "INT16_MAX"),
             "i8": ("INT8_MIN", "INT8_MAX")}
# u32: a + k * b llega a 2**64 - 2**32, que cabe en uint64_t. Los de 64 bits no tienen uno: su cuenta
# exacta es de 128 (native/runtime/int128.c), y no todo compilador de C tiene __int128
C_EXACT_WIDTH = {"i32": "int64_t", "u8": "int64_t", "u32": "uint64_t", "i16": "int64_t", "i8": "int64_t"}

# Al arrancar main(): que glibc sirva los bloques grandes con brk y no con
# mmap/munmap. munmap toma un lock del kernel compartido por todo el proceso,
# y con varias tareas liberando Vec grandes a la vez ese lock se llevaba la
# mayor parte del tiempo (medido con push/pop de Vec entre varias tareas).
SCAR_MALLOPT_PROLOGUE = (
    "#ifdef __GLIBC__\n"   # mallopt/M_MMAP_* son de glibc; MinGW/otros no los tienen
    "    mallopt(M_MMAP_THRESHOLD, 64 * 1024 * 1024);\n"
    "    mallopt(M_MMAP_MAX, 0);\n"
    "#endif\n"
)

# Prólogo de main() cuando el programa usa rand(): siembra el hilo de main
# (con SCAR_SEED si está, si no con la hora); las tasks derivan su semilla de
# la de su madre. Ver _rand_runtime_c.
SCAR_RAND_SEED_LINE = "    scar_rand_startup();\n"


# Builtins de libm: nombre en SCAR -> función de C (todas en <math.h>). exp y ln no
# vienen de la libm: son las de SCAR, con redondeo correcto (native/runtime/exp_ln.c,
# las mismas cuentas que scar_math.py del intérprete), así dan los mismos bits en
# cualquier sistema; el codegen pega su runtime si el programa las usa.
_LIBM_C = {"sin": "sin", "cos": "cos", "tan": "tan", "atan": "atan", "exp": "scar_exp",
           "ln": "scar_ln", "log10": "log10", "pow": "pow", "floor": "floor", "abs": "fabs"}


def panic_c(has_tasks, own=False):
    """La función de C que hace un panic: con tasks, scar_panic (cascada por el
    TaskContext); sin tasks, scar_panic_main (suelta las vivas y exit(1)).
    `own`: la variante que copia el mensaje del usuario."""
    base = "scar_panic" if has_tasks else "scar_panic_main"
    return base + "_own" if own else base


def _chr_ord_helpers_c(has_tasks):
    """chr(n)/ord(s): código Unicode <-> str de un carácter (UTF-8)."""
    panic = panic_c(has_tasks)
    return runtime_c.template_text(
        "chr_ord",
        PANIC=panic,
    )


def _to_i32_helper_c(has_tasks):
    """to_i32(x): trunca hacia cero. Antes revisa el rango, porque convertir a
    int32_t un double que no entra (o NaN) es comportamiento indefinido en C;
    NaN falla las dos comparaciones."""
    panic = panic_c(has_tasks)
    return (
        "static inline int32_t scar_to_i32(double x) {\n"
        "    if (!(x > -2147483649.0 && x < 2147483648.0)) " + panic
        + "(SCAR_TR(\"to_i32: NaN or out of the i32 range\", \"to_i32: NaN o fuera del rango de i32\"));\n"
        "    return (int32_t)x;\n"
        "}\n"
    )


def _i64_helpers_c(has_tasks):
    """El runtime de i64, con las mismas reglas y los mismos textos
    que i32 y que el intérprete: desbordar, dividir por cero y correr fuera de
    0..63 son un panic, igual que una conversión que no cabe (to_i32 de un i64,
    to_i64 de un f64)."""
    panic = panic_c(has_tasks)
    return runtime_c.template_text(
        "i64",
        PANIC=panic,
    )


def _unsigned_helpers_c(kind, has_tasks):
    """El runtime de un entero sin signo (u8, tarea 3.3; u32, 3.4; u64, 3.5):
    las reglas de i32 con 0..máximo, iguales al intérprete: desbordar (también
    restar de más), dividir por cero, correr fuera de 0..bits-1 y una conversión
    que no cabe son un panic. Una sola plantilla (native/runtime/unsigned.c)
    para todos; el desborde lo revisan __builtin_add_overflow y los demás, que
    sirven también para u64 (no hay un tipo de C más ancho donde hacer la cuenta)."""
    return runtime_c.template_text("unsigned", PANIC=panic_c(has_tasks), T=kind, CT=C_TYPE[kind],
                           MAX=str(INT_RANGES[kind][1]), BITS=str(INT_BITS[kind]))


def _signed_helpers_c(kind, has_tasks):
    """El runtime de un entero con signo más angosto que i32 (i16, tarea 3.6):
    las reglas de i32 en su rango, iguales al intérprete: desbordar, dividir por
    cero, el mínimo / -1, negar el mínimo, correr fuera de 0..bits-1, abs del
    mínimo y una conversión que no cabe son un panic. Una plantilla
    (native/runtime/signed.c) para todos los de la familia CON_SIGNO_CHICOS."""
    lo, hi = INT_RANGES[kind]
    return runtime_c.template_text("signed", PANIC=panic_c(has_tasks), T=kind, CT=C_TYPE[kind],
                           UCT="u" + C_TYPE[kind], MIN=str(lo), MAX=str(hi),
                           BITS=str(INT_BITS[kind]))


def _abs_min_max_helpers_c(has_tasks, with_f32=False, unsigned_=(), signed_=()):
    """abs/min/max, iguales al intérprete (_abs_min_max). abs de un entero es
    exacto, y el del mínimo (que no tiene positivo) es un panic. min/max
    devuelven el primero salvo que el segundo sea menor (mayor): con NaN, el
    primero. Como son funciones, cada argumento se evalúa una sola vez."""
    panic = panic_c(has_tasks)
    s = ""
    for t, ct, lo in (("i32", "int32_t", "INT32_MIN"), ("i64", "int64_t", "INT64_MIN")):
        s += (
            f"static inline {ct} scar_abs_{t}({ct} x) {{\n"
            f"    if (x == {lo}) " + panic + f"(SCAR_TR(\"abs: %lld has no absolute value in {t}\", \"abs: %lld no tiene valor absoluto en {t}\"), (long long)x);\n"
            "    return x < 0 ? -x : x;\n"
            "}\n"
        )
    used = tuple(t for t in UNSIGNED_TYPES if t in unsigned_)   # sin signo: abs es el mismo
    for t in used:
        s += f"static inline {C_TYPE[t]} scar_abs_{t}({C_TYPE[t]} x) {{ return x; }}\n"
    # (el abs de i16 viene con su plantilla, _con_signo_helpers_c)
    small = tuple(t for t in SMALL_SIGNED_TYPES if t in signed_)
    for t, ct in (("i32", "int32_t"), ("i64", "int64_t"), ("f64", "double")) + (
            (("f32", "float"),) if with_f32 else ()) + tuple((t, C_TYPE[t]) for t in used + small):
        s += (
            f"static inline {ct} scar_min_{t}({ct} a, {ct} b) {{ return (b < a) ? b : a; }}\n"
            f"static inline {ct} scar_max_{t}({ct} a, {ct} b) {{ return (b > a) ? b : a; }}\n"
        )
    return s


def _shift_helpers_c(with_check, has_tasks):
    """Corrimientos de bits, con panic fuera de rango (ver Codegen._gen_bits)."""
    panic = panic_c(has_tasks)
    s = (
        "// arithmetic >> without depending on the compiler (shifting a negative\n"
        "// right is 'implementation-defined' in C)\n"
        "static inline int32_t scar_sar_k(int32_t a, int n) {\n"
        "    return a < 0 ? ~(~a >> n) : a >> n;\n"
        "}\n"
    )
    if with_check:
        s += (
            # la cantidad es int64_t: puede venir de un i64, y convertirla a
            # int32_t la truncaría antes de revisar el rango
            runtime_c.template_text(
            "shift",
            PANIC=panic,
        )
        )
    return s


def _rand_runtime_c(needs_rand, has_tasks):
    """El generador de rand(), idéntico al del intérprete (_ScarRand):
    xorshift64 con estado por hilo, sembrado con splitmix64. La
    semilla de una task sale de la de su madre y del número de spawn de la
    madre, calculada en el hilo de la madre: no depende de qué hilo corre
    primero. seed(n) reinicia la semilla del hilo actual; SCAR_SEED fija la de
    main. Sin rand() en el programa no se emite nada (las macros quedan
    vacías)."""
    if not needs_rand:
        if not has_tasks:
            return ""
        return ("#define SCAR_RAND_CHILD_SEED() 0\n"
                "#define SCAR_RAND_THREAD(s) ((void)0)\n")
    return runtime_c.template_text("rand")

BIN_OPS = {"+", "-", "*", "/", "%", "==", "!=", "<", ">", "<=", ">=",
           "&", "|", "^", "<<", ">>"}  # bits: ver _gen_bits
BITS_OPS = {"&", "|", "^", "<<", ">>"}
COMPARISON_OPS = {"==", "!=", "<", ">", "<=", ">="}
BOOL_OPS = {"and", "or"}
C_BOOL_OP = {"and": "&&", "or": "||"}
GENERIC_NAMES = {"Result", "Option"}

# Marcas de los tipos del lenguaje que no son primitivos: viven en types_.py.
# Pipe, File, Socket y Listener no son genéricos, pero File y Socket pueden ser
# el T de un Result (ver _generic_c_type). Vec<T> y Map<K,V> se monomorfizan
# por tipo (ver _vec_c_type, _map_c_type).

# Builtins: nombre SCAR -> (tipos de parámetros, tipo de retorno). El checker
# ya validó aridad y tipos: acá los tipos de parámetro solo dan el tipo
# esperado de cada argumento por posición, y el de retorno, el de la llamada.
BUILTIN_SIGS = {
    "sqrt": ([T_F64], T_F64),
    # rand(): f64 en [0.0, 1.0)
    "rand": ([], T_F64),
    # seed(n): fija la semilla de rand() del hilo actual
    "seed": ([T_I32], T_VOID),
    # libm
    "sin": ([T_F64], T_F64),
    "cos": ([T_F64], T_F64),
    "tan": ([T_F64], T_F64),
    "atan": ([T_F64], T_F64),
    "exp": ([T_F64], T_F64),
    "ln": ([T_F64], T_F64),
    "log10": ([T_F64], T_F64),
    "pow": ([T_F64, T_F64], T_F64),
    "floor": ([T_F64], T_F64),
    "abs": ([T_F64], T_F64),
    # abs/min/max: el tipo real sale de los argumentos (ver infer/Call)
    "min": ([T_F64, T_F64], T_F64),
    "max": ([T_F64, T_F64], T_F64),
    # to_i32/to_f64
    "to_i32": ([T_F64], T_I32),
    "to_i64": ([T_F64], T_I64),
    "to_f64": ([T_I32], T_F64),
    "to_f32": ([T_F64], T_F32),
    "to_u8": ([T_F64], T_U8),
    "to_u32": ([T_F64], T_U32),
    "to_u64": ([T_F64], T_U64),
    "count_ones": ([T_U64], T_I32),
    "trailing_zeros": ([T_U64], T_I32),
    "highest_bit": ([T_U64], T_I32),
    "bits_f32": ([T_F32], T_U32),
    "f32_from_bits": ([T_U32], T_F32),
    "bits_f64": ([T_F64], T_U64),
    "f64_from_bits": ([T_U64], T_F64),
    "to_i16": ([T_F64], T_I16),
    "to_i8": ([T_F64], T_I8),
    "wrapping_add": ([T_U8, T_U8], T_U8),   # el tipo real sale del checker (tipo_int)
    "wrapping_sub": ([T_U8, T_U8], T_U8),
    "wrapping_mul": ([T_U8, T_U8], T_U8),
    "chr": ([T_I32], T_STR),
    "to_str": ([T_STR], T_STR),  # ver el sitio de Call
    "ord": ([T_STR], T_I32),
    # now(): reloj monotónico en segundos, para medir duraciones
    "now": ([], T_F64),
    "pin_core": ([T_I32], T_VOID),
    "pin_free_core": ([], T_I32),
    "cpu_count": ([], T_I32),
    # arg(i): el str es prestado de argv (vive todo el proceso, como un
    # literal): no tiene dueño y nada lo libera.
    "arg": ([T_I32], TypeAnn("Option", [T_STR])),
    "len": ([T_STR], T_I32),
    "int": ([T_STR], TypeAnn("Result", [T_I32])),
    "int64": ([T_STR], TypeAnn("Result", [T_I64])),
    "sleep": ([T_F64], T_VOID),
    "panic": ([T_STR], T_VOID),  # ver el sitio de Call
    # chan_new()/vec_new() aceptan una capacidad opcional (0 = sin límite). Sin
    # anotación en el `let` que las recibe, T es i32, como en el checker; con
    # anotación (let v: Vec<T> = vec_new()), ver marca_new_generico.
    "chan_new": ([T_I32], TypeAnn(CHAN_MARK, [T_I32])),
    "pipe_new": ([], TypeAnn(PIPE_MARK)),
    "shared_new": ([T_I32], TypeAnn(COMP_MARK)),
    "gpu_open": ([], TypeAnn("Result", [TypeAnn(GPU_MARK)])),
    "gpu_open_cpu": ([], TypeAnn("Result", [TypeAnn(GPU_MARK)])),
    "read_pipe": ([T_I32], TypeAnn("Result", [T_STR])),
    # file_open(), tcp_connect() y tcp_listen() no son genéricas: no necesitan
    # anotación en el `let`.
    "file_open": ([T_STR, T_STR], TypeAnn("Result", [TypeAnn(FILE_MARK)])),
    "tcp_connect": ([T_STR, T_I32], TypeAnn("Result", [TypeAnn(SOCKET_MARK)])),
    "tcp_listen": ([T_I32], TypeAnn("Result", [TypeAnn(LISTENER_MARK)])),
    "vec_new": ([T_I32], TypeAnn(VEC_MARK, [T_I32])),
    # map_new(): sin anotación, Map<i32,i32> (como en el checker); con
    # anotación, ver marca_new_generico.
    "map_new": ([], TypeAnn(MAP_MARK, [T_I32, T_I32])),
    # inject_chan(handle, chan): los tipos de parámetro son solo de
    # posición (el handle trae su task y el Chan su T); lo que importa es el
    # retorno, Result<()>, para que `let r = inject_chan(...)` infiera bien.
    "inject_chan": ([TypeAnn(TASK_MARK), TypeAnn(CHAN_MARK, [T_I32])], TypeAnn("Result", [T_VOID])),
}


class _ShadowSubBlock:
    """Un bloque falso (solo `.stmts`) con la cola de un bloque a partir de un
    `let` que sombrea a otro. Sirve para pasarle esa cola a
    _block_is_straight_line/_block_always_returns, que solo miran `.stmts`,
    cuando gen_block le abre un `{}` propio. No es un nodo del AST."""

    __slots__ = ("stmts",)

    def __init__(self, stmts):
        self.stmts = stmts


def _live_runtime_c():
    """El registro de dueñas vivas, que un panic recorre para soltar lo que
    estaba vivo. Vive en ScarThread (tls.c): por hilo con tasks, y con el
    planificador el de cada tarea."""
    return runtime_c.template_text("live")


# scar_thread no es static: el asm la nombra, y con -flto una variable static que
# solo se usa desde un asm se cae (undefined reference); 'used' la sostiene
_TLS_X86 = (
    "__thread ScarThread scar_thread __attribute__((used, visibility(\"hidden\")));\n"
    "static inline ScarThread *scar_tls(void) {\n"
    "    ScarThread *p;\n"
    "    __asm__ volatile(\"movq %%fs:0, %0\\n\\tleaq scar_thread@tpoff(%0), %0\" : \"=r\"(p));\n"
    "    return p;\n"
    "}"
)
_TLS_ARM64 = (
    "__thread ScarThread scar_thread __attribute__((used, visibility(\"hidden\")));\n"
    "static inline ScarThread *scar_tls(void) {\n"
    "    ScarThread *p;\n"
    "    __asm__ volatile(\"mrs %0, tpidr_el0\\n\\tadd %0, %0, #:tprel_hi12:scar_thread, lsl #12\\n\\t\"\n"
    "                     \"add %0, %0, #:tprel_lo12_nc:scar_thread\" : \"=r\"(p));\n"
    "    return p;\n"
    "}"
)
# en una librería (.so) no hay modelo local-exec, y en otras arquitecturas no
# hay asm: una función que no se inlinea, con una barrera para que el
# compilador no la tome por pura y junte dos llamadas
_TLS_SLOW = (
    "static __thread ScarThread scar_thread;\n"
    "__attribute__((noinline)) static ScarThread *scar_tls(void) {\n"
    "    ScarThread *p = &scar_thread;\n"
    "    __asm__ volatile(\"\" : \"+r\"(p));\n"
    "    return p;\n"
    "}"
)


# Capa portable de salto no-local del guardián de las extern fn: en POSIX
# sigsetjmp/siglongjmp (preservan la máscara de señales); en Windows (MinGW) no
# existen, se cae a setjmp/longjmp.
_GUARD_C_TYPES = (
    "#include <setjmp.h>\n"
    "#ifdef _WIN32\n"
    "typedef jmp_buf scar_sig_jmp_buf;\n"
    "#define SCAR_SIGSETJMP(env) setjmp(env)\n"
    "#define SCAR_SIGLONGJMP(env, v) longjmp((env), (v))\n"
    "#else\n"
    "typedef sigjmp_buf scar_sig_jmp_buf;\n"
    "#define SCAR_SIGSETJMP(env) sigsetjmp((env), 1)\n"
    "#define SCAR_SIGLONGJMP(env, v) siglongjmp((env), (v))\n"
    "#endif"
)


def _tls_runtime_c(by_thread, library, with_guard):
    """ScarThread (tls.c) y scar_tls(): sin hilos, una variable común. El
    sigjmp_buf del guardián de las extern fn solo cuando hay extern fn
    (sigjmp_buf pide _GNU_SOURCE, que sin tareas ni extern no se define)."""
    if not by_thread:
        tls = "static ScarThread scar_thread;\n#define scar_tls() (&scar_thread)"
    elif library:
        tls = _TLS_SLOW
    else:
        # (en Windows no hay planificador ni TLS por %fs: la variante común)
        # (el ensamblador de tcc no sabe `@tpoff`; como no optimiza, la común le sirve)
        tls = ("#if defined(__x86_64__) && !defined(_WIN32) && !defined(__TINYC__)\n" + _TLS_X86
               + "\n#elif defined(__aarch64__) && !defined(_WIN32) && !defined(__APPLE__)\n"
               + _TLS_ARM64 + "\n#else\n" + _TLS_SLOW + "\n#endif")
    return runtime_c.template_text("tls", TLS=tls,
                           GUARD_TYPES=_GUARD_C_TYPES if with_guard else "",
                           GUARD_ENV="    scar_sig_jmp_buf guard_env;" if with_guard else "")


_PANIC_MAIN_C = runtime_c.template_text("panic_main")


# Nombres que una export fn no puede tener: el símbolo de C que exporta la
# librería chocaría con C, con la libc o con el runtime.
_C_RESERVED_EXPORT = frozenset("""
auto break case char const continue default do double else enum extern float
goto if inline int long register restrict return short signed sizeof static
struct switch typedef union unsigned void volatile while bool true false
NULL EOF stdin stdout stderr errno FILE main
printf fprintf sprintf snprintf vprintf puts putchar fputs fwrite fread fopen
fclose fflush fgets getline scanf perror remove rename tmpfile
malloc calloc realloc free exit abort atexit atoi atol strtol strtod qsort
bsearch abs labs rand srand getenv system
strlen strcmp strncmp strcpy strncpy strcat strdup strchr strstr memcpy
memmove memset memcmp strerror
sin cos tan asin acos atan atan2 exp log log2 log10 pow sqrt floor ceil
round fabs fmod hypot
read write close open pipe fork dup dup2 select poll kill signal raise
sleep usleep nanosleep socket bind listen accept connect send recv
setjmp longjmp
""".split())


def _live_truncate_returns(line):
    """Antepone `scar_n_live = __scar_vbase;` a cada `return` de una línea de C
    (fuera de literales de cadena o carácter), para dar de baja las vivas de la
    función al salir."""
    return _rewrite_returns(line, lambda ret: "{ scar_n_live = __scar_vbase; " + ret + " }")


def _frame_pop_returns(line, ret_c, pop="SCAR_FRAME_POP()"):
    """Cada `return` de una línea de C saca el ScarFrame de la fn (tls.c) después de
    calcular lo que devuelve: un panic al calcularlo todavía es de esta fn."""
    def wrap(ret):
        value = ret[len("return"):-1].strip()
        if not value:
            return f"{{ {pop}; return; }}"
        if ret_c is None:
            return f"{{ {value}; {pop}; return; }}"
        return f"{{ {ret_c} __scar_r = ({value}); {pop}; return __scar_r; }}"
    unfinished = []
    out = _rewrite_returns(line, wrap, unfinished)
    if unfinished:
        # cada salida tiene que sacar el ScarFrame: un return partido en dos líneas dejaría la cadena
        # apuntando a una pila que ya no es de nadie
        raise AssertionError(f"a return that does not end in its line of C: {unfinished[0][:120]!r}")
    return out


def _rewrite_returns(line, wrap, unfinished=None):
    """Cambia cada `return ...;` de una línea de C (fuera de literales de cadena o
    carácter) por wrap(el return entero). Un return que no termina en la línea va a
    `unfinished`, si se pasa."""
    if "return" not in line:
        return line
    out = []
    i, n = 0, len(line)
    change = False
    while i < n:
        ch = line[i]
        if ch in "\"'":
            j = i + 1
            while j < n and line[j] != ch:
                j += 2 if line[j] == "\\" else 1
            out.append(line[i:j + 1])
            i = j + 1
            continue
        if line.startswith("return", i) and (i == 0 or not (line[i - 1].isalnum() or line[i - 1] == "_")) \
                and (i + 6 >= n or not (line[i + 6].isalnum() or line[i + 6] == "_")):
            j, depth = i, 0
            while j < n and (line[j] != ";" or depth > 0):
                if line[j] in "\"'":
                    q = line[j]
                    j += 1
                    while j < n and line[j] != q:
                        j += 2 if line[j] == "\\" else 1
                elif line[j] in "([{":
                    depth += 1      # `return ({ a; b; });`: el `;` de adentro no termina el return
                elif line[j] in ")]}":
                    depth -= 1
                j += 1
            if j >= n:
                if unfinished is not None:
                    unfinished.append(line[i:])
                out.append(line[i:])
                break
            out.append(wrap(line[i:j + 1]))
            change = True
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out) if change else line


def _expr_mentions_name(node, name):
    """True si `node` (una expresión o cualquier subárbol) lee la variable
    `name`. Se usa con el lado derecho de un `let` que sombrea."""
    if isinstance(node, Ident):
        return node.name == name
    return any(_expr_mentions_name(h, name) for h in child_nodes(node))


def _field_path(node):
    """`c.data.x` -> ("c", "data", "x"); None si la raíz no es una variable."""
    parts = []
    while isinstance(node, FieldAccess):
        parts.append(node.field)
        node = node.obj
    if not isinstance(node, Ident):
        return None
    parts.append(node.name)
    return tuple(reversed(parts))


def _expr_mentions_path(node, path):
    """True si `node` usa el campo `path` o algo que lo contiene o que está
    dentro de él (el struct entero, un subcampo). Un campo hermano (`c.nombre`
    frente a `c.data`) no cuenta."""
    if isinstance(node, FieldAccess):
        p = _field_path(node)
        if p is not None:
            n = min(len(p), len(path))
            return p[:n] == path[:n]
        return _expr_mentions_path(node.obj, path)
    if isinstance(node, Ident):
        return node.name == path[0]
    return any(_expr_mentions_path(h, path) for h in child_nodes(node))


# s[i] y len(s) no recorren el str entero en cada llamada:
# cada hilo recuerda los dos últimos str que midió (dos, para recorrer
# dos a la vez) con su largo en caracteres, si es todo ASCII y el último
# carácter visitado. Vale mientras esa dirección tenga ese texto: un str
# no cambia mientras vive, así que solo deja de valer al liberarse
# (scar_free) o al salir del hilo (send, spawn, memoria de quien llama a
# una librería). Ahí se olvida (las marcas /*SCAR_STRC*/).
# El contexto raíz de main (y de cada llamada a una export fn): las mismas
# líneas en los dos lugares.
def _root_start_c(name):
    return runtime_c.template_text(
        "root_start",
        NAME=str(name),
    )


# cancela y espera a las hijas sin join, y suelta la raíz
def _root_end_c(pad="    "):
    return runtime_c.template_text(
        "root_end",
        PAD=str(pad),
    )


_STRC_C = (
    "// The last two strs measured on this thread: scar_strc and scar_strc_ult, in\n"
    "// ScarThread (tls.c); see scar_strc_measure\n"
    "#define SCAR_HAS_STRC 1"
)

_RE_STRC_MARK = re.compile(r"^([ \t]*)/\*SCAR_STRC(_FREE)?\*/\n", re.M)


def _strc_marks(c, uses):
    """Donde un str puede dejar de valer, se olvida el recuerdo (en
    scar_free, solo si lo que se libera es el recordado); si el programa no
    usa s[i] ni len(s), la marca desaparece."""
    if not uses:
        return _RE_STRC_MARK.sub("", c)

    def put_line(m):
        if m.group(2):
            return (f"{m.group(1)}if (p == scar_strc[0].p) scar_strc[0].p = NULL;\n"
                    f"{m.group(1)}if (p == scar_strc[1].p) scar_strc[1].p = NULL;\n")
        return f"{m.group(1)}scar_strc[0].p = scar_strc[1].p = NULL;\n"
    return _RE_STRC_MARK.sub(put_line, c)
