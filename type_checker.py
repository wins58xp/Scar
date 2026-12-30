"""
Verificador estático de tipos para SCAR.

Camina el AST ANTES de ejecutar nada y rechaza programas inválidos. Esto es lo que
separa "un prototipo que corre" de un lenguaje con garantías reales: hasta ahora,
SCAR descubría sus errores de tipo en runtime (como Python). Este módulo los atrapa
en tiempo de compilación.

Alcance de este primer verificador (deliberadamente honesto, no completo):
  - tipos de parámetros y retorno de funciones/tareas
  - operaciones binarias (+, -, *, /, comparaciones) requieren tipos numéricos
    compatibles; comparar str con str o bool con bool está permitido para ==/!=
  - llamadas a función: aridad y tipos de argumentos
  - acceso a campos de struct: el struct debe existir y el campo también
  - construcción de struct literal: todos los campos requeridos, tipos correctos
  - el operador `?` solo es válido dentro de una función que devuelve Result<T>,
    y el tipo interno debe coincidir con el T declarado
  - `return` debe coincidir con el tipo de retorno declarado de la función
  - variables no declaradas antes de usarse

The T of a `None` or an `Err(...)` comes from where it goes: `_infer` gets an
`expected_ty` when the place says it (the annotation of a `let`, the return type
in a `return`, the parameter in a call, the field of a struct...). Without that
it cannot be known and it is an error asking to write it, the same rule as for
the data-less variant of any generic enum (`Nothing` in a `Box<T>`): they are
variants of the prelude enums (prelude.py). Before, they silently became
`Option<i32>`/`Result<i32>`; measured over the whole corpus (2026-12-19), no
program relied on that.
"""

from i18n import tr
import prelude
from parser import (mark_generic_new, Parser,
    Program, StructDecl, FnDecl, ExternFnDecl, ExternTypeDecl, ExternLibDecl, Block, LetStmt, ReturnStmt, ExprStmt, IfStmt,
    WhileStmt, ForStmt, LendStmt, AssignStmt, NumLit, StrLit, BoolLit, Ident,
    BinOp, UnaryOp, Call, MethodCall, FieldAccess, IndexExpr, SliceExpr, StructLit, SpawnExpr, ArrayLit, ConstDecl, ConstTable, IfExpr, is_panic_stmt,
    TryExpr, PrintExpr, block_always_returns,
    BreakStmt, ContinueStmt, block_never_falls_through, Node, child_nodes, _NON_CHILD_ATTRS,
    EnumDecl, EnumNew, EnumTag, EnumPayload, NoValue,
)
from types_ import SCALAR_TYPES, SCALAR_TYPES_STR, NUMERIC_TYPES  # familias de tipos (types_.py)
from types_ import (T_U8, T_U32, T_U64, T_I16, T_I8, UNSIGNED_TYPES, LITERAL_ADAPTS, widens_to, int_literal_fits, INT_RANGES)
from types_ import INTEGER_TYPES, CRELU_RESULT, vec_arg_is_read
from types_ import (TypeAnn, T_I32, T_I64, T_F32, T_F64, T_STR, T_BOOL, T_VOID,
                    int_literal_type, MATH_F32, numeric_result, numeric_mix_ok, f32_literal,
                    RESULT, OPTION_MARK, TASK_MARK, CHAN_MARK, VEC_MARK, MAP_MARK, PIPE_MARK,
                    FILE_MARK, SOCKET_MARK, FN_MARK, LISTENER_MARK, FFI_SUPPORTED_TYPES,
                    COMP_MARK, GPU_MARK, GPUVEC_MARK, GPUVEC_ELEMS)
import old_names
from fresh_owned import (is_struct_compound, resolve_consumed_option_params, resolve_consumed_params,
                         resolve_borrowed_containers, resolve_returned_params, resolve_fixed_vecs)
import gpu_fn
import lend
from arrays import lower_arrays
from constants import lower_constants
from enum_match import lower_enums, lower_main_result
from if_expr import lower_if_expr, any_if_expr
from continue_stmt import lower_continue
import places
import slices
import task_calls
import place_names
import re
import copy
import types_

# El i32 más grande. Un literal entero mayor es un error.
_I32_MAX = 2147483647

# Los tipos a los que se adapta un número escrito al lado en una operación de
# bits: solo los enteros (un 1 al lado de un f32 sigue siendo un entero, y el
# error lo dice así).
_INT_LITERAL_ADAPTS = tuple(t for t in LITERAL_ADAPTS if t in INTEGER_TYPES)


# Lo que devuelven las lecturas de bytes de File y Socket: read_bytes, un
# Vec<i32> (de antes de u8; sigue igual); read_u8, un Vec<u8>.
_READ_ELEM = {"read_bytes": T_I32, "read_u8": T_U8}


# to_i32, to_i64, to_u8, to_u32, to_f32, to_f64: una por cada tipo numérico.
_CONVERSIONS = {f"to_{t}": TypeAnn(t) for t in NUMERIC_TYPES}


def _is_number(expr):
    """Un número escrito en el programa. El de una constante no cuenta: su tipo ya está decidido
    (constants.py)."""
    return isinstance(expr, NumLit) and expr.const_ty is None


def _int_literal_value(expr):
    """El valor de un número entero escrito (`5`, `-5`, `0xFF`), o None."""
    if _is_number(expr) and not isinstance(expr.value, float):
        return expr.value
    if (isinstance(expr, UnaryOp) and expr.op == "-" and _is_number(expr.expr)
            and not isinstance(expr.expr.value, float)):
        return -expr.expr.value
    return None


def _is_array_new(expr):
    return isinstance(expr, Call) and isinstance(expr.callee, Ident) and expr.callee.name == "array_new"


def _known_index(expr):
    """El valor de un índice que se conoce al compilar (un número o una constante, con su signo)."""
    if isinstance(expr, UnaryOp) and expr.op == "-":
        v = _known_index(expr.expr)
        return None if v is None else -v
    return expr.value if isinstance(expr, NumLit) and isinstance(expr.value, int) else None


def _written(expr):
    """Un número escrito como lo escribió el usuario: `0xFF` se cita así, no como
    255 (los decimales, con su valor)."""
    if isinstance(expr, UnaryOp) and expr.op == "-":
        return "-" + _written(expr.expr)
    if isinstance(expr, NumLit) and expr.written:
        return expr.written
    return str(expr.value) if isinstance(expr, NumLit) else "?"


def _or_list(kinds):
    """("i32", "i64", "u8") -> "i32, i64 o u8" ("or" en inglés): los mensajes que nombran una
    familia de tipos salen de la familia (types_.py), no de una lista escrita."""
    return ", ".join(kinds[:-1]) + tr(" or ", " o ") + kinds[-1]


class TypeError_(Exception):
    """Error de tipo detectado en tiempo de compilación."""
    def __init__(self, msg, line=None, col=None, file=None):
        self.msg = msg
        self.line = line
        self.col = col
        # módulos: el archivo, si el error está en un módulo
        self.source_file = file
        if file:
            loc = tr(f" ({file}, line {line})",
                f" ({file}, línea {line})") if line else f" ({file})"
        else:
            loc = tr(f" (line {line})",
                f" (línea {line})") if line else ""
        super().__init__(f"{msg}{loc}")


# Las marcas de los tipos especiales (Option, Task, Chan, Vec, Map, Pipe, File,
# Socket, Listener, fn) viven en types_.py.

# Bounds conocidos sobre un parámetro de tipo abstracto (ej. la 'T' de
# 'fn sumar<T: Numeric>(...)') -> qué operadores binarios habilitan sobre un
# valor de ese tipo dentro del cuerpo de la función. No hay bounds
# "definidos por el usuario": un nombre que no aparece acá no habilita nada
# y T se comporta como opaco. '==' / '!=' quedan afuera a propósito: ya
# funcionan sobre un 'T' sin bound (dos valores del mismo T son "tipos
# idénticos" para _compatible, que no exige numérico). '%' también queda
# afuera: 'Numeric' cubre i32 y f64 por igual, y el módulo de punto flotante
# no tiene un operador nativo en C (a diferencia de scar_imod, de i32);
# agregarlo exige decidir esa semántica primero.
BOUND_OPS = {
    "Numeric": {"+", "-", "*", "/", "<", ">", "<=", ">=", "==", "!="},
}

# FFI_SUPPORTED_TYPES y la regla de qué cruza una extern fn: types_.ffi_tipo_ok.

BUILTIN_FN_TYPES = {
    # nombre -> (tipos de parámetros, tipo de retorno)
    "sqrt": ([T_F64], T_F64),
    # rand(): sin argumentos, f64 en [0.0, 1.0) -- mismo criterio que sqrt()
    # (mapea directo a una función matemática de libc, sin genéricos ni
    # marca de tipo). Ver BUILTIN_SIGS en codegen/ y BUILTINS en
    # interpreter.py para el mapeo real a rand()/srand() de C y a
    # random.random() del intérprete.
    "rand": ([], T_F64),
    # seed(n): fija la semilla de rand() de la tarea actual (las
    # tasks que cree después derivan la suya de esta). Mismo generador en
    # los dos backends, así que con la misma semilla dan los mismos números.
    "seed": ([T_I32], T_VOID),
    # to_i32(x)/to_f64(n): conversión explícita entre
    # los dos números. to_i32 trunca hacia cero (como `as i32` en C/Rust);
    # NaN o un valor que no entra en i32 es un panic, no un número inventado.
    # Funciones de libm sobre f64 (filtro del sismógrafo), con la
    # semántica de C en los dos backends: ln(0) = -inf, ln(-1) = nan, exp
    # de algo grande = inf (Python lanza excepciones en esos casos).
    "sin": ([T_F64], T_F64),
    "cos": ([T_F64], T_F64),
    "tan": ([T_F64], T_F64),
    "atan": ([T_F64], T_F64),
    "exp": ([T_F64], T_F64),
    "ln": ([T_F64], T_F64),
    "log10": ([T_F64], T_F64),
    "pow": ([T_F64, T_F64], T_F64),
    "floor": ([T_F64], T_F64),
    # abs/min/max: de cualquier número; los revisa su
    # propio bloque en _infer/Call. abs de un entero es un entero (exacto), y
    # abs del mínimo (que no tiene positivo) es un panic.
    "abs": ([T_F64], T_F64),
    "min": ([T_F64, T_F64], T_F64),
    "max": ([T_F64, T_F64], T_F64),
    # to_i32/to_i64/to_f64 aceptan cualquier número (i32, i64 o f64);
    # el argumento lo revisa su propio bloque en _infer/Call (NUMERIC_CONVERSIONS).
    # Un valor que no cabe en el destino es un panic, nunca un número truncado.
    "to_i32": ([T_F64], T_I32),
    "to_i64": ([T_F64], T_I64),
    "to_f64": ([T_I32], T_F64),
    # to_f32(x): de un f64 redondea al f32 más cercano (lo que no cabe es
    # ±inf, como en C); de un entero, lo mismo.
    "to_f32": ([T_F64], T_F32),
    # to_u8(x): de cualquier número; un valor fuera de 0..255 (o NaN) es un panic,
    # y de un decimal trunca hacia cero, como to_i32 (tarea 3.3)
    "to_u8": ([T_F64], T_U8),
    # to_u32(x): lo mismo, de 0 a 4.294.967.295 (tarea 3.4)
    "to_u32": ([T_F64], T_U32),
    # to_u64(x): lo mismo, de 0 a 18.446.744.073.709.551.615 (tarea 3.5)
    "to_u64": ([T_F64], T_U64),
    # count_ones(x): cuántos bits en 1 tiene un u64 (popcount); trailing_zeros(x): la
    # posición del bit en 1 más bajo (0..63), 64 si x es 0. Para bitboards.
    "count_ones": ([T_U64], T_I32),
    "trailing_zeros": ([T_U64], T_I32),
    # highest_bit(x): la posición del bit en 1 más alto (0..63), -1 si x es 0
    "highest_bit": ([T_U64], T_I32),
    # bits_f32(x): los 32 bits de un f32 tal cual, como u32 (IEEE 754), y
    # f32_from_bits(u) el f32 de esos bits; lo mismo con f64 y u64. Para guardar
    # y leer decimales en un archivo binario (los pesos de una red) sin perder
    # nada: f32_from_bits(bits_f32(x)) es x, bit a bit, también con -0.0, inf y nan.
    "bits_f32": ([T_F32], T_U32),
    "f32_from_bits": ([T_U32], T_F32),
    "bits_f64": ([T_F64], T_U64),
    "f64_from_bits": ([T_U64], T_F64),
    # to_i16(x): de -32.768 a 32.767 (tarea 3.6), con las mismas reglas
    "to_i16": ([T_F64], T_I16),
    # to_i8(x): de -128 a 127 (los pesos de 8 bits de una red NNUE), igual
    "to_i8": ([T_F64], T_I8),
    # suma_ciclica / resta_ciclica / mult_ciclica: la cuenta de dos enteros sin
    # signo del mismo tipo, dando la vuelta en vez de un panic (hashes, CRC,
    # números al azar). Los revisa su propio bloque en _infer/Call.
    "wrapping_add": ([T_U8, T_U8], T_U8),
    "wrapping_sub": ([T_U8, T_U8], T_U8),
    "wrapping_mul": ([T_U8, T_U8], T_U8),
    # chr(n): el carácter de código Unicode n, como str (propio); ord(s): el
    # código del primer carácter de s. Código inválido (0, sustituto o mayor
    # que 0x10FFFF) o un str vacío son un panic.
    "chr": ([T_I32], T_STR),
    # to_str(x): un número, un bool o un str como texto, con el
    # mismo formato que print (to_str(2.5) es "2.5", to_str(true) "true").
    # Su propio bloque en _infer/Call revisa el tipo. El str es propio.
    "to_str": ([T_STR], T_STR),
    "ord": ([T_STR], T_I32),
    # now(): sin argumentos, f64 -- segundos de un reloj MONOTÓNICO (no reloj
    # de pared), pensado para restar dos llamadas y medir una duración, no
    # para timestamps absolutos ni para persistir/comparar entre corridas.
    # Ver BUILTIN_SIGS en codegen/ (scar_now(), helper propio e
    # independiente de scar_monotonic_now()/tasks) y BUILTINS en
    # interpreter.py (time.monotonic()).
    "now": ([], T_F64),
    # pin_core(k): la tarea que la llama queda en el núcleo k (core.c);
    # en el intérprete no hace nada
    "pin_core": ([T_I32], T_VOID),
    # pin_free_core(): un núcleo que ninguna otra tarea ni otro proceso
    # tenga; da cuál (0 a n - 1) o -1 (en el intérprete, siempre -1)
    "pin_free_core": ([], T_I32),
    # cpu_count(): los núcleos que el programa puede usar (los mismos que mira el runtime para
    # repartir las tareas), con o sin tareas
    "cpu_count": ([], T_I32),
    # arg(i): el i-ésimo argumento del programa en la línea de
    # comandos, contando desde 0 (el nombre del programa no es un argumento:
    # `scar run f.scar -- 1000` y `./f 1000` dan arg(0) = Some("1000") en los
    # dos backends). Fuera de rango (o negativo) es None, como .get(). El str
    # es PRESTADO del proceso (argv vive hasta que el programa termina, igual
    # que un literal): nadie lo libera, así que a propósito NO figura en
    # _is_str_owned_call. Un argumento que no es UTF-8 válido es un panic.
    "arg": ([T_I32], TypeAnn(OPTION_MARK, [T_STR])),
    "len": ([T_STR], T_I32),
    "int": ([T_STR], TypeAnn(RESULT, [T_I32])),
    # int64(s), misma regla que int(s) pero con el rango de i64.
    "int64": ([T_STR], TypeAnn(RESULT, [T_I64])),
    # chan_new NO vive acá a propósito -- ver el bloque dedicado en
    # _infer/Call. Es la única builtin de aridad variable (0 o 1
    # argumentos: capacidad opcional del canal), y este dict solo modela
    # aridad fija (ver el chequeo `len(arg_types) != len(param_types)`
    # más abajo) -- forzarla acá exigiría o bien mentir con una entrada
    # de aridad fija (rompe uno de los dos casos) o enseñarle aridad
    # variable a TODO este mecanismo para un solo caso. Más sano: sacarla
    # del mecanismo genérico y darle su propio bloque, igual que 'None'
    # ya tiene el suyo unas líneas más abajo por el mismo motivo de fondo
    # (sin argumentos de los que inferir T).
    # vec_new tampoco vive acá, por el mismo motivo que chan_new (ver la
    # nota de arriba): pasó a aceptar 0 o 1 argumento (capacidad inicial
    # opcional del buffer, ver scar_vec_new_<T> en codegen/) y este dict
    # solo modela aridad fija -- su propio bloque dedicado vive en
    # _infer/Call, justo debajo del de chan_new.
    "map_new": ([], TypeAnn(MAP_MARK, [T_I32, T_I32])),
    "sleep": ([T_F64], T_VOID),
    # panic(msg) termina la tarea (y en cascada, como cualquier
    # panic de runtime). Marca un camino imposible por invariante: cuenta como
    # salida para "todos los caminos terminan en return" (ver
    # parser.block_always_returns).
    "panic": ([T_STR], T_VOID),
    "read_pipe": ([T_I32], TypeAnn(RESULT, [T_STR])),
    "pipe_new": ([], TypeAnn(PIPE_MARK)),
    # shared_new(n): un Shared de n u64 en cero (ver COMP_MARK)
    "shared_new": ([T_I32], TypeAnn(COMP_MARK)),
    "file_open": ([T_STR, T_STR], TypeAnn(RESULT, [TypeAnn(FILE_MARK)])),
    "tcp_connect": ([T_STR, T_I32], TypeAnn(RESULT, [TypeAnn(SOCKET_MARK)])),
    "tcp_listen": ([T_I32], TypeAnn(RESULT, [TypeAnn(LISTENER_MARK)])),
    # gpu_open(): la tarjeta (una dueña a la vez; sin tarjeta, una que calcula en la CPU
    # con los mismos bits). gpu_open_cpu(): esa, aunque haya tarjeta. Ver GPU_MARK.
    "gpu_open": ([], TypeAnn(RESULT, [TypeAnn(GPU_MARK)])),
    "gpu_open_cpu": ([], TypeAnn(RESULT, [TypeAnn(GPU_MARK)])),
}


# Todos los nombres que una llamada `nombre(...)` resuelve
# como builtin. Los de aridad variable o con reglas propias (chan_new,
# vec_new, array_new, inject_chan, accept_chan) tienen su bloque en _infer y no viven en
# BUILTIN_FN_TYPES. Son nombres reservados para todo lo que se puede llamar:
# una fn, task o extern con uno de estos nombres, o un parámetro o variable de
# tipo fn, es un error. Antes el builtin ganaba en silencio en los backends
# (y no siempre en los dos: `fn abs<T>` corría la del usuario en el nativo y
# el builtin en el intérprete). scripts/test_builtins_sync.py verifica que el
# intérprete y codegen implementen exactamente estos nombres.
BUILTIN_NAMES = frozenset(BUILTIN_FN_TYPES) | frozenset(
    {"chan_new", "vec_new", "array_new", "inject_chan", "accept_chan"})
# De esos, los que el checker cambia por otro nodo: nunca llegan al intérprete ni al generador de C
# (_infer_array_new).
LOWERED_BUILTINS = frozenset({"array_new"})


class TypeEnv:
    def __init__(self, parent=None):
        self.vars = {}
        self.moved = set()   # nombres movidos (transferidos a una tarea) EN ESTE scope
        # nombres que son dueños de un buffer de heap real EN ESTE scope --
        # p. ej. 'let x = a + b' (concatenación). Mismo
        # rol que owner_stack en codegen/, pero del lado del checker: acá
        # no se decide a quién liberar, se decide a quién hay que exigirle
        # la regla de movimiento en _move_if_needed pese a que
        # TypeAnn.is_copy() diga que str es Copy (is_copy() solo no alcanza:
        # es una propiedad del tipo, no de esta variable).
        self.owned_alloc = set()
        # nombres que son un PRÉSTAMO (alias a un slot que sigue viviendo
        # dentro de un Vec<T>/Map<K,V> ajeno) EN ESTE scope:
        # scar_vec_get_*/scar_map_get_* (codegen/) devuelven el MISMO
        # puntero que sigue en v.data[index]/el slot del Map, nunca una
        # copia (ver _let_creates_fresh_owner, que por eso YA excluye
        # a propósito a `.get()` de "fresco" del lado de codegen). Pero
        # nada de este lado impedía que ese alias se tratara como un
        # valor recién nacido y se "moviera" (push/set/spawn/chan.send)
        # a un SEGUNDO dueño mientras el contenedor original seguía
        # siendo el primero -- exactamente el aliasing que reprodujo
        # snake_complete.scar (`cuerpo.get(j)` -> `recortado.push(e)`)
        # bajo ASan como `Freed heap region`. `borrowed` es el tercer
        # estado que faltaba junto a `moved`/`owned_alloc`: ver
        # `_is_borrowing_get`/`_move_if_needed`.
        self.borrowed = set()
        # El dato compuesto que liga un brazo de match sobre un enum (paso 2b
        # de la 2.7, enum_match._ligaduras) es una vista de adentro del valor:
        # q -> ("var", "c") o ("path", "x.forma"). Mover q (o una parte)
        # mueve el valor entero, y el valor no queda en un estado que se pueda
        # volver a leer (la casilla del dato vacía).
        self.enum_payload_of = {}
        # Nombres marcados movidos porque un brazo de match se llevó un dato
        # suyo (dato_de_enum): en un loop siguen la regla simple, como un
        # campo movido (la vuelta siguiente leería la casilla vacía; el nativo
        # no lo sigue con un flag).
        self.moved_by_payload = set()
        # Nombres que NO se pueden reasignar EN ESTE scope, con el
        # tipo de declaración para el mensaje ('let', 'param', 'for', 'while let').
        self.immutables = {}
        self.parent = parent

    def define(self, name, ty, mut=True, kind="let"):
        self.vars[name] = ty
        if mut:
            self.immutables.pop(name, None)
        else:
            self.immutables[name] = kind
        self.moved.discard(name)  # una nueva declaración siempre empieza sin mover
        # también los campos movidos de una declaración anterior
        self.moved = {m for m in self.moved if not m.startswith(name + ".")}
        self.owned_alloc.discard(name)  # ídem: sin dueña de heap hasta que se marque
        self.borrowed.discard(name)  # ídem: sin marca de préstamo hasta que se marque

    def get(self, name, node=None):
        env = self
        while env is not None:
            if name in env.vars:
                return env.vars[name]
            env = env.parent
        raise TypeError_(
            tr(f"undeclared variable: '{name}'",
                f"variable no declarada: '{name}'"),
            getattr(node, "line", None),
            getattr(node, "col", None),
            getattr(node, "source_file", None),
        )

    def immutable_kind(self, name):
        """None si 'name' se puede reasignar; si no, cómo se declaró."""
        owner = self._owner(name)
        if owner is None:
            return None
        return owner.immutables.get(name)

    def _owner(self, name):
        env = self
        while env is not None:
            if name in env.vars:
                return env
            env = env.parent
        return None

    def mark_moved(self, name):
        owner = self._owner(name)
        if owner is not None:
            owner.moved.add(name)
        env = self
        while env is not None:
            if name in env.enum_payload_of:
                type_src, src = env.enum_payload_of[name]   # ver dato_de_enum
                if type_src == "var":
                    self.mark_moved(src)
                    owner_name = self._owner(src)
                    if owner_name is not None:
                        owner_name.moved_by_payload.add(src)
                elif type_src == "path":
                    self.mark_moved_path(src)
                break
            if name in env.vars:
                break
            env = env.parent

    def is_enum_payload(self, name):
        env = self
        while env is not None:
            if name in env.enum_payload_of:
                return True
            if name in env.vars:
                return False
            env = env.parent
        return False

    def payload_source(self, name):
        """Si `name` es el dato que ligó un brazo de match (también el de un
        `while let`, que es un match desde el Paso 6d.1; ver enum_payload_of):
        ("var", "o"), ("path", "c.quiza") o ("element", ""); si no, None."""
        env = self
        while env is not None:
            if name in env.enum_payload_of:
                return env.enum_payload_of[name]
            if name in env.vars:
                return None
            env = env.parent
        return None

    def is_moved(self, name):
        owner = self._owner(name)
        return owner is not None and name in owner.moved

    # movimiento de un CAMPO. `let x = r.campo` mueve solo
    # ese campo: `r.otro` se sigue pudiendo usar, `r.campo` y `r` entero no
    # (hasta reasignar `r.campo` o `r`). Se guarda como "r.campo" en el
    # mismo conjunto `moved` del scope dueño de `r`.
    def mark_moved_path(self, path):
        owner = self._owner(path.split(".")[0])
        if owner is not None:
            owner.moved.add(path)

    def moved_paths_under(self, root):
        owner = self._owner(root)
        if owner is None:
            return []
        return sorted(m for m in owner.moved if m.startswith(root + "."))

    def moved_conflict(self, path):
        """El camino movido que impide leer `path` ("r.a.b"): el propio,
        uno que lo contiene ("r.a"), o None."""
        parts = path.split(".")
        owner = self._owner(parts[0])
        if owner is None:
            return None
        for i in range(2, len(parts) + 1):
            pre = ".".join(parts[:i])
            if pre in owner.moved:
                return pre
        return None

    def revive_path(self, path):
        owner = self._owner(path.split(".")[0])
        if owner is not None:
            owner.moved = {m for m in owner.moved if m != path and not m.startswith(path + ".")}

    def mark_owned_alloc(self, name):
        """Registra `name` como dueña de un buffer de heap real (hoy: el
        resultado de una concatenación de str) en el scope donde fue
        declarada. Calcado de mark_moved(), mismo motivo para buscar
        _owner() en vez de asumir el scope actual: LetStmt llama a esto
        justo después de env.define(), así que _owner(name) siempre
        encuentra el scope correcto (el que acaba de definir el nombre)."""
        owner = self._owner(name)
        if owner is not None:
            owner.owned_alloc.add(name)

    def is_owned_alloc(self, name):
        owner = self._owner(name)
        return owner is not None and name in owner.owned_alloc

    def mark_borrowed(self, name):
        """Registra `name` como un préstamo (alias a un valor que sigue
        viviendo dentro de un Vec<T>/Map<K,V> ajeno) en el scope donde fue
        declarada. Ver el comentario largo junto a `self.borrowed` en
        __init__ para el bug real que esto cierra."""
        owner = self._owner(name)
        if owner is not None:
            owner.borrowed.add(name)

    def is_borrowed(self, name):
        owner = self._owner(name)
        return owner is not None and name in owner.borrowed

    def child(self):
        return TypeEnv(self)


_LIB_NAME_OK = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,63}$')


def _enum_new(e) -> bool:
    return type(e) is EnumNew


class Checker:
    _register_types = False
    def __init__(self):
        self.structs = {}     # nombre -> {campo: TypeAnn}
        self._gpu_views = set()   # los pedazos que recorre un `for x in a` de una gpu fn
        self.tables = {}      # las tablas constantes: nombre -> su tipo, un Array<T, N>
        self.arrays = {}      # de esos, los Array<T, N>: nombre -> (tipo del elemento, largo)
        # Los enums (un tipo propio, 2.7): nombre -> [(variante, [tipos de sus
        # datos])], de EnumDecl.enum_variantes (enum_match.py).
        self.enums = {}
        # Los parámetros de tipo de cada enum (pieza 3): {"Quizas": ["T"]}; [] si no es genérico
        self.enum_type_params = {}
        self._reported_matches = set()
        self._reported_muts = set()   # (nombre, posición del match)
        self.struct_type_params = {}  # nombre -> [str, ...], ej. {"Caja": ["T"]}
        # Nombre -> [str, ...], ej. {"identidad_debil": ["T"]}.
        # El cuerpo de una fn/task
        # genérica no necesita ningún camino especial en _infer porque un
        # TypeAnn("T") ya se comporta como un tipo opaco por construcción
        # (is_numeric()/self.structs.get()/etc. simplemente no lo reconocen,
        # así que 'x + 1' o 'x.campo' sobre un x:T ya se rechazan con los
        # mismos chequeos genéricos que rechazarían cualquier otro tipo
        # incompatible -- no hace falta un caso especial "es T, prohibir
        # operación"). Cada sitio de llamada fija el T concreto
        # (_check_call_args) y el codegen genera una copia por tipo.
        self.fn_type_params = {}
        self.functions = {}   # nombre -> FnDecl
        self.extern_functions = {}  # nombre -> ExternFnDecl
        self.extern_types = {}  # nombre -> ExternTypeDecl (FFI: ownership en la frontera)
        self.errors = []
        # nombres de fn/task con return_type Result<str> cuyo `return Ok(...)`
        # se resolvió como fresco -- ver _resolve_fresh_result_str_fns() y
        # su uso en _is_fresh_try_str().
        self.fresh_result_str_fns = set()
        self._conditional_move = set()  # (id(env), nombre) movidos en una sola rama de un if
        # La segunda pasada por el cuerpo de un loop (ver
        # _check_vuelta_siguiente): None fuera de ella.
        self._loop_pass = None
        # un frame por loop abierto: los envs de afuera del loop y el
        # estado de ellos en cada `break` (ver _check_loop_body)
        self._loops = []
        # Ver el branch de accept_chan() en
        # _infer y su prendido/apagado en _check_stmt/LetStmt.
        self._accept_chan_ok = False
        self._lend_types = None   # adentro de un `lend`: el tipo de cada expresión, por su id (_check_lend)

    def _check_impls(self, program):
        """The methods of an `impl` (Pieza 5, Paso 6c.3) are fns `Tipo.m` whose
        first parameter is `self: Tipo<T>`. The type is a struct or an enum of
        the program (or Option/Result, in the prelude), with as many type
        parameters as the impl says, and it is not named like a module (its
        methods would be named like the module's fns)."""
        modules = {u.name for u in getattr(program, "uses", None) or []}
        self._method_names = {item.method_name for item in program.items
                              if isinstance(item, FnDecl) and getattr(item, "method_of", None)}
        for item in program.items:
            target = getattr(item, "method_of", None)
            if not isinstance(item, FnDecl) or target is None:
                continue
            if target in self.structs:
                want = len(self.struct_type_params.get(target, []))
            elif target in self.enums:
                want = len(self.enum_type_params.get(target, []))
            elif getattr(item, "from_prelude", False) and target in prelude.PRELUDE_ENUMS:
                want = len(prelude.PRELUDE_ENUMS[target].type_params)
            else:
                self._fail(tr(f"'impl {target}': '{target}' is not a struct or an enum of this "
                           f"program (methods go on your own types)",
                    f"'impl {target}': '{target}' no es un struct ni un enum de este "
                           f"programa (los métodos van en tipos propios)"), item)
                continue
            got = len(item.params[0].type_ann.args)
            if got != want:
                self._fail(tr(f"'impl {target}' names {got} type parameter(s), and '{target}' has {want}",
                    f"'impl {target}' nombra {got} parámetro(s) de tipo, y '{target}' tiene {want}"), item)
            if target in modules:
                self._fail(tr(f"'{target}' is also the name of a module: its methods would be named "
                           f"like the fns of the module",
                    f"'{target}' es también el nombre de un módulo: sus métodos se llamarían "
                           f"como las fns del módulo"), item)

    def _consumed_of_instance(self, fname, target, bindings):
        """The parameters that an instance of a generic fn keeps (its T in
        `bindings`), with the same analysis as the other fns
        (resolve_consumed_params). Before, a generic fn kept nothing
        for the checker, and the C, which analyzes each instance, did."""
        params = list(target.type_params)
        key = (fname, tuple(repr(bindings.get(t)) for t in params))
        if key not in self._instance_consumed:
            types = [self._substitute_type_params_list(p.type_ann or T_I32, params, bindings)
                     for p in target.params]
            fns = dict(getattr(self, "_consume_fns", {}))
            fns[fname] = (target, types)
            reasons = {}
            table = resolve_consumed_params(fns, lambda t: self._is_compound(t.name)
                                            or t.name in (OPTION_MARK, RESULT), self.structs,
                                            reasons=reasons, borrowed=self.borrowed_containers)
            self._instance_consumed[key] = table.get(fname, frozenset())
            self.consumed_reasons.setdefault(fname, {}).update(reasons.get(fname, {}))
        return self._instance_consumed[key]

    def _not_plain(self, ty, path, seen=()):
        """El camino (`.pos.x`) de lo primero que impide copiar un valor de tipo `ty` con `.copy()`
        (un Vec, un str, un Map...), con su tipo; None si por dentro solo tiene números, bool,
        Array de eso o structs así."""
        if ty.name in SCALAR_TYPES:
            return None
        if ty.name in self.arrays:
            return self._not_plain(self.arrays[ty.name][0], path + "[i]", seen)
        if ty.name in self.structs and ty.name not in seen:
            fields = self.structs[ty.name]
            params = self.struct_type_params.get(ty.name, [])
            for fname, fty in fields.items():
                if params:
                    fty = self._substitute_type_params(fty, ty.name, ty.args)
                bad = self._not_plain(fty, f"{path}.{fname}", seen + (ty.name,))
                if bad is not None:
                    return bad
            return None
        return path, ty

    def _plain_copy(self, expr, obj_ty):
        """`x.copy()` de un struct (o un Array) que por dentro solo tiene números, bool, Array de eso o
        structs así, sin un método copy propio (ese ya se llamó): el nodo pasa a ser, en su lugar, el
        valor nuevo escrito entero, `T { a: x.a, pos: x.pos.copy() }` (`[x[0], x[1], ...]` en un Array).
        Leer esos campos es leer números, así que vale igual para `v[i].copy()`. Para el intérprete y el
        C es un struct literal de siempre. False si no se puede (y ya dio el error)."""
        if expr.args:
            self._fail(tr("'.copy()' takes no arguments", "'.copy()' no lleva argumentos"), expr)
            return False
        bad = self._not_plain(obj_ty, "")
        if bad is not None:
            where, ty = bad
            what = tr(f"has '{where[1:]}', a {ty!r}", f"tiene '{where[1:]}', un {ty!r}") if where else ""
            self._fail(tr(f"'.copy()' copies a value that inside has only numbers, bool, Arrays of those or "
                          f"structs like that, and {obj_ty!r} {what}: that one has an owner, so the copy is "
                          f"written by hand (or with an impl that has its own copy)",
                          f"'.copy()' copia un valor que por dentro solo tiene números, bool, Arrays de eso o "
                          f"structs así, y {obj_ty!r} {what}: eso tiene dueño, así que la copia se escribe a "
                          f"mano (o con un impl que tenga su copy propio)"), expr)
            return False
        if not Parser._is_place(expr.obj):
            self._fail(tr("'.copy()' copies a value stored in a variable, a field or an element; this one is "
                          "already new: use it as it is",
                          "'.copy()' copia un valor guardado en una variable, un campo o un elemento; este ya es "
                          "nuevo: úsalo tal cual"), expr)
            return False
        place = expr.obj
        position = {k: getattr(expr, k) for k in ("line", "col", "source_file") if hasattr(expr, k)}

        def at(node):
            for k, v in position.items():
                setattr(node, k, v)
            return node

        def copy_of(node, ty):
            if ty.name in SCALAR_TYPES:
                return node
            return at(MethodCall(node, "copy", []))

        if obj_ty.name in self.arrays:
            elem, n = self.arrays[obj_ty.name]
            items = [copy_of(at(IndexExpr(copy.deepcopy(place), at(NumLit(k)))), elem) for k in range(n)]
            fresh = at(ArrayLit(items))
            fresh.table_type = TypeAnn(obj_ty.name)
        else:
            fields = self.structs[obj_ty.name]
            params = self.struct_type_params.get(obj_ty.name, [])
            values = {}
            for fname, fty in fields.items():
                if params:
                    fty = self._substitute_type_params(fty, obj_ty.name, obj_ty.args)
                values[fname] = copy_of(at(FieldAccess(copy.deepcopy(place), fname)), fty)
            fresh = at(StructLit(obj_ty.name, values))
        expr.__dict__.clear()
        expr.__class__ = type(fresh)
        expr.__dict__.update(fresh.__dict__)
        return True

    def _method_call(self, expr, obj_ty):
        """`x.m(a)` with x of a type that has the method m (an `impl`): the node
        becomes, in place, the call `Tipo.m(x, a)`, and from here on it is an
        ordinary call for the checker, the interpreter and the C. None if there
        is no such method (then it is a builtin method, or an error)."""
        name = f"{obj_ty.name}.{expr.method}"
        decl = self.functions.get(name)
        if decl is None or getattr(decl, "method_of", None) != obj_ty.name:
            return None
        obj, args = expr.obj, list(expr.args)
        if not isinstance(obj, (Ident, FieldAccess, IndexExpr)):
            # A receiver that is not a place (a call, a sum...) was already looked
            # at to know its type: as the first argument it is not looked at
            # again (`f(x).is_err()` would move x twice). A place is looked at
            # again: that has no effects, and the rule of the argument marks it.
            obj._receiver_type = obj_ty
        position = {k: getattr(expr, k) for k in ("line", "col", "source_file") if hasattr(expr, k)}
        expr.__dict__.clear()
        expr.__class__ = Call
        Call.__init__(expr, Ident(name), [obj] + args)
        for k, v in position.items():
            setattr(expr, k, v)
            setattr(expr.callee, k, v)
        expr.method_call = True
        return expr

    def check_program(self, program: Program):
        # Dos declaraciones con el mismo nombre.
        # Antes se aceptaban: el intérprete corría la ÚLTIMA y el nativo no
        # compilaba (dos backends, dos significados).
        seen = {}
        for item in program.items:
            if isinstance(item, (FnDecl, ExternFnDecl, StructDecl)):
                kind = "struct" if isinstance(item, StructDecl) else "función"
                prev = seen.get((kind, item.name))
                if prev is not None:
                    line = getattr(prev, "line", None)
                    where = tr(f" (the first one is on line {line})",
                        f" (la primera está en la línea {line})") if line else ""
                    self._fail(tr(f"'{item.name}' is already declared{where}: two {'structs' if kind == 'struct' else 'functions'} "
                               f"cannot have the same name",
                        f"'{item.name}' ya está declarada{where}: dos {'structs' if kind == 'struct' else 'funciones'} "
                               f"no pueden llamarse igual"), item)
                else:
                    seen[(kind, item.name)] = item
        for item in program.items:
            if isinstance(item, StructDecl):
                self.structs[item.name] = dict(item.fields)
                if item.array is not None:
                    self.arrays[item.name] = item.array
                self.struct_type_params[item.name] = list(item.type_params)
            elif isinstance(item, ConstDecl):
                self.tables[item.name] = item.declared_type
            elif isinstance(item, EnumDecl):
                self.enums[item.name] = item.enum_variants
                self.enum_type_params[item.name] = list(item.type_params)
            elif isinstance(item, FnDecl):
                if item.name in BUILTIN_NAMES:
                    ty_name = "task" if item.is_task else "fn"
                    self._fail(
                        tr(f"'{item.name}' is a builtin function: a {ty_name} cannot "
                        f"have that name (choose another one)",
                            f"'{item.name}' es una función builtin: una {ty_name} no puede "
                        f"llamarse así (elige otro nombre)"),
                        item,
                    )
                self.functions[item.name] = item
                self.fn_type_params[item.name] = list(item.type_params)
            elif isinstance(item, ExternFnDecl):
                self.extern_functions[item.name] = item
            elif isinstance(item, ExternTypeDecl):
                self._register_extern_type(item)
        self._check_impls(program)
        # `lend`: qué se presta en cada spawn. Antes de las tablas de quién se queda con qué: lo prestado no
        # se lo queda nadie.
        has_lend = lend.mark(program.items)
        self._check_type_names(program)
        self._check_extern_libs(program)
        self._check_handles_dont_escape(program)
        self._check_structs_buildable(program)

        # Lo que devuelve una fn de pedazos, usado directo (`print(mitad(w))`,
        # `mitad(w).sum()`), se baja a un `let` escondido justo antes de la
        # sentencia (slices.subir_llamadas): así valen las reglas del pedazo
        # guardado. Va antes de todas las tablas, que miran el programa ya bajado.
        struct_names = {it.name for it in program.items if isinstance(it, StructDecl)}
        for _ in range(8):
            table = slices.resolve_returned(program.items)
            carried_table = slices.resolve_carried(program.items, table, struct_names)

            def name_of(call, table=table, carried_table=carried_table):
                if isinstance(call.callee, Ident) and (table.get(call.callee.name) or carried_table.get(call.callee.name)):
                    return call.callee.name
                return None

            if not hasattr(program, "_n_view"):
                program._n_view = [0]
            if not slices.lift_calls(program.items, name_of, program._n_view):
                break

        # Antes de chequear ningún cuerpo (el orden de declaración en el
        # archivo no debería importar -- 'orquestar' puede aparecer ANTES
        # que 'producir_str' en el source): resuelve qué fn/task devuelven
        # siempre un Result<str> fresco. Ver _resolve_fresh_result_str_fns.
        self._resolve_fresh_result_str_fns(program)

        # Qué parámetros struct consume cada fn normal (ver
        # fresh_owned.resolve_consumed_params, la MISMA tabla que usa
        # codegen/). En el llamador, el argumento de un parámetro consumido
        # queda movido -- ver el bloque de Call en _infer.
        fns = {
            item.name: (item, [p.type_ann or T_I32 for p in item.params])
            for item in program.items
            if isinstance(item, FnDecl) and not item.is_task and not item.type_params
        }
        # Qué parámetros Vec/Map recibe prestados cada fn normal
        # (la MISMA tabla que usa codegen/). Los demás se mueven.
        self.borrowed_reasons = {}
        self.borrowed_containers = resolve_borrowed_containers(program.items, BUILTIN_NAMES,
                                                                     reasons=self.borrowed_reasons)
        # Qué parámetros Vec prestados nunca cambian de largo: a esos se les puede
        # pasar un pedazo v[a..b]
        self.fixed_reasons = {}
        self._fixed_tasks = {}   # las task que reciben un pedazo para escribir (lend.py)
        self.fixed_vecs = resolve_fixed_vecs(program.items, self.borrowed_containers,
                                           reasons=self.fixed_reasons, tasks=self._fixed_tasks)
        # De qué parámetros toma un pedazo cada fn (o se los pasa a otra que lo
        # hace): en una llamada, ese Vec no puede llegar además por otro lado que
        # le cambie el largo
        self.deep_views = {}
        self.views = slices.resolve_views(program.items, self.structs, self.struct_type_params,
                                             deep_views=self.deep_views)
        # Qué parámetros no cambian de largo ni sueltan nada de lo que tienen
        # adentro: mientras un pedazo mira un Vec de `c`, `c` solo va a esos
        self.still_reasons = {}
        self.still = slices.resolve_still(program.items, self.structs, self.struct_type_params,
                                               reasons=self.still_reasons)
        # Qué parámetros solo se leen (lend.py): a esos se les puede pasar lo prestado
        if has_lend:
            self._lend_tables = lend.Tables(program.items, self.structs, self.struct_type_params, self.enums,
                                            self.enum_type_params, self.arrays, self._method_names, BUILTIN_NAMES)
            self._read_only, self._read_only_reasons = lend.resolve_read_only(self._lend_tables)
            lending, writing, alias = lend.resolve_lending(self._lend_tables)
            lend.check_calls(self._lend_tables, self._read_only, lending, writing, alias, self._fail)
        self.consumed_reasons = {}
        self._consume_fns = fns
        self._instance_consumed = {}
        # An Option or a Result is an enum (Pieza 5): a parameter of that type that
        # the fn keeps (returns what it carries, stores it...) is consumed, as the
        # C has it (before, the caller could still use it).
        self.consumed_params = resolve_consumed_params(fns, lambda t: self._is_compound(t.name)
                                                       or t.name in (OPTION_MARK, RESULT), self.structs,
                                                       reasons=self.consumed_reasons,
                                                       borrowed=self.borrowed_containers)
        # De qué parámetros devuelve un pedazo cada fn (2.5b): en quien llama,
        # `let p = mitad(w)` es un pedazo de `w`
        problems = []
        self.returned_fns = slices.resolve_returned(program.items, problems)
        self.carried = slices.resolve_carried(program.items, self.returned_fns, struct_names, problems)
        for node, msg in problems:
            self._fail(msg, node)
        for decl, st in slices.tasks_returning_slices(program.items, self.returned_fns, self.carried, struct_names):
            self._fail(tr(f"task {decl.name}() returns a slice, or something that keeps one: when the task ends, the Vec it looks at is "
                          f"let go, and the slice would be pointing at nothing. Return a new Vec, or lend the Vec to the task so it "
                          f"writes there ('lend mut v {{ spawn {decl.name}(v[a..b]) }}')",
                          f"la tarea {decl.name}() devuelve un pedazo, o algo que guarda uno: cuando la tarea termina, el Vec que mira se "
                          f"suelta, y el pedazo quedaría apuntando a nada. Devuelve un Vec nuevo, o préstale el Vec a la tarea para que "
                          f"escriba ahí ('lend mut v {{ spawn {decl.name}(v[a..b]) }}')"), st)
        together = {n: set(f) for n, f in self.returned_fns.items()}
        for n, entries in self.carried.items():
            together.setdefault(n, set()).update((k, suf) for _, k, suf in entries)
        for name, sources in together.items():
            decl = self.functions[name]
            if sources and getattr(decl, "exported", False):
                self._fail(tr(f"'{name}' returns a slice of what it receives, and an 'export fn' hands its own Vec "
                           f"to whoever calls it from outside: build a new Vec and return that",
                    f"'{name}' devuelve un pedazo de lo que recibe, y una 'export fn' entrega un Vec "
                           f"propio a quien la llama desde afuera: arma un Vec nuevo y devuelve ese"), decl)
            for k in sorted({k for k, _ in sources if k is not None}):
                pair = decl.params[k]
                is_cont = getattr(pair.type_ann, "name", None) in (VEC_MARK, MAP_MARK)
                if (is_cont and k not in self.borrowed_containers.get(name, ())) or \
                        (not is_cont and k in self.consumed_params.get(name, ())):
                    self._fail(tr(f"'{name}' returns a slice of '{pair.name}' and also keeps "
                               f"'{pair.name}' (stores it, sends it or moves it): the slice would be looking at "
                               f"something that no longer belongs to the caller",
                        f"'{name}' devuelve un pedazo de '{pair.name}' y además se queda con "
                               f"'{pair.name}' (lo guarda, lo manda o lo mueve): el pedazo quedaría mirando "
                               f"algo que ya no es de quien llamó"), decl)
        # Dónde y por qué se movió cada variable (la última vez), para
        # que el error de usarla después (o en la vuelta siguiente de un
        # loop) señale esa línea y diga el motivo.
        self._moved_where = {}
        self._move_reason = None
        # Lo mismo para un parámetro Option<Struct> cuyo CONTENIDO
        # la fn puede quedarse (la misma tabla que usa codegen/).
        self.consumed_option_params = resolve_consumed_option_params(
            fns, lambda t: is_struct_compound(t, self._compound_names()))
        # qué parámetros struct puede devolver cada fn como el mismo
        # objeto (ver fresh_owned.resolve_returned_params y _move_if_needed).
        self.returned_params = resolve_returned_params(fns, lambda t: self._is_compound(t.name))

        gpu_fn.check_no_cycles(self.functions, self)
        for item in program.items:
            if isinstance(item, FnDecl):
                self._check_fn(item)
            elif isinstance(item, ExternFnDecl):
                self._check_extern_fn(item)
        if not self.errors:
            self._check_place_order(program)

        return self.errors

    def _is_compound(self, name) -> bool:
        """Un struct o un enum del usuario: un valor con dueño que vive en el
        heap, se mueve al guardarlo y se presta al pasarlo a una fn (salvo que
        la fn se quede con él). Lo que depende de los campos sigue siendo solo
        de los structs; un enum no tiene campos (2.7)."""
        return name in self.structs or name in self.enums

    def _compound_names(self):
        return set(self.structs) | set(self.enums)

    def _inner_types(self, name):
        """Los tipos de lo que lleva adentro un struct (sus campos) o un enum
        (los datos de todas sus variantes)."""
        if name in self.enums:
            return [t for _, kinds in self.enums[name] for t in kinds]
        return list(self.structs[name].values())

    def _is_reference(self, ty) -> bool:
        """Un valor que el intérprete comparte entre quien lo tiene
        y quien lo recibe (un struct, un Vec, un Map, un handle), al que una
        fn le puede cambiar lo de adentro sin reemplazarlo."""
        if ty is None:
            return False
        if ty.name in ("Vec", "Map", "Chan", "Task", "File", "Pipe", "Socket", "Listener",
                       GPU_MARK, GPUVEC_MARK):
            return True
        if ty.name in self.structs:
            return True
        if ty.name in ("Option", "Result"):
            return any(self._is_reference(a) for a in ty.args)
        return False

    def _check_place_order(self, program):
        """Un campo que es un struct, un Vec o un Map (`d.s`) y,
        más a la derecha en la misma expresión, una llamada que puede
        reasignar ese campo (`g(d.s, f(d))` con una f que hace `p.s = ...`).

        El intérprete lee `d.s` primero: si f reemplaza el campo, g recibe el
        objeto viejo, que ya no está en `d`; si f solo cambia lo de adentro
        (o no llega a reemplazarlo), g recibe el mismo objeto que sigue en
        `d`. El nativo libera el objeto viejo al reasignar el campo, así que
        no puede hacer las dos cosas: copiarlo antes pierde los cambios del
        segundo caso, y no copiarlo lee memoria liberada en el primero. Es
        un error en los dos backends; con un número o un str no lo es (se lee
        antes, y vale lo mismo en los dos). Qué fn puede reasignar qué campo
        lo dice places.py, el mismo análisis que usa el codegen.

        Lo mismo con la llamada que recibe el campo: `f(c, c.pesos)` con una f
        que hace `p.pesos = ...` por su primer parámetro reemplaza el objeto que
        recibió por el segundo (el intérprete se queda con el viejo, el nativo lo
        libera). Solo importa reasignar el campo o algo que lo contiene:
        agrandarlo o cambiarle lo de adentro lo ven igual los dos. Con un elemento
        (`m[i]`) la regla es otra (Checker._revisar_alias_de_vistas)."""
        known = set(BUILTIN_NAMES) | set(self.extern_functions)
        effect = places.reassignments(program.items, known)
        for item in program.items:
            if not isinstance(item, FnDecl):
                continue
            for n in places._walk(item.body):
                if isinstance(n, Call) and isinstance(n.callee, Ident):
                    self._check_reassigning_call(n, effect, known)
                parts = places.in_order(n)
                for i, h in enumerate(parts):
                    c = places.path_of(h)
                    if c is None or not c[1] or not self._is_reference(getattr(h, "place_type", None)):
                        continue
                    for j in range(i + 1, len(parts)):
                        who = places.can_replace(effect, known, parts[j], h, lambda x: x == c[0])
                        if who is None:
                            continue
                        text = ".".join((c[0],) + c[1])
                        self._fail(
                            tr(f"'{text}' is used before a call to '{who}' that may reassign it, "
                            f"in the same expression: it is unclear whether the value before or after "
                            f"is used. Make the call first, on its own line (let x = ...)",
                                f"'{text}' se usa antes de una llamada a '{who}' que puede reasignarlo, "
                            f"en la misma expresión: no queda claro si se usa el valor de antes o el de "
                            f"después. Haz la llamada antes, en su propia línea (let x = ...)"),
                            h,
                        )
                        break

    def _check_reassigning_call(self, call, effect, known):
        """Un campo struct, Vec o Map pasado a una llamada que, por otro de sus
        argumentos, puede reasignar ese campo (ver _revisar_orden_de_lugares)."""
        fname = call.callee.name
        for h in call.args:
            c = places.path_of(h)
            if c is None or not c[1] or not self._is_reference(getattr(h, "place_type", None)):
                continue
            who = places.call_can_replace(effect, known, fname, call.args, h,
                                                     lambda x, r=c[0]: x == r)
            if who is None:
                continue
            text = ".".join((c[0],) + c[1])
            if who == fname:
                because = tr(f"{fname}() may reassign '{text}' through the other argument",
                    f"{fname}() puede reasignar '{text}' por el otro argumento")
            else:
                because = tr(f"it is not known what {fname}() does with what it receives ({who})",
                    f"no se sabe qué hace {fname}() con lo que recibe ({who})")
            self._fail(
                tr(f"cannot pass '{text}' and, in the same call, what contains it to {fname}(): "
                f"{because}, and what it received as '{text}' would be looking at the old object. "
                f"Do it in two steps",
                    f"no se puede pasar '{text}' y, en la misma llamada, lo que lo contiene a {fname}(): "
                f"{because}, y lo que recibió como '{text}' quedaría mirando el objeto de antes. "
                f"Hazlo en dos pasos"),
                h,
            )
            return

    def _resolve_fresh_result_str_fns(self, program: Program):
        """Contrato único de str (ver codegen._str_return_propio): toda
        fn/task que devuelve `Result<str>` entrega un str propio en su `Ok`,
        así que `let x = f()?` siempre deja a `x` dueña."""
        self.fresh_result_str_fns = {
            item.name for item in program.items
            if isinstance(item, FnDecl) and not item.type_params
            and item.return_type is not None and item.return_type.name == "Result"
            and item.return_type.args and item.return_type.args[0] == T_STR
        }

    def _is_str_owned_call(self, expr, ty) -> bool:
        """Contrato único de str: el `str` que devuelve una fn/task de
        usuario (también una instancia genérica con T=str), una extern fn o
        `.join()` sobre una Task<str> es siempre propio de quien llama -- el
        mismo criterio que usa codegen para hacerlo dueño. Así el checker
        no deja usar el valor después de moverlo a un spawn/send/push."""
        if ty != T_STR:
            return False
        if isinstance(expr, Call) and isinstance(expr.callee, Ident):
            n = expr.callee.name
            return n in self.functions or n in self.extern_functions or n in ("chr", "to_str")
        # el str que devuelve vec.replace() salió del Vec: es propio
        return isinstance(expr, MethodCall) and expr.method in ("join", "replace")

    def _no_shadow_builtin(self, name, ty, node):
        """Una variable o parámetro de tipo fn no puede
        llamarse como un builtin. El checker resolvía `len(x)` a la variable
        y los dos backends al builtin: el programa compilaba y hacía otra
        cosa. Una variable común con ese nombre no se puede llamar, así que
        no es ambigua y sigue permitida."""
        if ty is not None and ty.name == FN_MARK and name in BUILTIN_NAMES:
            self._fail(
                tr(f"'{name}' is a builtin function: a variable of type fn cannot "
                f"have that name (choose another one)",
                    f"'{name}' es una función builtin: una variable de tipo fn no "
                f"puede llamarse así (elige otro nombre)"),
                node,
            )

    # Los nombres de tipo que existen sin declararlos.
    LANGUAGE_TYPES = types_.PRIMITIVE_NAMES | {
        RESULT, OPTION_MARK, TASK_MARK, CHAN_MARK, VEC_MARK, MAP_MARK, PIPE_MARK,
        FILE_MARK, SOCKET_MARK, LISTENER_MARK, FN_MARK, COMP_MARK, GPU_MARK, GPUVEC_MARK}

    def _check_type_names(self, program):
        """Cada nombre usado como tipo tiene que existir: uno del lenguaje, un
        struct o enum, un `extern type`, o un parámetro de tipo de la fn o
        struct donde aparece. Antes un tipo mal escrito (`Vec<Pnto>`,
        `Option<Optoin<i32>>`) pasaba el check: el intérprete lo corría como
        un tipo opaco y el backend de C recién fallaba al generar el código.
        Lo encontró scripts/fuzz_robustness.py."""
        known = self.LANGUAGE_TYPES | set(self.structs) | set(self.enums) | set(self.extern_types)
        for item in program.items:
            scope = known | set(getattr(item, "type_params", None) or ())
            warned = set()
            self._find_types(item, scope, item, warned, set())

    def _find_types(self, obj, known, node, warned, seen):
        if isinstance(obj, TypeAnn):
            self._check_type(obj, known, node, warned)
            return
        if isinstance(obj, (str, int, float, bool)) or obj is None or id(obj) in seen:
            return
        seen.add(id(obj))
        if isinstance(obj, (list, tuple, set)):
            for x in obj:
                self._find_types(x, known, node, warned, seen)
        elif isinstance(obj, dict):
            for x in obj.values():
                self._find_types(x, known, node, warned, seen)
        elif isinstance(obj, Node):
            if getattr(obj, "line", None) is not None:
                node = obj
            # una fn genérica anidada (un valor función) suma sus parámetros
            extra = getattr(obj, "type_params", None)
            if extra and obj is not node:
                known = known | set(extra)
            for k, x in vars(obj).items():
                if k == "payload_type":
                    # el tipo declarado del dato de una variante (enum_match):
                    # en un enum genérico menciona sus T, que no son de esta fn
                    continue
                self._find_types(x, known, node, warned, seen)

    def _check_type(self, ty, known, node, warned):
        args = list(ty.args)
        if ty.name == TASK_MARK and len(args) >= 2 and not args[1].args \
                and args[1].name in self.functions:
            args = args[:1]          # Task<T, nombre_de_la_task>: el 2º es una task
        if isinstance(ty.name, str) and ty.name not in known and ty.name not in warned:
            warned.add(ty.name)
            import difflib
            similar = difflib.get_close_matches(
                ty.name, sorted(n for n in known if n != FN_MARK), n=1, cutoff=0.6)
            hint = tr(f": did you mean '{similar[0]}'?",
                f": ¿quisiste decir '{similar[0]}'?") if similar else (
                tr(": declare a struct or enum with that name, or use a language type "
                "(i32, i64, f64, bool, str, Vec, Map, Option, Result, Chan...)",
                    ": declara un struct o enum con ese nombre, o usa un tipo del lenguaje "
                "(i32, i64, f64, bool, str, Vec, Map, Option, Result, Chan...)"))
            self._fail(tr(f"unknown type: '{ty.name}'{hint}",
                f"tipo desconocido: '{ty.name}'{hint}"), node)
        params = self.enum_type_params.get(ty.name)
        if params is not None and len(args) != len(params) and ty.name in known:
            key = ("aridad", ty.name, len(args))
            if key not in warned:
                warned.add(key)
                want = f"{ty.name}<{', '.join(params)}>" if params else ty.name
                self._fail(tr(f"the enum '{ty.name}' takes {len(params)} type argument(s) "
                              f"and here it has {len(args)}: it is written like `{want}`",
                              f"el enum '{ty.name}' lleva {len(params)} tipo(s) entre < > "
                              f"y acá tiene {len(args)}: se escribe como `{want}`"), node)
        for a in args:
            self._check_type(a, known, node, warned)
        in_wrapper = ty.name in (OPTION_MARK, RESULT)   # el que lleva un Shared o un GpuVec cuenta su referencia
        if not in_wrapper and any(a.name == COMP_MARK for a in args) and COMP_MARK not in warned:
            warned.add(COMP_MARK)
            self._fail_comp_inside(ty.name, node)
        if ty.name == GPUVEC_MARK and (len(args) != 1 or args[0] not in GPUVEC_ELEMS):
            key = ("gpuvec", id(ty))
            if key not in warned:
                warned.add(key)
                self._fail(tr("a GpuVec says what it holds: GpuVec<f32>, GpuVec<u32> or GpuVec<i32>",
                              "un GpuVec dice qué guarda: GpuVec<f32>, GpuVec<u32> o GpuVec<i32>"), node)
        if not in_wrapper and any(a.name == GPUVEC_MARK for a in args) and GPUVEC_MARK not in warned:
            warned.add(GPUVEC_MARK)
            self._fail(tr(f"a GpuVec cannot go inside {ty.name}<...> (yet): keep it in a variable, "
                          f"a parameter, a struct field, an Option or a Result",
                          f"un GpuVec no puede ir adentro de {ty.name}<...> (todavía): guárdalo en una "
                          f"variable, un parámetro, un campo de struct, un Option o un Result"), node)

    def _check_structs_buildable(self, program):
        """Un struct o un enum que nunca se puede construir es un error (2.7):
        `struct Nodo { sig: Nodo }` pide un Nodo para armar un Nodo, sin fin, y
        lo mismo `A { b: B }` con `B { a: A }`, o `enum E { A(E) }`, sin
        variante que termine. Option, Vec, Map y Result siempre se pueden armar
        (None, vacío, Err), así que un campo así corta la cadena: `sig:
        Option<Nodo>` sí se puede. Se calcula como un punto fijo: al principio
        nada se puede construir; un struct pasa a poder cuando todo lo que pide
        sin envoltorio ya puede, y un enum (paso 2c) cuando alguna de sus
        variantes puede (`Num(i32)` termina un `Suma(Expr, Expr)`)."""
        decls = {it.name: it for it in program.items
                 if isinstance(it, StructDecl) and not it.type_params}
        enum_decls = {it.name: it for it in program.items if isinstance(it, EnumDecl)}
        known = set(decls) | set(enum_decls)

        def bare(ty):
            # `Arbol<T>` adentro de su propio enum pide otro Arbol igual (pieza 3):
            # los argumentos de un enum genérico no lo envuelven
            return ty.name in known and (not ty.args or ty.name in enum_decls)

        asks = {}
        for name, it in decls.items():
            asks[name] = [(field_c, ty.name) for field_c, ty in it.fields if bare(ty)]
        # un enum: por variante, lo que pide cada dato sin envoltorio
        variant_asks = {}
        for name, it in enum_decls.items():
            variant_asks[name] = [(v, [ty.name for ty in kinds if bare(ty)])
                                  for v, kinds in it.enum_variants]
        can = set()
        change = True
        while change:
            change = False
            for name, items in asks.items():
                if name not in can and all(t in can for _, t in items):
                    can.add(name)
                    change = True
            for name, variants in variant_asks.items():
                if name not in can and any(all(t in can for t in ts) for _, ts in variants):
                    can.add(name)
                    change = True

        def reaches(start, target):
            seen, stack = set(), [start]
            while stack:
                t = stack.pop()
                if t in seen:
                    continue
                seen.add(t)
                stack.extend(x for _, x in asks.get(t, []))
                for _, ts in variant_asks.get(t, []):
                    stack.extend(ts)
            return target in seen

        for name, it in enum_decls.items():
            if name in can:
                continue
            if not it.enum_variants:
                continue  # un enum sin variantes: otro error, en enum_match
            in_cycle = any(reaches(t, name) for _, ts in variant_asks[name] for t in ts)
            if in_cycle:
                self._fail(
                    tr(f"the enum '{name}' can never be built: every variant carries "
                       f"data that ends up asking for another {name}, without end. Add a "
                       f"variant that ends the chain (like `Leaf(i32)` or `Nothing`), or wrap "
                       f"the data in Option<...> or Vec<...>",
                       f"el enum '{name}' nunca se puede construir: cada variante lleva "
                       f"un dato que termina pidiendo otro {name}, sin fin. Agrega una "
                       f"variante que corte la cadena (como `Hoja(i32)` o `Nada`), o envuelve "
                       f"el dato en Option<...> o Vec<...>"), it)
            else:
                other = next(t for _, ts in variant_asks[name] for t in ts if t not in can)
                self._fail(
                    tr(f"the enum '{name}' can never be built: each of its variants carries "
                       f"something that can never be built (like '{other}'; fixing it "
                       f"fixes this one)",
                       f"el enum '{name}' nunca se puede construir: cada una de sus variantes "
                       f"lleva algo que nunca se puede construir (como '{other}'; "
                       f"arreglándolo se arregla este)"), it)

        for name, it in decls.items():
            if name in can:
                continue
            field_c, other = next((c, t) for c, t in asks[name] if t not in can)
            # ¿armar `otro` vuelve a pedir `nombre`? (un ciclo, no solo depender de
            # algo que no se puede construir)
            if other == name:
                reason = tr(f"its field '{field_c}' is another {name}, which in turn asks for another one, without end",
                    f"su campo '{field_c}' es otro {name}, que a su vez pide otro, sin fin")
            elif reaches(other, name) and other not in enum_decls:
                reason = (tr(f"its field '{field_c}' is a {other}, and building a {other} ends up "
                          f"asking for a {name} again",
                    f"su campo '{field_c}' es un {other}, y armar un {other} termina "
                          f"pidiendo un {name} de nuevo"))
            else:
                self._fail(
                    tr(f"the struct '{name}' can never be built: its field '{field_c}' "
                    f"is a {other}, which can never be built (fixing '{other}' "
                    f"fixes this one)",
                        f"el struct '{name}' nunca se puede construir: su campo '{field_c}' "
                    f"es un {other}, que nunca se puede construir (arreglando '{other}' "
                    f"se arregla este)"), it)
                continue
            self._fail(
                tr(f"the struct '{name}' can never be built: {reason}. Wrap the "
                f"field in Option<{other}> (there may be none) or in Vec<{other}> "
                f"(there may be zero)",
                    f"el struct '{name}' nunca se puede construir: {reason}. Envuelve el "
                f"campo en Option<{other}> (puede no haber uno) o en Vec<{other}> "
                f"(puede haber ninguno)"), it)

    # Los métodos de la Gpu: (parámetros, lo que devuelve). Con
    # el elemento f32; los que mueven datos (zeros, upload, upload_into, download,
    # download_into) valen para cualquier GpuVec<T> (gpu_method_sig cambia el f32 por T). Lo
    # que mueve datos o espera puede fallar por algo de afuera (la tarjeta, su memoria): da un
    # Result, como un File. upload_into y download_into dan cuántos números movieron; wait, 0.
    _GPU_METHODS = {
        "device_name": ([], T_STR),
        "on_gpu": ([], T_BOOL),
        "zeros": ([T_I32], TypeAnn(RESULT, [TypeAnn(GPUVEC_MARK, [T_F32])])),
        "upload": ([TypeAnn(VEC_MARK, [T_F32])], TypeAnn(RESULT, [TypeAnn(GPUVEC_MARK, [T_F32])])),
        "upload_into": ([TypeAnn(GPUVEC_MARK, [T_F32]), TypeAnn(VEC_MARK, [T_F32])], TypeAnn(RESULT, [T_I32])),
        "download": ([TypeAnn(GPUVEC_MARK, [T_F32])], TypeAnn(RESULT, [TypeAnn(VEC_MARK, [T_F32])])),
        "download_into": ([TypeAnn(GPUVEC_MARK, [T_F32]), TypeAnn(VEC_MARK, [T_F32])], TypeAnn(RESULT, [T_I32])),
        "wait": ([], TypeAnn(RESULT, [T_I32])),
        "close": ([], T_VOID),
        "accumulate_product": ([TypeAnn(GPUVEC_MARK, [T_F32])] * 3 + [T_I32] * 3, T_VOID),
        "accumulate_product_strided": ([TypeAnn(GPUVEC_MARK, [T_F32])] * 3 + [TypeAnn(VEC_MARK, [T_I32])], T_VOID),
    }
    _GPU_MOVE_METHODS = ("zeros", "upload", "upload_into", "download", "download_into")

    @classmethod
    def gpu_method_sig(cls, method, elem=None):
        """(parámetros, retorno) de g.metodo con los GpuVec y los Vec de elemento `elem` (para
        los que mueven datos; los demás son de f32)."""
        params, ret = cls._GPU_METHODS[method]
        if elem is None or method not in cls._GPU_MOVE_METHODS:
            return params, ret
        def put(t):
            if t.name == RESULT:
                return TypeAnn(RESULT, [put(t.args[0])])
            return TypeAnn(t.name, [elem]) if t.name in (GPUVEC_MARK, VEC_MARK) else t
        return [put(t) for t in params], put(ret)

    @staticmethod
    def _gpuvec_in(ty):
        """El GpuVec<T> de una anotación: ella misma o lo que lleva el Result (`let x:
        Result<GpuVec<u32>> = g.zeros(n)`); None si no hay."""
        if ty is not None and ty.name == RESULT and ty.args:
            ty = ty.args[0]
        return ty if ty is not None and ty.name == GPUVEC_MARK and ty.args else None

    def _check_gpu_method(self, expr, arg_types, expected_ty=None):
        """g.metodo(...) de una Gpu: la cantidad y el tipo de cada argumento. Marca la llamada
        (gpu_call, y gpu_elem: el elemento de los GpuVec que mueve) para el intérprete y el
        codegen."""
        expr.gpu_call = True
        if expr.method not in self._GPU_METHODS:
            self._fail(tr(f"Gpu has no method '.{expr.method}()'",
                          f"Gpu no tiene método '.{expr.method}()'"), expr)
            return T_I32
        elem = T_F32
        if expr.method in self._GPU_MOVE_METHODS:
            # el elemento sale del primer GpuVec o Vec de los argumentos; en zeros, de donde va
            src = None
            if expr.method == "zeros":
                src = self._gpuvec_in(expected_ty)
                if src is None:
                    self._fail(tr("gpu.zeros: write which GpuVec it makes, as in "
                                  "`let x: GpuVec<f32> = g.zeros(n)?`",
                                  "gpu.zeros: escribe qué GpuVec arma, como en "
                                  "`let x: GpuVec<f32> = g.zeros(n)?`"), expr)
                    return self._GPU_METHODS["zeros"][1]
            elif arg_types and arg_types[0] is not None and arg_types[0].name in (GPUVEC_MARK, VEC_MARK) \
                    and arg_types[0].args:
                src = arg_types[0]
            if src is not None:
                elem = src.args[0]
            if elem not in GPUVEC_ELEMS:
                self._fail(tr(f"gpu.{expr.method}: a GpuVec holds f32, u32 or i32, not {elem!r}",
                              f"gpu.{expr.method}: un GpuVec guarda f32, u32 o i32, no {elem!r}"), expr)
                elem = T_F32
        expr.gpu_elem = elem.name
        params, ret = self.gpu_method_sig(expr.method, elem)
        if len(arg_types) != len(params):
            self._fail(tr(f"gpu.{expr.method} expects {len(params)} argument(s), got {len(arg_types)}",
                          f"gpu.{expr.method} espera {len(params)} argumento(s), se dio {len(arg_types)}"), expr)
            return ret
        for k, (want, got) in enumerate(zip(params, arg_types)):
            if not self._is_compatible(want, got):
                self._fail(tr(f"gpu.{expr.method}: argument {k + 1} must be {want!r}, got {got!r}"
                              f"{self._hint(want, got)}",
                              f"gpu.{expr.method}: el argumento {k + 1} tiene que ser {want!r}, se dio {got!r}"
                              f"{self._hint(want, got)}"),
                           expr.args[k])
        return ret

    def _infer_gpu_move_args(self, expr, env, fn, ret_ty, expected_ty):
        """Los argumentos de zeros/upload/upload_into/download/download_into, en orden. Un
        literal toma el elemento de donde va: el GpuVec que se toca (upload_into(x, [...])) o el
        que se arma (`let x: GpuVec<u32> = g.upload([...])?`); sin eso, una lista de enteros es
        de i32 (como siempre) y una de decimales, de f32 (el decimal que guarda un GpuVec)."""
        made = self._gpuvec_in(expected_ty)
        elem = made.args[0] if made is not None else None
        out = []
        for a in expr.args:
            want = None
            if expr.method == "zeros":
                want = T_I32
            elif elem is not None:
                want = TypeAnn(GPUVEC_MARK if not out and expr.method != "upload" else VEC_MARK, [elem])
            elif isinstance(a, ArrayLit) and any(_is_number(e) and isinstance(e.value, float)
                                                 or isinstance(e, UnaryOp) and _is_number(e.expr)
                                                 and isinstance(e.expr.value, float) for e in a.elems):
                want = TypeAnn(VEC_MARK, [T_F32])
            t = self._infer(a, env, fn, ret_ty, expected_ty=want)
            out.append(t)
            if elem is None and t is not None and t.name in (GPUVEC_MARK, VEC_MARK) and t.args:
                elem = t.args[0]
        return out

    def _fail_comp_inside(self, where, node):
        """Un Shared va en una variable, un parámetro, un campo de struct, un Option, un
        Result o lo que devuelve una fn: todavía no en un Vec, un Map, un Chan o una Task."""
        self._fail(
            tr(f"a Shared cannot go inside {where}<...> (yet): keep it "
            f"in a variable, a parameter, a struct field, an Option or a Result",
                f"un Shared no puede ir adentro de {where}<...> (todavía): guárdalo "
            f"en una variable, un parámetro, un campo de struct, un Option o un Result"), node)

    def _fail(self, msg, node=None):
        """Registra un error de tipo. `node` es el nodo AST más específico
        disponible en el sitio de la falla (todo nodo pasa
        por `.at()` en el parser y trae `.line`/`.col`, 1-based). Si `node`
        es None o nunca pasó por `.at()` (line/col en None), el error queda
        sin ubicación, igual que antes -- `cli.py`/`_source_context` ya
        saben caer de vuelta al mensaje plano en ese caso."""
        # un nombre anterior (en español, quitado en SCAR 0.6.0): el error dice el nuevo
        msg += old_names.hint(msg)
        self.errors.append(
            TypeError_(msg, getattr(node, "line", None), getattr(node, "col", None),
                       getattr(node, "source_file", None))
        )

    def _register_extern_type(self, decl: ExternTypeDecl):
        """FFI, ownership en la frontera: registra un
        tipo opaco respaldado por void*. Choque de nombres con structs/
        primitivos/otro extern type se rechaza acá mismo -- un 'ZStream'
        que colisionara con un struct de usuario dejaría ambiguo qué regla
        de ownership aplica (¿la de struct, con deepcopy/free recursivo, o
        la de FFI, sin ninguna de las dos?), así que no se permite."""
        if decl.name in self.extern_types:
            self._fail(tr(f"extern type '{decl.name}' is already declared",
                          f"extern type '{decl.name}' ya fue declarado"), decl)
            return
        if self._is_compound(decl.name):
            kind = "enum" if decl.name in self.enums else "struct"
            self._fail(
                tr(f"extern type '{decl.name}' clashes with a '{kind}' of the same name",
                    f"extern type '{decl.name}' choca con un '{kind}' del mismo nombre"),
                decl,
            )
            return
        _RESERVED = (set(SCALAR_TYPES_STR) | {"void", "Option", "Result"}
                     | {TASK_MARK, CHAN_MARK, VEC_MARK, MAP_MARK, PIPE_MARK,
                        FILE_MARK, SOCKET_MARK, LISTENER_MARK, COMP_MARK, GPU_MARK, GPUVEC_MARK})
        if decl.name in _RESERVED:
            self._fail(
                tr(f"extern type '{decl.name}' clashes with a SCAR built-in type",
                    f"extern type '{decl.name}' choca con un tipo integrado de SCAR"),
                decl,
            )
            return
        self.extern_types[decl.name] = decl

    def _pipe_ok(self, ty):
        """Tipos que el pipe del worker aislado sabe llevar (misma regla que
        Codegen._pipe_type_ok y ffi_worker.library_pipe_eligible)."""
        if ty is None:
            return False
        if ty.name in SCALAR_TYPES_STR:
            return True
        if ty.name == VEC_MARK and ty.args and ty.args[0].name in SCALAR_TYPES:
            return True  # viaja por el pipe (y vuelve)
        return ty.name in self.extern_types and not ty.args

    def _check_extern_libs(self, program):
        """el modo de cada librería se declara, no se deduce. Por
        defecto las extern fn de una librería corren en un proceso worker
        aislado; con `extern lib "x" in_process` corren dentro del proceso.
        Antes, una librería pasaba a correr en el proceso sin aviso apenas
        UNA de sus funciones recibía un callback o un struct por valor (el
        pipe no los lleva): agregar una función le cambiaba el aislamiento
        a todas las demás."""
        self.in_process = {}
        used = {}
        # El nombre va al comando del
        # compilador (-l<nombre>) y al código C del worker FFI. Solo se acepta
        # un nombre de librería simple (letras, dígitos, _ . + -, sin espacios,
        # comillas, barras ni un '-' al principio): así no se puede colar C ni
        # flags del compilador.
        for item in program.items:
            lib = getattr(item, "library", None) if isinstance(item, (ExternLibDecl, ExternFnDecl)) else None
            if lib is not None and not _LIB_NAME_OK.match(lib):
                self._fail(tr(f"invalid library name \"{lib}\": only letters, digits and _ . + - "
                           f"(no spaces, quotes, slashes or a leading '-'), for example from \"m\"",
                    f"nombre de librería inválido \"{lib}\": solo letras, dígitos y _ . + - "
                           f"(sin espacios, comillas, barras ni un '-' al principio), por ejemplo from \"m\""), item)
                item.library = "_invalid_"
        for item in program.items:
            if isinstance(item, ExternLibDecl):
                if item.library in self.in_process:
                    self._fail(tr(f"the library \"{item.library}\" is already declared with 'extern lib'",
                        f"la librería \"{item.library}\" ya está declarada con 'extern lib'"), item)
                self.in_process[item.library] = item
            elif isinstance(item, ExternFnDecl) and item.library is not None:
                used.setdefault(item.library, []).append(item)
        for lib, decl in self.in_process.items():
            if lib not in used:
                self._fail(
                    tr(f"'extern lib \"{lib}\" in_process': no extern fn uses "
                       f"from \"{lib}\"",
                       f"'extern lib \"{lib}\" in_process': ninguna extern fn usa "
                       f"from \"{lib}\""), decl)
        for lib, decls in used.items():
            if lib in self.in_process:
                continue
            for d in decls:
                reason = None
                for p in d.params:
                    if p.type_ann is not None and p.type_ann.name == VEC_MARK:
                        continue  # un Vec que no cruza lo dice _check_extern_fn
                    if p.type_ann is not None and not self._pipe_ok(p.type_ann):
                        if p.type_ann.name == FN_MARK:
                            reason = tr(f"it receives a callback ('{p.name}')",
                                f"recibe un callback ('{p.name}')")
                        else:
                            reason = tr(f"it receives {p.type_ann!r} by value ('{p.name}')",
                                f"recibe {p.type_ann!r} por valor ('{p.name}')")
                        break
                ret = d.return_type
                inner = ret.args[0] if ret is not None and ret.name == "Result" and ret.args else ret
                if reason is None and inner is not None and inner.name != "void" and not self._pipe_ok(inner):
                    reason = f"devuelve {ret!r}"
                if reason is not None:
                    self._fail(
                        tr(f"extern '{d.name}' {reason}, and that cannot cross into the isolated "
                        f"process where libraries run by default -- declare it "
                        f"so it runs inside the process: extern lib \"{lib}\" in_process",
                            f"extern '{d.name}' {reason}, y eso no puede cruzar al proceso "
                        f"aislado donde corren por defecto las librerías -- declárala "
                        f"para que corra dentro del proceso: extern lib \"{lib}\" in_process"),
                        d)
                    break

    def _crosses_ffi(self, ty):
        """types_.ffi_tipo_ok con los structs del programa; un struct genérico o
        un enum no cruza."""
        excluded = {n for n in self.structs if self.struct_type_params.get(n) or n in self.arrays}
        return types_.ffi_type_ok(ty, self.structs, self.extern_types, excluded)

    def _check_extern_fn(self, decl: ExternFnDecl):
        # Sin cuerpo que recorrer -- solo se valida la firma en sí.
        if decl.abi != "C":
            self._fail(
                tr(f"extern '{decl.name}': ABI {decl.abi!r} not supported, "
                "only \"C\" for now",
                    f"extern '{decl.name}': ABI {decl.abi!r} no soportada, "
                "solo \"C\" por ahora"),
                decl,
            )
        if decl.name in self.functions:
            self._fail(
                tr(f"extern '{decl.name}' clashes with an 'fn' function of the same name",
                    f"extern '{decl.name}' choca con una función 'fn' del mismo nombre"),
                decl,
            )
        if decl.name in BUILTIN_NAMES:
            self._fail(
                tr(f"extern '{decl.name}' clashes with a builtin function of the same name",
                    f"extern '{decl.name}' choca con una función builtin del mismo nombre"),
                decl,
            )
        for p in decl.params:
            # Un callback que C invoca no puede devolver str. C no
            # tiene cómo liberar un str de SCAR, así que el valor quedaría
            # sin dueño (el nativo lo perdía). Se rechaza acá, igual en los
            # dos backends, con un mensaje que dice qué hacer.
            if (p.type_ann is not None and p.type_ann.name == FN_MARK
                    and p.type_ann.args and p.type_ann.args[-1].name == "str"):
                self._fail(
                    tr(f"extern '{decl.name}': the callback '{p.name}' returns str, "
                    f"and C has no way to free a SCAR str (it would have no "
                    f"owner) -- return a scalar value, or write into a "
                    f"C buffer with another extern fn",
                        f"extern '{decl.name}': el callback '{p.name}' devuelve str, "
                    f"y C no tiene cómo liberar un str de SCAR (quedaría sin "
                    f"dueño) -- devuelve un valor escalar, o escribe en un "
                    f"buffer de C con otra extern fn"),
                    p,
                )
            if p.type_ann is not None and p.type_ann.name == VEC_MARK:
                # Un Vec de escalares pasa a
                # C como puntero + largo (int64_t), prestado durante la
                # llamada; lo que C cambie en los elementos vuelve al Vec.
                elem = p.type_ann.args[0] if p.type_ann.args else T_I32
                if elem.name not in SCALAR_TYPES or elem.args:
                    self._fail(
                        tr(f"extern '{decl.name}': the parameter '{p.name}' is {p.type_ann!r}; "
                        f"only a Vec of {_or_list(SCALAR_TYPES)} crosses to C (as pointer + length)",
                            f"extern '{decl.name}': el parámetro '{p.name}' es {p.type_ann!r}; "
                        f"a C solo cruza un Vec de {_or_list(SCALAR_TYPES)} (como puntero + largo)"),
                        p,
                    )
                elif p.consumes:
                    self._fail(
                        tr(f"extern '{decl.name}': 'own' does not go on a Vec: C borrows it "
                        f"during the call and does not keep it",
                            f"extern '{decl.name}': 'own' no va en un Vec: C lo recibe prestado "
                        f"durante la llamada y no se lo queda"),
                        p,
                    )
                continue
            if p.type_ann is None or not self._crosses_ffi(p.type_ann):
                self._fail(
                    tr(f"extern '{decl.name}': the parameter '{p.name}' has type "
                    f"{p.type_ann!r}, not supported at the FFI boundary "
                    f"(supported: {sorted(FFI_SUPPORTED_TYPES)}, or a type "
                    f"declared with 'extern type')",
                        f"extern '{decl.name}': el parámetro '{p.name}' tiene tipo "
                    f"{p.type_ann!r}, no soportado en la frontera FFI "
                    f"(soportados: {sorted(FFI_SUPPORTED_TYPES)}, o un tipo "
                    f"declarado con 'extern type')"),
                    p,
                )
            # 'own' solo tiene sentido sobre un handle opaco:
            # 'own i32' no significa nada (i32 es Copy, nunca se mueve), y
            # permitirlo sin más generaría una expectativa de ownership que
            # _move_if_needed nunca cumpliría para un tipo Copy.
            if p.consumes and p.type_ann is not None and p.type_ann.name not in self.extern_types:
                self._fail(
                    tr(f"extern '{decl.name}': 'own' on the parameter '{p.name}' "
                    f"is not valid on {p.type_ann!r} -- 'own' only applies "
                    f"to a type declared with 'extern type'",
                        f"extern '{decl.name}': 'own' en el parámetro '{p.name}' "
                    f"no es válido sobre {p.type_ann!r} -- 'own' solo aplica "
                    f"a un tipo declarado con 'extern type'"),
                    p,
                )
        ret = decl.return_type
        if ret is not None and ret.name != "void":
            if ret.name == "Result":
                # NULL de C -> Err(...). Acá solo se exige que T sea
                # FFI-válido en general (mismo criterio que un parámetro o
                # un retorno simple, vía _cruza_ffi) -- si T además tiene
                # una representación con NULL (lo único que el backend de
                # C puede convertir en Err automáticamente) es un chequeo
                # más estricto que hace codegen/ con su propio criterio,
                # igual que ya pasa con el resto de la validación FFI.
                inner = ret.args[0] if ret.args else None
                if inner is None or not self._crosses_ffi(inner):
                    self._fail(
                        tr(f"extern '{decl.name}': the return type "
                        f"Result<T> needs a T supported at the "
                        f"FFI boundary (supported: "
                        f"{sorted(FFI_SUPPORTED_TYPES)}, or a type "
                        f"declared with 'extern type'), got {inner!r}",
                            f"extern '{decl.name}': el tipo de retorno "
                        f"Result<T> necesita un T soportado en la "
                        f"frontera FFI (soportados: "
                        f"{sorted(FFI_SUPPORTED_TYPES)}, o un tipo "
                        f"declarado con 'extern type'), se dio {inner!r}"),
                        decl,
                    )
            elif not self._crosses_ffi(ret):
                self._fail(
                    tr(f"extern '{decl.name}': the return type {ret!r} "
                    f"is not supported at the FFI boundary (supported: "
                    f"{sorted(FFI_SUPPORTED_TYPES)}, a type declared with "
                    f"'extern type', Result<T> of one of those types, or "
                    f"empty for 'void')",
                        f"extern '{decl.name}': el tipo de retorno {ret!r} "
                    f"no soportado en la frontera FFI (soportados: "
                    f"{sorted(FFI_SUPPORTED_TYPES)}, un tipo declarado con "
                    f"'extern type', Result<T> de uno de esos tipos, o "
                    f"vacío para 'void')"),
                    decl,
                )

    def _contains_task(self, ty, seen=None):
        """si `ty` lleva adentro el handle de una tarea (Task<T, t>),
        a cualquier profundidad: Option/Result/Vec/Map/Chan y campos de struct."""
        if not isinstance(ty, TypeAnn):
            return False
        if ty.name == TASK_MARK:
            return True
        seen = set() if seen is None else seen
        if self._is_compound(ty.name) and ty.name not in seen:
            seen.add(ty.name)
            if any(self._contains_task(f, seen) for f in self._inner_types(ty.name)):
                return True
        return any(self._contains_task(a, seen) for a in ty.args)

    def _chan_with_task(self, ty, seen=None):
        """Un Chan cuyo elemento lleva un handle de tarea, a cualquier profundidad."""
        if not isinstance(ty, TypeAnn) or ty.name == TASK_MARK:
            return False
        seen = set() if seen is None else seen
        if ty.name == CHAN_MARK and ty.args and self._contains_task(ty.args[0]):
            return True
        if self._is_compound(ty.name) and ty.name not in seen:
            seen.add(ty.name)
            if any(self._chan_with_task(f, seen) for f in self._inner_types(ty.name)):
                return True
        return any(self._chan_with_task(a, seen) for a in ty.args)

    def _check_handles_dont_escape(self, program: Program):
        """una tarea lanzada es de la región de quien la lanzó, que la
        espera o la cancela al terminar (concurrencia estructurada). Su handle no
        puede salir de esa región: ni devuelto por una task (su región ya terminó
        cuando alguien lo recibe) ni por un canal (puede llegar a otra región).
        Sí puede ir en Option/Vec/Map/structs locales y pasarse a fns o a tareas
        hijas, que terminan antes que la región dueña."""
        reason = (tr("the spawned task belongs to the region that spawned it, which waits for it or "
                  "cancels it when it ends",
            "la tarea lanzada es de la región que la lanzó, que la espera o "
                  "la cancela al terminar"))
        for item in program.items:
            if isinstance(item, StructDecl):
                for field_c, fty in item.fields:
                    if self._chan_with_task(fty):
                        self._fail(tr(f"field '{item.name}.{field_c}': a channel cannot carry the "
                                   f"handle of a task ({fty!r}): {reason}",
                            f"campo '{item.name}.{field_c}': un canal no puede llevar el "
                                   f"handle de una tarea ({fty!r}): {reason}"), item)
            elif isinstance(item, FnDecl):
                if item.is_task and self._contains_task(item.return_type):
                    self._fail(tr(f"'task {item.name}' cannot return the handle of a task "
                               f"({item.return_type!r}): {reason}, so by the time someone "
                               f"received it that region would already have finished",
                        f"'task {item.name}' no puede devolver el handle de una tarea "
                               f"({item.return_type!r}): {reason}, así que cuando alguien "
                               f"lo recibiera esa región ya habría terminado"), item)
                tys = [p.type_ann for p in item.params] + list(item.accepts) + [item.return_type]
                for t in tys:
                    if self._chan_with_task(t):
                        self._fail(tr(f"'{item.name}': a channel cannot carry the handle of a "
                                   f"task ({t!r}): {reason}",
                            f"'{item.name}': un canal no puede llevar el handle de una "
                                   f"tarea ({t!r}): {reason}"), item)
                        break

    def _check_fn(self, decl: FnDecl):
        before = set(types_.COPY_PARAMS)
        types_.COPY_PARAMS.clear()
        types_.COPY_PARAMS.update(t for t, b in (getattr(decl, "type_bounds", None) or {}).items()
                                   if b == "Numeric")
        try:
            self._check_fn_body(decl)
        finally:
            types_.COPY_PARAMS.clear()
            types_.COPY_PARAMS.update(before)

    def _check_fn_body(self, decl: FnDecl):
        # 'accepts' solo tiene sentido en una 'task' (una 'fn'
        # normal no es un handle vivo al que se le pueda inyectar nada en
        # runtime -- termina y retorna antes de que exista una segunda
        # oportunidad de recibir algo), y cada tipo declarado tiene que
        # ser Chan<T> de verdad (es la única forma de mutación en runtime:
        # 'accepts i32' o 'accepts Vec<T>' no tienen mecanismo de
        # entrega detrás, inject_chan()/accept_chan() son específicos de
        # Chan<T>).
        # `main` devuelve nada (sale con 0) o un i32, que es el
        # código de salida del proceso en los dos backends. Cualquier otro
        # tipo (f64, str...) no tiene una salida que los dos den igual.
        if decl.is_task and decl.return_type is not None and decl.return_type.name == COMP_MARK:
            # la tabla ya es de todas las tareas que la reciben: no hace falta
            # devolverla por join (y el join copia lo que devuelve)
            self._fail(
                tr(f"task '{decl.name}' cannot return a Shared: the task that "
                f"spawned it already has it, because it shared it with it",
                    f"task '{decl.name}' no puede devolver un Shared: la tarea que la "
                f"lanzó ya la tiene, porque la compartió con ella"), decl)
        if (decl.name == "main" and not decl.is_task and decl.return_type is not None
                and decl.return_type not in (T_VOID, T_I32)):
            self._fail(
                tr(f"'main' returns nothing, an i32 or a Result<i32> (the program's "
                f"exit code), not {decl.return_type!r}",
                    f"'main' devuelve nada, un i32 o un Result<i32> (el código de "
                f"salida del programa), no {decl.return_type!r}"),
                decl,
            )
        if getattr(decl, "exported", False):
            self._check_exported(decl)
        if decl.accepts and not decl.is_task:
            self._fail(
                tr(f"'{decl.name}': the 'accepts' clause is only valid on a "
                f"'task', not on an 'fn'",
                    f"'{decl.name}': la cláusula 'accepts' solo es válida en una "
                f"'task', no en una 'fn'"),
                decl,
            )
        for acc_ty in decl.accepts:
            if acc_ty.name != CHAN_MARK or not acc_ty.args:
                self._fail(
                    tr(f"'{decl.name}': 'accepts' only allows Chan<T> types, "
                    f"{acc_ty!r} was declared",
                        f"'{decl.name}': 'accepts' solo admite tipos Chan<T>, se "
                    f"declaró {acc_ty!r}"),
                    decl,
                )
        if decl.is_gpu:
            gpu_fn.check_signature(decl, self)
            gpu_fn.check_body(decl, self)
        env = TypeEnv()
        for p in decl.params:
            self._no_shadow_builtin(p.name, p.type_ann or T_I32, p if getattr(p, "line", None) else decl)
            env.define(p.name, p.type_ann or T_I32, mut=False, kind="param")  # sin anotación -> asume i32 (prototipo)
        ret_ty = decl.return_type or T_VOID
        # los pedazos guardados en una variable (`let p = v[a..b]`): su vida y la
        # del Vec que miran (slices.py)
        slices.SliceChecker(self.functions, getattr(self, "fixed_vecs", {}), getattr(self, "fixed_reasons", {}),
                        getattr(self, "borrowed_containers", {}), getattr(self, "still", {}),
                        getattr(self, "still_reasons", {}), self._fail,
                        returned=getattr(self, "returned_fns", {}),
                        carried=getattr(self, "carried", {})).check_fn(decl)
        try:
            self._check_block(decl.body, env, decl, ret_ty)
        except TypeError_ as e:
            self.errors.append(e)
        # Una fn/task con tipo de retorno que podía llegar al
        # final sin `return` devolvía None en el intérprete (y lo imprimía como
        # si fuera un i32) y basura en C (la función se caía del final:
        # comportamiento indefinido).
        if ret_ty != T_VOID and not block_always_returns(decl.body):
            self.errors.append(TypeError_(
                tr(f"'{decl.name}' declares that it returns {ret_ty!r} but it can reach the end without "
                f"'return' (a 'return' at the end is missing, or an 'else' that also returns)",
                    f"'{decl.name}' declara que devuelve {ret_ty!r} pero puede llegar al final sin "
                f"'return' (falta un 'return' al final, o un 'else' que también retorne)"),
                getattr(decl, "line", None), getattr(decl, "col", None), getattr(decl, "source_file", None)))

    def _check_block(self, block: Block, env: TypeEnv, fn: FnDecl, ret_ty: TypeAnn):
        for stmt in block.stmts:
            self._check_stmt(stmt, env, fn, ret_ty)

    def _check_fn_value_contract(self, expr, target):
        """el tipo `fn(...)` tiene un contrato fijo, porque quien
        llama a través de él no sabe a qué fn llama: un Vec, un Map o un struct
        que recibe se PRESTA (un Option de ellos se mueve), y lo que
        devuelve es nuevo. Una fn que se queda con un struct que recibe, o que devuelve un
        struct que recibió, hace otra cosa según cuál sea: no se puede usar
        como valor (en una llamada directa el checker sí sabe y mueve el
        argumento)."""
        name = target.name
        if getattr(self, "carried", {}).get(name):
            self._fail(tr(f"'{name}' cannot be used as a value: what it returns keeps a slice of what it "
                       f"receives, and what an fn value returns is always new. Call it directly",
                f"'{name}' no se puede usar como valor: lo que devuelve guarda un pedazo de lo que "
                       f"recibe, y lo que devuelve un valor fn es siempre nuevo. Llámala directo"), expr)
        if getattr(self, "returned_fns", {}).get(name):
            self._fail(tr(f"'{name}' cannot be used as a value: it returns a slice of what it receives, and "
                       f"what an fn value returns is always new (the caller does not know which one it calls). "
                       f"Call it directly",
                f"'{name}' no se puede usar como valor: devuelve un pedazo de lo que recibe, y lo "
                       f"que devuelve un valor fn es siempre nuevo (quien lo llama no sabe a cuál llama). "
                       f"Llámala directo"), expr)
        # los Vec/Map: un valor fn los presta, así que la fn tiene que
        # recibirlos prestados (una que se queda con uno hace otra cosa)
        borrowed = getattr(self, "borrowed_containers", {}).get(name, ())
        for k, p in enumerate(target.params):
            if getattr(p.type_ann, "name", None) in (VEC_MARK, MAP_MARK) and k not in borrowed:
                reason = getattr(self, "borrowed_reasons", {}).get(name, {}).get(k)
                self._fail(
                    tr(f"'{name}' cannot be used as a value: it keeps its parameter '{p.name}'",
                        f"'{name}' no se puede usar como valor: se queda con su parámetro '{p.name}'")
                    + (tr(f" (because it {reason})", f" (porque {reason})") if reason else "")
                    + tr(f". A function stored in a variable borrows the Vecs, Maps and structs "
                    f"it receives; call it directly (`{name}(...)`), or make it work on a copy",
                        f". Una función guardada en una variable presta los Vec, los Map y los structs "
                    f"que recibe; llámala directo (`{name}(...)`), o haz que trabaje sobre una copia"),
                    expr,
                )
                return
        # una fn que toma un pedazo de un parámetro: en una
        # llamada directa el checker mira que ese Vec no llegue además por otro
        # parámetro que le cambie el largo; a través de un valor fn no se sabe a
        # cuál se llama, así que los demás parámetros no pueden ser de los que
        # podrían cambiarlo
        views = getattr(self, "views", {}).get(name, ())
        fixed = getattr(self, "fixed_vecs", {}).get(name, ())
        for j in sorted(views):
            for k, p in enumerate(target.params):
                t = p.type_ann
                if k == j or t is None or t.name in SCALAR_TYPES_STR + (CHAN_MARK, FN_MARK):
                    continue
                if t.name == VEC_MARK and k in fixed and t.args and \
                        t.args[0].name in SCALAR_TYPES:
                    continue
                self._fail(
                    tr(f"'{name}' cannot be used as a value: it takes a slice of its parameter "
                    f"'{target.params[j].name}', and through '{p.name}' the same Vec could reach it and change "
                    f"its length. Call it directly (`{name}(...)`): there the compiler sees what is passed",
                        f"'{name}' no se puede usar como valor: toma un pedazo de su parámetro "
                    f"'{target.params[j].name}', y por '{p.name}' podría llegarle el mismo Vec y cambiarle "
                    f"el largo. Llámala directo (`{name}(...)`): ahí el compilador ve qué se le pasa"),
                    expr,
                )
                return
        consumed = set(getattr(self, "consumed_params", {}).get(name, ()))
        consumed |= set(getattr(self, "consumed_option_params", {}).get(name, ()))
        returned = set(getattr(self, "returned_params", {}).get(name, ()))
        for k in sorted(consumed | returned):
            if k >= len(target.params):
                continue
            p = target.params[k]
            if k in returned:
                because = tr(f"it returns its parameter '{p.name}'",
                    f"devuelve su parámetro '{p.name}'")
            else:
                reason = getattr(self, "consumed_reasons", {}).get(name, {}).get(k)
                because = tr(f"it keeps its parameter '{p.name}'",
                    f"se queda con su parámetro '{p.name}'") + (f" ({reason})" if reason else "")
            self._fail(
                tr(f"'{name}' cannot be used as a value: {because}. A function stored in "
                f"a variable borrows the structs it receives and returns something new; call it "
                f"directly (`{name}(...)`), or make it return a copy",
                    f"'{name}' no se puede usar como valor: {because}. Una función guardada en "
                f"una variable presta los structs que recibe y devuelve algo nuevo; llámala "
                f"directo (`{name}(...)`), o haz que devuelva una copia"),
                expr,
            )
            return

    @staticmethod
    def _is_moved_container(ty):
        if ty.name in (VEC_MARK, MAP_MARK):
            return True
        return ty.name == OPTION_MARK and bool(ty.args) and ty.args[0].name in (VEC_MARK, MAP_MARK)

    def _exclusive_branches(self, env, branches):
        """Chequea ramas que se excluyen entre sí (las de un if/else, también
        las de un if que da un valor): cada función de `ramas` recibe un env
        hijo, chequea su rama y devuelve True si la rama nunca sigue de largo.

        Ejemplo: un if/else donde CADA rama hace .push(elem) en una variable
        distinta (exactamente una rama corre). mark_moved()/mark_borrowed()/
        mark_owned_alloc() escriben en el scope DUEÑO (ver TypeEnv._owner()),
        no en el child env de la rama que se está chequeando, así que se
        registra un snapshot de
        moved/borrowed/owned_alloc de TODA la cadena de ancestros antes de
        la primera rama, restaurarlo antes de cada rama siguiente, y al final
        fusionar con unión (si una rama mueve 'x' y la otra no, 'x' queda
        movida para el código que sigue -- conservador y correcto, porque no
        se sabe estáticamente cuál rama corrió).

        Una rama que nunca sigue
        de largo (`return`, `break`) no llega al código que sigue, así que
        lo que movió no cuenta después. Lo que se mueve solo en
        algunas ramas es un movimiento condicional (ver _check_loop_body)."""
        # Solo los scopes que declaran variables
        # pueden cambiar (mark_moved/mark_borrowed/mark_owned_alloc escriben
        # en el scope DUEÑO del nombre). Una cadena de 3.000 else-if apila
        # miles de scopes vacíos: copiar los conjuntos de TODOS en cada nivel
        # era cuadrático en memoria y tiempo (90 s y sin memoria).
        ancestors = []
        e = env
        while e is not None:
            if e.vars:
                ancestors.append(e)
            e = e.parent
        snapshot = [(set(a.moved), set(a.borrowed), set(a.owned_alloc)) for a in ancestors]
        states, live = [], []
        for i, branch in enumerate(branches):
            if i > 0:
                for a, (mv, br, oa) in zip(ancestors, snapshot):
                    a.moved, a.borrowed, a.owned_alloc = set(mv), set(br), set(oa)
            short = branch(env.child())
            state = [(set(a.moved), set(a.borrowed), set(a.owned_alloc)) for a in ancestors]
            states.append(snapshot if short else state)
            if not short:
                live.append(state)
        for j, a in enumerate(ancestors):
            base_mv, base_br, base_oa = snapshot[j]
            moved = [est[j][0] for est in states]
            all_items = set().union(*moved)
            common = set.intersection(*[set(m) for m in moved]) if moved else set()
            for n in (all_items - common) - base_mv:
                self._conditional_move.add((id(a), n))
            # algo que ya estaba movido y recibe un valor en todas las ramas que siguen de largo queda con
            # valor (el temporal sin valor de un if que da una Gpu: parser.NoValue)
            still = set().union(*[est[j][0] for est in live]) if live else base_mv
            a.moved = (base_mv & still) | (all_items - base_mv)
            a.borrowed = base_br | set().union(*[est[j][1] for est in states])
            a.owned_alloc = base_oa | set().union(*[est[j][2] for est in states])

    def _infer_if_expr(self, expr, env, fn, ret_ty, expected_ty):
        """`if c { .. a } else { .. b }` como expresión. Cada rama es un bloque cuya última sentencia es la
        expresión que da el valor; las de antes se chequean como siempre, en
        su propio scope, y las dos ramas se excluyen (como en un IfStmt). El
        tipo sale de lo que espera el lugar o de la primera rama con valor;
        enteros mezclados con f64 se amplían a f64. Una rama que termina en
        panic(..) no da valor. Adentro de las ramas no va `return` ni un
        `break` del loop de afuera: el valor tiene que salir del if."""
        self._no_fix(expr.cond, tr("the condition of an 'if'", "la condición de un if"),
                     value_if=True)
        cond_ty = self._infer(expr.cond, env, fn, ret_ty)
        if cond_ty != T_BOOL:
            self._fail(tr(f"the 'if' condition must be bool, not {cond_ty!r}",
                f"la condición de 'if' debe ser bool, no {cond_ty!r}"), expr.cond)
        values = []  # (expr, tipo) por rama con valor

        def branch(block):
            def check(child):
                stmts = block.stmts
                if stmts and isinstance(stmts[-1], (ReturnStmt, BreakStmt)):
                    self._no_exits(stmts)
                    return True
                if not stmts or not isinstance(stmts[-1], ExprStmt):
                    self._fail(tr("each branch of an if that gives a value ends in the expression "
                               "that gives that value (for example `if c { 1 } else { 2 }`)",
                        "cada rama de un if que da un valor termina en la expresión "
                               "que da ese valor (por ejemplo `if c { 1 } else { 2 }`)"),
                               stmts[-1] if stmts else block)
                    for st in stmts:
                        self._check_stmt(st, child, fn, ret_ty)
                    return False
                self._no_exits(stmts)
                for st in stmts[:-1]:
                    self._check_stmt(st, child, fn, ret_ty)
                last = stmts[-1]
                if is_panic_stmt(last):
                    self._check_stmt(last, child, fn, ret_ty)
                    return True
                annotated = (expected_ty if expected_ty is not None and expected_ty != T_VOID
                           else (values[0][1] if values else None))
                # sin_valor_ok: si la rama no da nada, lo dice abajo el if entero
                t = self._infer(last.expr, child, fn, ret_ty, expected_ty=annotated,
                                without_value_ok=True)
                values.append((last.expr, t))
                return False
            return check

        self._exclusive_branches(env, [branch(expr.then_block), branch(expr.else_block)])
        if not values:
            self._fail(tr("both branches of this if end in panic: it gives no value",
                "las dos ramas de este if terminan en panic: no da ningún valor"), expr)
            return T_VOID
        kind = expected_ty if expected_ty is not None and expected_ty != T_VOID else None
        if kind is None:
            kind = values[0][1]
            for _e, t in values[1:]:
                if kind != t and kind.is_numeric() and t.is_numeric() and numeric_mix_ok(kind, t):
                    kind = numeric_result(kind, t)
        if kind == T_VOID:
            self._fail(tr("the branches of this if give no value (they end in something that "
                       "returns void)",
                "las ramas de este if no dan ningún valor (terminan en algo que "
                       "devuelve void)"), expr)
            return T_VOID
        for e, t in values:
            if not self._is_compatible(kind, t, e):
                self._fail(tr(f"both branches of an if that gives a value must give the same "
                           f"type: expected {kind!r}, got {t!r}{self._hint(kind, t)}",
                    f"las dos ramas de un if que da un valor tienen que dar el mismo "
                           f"tipo: se esperaba {kind!r}, se dio {t!r}{self._hint(kind, t)}"), e)
        expr.if_type = kind
        return kind

    def _no_exits(self, stmts, in_loop=False):
        """Un `return`, o un `break` que saldría del loop de afuera, no puede
        ir en una rama de un if que da un valor."""
        for st in stmts:
            if isinstance(st, ReturnStmt):
                self._fail(tr("an if that gives a value cannot have `return` inside: the value "
                           "comes out through the last expression of each branch (to leave the fn, "
                           "use a normal if)",
                    "un if que da un valor no puede tener `return` adentro: el valor "
                           "sale por la última expresión de cada rama (para salir de la fn, "
                           "usa un if normal)"), st)
            elif isinstance(st, BreakStmt) and not in_loop:
                self._fail(tr("an if that gives a value cannot have a `break` of the outer loop "
                           "(use a normal if)",
                    "un if que da un valor no puede tener un `break` del loop de afuera "
                           "(usa un if normal)"), st)
            elif isinstance(st, ContinueStmt) and not in_loop:
                self._fail(tr("an if that gives a value cannot have a `continue` of the outer loop "
                           "(use a normal if)",
                    "un if que da un valor no puede tener un `continue` del loop de afuera "
                           "(usa un if normal)"), st)
            elif isinstance(st, IfStmt):
                self._no_exits(st.then_block.stmts, in_loop)
                if st.else_block is not None:
                    self._no_exits(st.else_block.stmts, in_loop)
            elif isinstance(st, (WhileStmt, ForStmt)):
                self._no_exits(st.body.stmts, True)

    def _for_copy(self, stmt, env):
        """`for x in v` (parser._for_en_vec): cada `x` del cuerpo llega como
        `_forK_v[_forK_i]`, el elemento mismo, que es lo que es `x` para un
        elemento con dueño (un lugar, como `v[i]`). Para números y bool `x` es
        una copia: se toma al comenzar la vuelta (`let x = _forK_v[_forK_i]`) y
        cada `x` vuelve a ser esa variable, así que escribir el elemento por otro
        nombre en la misma vuelta no la cambia. slices.py ya revisó el cuerpo con
        `x` como elemento, que pide lo mismo o más."""
        try:
            ty = env.get(stmt.for_v)
        except TypeError_:
            return
        if ty.name != VEC_MARK or not ty.args:
            return
        elem = ty.args[0]
        if not (elem.is_numeric() or elem == T_BOOL) or elem.args:
            return
        var, nv = stmt.for_x, stmt.for_v

        def back(n):
            if isinstance(n, IndexExpr) and getattr(n, "_for_x", None) == var \
                    and isinstance(n.obj, Ident) and n.obj.name == nv:
                return Ident(var).at(n)
            if isinstance(n, list):
                for i, h in enumerate(n):
                    n[i] = back(h)
                return n
            if isinstance(n, dict):
                for k in list(n):
                    n[k] = back(n[k])
                return n
            if isinstance(n, tuple):
                return tuple(back(h) for h in n)
            if isinstance(n, Node):
                for k, v in list(n.__dict__.items()):
                    if k not in _NON_CHILD_ATTRS:
                        setattr(n, k, back(v))
            return n

        back(stmt.body)
        copy = LetStmt(var, IndexExpr(Ident(nv).at(stmt), Ident(stmt.var).at(stmt)).at(stmt)).at(stmt)
        stmt.body.stmts.insert(0, copy)
        stmt.for_x = None  # ya está: si el checker vuelve a pasar, no se repite

    def _no_fix(self, expr, where, value_if=False):
        """Un arreglo [..] arma un Vec nuevo con varias sentencias; en la
        cabecera de un if/while/for no hay dónde ponerlas ni dónde soltar el
        Vec (en un while se evaluaría una vez por vuelta). Se pide guardarlo
        en una variable antes, como haría uno a mano con vec_new()."""
        stack = [expr]
        while stack:
            n = stack.pop()
            if isinstance(n, IndexExpr) and getattr(n, "temp_obj", False):
                # el Vec de `[a, b][i]` va a una variable antes (if_expr.py): solo se mira lo de adentro
                stack.append(n.index)
                stack.extend(x for x in child_nodes(n.obj) if isinstance(x, (Node, list, tuple, dict)))
                continue
            if isinstance(n, ArrayLit) or _is_array_new(n):
                self._fail(tr(f"an array [..] cannot go in {where}: store it first "
                           f"in a variable (let v = [..])",
                    f"un arreglo [..] no puede ir en {where}: guárdalo antes "
                           f"en una variable (let v = [..])"), n)
                return
            if isinstance(n, IfExpr) and not value_if:
                # (the condition of an if or a while: if_expr.bajar puts what the
                # condition needs just before the if, or at the start of every
                # turn of the while)
                self._fail(tr(f"an if that gives a value cannot go in {where}: store it first "
                           f"in a variable (let x = if ..)",
                    f"un if que da un valor no puede ir en {where}: guárdalo antes "
                           f"en una variable (let x = if ..)"), n)
                return
            if isinstance(n, (Node, list, tuple, dict)):
                stack.extend(x for x in child_nodes(n) if isinstance(x, (Node, list, tuple, dict)))

    def _check_lend(self, stmt, env, fn, ret_ty):
        """`lend a, b { ... }`: qué se presta, que el bloque solo lo lea (lend.py) y que sus tareas no salgan."""
        types = {}
        for v in stmt.lent_vars:
            ty = self._infer(v, env, fn, ret_ty)   # existe y no se movió
            if v.name in types:
                self._fail(tr(f"'{v.name}' is twice in the same 'lend'", f"'{v.name}' está dos veces en el mismo 'lend'"), v)
            types[v.name] = ty
            if ty.name in SCALAR_TYPES_STR or ty.name in (CHAN_MARK, COMP_MARK, TASK_MARK, FN_MARK):
                self._fail(tr(f"'{v.name}' is {ty!r}: it does not need 'lend', 'spawn' already leaves it to whoever launches the task",
                              f"'{v.name}' es {ty!r}: no necesita 'lend', 'spawn' ya se lo deja también a quien lanza la tarea"), v)
            elif not (ty.name in (VEC_MARK, MAP_MARK, OPTION_MARK, RESULT) or self._is_compound(ty.name)):
                self._fail(tr(f"'lend' lends a Vec, a Map, a struct or an enum, not {ty!r}",
                              f"'lend' presta un Vec, un Map, un struct o un enum, no {ty!r}"), v)
        def type_of(name):
            owner = env._owner(name)
            return None if owner is None else owner.vars[name]

        def type_of_place(m):
            m._in_place = True
            return self._infer(m, env, fn, ret_ty)
        lend.check_places(stmt, type_of_place, self._fail)
        returned = {n for n, f in self.returned_fns.items() if f} | {n for n, f in self.carried.items() if f}
        lend.check_body(stmt, fn.body, type_of, returned, self._lend_tables, self._read_only, self._read_only_reasons, self._fail)
        outer = self._lend_types
        types = self._lend_types = {}
        try:
            def body(child):
                self._check_block(stmt.then_block, child, fn, ret_ty)
                return block_never_falls_through(stmt.then_block)
            self._exclusive_branches(env, [body])
        finally:
            self._lend_types = outer
        inside = {n for n in lend.names_declared(stmt.then_block) if env._owner(n) is None}
        for node, value in lend.stores(stmt.then_block, inside):
            if self._has_task(types.get(id(value), (None, None))[1]):
                self._fail(tr("a task launched inside a 'lend' does not leave it: when the block ends, the task has ended "
                              "too. Take its result with join() inside, and keep the tasks in a variable of the block",
                              "una tarea lanzada adentro de un 'lend' no sale de él: cuando el bloque termina, la tarea "
                              "también terminó. Saca su resultado con join() adentro, y guarda las tareas en una variable "
                              "del bloque"), node)
        if outer is not None:
            outer.update(types)

    def _has_task(self, ty):
        """¿Un valor de este tipo lleva el handle de una tarea?"""
        stack, seen = [ty], set()
        while stack:
            t = stack.pop()
            if t is None or repr(t) in seen:
                continue
            seen.add(repr(t))
            if t.name == TASK_MARK:
                return True
            stack.extend(t.args)
            stack.extend(self.structs.get(t.name, {}).values())
            for _, kinds in self.enums.get(t.name) or ():
                stack.extend(kinds)
        return False

    def _check_stmt(self, stmt, env: TypeEnv, fn: FnDecl, ret_ty: TypeAnn):
        if isinstance(stmt, LetStmt) and isinstance(stmt.expr, NoValue):
            # el temporal de un if o un match que da una Gpu, un File...: nace sin valor (como
            # algo movido) y cada rama le da uno; leerlo antes sería usarlo movido
            env.define(stmt.name, stmt.expr.type_ann, mut=True)
            env.mark_moved(stmt.name)
            return False
        if isinstance(stmt, LetStmt):
            if stmt.declared_type is not None and self._chan_with_task(stmt.declared_type):
                self._fail(tr(f"a channel cannot carry the handle of a task "
                           f"({stmt.declared_type!r}): the spawned task belongs to the region that "
                           f"spawned it, which waits for it or cancels it when it ends",
                    f"un canal no puede llevar el handle de una tarea "
                           f"({stmt.declared_type!r}): la tarea lanzada es de la región que "
                           f"la lanzó, que la espera o la cancela al terminar"), stmt)
            new_mark = mark_generic_new(stmt.expr)
            if (
                stmt.declared_type is not None
                and new_mark in (CHAN_MARK, VEC_MARK)
                and stmt.expr.args
            ):
                # Camino CON anotación (`let ch: Chan<T> = chan_new(cap)` /
                # `let v: Vec<T> = vec_new(cap)`): a diferencia del camino
                # sin anotación (que sí pasa por _infer/Call, más abajo en
                # el 'else' final, y ahí valida 'cap' -- de ahí el
                # 'stmt.declared_type is not None' acá, para no validar dos
                # veces lo mismo), este branch entero nunca llama a
                # _infer(stmt.expr, ...) -- toma el tipo directo de la
                # anotación (ver 'ty = stmt.declared_type' más abajo) porque
                # de ahí sale el T real, no de inferir la llamada. Sin esta
                # rama, 'let ch: Chan<Punto> = chan_new("no es i32")'
                # typechequearía limpio: el argumento de capacidad quedaría
                # sin validar en el único camino que de verdad usan los
                # programas con anotación explícita (el que ya prueban
                # test_chan_struct_pending.scar y 40_chan_struct_min.scar).
                # vec_new(cap) se suma al mismo branch (Fase de capacidad
                # inicial de Vec, ver _vec_c_type en codegen/): mismo
                # motivo de fondo, mismo chequeo, 'cap' es un hint de
                # runtime (arranca el buffer en ese tamaño en vez de en 0),
                # no algo de lo que se infiera T.
                cap_ty = self._infer(stmt.expr.args[0], env, fn, ret_ty, expected_ty=T_I32)
                if cap_ty != T_I32:
                    self._fail(
                        tr(f"'{stmt.name}': the capacity of {stmt.expr.callee.name}() "
                        f"must be i32, got {cap_ty!r}",
                            f"'{stmt.name}': la capacidad de {stmt.expr.callee.name}() "
                        f"debe ser i32, se dio {cap_ty!r}"),
                        stmt.expr.args[0],
                    )
            if stmt.declared_type is not None and new_mark is not None:
                # chan_new()/vec_new() no toman argumentos, así que a diferencia
                # de Ok(x)/Some(x) no hay valor del que inferir T -- por eso
                # ambos quedan fijos a i32 en BUILTIN_FN_TYPES si no hay
                # anotación. Una anotación explícita en el 'let' es el único
                # punto donde el programa puede decir qué T quiere.
                if stmt.declared_type.name != new_mark or not stmt.declared_type.args:
                    self._fail(
                        tr(f"'{stmt.name}': the annotation of {stmt.expr.callee.name}() "
                        f"must be {new_mark}<T>, got {stmt.declared_type!r}",
                            f"'{stmt.name}': la anotación de {stmt.expr.callee.name}() "
                        f"debe ser {new_mark}<T>, se dio {stmt.declared_type!r}"),
                        stmt,
                    )
                    ty = TypeAnn(new_mark, [T_I32])
                else:
                    ty = stmt.declared_type
            elif (
                stmt.declared_type is not None
                and isinstance(stmt.expr, Call)
                and isinstance(stmt.expr.callee, Ident)
                and stmt.expr.callee.name == "accept_chan"
            ):
                # Mismo problema de fondo que None/chan_new() de
                # arriba -- accept_chan() no tiene de qué inferir el T de
                # Chan<T>, así que la anotación del 'let' es la única
                # fuente. A diferencia de esos dos casos, acá SÍ hace falta
                # una validación extra: T tiene que ser uno de los tipos
                # que la propia task declaró en su 'accepts' (si no, el
                # programa está pidiendo un canal que el runtime nunca va
                # a poder entregarle -- mejor rechazarlo en compilación que
                # dejar que 'accept_chan()' bloquee para siempre).
                # Flag temporal que le avisa al
                # branch de 'accept_chan' en _infer que ESTA llamada puntual
                # viene del único lugar bendecido (este 'let' anotado) --
                # ver el chequeo inverso en _infer, que rechaza en cualquier
                # otro sitio (ExprStmt suelto, 'while let', anidado como
                # argumento de otra llamada, etc.) donde no hay ninguna
                # anotación de la que sacar T, y antes de este cambio el
                # runtime terminaba adivinando (o, con más de un tipo
                # aceptado, no tenía cómo elegir el slot correcto).
                self._accept_chan_ok = True
                self._infer(stmt.expr, env, fn, ret_ty)  # valida aridad/contexto (ver bloque dedicado en _infer)
                self._accept_chan_ok = False
                bad_shape = (
                    stmt.declared_type.name != OPTION_MARK
                    or not stmt.declared_type.args
                    or stmt.declared_type.args[0].name != CHAN_MARK
                )
                if bad_shape:
                    self._fail(
                        tr(f"'{stmt.name}': the annotation of accept_chan() must "
                        f"be Option<Chan<T>>, got {stmt.declared_type!r}",
                            f"'{stmt.name}': la anotación de accept_chan() debe "
                        f"ser Option<Chan<T>>, se dio {stmt.declared_type!r}"),
                        stmt,
                    )
                    ty = TypeAnn(OPTION_MARK, [TypeAnn(CHAN_MARK, [T_I32])])
                else:
                    if stmt.declared_type.args[0] not in fn.accepts:
                        self._fail(
                            tr(f"'{stmt.name}': the task '{fn.name}' did not declare that it "
                            f"accepts {stmt.declared_type.args[0]!r} (add "
                            f"'accepts {stmt.declared_type.args[0]!r}' to its "
                            f"signature)",
                                f"'{stmt.name}': la task '{fn.name}' no declaró "
                            f"aceptar {stmt.declared_type.args[0]!r} (agregar "
                            f"'accepts {stmt.declared_type.args[0]!r}' a su "
                            f"firma)"),
                            stmt,
                        )
                    ty = stmt.declared_type
            else:
                # `let r: Result<str> = Err(...)` toma el tipo
                # anotado (una variante toma el tipo que se espera, Paso 7c)
                # (también un Some/Ok, que bajan el tipo a lo de
                # adentro: `let o: Option<Result<str>> = Some(Err("x"))`)
                # (y un struct genérico, para los campos que toman su tipo de
                # donde van: `let s: Solo<f32> = Solo { items: vec_new() }`)
                want = (stmt.declared_type
                            if (isinstance(stmt.expr, (ArrayLit, IfExpr)) or _is_array_new(stmt.expr))
                            or (isinstance(stmt.expr, StructLit)
                                and self.struct_type_params.get(stmt.expr.name))
                            # una variante de un enum genérico (`let b: Quizas<str> = Nada`)
                            or (_enum_new(stmt.expr)
                                and self._enum_params(stmt.expr.enum))
                            # `let x: GpuVec<u32> = g.zeros(n)?`: el elemento sale de la anotación
                            or (isinstance(stmt.expr, (MethodCall, TryExpr))
                                and self._gpuvec_in(stmt.declared_type) is not None)
                            else None)
                ty = self._infer(stmt.expr, env, fn, ret_ty, expected_ty=want)
                if stmt.declared_type is not None and not self._is_compatible(stmt.declared_type, ty, stmt.expr):
                    self._fail(
                        tr(f"'{stmt.name}': annotated {stmt.declared_type!r} but "
                        f"the value has type {ty!r}{self._hint(stmt.declared_type, ty)}",
                            f"'{stmt.name}': se anotó {stmt.declared_type!r} pero "
                        f"el valor es de tipo {ty!r}{self._hint(stmt.declared_type, ty)}"),
                        stmt,
                    )
                if stmt.declared_type is not None:
                    # La variable es del tipo anotado, no del valor inicial:
                    # `let mut x: f64 = 19` (i32 promovido a f64) es f64, y
                    # `x = 1.5` vale, como en el intérprete y el nativo.
                    ty = stmt.declared_type
            self._no_shadow_builtin(stmt.name, ty, stmt)
            if fn is not None and fn.is_gpu:
                if isinstance(stmt.expr, SliceExpr) and getattr(stmt, "from_for", None):
                    self._gpu_views.add(stmt.name)   # lo que recorre un `for x in a`, con a: Array
                elif not stmt.expr.__dict__.get("_gpu_said"):
                    self._gpu_value_ok(stmt, ty)
            env.define(stmt.name, ty, mut=bool(stmt.mutable),
                       kind=("while let" if getattr(stmt, "from_while_let", False) else "match")
                       if getattr(stmt, "match_payload", False) else "let")
            if (isinstance(stmt.expr, EnumPayload) and not getattr(stmt.expr, "payload_copy", False)
                    and not ty.is_copy() and ty.name != "str"):
                # una vista de adentro del valor del match (ver dato_de_enum)
                value = stmt.expr.value_ref
                e = value
                while isinstance(e, FieldAccess):
                    e = e.obj
                if isinstance(e, IndexExpr):
                    # el dato de un elemento de un Vec (`match v[i]`, pieza 4): sigue
                    # siendo del Vec, así que es prestado (no se lo puede llevar)
                    env.enum_payload_of[stmt.name] = ("element", "")
                    env.mark_borrowed(stmt.name)
                elif isinstance(value, Ident):
                    env.enum_payload_of[stmt.name] = ("var", value.name)
                elif isinstance(value, FieldAccess):
                    path_of = self._field_access_path(value)
                    if path_of is not None:
                        env.enum_payload_of[stmt.name] = ("path", path_of)
            if (self._is_fresh_str_concat(stmt.expr, ty)
                    or self._is_fresh_try_str(stmt.expr, env, fn, ret_ty)
                    or self._is_str_owned_call(stmt.expr, ty)):
                env.mark_owned_alloc(stmt.name)
            # 'let elem = cuerpo.get(j)' (caso directo) o
            # 'let elem2 = elem' con 'elem' ya marcada (re-alias simple,
            # ej. reordenar el patrón del snake) propagan `borrowed` --
            # un préstamo lo sigue siendo aunque se lo copie a otro
            # nombre, ver `_is_borrowing_get`/`_move_if_needed`.
            if self._is_borrowing_get(stmt.expr, env, fn, ret_ty) or (
                isinstance(stmt.expr, Ident) and env.is_borrowed(stmt.expr.name)
            ):
                env.mark_borrowed(stmt.name)
            else:
                # `let b = a` con un
                # valor no-Copy MUEVE `a`, igual que `b = a`, push, set, send y
                # spawn (`let x = r.campo` mueve solo ese campo). Antes el
                # `let` no movía: quedaban dos nombres para el mismo objeto, y
                # al mover uno (`xs.push(a)`) el otro apuntaba a un bloque ya
                # soltado (use-after-free en el nativo). Vale también para el
                # resultado de una fn que devuelve su parámetro (ver
                # _move_if_needed y fresh_owned.resolve_returned_params).
                self._move_if_needed(stmt.expr, ty, env)
            if isinstance(stmt.expr, Ident) and ty.name == "str":
                # `let s = t` con t str. Si acá se movió (t era dueña
                # de un texto propio), el codegen le pasa la propiedad a s; si
                # no, t sigue viva y s recibe una copia. La misma decisión en
                # los dos: el codegen lee esta marca en vez de recalcularla.
                stmt.expr.moves = env.is_moved(stmt.expr.name)
            return
        if isinstance(stmt, ReturnStmt):
            # ret_ty es exactamente el tipo esperado en este sitio -- se lo pasamos
            # a _infer para que, si stmt.expr es 'None', pueda resolver Option<T>
            # en vez de defaultear a Option<i32> (una variante toma el tipo que se espera, Paso 7c).
            actual = self._infer(stmt.expr, env, fn, ret_ty, expected_ty=ret_ty) if stmt.expr is not None else T_VOID
            if not self._is_compatible(ret_ty, actual, stmt.expr):
                self._fail(
                    tr(f"'{fn.name}' declares return {ret_ty!r} but returns a value of type {actual!r}"
                    f"{self._hint(ret_ty, actual)}",
                        f"'{fn.name}' declara retorno {ret_ty!r} pero hace return de tipo {actual!r}"
                    f"{self._hint(ret_ty, actual)}"),
                    stmt,
                )
            # Un `return` también pasa su valor por _move_if_needed (como
            # AssignStmt y los 'let'/'while let' de arriba), no solo valida
            # el TIPO: 'while let Some(e) = v.get(0) { return e }' devolvería
            # un préstamo al slot de un Vec LOCAL a esta función, que se
            # libera al volver (use-after-free), el mismo caso que .push()/
            # spawn/chan.send() rechazan. Un return sin valor no mueve nada.
            if stmt.expr is not None:
                self._move_if_needed(stmt.expr, actual, env)
            return
        if isinstance(stmt, ExprStmt):
            self._infer(stmt.expr, env, fn, ret_ty, without_value_ok=True)
            return
        if isinstance(stmt, AssignStmt):
            # Un target Ident simple ('cuerpo = ...') no
            # es una lectura -- se le va a dar un valor nuevo, así que su
            # tipo se busca directo (env.get) sin pasar por el chequeo de
            # 'moved' de _infer. Un target FieldAccess ('obj.campo = ...')
            # sí sigue el camino normal: ahí el OBJETO se lee de verdad
            # (para ubicar el campo), y si ese objeto ya fue movido es un
            # error real, distinto al de reasignar la variable completa.
            path_target = self._field_access_path(stmt.target) if isinstance(stmt.target, FieldAccess) else None
            if isinstance(stmt.target, Ident):
                expected = env.get(stmt.target.name, stmt.target)
                _k = env.immutable_kind(stmt.target.name)
                if _k is not None:
                    _n = stmt.target.name
                    _as = {
                        "param": tr(f"'{_n}' is a parameter and parameters are not mut: "
                                 f"copy it to a variable (let mut {_n}2 = {_n}) and assign to that one",
                            f"'{_n}' es un parámetro y los parámetros no son mut: "
                                 f"cópialo a una variable (let mut {_n}2 = {_n}) y asigna a esa"),
                        "for": tr(f"'{_n}' is the variable of a 'for' and cannot be reassigned",
                            f"'{_n}' es la variable de un 'for' y no se puede reasignar"),
                        "while let": tr(f"'{_n}' comes from a 'while let' and cannot be reassigned",
                            f"'{_n}' viene de un 'while let' y no se puede reasignar"),
                        "match": tr(f"'{_n}' is data from a match arm and cannot be "
                                 f"reassigned (copy it: let mut {_n}2 = {_n})",
                            f"'{_n}' es un dato de un brazo del match y no se puede "
                                 f"reasignar (cópialo: let mut {_n}2 = {_n})"),
                    }.get(_k, tr(f"'{_n}' is not mut: declare it with 'let mut {_n} = ...'",
                        f"'{_n}' no es mut: declárala con 'let mut {_n} = ...'"))
                    _pos_match = getattr(stmt, "match_position", None)
                    if _pos_match is None:
                        self._fail(tr(f"cannot assign to {_n!r}: {_as}",
                            f"no se puede asignar a {_n!r}: {_as}"), stmt)
                    elif (_n, _pos_match) not in self._reported_muts:
                        # `x = match ...`: una sola vez, en la línea del match
                        self._reported_muts.add((_n, _pos_match))
                        self.errors.append(TypeError_(
                            tr(f"cannot assign to {_n!r}: {_as}",
                                f"no se puede asignar a {_n!r}: {_as}"), _pos_match[0], _pos_match[1],
                            getattr(stmt, "source_file", None)))
            elif path_target is not None:
                # asignar a un campo movido lo vuelve a llenar (no es una
                # lectura); el resto de la cadena sí tiene que estar vivo.
                expected = self._type_without_moved(stmt.target, env, fn, ret_ty)
                parent = path_target.rsplit(".", 1)[0]
                if "." in parent:
                    conflict = env.moved_conflict(parent)
                    if conflict is not None:
                        self._fail(tr(f"use of '{parent}' after moving '{conflict}'",
                            f"uso de '{parent}' después de haber movido '{conflict}'"), stmt.target)
            else:
                expected = self._infer(stmt.target, env, fn, ret_ty)
            # Bug (reasignar None a un Option<T> con T != i32): 'expected'
            # ya se calculó arriba pero nunca se pasaba como expected_ty acá
            # -- 'c = None' con c: Option<str> inferia el None como
            # Option<i32> (el default de antes para None) y fallaba contra
            # 'expected' aunque la asignación es válida. Mismo mecanismo que
            # ya usan LetStmt/ReturnStmt/argumentos de Call (una
            # variante toma el tipo que se espera), aplicado acá por primera vez a la asignación simple.
            actual = self._infer(stmt.expr, env, fn, ret_ty, expected_ty=expected)
            if not self._is_compatible(expected, actual, stmt.expr):
                if getattr(stmt, "match_arm", False):
                    self._fail(tr(f"an arm of the match gives a {actual!r}, but the match has "
                               f"to give a {expected!r}",
                        f"un brazo del match da un {actual!r}, pero el match tiene "
                               f"que dar un {expected!r}"), stmt)
                else:
                    self._fail(tr(f"invalid assignment: expected {expected!r}, got {actual!r}"
                               f"{self._hint(expected, actual)}",
                        f"asignación inválida: se esperaba {expected!r}, se dio {actual!r}"
                               f"{self._hint(expected, actual)}"), stmt)
            # 'a = b' con b: Vec<T>/Map<K,V>/struct mueve b: 'a' y 'b'
            # compartirían el mismo buffer (codegen copia el struct/puntero
            # tal cual en un '=' de C), y un uso posterior de 'b' mutaría por
            # debajo de 'a' -- el alias invisible que la regla de
            # exclusividad prohíbe. Mismo criterio que spawn/chan.send/
            # vec.push(struct)/map.set(value) (is_copy() + owned_alloc para
            # str).
            if not getattr(stmt, "_reassigns_slice", False):
                # (`p = q` con dos pedazos: los dos miran el mismo buffer, que no es
                # de ninguno; slices.py ya sigue a los dos, 2.5a)
                self._move_if_needed(stmt.expr, actual, env)
            # Gemelo de la marca en LetStmt: 'elem = cuerpo.get(...)'
            # reasignando una variable ya declarada tiene que actualizar su marca de
            # préstamo igual que 'let' la fija la primera vez -- si no,
            # una 'elem' que arrancó prestada seguía viéndose prestada para
            # siempre (inofensivo pero podía enmascarar un error real más
            # adelante), o una reasignación a un valor prestado nunca
            # quedaba marcada. Solo aplica a un target simple (Ident) --
            # un campo de struct (obj.campo = ...) queda fuera a propósito,
            # ese alias es un caso más complejo.
            if isinstance(stmt.target, Ident):
                if self._is_borrowing_get(stmt.expr, env, fn, ret_ty) or (
                    isinstance(stmt.expr, Ident) and env.is_borrowed(stmt.expr.name)
                ):
                    env.mark_borrowed(stmt.target.name)
                else:
                    owner = env._owner(stmt.target.name)
                    if owner is not None:
                        owner.borrowed.discard(stmt.target.name)
                # Gemelo de env.define() (que limpia 'moved' para un
                # 'let' nuevo) para la reasignación -- 'x = expr' le da a 'x'
                # un valor NUEVO, así que cualquier marca 'moved' que 'x'
                # arrastrara de ANTES de esta línea queda obsoleta. Sin esto,
                # una variable que se movió una vez (ej. al pasarla a una fn
                # que la devuelve) quedaría marcada 'movida' PARA SIEMPRE
                # aunque se le reasigne un valor fresco, y no andaría el
                # idioma "x = fn_que_devuelve_x(x)".
                owner = env._owner(stmt.target.name)
                if owner is not None:
                    owner.moved.discard(stmt.target.name)
                    owner.moved_by_payload.discard(stmt.target.name)
                    owner.moved = {m for m in owner.moved if not m.startswith(stmt.target.name + ".")}
            elif path_target is not None:
                env.revive_path(path_target)
            return
        if isinstance(stmt, ContinueStmt):
            # los de un loop ya se bajaron (continue_stmt.py): este está afuera
            self._fail(tr("'continue' outside a loop: it can only be used inside a "
                       "while, while let or for",
                "'continue' fuera de un loop: solo se puede usar dentro de un "
                       "while, while let o for"), stmt)
            return
        if isinstance(stmt, BreakStmt):
            if not self._loops:
                self._fail(tr("'break' outside a loop: it can only be used inside a "
                           "while, while let or for",
                    "'break' fuera de un loop: solo se puede usar dentro de un "
                           "while, while let o for"), stmt)
                return
            # el estado de afuera del loop en este punto: es uno de los
            # estados con que se puede llegar a lo que sigue al loop
            loop = self._loops[-1]
            loop["exits"].append([(set(a.moved), set(a.borrowed), set(a.owned_alloc))
                                    for a in loop["ancestors"]])
            return
        if isinstance(stmt, LendStmt):
            self._check_lend(stmt, env, fn, ret_ty)
            return
        if isinstance(stmt, IfStmt):
            self._no_fix(stmt.cond, tr("the condition of an 'if'",
                "la condición de un 'if'"), value_if=True)
            cond_ty = self._infer(stmt.cond, env, fn, ret_ty)
            if cond_ty != T_BOOL:
                self._fail(tr(f"the 'if' condition must be bool, not {cond_ty!r}",
                    f"la condición de 'if' debe ser bool, no {cond_ty!r}"), stmt.cond)
            # Las dos ramas se excluyen (ver _ramas_excluyentes).
            def branch_then(child):
                self._check_block(stmt.then_block, child, fn, ret_ty)
                return block_never_falls_through(stmt.then_block)

            def branch_else(child):
                if stmt.else_block is None:
                    return False
                self._check_block(stmt.else_block, child, fn, ret_ty)
                return block_never_falls_through(stmt.else_block)

            self._exclusive_branches(env, [branch_then, branch_else])
            return
        if isinstance(stmt, WhileStmt):
            self._no_fix(stmt.cond, tr("the condition of a 'while'",
                "la condición de un 'while'"), value_if=True)
            cond_ty = self._infer(stmt.cond, env, fn, ret_ty)
            if cond_ty != T_BOOL:
                self._fail(tr(f"the 'while' condition must be bool, not {cond_ty!r}",
                    f"la condición de 'while' debe ser bool, no {cond_ty!r}"), stmt.cond)
            self._check_loop_body(stmt, stmt.body, env, env.child(), fn, ret_ty)
            return
        if isinstance(stmt, ForStmt):
            if getattr(getattr(stmt, "for_slice", None), "_for_failed", False):
                return  # `for x in n` sobre algo que no recorre: el error ya está dicho
            if getattr(stmt, "for_x", None):
                self._for_copy(stmt, env)
            # (un if que da un valor sí: if_expr.py saca lo que el rango necesita a antes del for, que lo
            # calcula una sola vez)
            self._no_fix(stmt.start, tr("the range of a 'for'",
                "el rango de un 'for'"), value_if=True)
            self._no_fix(stmt.end, tr("the range of a 'for'",
                "el rango de un 'for'"), value_if=True)
            start_ty = self._infer(stmt.start, env, fn, ret_ty)
            end_ty = self._infer(stmt.end, env, fn, ret_ty)
            var_ty = T_I32
            if not (start_ty.is_integer() and end_ty.is_integer()):
                self._fail(tr(f"the 'for' range must be of integers (i32 or i64), got {start_ty!r}..{end_ty!r}",
                    f"el rango de 'for' debe ser de enteros (i32 o i64), se dio {start_ty!r}..{end_ty!r}"), stmt)
            else:
                # i32..i32 da i32; si un extremo es i64, la variable es
                # i64 y el otro extremo se amplía.
                var_ty = numeric_result(start_ty, end_ty)
                self._is_compatible(var_ty, start_ty, stmt.start)
                self._is_compatible(var_ty, end_ty, stmt.end)
            stmt.var_type = var_ty.name
            inner_env = env.child()
            inner_env.define(stmt.var, var_ty, mut=False, kind="for")
            self._check_loop_body(stmt, stmt.body, env, inner_env, fn, ret_ty)
            return
        self._fail(tr(f"statement not supported by the checker: {type(stmt).__name__}",
            f"statement no soportado por el checker: {type(stmt).__name__}"), stmt)

    # los tipos que cruzan la frontera de una librería (los mismos
    # de una extern fn)
    _EXPORTABLE_TYPES = SCALAR_TYPES_STR
    # los elementos de un Vec que cruza la frontera
    _EXPORTABLE_VEC_ELEMENTS = SCALAR_TYPES

    def _is_exportable(self, ty):
        """Además de los escalares y str, un struct como el de una
        extern fn (no genérico, con campos i32/i64/f32/f64/bool: cruza por valor)
        y un Vec de i32/i64/f32/f64/bool (cruza como {datos, n})."""
        if ty.name in self._EXPORTABLE_TYPES:
            return not ty.args
        if ty.name == VEC_MARK:
            return (len(ty.args) == 1 and not ty.args[0].args
                    and ty.args[0].name in self._EXPORTABLE_VEC_ELEMENTS)
        if ty.name in self.structs and not ty.args:
            return self._crosses_ffi(ty)
        return False

    @staticmethod
    def _exportable_text():
        scalars = "/".join(SCALAR_TYPES)
        return (", ".join(SCALAR_TYPES_STR)
                + tr(f", a struct with fields {scalars} or a Vec of {scalars}",
                     f", un struct con campos {scalars} o un Vec de {scalars}"))

    def _check_exported(self, decl):
        """Una `export fn` se llama desde otro lenguaje (C, Python
        con ctypes): sus parámetros y su retorno son i32, i64, f32, f64, bool o
        str (o no devuelve nada), un struct de campos escalares o un Vec de
        escalares; no es genérica y no es main."""
        if decl.name == "main":
            self._fail(tr("'main' is not exported: a library has no main",
                "'main' no se exporta: una librería no tiene main"), decl)
            return
        if decl.type_params:
            self._fail(tr(f"'{decl.name}' is generic: an exported fn has fixed types "
                       f"(another language cannot choose the T)",
                f"'{decl.name}' es genérica: una fn exportada tiene tipos fijos "
                       f"(otro lenguaje no puede elegir el T)"), decl)
            return
        allowed = self._exportable_text()
        for p in decl.params:
            if p.type_ann is None or not self._is_exportable(p.type_ann):
                self._fail(tr(f"'{decl.name}': the parameter '{p.name}' is {p.type_ann!r}; an exported "
                           f"fn only receives {allowed}",
                    f"'{decl.name}': el parámetro '{p.name}' es {p.type_ann!r}; una fn "
                           f"exportada solo recibe {allowed}"), p)
        rt = decl.return_type
        if rt is not None and rt != T_VOID and not self._is_exportable(rt):
            self._fail(tr(f"'{decl.name}' returns {rt!r}; an exported fn returns {allowed} "
                       f"or nothing",
                f"'{decl.name}' devuelve {rt!r}; una fn exportada devuelve {allowed} "
                       f"o nada"), decl)

    def _check_loop_body(self, stmt, body, env, inner_env, fn, ret_ty):
        """El cuerpo de un loop se revisa una sola vez, pero corre muchas:
        mover adentro una variable de AFUERA del loop (`for i in 0..3 {
        xs.push(v) }`) metería el mismo objeto tres veces (un alias en el
        intérprete, use-after-free en el nativo). La regla: lo que una vuelta deja movido (y no volvió a asignar) es de
        afuera, así que la vuelta siguiente lo volvería a usar: error. Una
        rama que siempre hace `return` no cuenta (no hay vuelta siguiente).

        Límite conocido: un PARÁMETRO movido dentro de un `if` del loop (solo
        en una de las ramas) no se rechaza, porque no se puede saber sin
        ejecutar cuántas vueltas lo toman: el reservoir de 83_ (`if j ==
        elegido { b.data.push(m) }`) es correcto y lo usan programas del
        usuario, y el nativo sigue ese parámetro con un flag de dueño en
        tiempo de ejecución. Una variable local en la misma
        situación sí es un error: el nativo no la sigue así (la liberaba en
        la otra rama y la vuelta siguiente la usaba liberada)."""
        ancestors = []
        e = env
        while e is not None:
            ancestors.append(e)
            e = e.parent
        before = [set(a.moved) for a in ancestors]
        input_ = [(set(a.moved), set(a.borrowed), set(a.owned_alloc)) for a in ancestors]
        self._loops.append({"ancestors": ancestors, "exits": []})
        try:
            self._check_block(body, inner_env, fn, ret_ty)
        finally:
            loop = self._loops.pop()
        keeps = not block_never_falls_through(body)
        if keeps:
            self._check_next_iteration(stmt, ancestors, before, fn, ret_ty, body, inner_env)
        # Después del loop se puede llegar (1) sin haber corrido
        # ninguna vuelta, (2) al terminar una vuelta (si el cuerpo llega a
        # su final) o (3) por cada `break`. Lo movido en cualquiera de esos
        # caminos queda movido (lo mismo que con las ramas de un if). Antes
        # solo contaba (2): `xs.push(d); while c { d = D {} }; print(d.a)`
        # pasaba el checker y, con c falso de entrada, el nativo leía d ya
        # liberada.
        states = [input_] + loop["exits"]
        if keeps:
            states.append([(set(a.moved), set(a.borrowed), set(a.owned_alloc)) for a in ancestors])
        for k, a in enumerate(ancestors):
            a.moved = set().union(*(est[k][0] for est in states))
            a.borrowed = set().union(*(est[k][1] for est in states))
            a.owned_alloc = set().union(*(est[k][2] for est in states))

    def _check_next_iteration(self, stmt, ancestors, before, fn, ret_ty=None, body=None, inner_env=None):
        """Lo que una vuelta deja movido es de afuera, así
        que la vuelta siguiente empieza con eso movido. Se sigue el estado de
        cada variable a lo largo del cuerpo con una segunda pasada que arranca
        con eso movido (la vuelta siguiente):
        - si la segunda pasada lo usa antes de darle otro valor, la vuelta
          siguiente lo usaría ya movido: error, en la línea donde lo usa
          (`for .. { xs.push(v) }`);
        - si le da otro valor antes de usarlo, cada vuelta mueve lo que le
          acaba de dar y está bien (`while c { v = nuevo(); xs.push(v) }`);
        - si en la primera pasada se movió solo en una rama de un `if`
          (movimiento condicional), cuántas vueltas lo mueven depende de los
          datos y dos de ellas lo moverían dos veces: también es un error, con
          un mensaje que dice cómo moverlo una sola vez (break, un Option, o
          darle otro valor en la misma rama)."""
        params = {pp.name for pp in fn.params} if fn is not None else set()
        # un campo movido ("v.x") sigue con la regla simple (error); la
        # segunda pasada es para variables enteras
        self._simple_loop_error(stmt, ancestors, before, params, only_fields=self._loop_pass is None and body is not None)
        new = {}
        for a, mv in zip(ancestors, before):
            for n in a.moved - mv:
                if "." in n or n in a.moved_by_payload:
                    continue
                new[n] = (id(a), n) in self._conditional_move
        if not new or body is None or self._loop_pass is not None:
            return
        # para el codegen: las variables de afuera que el cuerpo mueve (un nodo
        # que las nombra; sobrevive al renombre de nombres_c). Su dueña pasa a
        # depender de un flag en tiempo de ejecución durante el loop.
        stmt.moves_from_outside = [self._moved_where[n][0] for n in sorted(new)
                                if n in self._moved_where and isinstance(self._moved_where[n][0], Ident)]
        # la segunda pasada: misma cadena de ancestros, con lo nuevo movido
        saved = [(set(a.moved), set(a.borrowed), set(a.owned_alloc)) for a in ancestors]
        n_errors = len(self.errors)
        self._loop_pass = {"cond": {n for n, c in new.items() if c},
                        "always": {n for n, c in new.items() if not c},
                        "errors": [], "seen": set(), "loop": stmt}
        self._loops.append({"ancestors": ancestors, "exits": []})
        try:
            if isinstance(stmt, WhileStmt):
                self._infer(stmt.cond, inner_env.parent, fn, ret_ty)
            self._check_block(body, inner_env.child() if inner_env is not None else ancestors[0].child(), fn, ret_ty)
        finally:
            self._loops.pop()
            iteration = self._loop_pass
            self._loop_pass = None
            del self.errors[n_errors:]
            for a, (mv, br, oa) in zip(ancestors, saved):
                a.moved, a.borrowed, a.owned_alloc = mv, br, oa
        self.errors.extend(iteration["errors"])

    def _simple_loop_error(self, stmt, ancestors, before, params, only_fields=False):
        """La regla simple: lo que la vuelta deja movido es un error. Con `solo_campos`,
        solo para los campos movidos ("v.x"); las variables enteras las
        sigue la segunda pasada (_check_vuelta_siguiente)."""
        for a, mv in zip(ancestors, before):
            new = sorted(n for n in a.moved - mv
                            if (not only_fields or "." in n or n in a.moved_by_payload))
            for n in new:
                node, reason = self._moved_where.get(n.split(".")[0], (stmt, None))
                if node is None:
                    node = stmt
                where = ""
                if node is not stmt and getattr(stmt, "line", None):
                    where = tr(f" the loop on line {stmt.line}", f" del loop de la línea {stmt.line}")
                self._fail(
                    tr(f"'{n}' is moved here, inside{where}, but it is from outside: the "
                    f"next iteration would use it again already moved",
                        f"'{n}' se mueve acá, adentro{where}, pero es de afuera: la "
                    f"vuelta siguiente lo volvería a usar ya movido")
                    + (f" ({reason})." if reason else ".")
                    + tr(" It is fixed by moving it only once outside the loop, "
                    f"keeping a copy, or reassigning it before the iteration ends",
                        " Se arregla moviéndolo una sola vez fuera del loop, "
                    f"guardando una copia, o reasignándolo antes de terminar la vuelta"),
                    node,
                )
                a.moved.discard(n)  # un solo error por variable

    def _use_in_loop(self, name, expr):
        """En la segunda pasada de un loop, `nombre` se usa estando
        movido por la vuelta anterior. True si eso se resolvió acá (error de
        la vuelta, o comprobación en tiempo de ejecución) y el llamador no
        tiene que dar el error de siempre."""
        v = self._loop_pass
        if v is None:
            return False
        if name in v["cond"] or name in v["always"]:
            if name not in v["seen"]:
                v["seen"].add(name)
                node, reason = self._moved_where.get(name, (None, None))
                line = getattr(node, "line", None)
                loop_l = getattr(v["loop"], "line", None)
                of_loop = tr(f" the loop on line {loop_l}", f" del loop de la línea {loop_l}") if loop_l else ""
                if name in v["cond"]:
                    # se mueve solo en algunas vueltas (en una rama de un if): cuántas
                    # depende de los datos, y dos de esas vueltas lo moverían dos veces
                    where = tr(f"on line {line}", f"en la línea {line}") if line else tr("here", "acá")
                    v["errors"].append(TypeError_(
                        tr(f"'{name}' is moved {where}, inside{of_loop}, in only some iterations "
                           f"(inside an if), and a later iteration could move it again"
                           + (f" ({reason})." if reason else ".")
                           + " It is fixed by leaving the loop right after moving it (break), keeping it in "
                           f"an Option to take it out only once, or giving it another value in the same branch",
                           f"'{name}' se mueve {where}, adentro{of_loop}, solo en algunas vueltas "
                           f"(adentro de un if), y una vuelta siguiente podría volver a moverlo"
                           + (f" ({reason})." if reason else ".")
                           + " Se arregla saliendo del loop justo después de moverlo (break), guardándolo en "
                           f"un Option para sacarlo una sola vez, o dándole otro valor en la misma rama"),
                        getattr(node, "line", None) or getattr(expr, "line", None),
                        getattr(node, "col", None) if node is not None else getattr(expr, "col", None),
                        getattr(node, "source_file", None) if node is not None else getattr(expr, "source_file", None)))
                    return True
                if line is None or line == getattr(expr, "line", None):
                    # se mueve y se vuelve a usar en el mismo lugar (`xs.push(v)`)
                    text = (tr(f"'{name}' is moved here, inside{of_loop}, but it is from outside: the "
                             f"next iteration would use it again already moved",
                        f"'{name}' se mueve acá, adentro{of_loop}, pero es de afuera: la "
                             f"vuelta siguiente lo volvería a usar ya movido"))
                else:
                    text = (tr(f"'{name}' is moved on line {line}, inside{of_loop}, and in the "
                             f"next iteration it is used here before getting another value",
                        f"'{name}' se mueve en la línea {line}, adentro{of_loop}, y en la "
                             f"vuelta siguiente se usa acá antes de darle otro valor"))
                v["errors"].append(TypeError_(
                    text + (f" ({reason})." if reason else ".")
                    + tr(" It is fixed by moving it only once outside the loop, keeping a "
                    f"copy, or giving it another value before using it in each iteration",
                        " Se arregla moviéndolo una sola vez fuera del loop, guardando una "
                    f"copia, o dándole otro valor antes de usarlo en cada vuelta"),
                    getattr(expr, "line", None), getattr(expr, "col", None), getattr(expr, "source_file", None)))
            return True
        return False

    @staticmethod
    def _hint(expected, given):
        """La conversión que hay que escribir cuando un
        número no calza donde va (nunca se hace sola si puede perder algo)."""
        if expected is None or given is None:
            return ""
        pair = (expected.name, given.name)
        if given.name in (RESULT, OPTION_MARK) and given.args and given.args[0] == expected:
            return tr(f" (it is inside the {given.name}: take it out with '?' or with a match)",
                      f" (está adentro del {given.name}: se saca con '?' o con un match)")
        if pair == ("i32", "i64"):
            return tr(" (convert with to_i32(...), which panics if the value does not fit)",
                " (convierte con to_i32(...), que es un panic si el valor no cabe)")
        if pair == ("i32", "f64"):
            return tr(" (convert with to_i32(...), which truncates toward zero)",
                " (convierte con to_i32(...), que trunca hacia cero)")
        if pair == ("i64", "f64"):
            return tr(" (convert with to_i64(...), which truncates toward zero)",
                " (convierte con to_i64(...), que trunca hacia cero)")
        if pair == ("f64", "i64"):
            return tr(" (convert with to_f64(...); from i64 to f64 precision can be lost)",
                " (convierte con to_f64(...); de i64 a f64 se puede perder precisión)")
        if pair == ("f32", "f64"):
            return tr(" (convert with to_f32(...), which rounds to the nearest f32)",
                " (convierte con to_f32(...), que redondea al f32 más cercano)")
        if expected.name == "f32" and given.name in INTEGER_TYPES and not widens_to(given.name, "f32"):
            return (tr(" (convert with to_f32(...); an f32 stores exact integers only "
                    "up to 16777216)",
                " (convierte con to_f32(...); un f32 guarda enteros exactos solo "
                    "hasta 16777216)"))
        if expected.name == "f64" and given.name in ("i64", "u64"):
            return (tr(" (convert with to_f64(...); an f64 stores exact integers only "
                    "up to 9007199254740992)",
                " (convierte con to_f64(...); un f64 guarda enteros exactos solo "
                    "hasta 9007199254740992)"))
        if pair in (("i32", "f32"), ("i64", "f32")):
            return tr(f" (convert with to_{expected.name}(...), which truncates toward zero)",
                f" (convierte con to_{expected.name}(...), que trunca hacia cero)")
        if expected.name in UNSIGNED_TYPES and given.name in NUMERIC_TYPES:
            lo, hi = INT_RANGES[expected.name]
            truncates = tr(", and from a decimal it truncates toward zero",
                ", y de un decimal trunca hacia cero") if given.is_float() else ""
            return (tr(f" (convert with to_{expected.name}(...), which panics if the value is not "
                    f"between {lo} and {hi}{truncates})",
                f" (convierte con to_{expected.name}(...), que es un panic si el valor no "
                    f"está entre {lo} y {hi}{truncates})"))
        if expected.name in INTEGER_TYPES and given.name in INTEGER_TYPES and not widens_to(given.name, expected.name):
            # u32 donde va un i32, por ejemplo: puede no caber
            return tr(f" (convert with to_{expected.name}(...), which panics if the value does not fit)",
                f" (convierte con to_{expected.name}(...), que es un panic si el valor no cabe)")
        return ""

    # -- Array<T, N> (arrays.py): lo que un struct no tiene --
    def _infer_array_new(self, expr, expected_ty):
        """`array_new()`: el arreglo que se espera ahí, con todo en cero. Pasa a ser, en su lugar, un
        `[..]` marcado: un valor nuevo como cualquier otro para el resto del compilador."""
        if expr.args:
            self._fail(tr(f"array_new() takes no arguments, got {len(expr.args)}: the length is in the type, "
                          f"Array<T, N>",
                          f"array_new() no toma argumentos, se dieron {len(expr.args)}: el largo va en el tipo, "
                          f"Array<T, N>"), expr)
        if expected_ty is None or expected_ty.name not in self.arrays:
            got = "" if expected_ty is None else tr(f" (here a {expected_ty!r} is expected)",
                                                    f" (acá se espera un {expected_ty!r})")
            self._fail(tr(f"array_new() takes its type from where it goes{got}: annotate it "
                          f"(let v: Array<i32, 8> = array_new())",
                          f"array_new() toma su tipo de donde va{got}: anótalo "
                          f"(let v: Array<i32, 8> = array_new())"), expr)
            return expected_ty or T_I32
        where = {k: getattr(expr, k) for k in ("line", "col", "source_file") if k in expr.__dict__}
        promoted = expr.__dict__.get("hidden")
        expr.__dict__.clear()
        expr.__class__ = ArrayLit
        expr.__dict__.update(where)
        if promoted is not None:
            expr.hidden = promoted
        expr.elems = []
        elem = self.arrays[expected_ty.name][0]
        expr.elem_type = TypeAnn(elem.name)
        expr.array_type = TypeAnn(expected_ty.name)
        expr.array_zero = True
        return expected_ty

    def _check_array_index(self, index, idx_ty, obj_ty):
        """Un índice de un Array: i32 y, si se conoce al compilar, adentro."""
        if idx_ty != T_I32:
            self._fail(tr(f"the '[...]' index must be i32, got {idx_ty!r}{self._hint(T_I32, idx_ty)}",
                f"el índice de '[...]' debe ser i32, se dio {idx_ty!r}{self._hint(T_I32, idx_ty)}"), index)
            return
        n = self.arrays[obj_ty.name][1]
        value = _known_index(index)
        if value is not None and not 0 <= value < n:
            self._fail(tr(f"index out of range: {value}, and an {obj_ty!r} goes from 0 to {n - 1}",
                          f"índice fuera de rango: {value}, y un {obj_ty!r} va de 0 a {n - 1}"), index)

    def _infer_array_index(self, expr, obj_ty, idx_ty):
        elem, n = self.arrays[obj_ty.name]
        self._check_array_index(expr.index, idx_ty, obj_ty)
        if not Parser._is_place(expr.obj):
            self._fail(tr("'v[i]' works on an Array stored in a variable or in a field: "
                       "store the result first (`let v = ...`) and then index",
                "'v[i]' es sobre un Array guardado en una variable o en un campo: "
                       "guarda primero el resultado (`let v = ...`) y después indexa"), expr)
        elif elem.name not in SCALAR_TYPES and not getattr(expr, "_in_place", False):
            x = getattr(expr, "_for_x", None) or "v[i]"
            self._fail(tr(f"'{x}' of an {obj_ty!r} is a place, not a value: it is used as '{x}.field' or passed to "
                          f"an fn that receives it borrowed. For a copy, build another {elem!r} with its fields",
                          f"'{x}' de un {obj_ty!r} es un lugar, no un valor: se usa como '{x}.campo' o se pasa a "
                          f"una fn que lo recibe prestado. Para una copia, arma otro {elem!r} con sus campos"), expr)
        return elem

    def _infer_array_method(self, expr, obj_ty, env, fn, ret_ty):
        elem, n = self.arrays[obj_ty.name]
        if getattr(expr, "from_index", False):       # v[i] = x
            self._check_array_index(expr.args[0], self._infer(expr.args[0], env, fn, ret_ty), obj_ty)
            got = self._infer(expr.args[1], env, fn, ret_ty, expected_ty=elem)
            if not self._is_compatible(elem, got, expr.args[1]):
                self._fail(tr(f"'v[i] = ...' expects {elem!r}, got {got!r}{self._hint(elem, got)}",
                              f"'v[i] = ...' espera {elem!r}, se dio {got!r}{self._hint(elem, got)}"), expr.args[1])
            else:
                self._move_if_needed(expr.args[1], got, env)
            return T_VOID
        if expr.method == "len":
            if expr.args:
                self._fail(tr(f"'.len()' takes no arguments, got {len(expr.args)}",
                              f"'.len()' no toma argumentos, se dieron {len(expr.args)}"), expr)
            return T_I32
        self._fail(tr(f"an {obj_ty!r} has no '.{expr.method}()': it has 'v[i]', 'v[i] = x', 'v.len()' and "
                      f"'for x in v'. Its length never changes; if it has to, use a Vec",
                      f"un {obj_ty!r} no tiene '.{expr.method}()': tiene 'v[i]', 'v[i] = x', 'v.len()' y "
                      f"'for x in v'. Su largo no cambia nunca; si tiene que cambiar, usa un Vec"), expr)
        return elem

    def _fail_i64_f64(self, expr, l=None, r=None, what=None):
        """Dos números que no se mezclan solos: i64 con f64, o f32 con un entero."""
        what = what or f"'{expr.op}'"
        if l is not None and r is not None and "f32" in (l.name, r.name):
            integer = r.name if l.name == "f32" else l.name
            self._fail(
                tr(f"{what} between f32 and {integer}: convert the integer with to_f32() (an f32 "
                f"stores exact integers only up to 16777216)",
                    f"{what} entre f32 y {integer}: convierte el entero con to_f32() (un f32 "
                f"guarda enteros exactos solo hasta 16777216)"), expr)
            return
        if l is not None and r is not None and l.name in INTEGER_TYPES and r.name in INTEGER_TYPES:
            # u32 con i32: ninguno cabe entero en el otro; el que contiene a los
            # dos es i64. u64 con i32 o i64: no hay ninguno que contenga a los
            # dos (tarea 3.5), queda pasar uno al tipo del otro
            common = next((t for t in INTEGER_TYPES + ("f64",)
                          if all(x.name == t or widens_to(x.name, t) for x in (l, r))), None)
            if common is None:
                self._fail(
                    tr(f"{what} between {l.name} and {r.name}: neither converts to the other on its own, and there is no "
                    f"integer where both fit. Convert one to the other's type: "
                    f"to_{l.name}() or to_{r.name}() (they panic if the value does not fit)",
                        f"{what} entre {l.name} y {r.name}: ninguno pasa solo al otro, y no hay "
                    f"un entero donde quepan los dos. Convierte uno al tipo del otro: "
                    f"to_{l.name}() o to_{r.name}() (son un panic si el valor no cabe)"), expr)
                return
            self._fail(
                tr(f"{what} between {l.name} and {r.name}: neither converts to the other on its own (it might not "
                f"fit). Convert both with to_{common}(), or one to the other's type "
                f"(to_{l.name}() or to_{r.name}(), which panic if it does not fit)",
                    f"{what} entre {l.name} y {r.name}: ninguno pasa solo al otro (podría no "
                f"caber). Convierte los dos con to_{common}(), o uno al tipo del otro "
                f"(to_{l.name}() o to_{r.name}(), que son un panic si no cabe)"), expr)
            return
        self._fail(
            tr(f"{what} between i64 and f64: convert one of them with to_f64() or "
            f"to_i64() (from i64 to f64 precision can be lost)",
                f"{what} entre i64 y f64: convierte uno de los dos con to_f64() o "
            f"to_i64() (de i64 a f64 se puede perder precisión)"), expr)

    def _literal_to_type(self, expr, kind, beside=False):
        """Un número escrito toma el tipo que se espera o el de lo que tiene al
        lado, en los tipos de LITERAL_SE_ADAPTA (f32, u8, u32): si `expr` es uno,
        queda marcado y devuelve True. Para un entero (`b + 1` con b: u8), el
        número tiene que ser entero y caber; si no cabe es un error. Un decimal
        al lado de un u8 no se adapta (`b * 0.5` es f64)."""
        if kind == "f32":
            return self._literal_to_f32(expr)
        if _is_number(expr):
            v = expr.value
        elif (isinstance(expr, UnaryOp) and expr.op == "-" and _is_number(expr.expr)):
            v = -expr.expr.value
        else:
            return False
        if isinstance(v, float):
            return False
        if not int_literal_fits(v, kind) and int_literal_type(v) is not None:
            # (uno que no entra en ningún entero ya tuvo su error al inferirlo)
            lo, hi = INT_RANGES[kind]
            self._fail(tr(f"the number {_written(expr)} does not fit in a {kind} (it goes from {lo} to {hi})",
                f"el número {_written(expr)} no entra en un {kind} (va de {lo} a {hi})"), expr)
        expr.int_type = kind
        if isinstance(expr, UnaryOp):
            expr.expr.int_type = kind
            expr.folded_literal = v
        return True

    def _literal_to_f32(self, expr):
        """Un literal toma el tipo que se espera: si `expr` es un número escrito
        (`0.5`, `2`, `-1.5`), queda marcado como f32 con su valor ya redondeado
        (Node.lit_f32) y devuelve True. Uno entero tiene que caber exacto. Lo
        mismo una cuenta hecha solo de números escritos (`0.0416667 / 24.0`) o
        un if que da uno de ellos (`if c { 1.0 } else { 0.5 }`): cada número
        es f32 y la cuenta se hace en f32 (_f32_literal_parts)."""
        if _is_number(expr):
            v = expr.value
        elif (isinstance(expr, UnaryOp) and expr.op == "-" and _is_number(expr.expr)):
            v = -expr.expr.value
        else:
            parts = self._f32_literal_parts(expr)
            if not parts:
                return False
            for node in parts:
                if isinstance(node, IfExpr):
                    node.if_type = T_F32
                elif not isinstance(node, (BinOp, UnaryOp)) or (
                        isinstance(node, UnaryOp) and _is_number(node.expr)):
                    self._literal_to_f32(node)
                if hasattr(node, "seen_type"):
                    node.seen_type = T_F32    # if_expr.bajar anota con esto sus temporales
            return True
        r = f32_literal(v)
        if r is None:
            if isinstance(v, float):
                self._fail(tr(f"literal out of range: {v} does not fit in an f32 (the maximum "
                           f"is 3.4028235e+38)",
                    f"literal fuera de rango: {v} no entra en un f32 (el máximo "
                           f"es 3.4028235e+38)"), expr)
            else:
                self._fail(tr(f"the integer {v} cannot be written exactly as f32 (an f32 "
                           f"stores exact integers only up to 16777216)",
                    f"el entero {v} no se puede escribir exacto como f32 (un f32 "
                           f"guarda enteros exactos solo hasta 16777216)"), expr)
            r = 0.0
        expr.lit_f32 = r
        expr.int_type = None
        return True

    def _f32_literal_parts(self, expr):
        """Si `expr` es una cuenta (+ - * / %) o un if con valor hecho solo de números escritos, sus
        partes (los números, las cuentas y los if); si no, None. Una cuenta entre dos enteros no
        entra (`7 / 2` es 3 y no 3.5: pasarla a f32 cambiaría lo que vale)."""
        def ints_only(e):
            if _is_number(e):
                return not isinstance(e.value, float)
            if isinstance(e, UnaryOp) and e.op == "-":
                return ints_only(e.expr)
            if isinstance(e, BinOp):
                return ints_only(e.left) and ints_only(e.right)
            return False

        def parts(e):
            if _is_number(e) or (isinstance(e, UnaryOp) and e.op == "-" and _is_number(e.expr)):
                return [e]
            if isinstance(e, UnaryOp) and e.op == "-":
                inner = parts(e.expr)
                return inner + [e] if inner else None
            if isinstance(e, BinOp) and e.op in ("+", "-", "*", "/", "%"):
                if ints_only(e):
                    return None
                left, right = parts(e.left), parts(e.right)
                return left + right + [e] if left and right else None
            if isinstance(e, IfExpr):
                values = self._if_values(e)
                if not values:
                    return None
                out = []
                for v in values:
                    p = parts(v)
                    if not p:
                        return None
                    out += p
                return out + [e]
            return None
        if _is_number(expr) or (isinstance(expr, UnaryOp) and _is_number(expr.expr)):
            return None
        return parts(expr)

    def _if_gives_places(self, expr):
        """Cada rama de un if con valor termina en un lugar (una variable o un campo suyo): un if así
        puede prestar lo que da en vez de moverlo."""
        values = self._if_values(expr)
        if not values:
            return False
        for v in values:
            if isinstance(v, IfExpr):
                if not self._if_gives_places(v):
                    return False
                continue
            while isinstance(v, FieldAccess):
                v = v.obj
            if not isinstance(v, Ident):
                return False
        return True

    @staticmethod
    def _if_values(expr):
        """Las expresiones que da cada rama de un if con valor (las que terminan en panic no dan)."""
        out = []
        for block in (expr.then_block, expr.else_block):
            last = block.stmts[-1] if block is not None and block.stmts else None
            if isinstance(last, ExprStmt) and not is_panic_stmt(last):
                out.append(last.expr)
            elif last is None or not (is_panic_stmt(last) or isinstance(last, (ReturnStmt, BreakStmt))):
                return []
        return out

    def _array_elem_type(self, elems, kinds, inner):
        """El tipo de los elementos de `[a, b, c]` sin anotación: el de los que no son números
        escritos, y los números escritos toman ese tipo si se adaptan a él (`[0.0, x]` con x: f32 es
        un Vec<f32>, como `x * 0.5`); si no, se amplía como una cuenta (`[n, 2.5]` con n: i32 es f64)."""
        typed = [t for e, t in zip(elems, kinds) if not self._is_written_number(e)]
        if not typed or len(typed) == len(kinds):
            return inner
        base = typed[0]
        for t in typed[1:]:
            if base != t and base.is_numeric() and t.is_numeric() and numeric_mix_ok(base, t):
                base = numeric_result(base, t)
        for e, t in zip(elems, kinds):
            if not self._is_written_number(e) or t == base or not (base.is_numeric() and t.is_numeric()):
                continue
            decimal = isinstance(self._number_value(e), float)
            if base.name in LITERAL_ADAPTS and not (decimal and base.name != "f32"):
                continue      # se adapta al compararlo (_is_compatible)
            if numeric_mix_ok(base, t):
                base = numeric_result(base, t)
        return base

    def _is_written_number(self, e):
        return self._number_value(e) is not None or bool(self._f32_literal_parts(e))

    @staticmethod
    def _number_value(e):
        if _is_number(e):
            return e.value
        if isinstance(e, UnaryOp) and e.op == "-" and _is_number(e.expr):
            return -e.expr.value
        return None

    def _adjacent_literals(self, expr, l, r, kinds=LITERAL_ADAPTS):
        """En `a op b` con un lado de un tipo de `tipos` (de LITERAL_SE_ADAPTA:
        f32, u8) y el otro un número escrito, el número es de ese tipo (`x * 0.5`
        con x: f32 no se va a f64; `b + 1` con b: u8 es u8). Devuelve (l, r)."""
        if l.name in kinds and r != l and r.is_numeric() \
                and self._literal_to_type(expr.right, l.name, beside=True):
            return l, l
        if r.name in kinds and l != r and l.is_numeric() \
                and self._literal_to_type(expr.left, r.name, beside=True):
            return r, r
        return l, r

    def _numeric_result(self, expr, l, r):
        """Tipo de una cuenta entre dos números (ver numeric_result).
        Se anota en el nodo (tipo_int) cuando es entera: el intérprete y el
        nativo desbordan con el rango de ESE tipo."""
        ty = numeric_result(l, r)
        if ty is None:
            self._fail_i64_f64(expr, l, r)
            return T_F32 if "f32" in (l.name, r.name) else T_I64
        if ty.is_integer():
            expr.int_type = ty.name
        return ty

    def _is_compatible(self, expected: TypeAnn, actual: TypeAnn, expr=None) -> bool:
        if expected == actual:
            return True
        # Task<T> es cualquier tarea que da T: el handle de una tarea con nombre
        # (Task<T, a>, el que da spawn) pasa solo. Al revés no: Task<T, a>
        # promete cuál es la tarea.
        if (expected.name == TASK_MARK and actual.name == TASK_MARK
                and len(expected.args) == 1 and len(actual.args) >= 1
                and expected.args[0] == actual.args[0]):
            return True
        # i32 se puede usar donde se espera f64 (promoción numérica, como en la mayoría
        # de lenguajes de sistemas)
        if expected == T_I64 and actual == T_I32:
            # i32 -> i64 es una ampliación sin pérdida, como i32 -> f64.
            # C la hace sola; el intérprete marca el valor como i64 (para que
            # una cuenta posterior desborde en 64 bits y no en 32).
            if expr is not None:
                expr.promote_i64 = True
            return True
        if expected == T_F64 and actual == T_I32:
            # C convierte solo; el intérprete
            # guardaba el entero de Python en un lugar f64 (imprimía `0` en vez
            # de `0.0`, y una división posterior podía ser entera). Se marca
            # la expresión y el intérprete la convierte al evaluarla.
            if expr is not None:
                expr.promote_f64 = True
            return True
        if expected == T_F64 and actual == T_F32:
            # f32 -> f64 no pierde nada: todo f32 es exactamente un f64.
            if expr is not None:
                expr.promote_f64 = True
            return True
        if expected == T_F32 and actual in (T_F64, T_I32, T_I64) and expr is not None:
            # un número escrito toma el tipo que se espera (`let x: f32 = 0.5`)
            if self._literal_to_f32(expr):
                return True
        if (expected.name in LITERAL_ADAPTS and expected.name != "f32" and not expected.args
                and actual.name in ("i32", "i64") and expr is not None):
            # `let b: u8 = 200`: el número escrito es u8 (y tiene que caber)
            if self._literal_to_type(expr, expected.name):
                return True
        if (expected.name in ("i32", "i64") and actual == T_U64 and expr is not None
                and _int_literal_value(expr) is not None):
            # `let a: i64 = 18446744073709551615`: el número es u64 porque no cabe
            # en un i64 (tarea 3.5); sugerir to_i64(...) sería un panic seguro
            lo, hi = INT_RANGES[expected.name]
            self._fail(tr(f"the number {_written(expr)} does not fit in a {expected.name} (it goes from {lo} to "
                       f"{hi}); if it has to be this large and has no sign, the type is u64",
                f"el número {_written(expr)} no entra en un {expected.name} (va de {lo} a "
                       f"{hi}); si tiene que ser así de grande y no tiene signo, el tipo es u64"),
                       expr)
            return True
        if (expected == T_I32 and actual == T_I64 and expr is not None
                and _int_literal_value(expr) is not None):
            # `let a: i32 = 4294967295` (o 0xFFFFFFFF): el número no cabe. Antes el
            # mensaje sugería to_i32(...), que con ese número es un panic seguro.
            lo, hi = INT_RANGES["i32"]
            self._fail(tr(f"the number {_written(expr)} does not fit in an i32 (it goes from {lo} to {hi}); "
                       f"if it has to be this large, the type is i64 (or u32, if it has no sign)",
                f"el número {_written(expr)} no entra en un i32 (va de {lo} a {hi}); "
                       f"si tiene que ser así de grande, el tipo es i64 (o u32, si no tiene signo)"),
                       expr)
            return True
        if (expected.name in NUMERIC_TYPES and actual.name in NUMERIC_TYPES and not expected.args
                and not actual.args and widens_to(actual.name, expected.name)):
            # una ampliación que no pierde nada y que no está arriba (u8 -> i32,
            # i64, f32, f64): el intérprete convierte el valor al evaluarlo
            # (Node.promover_a); C la hace sola
            if expr is not None:
                expr.promote_to = expected.name
            return True
        # La misma ampliación adentro de un Some/Ok recién armado
        # (`let o: Option<i64> = Some(5)`, `return Ok(0)` en una fn -> Result<f64>):
        # lo que se amplía es el valor de adentro, y el Some/Ok toma el tipo
        # esperado (el codegen lo lee de la marca, ver Codegen.infer).
        # void tolera cualquier cosa que no se usa (permisivo a propósito en el prototipo)
        if expected == T_VOID:
            return True
        return False

    def _type_param_bound_ops(self, ty: TypeAnn, fn) -> set:
        """Si 'ty' es un parámetro de tipo abstracto
        de 'fn' (ej. 'T' dentro del cuerpo de 'fn sumar<T: Numeric>(...)')
        y ese parámetro declara un bound conocido (ver BOUND_OPS más
        arriba), devuelve el set de operadores binarios que ese bound
        habilita sobre él. Devuelve un set vacío en cualquier otro caso
        -- tipo concreto, parámetro sin bound, bound desconocido, o 'fn'
        sin 'type_params'/'type_bounds' (structs, o contextos sin cuerpo
        de función) -- en todos esos casos T sigue opaco. 'ty.args' no vacío también descarta el camino (un
        parámetro de tipo puro nunca lleva argumentos, ej. 'T' sí pero
        'Vec<T>' no es 'T' mismo)."""
        if fn is None or ty.args:
            return set()
        if ty.name not in getattr(fn, "type_params", ()):
            return set()
        bound = getattr(fn, "type_bounds", {}).get(ty.name)
        return BOUND_OPS.get(bound, set())

    def _takes_target_type(self, expr) -> bool:
        """Un valor cuyo tipo sale de donde va y no de sí mismo: `vec_new()`,
        `map_new()`, `chan_new()`, `None`, `[]`, o una variante de un enum
        genérico que no fija todas sus T (`Nada` de un Quizas<T>; la misma regla
        que el None, Paso 7c)."""
        if self._needs_expected_enum(expr):
            return True
        if (isinstance(expr, ArrayLit) and not expr.elems) or _is_array_new(expr):
            return True
        return isinstance(expr, Call) and mark_generic_new(expr) is not None

    def _bind_type_params(self, fty: TypeAnn, actual: TypeAnn, type_params, bindings, expr, fname) -> None:
        """Unifica el tipo declarado de un campo
        ('fty', puede mencionar un parámetro de tipo del struct como 'T',
        posiblemente anidado dentro de Vec<T>/Map<K,T>) contra 'actual'
        (el tipo ya inferido del valor real pasado en el StructLit),
        fijando bindings[T] cuando corresponde. Reemplaza el chequeo
        original (solo 'fty.name in type_params and not fty.args', es
        decir, únicamente un campo T puro) por una unificación recursiva
        sobre '.args' en paralelo -- así 'items: Vec<T>' con un valor
        real 'Vec<i32>' también fija T=i32, sin que Vec<T> tenga que
        aparecer como caso especial acá (mismo mecanismo sirve para
        cualquier contenedor genérico ya existente, Map<K,V> incluido).
        Un campo T puro es el caso base de esta recursión (fty.args vacío)."""
        if fty.name in type_params and not fty.args:
            if fty.name in bindings and bindings[fty.name] != actual:
                self._fail(
                    tr(f"'{expr.name}<{fty.name}>' inconsistent: the field '{fname}' "
                    f"gives {actual!r}, but another field with the same parameter "
                    f"'{fty.name}' already fixed {bindings[fty.name]!r}",
                        f"'{expr.name}<{fty.name}>' inconsistente: el campo '{fname}' "
                    f"da {actual!r}, pero otro campo con el mismo parámetro "
                    f"'{fty.name}' ya fijó {bindings[fty.name]!r}"),
                    expr,
                )
            else:
                bindings.setdefault(fty.name, actual)
            return
        if fty.args and actual.args and fty.name == actual.name and len(fty.args) == len(actual.args):
            for fa, aa in zip(fty.args, actual.args):
                self._bind_type_params(fa, aa, type_params, bindings, expr, fname)

    def _bind_fn_type_params(self, fty: TypeAnn, actual: TypeAnn, type_params, bindings, call_node, fname, target_name) -> None:
        """Gemelo de `_bind_type_params` (ver ahí, un
        poco más arriba) pero para un sitio de LLAMADA a una fn/task
        genérica en vez de un campo de StructLit -- mismo mecanismo de
        unificación recursiva (un parámetro 'T' puro, o anidado en
        Vec<T>/Map<K,T>, contra el tipo YA inferido del argumento real
        en ESTE call puntual). No se reusa `_bind_type_params` tal cual
        porque esa arma su mensaje de error con `expr.name` (el nombre
        de un StructLit) -- un `Call` no tiene `.name` (tiene `.callee`),
        así que reusarla haría un AttributeError apenas se disparara una
        inconsistencia real. Mismo motivo por el que codegen/ mantiene
        gemelos separados por concepto en vez de una sola función
        compartida entre StructLit/Call."""
        if fty.name in type_params and not fty.args:
            if fty.name in bindings and bindings[fty.name] != actual:
                self._fail(
                    tr(f"'{target_name}<{fty.name}>' inconsistent: the parameter "
                    f"'{fname}' gives {actual!r}, but another parameter with the same "
                    f"generic type '{fty.name}' already fixed {bindings[fty.name]!r}",
                        f"'{target_name}<{fty.name}>' inconsistente: el parámetro "
                    f"'{fname}' da {actual!r}, pero otro parámetro con el mismo "
                    f"tipo genérico '{fty.name}' ya fijó {bindings[fty.name]!r}"),
                    call_node,
                )
            else:
                bindings.setdefault(fty.name, actual)
            return
        if fty.args and actual.args and fty.name == actual.name and len(fty.args) == len(actual.args):
            for fa, aa in zip(fty.args, actual.args):
                self._bind_fn_type_params(fa, aa, type_params, bindings, call_node, fname, target_name)

    def _variants(self, enum):
        """[(variant, [types])] of an enum of the program or of the prelude
        (Option, Result: their match goes through EnumTag/EnumPayload, step
        6c.2). self.enums stays the program's own enums, which other rules
        look at."""
        if enum in self.enums:
            return self.enums[enum]
        return [(v.name, list(v.types)) for v in prelude.PRELUDE_ENUMS[enum].variants]

    def _enum_params(self, enum):
        if enum in self.enums:
            return self.enum_type_params.get(enum, [])
        return list(prelude.PRELUDE_ENUMS[enum].type_params) if enum in prelude.PRELUDE_ENUMS else []

    def _needs_expected_enum(self, expr) -> bool:
        """Una variante de un enum genérico cuyos datos no fijan todos sus T
        (`Nada`, o `Izq(1)` en un Par<A, B>): su tipo sale del lugar donde va."""
        if not _enum_new(expr):
            return False
        params = self._enum_params(expr.enum)
        if not params:
            return False
        kinds = dict(self._variants(expr.enum))[expr.variant]
        named = {p for t in kinds for p in params if self._mentions_type_param(t, [p])}
        return len(named) < len(params)

    def _mentions_type_param(self, ty: TypeAnn, type_params) -> bool:
        if ty.name in type_params and not ty.args:
            return True
        return any(self._mentions_type_param(a, type_params) for a in ty.args)

    def _substitute_type_params_list(self, ty: TypeAnn, type_params, bindings) -> TypeAnn:
        """Gemelo de `_substitute_type_params` (ver justo abajo) pero
        indexado por `type_params`/`bindings` directo en vez de derivar
        la lista de parámetros desde `self.struct_type_params[nombre]`
        -- una fn/task genérica no tiene una entrada en esa tabla (es
        solo para structs, ver `self.struct_type_params` en el
        constructor), así que no puede reusar `_substitute_type_params`
        tal cual. Un tipo sin binding (T que solo aparece en el retorno,
        nunca en ningún parámetro) se deja tal cual -- 'T' opaco, mismo
        default seguro que ya usa `_generic_struct_concrete_args` en
        codegen/ para ese caso."""
        if ty.name in type_params:
            return bindings.get(ty.name, ty)
        if ty.args:
            return TypeAnn(
                ty.name,
                [self._substitute_type_params_list(a, type_params, bindings) for a in ty.args],
            )
        return ty

    def _substitute_type_params(self, ty: TypeAnn, struct_name: str, concrete_args) -> TypeAnn:
        """Dado un TypeAnn tal como quedó guardado en
        self.structs[struct_name] (que puede mencionar un parámetro de tipo
        del struct, ej. 'T', posiblemente anidado como Option<T>/Vec<T>),
        sustituye cada parámetro por el argumento concreto que le
        corresponde por posición en concrete_args (mismo orden que
        self.struct_type_params[struct_name]). Para un struct no genérico
        (sin parámetros registrados) es una identidad barata. Recorre
        recursivamente .args por si el campo es a su vez un genérico
        anidado -- mismo patrón que usa _generic_c_type en codegen/."""
        params = self.struct_type_params.get(struct_name, [])
        if not params:
            return ty
        if ty.name in params:
            idx = params.index(ty.name)
            if idx < len(concrete_args):
                return concrete_args[idx]
            return ty
        if ty.args:
            return TypeAnn(
                ty.name,
                [self._substitute_type_params(a, struct_name, concrete_args) for a in ty.args],
            )
        return ty

    def _is_fresh_str_concat(self, expr, ty) -> bool:
        """True si `expr` (el lado derecho de un 'let') reserva un buffer
        de heap NUEVO para un str -- hoy dos formas reconocibles sin
        análisis interprocedural: un BinOp '+' cuyo resultado ya se
        infirió como str (A1, scar_str_concat() del lado de codegen), o
        un IndexExpr (s[i] -- scar_str_index() del lado de
        codegen, mismo motivo, otro buffer nuevo de un solo carácter).
        'let d = c' (un identificador, o una cadena de FieldAccess) NO es
        fresco aunque `c` ya sea dueña -- a propósito: es la misma regla
        que _let_creates_fresh_owner() en codegen/ ya aplica para
        struct/Vec/Map (un alias no hereda la propiedad, solo la sigue
        teniendo la variable original), y mantener las dos reglas
        idénticas es lo que evita que checker y codegen terminen en
        desacuerdo sobre quién es la dueña de cada valor. Un literal
        ('let d = "x"') tampoco es fresco: sigue siendo Copy de verdad,
        vive en el binario, no en el heap."""
        if isinstance(expr, IndexExpr):
            # s[i] reserva un str nuevo; v[i] de un Vec de números da un número
            return ty == T_STR
        if isinstance(expr, FieldAccess) and ty == T_STR:
            # Un campo str de un struct temporal
            # (`mk().s`, `E { .. }.s`) se saca de la raíz y queda fresco en
            # el codegen (_campo_de_temporal): quien lo recibe es su dueña,
            # así que moverlo y usarlo después es un error, igual que con
            # una concatenación. Gemelo de codegen._is_fresh_str_concat_expr.
            root = expr
            while isinstance(root, FieldAccess):
                root = root.obj
            return not isinstance(root, Ident)
        return isinstance(expr, BinOp) and expr.op == "+" and ty == T_STR

    def _is_fresh_try_str(self, expr, env, fn, ret_ty, resolve=None) -> bool:
        """Gemelo de `_is_fresh_str_concat`, para 'let x = algo?' cuyo
        `.value` desenvuelto es un str NUEVO -- mismo criterio que
        `_is_fresh_try_value` del lado de codegen/ (ver ahí el porqué
        completo). `Socket.read()`/`read_pipe()`/`File.read_all()` son
        las tres fuentes reconocidas: los tres devuelven un buffer nuevo,
        dueño único, sin alias en ningún otro lado -- misma pregunta que
        resuelve `_is_fresh_try_value`.

        A diferencia de codegen/, acá NO hace falta distinguir CON QUÉ
        se libera cada uno (`scar_free()` para Socket.read()/read_pipe(),
        `free()` de libc para File.read_all() -- ver
        `_try_needs_libc_free` allá): el checker no emite código, `mark_owned_alloc`
        es puro bookkeeping para decisiones de movimiento/copia (ver
        `is_owned_alloc` más abajo), no dispara ningún `free()` real,
        así que las tres fuentes son igual de "frescas" desde acá aunque
        codegen/ sí tenga que tratarlas distinto para no repetir el
        heap-buffer-overflow que ASan encontró en 30_file_io.scar.

        `Ok(x)?` no se asume fresco por default: `x` tiene que ser
        independientemente fresco (recursa sobre esta misma función y
        sobre `_is_fresh_str_concat`), igual que en codegen/.

        Además de `read_pipe()`, una llamada directa (`Call` de un `Ident`,
        no un `MethodCall`) a otra `fn`/`task` PROPIA cuenta como fresca si
        `_resolve_fresh_result_str_fns` ya la resolvió como tal
        (`self.fresh_result_str_fns`, poblado UNA vez antes de chequear
        ningún cuerpo -- ver check_program), con el mismo criterio que
        codegen/. Así `productor()?` pasado a `spawn`/`chan.send()` queda
        movido.

        Como en su gemelo de codegen/ (`_result_str_terminal_origin`),
        `self.fresh_result_str_fns`
        recién queda completo DESPUÉS de que `_resolve_fresh_result_str_
        fns` termina de resolver TODAS las fn -- así que si `productor`
        llama a OTRA fn `Result<str>` con `?` (`contar` llamando a
        `leer_texto`), en el momento en que se resuelve `contar` el
        nombre `leer_texto` todavía no está en `self.fresh_result_str_fns`
        (se está resolviendo en el mismo pre-pase). `resolve` (inyectado
        por `resolve_result_str_origins`, con su propio orden
        topológico + guarda de recursión) es justo el mecanismo para
        preguntar "¿y esta otra fn, ya resuelta o resoluble?" sin
        depender de ese orden -- opcional porque este método también se
        llama después, en el chequeo real de cada cuerpo (`_check_fn`),
        cuando `self.fresh_result_str_fns` ya está completo y no hace
        falta ningún `resolve`."""
        if not isinstance(expr, TryExpr):
            return False
        inner = expr.expr
        if isinstance(inner, Call) and isinstance(inner.callee, Ident):
            if inner.callee.name == "read_pipe" or inner.callee.name in self.fresh_result_str_fns:
                return True
            if resolve is not None:
                return bool(resolve(inner.callee.name))
            return False
        if isinstance(inner, MethodCall):
            obj_ty = self._infer(inner.obj, env, fn, ret_ty)
            if obj_ty.name == SOCKET_MARK and inner.method == "read":
                return True
            if obj_ty.name == FILE_MARK and inner.method == "read_all":
                return True
        return False

    def _is_ownable_inner(self, ty: TypeAnn) -> bool:
        """True si `ty` es un tipo cuyo valor vive en el heap detrás de un
        único puntero real -- struct de usuario o str. Son exactamente los
        dos casos en que scar_vec_get_*/scar_map_get_* (codegen/)
        devuelven el mismo puntero que sigue viviendo en el slot del
        contenedor, en vez de copiar (i32/f64/bool sí se copian tal
        cual -- ahí no hay nada que prestar, `.get()` es inofensivo). Un enum
        es como un struct (2.7)."""
        return self._is_compound(ty.name) or ty.name == "str"

    def _is_borrowing_get(self, expr, env, fn, ret_ty) -> bool:
        """True si `expr` es `.get()` sobre un Vec<T>/Map<K,V> con
        T/V ownable (ver _is_ownable_inner) -- el Option<T> que resulta
        envuelve un ALIAS al slot del contenedor, nunca una copia (gemelo,
        del lado del checker, de por qué `_let_creates_fresh_owner` en
        codegen/ excluye `.get()` a propósito de "fresco"). El
        contenedor original sigue siendo dueño de ese valor; la variable
        que este 'let'/'while let' declara no lo es, aunque el tipo
        estático (Struct, no-Copy) sugiera lo contrario."""
        if not (isinstance(expr, MethodCall) and expr.method == "get"):
            return False
        obj_ty = self._infer(expr.obj, env, fn, ret_ty)
        if obj_ty.name == VEC_MARK:
            inner = obj_ty.args[0] if obj_ty.args else T_I32
        elif obj_ty.name == MAP_MARK:
            inner = obj_ty.args[1] if len(obj_ty.args) > 1 else T_I32
        else:
            return False
        # get() sobre un Vec<Struct>/Map<K,Struct>
        # devuelve una COPIA propia en los dos backends (el codegen la hace
        # dueña: diseño A, {S}_clone), así que no es un préstamo y se puede
        # mover como cualquier valor propio. El resto (ej. Vec<str>) sigue
        # siendo un préstamo del slot.
        if self._is_compound(inner.name):
            return False
        return self._is_ownable_inner(inner)

    def _check_write_bytes(self, expr, arg_types, what):
        """`.write_bytes(v)` escribe los valores de un Vec<u8>, o de un
        Vec<i32> (cada uno tiene que estar en 0..255, si no es un panic), como
        bytes. El Vec se presta: sigue siendo de quien llama."""
        if len(arg_types) != 1 or arg_types[0] not in (TypeAnn(VEC_MARK, [T_U8]), TypeAnn(VEC_MARK, [T_I32])):
            self._fail(tr(f"{what}.write_bytes expects a Vec<u8>, or a Vec<i32> of bytes (0..255), got {arg_types}",
                f"{what}.write_bytes espera un Vec<u8>, o un Vec<i32> de bytes (0..255), se dio {arg_types}"), expr)

    def _check_comp_args(self, expr, arg_types, expected):
        """Los argumentos de un método de Shared: cuántos y de qué tipo (un
        literal entero se adapta a u64, como en un `let x: u64 = 5`)."""
        if len(arg_types) != len(expected):
            self._fail(
                tr(f"Shared.{expr.method}() expects {len(expected)} argument(s), "
                f"got {len(arg_types)}",
                    f"Shared.{expr.method}() espera {len(expected)} argumento(s), "
                f"se dio {len(arg_types)}"), expr)
            return
        for k, (esp, given) in enumerate(zip(expected, arg_types)):
            if not self._is_compatible(esp, given, expr.args[k]):
                what = tr("the index", "el índice") if esp == T_I32 else tr("the value", "el valor")
                self._fail(
                    tr(f"Shared.{expr.method}(): {what} must be {esp!r}, got {given!r}",
                        f"Shared.{expr.method}(): {what} debe ser {esp!r}, se dio {given!r}"),
                    expr.args[k])

    def _check_read_bytes(self, expr, arg_types, who):
        """`.read_bytes(n)` y `.read_u8(n)` sobre File/Socket, n: i32.
        Devuelven Result<Vec<i32>> / Result<Vec<u8>> con bytes 0..255 (ver
        interpreter.py)."""
        if len(arg_types) != 1 or arg_types[0] != T_I32:
            self._fail(tr(f"{who}.{expr.method} expects an i32 (number of bytes), got {arg_types}",
                f"{who}.{expr.method} espera un i32 (cantidad de bytes), se dio {arg_types}"), expr)

    def _field_moves(self, fexpr, actual, env, fn) -> bool:
        """True si guardar `fexpr` en un campo de un struct literal
        mueve su raíz -- exactamente cuando el codegen le transfiere la
        propiedad al struct (que después la libera). Antes no se movía
        nada, y `C { v: v }` dejaba seguir usando `v`: use-after-free si el
        struct se liberaba o se movía primero. Un valor Copy se copia (un
        `T` con cota Numeric siempre es un número), y un str que no es
        dueño lo copia el codegen al campo; un str dueño pasado por nombre
        sí se transfiere."""
        if actual is None:
            return False
        if actual.name == "str":
            return isinstance(fexpr, Ident) and env.is_owned_alloc(fexpr.name)
        if actual.is_copy() or self._type_param_bound_ops(actual, fn):
            return False
        return True

    def _first_use_after_move(self, name):
        """Un uso de algo movido se dice una vez por movida: los usos que siguen son el mismo error."""
        node = self._moved_where.get(name, (None, None))[0]
        key = (name, id(node) if node is not None else None)
        said = self.__dict__.setdefault("_moved_said", set())
        if key in said:
            return False
        said.add(key)
        return True

    def _moved_where_text(self, name):
        """". Se movió en la línea N: <motivo>" (o "" si no se sabe)."""
        node, reason = self._moved_where.get(name, (None, None))
        line = getattr(node, "line", None)
        if line is None:
            return ""
        s = tr(f". It was moved on line {line}", f". Se movió en la línea {line}")
        if reason:
            s += f": {reason}"
        return s

    def _move_if_needed(self, arg_expr, arg_ty, env):
        """Marca la raíz de arg_expr como movida si corresponde: se usa tanto para
        argumentos de 'spawn' como para 'chan.send()', porque ambos son vías por
        las que un valor cruza el límite de una tarea hacia un thread distinto —
        la misma regla de ownership aplica a las dos (ver la nota larga en
        SpawnExpr más abajo para el razonamiento completo).

        `arg_ty.is_copy()` alcanza para decidir esto en casi todos los casos
        (structs de usuario no son Copy, se mueven; i32/f64/bool sí lo son,
        se duplican) -- pero es una propiedad puramente del TIPO ESTÁTICO, y
        eso deja de alcanzar para 'str': is_copy() dice True siempre (str es
        primitivo), pero una variable puntual puede ser dueña de un buffer
        real de heap si viene de una concatenación (A1, ver
        _is_fresh_str_concat/owned_alloc en TypeEnv). Sin este segundo
        chequeo, 'spawn(move c)' o 'ch.send(c)' con esa `c` dejarían tanto al
        emisor como al thread nuevo con acceso al mismo puntero -- exactamente
        la carrera de datos que esta función existe para evitar en structs."""
        # el resultado de una fn que puede devolver su parámetro struct
        # k ES ese argumento (mismo objeto). Moverlo (guardarlo en una
        # variable, en un contenedor, mandarlo...) mueve el argumento: si
        # no, quedaban dos nombres para el mismo objeto y, al mover uno, el
        # otro apuntaba a un bloque ya soltado (use-after-free en el nativo).
        call = arg_expr
        while type(call).__name__ == "TryExpr":
            call = call.expr
        if isinstance(call, Call) and isinstance(call.callee, Ident):
            target = self.functions.get(call.callee.name)
            returned = getattr(self, "returned_params", {}).get(call.callee.name, ())
            if target is not None:
                for k in returned:
                    if k < len(call.args) and k < len(target.params):
                        p_ty = target.params[k].type_ann or T_I32
                        self._move_if_needed(call.args[k], p_ty, env)
        root_name = self._lvalue_root_name(arg_expr)
        if root_name is None:
            return
        if arg_ty.name in (CHAN_MARK, TASK_MARK, COMP_MARK, GPUVEC_MARK):
            return
        path_of = self._field_access_path(arg_expr) if isinstance(arg_expr, FieldAccess) else None
        if path_of is not None and not env.is_borrowed(root_name):
            if not arg_ty.is_copy():
                env.mark_moved_path(path_of)
                self._moved_where[root_name] = (arg_expr, self._move_reason)
                # `Some(s)` ligado de o (un match o un while let, que es un match):
                # s es el CONTENIDO de o, así que sacarle un campo saca ese campo
                # de adentro de o, y o queda movida: si no, el intérprete veía el
                # mismo Vec en o y en el destino (un alias invisible) y el nativo
                # lo liberaba dos veces, al soltar el destino y al soltar o (bug 3
                # de ajedrez-scar). Un loop que vuelve a leer o es un error, como
                # con cualquier variable de afuera movida en el cuerpo.
                src = env.payload_source(root_name)
                if src is not None:
                    type_src, name_src = src
                    if type_src == "var":
                        env.mark_moved(name_src)
                    else:
                        env.mark_moved_path(name_src)
                    self._moved_where[name_src.split(".")[0]] = (arg_expr, self._move_reason)
            return
        # Un préstamo (ver `borrowed`/`_is_borrowing_get`) nunca
        # puede "moverse" -- moverlo transferiría la propiedad a un
        # SEGUNDO dueño (la task, el chan, el Vec/Map destino) mientras el
        # Vec/Map original de donde salió sigue siendo el primero, mismo
        # puntero en los dos lados. Antes esto compilaba silencioso y
        # reventaba en runtime (snake_complete.scar, ASan "Freed heap
        # region"); ahora es un error de compilación, igual que cualquier
        # otro uso indebido que este checker ya rechaza.
        if env.is_borrowed(root_name) and (env.payload_source(root_name) or ("",))[0] == "element":
            self._fail(
                tr(f"cannot take '{root_name}': it is data of an element of a Vec (the Vec "
                   f"is still its owner, and taking it would leave a hole in the element). "
                   f"To take it, take the whole element out with v.replace(i, other) and "
                   f"match on that, or use v.get(i) for a copy",
                   f"no se puede llevar '{root_name}': es un dato de un elemento de un Vec (el "
                   f"Vec sigue siendo su dueño, y llevárselo dejaría un hueco en el elemento). "
                   f"Para llevártelo, saca el elemento entero con v.replace(i, otro) y haz el "
                   f"match sobre eso, o usa v.get(i) para una copia"),
                arg_expr,
            )
            return
        if env.is_borrowed(root_name):
            self._fail(
                tr(f"cannot move '{root_name}': it is a borrow from .get() "
                f"on a Vec/Map (the original container is still its "
                f"owner), not an owned value that can be passed to spawn/"
                f".push()/.set()/chan.send()/an assignment/return. To "
                f"hand it over, take it out of the container: from a Vec with .pop() or "
                f".replace(i, other), from a Map with .remove(k)",
                    f"no se puede mover '{root_name}': es un préstamo de .get() "
                f"sobre un Vec/Map (el contenedor original sigue siendo su "
                f"dueño), no un valor propio que se pueda pasar a spawn/"
                f".push()/.set()/chan.send()/una asignación/return. Para "
                f"entregarlo, sácalo del contenedor: de un Vec con .pop() o "
                f".replace(i, otro), de un Map con .remove(k)"),
                arg_expr,
            )
            return
        if not arg_ty.is_copy() or (arg_ty.name == "str" and env.is_owned_alloc(root_name)):
            main_source = env.payload_source(root_name)
            if not env.is_moved(root_name):
                # moverla otra vez ya es el error de usarla movida: dice dónde se movió primero
                self._moved_where[root_name] = (arg_expr, self._move_reason)
            env.mark_moved(root_name)
            if main_source is not None and env.is_enum_payload(root_name):
                # el valor del match queda movido aquí (ver dato_de_enum)
                reason = self._move_reason or tr(f"it took '{root_name}', data of its own",
                    f"se llevó '{root_name}', un dato suyo")
                self._moved_where[main_source[1].split(".")[0]] = (arg_expr, reason)

    @staticmethod
    def _method_expected(obj_ty: TypeAnn, method_name: str) -> list:
        """El tipo esperado de cada argumento de un método que guarda
        un valor (push/set/replace de Vec, set de Map, send de Chan). Sin
        tipo esperado (None) en lo demás."""
        args = obj_ty.args or []
        if obj_ty.name == VEC_MARK and args:
            if method_name == "push":
                return [args[0]]
            if method_name in ("set", "replace"):
                return [T_I32, args[0]]
        if obj_ty.name == MAP_MARK and len(args) > 1 and method_name == "set":
            return [args[0], args[1]]
        if obj_ty.name == CHAN_MARK and args and method_name == "send":
            return [args[0]]
        if obj_ty.name == GPU_MARK and method_name in Checker._GPU_METHODS:
            # un literal se adapta: g.upload([1.0, 2.0]) es un Vec<f32>
            return list(Checker._GPU_METHODS[method_name][0])
        if obj_ty.name == COMP_MARK:
            # un literal se adapta: t.set(i, 7) sin escribir el 7 como u64
            return {"set": [T_I32, T_U64], "get": [T_I32], "prefetch": [T_I32],
                    "set_pair": [T_I32, T_U64, T_U64], "find_pair": [T_I32, T_U64]}.get(method_name, [])
        return []

    def _infer(self, expr, env: TypeEnv, fn: FnDecl, ret_ty: TypeAnn, expected_ty: TypeAnn = None,
               without_value_ok: bool = False) -> TypeAnn:
        known = expr.__dict__.pop("_receiver_type", None) if hasattr(expr, "__dict__") else None
        if known is not None:
            # the receiver of a method, already looked at (_method_call)
            return known
        errors_before = len(self.errors)
        ty = self._infer_node(expr, env, fn, ret_ty, expected_ty)
        if self._lend_types is not None:
            self._lend_types[id(expr)] = (expr, ty)   # (con el nodo, para que su id no se repita)
        # (un if que da valor ya dice él mismo por qué no da ninguno)
        if ty == T_VOID and not without_value_ok and not isinstance(expr, IfExpr):
            # Algo que no devuelve nada (una fn sin retorno, v.push(x), print)
            # solo puede ir solo, como sentencia. Usado como valor, el
            # intérprete imprimía None y el binario no compilaba.
            self._fail(tr(f"{self._gives_no_value(expr)} returns nothing: it cannot be used as a "
                       "value (it goes alone, on its own line)",
                f"{self._gives_no_value(expr)} no devuelve nada: no se puede usar como "
                       "valor (va solo, en su propia línea)"), expr)
        if fn is not None and fn.is_gpu and ty is not None and ty != T_VOID and len(self.errors) == errors_before:
            # (si la expresión ya dio un error, su tipo es el de repuesto: no se dice nada más de él)
            self._gpu_value_ok(expr, ty)
        if isinstance(expr, FieldAccess):
            expr.place_type = ty        # ver _revisar_orden_de_lugares
        if self._register_types:
            # if_expr.bajar anota con esto los temporales
            # que saca para no cambiar el orden de evaluación
            expr.seen_type = ty
        return ty

    def _gpu_value_ok(self, expr, ty):
        """Un valor adentro de una gpu fn: de los tipos que tiene la tarjeta. (Un decimal escrito solo
        es f64 hasta que se adapta a lo que tiene al lado: lo mira quien lo usa.)"""
        if ty.name == GPUVEC_MARK or gpu_fn.type_ok(ty, self) or getattr(expr, "_gpu_said", False):
            return
        if isinstance(expr, NumLit) or (isinstance(expr, UnaryOp) and isinstance(expr.expr, NumLit)):
            return
        if isinstance(expr, (SliceExpr, IfExpr)) or (isinstance(expr, Ident) and expr.name in self._gpu_views):
            # el pedazo de un `for x in v` (ya se miró `v`), o un if con valor: avisa el `let` que lo
            # guarda o el lugar donde va
            return
        if ty == T_F64:
            self._gpu_f64(expr)
            return
        expr._gpu_said = True
        self._fail(tr(f"in a gpu fn there is no {ty!r}", f"en una gpu fn no hay {ty!r}"), expr)

    def _gpu_f64(self, expr):
        if getattr(expr, "_gpu_said", False):
            return
        expr._gpu_said = True
        self._fail(tr("in a gpu fn there is no f64: write it as f32 (to_f32(x), or 'let x: f32 = 0.5')",
                      "en una gpu fn no hay f64: escríbelo como f32 (to_f32(x), o 'let x: f32 = 0.5')"), expr)

    def _infer_launch(self, expr, env, fn, ret_ty):
        """g.launch(f, n, args...): corre la gpu fn `f` para i = 0..n-1. No da nada, como un producto:
        se ve en el próximo download o wait."""
        expr.gpu_call = True
        if fn is not None and fn.is_gpu:
            self._fail(tr("a launch cannot go inside a gpu fn", "un launch no puede ir adentro de una gpu fn"), expr)
            return T_VOID
        if len(expr.args) < 2 or not isinstance(expr.args[0], Ident):
            self._fail(tr("gpu.launch says which gpu fn, how many times and its arguments: g.launch(f, n, v, 2.0)",
                          "gpu.launch dice qué gpu fn, cuántas veces y sus argumentos: g.launch(f, n, v, 2.0)"), expr)
            return T_VOID
        name = expr.args[0].name
        target = self.functions.get(name)
        if target is None or not target.is_gpu:
            self._fail(tr(f"gpu.launch: '{name}' is not a gpu fn (it is declared with 'gpu fn {name}(i: i32, ...)')",
                          f"gpu.launch: '{name}' no es una gpu fn (se declara con 'gpu fn {name}(i: i32, ...)')"),
                       expr.args[0])
            return T_VOID
        params = target.params
        if not params or (params[0].type_ann or T_I32) != T_I32:
            self._fail(tr(f"gpu.launch: the first parameter of '{name}' has to be the turn, i: i32",
                          f"gpu.launch: el primer parámetro de '{name}' tiene que ser la vuelta, i: i32"), expr)
            return T_VOID
        if target.return_type is not None and target.return_type != T_VOID:
            self._fail(tr(f"gpu.launch: '{name}' returns {target.return_type!r}, and what is launched returns nothing: "
                          f"it writes in a GpuVec",
                          f"gpu.launch: '{name}' devuelve {target.return_type!r}, y lo que se lanza no devuelve nada: "
                          f"escribe en un GpuVec"), expr)
        if not any(p.type_ann is not None and p.type_ann.name == GPUVEC_MARK for p in params):
            self._fail(tr(f"gpu.launch: '{name}' receives no GpuVec: nothing of what it does would be seen",
                          f"gpu.launch: '{name}' no recibe ningún GpuVec: no se vería nada de lo que hace"), expr)
        n_ty = self._infer(expr.args[1], env, fn, ret_ty, expected_ty=T_I32)
        if n_ty != T_I32:
            self._fail(tr(f"gpu.launch: how many times is an i32, got {n_ty!r}",
                          f"gpu.launch: cuántas veces es un i32, se dio {n_ty!r}"), expr.args[1])
        given = expr.args[2:]
        if len(given) != len(params) - 1:
            want = ", ".join(f"{p.name}: {p.type_ann or T_I32!r}" for p in params[1:])
            self._fail(tr(f"gpu.launch: after how many times, '{name}' takes {len(params) - 1} argument(s) ({want}), "
                          f"got {len(given)}",
                          f"gpu.launch: después de cuántas veces, '{name}' lleva {len(params) - 1} argumento(s) "
                          f"({want}), se dieron {len(given)}"), expr)
            return T_VOID
        for p, a in zip(params[1:], given):
            want = p.type_ann or T_I32
            if isinstance(a, (IndexExpr, FieldAccess)) and (want.name in self.structs):
                a._in_place = True          # se copia a la tarjeta: nadie se lo lleva
            got = self._infer(a, env, fn, ret_ty, expected_ty=want)
            if not self._is_compatible(want, got, a):
                self._fail(tr(f"gpu.launch: '{p.name}' of '{name}' is {want!r}, got {got!r}{self._hint(want, got)}",
                              f"gpu.launch: '{p.name}' de '{name}' es {want!r}, se dio {got!r}{self._hint(want, got)}"),
                           a)
        return T_VOID

    def _gpuvec_place(self, expr, obj_ty, fn):
        """El elemento de `v[i]` sobre un GpuVec: solo adentro de una gpu fn (afuera está en la tarjeta)."""
        if fn is None or not fn.is_gpu:
            self._fail(tr("a GpuVec is on the card: its elements are read and written in a gpu fn, or are brought "
                          "with g.download(v)",
                          "un GpuVec está en la tarjeta: sus elementos se leen y se escriben en una gpu fn, o se "
                          "traen con g.download(v)"), expr)
        return obj_ty.args[0]

    @staticmethod
    def _gives_no_value(node):
        if isinstance(node, MethodCall):
            return f"'.{node.method}()'"
        if isinstance(node, Call):
            name = node.callee if isinstance(node.callee, str) else getattr(node.callee, "name", None)
            if name:
                return f"'{name}()'"
        return "esto"

    def _gpu_fn_for_cpu(self, target):
        """Una gpu fn que una fn común puede llamar: recibe y devuelve solo números, bool o structs de eso
        (como las que se pasan a un launch). Con un GpuVec no: acá nadie cuida los choques ni espera a la
        tarjeta. Corre el mismo C que usa un launch sin tarjeta: da los mismos bits."""
        def plain(ty, seen=()):
            if ty is None or ty.name in seen:
                return ty is None
            if ty.name in SCALAR_TYPES:
                return True
            fields = self.structs.get(ty.name)
            return (fields is not None and not ty.args and ty.name not in self.arrays
                    and all(plain(f, seen + (ty.name,)) for f in fields.values()))
        return (all(plain(p.type_ann) for p in target.params)
                and (target.return_type is None or plain(target.return_type))
                and all(self._gpu_fn_for_cpu(self.functions[c]) for c in self._gpu_callees(target)
                        if c in self.functions and c != target.name))

    def _gpu_callees(self, target):
        """Las gpu fn que llama `target` (una gpu fn no recursa: no hay ciclos)."""
        out = set()
        stack = [target.body]
        while stack:
            n = stack.pop()
            if isinstance(n, Call) and isinstance(n.callee, Ident):
                callee = self.functions.get(n.callee.name)
                if callee is not None and callee.is_gpu:
                    out.add(n.callee.name)
            if isinstance(n, (Node, list, tuple, dict)):
                stack.extend(x for x in child_nodes(n) if isinstance(x, (Node, list, tuple, dict)))
        return out

    def _infer_node(self, expr, env: TypeEnv, fn: FnDecl, ret_ty: TypeAnn, expected_ty: TypeAnn = None) -> TypeAnn:
        if isinstance(expr, ConstTable):
            return TypeAnn(self.tables[expr.name].name)
        if isinstance(expr, (Call, Ident)) and not (fn is not None and fn.is_gpu):
            name = expr.name if isinstance(expr, Ident) else getattr(expr.callee, "name", None)
            target = self.functions.get(name)
            if (target is not None and target.is_gpu and env._owner(name) is None
                    and not (isinstance(expr, Call) and self._gpu_fn_for_cpu(target))):
                if isinstance(expr, Call):
                    self._fail(tr(f"'{name}' is a gpu fn that touches a GpuVec (or takes or gives something that is not a "
                                  f"number, bool or a struct of those): it runs with g.launch({name}, n, ...), or from "
                                  f"another gpu fn. Out here nobody checks the clashes nor waits for the card",
                                  f"'{name}' es una gpu fn que toca un GpuVec (o recibe o da algo que no es un número, "
                                  f"bool o un struct de eso): corre con g.launch({name}, n, ...), o desde otra gpu fn. "
                                  f"Acá afuera nadie revisa los choques ni espera a la tarjeta"), expr)
                else:
                    self._fail(tr(f"'{name}' is a gpu fn: it is called, or it runs with g.launch({name}, n, ...)",
                                  f"'{name}' es una gpu fn: se llama, o corre con g.launch({name}, n, ...)"), expr)
                return target.return_type or T_I32
        if _is_array_new(expr):
            return self._infer_array_new(expr, expected_ty)
        if expected_ty is not None and isinstance(expr, Call):
            # vec_new()/map_new()/chan_new() toman su T de donde van (el
            # campo de un struct literal, un parámetro, un return), no solo
            # de la anotación de un `let`: `Caja { items: vec_new() }` con
            # `items: Vec<P>` es un Vec<P>.
            mark = mark_generic_new(expr)
            if mark is not None and expected_ty.name == mark and expected_ty.args:
                self._infer(expr, env, fn, ret_ty)  # valida los argumentos
                return expected_ty
        if expr.const_ty is not None:
            return TypeAnn(expr.const_ty.name)   # el valor de una constante, con su tipo
        if isinstance(expr, NumLit):
            if isinstance(expr.value, float):
                return T_F64
            # Un literal entero es i32 si cabe y si no i64. Uno
            # que no entra en ningún entero no se acepta (el nativo lo
            # truncaría en silencio). El i64 más chico
            # (-9223372036854775808) solo se escribe detrás de un '-': lo
            # resuelve la rama de UnaryOp.
            ty = int_literal_type(expr.value)
            if ty is None:
                real = "" if expr.written else (tr(f"; if it is a real number, write it as f64: "
                                                f"{expr.value}.0",
                    f"; si es un número real, escríbelo como f64: "
                                                f"{expr.value}.0"))
                self._fail(
                    tr(f"integer literal out of range: {_written(expr)} does not fit in any "
                    f"integer (the largest is u64, up to 18446744073709551615){real}",
                        f"literal entero fuera de rango: {_written(expr)} no entra en ningún "
                    f"entero (el más grande es el u64, hasta 18446744073709551615){real}"), expr)
                ty = T_I64
            expr.int_type = ty.name
            return ty
        if isinstance(expr, StrLit):
            return T_STR
        if isinstance(expr, BoolLit):
            return T_BOOL
        if isinstance(expr, Ident):
            if (env.is_moved(expr.name) and not self._use_in_loop(expr.name, expr)
                    and self._first_use_after_move(expr.name)):
                where = self._moved_where_text(expr.name)
                self._fail(
                    tr(f"use of '{expr.name}' after it was moved: what received it is its owner "
                       f"now, and '{expr.name}' can no longer be used",
                       f"uso de '{expr.name}' después de haber sido movida: lo que la recibió es "
                       f"ahora su dueño, y '{expr.name}' ya no se puede usar")
                    + (where or tr(" (a value moves when it goes to a task or a channel, into a "
                                   "container, or to another variable with 'let'/'=')",
                                   " (un valor se mueve cuando va a una tarea o un canal, a un "
                                   "contenedor, o a otra variable con 'let'/'=')")),
                    expr,
                )
            loose = env.moved_paths_under(expr.name)
            if loose:
                self._fail(
                    tr(f"use of '{expr.name}' after moving '{loose[0]}' "
                    f"-- reassign that field before using the whole '{expr.name}'",
                        f"uso de '{expr.name}' después de haber movido '{loose[0]}' "
                    f"-- reasigna ese campo antes de usar '{expr.name}' entero")
                    + self._moved_where_text(expr.name),
                    expr,
                )
            try:
                return env.get(expr.name, expr)
            except TypeError_:
                # Valor función sin captura: 'expr.name' no es una variable
                # -- antes de darlo por no declarado (el error que 'env.get'
                # ya iba a lanzar), probar si es el nombre de una 'fn'
                # top-level ya declarada. Dos guardas, necesarias porque
                # self.functions
                # mezcla 'fn' y 'task' bajo el mismo dict: una 'task' no es
                # un valor función válido (no encaja en 'fn(T)->U', corre en
                # otro hilo vía spawn/TaskHandle), y una fn GENÉRICA tampoco
                # (sus params/return_type todavía tienen TypeAnn("T") sin
                # resolver -- construir un FN_MARK con eso no significa nada
                # fuera de una instanciación concreta). Si ninguna coincide,
                # re-lanza exactamente el error original: ningún cambio de
                # comportamiento para un nombre que de verdad no está
                # declarado en ningún lado.
                target = self.functions.get(expr.name)
                if target is not None and not target.is_task and not target.type_params:
                    param_types = [p.type_ann or T_I32 for p in target.params]
                    ret_type = target.return_type or T_VOID
                    self._check_fn_value_contract(expr, target)
                    return TypeAnn(FN_MARK, param_types + [ret_type])
                raise

        if isinstance(expr, UnaryOp):
            if (expr.op == "-" and _is_number(expr.expr)
                    and not isinstance(expr.expr.value, float)):
                # `-N` con N literal se pliega a un solo literal
                # negativo, con su tipo propio: -2147483648 es i32 (aunque
                # 2147483648 solo cabe en i64) y -9223372036854775808 es i64.
                v = -expr.expr.value
                ty = int_literal_type(v)
                if ty is None:
                    self._fail(
                        tr(f"integer literal out of range: {_written(expr)} does not fit in an i64 (it goes from "
                        f"-9223372036854775808 to 9223372036854775807)",
                            f"literal entero fuera de rango: {_written(expr)} no entra en un i64 (va de "
                        f"-9223372036854775808 a 9223372036854775807)"), expr)
                    ty = T_I64
                expr.folded_literal = v
                expr.int_type = ty.name
                expr.expr.int_type = ty.name
                return ty
            ty = self._infer(expr.expr, env, fn, ret_ty)
            if expr.op == "-":
                if not ty.is_numeric():
                    self._fail(tr(f"unary operator '-' requires a number, got {ty!r}",
                        f"operador unario '-' requiere numérico, se dio {ty!r}"), expr)
                if ty.name in UNSIGNED_TYPES:
                    # el entero con signo donde cabe entero (u8 -> i32, u32 -> i64); un
                    # u64 no cabe entero en ninguno: to_i64, que revisa
                    signed_ = next((t for t in INTEGER_TYPES if t not in UNSIGNED_TYPES and widens_to(ty.name, t)), None)
                    checks = "" if signed_ else tr(" (it panics if x goes past 9223372036854775807)",
                        " (es un panic si x pasa de 9223372036854775807)")
                    self._fail(tr(f"a {ty.name} has no sign: '-x' does not exist. To subtract, 'a - b' "
                               f"(it panics if the result is below 0), or convert first: "
                               f"'-to_{signed_ or 'i64'}(x)'{checks}",
                        f"un {ty.name} no tiene signo: '-x' no existe. Para restar, 'a - b' "
                               f"(es un panic si da menos que 0), o convierte antes: "
                               f"'-to_{signed_ or 'i64'}(x)'{checks}"), expr)
                    return ty
                if ty.is_integer():
                    expr.int_type = ty.name
                return ty
            if expr.op == "not":
                if ty != T_BOOL:
                    self._fail(tr(f"operator 'not' requires bool, got {ty!r}",
                        f"operador 'not' requiere bool, se dio {ty!r}"), expr)
                return T_BOOL

        if isinstance(expr, BinOp):
            l = self._infer(expr.left, env, fn, ret_ty)
            r = self._infer(expr.right, env, fn, ret_ty)
            if expr.op in ("+", "-", "*", "/", "%", "==", "!=", "<", ">", "<=", ">="):
                l, r = self._adjacent_literals(expr, l, r)
            if fn is not None and fn.is_gpu and T_F64 in (l, r) and not (
                    isinstance(expr.left, NumLit) and isinstance(expr.right, NumLit)):
                # `i * 0.1` o `i < 1.5`: el decimal hace que la cuenta sea de f64, y la tarjeta no tiene
                self._gpu_f64(expr)
                return T_BOOL if expr.op in ("==", "!=", "<", ">", "<=", ">=") else T_F32
            if expr.op in ("and", "or"):
                if l != T_BOOL or r != T_BOOL:
                    self._fail(tr(f"'{expr.op}' requires bool on both sides, got {l!r} and {r!r}",
                        f"'{expr.op}' requiere bool a ambos lados, se dio {l!r} y {r!r}"), expr)
                return T_BOOL
            if expr.op in ("&", "|", "^"):
                # `b & 15` con b: u8 es u8; al lado de un f32 el número no cambia
                # (los bits no son de decimales, y el error dice lo que se escribió)
                l, r = self._adjacent_literals(expr, l, r, _INT_LITERAL_ADAPTS)
            if expr.op in ("&", "|", "^", "<<", ">>"):
                # Operadores de bits: solo enteros, sin mezcla con
                # f64 -- operan en complemento a dos, igual en los dos
                # backends. Para bool están and/or/not. También i64;
                # & | ^ con un i32 y un i64 dan i64; un corrimiento tiene el
                # tipo de la izquierda (la cantidad puede ser i32 o i64).
                if not (l.is_integer() and r.is_integer()):
                    self._fail(tr(f"'{expr.op}' requires integers ({_or_list(INTEGER_TYPES)}) on both sides, got {l!r} and {r!r}",
                        f"'{expr.op}' requiere enteros ({_or_list(INTEGER_TYPES)}) a ambos lados, se dio {l!r} y {r!r}"), expr)
                    return T_I32
                ty = l if expr.op in ("<<", ">>") else numeric_result(l, r)
                if ty is None:
                    # (antes se caía el checker con un AttributeError)
                    self._fail(tr(f"'{expr.op}' with {l!r} and {r!r}: both sides must be the same integer",
                        f"'{expr.op}' con {l!r} y {r!r}: los dos lados tienen que ser del mismo entero"), expr)
                    return T_I32
                expr.int_type = ty.name
                return ty
            if expr.op in ("==", "!="):
                if l.name in self.enums or r.name in self.enums:
                    enum = l.name if l.name in self.enums else r.name
                    self._fail(tr(f"an enum is not compared with '{expr.op}' ('{enum}'): to know "
                               f"which variant it is, use match",
                        f"un enum no se compara con '{expr.op}' ('{enum}'): para saber "
                               f"qué variante es, usa match"), expr)
                    return T_BOOL
                if l.name in self.arrays or r.name in self.arrays:
                    arr = l if l.name in self.arrays else r
                    self._fail(tr(f"an {arr!r} is not compared whole with '{expr.op}' (yet): compare its elements in a for",
                                  f"un {arr!r} no se compara entero con '{expr.op}' (todavía): compara sus elementos "
                                  f"en un for"), expr)
                    return T_BOOL
                if not self._is_compatible(l, r) and not self._is_compatible(r, l):
                    self._fail(tr(f"comparison between incompatible types: {l!r} vs {r!r}",
                        f"comparación entre tipos incompatibles: {l!r} vs {r!r}"), expr)
                    return T_BOOL
                # Lo que sí se compara: números, bool, str y un T con bound Numeric. Es una lista de lo
                # permitido: un tipo nuevo no entra solo. (Antes un struct, un Vec o un Option pasaban:
                # el intérprete decía false aunque fueran iguales y el C no compilaba.)
                for t in (l, r):
                    if t.is_numeric() or t in (T_BOOL, T_STR) or expr.op in self._type_param_bound_ops(t, fn):
                        continue
                    if t.name in (OPTION_MARK, "Result"):
                        how = tr("to look inside, use match", "para mirar adentro, usa match")
                    elif t.name in self.structs:
                        how = tr("compare its fields", "compara sus campos")
                    elif t.name == VEC_MARK:
                        how = tr("compare its elements in a for", "compara sus elementos en un for")
                    elif fn is not None and t.name in (fn.type_params or ()):
                        how = tr(f"it could be any type; with <{t.name}: Numeric> it is a number",
                                 f"podría ser cualquier tipo; con <{t.name}: Numeric> es un número")
                    else:
                        how = tr("only numbers, bool and str are compared", "solo se comparan números, bool y str")
                    self._fail(tr(f"a value of type {t!r} is not compared with '{expr.op}': {how}",
                                  f"un valor de tipo {t!r} no se compara con '{expr.op}': {how}"), expr)
                    break
                return T_BOOL
            if expr.op in ("<", ">", "<=", ">="):
                if l.is_numeric() and r.is_numeric():
                    if not numeric_mix_ok(l, r):
                        self._fail_i64_f64(expr, l, r)
                    return T_BOOL
                # Mismo mecanismo que '+'/'-': un 'T' abstracto con bound
                # Numeric habilita comparar dos valores del MISMO T. Sin
                # bound, o con T distintos, se rechaza.
                if l == r and expr.op in self._type_param_bound_ops(l, fn):
                    return T_BOOL
                self._fail(tr(f"'{expr.op}' requires numeric operands, got {l!r} and {r!r}",
                    f"'{expr.op}' requiere operandos numéricos, se dio {l!r} y {r!r}"), expr)
                return T_BOOL
            if expr.op == "+" and l == T_STR and r == T_STR:
                # Concatenación de strings. Único caso no-numérico de
                # '+' — el resto de los operadores aritméticos (-, *, /)
                # siguen exclusivos de i32/f64, str no los soporta (no hay
                # "resta" de strings). Ver codegen/ (scar_str_concat) para
                # cómo se materializa esto en el backend de C, e
                # interpreter.py (apply_binop) para el intérprete, donde
                # 'l + r' ya concatena gratis vía el operador nativo de
                # Python — no requirió cambios.
                return T_STR
            if expr.op in ("+", "-"):
                if l.is_numeric() and r.is_numeric():
                    return self._numeric_result(expr, l, r)
                # 'T' abstracto con bound Numeric
                # habilita '+'/'-' entre dos valores del MISMO T (sin
                # bound, o con tipos T distintos, se rechaza). El resultado
                # es 'l' -- el propio T, no i32/f64 -- porque el tipo
                # concreto recién se conoce en el sitio de llamada; acá solo
                # hace falta que 'return a + b' sea compatible con un
                # retorno declarado 'T'.
                if l == r and expr.op in self._type_param_bound_ops(l, fn):
                    return l
                self._fail(tr(f"'{expr.op}' requires numeric operands, got {l!r} and {r!r}",
                    f"'{expr.op}' requiere operandos numéricos, se dio {l!r} y {r!r}"), expr)
                return T_I32
            if expr.op in ("*", "/", "%"):
                if l.is_numeric() and r.is_numeric():
                    return self._numeric_result(expr, l, r)
                # Mismo mecanismo que '+'/'-' para '*'/'/' -- '%' se deja afuera a propósito (ver
                # el comentario de BOUND_OPS), así que sigue rechazado
                # para un T abstracto igual que antes de esta etapa,
                # tenga bound o no.
                if expr.op != "%" and l == r and expr.op in self._type_param_bound_ops(l, fn):
                    return l
                self._fail(tr(f"'{expr.op}' requires numeric operands, got {l!r} and {r!r}",
                    f"'{expr.op}' requiere operandos numéricos, se dio {l!r} y {r!r}"), expr)
                return T_I32

        if isinstance(expr, TryExpr):
            # `e?` (Paso 6d.2) is the match of the enum: on a Result, an Err goes
            # back as the Err of the fn; on an Option, a None goes back as None.
            # if_expr.bajar writes it out after this pass.
            # `let x: GpuVec<u32> = g.zeros(n)?`: lo que se espera del `?`, adentro del Result
            want = (TypeAnn(RESULT, [expected_ty])
                    if isinstance(expr.expr, MethodCall) and self._gpuvec_in(expected_ty) is not None
                    and expected_ty.name == GPUVEC_MARK else None)
            inner_ty = self._infer(expr.expr, env, fn, ret_ty, expected_ty=want)
            if inner_ty.name not in (RESULT, OPTION_MARK):
                self._fail(tr(f"the '?' operator applies to a Result or an Option, got {inner_ty!r}",
                    f"el operador '?' aplica sobre un Result o un Option, se dio {inner_ty!r}"), expr)
                return T_I32
            if ret_ty.name != inner_ty.name:
                what_en = "the error" if inner_ty.name == RESULT else "the None"
                what_es = "el error" if inner_ty.name == RESULT else "el None"
                self._fail(
                    tr(f"'?' on a {inner_ty.name} used inside '{fn.name}', which does not return "
                    f"{inner_ty.name} (it returns {ret_ty!r}) — {what_en} has nowhere to propagate",
                        f"'?' sobre un {inner_ty.name} usado dentro de '{fn.name}', que no devuelve "
                    f"{inner_ty.name} (devuelve {ret_ty!r}) — {what_es} no tiene a dónde propagarse"),
                    expr,
                )
            return inner_ty.args[0] if inner_ty.args else T_I32

        if isinstance(expr, IfExpr):
            return self._infer_if_expr(expr, env, fn, ret_ty, expected_ty)

        if isinstance(expr, ArrayLit):
            # [a, b, c]: un Vec nuevo. El
            # tipo de los elementos sale de la anotación (`let v: Vec<f64> =
            # [1, 2]`, un parámetro, un return) o, si no hay, del primero; si
            # se mezclan enteros con f64 (`[1, 2.5]`) se amplía a f64, como
            # una cuenta. Cada elemento se trata como el argumento de un
            # push: se amplía si hace falta y, si no es Copy, se mueve.
            # Donde va un Array<T, N>, es ese arreglo (y no se pide nada al heap).
            if getattr(expr, "array_zero", False):
                return expr.array_type     # array_new(), ya visto
            if getattr(expr, "table_type", None) is not None:
                expected_ty = expr.table_type     # una tabla constante, usada entera
            array = self.arrays.get(expected_ty.name) if expected_ty is not None else None
            if array is not None:
                if len(expr.elems) != array[1]:
                    self._fail(tr(f"{expected_ty!r} has {array[1]} elements and here there are {len(expr.elems)}"
                                  f" (array_new() gives one with everything at zero)",
                                  f"{expected_ty!r} tiene {array[1]} elementos y acá hay {len(expr.elems)}"
                                  f" (array_new() da uno con todo en cero)"), expr)
                    return expected_ty
                expr.array_type = TypeAnn(expected_ty.name)
            annotated = array[0] if array is not None else (
                expected_ty.args[0] if expected_ty is not None
                       and expected_ty.name == VEC_MARK and expected_ty.args else None)
            if not expr.elems:
                if annotated is None:
                    self._fail(tr("an empty array [] needs to know its type: annotate it "
                               "(let v: Vec<i32> = []) or use vec_new()",
                        "un arreglo vacío [] necesita saber su tipo: anótalo "
                               "(let v: Vec<i32> = []) o usa vec_new()"), expr)
                    return TypeAnn(VEC_MARK, [T_I32])
                expr.elem_type = annotated
                return TypeAnn(VEC_MARK, [annotated])
            inner = annotated
            kinds = []
            for e in expr.elems:
                t = self._infer(e, env, fn, ret_ty, expected_ty=inner)
                kinds.append(t)
                if inner is None:
                    inner = t
                elif (annotated is None and inner != t and inner.is_numeric()
                      and t.is_numeric() and numeric_mix_ok(inner, t)):
                    inner = numeric_result(inner, t)
            if annotated is None:
                inner = self._array_elem_type(expr.elems, kinds, inner)
            for e, t in zip(expr.elems, kinds):
                if not self._is_compatible(inner, t, e):
                    self._fail(tr(f"the elements of an array must all be of the same "
                               f"type: expected {inner!r}, got {t!r}{self._hint(inner, t)}",
                        f"los elementos de un arreglo tienen que ser todos del mismo "
                               f"tipo: se esperaba {inner!r}, se dio {t!r}{self._hint(inner, t)}"), e)
                else:
                    self._move_if_needed(e, t, env)
            expr.elem_type = inner
            return TypeAnn(VEC_MARK, [inner]) if array is None else TypeAnn(expected_ty.name)

        if _enum_new(expr):
            # Una variante armada (enum_match baja `Rect(a, b)` a esto): cada
            # dato entra al valor nuevo como el campo de un struct literal (la
            # misma regla para mover o copiar). En un enum genérico (pieza 3),
            # los T salen de los datos (`Algo(3)`: T = i32) o, si una variante
            # no los nombra (`Nada`), del tipo que se espera ahí.
            kinds = dict(self._variants(expr.enum))[expr.variant]
            params = self._enum_params(expr.enum)
            binds = {}
            if (params and expected_ty is not None and expected_ty.name == expr.enum
                    and len(expected_ty.args) == len(params)):
                binds = dict(zip(params, expected_ty.args))
            for a, want_raw in zip(expr.args, kinds):
                want = self._substitute_type_params_list(want_raw, params, binds) if params else want_raw
                pending = params and self._mentions_type_param(want, params)
                actual = self._infer(a, env, fn, ret_ty, expected_ty=None if pending else want)
                if params and pending:
                    # Solo un dato cuyo tipo todavía nombra una T la fija. Si el
                    # tipo esperado ya la fijó (`let c: Caja<u8> = Lleno(3)`), el
                    # dato solo se revisa contra él y un literal lo toma (3 como
                    # u8), como un argumento de una fn ya fijado (`settled` en las
                    # llamadas) y como hacía la regla de Some (Paso 7c)
                    self._bind_fn_type_params(want_raw, actual, params, binds, a,
                                              expr.variant, expr.variant)
                    want = self._substitute_type_params_list(want_raw, params, binds)
                if not self._is_compatible(want, actual, a):
                    self._fail(tr(f"the variant '{expr.variant}' expects {want!r}, got {actual!r}",
                        f"la variante '{expr.variant}' espera {want!r}, se dio {actual!r}"), a)
                    continue
                moves = self._field_moves(a, actual, env, fn)
                if isinstance(a, Ident):
                    a.moves = moves
                if moves:
                    self._move_if_needed(a, actual, env)
            if not params:
                return TypeAnn(expr.enum)
            missing = [p for p in params if p not in binds]
            if missing:
                # el ejemplo se escribe como la variante: con paréntesis si lleva datos
                # (`Err(...)`, `Izq(...)`), sin ellos si no (`None`, `Nada`)
                shown = expr.variant + ("(...)" if kinds else "")
                # con un i32 por cada parámetro del enum (`Par<i32, i32>`)
                ex_ty = f"{expr.enum}<{', '.join('i32' for _ in params)}>"
                self._fail(tr(f"cannot tell what '{missing[0]}' is in '{expr.variant}' of "
                              f"'{expr.enum}<{', '.join(params)}>': write the type where it "
                              f"goes, like `let x: {ex_ty} = {shown}`",
                              f"no se sabe qué es '{missing[0]}' en '{expr.variant}' de "
                              f"'{expr.enum}<{', '.join(params)}>': escribe el tipo donde va, "
                              f"como `let x: {ex_ty} = {shown}`"), expr)
                for p in missing:
                    binds[p] = T_I32
            ty = TypeAnn(expr.enum, [binds[p] for p in params])
            # el tipo concreto, para el backend de C (una fn genérica lo
            # canoniza con los T de cada instancia)
            expr.enum_ty = ty
            return ty

        if isinstance(expr, EnumTag):
            self._match_value(expr.value_ref, expr.enum, env, fn, ret_ty)
            return T_I32

        if isinstance(expr, EnumPayload):
            if not self._match_value(expr.value_ref, expr.enum, env, fn, ret_ty):
                return T_I32
            kind = dict(self._variants(expr.enum))[expr.variant][expr.j]
            params = self._enum_params(expr.enum)
            if params:
                # el dato de un enum genérico, con los T del valor (pieza 3)
                vty = self._infer(expr.value_ref, env, fn, ret_ty)
                kind = self._substitute_type_params_list(kind, params, dict(zip(params, vty.args)))
                if not self._mentions_type_param(kind, params) and (kind.is_copy() or kind.name == "str"):
                    # el dato es un número, bool o str en este valor (Arbol<i32>):
                    # ligarlo es una copia, no una vista que el brazo se pueda
                    # llevar. Queda en el nodo para el backend, que mira
                    # fresh_owned con los tipos ya monomorfizados (Arbol_i32).
                    expr.payload_view = False
            return kind

        if isinstance(expr, StructLit):
            if expr.name in self.enums:
                variants = ", ".join(v for v, _ in self.enums[expr.name])
                self._fail(tr(f"'{expr.name}' is an enum: it is not built with {{ }}, but with "
                           f"one of its variants ({variants})",
                    f"'{expr.name}' es un enum: no se construye con {{ }}, sino con "
                           f"una de sus variantes ({variants})"), expr)
                return TypeAnn(expr.name)
            if expr.name not in self.structs:
                self._fail(tr(f"undefined struct: '{expr.name}'",
                    f"struct no definido: '{expr.name}'"), expr)
                return TypeAnn(expr.name)
            decl_fields = self.structs[expr.name]
            type_params = self.struct_type_params.get(expr.name, [])
            if not type_params:
                # Camino no genérico, sin cambios de comportamiento.
                for fname, fexpr in expr.fields.items():
                    if fname not in decl_fields:
                        self._fail(tr(f"'{expr.name}' has no field '{fname}'",
                            f"'{expr.name}' no tiene campo '{fname}'"), fexpr)
                        continue
                    expected = decl_fields[fname]
                    actual = self._infer(fexpr, env, fn, ret_ty, expected_ty=expected)
                    if not self._is_compatible(expected, actual, fexpr):
                        self._fail(
                            tr(f"field '{expr.name}.{fname}' expects {expected!r}, got {actual!r}"
                            f"{self._hint(expected, actual)}",
                                f"campo '{expr.name}.{fname}' espera {expected!r}, se dio {actual!r}"
                            f"{self._hint(expected, actual)}"),
                            fexpr,
                        )
                    moves = self._field_moves(fexpr, actual, env, fn)
                    if isinstance(fexpr, Ident):
                        # El codegen le entrega al campo una variable
                        # str solo si acá se movió (si no, la copia): la misma
                        # decisión en los dos.
                        fexpr.moves = moves
                    if moves:
                        self._move_if_needed(fexpr, actual, env)
                for fname in decl_fields:
                    if fname not in expr.fields:
                        self._fail(tr(f"missing field '{fname}' when building '{expr.name}'",
                            f"falta el campo '{fname}' al construir '{expr.name}'"), expr)
                return TypeAnn(expr.name)

            # Struct genérico: 'plantilla + instanciación perezosa'. Sin sintaxis explícita de instanciación (no hay 'Foo<i32>{...}'),
            # cada parámetro de tipo T se infiere de algún campo cuyo tipo
            # declarado lo menciona -- 'T' puro, o anidado dentro de un
            # contenedor (Vec<T>/Map<K,T>). '_bind_type_params' de
            # abajo unifica recursivamente el tipo declarado contra el tipo
            # ya inferido del valor real.
            #
            # Un valor que toma su tipo de donde va (`vec_new()`, `map_new()`,
            # `chan_new()`, `None`, `[]`) no fija nada por sí solo: sin tipo
            # esperado era Vec<i32>, y `Caja { x: x, c: vec_new() }` con
            # `c: Vec<T>` adentro de una fn genérica fallaba ("T inconsistente").
            # Esos campos van después: con los parámetros que ya fijaron los
            # demás campos (o, si faltan, los del tipo esperado del struct
            # entero, `let c: Caja<f64> = ...`), reciben su tipo esperado.
            actual_by_field = {}
            deferred = []
            for fname, fexpr in expr.fields.items():
                if fname not in decl_fields:
                    self._fail(tr(f"'{expr.name}' has no field '{fname}'",
                        f"'{expr.name}' no tiene campo '{fname}'"), fexpr)
                    continue
                if self._takes_target_type(fexpr):
                    deferred.append(fname)
                    continue
                actual_by_field[fname] = self._infer(fexpr, env, fn, ret_ty)
                if self._field_moves(fexpr, actual_by_field[fname], env, fn):
                    self._move_if_needed(fexpr, actual_by_field[fname], env)

            bindings = {}
            for fname, fty in decl_fields.items():
                if fname in actual_by_field:
                    self._bind_type_params(
                        fty, actual_by_field[fname], type_params, bindings, expr, fname
                    )
            of_expected = {}
            if (expected_ty is not None and expected_ty.name == expr.name
                    and len(expected_ty.args) == len(type_params)):
                of_expected = dict(zip(type_params, expected_ty.args))
            for fname in deferred:
                fexpr = expr.fields[fname]
                args = [bindings.get(tp, of_expected.get(tp, TypeAnn(tp))) for tp in type_params]
                want = self._substitute_type_params(decl_fields[fname], expr.name, args)
                actual_by_field[fname] = self._infer(fexpr, env, fn, ret_ty, expected_ty=want)
                if self._field_moves(fexpr, actual_by_field[fname], env, fn):
                    self._move_if_needed(fexpr, actual_by_field[fname], env)
                self._bind_type_params(
                    decl_fields[fname], actual_by_field[fname], type_params, bindings, expr, fname
                )

            # un parámetro que ningún campo fijó (todos toman su tipo de donde van):
            # el del tipo esperado del struct entero
            concrete_args = [bindings.get(tp, of_expected.get(tp, TypeAnn(tp))) for tp in type_params]

            for fname, fexpr in expr.fields.items():
                if fname not in decl_fields:
                    continue  # ya se reportó arriba
                expected = self._substitute_type_params(decl_fields[fname], expr.name, concrete_args)
                actual = actual_by_field[fname]
                if not self._is_compatible(expected, actual, fexpr):
                    self._fail(
                        tr(f"field '{expr.name}.{fname}' expects {expected!r}, got {actual!r}"
                        f"{self._hint(expected, actual)}",
                            f"campo '{expr.name}.{fname}' espera {expected!r}, se dio {actual!r}"
                        f"{self._hint(expected, actual)}"),
                        fexpr,
                    )
            for fname in decl_fields:
                if fname not in expr.fields:
                    self._fail(tr(f"missing field '{fname}' when building '{expr.name}'",
                        f"falta el campo '{fname}' al construir '{expr.name}'"), expr)

            return TypeAnn(expr.name, concrete_args)

        if isinstance(expr, FieldAccess):
            if isinstance(expr.obj, (IndexExpr, FieldAccess)):
                # `v[i].campo`: el elemento es un lugar, no un valor que se saca
                expr.obj._in_place = True
            path_of = self._field_access_path(expr)
            if path_of is not None and not env.is_moved(path_of.split(".")[0]):
                conflict = env.moved_conflict(path_of)
                if conflict is not None:
                    self._fail(
                        tr(f"use of '{path_of}' after moving '{conflict}' "
                        f"(when storing it in another variable, a container, a channel or "
                        f"a task)",
                            f"uso de '{path_of}' después de haber movido '{conflict}' "
                        f"(al guardarlo en otra variable, un contenedor, un canal o "
                        f"una task)") + self._moved_where_text(path_of.split(".")[0]),
                        expr,
                    )
                obj_ty = self._type_without_moved(expr.obj, env, fn, ret_ty)
            else:
                obj_ty = self._infer(expr.obj, env, fn, ret_ty)
            if obj_ty.name in self.enums:
                self._fail(tr(f"'{obj_ty.name}' is an enum: it has no fields; what each "
                           f"variant carries is read with match",
                    f"'{obj_ty.name}' es un enum: no tiene campos; lo que trae cada "
                           f"variante se lee con match"), expr)
                return T_I32
            if obj_ty.name not in self.structs:
                self._fail(tr(f"'{obj_ty!r}' is not a struct, '.{expr.field}' cannot be accessed",
                    f"'{obj_ty!r}' no es un struct, no se puede acceder a '.{expr.field}'"), expr)
                return T_I32
            fields = self.structs[obj_ty.name]
            if obj_ty.name in self.arrays:
                self._fail(tr(f"an {obj_ty!r} has no fields: it is read with 'v[i]' and 'v.len()'",
                              f"un {obj_ty!r} no tiene campos: se lee con 'v[i]' y 'v.len()'"), expr)
                return T_I32
            if expr.field not in fields:
                self._fail(tr(f"'{obj_ty.name}' has no field '{expr.field}'",
                    f"'{obj_ty.name}' no tiene campo '{expr.field}'"), expr)
                return T_I32
            field_ty = self._substitute_type_params(fields[expr.field], obj_ty.name, obj_ty.args)
            if (self._goes_through_index(expr.obj) and not getattr(expr, "_in_place", False)
                    and field_ty.name not in self._PLACE_SCALARS):
                # `let s = v[i].nombre`, `v[i].lista = otra`: sacaría (o pisaría) algo
                # con dueño de adentro de un Vec sin decirlo
                if getattr(expr, "_place_to_fn", None) is not None:
                    self._fail(tr(f"'.{expr.field}' ({field_ty!r}) of an element of a Vec is lent to a fn "
                                  f"only to be read{self._place_to_fn_text(expr)}. To take it out whole use "
                                  f"'v.replace(i, other)'",
                                  f"'.{expr.field}' ({field_ty!r}) de un elemento de un Vec se presta a una fn "
                                  f"solo para leerlo{self._place_to_fn_text(expr)}. Para sacarlo entero usa "
                                  f"'v.replace(i, otro)'"), expr)
                    return field_ty
                self._fail(
                    tr(f"from an element of a Vec, for now only number or bool fields are read and written, "
                    f"and '.{expr.field}' is {field_ty!r}: it can be indexed or you can call len/get/"
                    f"sum/dot/push/set on it, and to take it out whole use 'v.replace(i, other)'",
                        f"de un elemento de un Vec, por ahora se leen y escriben campos de números o "
                    f"bool, y '.{expr.field}' es {field_ty!r}: se puede indexar o llamar len/get/"
                    f"suma/punto/push/set sobre él, y para sacarlo entero usa 'v.replace(i, otro)'"),
                    expr,
                )
            return field_ty

        if isinstance(expr, IndexExpr):
            # (ver docstring de IndexExpr en parser.py): solo 'str'
            # es indexable, y siempre por posición i32 -- el resultado es otro
            # str (un carácter, como str[i:i+1], no un tipo 'char' propio).
            # Mismo criterio que FieldAccess sobre un tipo sin ese campo: no es
            # un error "esperable" (no hay Option/Result de por medio), así que
            # se rechaza en el checker en vez de dejar que explote en runtime.
            if isinstance(expr.obj, (IndexExpr, FieldAccess)):
                # `m[i][j]`, `red[i].pesos[j]`: lo de adentro es un lugar
                expr.obj._in_place = True
            if getattr(expr, "temp_obj", False) and Parser._is_place(expr.obj):
                # `mitad(w)[0]`: slices.lift_calls ya subió la llamada a un let (es un pedazo de w);
                # no hay un Vec recién hecho que guardar
                expr.temp_obj = False
            obj_ty = self._infer(expr.obj, env, fn, ret_ty)
            idx_ty = self._infer(expr.index, env, fn, ret_ty)
            if obj_ty.name == VEC_MARK:
                # v[i]: por ahora sobre un
                # Vec de números o bool, donde el elemento es un valor que se
                # copia. Para elementos con dueño (struct, str, Vec, Map…) v[i]
                # va a ser un lugar (v[i].campo), en un paso siguiente; hasta
                # entonces, get() y replace().
                elem = obj_ty.args[0] if obj_ty.args else T_I32
                if idx_ty != T_I32:
                    self._fail(tr(f"the '[...]' index must be i32, got {idx_ty!r}{self._hint(T_I32, idx_ty)}",
                        f"el índice de '[...]' debe ser i32, se dio {idx_ty!r}{self._hint(T_I32, idx_ty)}"), expr.index)
                if not Parser._is_place(expr.obj) and not getattr(expr, "temp_obj", False):
                    # (if_expr.py guarda el Vec recién hecho en una variable antes de la sentencia, y la
                    # variable lo suelta al cerrar su bloque: `[10, 20, 30][i]`, `two()[1]`)
                    self._fail(tr("'v[i]' works on a Vec stored in a variable or in a field: "
                               "store the result first (`let v = ...`) and then index",
                        "'v[i]' es sobre un Vec guardado en una variable o en un campo: "
                               "guarda primero el resultado (`let v = ...`) y después indexa"), expr)
                    return elem
                if elem == T_STR:
                    # el texto de un Vec<str>: se lee como el de un campo (`q.name`); guardarlo copia
                    return elem
                if elem.name not in SCALAR_TYPES and not self._type_param_bound_ops(elem, fn):
                    # (un T con bound Numeric siempre es un número: vale.) Un
                    # elemento con dueño es un lugar: `v[i].campo`, `m[i][j]`,
                    # `m[i].len()`; nunca un valor que se saca del Vec.
                    if elem.name != VEC_MARK and elem.name not in self.structs and elem.name not in self.enums:
                        self._fail(
                            tr(f"'v[i]' is for a Vec of numbers, bool, structs or Vec, and this one is {obj_ty!r}: "
                            f"for a copy of the element use 'v.get(i)', and to take it out 'v.replace(i, other)'",
                                f"'v[i]' es para un Vec de números, bool, structs o Vec, y este es {obj_ty!r}: "
                            f"para una copia del elemento usa 'v.get(i)', y para sacarlo 'v.replace(i, otro)'"),
                            expr,
                        )
                    elif not getattr(expr, "_in_place", False) and getattr(expr, "_for_x", None):
                        x, text = expr._for_x, expr._for_text
                        self._fail(
                            tr(f"'{x}' is each element of '{text}' ({obj_ty!r}): a place, not a value"
                            f"{self._place_to_fn_text(expr)}. It is used "
                            f"as '{x}.field', '{x}[j]' or '{x}.len()', or passed to an fn that receives it "
                            f"borrowed. For a copy, walk the indices ('for i in 0..{text}.len()') and "
                            f"use '{text}.get(i)'",
                                f"'{x}' es cada elemento de '{text}' ({obj_ty!r}): un lugar, no un valor"
                            f"{self._place_to_fn_text(expr)}. Se usa "
                            f"como '{x}.campo', '{x}[j]' o '{x}.len()', o se pasa a una fn que lo recibe "
                            f"prestado. Para una copia, recorre los índices ('for i in 0..{text}.len()') y "
                            f"usa '{text}.get(i)'"),
                            expr,
                        )
                    elif not getattr(expr, "_in_place", False):
                        self._fail(
                            tr(f"'v[i]' of a {obj_ty!r} is a place, not a value"
                            f"{self._place_to_fn_text(expr)}: it is used as "
                            f"'v[i].field', 'v[i][j]' or 'v[i].len()'. For a copy of the element "
                            f"use 'v.get(i)', and to take it out 'v.replace(i, other)'",
                                f"'v[i]' de un {obj_ty!r} es un lugar, no un valor"
                            f"{self._place_to_fn_text(expr)}: se usa como "
                            f"'v[i].campo', 'v[i][j]' o 'v[i].len()'. Para una copia del elemento "
                            f"usa 'v.get(i)', y para sacarlo 'v.replace(i, otro)'"),
                            expr,
                        )
                return elem
            if obj_ty.name == GPUVEC_MARK and obj_ty.args:
                elem = self._gpuvec_place(expr, obj_ty, fn)
                if idx_ty != T_I32:
                    self._fail(tr(f"the '[...]' index must be i32, got {idx_ty!r}{self._hint(T_I32, idx_ty)}",
                                  f"el índice de '[...]' debe ser i32, se dio {idx_ty!r}{self._hint(T_I32, idx_ty)}"),
                               expr.index)
                return elem
            if obj_ty.name in self.arrays:
                return self._infer_array_index(expr, obj_ty, idx_ty)
            if obj_ty != T_STR:
                self._fail(tr(f"'{obj_ty!r}' cannot be indexed with '[...]' (only a str, a Vec or an Array can)",
                    f"'{obj_ty!r}' no es indexable con '[...]' (solo un str, un Vec o un Array lo son)"), expr)
                return T_STR
            if idx_ty != T_I32:
                self._fail(tr(f"the '[...]' index must be i32, got {idx_ty!r}{self._hint(T_I32, idx_ty)}",
                    f"el índice de '[...]' debe ser i32, se dio {idx_ty!r}{self._hint(T_I32, idx_ty)}"), expr.index)
            return T_STR

        if isinstance(expr, SliceExpr):
            # v[a..b]: el pedazo de un Vec de
            # números, sin copiarlo. Por ahora solo con .sum(), .dot() y
            # .accumulate(); su tipo
            # es el del Vec, así que lo demás (que .dot() pida dos del mismo tipo
            # de elemento, el cero de la suma) sale igual que con el Vec entero.
            if isinstance(expr.obj, (IndexExpr, FieldAccess)):
                expr.obj._in_place = True  # `m[i][a..b]`, `c.pesos[a..b]`
            obj_ty = self._infer(expr.obj, env, fn, ret_ty)
            if obj_ty.name in self.arrays:
                elem = self.arrays[obj_ty.name][0]
                if getattr(expr, "_from_for", None) is None:
                    self._fail(tr(f"a slice 'v[a..b]' of an {obj_ty!r} does not exist yet: walk it with "
                                  f"'for x in v' or 'for i in a..b'",
                                  f"un pedazo 'v[a..b]' de un {obj_ty!r} todavía no existe: recórrelo con "
                                  f"'for x in v' o 'for i in a..b'"), expr)
                # `for x in v`: el pedazo que mira el for es el de un Vec, sobre el arreglo mismo
                self._infer(expr.to_pos, env, fn, ret_ty)
                return TypeAnn(VEC_MARK, [elem])
            if obj_ty.name != VEC_MARK and getattr(expr, "_from_for", None):
                var, text = expr._from_for
                expr._for_failed = True
                self._fail(tr(f"'for {var} in {text}' walks a Vec or an Array, and '{text}' is {obj_ty!r}",
                    f"'for {var} in {text}' recorre un Vec o un Array, y '{text}' es {obj_ty!r}")
                           + (tr(": to walk a range of integers, 'for i in 0..n'",
                               ": para recorrer un rango de enteros, 'for i in 0..n'") if obj_ty.is_integer() else ""),
                           expr)
                return obj_ty
            for side in (expr.from_pos, expr.to_pos):
                side_ty = self._infer(side, env, fn, ret_ty)
                if side_ty != T_I32:
                    self._fail(tr(f"the bounds of a slice 'v[a..b]' are i32, got {side_ty!r}"
                               f"{self._hint(T_I32, side_ty)}",
                        f"los bordes de un pedazo 'v[a..b]' son i32, se dio {side_ty!r}"
                               f"{self._hint(T_I32, side_ty)}"), side)
            if obj_ty.name != VEC_MARK:
                self._fail(tr(f"'v[a..b]' is a slice of a Vec, and this is {obj_ty!r}",
                    f"'v[a..b]' es un pedazo de un Vec, y esto es {obj_ty!r}")
                           + (tr(": for a slice of a str use text.substr(s, a, b)",
                               ": para un pedazo de un str usa text.substr(s, a, b)") if obj_ty == T_STR else ""),
                           expr)
                return obj_ty
            elem = obj_ty.args[0] if obj_ty.args else T_I32
            from_for = getattr(expr, "_from_for", None)
            if from_for is not None and not self._iterable(elem):
                var, text = from_for
                if self._type_param_bound_ops(elem, fn) or elem.name in getattr(fn, "type_params", ()):
                    what = tr(f"a {obj_ty!r} inside a generic fn", f"un {obj_ty!r} adentro de una fn genérica")
                else:
                    what = tr(f"a {obj_ty!r}", f"un {obj_ty!r}")
                expr._for_failed = True
                read = f"{text}[i]" if elem == T_STR else f"{text}.get(i)"
                self._fail(tr(f"'for {var} in {text}' does not walk {what} yet (it walks a Vec of numbers, "
                           f"bool, structs or Vec): walk the indices, 'for i in 0..{text}.len()', and read "
                           f"each element with '{read}'",
                    f"'for {var} in {text}' todavía no recorre {what} (recorre un Vec de números, "
                           f"bool, structs o Vec): recorre los índices, 'for i in 0..{text}.len()', y lee "
                           f"cada elemento con '{read}'"), expr)
                return obj_ty
            if not self._slice_element(elem):
                self._fail(tr(f"for now 'v[a..b]' is for a Vec of numbers, bool, str, structs or Vec, "
                           f"and this one is {obj_ty!r}",
                    f"por ahora 'v[a..b]' es para un Vec de números, bool, str, structs o Vec, "
                           f"y este es {obj_ty!r}"), expr)
                return obj_ty
            if not Parser._is_place(expr.obj):
                self._fail(tr("'v[a..b]' works on a Vec stored in a variable or in a field: "
                           "store the result first (`let v = ...`) and then take the slice",
                    "'v[a..b]' es sobre un Vec guardado en una variable o en un campo: "
                           "guarda primero el resultado (`let v = ...`) y después toma el pedazo"), expr)
                return obj_ty
            if not getattr(expr, "_slice_ok", False) and getattr(expr, "_slice_no", None):
                self._fail(expr._slice_no, expr)
            elif not getattr(expr, "_slice_ok", False):
                self._fail(tr("a slice 'v[a..b]' is stored with 'let p = v[a..b]' or inside a variable of "
                           "this fn ('let c = Layer { w: v[a..b] }', 'list.push(v[a..b])', 'c.w = v[a..b]'), "
                           "used with .sum(), .dot(), .accumulate(), .fill(), .copy_from() and .dot_crelu() "
                           "('v[a..b].sum()', "
                           "'w.dot(v[a..b])', 'v[a..b].accumulate(w, k)', 'v[a..b].fill(0)'), passed to an "
                           "fn that does not change its length ('normalize(v[a..b])') or, if it comes from a parameter, "
                           "returned. It is a view of another Vec, not a Vec of its own: it cannot go here. For a "
                           "copy, build a new Vec with push",
                    "un pedazo 'v[a..b]' se guarda con 'let p = v[a..b]' o adentro de una variable de "
                           "esta fn ('let c = Capa { w: v[a..b] }', 'lista.push(v[a..b])', 'c.w = v[a..b]'), "
                           "se usa con .sum(), .dot(), .accumulate(), .fill(), .copy_from() y .dot_crelu() "
                           "('v[a..b].sum()', "
                           "'w.dot(v[a..b])', 'v[a..b].accumulate(w, k)', 'v[a..b].fill(0)'), se pasa a una "
                           "fn que no le cambia el largo ('normalizar(v[a..b])') o, si es de un parámetro, se "
                           "devuelve. Es una vista de otro Vec, no un Vec propio: acá no puede ir. Para una "
                           "copia, arma un Vec nuevo con push"), expr)
            return obj_ty

        if isinstance(expr, SpawnExpr):
            call = expr.call
            if not isinstance(call, Call) or not isinstance(call.callee, Ident):
                self._fail(tr("'spawn' requires a direct call to a task",
                    "'spawn' requiere una llamada directa a una tarea"), expr)
                return TypeAnn(TASK_MARK, [T_I32])
            target = self.functions.get(call.callee.name)
            if target is None or not target.is_task:
                self._fail(tr(f"'spawn' requires a 'task', '{call.callee.name}' is not one",
                    f"'spawn' requiere una 'task', '{call.callee.name}' no lo es"), expr)
                return TypeAnn(TASK_MARK, [T_I32])
            # para una task genérica, _check_call_args devuelve el
            # retorno ya sustituido (T -> el tipo concreto de esta llamada).
            # Antes se usaba target.return_type tal cual, y `h.join()` de un
            # `spawn juntar(1, 2)` era Vec<T>, no Vec<i32>.
            for j_arg in expr.lent:
                if isinstance(call.args[j_arg], (IndexExpr, FieldAccess)):
                    call.args[j_arg]._in_place = True   # se presta donde está: `spawn t(capas[i])`
                elif isinstance(call.args[j_arg], SliceExpr):
                    self._check_spawn_slice(expr, target, j_arg)
            ret_generic = self._check_call_args(target, call.args, env, fn, ret_ty, call_node=expr)
            # Regla de ownership (invariante de región): todo argumento no-Copy que se
            # pasa a spawn cruza el límite de la tarea y su propiedad se transfiere.
            # El padre no puede seguir usándolo — así se evita la carrera de datos que
            # demuestra 06_attack_region.scar sin esta regla.
            for j_arg, arg_expr in enumerate(call.args):
                if j_arg in expr.lent:
                    continue   # prestado (lend.py): sigue siendo de quien lo presta
                # La raíz puede ser la variable misma (c) o, para permitir pasar
                # campos de struct como argumento, una cadena de accesos a campo
                # que arranca en una variable (o.inner). Si no hay variable raíz
                # (ej. el resultado de una llamada), es un valor temporal sin
                # dueño al que rastrear — no hay nada que mover, y no hace falta
                # re-inferir su tipo (ya se chequeó en _check_call_args de arriba).
                root_name = self._lvalue_root_name(arg_expr)
                if root_name is None:
                    continue
                arg_ty = self._infer(arg_expr, env, fn, ret_ty)
                self._move_if_needed(arg_expr, arg_ty, env)
            inner = ret_generic if ret_generic is not None else (target.return_type or T_VOID)
            # El segundo elemento de args NO es un tipo de SCAR de
            # verdad -- es el nombre de la 'task' spawneada, envuelto en un
            # TypeAnn solo para viajar adentro del marcador TASK_MARK sin
            # inventar un campo nuevo en TypeAnn (types_.py). Único consumidor:
            # inject_chan(), que necesita saber a qué 'task' le está
            # inyectando un canal para validar su 'accepts' (ver más abajo,
            # bloque 'if fname == "inject_chan"'). Nunca se compara con
            # '==' contra un TypeAnn real ni se le pide a _compatible() que
            # lo entienda -- se lee el .name a mano en el único sitio que lo
            # usa, así que no hace falta que sea un tipo "legítimo".
            return TypeAnn(TASK_MARK, [inner, TypeAnn(call.callee.name)])

        if isinstance(expr, PrintExpr):
            for a in expr.args:
                if isinstance(a, (IndexExpr, FieldAccess)):
                    a._in_place = True  # print solo lee: print(m[i]), print(red[k].pesos)
                self._infer(a, env, fn, ret_ty)
            return T_VOID

        if isinstance(expr, Call):
            if not isinstance(expr.callee, Ident):
                self._fail(tr("invalid call",
                    "llamada inválida"), expr)
                return T_I32
            fname = expr.callee.name
            # Valor función sin captura: si 'fname' resuelve
            # como VARIABLE (no como nombre de fn/task) con tipo FN_MARK --
            # ej. 'f(x)' donde 'f: fn(i32) -> i32' es un parámetro -- es una
            # invocación de valor función, no una llamada directa por
            # nombre. Se prueba primero y aparte de todo el resto de este
            # bloque (builtins/extern/self.functions), que sigue exactamente
            # igual que antes para toda llamada directa existente: si
            # 'fname' no es una variable (el caso de siempre, env.get()
            # lanza TypeError_) o es una variable de otro tipo, se sigue de
            # largo sin tocar nada. Mismo criterio de scoping que en Ident
            # (ver más abajo, "5.2 §6"): una variable local siempre gana
            # sobre el nombre de una fn/task, así que esto nunca compite con
            # el camino de siempre.
            try:
                callee_ty = env.get(fname, expr.callee)
            except TypeError_:
                callee_ty = None
            if callee_ty is not None and callee_ty.name == FN_MARK:
                # El codegen renombra según a qué resolvió la
                # llamada (ver c_names.py); una variable común con el
                # nombre de una fn no se puede llamar, así que solo este
                # caso es una variable.
                expr.callee.is_fn_value = True
                # el codegen necesita saber qué devuelve (un str
                # devuelto es propio, como el de cualquier fn: hay que liberarlo)
                expr.callee.fn_value_return = callee_ty.args[-1]
                if env.is_moved(fname):
                    self._fail(
                        tr(f"use of '{fname}' after it was moved",
                            f"uso de '{fname}' después de haber sido movida"),
                        expr.callee,
                    )
                param_types = callee_ty.args[:-1]
                ret_type = callee_ty.args[-1]
                if len(expr.args) != len(param_types):
                    self._fail(
                        tr(f"'{fname}' expects {len(param_types)} argument(s), "
                        f"got {len(expr.args)}",
                            f"'{fname}' espera {len(param_types)} argumento(s), "
                        f"se dieron {len(expr.args)}"),
                        expr,
                    )
                    return ret_type
                for pt, a in zip(param_types, expr.args):
                    # un lugar (`p.lista`, `m[i]`) se presta en su sitio, como en una
                    # llamada directa a una fn que presta
                    if pt.name in (VEC_MARK, MAP_MARK) and isinstance(a, (IndexExpr, FieldAccess)) \
                            and Parser._is_place(a):
                        a._in_place = True
                arg_types = [
                    self._infer(a, env, fn, ret_ty, expected_ty=pt)
                    for a, pt in zip(expr.args, param_types)
                ]
                for i, (pt, at) in enumerate(zip(param_types, arg_types)):
                    if not self._is_compatible(pt, at, expr.args[i]):
                        self._fail(
                            tr(f"'{fname}' argument {i+1}: expected {pt!r}, got {at!r}"
                            f"{self._hint(pt, at)}",
                                f"'{fname}' argumento {i+1}: se esperaba {pt!r}, se dio {at!r}"
                            f"{self._hint(pt, at)}"),
                            expr.args[i],
                        )
                # un Vec/Map que se pasa a través de un valor fn se PRESTA:
                # la fn guardada lo recibe prestado (_chequear_contrato_fn_valor
                # no deja guardar una que se quede con él), y quien llama lo sigue
                # teniendo. Antes se movía.
                expr._param_types_ann = param_types
                self._check_view_aliases(fname, None, expr, env)
                return ret_type
            if fname == "chan_new":
                # Única builtin de aridad variable: 0 args (sin límite,
                # comportamiento de siempre) o 1 arg (capacidad del
                # canal). El arg de capacidad acepta CUALQUIER expresión
                # que resuelva a i32 -- no solo un literal -- porque
                # restringir a literal exigiría una segunda categoría de
                # chequeo (¿es esta expr un IntLit?) que no da nada a
                # cambio: la capacidad es un dato de runtime del lado de
                # C (un campo `cap` en la struct del canal, no algo que
                # el backend necesite resolver en tiempo de compilación),
                # así que 'chan_new(config.buffer_size)' es tan válido
                # como 'chan_new(4)'.
                if len(expr.args) not in (0, 1):
                    self._fail(
                        tr(f"'chan_new' expects 0 or 1 argument(s) (optional "
                        f"channel capacity), got {len(expr.args)}",
                            f"'chan_new' espera 0 o 1 argumento(s) (capacidad "
                        f"opcional del canal), se dieron {len(expr.args)}"),
                        expr,
                    )
                elif len(expr.args) == 1:
                    cap_ty = self._infer(expr.args[0], env, fn, ret_ty, expected_ty=T_I32)
                    if cap_ty != T_I32:
                        self._fail(
                            tr(f"'chan_new': the capacity must be i32, got {cap_ty!r}",
                                f"'chan_new': la capacidad debe ser i32, se dio {cap_ty!r}"),
                            expr.args[0],
                        )
                # Chan<i32> por default -- igual que siempre, T real lo
                # da la anotación del 'let' que lo recibe (ver
                # marca_new_generico), no esta llamada.
                return TypeAnn(CHAN_MARK, [T_I32])
            if fname == "inject_chan":
                # inject_chan(handle, ch) entrega 'ch' a una 'task' YA
                # corriendo, atada por 'handle' (TaskHandle devuelto por
                # 'spawn'). Las tres condiciones ("handle sigue
                # Activa", "la task destino declaró aceptar Chan<U>",
                # "nadie más es emisor de ese endpoint") son de runtime --
                # acá el checker solo puede probar la segunda (información
                # 100% estática, la firma de la task) y el resto de la
                # disciplina de tipos de siempre; por eso el retorno es
                # Result<()>, nunca falla en silencio si alguna de las
                # otras dos falla en runtime.
                if len(expr.args) != 2:
                    self._fail(
                        tr(f"'inject_chan' expects 2 arguments (handle, channel), "
                        f"got {len(expr.args)}",
                            f"'inject_chan' espera 2 argumentos (handle, canal), "
                        f"se dieron {len(expr.args)}"),
                        expr,
                    )
                    return TypeAnn(RESULT, [T_VOID])
                handle_ty = self._infer(expr.args[0], env, fn, ret_ty)
                chan_ty = self._infer(expr.args[1], env, fn, ret_ty)
                # El intérprete es dinámico a
                # propósito y un ScarChan no guarda su T en runtime (mismo
                # criterio que Vec/Map) -- pero para rutear la inyección al
                # slot correcto cuando la task acepta más de un tipo,
                # alguien tiene que saber el T de ESTE 'chan' en runtime.
                # En vez de agregarle un tag de tipo a todo ScarChan (un
                # cambio de arquitectura mucho más grande, innecesario para
                # este único mecanismo), se deja acá la única pieza de
                # información que hace falta: el T que este 'chan_ty' ya
                # infirió de forma 100% estática, anotado en el propio nodo
                # Call para que interpreter.py lo lea en _eval_Call (ver
                # 'expr.chan_ty' ahí) sin tener que re-inferir tipos en
                # tiempo de ejecución.
                expr.chan_ty = chan_ty
                if handle_ty.name != TASK_MARK:
                    self._fail(
                        tr(f"'inject_chan': the first argument must be a "
                        f"TaskHandle (result of 'spawn'), got {handle_ty!r}",
                            f"'inject_chan': el primer argumento debe ser un "
                        f"TaskHandle (resultado de 'spawn'), se dio {handle_ty!r}"),
                        expr.args[0],
                    )
                    return TypeAnn(RESULT, [T_VOID])
                if chan_ty.name != CHAN_MARK:
                    self._fail(
                        tr(f"'inject_chan': the second argument must be "
                        f"Chan<T>, got {chan_ty!r}",
                            f"'inject_chan': el segundo argumento debe ser "
                        f"Chan<T>, se dio {chan_ty!r}"),
                        expr.args[1],
                    )
                    return TypeAnn(RESULT, [T_VOID])
                # handle_ty.args[1] es el nombre de la task spawneada (ver
                # el comentario en SpawnExpr, más arriba) -- si por algún
                # motivo no está (ej. 'spawn' con error previo, que ya
                # devuelve TypeAnn(TASK_MARK, [T_I32]) sin segundo elemento),
                # no hay task concreta contra la cual validar 'accepts':
                # ya se reportó un error aparte en ese 'spawn', no hace
                # falta uno más acá.
                if len(handle_ty.args) >= 2:
                    task_name = handle_ty.args[1].name
                    target = self.functions.get(task_name)
                    if target is not None and chan_ty not in target.accepts:
                        self._fail(
                            tr(f"'inject_chan': the task '{task_name}' did not declare that it "
                            f"accepts {chan_ty!r} by injection (add "
                            f"'accepts {chan_ty!r}' to its signature)",
                                f"'inject_chan': la task '{task_name}' no declaró "
                            f"aceptar {chan_ty!r} por inyección (agregar "
                            f"'accepts {chan_ty!r}' a su firma)"),
                            expr.args[1],
                        )
                # Mismo motivo que chan.send()/spawn: el canal cruza el
                # límite de la task destino, así que el emisor no puede
                # seguir usándolo -- de lo contrario dos tasks terminarían
                # compartiendo el mismo extremo emisor, la clase de ataque
                # que 06/08_ataque_region.scar prueban para otros casos.
                self._move_if_needed(expr.args[1], chan_ty, env)
                return TypeAnn(RESULT, [T_VOID])
            if fname == "accept_chan":
                # Contraparte de inject_chan(), llamada DESDE ADENTRO de la
                # propia task para recibir lo que le inyectaron. Sin
                # argumentos -- igual que chan_new()/vec_new(), no hay de
                # dónde inferir T sin la anotación del 'let' que la recibe
                # (ver marca_new_generico y el branch dedicado en
                # _check_stmt/LetStmt). Devuelve Option<Chan<T>>, no
                # Chan<T> directo ni Result<Chan<T>>: el mismo criterio que
                # ya usa chan.recv() (Option<T>, no Result<T>) -- que
                # todavía no haya llegado ninguna inyección no es un error,
                # es el estado normal de una task que arrancó sin
                # 'accepts' pendientes de resolver todavía.
                if not self._accept_chan_ok:
                    # El único sitio donde T tiene de
                    # dónde salir es la anotación de un 'let' (ver el branch
                    # dedicado en _check_stmt/LetStmt, que prende
                    # '_accept_chan_ok' justo antes de esta llamada). Fuera
                    # de eso -- 'while let Some(x) = accept_chan()', un
                    # 'accept_chan();' suelto, o anidado como argumento de
                    # otra llamada -- no hay forma honesta de saber T, así
                    # que antes esto devolvía Option<Chan<i32>> por default
                    # (i32 inventado) sin siquiera validar contra 'accepts'.
                    # Con más de un tipo aceptado eso ya no es solo
                    # cosmético: el runtime no tendría de qué slot drenar.
                    # Se rechaza en compilación en vez de adivinar.
                    self._fail(
                        tr("'accept_chan()' can only be used as the expression "
                        "of an annotated 'let', e.g. "
                        "'let x: Option<Chan<T>> = accept_chan()' -- there is no "
                        "other way for the compiler to know which T is "
                        "expected",
                            "'accept_chan()' solo puede usarse como la expresión "
                        "de un 'let' anotado, ej. "
                        "'let x: Option<Chan<T>> = accept_chan()' -- no hay "
                        "otra forma de que el compilador sepa qué T se "
                        "espera"),
                        expr,
                    )
                    return TypeAnn(OPTION_MARK, [TypeAnn(CHAN_MARK, [T_I32])])
                if expr.args:
                    self._fail(
                        tr(f"'accept_chan' takes no arguments, got "
                        f"{len(expr.args)}",
                            f"'accept_chan' no toma argumentos, se dieron "
                        f"{len(expr.args)}"),
                        expr,
                    )
                if not fn.is_task:
                    self._fail(
                        tr("'accept_chan' can only be used inside a 'task'",
                            "'accept_chan' solo puede usarse dentro de una 'task'"),
                        expr,
                    )
                elif not fn.accepts:
                    self._fail(
                        tr(f"'accept_chan': the task '{fn.name}' did not declare "
                        f"any type with 'accepts' in its signature",
                            f"'accept_chan': la task '{fn.name}' no declaró "
                        f"ningún tipo con 'accepts' en su firma"),
                        expr,
                    )
                return TypeAnn(OPTION_MARK, [TypeAnn(CHAN_MARK, [T_I32])])
            if fname == "vec_new":
                # Mismo mecanismo que chan_new() de arriba: aridad variable
                # (0 args de siempre, o 1 arg de capacidad inicial del
                # buffer -- ver scar_vec_new_<T> en codegen/). El caso
                # CON anotación (`let v: Vec<T> = vec_new(cap)`) lo maneja
                # el branch dedicado de _check_stmt/LetStmt, que valida
                # 'cap' ahí (de ahí que acá no haga falta duplicar el
                # chequeo si YA hay anotación -- pero sí es el único camino
                # que valida 'cap' para un 'vec_new(cap)' SIN anotación
                # alrededor, ej. pasado directo como argumento de otra
                # función).
                if len(expr.args) not in (0, 1):
                    self._fail(
                        tr(f"'vec_new' expects 0 or 1 argument(s) (optional initial "
                        f"buffer capacity), got "
                        f"{len(expr.args)}",
                            f"'vec_new' espera 0 o 1 argumento(s) (capacidad "
                        f"inicial opcional del buffer), se dieron "
                        f"{len(expr.args)}"),
                        expr,
                    )
                elif len(expr.args) == 1:
                    cap_ty = self._infer(expr.args[0], env, fn, ret_ty, expected_ty=T_I32)
                    if cap_ty != T_I32:
                        self._fail(
                            tr(f"'vec_new': the capacity must be i32, got {cap_ty!r}",
                                f"'vec_new': la capacidad debe ser i32, se dio {cap_ty!r}"),
                            expr.args[0],
                        )
                # Vec<i32> por default -- igual que chan_new(), T real lo
                # da la anotación del 'let' que lo recibe (ver
                # marca_new_generico), no esta llamada.
                return TypeAnn(VEC_MARK, [T_I32])
            if fname in MATH_F32 and len(expr.args) == len(BUILTIN_FN_TYPES[fname][0]):
                # de un f32 dan un f32 (types_.MATH_F32); de otro número siguen de largo, a su firma de f64
                tys = [self._infer(a, env, fn, ret_ty) for a in expr.args]
                if T_F32 in tys and all(
                        t == T_F32 or self._literal_to_type(a, "f32", beside=True) for a, t in zip(expr.args, tys)):
                    expr.math_f32 = True
                    return T_F32
            if fname in ("abs", "min", "max"):
                # abs/min/max de cualquier número,
                # exactos para enteros. abs(x) es del tipo de x; min/max siguen
                # la regla de una suma (i32 con i64 da i64, i32 con f64 da f64,
                # i64 con f64 es un error), y el argumento que se amplía se
                # marca igual que en una asignación.
                n_args = 1 if fname == "abs" else 2
                if len(expr.args) != n_args:
                    self._fail(tr(f"'{fname}' expects {n_args} argument(s), got {len(expr.args)}",
                        f"'{fname}' espera {n_args} argumento(s), se dieron {len(expr.args)}"), expr)
                    return T_F64
                tys = [self._infer(a, env, fn, ret_ty) for a in expr.args]
                for a, t in zip(expr.args, tys):
                    if not t.is_numeric():
                        self._fail(tr(f"'{fname}' expects a number ({_or_list(NUMERIC_TYPES)}), got {t!r}",
                            f"'{fname}' espera un número ({_or_list(NUMERIC_TYPES)}), se dio {t!r}"), a)
                        return T_F64
                if fname == "abs":
                    res = tys[0]
                else:
                    for adapts in [t for t in tys if t.name in LITERAL_ADAPTS]:
                        # min(x, 0.0) con x: f32: el literal es f32; max(b, 1) con b: u8, u8
                        tys = [adapts if (t != adapts and self._literal_to_type(a, adapts.name, beside=True))
                               else t for a, t in zip(expr.args, tys)]
                        break
                    res = numeric_result(tys[0], tys[1])
                    if res is None:
                        self._fail_i64_f64(expr, tys[0], tys[1], what=f"'{fname}'")
                        return T_F32 if T_F32 in tys else T_I64
                    for a, t in zip(expr.args, tys):
                        self._is_compatible(res, t, a)
                if res.is_integer():
                    expr.int_type = res.name
                return res
            if fname == "to_str":
                if len(expr.args) != 1:
                    self._fail(tr(f"'to_str' expects 1 argument, got {len(expr.args)}",
                        f"'to_str' espera 1 argumento, se dieron {len(expr.args)}"), expr)
                    return T_STR
                at = self._infer(expr.args[0], env, fn, ret_ty)
                if at.name not in SCALAR_TYPES_STR or at.args:
                    self._fail(tr(f"'to_str' converts a number, a bool or a str; got {at!r}",
                        f"'to_str' convierte un número, un bool o un str; se dio {at!r}"),
                               expr.args[0])
                return T_STR
            if fname in ("wrapping_add", "wrapping_sub", "wrapping_mul"):
                # La cuenta dando la vuelta, para los enteros sin signo:
                # los dos del mismo tipo sin signo,
                # o uno de ellos un número escrito.
                if len(expr.args) != 2:
                    self._fail(tr(f"'{fname}' expects 2 arguments, got {len(expr.args)}",
                        f"'{fname}' espera 2 argumentos, se dieron {len(expr.args)}"), expr)
                    return T_U8
                tys = [self._infer(a, env, fn, ret_ty) for a in expr.args]
                unsigned_ones = [t for t in tys if t.name in UNSIGNED_TYPES and not t.args]
                if not unsigned_ones:
                    self._fail(tr(f"'{fname}' is for unsigned integers ({', '.join(UNSIGNED_TYPES)}): it wraps around "
                               f"instead of panicking. Got {tys[0]!r} and {tys[1]!r}",
                        f"'{fname}' es para enteros sin signo ({', '.join(UNSIGNED_TYPES)}): da la vuelta "
                               f"en vez de un panic. Se dio {tys[0]!r} y {tys[1]!r}"), expr)
                    return T_U8
                # el más ancho de los dos: un u8 pasa solo a u32 (como en `x + d`)
                res = unsigned_ones[0]
                if len(unsigned_ones) == 2 and widens_to(unsigned_ones[0].name, unsigned_ones[1].name):
                    res = unsigned_ones[1]
                for a, t in zip(expr.args, tys):
                    if t == res or self._literal_to_type(a, res.name):
                        continue
                    if t.name in UNSIGNED_TYPES and not t.args and widens_to(t.name, res.name):
                        a.promote_to = res.name
                        continue
                    self._fail(tr(f"'{fname}' needs both of the same unsigned type (or one that "
                               f"converts to the other on its own): got {tys[0]!r} and {tys[1]!r}{self._hint(res, t)}",
                        f"'{fname}' necesita los dos del mismo tipo sin signo (o uno que "
                               f"pase solo al otro): se dio {tys[0]!r} y {tys[1]!r}{self._hint(res, t)}"), a)
                expr.int_type = res.name
                return res
            if fname in _CONVERSIONS:
                # Conversiones explícitas entre los números: to_<tipo> por cada
                # tipo numérico (types_.NUMERICOS).
                dest = _CONVERSIONS[fname]
                if len(expr.args) != 1:
                    self._fail(tr(f"'{fname}' expects 1 argument, got {len(expr.args)}",
                        f"'{fname}' espera 1 argumento, se dieron {len(expr.args)}"), expr)
                    return dest
                at = self._infer(expr.args[0], env, fn, ret_ty)
                if not at.is_numeric():
                    self._fail(tr(f"'{fname}' expects a number ({_or_list(NUMERIC_TYPES)}), got {at!r}",
                        f"'{fname}' espera un número ({_or_list(NUMERIC_TYPES)}), se dio {at!r}"), expr.args[0])
                expr.origin_type = at.name
                return dest
            if fname in BUILTIN_FN_TYPES:
                param_types, ret = BUILTIN_FN_TYPES[fname]
                # zip corta en el más corto -- si sobran args (aridad ya mal),
                # esos quedan sin expected_ty (None), que es el mismo default
                # seguro que ya tenía todo el código antes de este cambio.
                arg_types = [
                    self._infer(a, env, fn, ret_ty, expected_ty=pt)
                    for a, pt in zip(expr.args, param_types)
                ]
                arg_types += [
                    self._infer(a, env, fn, ret_ty)
                    for a in expr.args[len(param_types):]
                ]
                if len(arg_types) != len(param_types):
                    self._fail(tr(f"'{fname}' expects {len(param_types)} argument(s), got {len(arg_types)}",
                        f"'{fname}' espera {len(param_types)} argumento(s), se dieron {len(arg_types)}"), expr)
                else:
                    for i, (pt, at) in enumerate(zip(param_types, arg_types)):
                        if not self._is_compatible(pt, at, expr.args[i]):
                            self._fail(
                                tr(f"'{fname}' argument {i+1}: expected {pt!r}, got {at!r}"
                                f"{self._hint(pt, at)}",
                                    f"'{fname}' argumento {i+1}: se esperaba {pt!r}, se dio {at!r}"
                                f"{self._hint(pt, at)}"),
                                expr.args[i],
                            )
                return ret
            extern_target = self.extern_functions.get(fname)
            if extern_target is not None:
                # Misma forma que FnDecl para lo que _check_call_args necesita
                # (.params con .type_ann, .name) -- se reutiliza tal cual, sin
                # duplicar la lógica de aridad/tipos de argumentos.
                self._check_call_args(extern_target, expr.args, env, fn, ret_ty, call_node=expr)
                # FFI: un parámetro 'own T' TOMA POSESIÓN del handle
                # -- mismo mecanismo de _move_if_needed que ya usan spawn/
                # chan.send()/Vec.push()/Map.set() para lo mismo. Un
                # parámetro SIN 'own' es préstamo (no se mueve), así que
                # 'zc_stream_write(s, ...)' se puede llamar varias veces,
                # pero 'zc_stream_free(s)' (con 's: own ZStream' en su
                # firma) deja 's' movida -- un segundo uso, incluyendo un
                # segundo .free(), se rechaza como cualquier otro
                # use-after-move, cerrando double-free/use-after-close en
                # tiempo de compilación en vez de dejarlo como UB de C.
                for p, arg_expr in zip(extern_target.params, expr.args):
                    if p.consumes:
                        self._move_if_needed(arg_expr, p.type_ann, env)
                    if (p.type_ann is not None and p.type_ann.name == VEC_MARK
                            and self._lvalue_root_name(arg_expr) is None):
                        # Lo que C cambie vuelve al Vec, así que tiene
                        # que ser de alguien (y el nativo no tiene a quién
                        # devolverle un temporal para liberarlo).
                        self._fail(
                            tr(f"'{fname}': the Vec of the parameter '{p.name}' is lent to C and what C "
                            f"changes comes back to it: pass a variable (or a field), not a value "
                            f"built in the call",
                                f"'{fname}': el Vec del parámetro '{p.name}' se presta a C y lo que C "
                            f"cambie vuelve a él: pasa una variable (o un campo), no un valor "
                            f"armado en la llamada"),
                            arg_expr,
                        )
                return extern_target.return_type or T_VOID
            target = self.functions.get(fname)
            if target is None:
                self._fail(tr(f"undefined function: '{fname}'",
                    f"función no definida: '{fname}'"), expr)
                return T_I32
            if getattr(self, "carried", {}).get(fname) and not getattr(expr, "_carry_ok", False):
                self._fail(tr(f"what {fname}() returns keeps a slice of what it receives, and here it cannot be "
                           f"used directly: it is to the right of an 'and'/'or', in the condition of a "
                           f"'while', inside another value, or after another call in the same "
                           f"statement. Store it first with 'let c = {fname}(...)' and use 'c'",
                    f"lo que devuelve {fname}() guarda un pedazo de lo que recibe, y acá no se puede "
                           f"usar directo: está a la derecha de un 'and'/'or', en la condición de un "
                           f"'while', adentro de otro valor, o después de otra llamada de la misma "
                           f"sentencia. Guárdalo antes con 'let c = {fname}(...)' y usa 'c'"), expr)
            if getattr(self, "returned_fns", {}).get(fname) and not getattr(expr, "_view_ok", False):
                self._fail(tr(f"{fname}() returns a slice of what it receives (a view, not a Vec of its own), and "
                           f"here it cannot be used directly: it is to the right of an 'and'/'or', in the "
                           f"condition of a 'while', inside another value, or after another call in "
                           f"the same statement. Store it first with 'let p = {fname}(...)' and use 'p'",
                    f"{fname}() devuelve un pedazo de lo que recibe (una vista, no un Vec propio), y "
                           f"acá no se puede usar directo: está a la derecha de un 'and'/'or', en la "
                           f"condición de un 'while', adentro de otro valor, o después de otra llamada de "
                           f"la misma sentencia. Guárdalo antes con 'let p = {fname}(...)' y usa 'p'"),
                           expr)
            for j, (p, arg_expr) in enumerate(zip(target.params, expr.args)):
                if (isinstance(arg_expr, IfExpr) and self._if_gives_places(arg_expr)
                        and (self._borrowed_struct(fname, target, j)
                             or j in getattr(self, "borrowed_containers", {}).get(fname, ()))
                        and all(_trivial_arg(a) for k, a in enumerate(expr.args) if k != j)):
                    # `f(if c { a } else { b })` con f que solo lee: el if presta, no mueve. if_expr.py
                    # lleva la llamada a cada rama (`if c { f(a) } else { f(b) }`)
                    arg_expr.lends_to_call = expr
                # un lugar (`p.lista`, `m[i]`) pasado a un Vec/Map prestado se presta
                # en su sitio
                if (j in getattr(self, "borrowed_containers", {}).get(fname, ())
                        and isinstance(arg_expr, (IndexExpr, FieldAccess)) and Parser._is_place(arg_expr)):
                    arg_expr._in_place = True
                elif (isinstance(arg_expr, IndexExpr) and Parser._is_place(arg_expr)
                        and self._borrowed_struct(fname, target, j)):
                    # un elemento struct (`red[i]`, o `c` en `for c in red`) pasado a
                    # un parámetro struct que la fn no se queda ni devuelve: se
                    # presta en su sitio, como un struct en una variable
                    arg_expr._in_place = True
                elif (isinstance(arg_expr, FieldAccess) and self._goes_through_index(arg_expr.obj)
                        and Parser._is_place(arg_expr) and self._borrowed_struct(fname, target, j)):
                    # un campo struct de un elemento (`f(v[0].p)`): igual, se presta donde está
                    arg_expr._in_place = True
                elif isinstance(arg_expr, (IndexExpr, FieldAccess)) and Parser._is_place(arg_expr):
                    arg_expr._place_to_fn = (fname, self._why_not_lend(fname, target, j))
                if isinstance(arg_expr, SliceExpr):
                    self._check_slice_arg(fname, target, j, arg_expr, expr)
            self._check_view_aliases(fname, target, expr, env)
            generic_ret = self._check_call_args(target, expr.args, env, fn, ret_ty, call_node=expr)
            # Mismo mecanismo que usan spawn/chan.send()/.push()/.set()
            # (_move_if_needed) -- una `fn`/`task` normal (llamada directa,
            # sin `spawn`) también recibe sus parámetros por valor real en
            # el backend de C (ver gen_fn/_note_owner_transfer), así que un
            # Vec<T>/Map<K,V> pasado así deja de ser del llamador. Acotado a
            # Vec<T>/Map<K,V> a propósito: los structs de usuario siguen
            # recibiéndose por ALIAS en una `fn` normal (salvo los que la fn
            # consume, ver `consumed` abajo).
            consumed = getattr(self, "consumed_params", {}).get(fname, ())
            if target.type_params and getattr(expr, "_type_bindings", None) is not None:
                # a generic fn: what this instance keeps, with its T (as the C
                # sees it, which analyzes each instance)
                consumed = self._consumed_of_instance(fname, target, expr._type_bindings)
            borrowed = getattr(self, "borrowed_containers", {}).get(fname, ())
            for j, (p, arg_expr) in enumerate(zip(target.params, expr.args)):
                p_ty = p.type_ann or T_I32
                if p_ty.name in (VEC_MARK, MAP_MARK) and j in borrowed:
                    pass  # la fn lo recibe prestado: quien llama lo sigue teniendo
                elif p_ty.name in (VEC_MARK, MAP_MARK):
                    because = self.borrowed_reasons.get(fname, {}).get(j)
                    self._move_reason = (tr(f"{fname}() keeps its parameter '{p.name}' because it {because}",
                        f"{fname}() se queda con su parámetro '{p.name}' porque {because}")
                                        if because else None)
                    self._move_if_needed(arg_expr, p_ty, env)
                    self._move_reason = None
                elif (p_ty.name == OPTION_MARK and p_ty.args
                        and p_ty.args[0].name in (VEC_MARK, MAP_MARK)):
                    # an Option<Vec>/Option<Map>: the fn always gets it moved, as
                    # the C has it (_is_moved_container_type). Before, the caller
                    # could still use it, and a fn that grew the Vec left it
                    # pointing to freed memory.
                    self._move_reason = tr(f"{fname}() gets an Option<{p_ty.args[0].name}> moved "
                                           f"(parameter '{p.name}')",
                        f"{fname}() recibe movido un Option<{p_ty.args[0].name}> (parámetro '{p.name}')")
                    self._move_if_needed(arg_expr, p_ty, env)
                    self._move_reason = None
                elif (j in getattr(self, "consumed_option_params", {}).get(fname, ())
                        and p_ty.name == "Option" and p_ty.args and self._is_compound(p_ty.args[0].name)):
                    # Gemelo para Option<Struct> (la fn se queda con
                    # el contenido en algún camino): el argumento se mueve.
                    self._move_if_needed(arg_expr, p_ty, env)
                elif j in consumed and (self._is_compound(p_ty.name)
                                        or p_ty.name in (OPTION_MARK, RESULT)):
                    # Esta fn se queda con el struct (lo mete en un contenedor,
                    # lo embebe, lo devuelve envuelto...): el argumento se
                    # mueve, igual que un Vec/Map, para que el llamador no lo
                    # siga usando ni liberando mientras el contenedor lo tiene.
                    because = self.consumed_reasons.get(fname, {}).get(j)
                    if getattr(target, "from_prelude", False) and because:
                        # (a line of the prelude says nothing to the user)
                        because = re.sub(r" \((line|línea) \d+\)", "", because)
                    who_en, who_es, _ = self._call_who(target, expr)
                    if getattr(expr, "method_call", False) and j == 0:
                        keeps_en, keeps_es = (f"{who_en} keeps the value it is called on",
                                              f"{who_es} se queda con el valor sobre el que se llama")
                    else:
                        keeps_en, keeps_es = (f"{who_en} keeps its parameter '{p.name}'",
                                              f"{who_es} se queda con su parámetro '{p.name}'")
                    if who_en == f"'{target.name}'":
                        keeps_en = keeps_en.replace(who_en, f"{fname}()", 1)
                        keeps_es = keeps_es.replace(who_es, f"{fname}()", 1)
                    self._move_reason = (tr(keeps_en, keeps_es)
                                        + (tr(f" because it {because}", f" porque {because}") if because else ""))
                    self._move_if_needed(arg_expr, p_ty, env)
                    self._move_reason = None
            # Para una fn no genérica, `_check_call_args`
            # devuelve None (camino de siempre, sin cambios) y este 'or'
            # cae exactamente al mismo `target.return_type or T_VOID` de
            # antes -- para una fn genérica, ya viene sustituido (ver
            # `_check_generic_call_args`).
            return generic_ret if generic_ret is not None else (target.return_type or T_VOID)

        if isinstance(expr, MethodCall):
            if isinstance(expr.obj, (IndexExpr, FieldAccess)) and expr.method in self._PLACE_METHODS:
                # `m[i].len()`, `red[i].pesos.push(x)`: el método trabaja en el lugar
                expr.obj._in_place = True
            if isinstance(expr.obj, SliceExpr) and expr.method in ("sum", "dot", "accumulate", "fill",
                                                                    "copy_from", "dot_crelu", "accumulate_from",
                                                                    "dot_crelu2", "prefetch",
                                                                    "accumulate_product"):
                expr.obj._slice_ok = True  # w[a..b].sum(), .dot(x), .accumulate(x, k), .fill(x), .copy_from(x)
            for j, a in enumerate(expr.args):
                if vec_arg_is_read(expr.method, j):
                    if isinstance(a, (IndexExpr, FieldAccess)):
                        a._in_place = True  # el otro Vec se presta
                    elif isinstance(a, SliceExpr):
                        a._slice_ok = True
            if expr.method == "dot":
                for a in expr.args:
                    if isinstance(a, (IndexExpr, FieldAccess)):
                        a._in_place = True  # el otro Vec de punto se presta
                    elif isinstance(a, SliceExpr):
                        a._slice_ok = True  # x.dot(w[a..b])
            # The receiver of a method of an impl is its first argument, with the
            # rule of any argument (`v[i].area()` lends `v[i]` like `area(v[i])`).
            # Its type is looked at first as a place; if the method turns out to
            # be a builtin one, the receiver is looked at again as before.
            speculative = ((expr.method in getattr(self, "_method_names", ()) or expr.method == "copy")
                           and isinstance(expr.obj, (IndexExpr, FieldAccess))
                           and not getattr(expr.obj, "_in_place", False))
            if speculative:
                expr.obj._in_place = True
            obj_ty = self._infer(expr.obj, env, fn, ret_ty)
            if speculative:
                del expr.obj._in_place
            if self._method_call(expr, obj_ty) is not None:
                return self._infer_node(expr, env, fn, ret_ty, expected_ty)
            if expr.method == "copy" and (obj_ty.name in self.structs or obj_ty.name in self.arrays):
                if self._plain_copy(expr, obj_ty):
                    return self._infer_node(expr, env, fn, ret_ty, expected_ty)
                return obj_ty
            if speculative:
                obj_ty = self._infer(expr.obj, env, fn, ret_ty)
            if obj_ty.name == GPU_MARK and expr.method == "launch":
                return self._infer_launch(expr, env, fn, ret_ty)
            if obj_ty.name == GPUVEC_MARK and getattr(expr, "from_index", False) and obj_ty.args:
                elem = self._gpuvec_place(expr, obj_ty, fn)
                idx_ty = self._infer(expr.args[0], env, fn, ret_ty)
                if idx_ty != T_I32:
                    self._fail(tr(f"the '[...]' index must be i32, got {idx_ty!r}{self._hint(T_I32, idx_ty)}",
                                  f"el índice de '[...]' debe ser i32, se dio {idx_ty!r}{self._hint(T_I32, idx_ty)}"),
                               expr.args[0])
                got = self._infer(expr.args[1], env, fn, ret_ty, expected_ty=elem)
                if not self._is_compatible(elem, got, expr.args[1]):
                    self._fail(tr(f"'v[i] = ...' expects {elem!r}, got {got!r}{self._hint(elem, got)}",
                                  f"'v[i] = ...' espera {elem!r}, se dio {got!r}{self._hint(elem, got)}"), expr.args[1])
                return T_VOID
            if obj_ty.name in self.arrays:
                return self._infer_array_method(expr, obj_ty, env, fn, ret_ty)
            if getattr(expr, "from_index", False) and obj_ty.name != VEC_MARK:
                # `x[i] = valor` (el parser lo bajó a x.set(i, valor)) sobre algo
                # que no es un Vec: el error con la forma que se escribió
                if obj_ty == T_STR:
                    self._fail(tr("a str is not changed piece by piece with 's[i] = ...': build a new one "
                               "(for example with '+')",
                        "un str no se cambia por partes con 's[i] = ...': arma uno nuevo "
                               "(por ejemplo con '+')"), expr)
                else:
                    self._fail(tr(f"'{obj_ty!r}' cannot be indexed with '[...] = ...' (only a Vec or an Array can)",
                        f"'{obj_ty!r}' no es indexable con '[...] = ...' (solo un Vec o un Array lo son)"), expr)
                return T_VOID
            # El valor que entra a un Vec, Map o Chan toma el tipo
            # del elemento, como un argumento de fn: v.push(None) en un
            # Vec<Option<str>> o m.set(k, Err("x")) en un Map<K, Result<str>>.
            wants = self._method_expected(obj_ty, expr.method)
            if obj_ty.name == GPU_MARK and expr.method in Checker._GPU_MOVE_METHODS:
                arg_types = self._infer_gpu_move_args(expr, env, fn, ret_ty, expected_ty)
            else:
                arg_types = [
                    self._infer(a, env, fn, ret_ty,
                                expected_ty=wants[i] if i < len(wants) else None)
                    for i, a in enumerate(expr.args)
                ]
            if obj_ty.name == TASK_MARK:
                if expr.method == "join":
                    inner = obj_ty.args[0] if obj_ty.args else T_VOID
                    # lo que devuelve es de quien une: si nadie se queda con él, el nativo lo libera
                    expr.returns_str = inner == T_STR
                    expr.replace_type = inner
                    return inner
                self._fail(tr(f"Task has no method '.{expr.method}()'",
                    f"Task no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == CHAN_MARK:
                inner = obj_ty.args[0] if obj_ty.args else T_I32
                if expr.method == "send":
                    if len(arg_types) == 1:
                        if not self._is_compatible(inner, arg_types[0], expr.args[0]):
                            self._fail(tr(f"chan.send expects {inner!r}, got {arg_types[0]!r}"
                                       f"{self._hint(inner, arg_types[0])}",
                                f"chan.send espera {inner!r}, se dio {arg_types[0]!r}"
                                       f"{self._hint(inner, arg_types[0])}"), expr.args[0])
                        else:
                            # Mismo motivo que en 'spawn': un canal es la vía
                            # sancionada para cruzar el límite de una tarea, y
                            # ScarChan.send() en el intérprete NO copia — pasa la
                            # misma referencia al thread receptor. Si el valor no
                            # es Copy, hay que moverlo (que el emisor no lo pueda
                            # seguir usando), o dos threads terminan compartiendo
                            # el mismo struct mutable por esta puerta en vez de la
                            # de 'spawn'.
                            self._move_if_needed(expr.args[0], arg_types[0], env)
                    return T_VOID
                if expr.method in ("recv", "try_recv"):
                    # try_recv(): no espera; None
                    # si en este momento no hay nada encolado
                    return TypeAnn(OPTION_MARK, [inner])
                if expr.method == "close":
                    return T_VOID
                if expr.method in ("sender", "receiver"):
                    return obj_ty
                self._fail(tr(f"Chan has no method '.{expr.method}()'",
                    f"Chan no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == COMP_MARK:
                # t.get(i) / t.set(i, x): atómicos relajados de 64 bits;
                # t.clone(): otra referencia al MISMO arreglo (no copia nada)
                if expr.method == "get":
                    self._check_comp_args(expr, arg_types, [T_I32])
                    return T_U64
                if expr.method == "set":
                    self._check_comp_args(expr, arg_types, [T_I32, T_U64])
                    return T_VOID
                if expr.method == "prefetch":
                    # t.prefetch(i): le pide a la memoria la entrada i antes de
                    # leerla (no lee ni cambia nada; fuera de rango es un panic)
                    self._check_comp_args(expr, arg_types, [T_I32])
                    return T_VOID
                if expr.method == "set_pair":
                    # t.set_pair(i, a, b): t[i] = a y t[i + 1] = b de una vez (i par):
                    # quien los lee con buscar_par ve los dos de antes o los dos nuevos
                    self._check_comp_args(expr, arg_types, [T_I32, T_U64, T_U64])
                    return T_VOID
                if expr.method == "find_pair":
                    # t.find_pair(i, a): lee t[i] y t[i + 1] de una vez (i par); si
                    # t[i] es a, Some(t[i + 1]), si no None (una tabla de
                    # transposición: la clave y el dato, sin la cuenta clave ^ dato)
                    self._check_comp_args(expr, arg_types, [T_I32, T_U64])
                    return TypeAnn(OPTION_MARK, [T_U64])
                if expr.method == "len":
                    self._check_comp_args(expr, arg_types, [])
                    return T_I32
                if expr.method == "clone":
                    self._check_comp_args(expr, arg_types, [])
                    return TypeAnn(COMP_MARK)
                self._fail(tr(f"Shared has no method '.{expr.method}()'",
                    f"Shared no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == GPU_MARK:
                return self._check_gpu_method(expr, arg_types, expected_ty)
            if obj_ty.name == GPUVEC_MARK:
                if expr.method == "len":
                    self._check_comp_args(expr, arg_types, [])
                    return T_I32
                self._fail(tr(f"GpuVec has no method '.{expr.method}()' (the Gpu does the work: "
                              f"g.download(v), g.accumulate_product(c, a, b, m, k, n)...)",
                              f"GpuVec no tiene método '.{expr.method}()' (el trabajo lo hace la Gpu: "
                              f"g.download(v), g.accumulate_product(c, a, b, m, k, n)...)"), expr)
                return T_I32
            if obj_ty.name == PIPE_MARK:
                if expr.method in ("read_fd", "write_fd"):
                    return T_I32
                self._fail(tr(f"Pipe has no method '.{expr.method}()'",
                    f"Pipe no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == FILE_MARK:
                if expr.method == "read_all":
                    return TypeAnn(RESULT, [T_STR])
                if expr.method in ("read_bytes", "read_u8"):
                    self._check_read_bytes(expr, arg_types, "file")
                    return TypeAnn(RESULT, [TypeAnn(VEC_MARK, [_READ_ELEM[expr.method]])])
                if expr.method == "write":
                    if len(arg_types) == 1 and not self._is_compatible(T_STR, arg_types[0]):
                        self._fail(tr(f"file.write expects str, got {arg_types[0]!r}",
                            f"file.write espera str, se dio {arg_types[0]!r}"), expr.args[0])
                    return TypeAnn(RESULT, [T_I32])
                if expr.method == "write_bytes":
                    self._check_write_bytes(expr, arg_types, "file")
                    return TypeAnn(RESULT, [T_I32])
                # read_f32(n) / write_f32(v): un Vec<f32> entero, 4 bytes por número
                # en little endian (los pesos de una red); n y lo que devuelve
                # write_f32 cuentan números, no bytes
                if expr.method == "read_f32":
                    if len(arg_types) != 1 or arg_types[0] != T_I32:
                        self._fail(tr(f"file.read_f32 expects an i32 (how many numbers), got {arg_types}",
                            f"file.read_f32 espera un i32 (cantidad de números), se dio {arg_types}"), expr)
                    return TypeAnn(RESULT, [TypeAnn(VEC_MARK, [T_F32])])
                if expr.method == "write_f32":
                    if len(arg_types) != 1 or arg_types[0] != TypeAnn(VEC_MARK, [T_F32]):
                        self._fail(tr(f"file.write_f32 expects a Vec<f32>, got {arg_types}",
                            f"file.write_f32 espera un Vec<f32>, se dio {arg_types}"), expr)
                    return TypeAnn(RESULT, [T_I32])
                if expr.method == "close":
                    return T_VOID
                self._fail(tr(f"File has no method '.{expr.method}()'",
                    f"File no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == SOCKET_MARK:
                if expr.method == "read":
                    return TypeAnn(RESULT, [T_STR])
                if expr.method in ("read_bytes", "read_u8"):
                    self._check_read_bytes(expr, arg_types, "socket")
                    return TypeAnn(RESULT, [TypeAnn(VEC_MARK, [_READ_ELEM[expr.method]])])
                if expr.method == "write":
                    if len(arg_types) == 1 and not self._is_compatible(T_STR, arg_types[0]):
                        self._fail(tr(f"socket.write expects str, got {arg_types[0]!r}",
                            f"socket.write espera str, se dio {arg_types[0]!r}"), expr.args[0])
                    return TypeAnn(RESULT, [T_I32])
                if expr.method == "write_bytes":
                    self._check_write_bytes(expr, arg_types, "socket")
                    return TypeAnn(RESULT, [T_I32])
                if expr.method == "close":
                    return T_VOID
                self._fail(tr(f"Socket has no method '.{expr.method}()'",
                    f"Socket no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == LISTENER_MARK:
                if expr.method == "accept":
                    return TypeAnn(RESULT, [TypeAnn(SOCKET_MARK)])
                if expr.method == "close":
                    return T_VOID
                if expr.method == "port":
                    # el puerto en que escucha: con tcp_listen(0) lo elige el
                    # sistema (uno libre); -1 si ya se cerró
                    return T_I32
                self._fail(tr(f"Listener has no method '.{expr.method}()'",
                    f"Listener no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == VEC_MARK:
                inner = obj_ty.args[0] if obj_ty.args else T_I32
                if expr.method == "push":
                    if len(arg_types) == 1:
                        if not self._is_compatible(inner, arg_types[0], expr.args[0]):
                            self._fail(tr(f"vec.push expects {inner!r}, got {arg_types[0]!r}"
                                       f"{self._hint(inner, arg_types[0])}",
                                f"vec.push espera {inner!r}, se dio {arg_types[0]!r}"
                                       f"{self._hint(inner, arg_types[0])}"), expr.args[0])
                        else:
                            # Mismo razonamiento que chan.send(): empujar un
                            # valor no-Copy al Vec le transfiere la propiedad
                            # (ScarVec.push() en el intérprete guarda la misma
                            # referencia, no una copia) — si el emisor pudiera
                            # seguir usando la variable original, dos lugares
                            # (el Vec y la variable) apuntarían al mismo struct
                            # mutable, la misma clase de ataque que 06/08.
                            self._move_if_needed(expr.args[0], arg_types[0], env)
                    else:
                        self._fail(tr(f"vec.push expects 1 argument, got {len(arg_types)}",
                            f"vec.push espera 1 argumento, se dieron {len(arg_types)}"), expr)
                    return T_VOID
                if expr.method == "get":
                    if len(arg_types) != 1 or arg_types[0] != T_I32:
                        self._fail(tr(f"vec.get expects an i32 index, got {arg_types}",
                            f"vec.get espera un índice i32, se dio {arg_types}"), expr)
                    return TypeAnn(OPTION_MARK, [inner])
                if expr.method == "pop":
                    return TypeAnn(OPTION_MARK, [inner])
                if expr.method == "set":
                    # Mutación indexada (la usa el tape de Grad<T>), a
                    # diferencia de push() no cambia len -- el índice tiene
                    # que existir ya (chequeado en runtime, ver ScarVec.set()
                    # en el intérprete / scar_vec_set_<T> en codegen/).
                    if len(arg_types) != 2:
                        self._fail(tr(f"vec.set expects 2 arguments (index, value), got {len(arg_types)}",
                            f"vec.set espera 2 argumentos (índice, valor), se dieron {len(arg_types)}"), expr)
                    else:
                        shape = "'v[i] = ...'" if getattr(expr, "from_index", False) else "vec.set"
                        if arg_types[0] != T_I32:
                            self._fail(tr(f"{shape} expects an i32 index, got {arg_types[0]!r}"
                                       f"{self._hint(T_I32, arg_types[0])}",
                                f"{shape} espera un índice i32, se dio {arg_types[0]!r}"
                                       f"{self._hint(T_I32, arg_types[0])}"), expr.args[0])
                        if not self._is_compatible(inner, arg_types[1], expr.args[1]):
                            self._fail(tr(f"{shape} expects {inner!r}, got {arg_types[1]!r}"
                                       f"{self._hint(inner, arg_types[1])}",
                                f"{shape} espera {inner!r}, se dio {arg_types[1]!r}"
                                       f"{self._hint(inner, arg_types[1])}"), expr.args[1])
                        else:
                            # Mismo razonamiento que vec.push(): el valor que
                            # entra al Vec le transfiere la propiedad al Vec.
                            self._move_if_needed(expr.args[1], arg_types[1], env)
                    return T_VOID
                if expr.method == "replace":
                    # v.replace(i, x) pone x en el lugar i y devuelve
                    # el que estaba, sin copiarlo (pasa a ser de quien llama).
                    # x entra al Vec como en set() (se mueve).
                    if len(arg_types) != 2:
                        self._fail(tr(f"vec.replace expects 2 arguments (index, value), got {len(arg_types)}",
                            f"vec.replace espera 2 argumentos (índice, valor), se dieron {len(arg_types)}"), expr)
                    else:
                        if arg_types[0] != T_I32:
                            self._fail(tr(f"vec.replace expects an i32 index, got {arg_types[0]!r}",
                                f"vec.replace espera un índice i32, se dio {arg_types[0]!r}"), expr.args[0])
                        if not self._is_compatible(inner, arg_types[1], expr.args[1]):
                            self._fail(tr(f"vec.replace expects {inner!r}, got {arg_types[1]!r}"
                                       f"{self._hint(inner, arg_types[1])}",
                                f"vec.replace espera {inner!r}, se dio {arg_types[1]!r}"
                                       f"{self._hint(inner, arg_types[1])}"), expr.args[1])
                        else:
                            self._move_if_needed(expr.args[1], arg_types[1], env)
                    # el nativo libera el str que devuelve si nadie se queda
                    # con él (no sabe el tipo sin el entorno)
                    expr.returns_str = inner == T_STR
                    # en una fn genérica inner puede ser T: el codegen lo
                    # resuelve en cada instancia (Vec<T> con T = str)
                    expr.replace_type = inner
                    return inner
                if expr.method == "len":
                    return T_I32
                if expr.method == "fill":
                    # v.fill(x): cada elemento queda en x, en su lugar; el largo no
                    # cambia. Para números y bool: con
                    # elementos con dueño habría que copiar x en cada lugar.
                    if inner.name not in SCALAR_TYPES:
                        self._fail(tr(f"'.fill()' is for a Vec of numbers or bool ({_or_list(SCALAR_TYPES)}), and "
                                   f"this one is {obj_ty!r}: for a Vec of strings, structs or Vec, walk it with a "
                                   f"while and change each element with set",
                            f"'.fill()' es para un Vec de números o bool ({_or_list(SCALAR_TYPES)}), y "
                                   f"este es {obj_ty!r}: para un Vec de textos, structs o Vec, recorre con un "
                                   f"while y cambia cada elemento con set"), expr)
                        return T_VOID
                    if len(arg_types) != 1:
                        self._fail(tr(f"vec.fill(x) takes 1 argument, got {len(arg_types)}",
                            f"vec.fill(x) lleva 1 argumento, se dieron {len(arg_types)}"), expr)
                        return T_VOID
                    if not self._is_compatible(inner, arg_types[0], expr.args[0]):
                        self._fail(tr(f"vec.fill() expects {inner!r}, got {arg_types[0]!r}"
                                   f"{self._hint(inner, arg_types[0])}",
                            f"vec.fill() espera {inner!r}, se dio {arg_types[0]!r}"
                                   f"{self._hint(inner, arg_types[0])}"), expr.args[0])
                    elif not self._simple_read(expr.args[0]):
                        # el valor se calcula antes de llenar: si una llamada cambiara
                        # el mismo Vec, el binario y el intérprete no podrían dar lo mismo
                        self._fail(tr("the value of vec.fill(x) cannot call a function: store it first "
                                   "in a variable (`let x = ...`)",
                            "el valor de vec.fill(x) no puede llamar a una función: guárdalo primero "
                                   "en una variable (`let x = ...`)"), expr.args[0])
                    if not Parser._is_place(expr.obj) and not isinstance(expr.obj, SliceExpr):
                        self._fail(tr("'.fill()' changes the Vec in place: it must be in a variable or in a field",
                            "'.fill()' cambia el Vec en su lugar: tiene que estar en una variable o en un campo"),
                                   expr)
                    expr.fill_type = inner.name
                    return T_VOID
                if expr.method == "copy_from":
                    # a.copy_from(b): a[i] = b[i], los dos del mismo largo (si no,
                    # panic). Si son dos pedazos del mismo Vec que se pisan, da lo
                    # mismo que copiar b aparte primero (memmove).
                    if inner.name not in NUMERIC_TYPES:
                        self._fail(tr(f"'.copy_from()' is for a Vec of numbers ({_or_list(NUMERIC_TYPES)}), and this one is "
                                   f"{obj_ty!r}",
                            f"'.copy_from()' es para un Vec de números ({_or_list(NUMERIC_TYPES)}), y este es "
                                   f"{obj_ty!r}"), expr)
                        return T_VOID
                    if len(arg_types) != 1:
                        self._fail(tr(f"vec.copy_from(other) takes 1 argument, got {len(arg_types)}",
                            f"vec.copy_from(otro) lleva 1 argumento, se dieron {len(arg_types)}"), expr)
                        return T_VOID
                    if arg_types[0] != obj_ty:
                        self._fail(tr(f"vec.copy_from() expects another {obj_ty!r}, got {arg_types[0]!r}",
                            f"vec.copy_from() espera otro {obj_ty!r}, se dio {arg_types[0]!r}"), expr.args[0])
                    elif not Parser._is_place(expr.args[0]) and not isinstance(expr.args[0], SliceExpr):
                        self._fail(tr("the Vec of vec.copy_from(other) must be in a variable or in a field: "
                                   "store the result first (`let other = ...`)",
                            "el Vec de vec.copy_from(otro) tiene que estar en una variable o en un campo: "
                                   "guarda primero el resultado (`let otro = ...`)"), expr.args[0])
                    if not Parser._is_place(expr.obj) and not isinstance(expr.obj, SliceExpr):
                        self._fail(tr("'.copy_from()' changes the Vec in place: it must be in a variable or in a field",
                            "'.copy_from()' cambia el Vec en su lugar: tiene que estar en una variable o en un campo"),
                                   expr)
                    expr.reduction_type = inner.name
                    return T_VOID
                if expr.method == "dot_crelu":
                    # a.dot_crelu(w, tope): la suma de clamp(a[i], 0, tope) * w[i],
                    # exacta. Para la salida de una red NNUE: Vec<i16> da i32 y
                    # Vec<i32> da i64; panic si tope < 0, si los largos no son
                    # iguales o si la suma no cabe en el tipo del resultado.
                    res = TypeAnn(CRELU_RESULT.get(inner.name, "i32"))
                    if inner.name not in CRELU_RESULT:
                        self._fail(tr(f"'.dot_crelu()' is for a Vec<i16> or a Vec<i32>, and this one is {obj_ty!r}",
                            f"'.dot_crelu()' es para un Vec<i16> o un Vec<i32>, y este es {obj_ty!r}"), expr)
                        return res
                    if len(arg_types) != 2:
                        self._fail(tr(f"vec.dot_crelu(w, cap) takes 2 arguments, got {len(arg_types)}",
                            f"vec.dot_crelu(w, tope) lleva 2 argumentos, se dieron {len(arg_types)}"), expr)
                        return res
                    if arg_types[0] != obj_ty:
                        self._fail(tr(f"vec.dot_crelu() expects another {obj_ty!r}, got {arg_types[0]!r}",
                            f"vec.dot_crelu() espera otro {obj_ty!r}, se dio {arg_types[0]!r}"), expr.args[0])
                    elif not Parser._is_place(expr.args[0]) and not isinstance(expr.args[0], SliceExpr):
                        self._fail(tr("the Vec of vec.dot_crelu(w, cap) must be in a variable or in a field: "
                                   "store the result first (`let w = ...`)",
                            "el Vec de vec.dot_crelu(w, tope) tiene que estar en una variable o en un campo: "
                                   "guarda primero el resultado (`let w = ...`)"), expr.args[0])
                    if not self._is_compatible(inner, arg_types[1], expr.args[1]):
                        self._fail(tr(f"the cap of vec.dot_crelu(w, cap) is {inner!r}, got {arg_types[1]!r}"
                                   f"{self._hint(inner, arg_types[1])}",
                            f"el tope de vec.dot_crelu(w, tope) es {inner!r}, se dio {arg_types[1]!r}"
                                   f"{self._hint(inner, arg_types[1])}"), expr.args[1])
                    expr.reduction_type = inner.name
                    return res
                if expr.method in ("accumulate_from", "dot_crelu2", "prefetch"):
                    return self._vec_nnue(expr, obj_ty, inner, arg_types)
                if expr.method == "accumulate_product":
                    # c.accumulate_product(a, b, m, k, n): c (m x n) += a (m x k) · b
                    # (k x n), las tres fila por fila. Cada c[i][j] suma sus productos
                    # en orden, así que el binario (por mosaicos, con SIMD) da lo mismo
                    # que el intérprete. Los largos se revisan al correr (panic), y c
                    # no puede pisarse con a ni con b (panic).
                    if inner.name not in ("f32", "f64"):
                        self._fail(tr(f"'.accumulate_product()' is for a Vec<f32> or a Vec<f64>, and this one is {obj_ty!r}",
                            f"'.accumulate_product()' es para un Vec<f32> o un Vec<f64>, y este es {obj_ty!r}"),
                                   expr)
                        return T_VOID
                    if len(arg_types) != 5:
                        self._fail(tr("c.accumulate_product(a, b, m, k, n) takes 5 arguments, "
                                   f"got {len(arg_types)}",
                            "c.accumulate_product(a, b, m, k, n) lleva 5 argumentos, "
                                   f"se dieron {len(arg_types)}"), expr)
                        return T_VOID
                    for j, what in ((0, "a"), (1, "b")):
                        if arg_types[j] != obj_ty:
                            self._fail(tr(f"in c.accumulate_product(a, b, m, k, n), {what} must be another {obj_ty!r}, "
                                       f"got {arg_types[j]!r}",
                                f"en c.accumulate_product(a, b, m, k, n), {what} tiene que ser otro {obj_ty!r}, "
                                       f"se dio {arg_types[j]!r}"), expr.args[j])
                        elif not Parser._is_place(expr.args[j]) and not isinstance(expr.args[j], SliceExpr):
                            self._fail(tr(f"the Vec {what} of c.accumulate_product(a, b, m, k, n) must be in a "
                                       f"variable or in a field: store the result first (`let {what} = ...`)",
                                f"el Vec {what} de c.accumulate_product(a, b, m, k, n) tiene que estar en una "
                                       f"variable o en un campo: guarda primero el resultado (`let {what} = ...`)"),
                                       expr.args[j])
                    for j, what in ((2, "m"), (3, "k"), (4, "n")):
                        if not self._is_compatible(T_I32, arg_types[j], expr.args[j]):
                            self._fail(tr(f"{what} of c.accumulate_product(a, b, m, k, n) is an i32, got "
                                       f"{arg_types[j]!r}{self._hint(T_I32, arg_types[j])}",
                                f"{what} de c.accumulate_product(a, b, m, k, n) es un i32, se dio "
                                       f"{arg_types[j]!r}{self._hint(T_I32, arg_types[j])}"), expr.args[j])
                    if not Parser._is_place(expr.obj) and not isinstance(expr.obj, SliceExpr):
                        self._fail(tr("'.accumulate_product()' changes the Vec in place: it must be in a "
                                   "variable or in a field",
                            "'.accumulate_product()' cambia el Vec en su lugar: tiene que estar en una "
                                   "variable o en un campo"), expr)
                    expr.reduction_type = inner.name
                    return T_VOID
                if expr.method == "accumulate":
                    # a.accumulate(b, k): a[i] = a[i] + k * b[i] en su lugar.
                    # Cada elemento se calcula solo, así que el binario lo hace con
                    # SIMD y da lo mismo que el intérprete. Con enteros (i32, i64) la
                    # cuenta de cada elemento es exacta, y si no cabe en el tipo es panic.
                    if inner.name not in NUMERIC_TYPES:
                        self._fail(tr(f"'.accumulate()' is for a Vec of numbers ({_or_list(NUMERIC_TYPES)}), and this one is "
                                   f"{obj_ty!r}",
                            f"'.accumulate()' es para un Vec de números ({_or_list(NUMERIC_TYPES)}), y este es "
                                   f"{obj_ty!r}"), expr)
                        return T_VOID
                    if len(arg_types) != 2:
                        self._fail(tr(f"vec.accumulate(other, k) takes 2 arguments, got {len(arg_types)}",
                            f"vec.accumulate(otro, k) lleva 2 argumentos, se dieron {len(arg_types)}"), expr)
                        return T_VOID
                    if arg_types[0] != obj_ty and not self._narrower_vec(arg_types[0], inner):
                        self._fail(tr(f"vec.accumulate() expects another {obj_ty!r}",
                                      f"vec.accumulate() espera otro {obj_ty!r}")
                                   + (tr(f" (or a Vec of an integer that converts to {inner!r} on its own, like Vec<i8>)",
                                       f" (o un Vec de un entero que pase solo a {inner!r}, como Vec<i8>)")
                                      if inner.name in INTEGER_TYPES else "")
                                   + tr(f", got {arg_types[0]!r}",
                                       f", se dio {arg_types[0]!r}"), expr.args[0])
                    elif not Parser._is_place(expr.args[0]) and not isinstance(expr.args[0], SliceExpr):
                        self._fail(tr("the Vec of vec.accumulate(other, k) must be in a variable or in a field: "
                                   "store the result first (`let other = ...`)",
                            "el Vec de vec.accumulate(otro, k) tiene que estar en una variable o en un campo: "
                                   "guarda primero el resultado (`let otro = ...`)"), expr.args[0])
                    if not self._is_compatible(inner, arg_types[1], expr.args[1]):
                        self._fail(tr(f"the number of vec.accumulate(other, k) is {inner!r}, got {arg_types[1]!r}"
                                   f"{self._hint(inner, arg_types[1])}",
                            f"el número de vec.accumulate(otro, k) es {inner!r}, se dio {arg_types[1]!r}"
                                   f"{self._hint(inner, arg_types[1])}"), expr.args[1])
                    if not Parser._is_place(expr.obj) and not isinstance(expr.obj, SliceExpr):
                        self._fail(tr("'.accumulate()' changes the Vec in place: it must be in a variable or in a field",
                            "'.accumulate()' cambia el Vec en su lugar: tiene que estar en una variable o en un campo"),
                                   expr)
                    expr.reduction_type = inner.name
                    return T_VOID
                if expr.method in ("sum", "dot"):
                    # v.sum() y a.dot(b):
                    # para un Vec de números; los decimales se suman en 16 carriles
                    # con el orden fijo del diseño, los enteros dan la suma exacta
                    # (panic si no cabe). Devuelven el tipo del elemento.
                    if self._type_param_bound_ops(inner, fn):
                        # un Vec<T> vacío en el intérprete no sabe si su suma es 0 o
                        # 0.0 (no sabe qué es T); el binario sí: por ahora, solo con
                        # el tipo concreto
                        self._fail(tr(f"'.{expr.method}()' is not available yet for a Vec<{inner!r}> of a generic fn: "
                                   f"walk it with v[i] (or call it from where the type is concrete)",
                            f"'.{expr.method}()' todavía no está para un Vec<{inner!r}> de una fn genérica: "
                                   f"recorre con v[i] (o llama desde donde el tipo es concreto)"), expr)
                        return inner
                    if inner.name not in NUMERIC_TYPES:
                        self._fail(tr(f"'.{expr.method}()' is for a Vec of numbers ({_or_list(NUMERIC_TYPES)}), "
                                   f"and this one is {obj_ty!r}",
                            f"'.{expr.method}()' es para un Vec de números ({_or_list(NUMERIC_TYPES)}), "
                                   f"y este es {obj_ty!r}"), expr)
                        return inner
                    # el intérprete necesita el tipo para el cero de un Vec vacío
                    expr.reduction_type = inner.name
                    if expr.method == "sum":
                        if arg_types:
                            self._fail(tr(f"vec.sum() takes no arguments, got {len(arg_types)}",
                                f"vec.sum() no lleva argumentos, se dieron {len(arg_types)}"), expr)
                        return inner
                    if len(arg_types) != 1:
                        self._fail(tr(f"vec.dot(other) takes 1 argument, got {len(arg_types)}",
                            f"vec.dot(otro) lleva 1 argumento, se dieron {len(arg_types)}"), expr)
                        return inner
                    if arg_types[0] != obj_ty:
                        self._fail(tr(f"vec.dot() expects another {obj_ty!r}, got {arg_types[0]!r}",
                            f"vec.dot() espera otro {obj_ty!r}, se dio {arg_types[0]!r}"), expr.args[0])
                    elif not Parser._is_place(expr.args[0]) and not isinstance(expr.args[0], SliceExpr):
                        # el otro Vec se presta, no se mueve: tiene que tener dueña
                        # (un Vec temporal no lo soltaría nadie)
                        self._fail(tr("the Vec of vec.dot(other) must be in a variable or in a field: "
                                   "store the result first (`let other = ...`)",
                            "el Vec de vec.dot(otro) tiene que estar en una variable o en un campo: "
                                   "guarda primero el resultado (`let otro = ...`)"), expr.args[0])
                    return inner
                self._fail(tr(f"Vec has no method '.{expr.method}()'",
                    f"Vec no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == MAP_MARK:
                key_ty = obj_ty.args[0] if obj_ty.args else T_I32
                val_ty = obj_ty.args[1] if len(obj_ty.args) > 1 else T_I32
                if expr.method == "set":
                    if len(arg_types) != 2:
                        self._fail(tr(f"map.set expects 2 arguments (key, value), got {len(arg_types)}",
                            f"map.set espera 2 argumentos (key, value), se dieron {len(arg_types)}"), expr)
                    else:
                        if not self._is_compatible(key_ty, arg_types[0], expr.args[0]):
                            self._fail(tr(f"map.set expects key {key_ty!r}, got {arg_types[0]!r}",
                                f"map.set espera key {key_ty!r}, se dio {arg_types[0]!r}"), expr.args[0])
                        if not self._is_compatible(val_ty, arg_types[1], expr.args[1]):
                            self._fail(tr(f"map.set expects value {val_ty!r}, got {arg_types[1]!r}",
                                f"map.set espera value {val_ty!r}, se dio {arg_types[1]!r}"), expr.args[1])
                        else:
                            # Mismo razonamiento que vec.push()/chan.send(): guardar
                            # un valor no-Copy en el Map le transfiere la propiedad
                            # (ScarMap.set() en el intérprete guarda la misma
                            # referencia, no una copia).
                            self._move_if_needed(expr.args[1], arg_types[1], env)
                    return T_VOID
                if expr.method == "get":
                    if len(arg_types) != 1 or not self._is_compatible(key_ty, arg_types[0], expr.args[0]):
                        self._fail(tr(f"map.get expects a key {key_ty!r}, got {arg_types}",
                            f"map.get espera una key {key_ty!r}, se dio {arg_types}"), expr)
                    return TypeAnn(OPTION_MARK, [val_ty])
                if expr.method == "remove":
                    if len(arg_types) != 1 or not self._is_compatible(key_ty, arg_types[0], expr.args[0]):
                        self._fail(tr(f"map.remove expects a key {key_ty!r}, got {arg_types}",
                            f"map.remove espera una key {key_ty!r}, se dio {arg_types}"), expr)
                    return TypeAnn(OPTION_MARK, [val_ty])
                if expr.method == "len":
                    return T_I32
                self._fail(tr(f"Map has no method '.{expr.method}()'",
                    f"Map no tiene método '.{expr.method}()'"), expr)
                return T_I32
            if obj_ty.name == "str":
                # Métodos de solo lectura sobre str. A diferencia de la
                # concatenación, ninguno de estos aloca memoria nueva --
                # .len() cuenta, .contains()/.starts_with()/.ends_with() solo
                # comparan -- así que no interactúan con el ownership
                # tracking. .len() está TANTO como función global (len(s))
                # como método (s.len()).
                if expr.method == "len":
                    if arg_types:
                        self._fail(tr(f"'.len()' takes no arguments, got {len(arg_types)}",
                            f"'.len()' no toma argumentos, se dieron {len(arg_types)}"), expr)
                    return T_I32
                if expr.method in ("contains", "starts_with", "ends_with"):
                    if len(arg_types) != 1 or arg_types[0] != T_STR:
                        self._fail(
                            tr(f"'.{expr.method}()' expects a str argument, got {arg_types}",
                                f"'.{expr.method}()' espera un argumento str, se dio {arg_types}"),
                            expr,
                        )
                    return T_BOOL
                self._fail(tr(f"str has no method '.{expr.method}()'",
                    f"str no tiene método '.{expr.method}()'"), expr)
                return T_I32
            self._fail(tr(f"type '{obj_ty!r}' has no method '.{expr.method}()'",
                f"tipo '{obj_ty!r}' no tiene método '.{expr.method}()'"), expr)
            return T_I32

        self._fail(tr(f"expression not supported by the checker: {type(expr).__name__}",
            f"expresión no soportada por el checker: {type(expr).__name__}"), expr)
        return T_I32

    def _borrowed_struct(self, fname, target, j):
        """El parámetro j de fname es un struct común que la fn recibe prestado:
        no se lo queda (consumed_params) ni lo devuelve (returned_params). Solo
        fns normales y no genéricas, que son las que tienen esas tablas."""
        if target.is_task or target.type_params or j >= len(target.params):
            return False
        ty = target.params[j].type_ann
        if ty is None:
            return False
        is_enum = ty.name in self.enums   # pieza 4: un enum (también genérico), como un struct
        if not is_enum and (ty.args or ty.name not in self.structs):
            return False
        return (j not in getattr(self, "consumed_params", {}).get(fname, ())
                and j not in getattr(self, "returned_params", {}).get(fname, ()))

    def _place_to_fn_text(self, expr):
        info = getattr(expr, "_place_to_fn", None)
        if info is None:
            return ""
        fname, reason = info
        return tr(f" (here it is passed to {fname}(), which {reason})",
            f" (acá se le pasa a {fname}(), que {reason})") if reason else tr(f" (here it is passed to {fname}())",
            f" (acá se le pasa a {fname}())")

    def _why_not_lend(self, fname, target, j):
        """Por qué un elemento de un Vec no se puede pasar al parámetro j de fname
        (para el mensaje), o None."""
        if target.is_task:
            return tr("it is a task", "es una task")
        if target.type_params:
            return tr("it is generic", "es genérica")
        if j in getattr(self, "consumed_params", {}).get(fname, ()):
            reason = getattr(self, "consumed_reasons", {}).get(fname, {}).get(j)
            return (tr("keeps what it receives", "se queda con lo que recibe")
                    + (f" ({reason})" if isinstance(reason, str) else ""))
        if j in getattr(self, "returned_params", {}).get(fname, ()):
            return tr("may return what it receives", "puede devolver lo que recibe")
        return None

    def _iterable(self, elem):
        """Lo que recorre `for x in v`: lo mismo que da `v[i]` (un número o bool,
        que se copia, o un struct o un Vec, que es un lugar) y que admite un
        pedazo."""
        if elem.name in SCALAR_TYPES and not elem.args:
            return True
        if elem.name == VEC_MARK:
            return self._slice_element(elem)
        return elem.name != "str" and self._slice_element(elem)

    def _slice_element(self, elem):
        """De qué puede ser el Vec de un pedazo `v[a..b]`: números, bool, str, un
        struct común (no genérico) o un Vec de esas cosas. Un enum no."""
        if elem.name in SCALAR_TYPES_STR and not elem.args:
            return True
        if elem.name == VEC_MARK:
            return bool(elem.args) and self._slice_element(elem.args[0])
        if elem.name in self.enums:
            # pieza 4 de la 2.7: un enum, como un struct (también uno genérico:
            # en el binario cada instancia es un enum propio)
            return True
        return (elem.name in self.structs and not elem.args
                and not self.struct_type_params.get(elem.name))

    def _check_slice_arg(self, fname, target, j, piece, call):
        """Un pedazo v[a..b] pasado a una fn: vale si el
        parámetro es un Vec prestado que la fn nunca agranda ni achica, y si
        ningún otro argumento de la llamada puede cambiarle el largo al Vec de
        origen antes o durante la llamada. Si vale, lo marca; si no, deja el
        motivo para el error del pedazo."""
        p = target.params[j]
        if j not in getattr(self, "fixed_vecs", {}).get(fname, ()):
            if j in getattr(self, "borrowed_containers", {}).get(fname, ()):
                because = self.fixed_reasons.get(fname, {}).get(j)
                piece._slice_no = (tr(f"a slice cannot be passed to {fname}() in '{p.name}': "
                                     f"it may change its length",
                    f"a {fname}() no se le puede pasar un pedazo en '{p.name}': "
                                     f"puede cambiarle el largo") + (f" ({because})" if because else "")
                                     + tr(", and a slice neither grows nor shrinks",
                                         ", y un pedazo no se agranda ni se achica"))
            else:
                piece._slice_no = (tr(f"a slice cannot be passed to {fname}() in '{p.name}': "
                                     f"it keeps that Vec (receives it moved), and a slice is a view "
                                     f"of another Vec, not a Vec of its own",
                    f"a {fname}() no se le puede pasar un pedazo en '{p.name}': "
                                     f"se queda con ese Vec (lo recibe movido), y un pedazo es una vista "
                                     f"de otro Vec, no un Vec propio"))
            return
        piece._slice_ok = True

    def _check_spawn_slice(self, spawn, target, j):
        """Un pedazo prestado a una task (`spawn t(v[a..b])` en un lend). Si es para leer, que la task solo lo lea ya lo
        mira lend.py; si es para escribir, no le cambia el largo ni se lo queda."""
        piece, name = spawn.call.args[j], target.name
        if j in spawn.pieces and j < len(target.params) and j not in self._fixed_tasks.get(name, ()):
            because = self.fixed_reasons.get(name, {}).get(j)
            param = target.params[j].name
            piece._slice_no = (tr(f"a slice cannot be given to {name}() in '{param}': it may change its length or keep it",
                                  f"a {name}() no se le puede dar un pedazo en '{param}': puede cambiarle el largo o quedárselo")
                               + (f" ({because})" if because else ""))
            return
        piece._slice_ok = True

    def _check_view_aliases(self, fname, target, call, env):
        """En una llamada, un Vec que la fn va a mirar por un pedazo (el argumento
        es un pedazo, o la fn toma uno de ese parámetro) no puede llegar además por
        otro argumento que le cambie el largo o lo suelte: el pedazo quedaría
        apuntando a nada. Valen, del mismo Vec: otro pedazo, el Vec mismo a un
        parámetro que no cambia de largo, y un número leído sin llamadas
        (`w.len()`, `w[0]`). Lo que contiene al Vec (`m` para un pedazo de `m[i]`,
        `c` para uno de `c.pesos`) solo vale a un parámetro quieto (slices.py):
        cambiarle un elemento suelta el Vec.

        Lo mismo para un elemento prestado en su lugar (`agrega(m[i], m)`): la fn
        recibe la dirección del elemento dentro del buffer de `m`, y si por el otro
        parámetro agranda `m`, esa dirección queda apuntando al buffer viejo.
        `target` es None en una llamada a través de un valor fn (no se sabe a cuál
        se llama: no hay parámetros quietos)."""
        self._alias_env = env   # para saber qué nombra cada llamada de adentro (_apart)
        fixed = self.fixed_vecs.get(fname, ()) if target is not None else ()
        views = self.views.get(fname, ()) if target is not None else ()
        still = self.still.get(fname, ()) if target is not None else ()
        deep_views = self.deep_views.get(fname, ()) if target is not None else ()
        kinds = ([p.type_ann for p in target.params] if target is not None
                 else list(getattr(call, "_param_types_ann", ())))
        for j, arg in enumerate(call.args):
            is_slice = isinstance(arg, SliceExpr)
            # (caminos reales: un pedazo guardado es otro nombre de un trozo de su Vec)
            # (un pedazo reasignado puede ser cualquiera de sus orígenes: la regla vale
            # para cada uno)
            for cam in slices.real_paths(arg.obj if is_slice else arg):
                self._path_alias(fname, target, call, j, arg, is_slice, cam,
                                         fixed, views, still, deep_views, kinds)

    def _path_alias(self, fname, target, call, j, arg, is_slice, cam,
                            fixed, views, still, deep_views, kinds):
        in_place = (not is_slice and getattr(arg, "_in_place", False) and slices.has_index(cam))
        if is_slice and not getattr(arg, "_slice_ok", False):
            return
        if not is_slice and j not in views and not in_place:
            return
        looked = is_slice or j in views  # un pedazo lo mira: tampoco puede cambiar de largo
        is_deep = j in deep_views
        for k, other in enumerate(call.args):
            if k == j or not self._mentions_name(other, cam[0]):
                continue
            other_slice = isinstance(other, SliceExpr)
            if any(self._alias_clashes(fname, target, j, arg, is_slice, cam, k, other, other_slice, co,
                                     fixed, views, still, deep_views, kinds, looked, is_deep)
                   for co in (slices.real_paths(other.obj if other_slice else other) or [None])):
                break

    def _alias_clashes(self, fname, target, j, arg, is_slice, cam, k, other, other_slice, co,
                     fixed, views, still, deep_views, kinds, looked, is_deep):
        """Una combinación (camino del argumento j, camino del otro): True si falló."""
        contains = co is not None and len(co) < len(cam) and slices.is_prefix(co, cam)
        if co is not None and not slices.is_prefix(co, cam) and not slices.is_prefix(cam, co):
            return False  # otro lugar: otro campo (`c.pesos` y `c.sesgos`), otro elemento (`m[0]` y `m[1]`)
        if is_deep:
            # la fn mira algo de adentro de lo que recibe en j: por el otro
            # lado no puede cambiar nada de adentro (no alcanza con que no
            # le cambie el largo: `b[0].push(x)`)
            if co is not None and k in still:
                return False
        else:
            if other_slice and co is not None and not contains:
                return False  # otro pedazo: tampoco cambia el largo
            if not other_slice and co is not None and not contains and (k in fixed or not looked):
                return False  # el Vec mismo a un parámetro que no cambia de largo, u otro elemento
            if co is not None and k in still:
                return False  # a un parámetro que no le cambia el largo a nada de adentro
        if self._simple_read(other) and k < len(kinds) and \
                getattr(kinds[k], "name", None) in SCALAR_TYPES_STR:
            return False  # un número leído antes de la llamada (v.len(), v[0])
        if co is None and self._apart(other, cam[0]):
            return False  # lo que da una fn que no le cambia el largo a nada, y no guarda un pedazo
        if is_slice:
            arg._slice_ok = False
            arg._slice_no = (tr(f"cannot pass a slice of '{cam[0]}' and, in the same call, "
                              f"'{cam[0]}' in another way to {fname}(): the fn could change its length "
                              f"and the slice would be pointing at nothing",
                f"no se puede pasar un pedazo de '{cam[0]}' y, en la misma llamada, "
                              f"'{cam[0]}' de otra forma a {fname}(): la fn podría cambiarle el largo "
                              f"y el pedazo quedaría apuntando a nada"))
        elif looked and is_deep and not is_slice:
            self._fail(tr(f"cannot pass '{cam[0]}' to {fname}() through '{target.params[j].name}' and, in the "
                       f"same call, in another way: {fname}() takes a slice of something that is "
                       f"inside '{target.params[j].name}', and through the other side it could grow it or "
                       f"release it: the slice would be pointing at nothing",
                f"no se puede pasar '{cam[0]}' a {fname}() por '{target.params[j].name}' y, en la "
                       f"misma llamada, de otra forma: {fname}() toma un pedazo de algo que está "
                       f"adentro de '{target.params[j].name}', y por el otro lado podría agrandarlo o "
                       f"soltarlo: el pedazo quedaría apuntando a nada"), other)
        elif looked:
            self._fail(tr(f"cannot pass '{cam[0]}' to {fname}() through '{target.params[j].name}' and, in the "
                       f"same call, in another way: {fname}() takes a slice of "
                       f"'{target.params[j].name}', and if the other side changes its length the slice "
                       f"would be pointing at nothing",
                f"no se puede pasar '{cam[0]}' a {fname}() por '{target.params[j].name}' y, en la "
                       f"misma llamada, de otra forma: {fname}() toma un pedazo de "
                       f"'{target.params[j].name}', y si por el otro lado le cambian el largo el pedazo "
                       f"quedaría apuntando a nada"), other)
        else:
            self._fail(tr(f"cannot pass '{slices.path_text(cam)}' and, in the same call, "
                       f"'{cam[0]}' in another way to {fname}(): '{slices.path_text(cam)}' is lent "
                       f"in place, and if the fn grows or changes the Vec that contains it it would "
                       f"be pointing at nothing. Do it in two steps",
                f"no se puede pasar '{slices.path_text(cam)}' y, en la misma llamada, "
                       f"'{cam[0]}' de otra forma a {fname}(): '{slices.path_text(cam)}' se presta "
                       f"en su lugar, y si la fn agranda o cambia el Vec que lo contiene quedaría "
                       f"apuntando a nada. Hazlo en dos pasos"), other)
        return True

    @staticmethod
    def _mentions_name(expr, name):
        if isinstance(expr, Ident):
            # (un pedazo guardado de `nombre` también lo nombra)
            view = getattr(expr, "_view", None)
            if view is not None:
                return name in {f[0] for f in view.real_sources_of()} | {f[0] for f, _ in view.sources_list}
            carries = getattr(expr, "_carry", None)  # una variable que guarda pedazos de `nombre` (2.5c)
            return expr.name == name or (carries is not None and name in {f[0] for f in carries.real_sources_of()})
        if isinstance(expr, Node):
            return any(Checker._mentions_name(h, name) for h in child_nodes(expr))
        if isinstance(expr, (list, tuple)):
            return any(Checker._mentions_name(h, name) for h in expr)
        if isinstance(expr, dict):
            return any(Checker._mentions_name(h, name) for h in expr.values())
        return False

    def _apart(self, expr, name):
        """¿`expr` es algo nuevo, que no mira nada de `name`, y calcularlo no le cambia el largo ni suelta nada de él? El
        resultado de una fn con nombre que no devuelve un pedazo (ni algo que guarda uno) y que recibe lo de `name` en
        parámetros quietos (slices.py): `ver(l, todo(l.d))`."""
        if isinstance(expr, (BinOp, UnaryOp, MethodCall)) and self._simple_read(expr):
            return True   # una cuenta, o un largo: un valor nuevo
        if isinstance(expr, BinOp):
            return all(not self._mentions_name(h, name) or self._simple_read(h) or self._apart(h, name) for h in (expr.left, expr.right))
        if not isinstance(expr, Call) or not isinstance(expr.callee, Ident):
            return False
        g = expr.callee.name
        if self._alias_env._owner(g) is not None:
            return False   # una variable que guarda una fn: no se sabe cuál (y puede llamarse como otra)
        decl = self.functions.get(g)
        if decl is None or decl.is_task or self.returned_fns.get(g) or self.carried.get(g):
            return False
        still = self.still.get(g, ())
        copied = {k for k, p in enumerate(decl.params) if getattr(p.type_ann, "name", None) in SCALAR_TYPES_STR}
        return all(not self._mentions_name(a, name) or self._apart(a, name) or (k in copied and self._simple_read(a))
                   or (k in still and slices.path_of(a.obj if isinstance(a, SliceExpr) else a) is not None)
                   for k, a in enumerate(expr.args))

    @staticmethod
    def _simple_read(expr):
        """True si `expr` solo lee: variables, campos, índices, números,
        operaciones, y los métodos que no cambian nada. Ninguna llamada."""
        if isinstance(expr, (Ident, NumLit, StrLit, BoolLit)):
            return True
        if isinstance(expr, (FieldAccess, IndexExpr, SliceExpr)):
            return all(Checker._simple_read(h) for h in child_nodes(expr) if isinstance(h, Node))
        if isinstance(expr, BinOp):
            return Checker._simple_read(expr.left) and Checker._simple_read(expr.right)
        if isinstance(expr, UnaryOp):
            return Checker._simple_read(expr.expr)
        if isinstance(expr, MethodCall) and expr.method in ("len", "sum", "dot", "dot_crelu", "dot_crelu2"):
            return Checker._simple_read(expr.obj) and all(Checker._simple_read(a) for a in expr.args)
        return False

    # lo que se puede leer o escribir directo de un elemento de un Vec (v[i].campo)
    _PLACE_SCALARS = SCALAR_TYPES
    # los métodos que trabajan sobre un lugar sin sacarlo del Vec (m[i].len())
    @staticmethod
    def _narrower_vec(ty, inner):
        """¿ty es un Vec de un entero que pasa solo al entero `inner` (Vec<i8>
        para un acumulador de i16)? Lo pueden tomar acumular y acumular_desde."""
        return (ty.name == VEC_MARK and len(ty.args) == 1 and inner.name in INTEGER_TYPES
                and ty.args[0].name in INTEGER_TYPES and widens_to(ty.args[0].name, inner.name))

    def _vec_nnue(self, expr, obj_ty, inner, arg_types):
        """Los tres de una red NNUE que van más allá de acumular y punto_crelu:

        - d.accumulate_from(o, w1, s1, w2, s2, w3, s3): d[i] = o[i] + s1 * w1[i]
          + s2 * w2[i] + s3 * w3[i], de una pasada (copiar y tres acumular);
        - a.dot_crelu2(wa, b, wb, tope): a.dot_crelu(wa, tope) +
          b.dot_crelu(wb, tope), de una vez;
        - v.prefetch(): le pide al procesador que vaya trayendo el Vec (o el
          pedazo) a la caché; no lee ni cambia nada."""
        m = expr.method
        names = {"accumulate_from": "d.accumulate_from(o, w1, s1, w2, s2, w3, s3)",
                   "dot_crelu2": "a.dot_crelu2(wa, b, wb, tope)", "prefetch": "v.prefetch()"}[m]
        how_many = {"accumulate_from": 7, "dot_crelu2": 4, "prefetch": 0}[m]
        res = T_VOID if m != "dot_crelu2" else TypeAnn(CRELU_RESULT.get(inner.name, "i32"))
        if m == "prefetch":
            if inner.name not in SCALAR_TYPES:
                self._fail(tr(f"'.prefetch()' is for a Vec of numbers or bool, and this one is {obj_ty!r}",
                    f"'.prefetch()' es para un Vec de números o de bool, y este es {obj_ty!r}"), expr)
                return res
        elif inner.name not in CRELU_RESULT:
            self._fail(tr(f"'.{m}()' is for a Vec<i16> or a Vec<i32>, and this one is {obj_ty!r}",
                f"'.{m}()' es para un Vec<i16> o un Vec<i32>, y este es {obj_ty!r}"), expr)
            return res
        if len(arg_types) != how_many:
            self._fail(tr(f"{names} takes {how_many} arguments, got {len(arg_types)}",
                f"{names} lleva {how_many} argumentos, se dieron {len(arg_types)}"), expr)
            return res
        if not Parser._is_place(expr.obj) and not isinstance(expr.obj, SliceExpr):
            self._fail(tr(f"'.{m}()' is for a Vec in a variable or in a field, or a slice (`v[a..b]`)",
                f"'.{m}()' es para un Vec en una variable o en un campo, o un pedazo (`v[a..b]`)"), expr)
        rows = [t for j, t in enumerate(arg_types) if m == "accumulate_from" and j in (1, 3, 5)]
        for j, (a, t) in enumerate(zip(expr.args, arg_types)):
            if vec_arg_is_read(m, j):
                if m == "accumulate_from" and j in (1, 3, 5) and t != obj_ty and self._narrower_vec(t, inner):
                    if any(f != t for f in rows):
                        self._fail(tr(f"{names}: the three rows must be of the same type (got "
                                   f"{', '.join(repr(f) for f in rows)})",
                            f"{names}: las tres filas tienen que ser del mismo tipo (se dieron "
                                   f"{', '.join(repr(f) for f in rows)})"), a)
                elif t != obj_ty:
                    self._fail(tr(f"{names}: argument {j + 1} must be another {obj_ty!r}, got {t!r}",
                        f"{names}: el argumento {j + 1} tiene que ser otro {obj_ty!r}, se dio {t!r}"), a)
                elif not Parser._is_place(a) and not isinstance(a, SliceExpr):
                    self._fail(tr(f"the Vec of argument {j + 1} of {names} must be in a variable or in a "
                               "field, or be a slice: store the result first (`let w = ...`)",
                        f"el Vec del argumento {j + 1} de {names} tiene que estar en una variable o en un "
                               "campo, o ser un pedazo: guarda primero el resultado (`let w = ...`)"), a)
            elif not self._is_compatible(inner, t, a):
                self._fail(tr(f"argument {j + 1} of {names} is {inner!r}, got {t!r}{self._hint(inner, t)}",
                    f"el argumento {j + 1} de {names} es {inner!r}, se dio {t!r}{self._hint(inner, t)}"), a)
        expr.reduction_type = inner.name
        return res

    _PLACE_METHODS = ("len", "get", "sum", "dot", "accumulate", "fill", "copy_from", "dot_crelu",
                         "accumulate_from", "dot_crelu2", "prefetch", "accumulate_product",
                         "set", "push", "pop", "replace")

    @staticmethod
    def _goes_through_index(expr):
        """True si la cadena de campos e índices `expr` pasa por un v[i]."""
        while isinstance(expr, (FieldAccess, IndexExpr)):
            if isinstance(expr, IndexExpr):
                return True
            expr = expr.obj
        return False

    def _field_access_path(self, expr):
        """"r.a.b" para una cadena de campos que arranca en una
        variable; None si no."""
        parts = []
        while isinstance(expr, FieldAccess):
            parts.append(expr.field)
            expr = expr.obj
        if not isinstance(expr, Ident) or not parts:
            return None
        return ".".join([expr.name] + list(reversed(parts)))

    def _type_without_moved(self, expr, env, fn, ret_ty):
        """Tipo de una variable o cadena de campos sin el chequeo de
        'movido' del Ident (el camino ya se chequeó entero en FieldAccess)."""
        if isinstance(expr, Ident):
            if env.is_moved(expr.name):
                return self._infer(expr, env, fn, ret_ty)  # reporta el error de siempre
            return env.get(expr.name, expr)
        if isinstance(expr, FieldAccess):
            obj_ty = self._type_without_moved(expr.obj, env, fn, ret_ty)
            if obj_ty.name not in self.structs or expr.field not in self.structs[obj_ty.name]:
                return self._infer(expr, env, fn, ret_ty)
            return self._substitute_type_params(
                self.structs[obj_ty.name][expr.field], obj_ty.name, obj_ty.args)
        return self._infer(expr, env, fn, ret_ty)

    def _match_value(self, value, enum, env, fn, ret_ty):
        """El valor de un match (EnumTag/EnumDato, de enum_match) tiene que ser
        del enum de sus brazos. El error va una sola vez por match. True si
        está bien."""
        if isinstance(value, (IndexExpr, FieldAccess)):
            # mirar la variante de un lugar (`match v[i]`, `match x` de un for)
            # no lo saca de donde está (pieza 4)
            value._in_place = True
        ty = self._infer(value, env, fn, ret_ty)
        if ty.name == enum:
            return True
        key = (getattr(value, "line", None), getattr(value, "col", None), enum)
        if key not in self._reported_matches:
            self._reported_matches.add(key)
            self._fail(tr(f"the match is over a value of type '{ty!r}', but its "
                       f"arms are variants of the enum '{enum}'",
                f"el match es sobre un valor de tipo '{ty!r}', pero sus "
                       f"brazos son variantes del enum '{enum}'"), value)
        return False

    def _lvalue_root_name(self, expr):
        """Si expr es una variable, o una cadena de accesos a campo que arranca en
        una variable (ej. o.inner.valor -> 'o'), devuelve el nombre de esa variable
        raíz. Si no (es el resultado de una llamada, un literal, etc. -- un valor
        temporal que no tiene una variable dueña a la que rastrear), devuelve None.
        """
        while isinstance(expr, FieldAccess):
            expr = expr.obj
        if isinstance(expr, Ident):
            return expr.name
        return None

    @staticmethod
    def _call_who(target, call_node):
        """How a message names a call: `'f'`, or for a method called as
        `x.m(...)` (an impl, Paso 6c.3) `the method 'm' of 'T'`, whose
        arguments are counted without self (the 1 that is returned)."""
        if getattr(call_node, "method_call", False) and getattr(target, "method_of", None):
            m, t = target.method_name, target.method_of
            return f"the method '{m}' of '{t}'", f"el método '{m}' de '{t}'", 1
        return f"'{target.name}'", f"'{target.name}'", 0

    def _check_call_args(self, target: FnDecl, arg_exprs, env, fn, ret_ty, call_node=None):
        # Si 'target' es una fn/task genérica
        # (`target.type_params` no vacío), el camino de abajo NO sirve
        # tal cual -- comparar un argumento real contra un TypeAnn('T')
        # declarado siempre fallaría. Se delega a `_check_generic_call_args`, que infiere y unifica T
        # contra los argumentos reales de ESTE sitio de llamada en vez
        # de exigir una coincidencia literal. `getattr` con default:
        # un ExternFnDecl (que también pasa por acá, ver el llamador de
        # más arriba) no tiene `.type_params` -- nunca es genérico, cae
        # directo al camino de siempre.
        type_params = getattr(target, "type_params", None) or []
        if type_params:
            return self._check_generic_call_args(target, type_params, arg_exprs, env, fn, ret_ty, call_node)
        # Mismo criterio que en BUILTIN_FN_TYPES: pasamos el tipo declarado de
        # cada parámetro como expected_ty, para que un 'None' como argumento
        # pueda resolver Option<T> en vez de quedar fijo a Option<i32>.
        arg_types = [
            self._infer(a, env, fn, ret_ty, expected_ty=(p.type_ann or T_I32))
            for a, p in zip(arg_exprs, target.params)
        ]
        arg_types += [
            self._infer(a, env, fn, ret_ty)
            for a in arg_exprs[len(target.params):]
        ]
        if len(arg_types) != len(target.params):
            who_en, who_es, off = self._call_who(target, call_node)
            self._fail(
                tr(f"{who_en} expects {len(target.params) - off} argument(s), got {len(arg_types) - off}",
                    f"{who_es} espera {len(target.params) - off} argumento(s), se dieron {len(arg_types) - off}"),
                call_node,
            )
            return None
        for i, (p, at) in enumerate(zip(target.params, arg_types)):
            expected = p.type_ann or T_I32
            if not self._is_compatible(expected, at, arg_exprs[i]):
                who_en, who_es, off = self._call_who(target, call_node)
                self._fail(
                    tr(f"{who_en} argument {i+1-off} ('{p.name}'): expected {expected!r}, got {at!r}"
                    f"{self._hint(expected, at)}",
                        f"{who_es} argumento {i+1-off} ('{p.name}'): se esperaba {expected!r}, se dio {at!r}"
                    f"{self._hint(expected, at)}"),
                    arg_exprs[i],
                )
        return None

    def _bound_satisfied(self, bound_name: str, ty: TypeAnn) -> bool:
        """Valida un tipo concreto ya inferido para un
        parámetro de tipo contra el nombre de un bound (ej. 'Numeric').
        Mismo pragmatismo que BOUND_OPS: un bound que no está en esta
        tabla no rechaza nada (se comporta como si no tuviera bound) --
        no hay bounds "definidos por el usuario"."""
        if bound_name == "Numeric":
            return ty.is_numeric()
        return True

    def _bound_forwarded(self, bound_name: str, ty: TypeAnn, fn) -> bool:
        """`fn f<T: Numeric>` que llama
        a `fn g<U: Numeric>` reenviando su propio `T`. Dentro de `f`, el
        tipo del argumento es el placeholder `T` (todavía no hay tipo
        concreto -- se sustituye recién al monomorfizar, ver
        _ensure_generic_fn_instance), y `TypeAnn('T').is_numeric()` es
        False, así que `_bound_satisfied` lo rechazaría aunque `f` ya
        declare el mismo bound sobre `T`. Acá: si `ty` es un parámetro de
        tipo PURO de la función que hace la llamada (`fn`) y esa función
        le declara un bound que implica el exigido, se acepta -- toda
        instancia concreta de `f` ya fue validada contra ese bound en SU
        propio sitio de llamada, así que el tipo que llegue a `g` lo
        cumple por construcción. Como el único bound es 'Numeric' (ver
        BOUND_OPS), implicar es tener el mismo nombre."""
        if fn is None or ty.args:
            return False
        if ty.name not in getattr(fn, "type_params", ()):
            return False
        caller_bound = getattr(fn, "type_bounds", {}).get(ty.name)
        return caller_bound is not None and caller_bound == bound_name

    def _check_generic_call_args(self, target: FnDecl, type_params, arg_exprs, env, fn, ret_ty, call_node):
        """Llamar a una fn/task genérica con argumentos concretos. Infiere el tipo real de cada argumento sin ninguna
        pista (`expected_ty=None`: pasar el 'T' declarado no ayudaría,
        es un placeholder opaco, no un `Option<T>`/etc. real del que
        valga la pena propagar el interior), unifica cada parámetro
        declarado (puede mencionar 'T', posiblemente anidado en
        Vec<T>/Map<K,T>) contra ese tipo real vía `_bind_fn_type_params`
        (fija `bindings[T]`), y recién con los bindings ya fijos valida
        aridad/compatibilidad -- mismo criterio que `_check_call_args`
        de siempre, pero comparando contra el tipo YA sustituido en vez
        del 'T' crudo. Devuelve el tipo de retorno de la función, con
        cualquier 'T' que aparezca ahí también sustituido por su binding
        (identidad si el retorno no menciona ningún type_param, ej.
        `-> i32` fijo) -- el llamador
        (`_infer`/Call) lo usa en vez de `target.return_type` a secas."""
        # Una variante de un enum genérico que no dice sus T (`valor(Nada, 9)`)
        # se infiere al final, con lo que fijaron los demás argumentos (pieza 3
        # de la 2.7): `Nada` toma el tipo del parámetro ya sustituido.
        later = [i for i, a in enumerate(arg_exprs)
                 if self._needs_expected_enum(a) and i < len(target.params)]
        # The arguments go in order. When the type of a parameter is already
        # whole with what the earlier ones fixed (`d: T` in `o.unwrap_or(0)`,
        # T fixed by self), that argument is looked at with that expected type,
        # as in a call to an ordinary fn: a literal takes it (`0` as an i64,
        # `0.5` as an f32) and an i32 widens to an i64. Such a parameter does
        # not fix its T again (`settled`); it is only checked to fit.
        arg_types = [None] * len(arg_exprs)
        settled = set()
        so_far = {}
        for i, a in enumerate(arg_exprs):
            if i in later:
                continue
            want = None
            p_ty = target.params[i].type_ann or T_I32 if i < len(target.params) else None
            if p_ty is not None and self._mentions_type_param(p_ty, type_params):
                whole = self._substitute_type_params_list(p_ty, type_params, so_far)
                if not self._mentions_type_param(whole, type_params):
                    want = whole
                    settled.add(i)
            arg_types[i] = self._infer(a, env, fn, ret_ty, expected_ty=want)
            if p_ty is not None and i not in settled and arg_types[i] is not None:
                self._bind_fn_type_params(p_ty, arg_types[i], type_params, so_far,
                                          call_node, target.params[i].name, target.name)
        if later:
            early = {}
            for i, (p, at) in enumerate(zip(target.params, arg_types)):
                if at is not None:
                    self._bind_fn_type_params(p.type_ann or T_I32, at, type_params, early,
                                              call_node, p.name, target.name)
            for i in later:
                want = self._substitute_type_params_list(
                    target.params[i].type_ann or T_I32, type_params, early)
                arg_types[i] = self._infer(arg_exprs[i], env, fn, ret_ty, expected_ty=want)
        if len(arg_types) != len(target.params):
            who_en, who_es, off = self._call_who(target, call_node)
            self._fail(
                tr(f"{who_en} expects {len(target.params) - off} argument(s), got {len(arg_types) - off}",
                    f"{who_es} espera {len(target.params) - off} argumento(s), se dieron {len(arg_types) - off}"),
                call_node,
            )
            return target.return_type or T_VOID
        bindings = {}
        for i, (p, at) in enumerate(zip(target.params, arg_types)):
            if i in settled:
                continue
            p_ty = p.type_ann or T_I32
            self._bind_fn_type_params(p_ty, at, type_params, bindings, call_node, p.name, target.name)
        # Con los bindings ya fijos, valida que cada
        # 'T' con bound (ej. 'T: Numeric') se haya atado a un tipo
        # concreto que en verdad lo satisface -- 'sumar<T: Numeric>'
        # llamado con T=str debe rechazarse ACÁ (checker), nunca llegar
        # a codegen//C. Un type_param sin bound (`target.type_bounds`
        # no lo menciona) no pasa por este chequeo.
        for tp, bound in getattr(target, "type_bounds", {}).items():
            bound_ty = bindings.get(tp)
            if bound_ty is not None and not self._bound_satisfied(bound, bound_ty) and not self._bound_forwarded(bound, bound_ty, fn):
                self._fail(
                    tr(f"'{target.name}': '{tp}' requires the bound '{bound}', got {bound_ty!r}",
                        f"'{target.name}': '{tp}' requiere el bound '{bound}', se dio {bound_ty!r}"),
                    call_node,
                )
        for i, (p, at) in enumerate(zip(target.params, arg_types)):
            p_ty = p.type_ann or T_I32
            expected = self._substitute_type_params_list(p_ty, type_params, bindings)
            if not self._is_compatible(expected, at, arg_exprs[i]):
                who_en, who_es, off = self._call_who(target, call_node)
                self._fail(
                    tr(f"{who_en} argument {i+1-off} ('{p.name}'): expected {expected!r}, got {at!r}"
                    f"{self._hint(expected, at)}",
                        f"{who_es} argumento {i+1-off} ('{p.name}'): se esperaba {expected!r}, se dio {at!r}"
                    f"{self._hint(expected, at)}"),
                    arg_exprs[i],
                )
        call_node._type_bindings = bindings
        return self._substitute_type_params_list(target.return_type or T_VOID, type_params, bindings)


def _trivial_arg(e):
    """Un argumento que se puede escribir en cada rama de un if sin cambiar nada: un número, un texto,
    un bool o un lugar sin índices (`x`, `p.campo`)."""
    if isinstance(e, (NumLit, StrLit, BoolLit)):
        return True
    while isinstance(e, FieldAccess):
        e = e.obj
    return isinstance(e, Ident)


def unused_variables(program):
    """Los avisos de variables que se declaran con `let` y nunca se leen, en las fn del archivo
    principal (los módulos de lib/ no son del programa). Un nombre que empieza con `_` es a
    propósito. Por nombre, dentro de cada fn: si otra variable del mismo nombre se lee, no avisa."""
    warnings = []
    for item in program.items:
        if not isinstance(item, FnDecl) or getattr(item, "source_file", None) or item.body is None:
            continue
        lets, reads = [], set()

        def walk(node, target=False):
            if isinstance(node, LetStmt):
                lets.append(node)
            if isinstance(node, Ident) and not target:
                reads.add(node.name)
            if isinstance(node, AssignStmt):
                # `x = 5` no lee x; `v[i] = 5`, `p.x = 5` sí leen v y p
                walk(node.target, target=isinstance(node.target, Ident))
                walk(node.expr)
                return
            for child in child_nodes(node):
                if isinstance(child, (Node, list, tuple, dict)):
                    walk(child)
        walk(item.body)
        said = set()
        for let in lets:
            if let.name.startswith("_") or let.name in reads or let.name in said:
                continue
            said.add(let.name)
            warnings.append(TypeError_(tr(
                f"the variable '{let.name}' is never used: if that is on purpose, name it '_{let.name}'",
                f"la variable '{let.name}' nunca se usa: si es a propósito, nómbrala '_{let.name}'"),
                getattr(let, "line", None), getattr(let, "col", None)))
    return warnings


def check(program: Program):
    """Devuelve la lista de errores de tipo (vacía si el programa es válido).

    Antes baja los enum y match (enum_match.py) en el lugar; el
    programa que reciben después el intérprete y el codegen es el bajado. Un
    error de enum/match se devuelve solo, sin correr el resto del checker
    (ver el docstring de enum_match)."""
    # antes de bajar nada: lo que escribió el programa
    program.warnings = unused_variables(program)
    # las constantes primero: el resto ve sus valores
    # y después los Array<T, N>, que pueden tener una de largo: desde acá son structs
    errors = lower_constants(program, BUILTIN_NAMES) or lower_arrays(program)
    if errors:
        return errors
    # the methods of Option and Result, written in SCAR (prelude.py, Paso 6c.4)
    prelude.add_methods(program)
    # main -> Result<i32> se baja antes (su envoltorio usa un match)
    errors = lower_main_result(program) or lower_enums(program, BUILTIN_NAMES)
    if errors:
        return [TypeError_(e.msg, e.line, e.col, getattr(e, "source_file", None)) for e in errors]
    # `continue` se baja a if (continue_stmt.py): el resto no lo ve
    lower_continue(program)
    # `let o = a.pose` que después solo se lee: un préstamo (place_names.py)
    place_names.lower(program)
    # una task llamada sin `spawn` es, además, una fn (task_calls.py)
    errors = task_calls.lower(program)
    if errors:
        return [TypeError_(e.msg, e.line, e.col, e.source_file) for e in errors]
    # Un `if` que da un valor se baja
    # (if_expr.bajar) después de un primer pase, que da los errores y el tipo
    # de cada uno; el checker vuelve a correr sobre el programa bajado, que es
    # el que reciben el intérprete y el codegen. Sin ningún if así, un solo
    # pase, como siempre.
    any_if = any_if_expr(program)
    checker = Checker()
    checker._register_types = any_if
    errors = checker.check_program(program)
    if any_if and not errors:
        errors_if = lower_if_expr(program)
        if errors_if:
            return [TypeError_(task_calls.real_names(program, e.msg), e.line, e.col, e.source_file) for e in errors_if]
        errors = Checker().check_program(program)
    # El valor de un match se lee una vez por brazo en el código
    # bajado; si está movido, el error sería el mismo varias veces.
    seen = set()
    unique = []
    for e in errors:
        real = task_calls.real_names(program, e.msg)
        if real != e.msg:
            e = TypeError_(real, e.line, e.col, e.source_file)
        key = (str(e), getattr(e, "line", None), getattr(e, "col", None))
        if key not in seen:
            seen.add(key)
            unique.append(e)
    return unique
