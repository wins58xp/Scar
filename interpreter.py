"""
Intérprete/runtime de SCAR.

La pieza central es la relación región <-> tarea: cada `task` corre en un thread real
de Python, con su propia "región" (aquí modelada como un objeto que se libera al
terminar la tarea) y su propio `cancel_event`. Las tareas hijas que una tarea crea con
`spawn` quedan registradas en su contexto; si la tarea padre termina sin haber hecho
`join()` sobre ellas, se cancelan en cascada — esto es concurrencia estructurada real,
no solo prosa de diseño.
"""

from i18n import tr
import bisect
import os


def _open_fds(until=1024):
    """Los descriptores abiertos ahora mismo, sin abrir ninguno para saberlo:
    listar /proc/self/fd abre el directorio, y si el fd 3 estaba cerrado el
    listado diría que el 3 está abierto (es el del propio directorio)."""
    open_fds = set()
    for fd in range(until):
        try:
            os.fstat(fd)
        except OSError:
            continue
        open_fds.add(fd)
    return open_fds


# Los fd que el programa heredó al arrancar, tomados ANTES de importar ctypes:
# libffi 3.5 abre su propio .so al cargar y lo deja abierto, con el número
# libre más bajo. Si el fd 3 llegaba cerrado, read_pipe(3) leía esa librería
# (Ok('\x7fELF...')) en vez de fallar como el binario nativo. read_pipe() solo
# acepta estos fd y los de pipe_new() (ver _fd_del_programa). Este bloque
# tiene que quedar antes de cualquier import que pueda abrir archivos.
_INHERITED_FDS = frozenset(_open_fds())

import ctypes  # noqa: E402
import ctypes.util  # noqa: E402
import native_libs  # noqa: E402
import gpu_fn  # noqa: E402
import prelude  # noqa: E402
import scar_math  # noqa: E402
import scar_math_f32
import math
import operator
import random
import re
import select
import signal as _signal_module
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import queue
import time

import ffi_worker as _ffi_worker_mod  # noqa: E402
from ffi_worker import FfiWorkerPool, ScarFfiWorkerError
from types_ import INTEGER_TYPES, NUMERIC_TYPES, SCALAR_TYPES_STR, widens_to  # familias de tipos (types_.py)
from types_ import FN_MARK, panic_trail_lines, round_f32, fmt_f32, INT_RANGES, INT_BITS, UNSIGNED_TYPES, wrap_around
from types_ import SMALL_SIGNED_TYPES, CRELU_RESULT, vec_arg_is_read

from parser import (
    Program, StructDecl, FnDecl, ExternFnDecl, ExternTypeDecl, ExternLibDecl, Block, LetStmt, ReturnStmt, BreakStmt, ExprStmt, IfStmt,
    WhileStmt, ForStmt, LendStmt, AssignStmt, NumLit, StrLit, BoolLit, Ident,
    BinOp, UnaryOp, Call, MethodCall, FieldAccess, IndexExpr, SliceExpr, StructLit, SpawnExpr, ArrayLit,
    ConstDecl, ConstTable, PrintExpr, EnumNew, EnumTag, EnumPayload, NoValue,
)


# ---------------- Valores del runtime ----------------

def scar_repr_str(s):
    r"""Un str adentro de otro valor (Vec, Map, Some/Ok/Err, struct), como se
    escribe en SCAR: siempre entre comillas dobles, con las mismas cinco
    secuencias de escape que acepta el lexer (\\, \", \n, \t, \r). Igual
    que scar_repr_str del nativo (native/runtime/repr_str.c)."""
    return '"' + (s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
                  .replace("\t", "\\t").replace("\r", "\\r")) + '"'


class _TextValue:
    """Un pedazo de texto ya listo, en la pila de scar_repr."""
    __slots__ = ("s",)

    def __init__(self, s):
        self.s = s


def scar_repr(v):
    """Un valor adentro de otro, en la forma de SCAR (no el repr() de Python):
    true/false, textos con comillas dobles, y structs, Vec, Map, Some, Ok y Err
    con su forma de siempre. Iterativo, con una pila de pedazos (2.7): un valor
    recursivo (una lista de un millón de nodos) no tiene techo de profundidad.
    Lo demás (números, canales, archivos...) con su propio __repr__."""
    parts = []
    stack = [v]
    while stack:
        x = stack.pop()
        if type(x) is _TextValue:
            parts.append(x.s)
        elif isinstance(x, bool):
            parts.append("true" if x else "false")
        elif isinstance(x, str):
            parts.append(scar_repr_str(x))
        elif isinstance(x, EnumValue):
            if not x.payload_values:
                parts.append(x.variant)
                continue
            pieces_list = [_TextValue(f"{x.variant}(")]
            for j, val in enumerate(x.payload_values):
                if j:
                    pieces_list.append(_TextValue(", "))
                pieces_list.append(val)
            pieces_list.append(_TextValue(")"))
            stack.extend(reversed(pieces_list))
        elif isinstance(x, StructInstance):
            pieces_list = [_TextValue(f"{x.name}(")]
            for j, (k, val) in enumerate(x.fields.items()):
                pieces_list.append(_TextValue(f", {k}=" if j else f"{k}="))
                pieces_list.append(val)
            pieces_list.append(_TextValue(")"))
            stack.extend(reversed(pieces_list))
        elif isinstance(x, ScarVec):
            pieces_list = [_TextValue("[")]
            for j, val in enumerate(x.items):
                if j:
                    pieces_list.append(_TextValue(", "))
                pieces_list.append(val)
            pieces_list.append(_TextValue("]"))
            stack.extend(reversed(pieces_list))
        elif isinstance(x, ScarMap):
            pieces_list = [_TextValue("{")]
            for j, (k, val) in enumerate(x.items.items()):
                if j:
                    pieces_list.append(_TextValue(", "))
                pieces_list.append(k)
                pieces_list.append(_TextValue(": "))
                pieces_list.append(val)
            pieces_list.append(_TextValue("}"))
            stack.extend(reversed(pieces_list))
        else:
            parts.append(repr(x))
    return "".join(parts)


class StructInstance:
    def __init__(self, name, fields):
        self.name = name; self.fields = fields

    def __repr__(self):
        return scar_repr(self)  # iterativo (2.7)


class EnumValue:
    """Un valor de un enum (2.7, un tipo propio): de qué enum es, cuál de sus
    variantes (el nombre y su número) y los datos de esa variante, solo esos."""
    __slots__ = ("enum", "variant", "index_pos", "payload_values")

    def __init__(self, enum, variant, index, data):
        self.enum = enum; self.variant = variant; self.index_pos = index; self.payload_values = data

    def __repr__(self):
        return scar_repr(self)

    def _same_shape(self):
        """A value like this one but with its data not filled in (the copy fills
        it): of the same class, so a copied Some is still a SomeVal."""
        fresh = object.__new__(type(self))
        EnumValue.__init__(fresh, self.enum, self.variant, self.index_pos,
                           [None] * len(self.payload_values))
        return fresh


# Option and Result are generic enums of the prelude (piece 5, prelude.py): `enum
# Option<T> { None  Some(T) }` and `enum Result<T> { Err(str)  Ok(T) }`. Their
# values are EnumValues (printed, copied and compared like those of any enum);
# these classes only name them when they are built, and `.value` is their only
# datum. The number of each variant comes from the prelude.
_TAG_SOME = prelude.tag("Option", "Some")
_TAG_NONE = prelude.tag("Option", "None")
_TAG_OK = prelude.tag("Result", "Ok")
_TAG_ERR = prelude.tag("Result", "Err")

class _PreludeVariant(EnumValue):
    __slots__ = ()

    @property
    def value(self):
        return self.payload_values[0]

    @value.setter
    def value(self, v):
        self.payload_values[0] = v


class SomeVal(_PreludeVariant):
    __slots__ = ()

    def __init__(self, value):
        EnumValue.__init__(self, "Option", "Some", _TAG_SOME, [value])


class NoneVal(EnumValue):
    __slots__ = ()

    def __init__(self):
        EnumValue.__init__(self, "Option", "None", _TAG_NONE, [])


class Ok(_PreludeVariant):
    __slots__ = ()

    def __init__(self, value):
        EnumValue.__init__(self, "Result", "Ok", _TAG_OK, [value])


class Err(_PreludeVariant):
    __slots__ = ()

    def __init__(self, value):
        EnumValue.__init__(self, "Result", "Err", _TAG_ERR, [value])


_PRELUDE_VALUE_CLASSES = {"Some": SomeVal, "None": NoneVal, "Ok": Ok, "Err": Err}


def scar_copy_value(v):
    """Un valor de SCAR tiene
    semántica de VALOR, no de referencia compartida. `push`, `Map.set` y
    `chan.send()` ya MUEVEN (el checker no deja usar el original después);
    `get()` era la única vía por la que una variable y un elemento de un
    contenedor podían ser el mismo objeto, y el intérprete devolvía ese alias
    mientras el nativo devolvía una copia (128_get_alias_vs_copia). Ahora
    `get()` devuelve una copia profunda en los dos backends; para modificar un
    elemento se usa `let x = v.get(i)`, se modifica `x` y `v.set(i, x)`.

    Copia en profundidad structs, Vec, Map y lo que envuelven (Some/Ok/Err).
    str, números y bool son inmutables: se comparten sin costo. Los handles
    (canales, archivos, pipes, sockets, tareas, funciones) son referencias a
    un recurso del sistema, no datos: se comparten igual que en el nativo."""
    # Iterativo (2.7): una pila de (dónde va la copia, clave, original), así un
    # valor recursivo (una lista de un millón de nodos) no tiene techo de
    # profundidad. Cada contenedor nuevo se arma con sus lugares en el mismo
    # orden que el original y se llenan después.
    root = [None]
    stack = [(root, 0, v)]
    while stack:
        target, key, x = stack.pop()
        if isinstance(x, StructInstance):
            fresh = StructInstance(x.name, dict.fromkeys(x.fields))
            stack.extend((fresh.fields, k, val) for k, val in x.fields.items())
        elif isinstance(x, EnumValue):
            fresh = x._same_shape()
            stack.extend((fresh.payload_values, k, val) for k, val in enumerate(x.payload_values))
        elif isinstance(x, ScarVec):
            fresh = ScarVec()
            fresh.items = [None] * len(x.items)
            stack.extend((fresh.items, j, val) for j, val in enumerate(x.items))
        elif isinstance(x, ScarMap):
            fresh = ScarMap()
            fresh.items = dict.fromkeys(x.items)
            stack.extend((fresh.items, k, val) for k, val in x.items.items())
        else:
            fresh = x
        target[key] = fresh
    return root[0]


# ---- deadlock seguro en canales ----------------------------------------
#
# send() a un canal lleno o recv() de uno vacío esperarían para siempre. Se lleva la cuenta de las
# tareas vivas (main incluida) y de cuántas están esperando un canal o un join(): si TODAS esperan y nada
# avanza durante un momento, ninguna va a poder seguir nunca. Es un deadlock seguro, no "probable": una
# tarea que duerme, lee de la red o del teclado, o corre código, no está esperando y no lo dispara.
# Mismo mecanismo en el nativo (scar_threads_live / scar_threads_waiting).
_THREADS = {"live": 1, "waiting": 0}
_THREADS_LOCK = threading.Lock()
def _deadlock_msg():
    return (tr("deadlock: all the tasks are waiting on a channel or a join() and none can "
                 "go on (a send() to a full channel or a recv() from an empty one that nobody will fill; "
                 "is a ch.close() or a task that reads missing?)",
    "deadlock: todas las tareas están esperando un canal o un join() y ninguna puede "
                 "seguir (un send() a un canal lleno o un recv() de uno vacío que nadie va a llenar; "
                 "¿falta un ch.close() o una tarea que lea?)"))


def _threads_add(field_c, n):
    with _THREADS_LOCK:
        _THREADS[field_c] += n


class _ChanWait:
    """Una espera bloqueada (send/recv/join): cuenta como 'esperando' mientras dura y revisa si todas
    las tareas quedaron trabadas."""

    def __init__(self):
        self.active = False
        self.seen_at = None
        self.from_pos = 0.0

    def enter_section(self):
        if not self.active:
            self.active = True
            _threads_add("waiting", 1)

    def leave_section(self):
        if self.active:
            self.active = False
            _threads_add("waiting", -1)

    def check_value(self):
        """Lanza ScarRuntimeError si todas las tareas esperan y nada avanzó en ~0,3 s."""
        with _THREADS_LOCK:
            all_items = _THREADS["waiting"] >= _THREADS["live"]
        now = time.time()
        prog = _PROGRESS[0]
        if not all_items or prog != self.seen_at:
            self.seen_at = prog
            self.from_pos = now
            return
        if now - self.from_pos >= 0.3:
            self.leave_section()
            raise ScarRuntimeError(_deadlock_msg())


class ScarChan:
    """Canal thread-safe: única forma de cruzar el límite de una región."""
    def __repr__(self):
        # Placeholder fijo, igual que el backend de C (el repr por
        # defecto de Python trae una dirección distinta en cada corrida).
        return "<canal>"

    def __init__(self, cap=0):
        self.q = queue.Queue()
        self.closed = False
        self.lock = threading.Lock()
        # 'cap': capacidad del canal, 0 = sin límite (como scar_chan_new_<T>).
        self.cap = cap
        # 'count': valores encolados, bajo el mismo 'lock' que protege
        # 'closed'; send() espera mientras count >= cap.
        self.count = 0

    def send(self, value, cancel_event=None, poll=0.02):
        # Paridad con scar_chan_send_<T> del backend de C --
        # misma condición de bloqueo (cap>0 && count>=cap && !closed) y
        # mismo trato de 'closed' como condición de despertar (si el canal
        # se cierra mientras send() espera lugar, deja de esperar y
        # encola, no descarta el valor). A diferencia de C, acá no hace
        # falta un camino de cancelación separado (send_cancel_line): no
        # hay un 'node' malloc'eado antes del loop que liberar a mano --
        # CancelledError es una excepción normal de Python, el value
        # todavía no se encoló en ningún lado cuando se propaga.
        wait = _ChanWait()
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise CancelledError()
                with self.lock:
                    if not (self.cap > 0 and self.count >= self.cap and not self.closed):
                        self.q.put(value)
                        self.count += 1
                        _PROGRESS[0] += 1  # pasar un mensaje es avanzar
                        return
                wait.enter_section()
                wait.check_value()
                time.sleep(poll * random.uniform(0.7, 1.3))
        finally:
            wait.leave_section()

    def recv(self, cancel_event, poll=0.02):
        wait = _ChanWait()
        try:
            return self._recv(cancel_event, poll, wait)
        finally:
            wait.leave_section()

    def _recv(self, cancel_event, poll, wait):
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            try:
                # Jitter (±30%) sobre el poll: con muchos canales/tareas
                # esperando, un timeout fijo hace que todos los threads se
                # despierten en el mismo instante y compitan por el GIL a la
                # vez ("thundering herd"). El jitter desincroniza esos
                # despertares sin cambiar la cota máxima de espera por vuelta
                # ni la semántica de cancelación/cierre (ver AVANCE_CAP8.md).
                v = self.q.get_nowait() if not wait.active else self.q.get(timeout=poll * random.uniform(0.7, 1.3))
                with self.lock:
                    self.count -= 1
                _PROGRESS[0] += 1  # pasar un mensaje es avanzar
                return SomeVal(v)
            except queue.Empty:
                with self.lock:
                    if self.closed and self.q.empty():
                        return NoneVal()
                wait.enter_section()
                wait.check_value()
                continue

    def try_recv(self):
        """Some(valor) si hay uno encolado ahora mismo; None si no (no espera)."""
        with self.lock:
            try:
                v = self.q.get_nowait()
            except queue.Empty:
                return NoneVal()
            self.count -= 1
            return SomeVal(v)

    def close(self):
        with self.lock:
            self.closed = True

    def sender(self):
        return self

    def receiver(self):
        return self


class _ListView:
    """Los elementos de un pedazo v[a..b]: una vista sobre la
    lista de v, sin copiar. Leer y escribir un elemento va a la lista original,
    como la vista de C del nativo (scar_vec_chunk_*). No crece ni se achica: el
    checker solo deja pasar un pedazo a un parámetro que no cambia de largo."""
    __slots__ = ("base", "from_pos", "length", "written")

    def __init__(self, base, start_from, long, written=0):
        self.written = written   # la `a` de `v[a..b]`, para los mensajes
        self.base = base
        self.from_pos = start_from
        self.length = long

    def __len__(self):
        return self.length

    def _pos(self, i):
        if i < 0:
            i += self.length
        if not (0 <= i < self.length):
            raise IndexError(i)
        return self.from_pos + i

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self.base[self.from_pos + k] for k in range(*i.indices(self.length))]
        return self.base[self._pos(i)]

    def __setitem__(self, i, value):
        self.base[self._pos(i)] = value

    def __iter__(self):
        for k in range(self.length):
            yield self.base[self.from_pos + k]

    def __eq__(self, other):
        return list(self) == list(other)


class ScarVec:
    """Lista dinámica de tamaño variable. No es
    thread-safe a propósito (a diferencia de ScarChan): un Vec compartido
    entre tareas ya está cubierto por la regla de 'mover' del checker
    -- igual que un struct de usuario, cruza el límite de spawn/chan.send()
    por valor de propiedad, nunca por referencia compartida en vivo. Solo
    guarda referencias a lo que se empuja (`push` no copia), igual que
    ScarChan.send().

    'cap' (capacidad inicial opcional, ver scar_vec_new_<T> en codegen/
    y el bloque dedicado de vec_new en type_checker.py/_infer/Call) se
    acepta acá solo para que 'vec_new(N)' interprete igual de bien que
    compila -- no tiene ningún efecto real sobre una `list` de Python
    (ésta ya maneja su propio crecimiento amortizado internamente, no hay
    nada que "reservar" desde afuera como sí hace falta con el malloc
    manual del backend de C)."""
    def __init__(self, cap=0):
        self.items = []

    def push(self, value):
        self.items.append(value)

    def get(self, index):
        # Copia, no alias (ver scar_copy_value).
        if 0 <= index < len(self.items):
            return SomeVal(scar_copy_value(self.items[index]))
        return NoneVal()

    def pop(self):
        if self.items:
            return SomeVal(self.items.pop())
        return NoneVal()

    def set(self, index, value):
        # Mutación indexada (tape de Grad<T>): a diferencia de
        # push()/pop(), acá el índice debe existir de antes -- no extiende
        # el Vec ni actúa como "insert". Fuera de rango es un error real
        # del programa (panic), no un caso silencioso como get()/pop()
        # devolviendo None: escribir en un índice que no existe casi
        # siempre es un bug del llamador, y silenciarlo escondería una
        # escritura perdida. Mismo criterio que el indexado de str
        # ("índice fuera de rango", ver eval de IndexExpr).
        if not (0 <= index < len(self.items)):
            raise ScarRuntimeError(
                tr(f"index out of range: {index} (length {len(self.items)})",
                    f"índice fuera de rango: {index} (longitud {len(self.items)})")
            )
        self.items[index] = value

    def replace(self, index, value):
        # Como set(), pero devuelve el elemento que estaba (el
        # mismo objeto, sin copiar: ya no está en el Vec, así que pasa a ser
        # de quien llama). Para modificar un struct guardado en un Vec sin
        # copiarlo: sacarlo con replace, cambiarlo y devolverlo con set.
        if not (0 <= index < len(self.items)):
            raise ScarRuntimeError(
                tr(f"index out of range: {index} (length {len(self.items)})",
                    f"índice fuera de rango: {index} (longitud {len(self.items)})")
            )
        old = self.items[index]
        self.items[index] = value
        return old

    def __len__(self):
        return len(self.items)

    def __repr__(self):
        # Cada elemento con el formato de adentro de un contenedor
        # (str entre comillas, bool True/False), igual que Some(...) y un
        # campo de struct, y en cualquier lugar (suelto, en un Option o
        # Result, en un campo). Antes un Vec adentro de algo salía como
        # <interpreter.ScarVec object at 0x...>, y suelto como [a, b], que no
        # distingue ["a, b"] de ["a", "b"]. Mismo texto que scar_fmt_Vec_* del
        # nativo.
        return scar_repr(self)  # iterativo (2.7)


class ScarMap:
    """Diccionario clave->valor. Mismo patrón que ScarVec: no es thread-safe a
    propósito (la regla de 'mover' del checker ya
    cubre un Map compartido entre tareas), y `.set()` no copia el valor --
    guarda la misma referencia, igual que ScarVec.push()/ScarChan.send(). Las
    claves se comparan por igualdad/hash de Python, que ya coincide con `==`
    de SCAR para los primitivos (i32/i64/f64/str/bool son los únicos K
    soportados por ahora -- ver la nota en MAP_MARK de type_checker.py sobre
    por qué no hay hashing de structs todavía)."""
    def __init__(self):
        self.items = {}

    def set(self, key, value):
        self.items[key] = value

    def get(self, key):
        # Copia, no alias (ver scar_copy_value).
        if key in self.items:
            return SomeVal(scar_copy_value(self.items[key]))
        return NoneVal()

    def remove(self, key):
        if key in self.items:
            return SomeVal(self.items.pop(key))
        return NoneVal()

    def __len__(self):
        return len(self.items)

    def __repr__(self):
        # Mismo criterio que ScarVec.__repr__. El nativo todavía no
        # imprime un Map (su tabla no guarda el orden de inserción).
        return scar_repr(self)  # iterativo (2.7)


class ScarShared:
    """Un Shared (ver COMP_MARK en types_.py): n u64 que ven todas las tareas
    que la tienen. Es el mismo objeto en todas (scar_copy_value no la copia, como
    a un canal). En el nativo cada lectura y escritura es un atómico relajado de
    64 bits; acá un lock hace lo mismo (una entrada nunca queda a medias)."""
    def __init__(self, n):
        if n < 0:
            raise ScarRuntimeError(tr(f"compartida_nueva: the length cannot be negative ({n})",
                f"compartida_nueva: el largo no puede ser negativo ({n})"))
        self.payload_values = [0] * n
        self._lock = threading.Lock()

    def _check_value(self, i):
        if not (0 <= i < len(self.payload_values)):
            raise ScarRuntimeError(
                tr(f"index out of range: {i} (length {len(self.payload_values)})",
                    f"índice fuera de rango: {i} (longitud {len(self.payload_values)})"))

    def get(self, i):
        self._check_value(i)
        with self._lock:
            return self.payload_values[i]

    def set(self, i, x):
        self._check_value(i)
        with self._lock:
            self.payload_values[i] = x & 0xFFFFFFFFFFFFFFFF

    def _check_pair(self, what, i):
        if i % 2 != 0 or not (0 <= i and i + 1 < len(self.payload_values)):
            raise ScarRuntimeError(
                tr(f"{what}: the index must be even and have another one after it: {i} (length {len(self.payload_values)})",
                    f"{what}: el índice tiene que ser par y tener otro después: {i} (longitud {len(self.payload_values)})"))

    def set_pair(self, i, a, b):
        """t.set_pair(i, a, b): los dos de una vez (el mismo lock)."""
        self._check_pair("set_pair", i)
        with self._lock:
            self.payload_values[i] = a & 0xFFFFFFFFFFFFFFFF
            self.payload_values[i + 1] = b & 0xFFFFFFFFFFFFFFFF

    def find_pair(self, i, a):
        """t.find_pair(i, a): Some(t[i + 1]) si t[i] es a, leídos juntos."""
        self._check_pair("find_pair", i)
        with self._lock:
            k, d = self.payload_values[i], self.payload_values[i + 1]
        return SomeVal(U64(d)) if k == (a & 0xFFFFFFFFFFFFFFFF) else NoneVal()

    def __repr__(self):
        return "<shared>"


class ScarPipe:
    """Un pipe real del sistema operativo (os.pipe()), expuesto a SCAR como sus
    dos extremos (fd de lectura y fd de escritura) vía métodos, igual que ScarChan
    expone .sender()/.receiver() en vez de campos — así el type checker no necesita
    que el usuario declare un struct para esto (ver PIPE_MARK en type_checker.py).

    Es la primera fuente real de I/O bloqueante del lenguaje: a
    diferencia de sleep(), read_pipe() sobre el extremo de lectura puede bloquearse
    de verdad esperando datos externos.
    """
    def __init__(self):
        self.read_fd, self.write_fd = os.pipe()
        _PIPE_FDS.update((self.read_fd, self.write_fd))

    def __repr__(self):
        # un placeholder fijo, como <file>/<canal>, no el repr de Python (que
        # cambia en cada corrida). El nativo imprime lo mismo.
        return "<pipe>"


# Los fd que el programa abrió con pipe_new(). Junto con _FDS_HEREDADOS, son los
# únicos que read_pipe() puede leer: el resto pertenece a Python o a una
# librería del intérprete, no al programa.
_PIPE_FDS = set()


def _program_fd(fd):
    return fd in _INHERITED_FDS or fd in _PIPE_FDS


class ScarFile:
    """Un archivo del
    sistema operativo abierto vía file_open(path, mode). Mismo patrón
    estructural que ScarPipe/ScarChan: expone su comportamiento por métodos
    (.read_all()/.write()/.close()), no por campos de struct de usuario (ver
    FILE_MARK en type_checker.py) -- así no hace falta que el usuario declare
    un struct para esto. mode está restringido a 'r'/'w'/'a' (texto): modos
    binarios o combinados ('rb', 'r+') quedan fuera de este corte a propósito,
    para no tener que decidir todavía cómo se vería un str binario en SCAR.

    A diferencia de read_pipe(), NO necesita el mecanismo de cancelación
    cooperativa (self.ctx del intérprete): fopen()/fread()/fwrite() sobre un
    archivo local son operaciones que terminan solas (a diferencia de un pipe
    esperando datos de otro proceso), así que puede vivir en BUILTINS como
    cualquier función común en vez de necesitar despacho especial en eval().
    """
    def __init__(self, handle):
        self.handle = handle

    def __repr__(self):
        # Igual que TaskHandle, un placeholder fijo -- no el repr por defecto
        # de Python (que incluiría una dirección de memoria no reproducible)
        # -- para que Ok(File)/Err(...) se pueda imprimir con salida
        # comparable, carácter por carácter, contra el backend de C (ver
        # _value_fmt en codegen/, caso FILE_MARK).
        return "<file>"

    # Cerrar uno ya cerrado no hace nada y usarlo da Err, igual
    # que la tabla de handles del nativo (scar_h_get/scar_h_release).
    @property
    def is_closed(self):
        return self.handle.closed

    def read_all(self):
        if self.is_closed:
            return Err("archivo cerrado")
        try:
            return Ok(self.handle.read())
        except OSError as e:
            return Err(tr(f"read error: {e.strerror or str(e)}",
                f"error de lectura: {e.strerror or str(e)}"))

    def read_bytes(self, n, method_name="read_bytes"):
        """Hasta n bytes crudos (0..255) en un Vec<i32> (read_bytes) o en un
        Vec<u8> (read_u8); vacío en el fin de archivo. Mismo contrato que
        scar_file_read_bytes / scar_file_read_u8."""
        if n < 0:
            raise ScarRuntimeError(f"{method_name}: cantidad negativa ({n})")
        if self.is_closed:
            return Err("archivo cerrado")
        try:
            data = self.handle.buffer.read(n)
        except OSError as e:
            return Err(tr(f"read error: {e.strerror or str(e)}",
                f"error de lectura: {e.strerror or str(e)}"))
        return Ok(_bytes_to_vec(data, method_name))

    def write(self, s):
        if self.is_closed:
            return Err("archivo cerrado")
        try:
            n = self.handle.write(s)
            return Ok(n)
        except OSError as e:
            return Err(tr(f"write error: {e.strerror or str(e)}",
                f"error de escritura: {e.strerror or str(e)}"))

    def write_bytes(self, v):
        if self.is_closed:
            return Err("archivo cerrado")
        data = _vec_to_bytes(v)
        try:
            self.handle.flush()
            self.handle.buffer.write(data)
            return Ok(len(data))
        except OSError as e:
            return Err(tr(f"write error: {e.strerror or str(e)}",
                f"error de escritura: {e.strerror or str(e)}"))

    def read_f32(self, n):
        """Hasta n f32 (4 bytes cada uno, little endian); menos en el fin del
        archivo, y Err si termina a mitad de un número. Mismo contrato que
        scar_file_read_f32. Los nan pasan por _f32_de_bits, que conserva sus
        bits (struct 'f' volvería silencioso uno de señal)."""
        if n < 0:
            raise ScarRuntimeError(f"read_f32: cantidad negativa ({n})")
        if self.is_closed:
            return Err("archivo cerrado")
        try:
            data = self.handle.buffer.read(4 * n)
        except OSError as e:
            return Err(tr(f"read error: {e.strerror or str(e)}",
                f"error de lectura: {e.strerror or str(e)}"))
        if len(data) % 4:
            return Err(tr("read_f32: the file ends in the middle of an f32",
                "read_f32: el archivo termina a mitad de un f32"))
        k = len(data) // 4
        bits = struct.unpack(f"<{k}I", data)
        nums = struct.unpack(f"<{k}f", data)
        v = ScarVec(k)
        v.items = [_f32_from_bits(u) if (u & 0x7F800000) == 0x7F800000 and (u & 0x7FFFFF) else F32(x)
                   for u, x in zip(bits, nums)]
        return Ok(v)

    def write_f32(self, v):
        """Los f32 del Vec, 4 bytes cada uno en little endian; Ok(cuántos)."""
        if self.is_closed:
            return Err("archivo cerrado")
        data = struct.pack(f"<{len(v.items)}I", *[_f32_bits(x) for x in v.items])
        try:
            self.handle.flush()
            self.handle.buffer.write(data)
            return Ok(len(v.items))
        except OSError as e:
            return Err(tr(f"write error: {e.strerror or str(e)}",
                f"error de escritura: {e.strerror or str(e)}"))

    def close(self):
        self.handle.close()


def _bytes_to_vec(data, method_name):
    """Los bytes leídos como Vec: de i32 con read_bytes, de u8 con read_u8."""
    v = ScarVec(len(data))
    v.items = [U8(b) for b in data] if method_name == "read_u8" else list(data)
    return v


def _vec_to_bytes(v):
    """Los valores de un Vec<i32> o un Vec<u8> como bytes; uno fuera de 0..255
    (solo puede pasar en un Vec<i32>) es un panic (igual que scar_bytes_from_vec
    en el nativo)."""
    for x in v.items:
        if not 0 <= x <= 255:
            raise ScarRuntimeError(tr(f"write_bytes: {x} is not a byte (0..255)",
                f"write_bytes: {x} no es un byte (0..255)"))
    return bytes(v.items)


class ScarSocket:
    """Backlog de I/O, último pendiente de la stdlib mínima: E/S
    de red. Envuelve un socket.socket() de Python ya conectado -- devuelto
    por tcp_connect() o por Listener.accept() -- mismo patrón estructural
    que ScarFile/ScarPipe: sin struct de usuario, todo por métodos
    (.read()/.write()/.close(), ver SOCKET_MARK en type_checker.py).

    A diferencia de ScarFile.read_all() (que lee hasta EOF, algo que un
    archivo local siempre alcanza), .read() de un socket NO puede esperar a
    EOF: la otra punta puede seguir la conexión abierta indefinidamente sin
    mandar nada más. Por eso .read() tiene la MISMA semántica que
    read_pipe(): devuelve lo que haya disponible en una sola
    lectura (Ok(str), posiblemente parcial), Err("EOF") si la otra punta
    cerró, o ScarIOTimeout si nadie manda nada y nadie cancela -- ver
    Interpreter._interruptible_socket_read().
    """
    def __init__(self, sock):
        self.sock = sock

    def __repr__(self):
        # Mismo criterio que ScarFile/TaskHandle: placeholder fijo, no la
        # dirección de memoria del objeto Python, para salida comparable
        # carácter por carácter contra el backend de C.
        return "<socket>"

    @property
    def is_closed(self):
        # ver ScarFile.cerrado
        return self.sock.fileno() == -1

    def write(self, s):
        if self.is_closed:
            return Err("socket cerrado")
        try:
            data = s.encode("utf-8")
            self.sock.sendall(data)
            return Ok(len(data))
        except OSError as e:
            return Err(tr(f"write error: {e.strerror or str(e)}",
                f"error de escritura: {e.strerror or str(e)}"))

    def write_bytes(self, v):
        if self.is_closed:
            return Err("socket cerrado")
        data = _vec_to_bytes(v)
        try:
            self.sock.sendall(data)
            return Ok(len(data))
        except OSError as e:
            return Err(tr(f"write error: {e.strerror or str(e)}",
                f"error de escritura: {e.strerror or str(e)}"))

    def close(self):
        self.sock.close()


class ScarListener:
    """Devuelto por tcp_listen(port): un socket de servidor ya en bind()+
    listen(), esperando conexiones entrantes. Igual que ScarSocket, sin
    struct de usuario -- expone .accept()/.close() (ver LISTENER_MARK en
    type_checker.py). .accept() es la segunda fuente de I/O bloqueante real
    del lenguaje después de read_pipe(): esperar una conexión
    entrante puede bloquearse indefinidamente esperando a un proceso
    externo, así que necesita el mismo mecanismo de cancelación cooperativa
    -- ver Interpreter._interruptible_accept().
    """
    def __init__(self, sock):
        self.sock = sock

    def __repr__(self):
        return "<listener>"

    @property
    def is_closed(self):
        return self.sock.fileno() == -1

    def close(self):
        self.sock.close()


class Region:
    """Región de memoria ligada al ciclo de vida de una tarea."""
    def __init__(self, owner_name):
        self.owner_name = owner_name
        self.released = False

    def release(self, log):
        if not self.released:
            self.released = True
            log(tr(f"[region] released: region of '{self.owner_name}'",
                f"[región] liberada: región de '{self.owner_name}'"))


_M64 = (1 << 64) - 1


def _splitmix64(z):
    z = (z + 0x9E3779B97F4A7C15) & _M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _M64
    return z ^ (z >> 31)


class _ScarRand:
    """El generador de rand(), idéntico al del nativo
    (codegen._rand_runtime_c): xorshift64 sembrado con splitmix64, uno por
    tarea. La semilla de una task sale de la de su madre y del número de
    spawn de la madre, al crearla: no depende del scheduling. Con la misma
    semilla, los dos backends dan exactamente los mismos números (la
    conversión a f64 es exacta)."""
    __slots__ = ("state", "base", "kids")

    def __init__(self, seed):
        self.init(seed)

    def init(self, seed):
        self.base = seed & _M64
        self.kids = 0
        s = _splitmix64(self.base)
        self.state = s if s else 0x9E3779B97F4A7C15

    def child_seed(self):
        self.kids += 1
        return _splitmix64(self.base ^ ((self.kids * 0xD1B54A32D192ED03) & _M64))

    def next(self):
        x = self.state
        x ^= (x << 13) & _M64
        x ^= x >> 7
        x ^= (x << 17) & _M64
        self.state = x
        return (x >> 11) * (1.0 / (1 << 53))


def _startup_seed():
    env = os.environ.get("SCAR_SEED", "")
    if env:
        return int(env) & _M64
    return (int(time.time()) ^ id(object())) & _M64


class TaskContext:
    """Contexto de ejecución de una tarea: sus hijos, su región, su señal de cancelación."""
    def __init__(self, name, region, cancel_event, parent=None):
        self.name = name
        # Generador de rand() de esta tarea (ver _ScarRand). La
        # semilla de una hija se calcula acá, en el hilo de la madre.
        self.rand = _ScarRand(parent.rand.child_seed() if parent is not None
                              else _startup_seed())
        self.region = region
        self.cancel_event = cancel_event
        self.parent = parent
        self.children = []  # lista de TaskHandle
        self.sweep_at = 64  # con esta cantidad, un spawn suelta las que terminaron
        self.lends = []     # los `lend` abiertos: las tareas de cada uno
        # inject_chan/accept_chan: referencia al propio TaskHandle, para que
        # accept_chan() -- que corre DESDE ADENTRO de la task, en su propio
        # thread -- pueda encontrar el slot donde inject_chan() (que corre
        # en el thread de quien inyecta, típicamente otra tarea/main) deja
        # lo que le inyectaron. None para main (root_ctx): accept_chan()
        # nunca se llama ahí -- el checker ya lo prohíbe fuera de una
        # 'task' -- pero se inicializa igual para no depender de que nadie
        # lo pise primero.
        self.own_handle = None


class TaskHandle:
    def __init__(self, name, thread, cancel_event, region, accepted_types=None):
        self.name = name
        self.thread = thread
        self.cancel_event = cancel_event
        self.region = region
        self.result = None
        self.panic = None  # ScarPanic si la tarea murió anormalmente; None si no
        self._joined = False
        # True si la tarea terminó por
        # CANCELACIÓN antes de completar su cuerpo. Mismo papel que el
        # flag 'completed' del TaskContext nativo (ver scar_join_wait).
        self.cancelled_before_complete = False
        # Un slot POR TIPO declarado en 'accepts', no uno solo compartido.
        # Cada TypeAnn de 'accepts' de la task (accepted_types,
        # que spawn_task() arma desde decl.accepts) recibe su propio slot
        # independiente: así 'accepts Chan<i32>, Chan<str>' no hace que un
        # Chan<i32> en tránsito bloquee a un Chan<str> que nadie está
        # disputando (lo que pasaría con un solo slot compartido con tag de
        # tipo), ni permite que accept_chan() devuelva un canal de un tipo
        # que no es el que esa llamada en particular anotó (lo que pasaría
        # si el slot no tuviera tag de tipo en absoluto). Mismo
        # 'injected_lock' de siempre protege TODO el dict -- un lock por
        # tipo sería sobre-ingeniería para la concurrencia real de este
        # mecanismo (pocas tasks, pocos tipos aceptados por task).
        self.injected_lock = threading.Lock()
        self.injected_slots = {ty: None for ty in (accepted_types or [])}

    def __repr__(self):
        return f"<task {self.name}>"


class CancelledError(Exception):
    pass

class ReturnSignal(Exception):
    def __init__(self, value): self.value = value

class BreakSignal(Exception):
    """`break`. La atrapa el loop más interno; el checker ya
    garantizó que hay uno."""

class ScarRuntimeError(Exception):
    stmt = None      # la sentencia donde ocurrió (exec_block)


def utf8_output():
    """La salida de un programa SCAR es UTF-8, como la del binario (que
    escribe los bytes del str tal cual). Sin esto, en una máquina con otro
    locale (es_ES.ISO-8859-1) el intérprete escribía "ñ" en Latin-1 y el
    nativo en UTF-8: misma letra, bytes distintos. La llaman los que corren
    un programa (main.run_file, el runner de paridad), no la importación del
    módulo, para no cambiarle la salida a quien solo importa el intérprete."""
    for flow in (sys.stdout, sys.stderr):
        if (hasattr(flow, "reconfigure")
                and (flow.encoding or "").lower().replace("-", "") != "utf8"):
            flow.reconfigure(encoding="utf-8")


class ScarPanic(Exception):
    """Un panic real de SCAR: un error que no se puede manejar con Result/?.

    A diferencia de CancelledError (cooperación normal), esto representa que
    una tarea murió de forma anormal. Carga un mensaje ya formateado para
    humanos (nunca un traceback crudo de Python) y una
    cadena (`task_chain`) con los nombres de las tareas por las que se propagó, del
    origen hacia afuera, para poder mostrar "quién causó qué" en cascada.
    """
    def __init__(self, message, task_chain=None):
        super().__init__(message)
        self.message = message
        self.task_chain = task_chain if task_chain is not None else []


class ScarDeadlock(ScarPanic):
    """Caso especial de ScarPanic: join() no terminó dentro del timeout.

    Detectar deadlocks en general es indecidible; esto NO es una prueba de que hay
    un deadlock, es un timeout que dice "esto tardó demasiado, algo está mal".
    """
    pass


def _is_control(e):
    """Una excepción que es control de flujo del intérprete, o el panic de una hija que sube por un
    join() (ya dice dónde pasó): no es un error de la sentencia que corre. Un ScarPanic propio de
    esta tarea (un segundo join()) sí lo es."""
    return (isinstance(e, (ReturnSignal, BreakSignal, CancelledError))
            or (isinstance(e, ScarPanic) and bool(e.task_chain)))


class ScarIOTimeout(ScarRuntimeError):
    """Timeout de una operación de I/O bloqueante real (ej. read_pipe), no de un
    join() sobre una tarea.

    Deliberadamente NO es subclase de ScarPanic: si lo fuera, el `except ScarPanic`
    de spawn_task() la confundiría con "una tarea hija panickeó y me la re-lanzó
    join()" (un bug real que encontramos probando el timeout de read_pipe sin
    cancelación externa). Al ser un tipo separado, cae en el `except Exception`
    genérico de spawn_task(), que la envuelve como panic PROPIO de esta tarea, con
    el mensaje y task_chain correctos.
    """
    pass


# Timeout por defecto de join(): si una tarea no termina en este tiempo, se asume
# "probable deadlock", se cancela y se reporta — nunca nos colgamos en silencio.
# Es deliberadamente generoso para no dar falsos positivos con los sleep() de los
# ejemplos (hasta ~3s); un programa real debería poder ajustar esto por-llamada.
#
# Se ajusta sin tocar código con la variable de entorno
# SCAR_JOIN_TIMEOUT (segundos, float) -- 8.0 si no está seteada o no es un float
# válido. `cli.py` expone además `--join-timeout` en `run`/`build`, que fija esta
# misma variable antes de invocar al intérprete o a codegen.
#
# Deliberadamente NO son constantes de módulo calculadas una sola vez al
# importar: `cli.py` hace `import interpreter` (vía `main.py`) ANTES de
# parsear sus argumentos, así que si `--join-timeout` recién setea la
# variable de entorno después, una constante ya congelada en el import
# nunca la vería. Por eso cada sitio de uso llama a estas funciones, que
# releen la variable de entorno en el momento real de usar el timeout
# (join()/read_pipe()/sockets), no al importar el módulo.
# Progreso global del programa (todas las tasks): cada safepoint de trabajo
# real (entrada de bloque -- cuerpo de loop, de fn, rama de if -- y cada paso de
# sleep()) lo incrementa. join() solo declara "probable deadlock" si NINGUNA
# task avanzó durante SCAR_JOIN_TIMEOUT segundos seguidos: una task que tarda
# más de eso trabajando (programa lento, máquina cargada) ya no es un deadlock.
# Las esperas bloqueadas (recv/send en un canal, el propio join, I/O) no
# cuentan como progreso. Con el GIL, un += 1 ocasionalmente perdido no importa:
# solo se compara si cambió. Mismo mecanismo en el nativo (scar_progress).
_PROGRESS = [0]


def _read_join_timeout_env():
    raw = os.environ.get("SCAR_JOIN_TIMEOUT")
    if raw is None:
        return 8.0
    try:
        value = float(raw)
    except ValueError:
        print(
            tr(f"[scar] warning: SCAR_JOIN_TIMEOUT={raw!r} is not a valid number, "
            "using the default value (8.0)",
                f"[scar] aviso: SCAR_JOIN_TIMEOUT={raw!r} no es un número válido, "
            "usando el valor por defecto (8.0)"),
            file=sys.stderr,
        )
        return 8.0
    if value <= 0:
        print(
            tr(f"[scar] warning: SCAR_JOIN_TIMEOUT={raw!r} must be > 0, "
            "using the default value (8.0)",
                f"[scar] aviso: SCAR_JOIN_TIMEOUT={raw!r} debe ser > 0, "
            "usando el valor por defecto (8.0)"),
            file=sys.stderr,
        )
        return 8.0
    return value


# Timeout por defecto de una I/O bloqueante real (ej. read_pipe) cuando nadie la
# cancela. Deliberadamente MENOR que el de join(): si el timeout interno de
# I/O y el de join() del padre compitieran por el mismo valor, cuál gana sería una
# carrera de timing (a veces se ve el panic real de I/O, a veces el join() del padre
# gana primero y muestra "probable deadlock" en su lugar — un mensaje mucho menos
# útil, porque esconde la causa real). Con este margen, el panic de I/O SIEMPRE se
# dispara y se ve primero. El margen sigue fijo (0.5s); lo ajustable es la base
# (SCAR_JOIN_TIMEOUT), así que este valor siempre se recalcula relativo a ella.
IO_TIMEOUT_MARGIN = 0.5


def _read_io_timeout_env():
    return _read_join_timeout_env() - IO_TIMEOUT_MARGIN


def format_panic_message(exc: BaseException) -> str:
    """Formatea una excepción de Python como mensaje de panic legible para humanos,
    sin exponer un traceback interno del intérprete. Debajo, dónde ocurrió y la
    cadena de llamadas (_note_where); en una recursión sin fin, solo dónde (cuántas
    llamadas caben depende de la pila de cada backend)."""
    trail = getattr(exc, "scar_trail", None) or []
    if isinstance(exc, ScarRuntimeError):
        msg = str(exc)
    elif isinstance(exc, ScarPanic):
        msg = exc.message
    elif isinstance(exc, RecursionError):
        # El mismo mensaje que da el backend nativo
        msg = tr("stack overflow: recursion too deep (is a base case missing?)",
            "desbordamiento de pila: recursión demasiado profunda (¿falta un caso base?)")
        trail = trail[:1]
    else:
        msg = f"{type(exc).__name__}: {exc}"
    trail = [t for t in trail if t[0] is not None]
    if trail:
        msg += "\n" + "\n".join(panic_trail_lines(trail))
    return msg


_MISSING = object()



class Environment:
    __slots__ = ("vars", "parent")

    def __init__(self, parent=None):
        self.vars = {}
        self.parent = parent

    def define(self, name, value):
        self.vars[name] = value

    def get(self, name):
        env = self
        while env is not None:
            if name in env.vars:
                return env.vars[name]
            env = env.parent
        raise ScarRuntimeError(tr(f"undefined variable: {name}",
            f"variable no definida: {name}"))

    def set(self, name, value):
        env = self
        while env is not None:
            if name in env.vars:
                env.vars[name] = value
                return
            env = env.parent
        raise ScarRuntimeError(tr(f"undefined variable: {name}",
            f"variable no definida: {name}"))

    def lookup(self, name, default=None):
        """Como get(), pero sin excepción si no existe (camino caliente de
        _eval_Call: se consulta en cada llamada por nombre)."""
        env = self
        while env is not None:
            if name in env.vars:
                return env.vars[name]
            env = env.parent
        return default


class FnValue:
    """Una fn top-level usada como VALOR ('aplicar(duplicar, 5)', parámetros
    'f: fn(i32) -> i32'), como en el nativo (_fn_c_type en codegen/: puntero
    a función C). Sin captura: solo el nombre de la fn."""
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"<fn {self.name}>"

    def __eq__(self, other):
        return isinstance(other, FnValue) and other.name == self.name

    def __hash__(self):
        return hash(("FnValue", self.name))


class Interpreter:
    def __init__(self, verbose=True, program_args=(), traces=True):
        # Argumentos del programa (sin el nombre del archivo), los
        # que lee arg(i). Solo lectura después de construir el intérprete,
        # así que las tasks los leen sin lock.
        self.program_args = tuple(program_args)
        self.functions = {}
        self.gpu_writes = None        # qué GpuVec escribe cada gpu fn (gpu_fn.written_params)
        self.table_decls, self.tables = {}, {}   # las tablas constantes: su declaración y su valor
        self.structs = {}
        self.extern_functions = {}  # nombre -> callable de ctypes
        self.extern_types = {}  # nombre -> ExternTypeDecl: handle
                                  # opaco de FFI, representado en runtime como
                                  # ctypes.c_void_p -- ver _ctype_for/_bind_extern_fn.
        self.verbose = verbose
        # las líneas de depuración ([región], [tarea], [cascada], [nursery]):
        # `scar run` las muestra solo con --verbose
        self.traces = traces
        self._local_names = threading.local()   # contexto de tarea por-thread
        self._log_lock = threading.Lock()

    def log(self, msg):
        if self.verbose:
            with self._log_lock:
                print(msg)

    def runtime_notice(self, msg):
        """Un aviso del runtime ([PANIC] ...): va a la salida de errores, con
        el mismo texto que el binario. Lo impreso antes sale primero."""
        with self._log_lock:
            sys.stdout.flush()
            print(msg, file=sys.stderr, flush=True)

    def trace_msg(self, msg):
        """Una línea de depuración del intérprete, no del programa."""
        if self.traces:
            self.log(msg)

    # ---- contexto de tarea actual (por thread) ----
    @property
    def ctx(self) -> TaskContext:
        return self._local_names.ctx

    @ctx.setter
    def ctx(self, value):
        self._local_names.ctx = value

    def _builtin_arg(self, i):
        """arg(i): Some(el i-ésimo argumento) o None fuera de
        rango. Python decodifica argv con surrogateescape, así que se vuelve
        a los bytes originales (os.fsencode) y se decodifica en UTF-8
        estricto: la misma regla que scar_arg() del nativo sobre los mismos
        bytes. Un argumento que no es UTF-8 es un panic, nunca un texto
        inventado (reemplazar bytes cambiaría el dato sin avisar)."""
        if i < 0 or i >= len(self.program_args):
            return NoneVal()
        a = self.program_args[i]
        raw = os.fsencode(a) if isinstance(a, str) else bytes(a)
        try:
            return SomeVal(raw.decode("utf-8"))
        except UnicodeDecodeError:
            raise ScarRuntimeError(tr(f"arg({i}): the argument is not valid UTF-8",
                f"arg({i}): el argumento no es UTF-8 válido"))

    def cancel_check(self):
        if self.ctx.cancel_event.is_set():
            raise CancelledError()

    def join_task(self, handle: "TaskHandle", timeout=None):
        """join() consciente de la cancelación de quien espera.

        Un `thread.join()` bloqueante ciego tiene un problema real en cascadas de
        más de un nivel: si a MÍ (quien está esperando) me cancelan mientras estoy
        bloqueado acá, no me entero hasta que la tarea hija termine sola o se venza
        el timeout de deadlock — es decir, sigo "esperando en vano" exactamente lo
        que la concurrencia estructurada promete evitar. Por eso esperamos en pasos
        cortos, revisando en cada paso tanto si la hija ya terminó como si a
        nosotros nos cancelaron mientras tanto.
        """
        # Un segundo join() sobre el mismo handle es un error del programa,
        # no una lectura idempotente: el nativo panickea (scar_join_wait,
        # 'joined' en el TaskContext -- pthread_tryjoin_np() sobre un thread
        # ya joineado es UB), y el intérprete hace lo mismo, con el mismo
        # mensaje.
        if handle._joined:
            raise self._joined_twice(handle)
        self._wait_task(handle, timeout)
        with handle.injected_lock:   # dos tareas que la esperaban a la vez: se la lleva una
            if handle._joined:
                raise self._joined_twice(handle)
            handle._joined = True
        return self._join_result(handle)

    @staticmethod
    def _joined_twice(handle):
        return ScarPanic(
            tr(f"join() called more than once on '{handle.name}' -- "
                f"a task can only be joined once",
                f"join() llamado más de una vez sobre '{handle.name}' -- "
                f"una tarea solo puede joinearse una vez")
        )

    def _wait_task(self, handle, timeout=None):
        wait = timeout if timeout is not None else _read_join_timeout_env()
        poll = 0.02
        deadline = time.time() + wait
        seen = _PROGRESS[0]
        waiter_cancel = self.ctx.cancel_event
        wait_join = _ChanWait()   # Esperar un join también es estar trabado
        wait_join.enter_section()
        try:
            self._join_wait(handle, wait, poll, deadline, seen, waiter_cancel)
        finally:
            wait_join.leave_section()

    def _join_wait(self, handle, wait, poll, deadline, seen, waiter_cancel):
        while True:
            if waiter_cancel is not None and waiter_cancel.is_set():
                # A quien está haciendo join() lo cancelaron mientras esperaba. No
                # tiene sentido seguir esperando a la hija sin supervisión: la
                # cancelamos también (best-effort) y nos vamos ya vía
                # CancelledError, para que nuestro propio `finally` (en spawn_task
                # o run_main) siga la cascada hacia nuestros propios hijos.
                handle.cancel_event.set()
                raise CancelledError()
            step = min(poll, max(0.0, deadline - time.time()))
            handle.thread.join(timeout=step)
            if not handle.thread.is_alive():
                break
            if _PROGRESS[0] != seen:
                # alguna task avanzó: el plazo se cuenta desde acá
                seen = _PROGRESS[0]
                deadline = time.time() + wait
            if time.time() >= deadline:
                # No sabemos si es un deadlock real (indecidible en general), pero
                # nos negamos a colgarnos en silencio. Cancelamos y lo reportamos
                # como probable deadlock.
                handle.cancel_event.set()
                handle.thread.join(timeout=1)
                raise ScarDeadlock(
                    tr(f"join() on '{handle.name}' did not finish after {wait}s — "
                    f"probable deadlock (task cancelled, the cause could not be "
                    f"confirmed)",
                        f"join() sobre '{handle.name}' no terminó tras {wait}s — "
                    f"probable deadlock (tarea cancelada, no se pudo confirmar "
                    f"la causa)"),
                    task_chain=[handle.name],
                )

    def _join_result(self, handle):
        if handle.panic is not None:
            # Re-lanzar el panic de la tarea hija en quien la joinea. Si "quien" es
            # otra tarea, esto se vuelve un panic de esa tarea también (se propaga
            # solo, vía las excepciones de Python, tarea por tarea hacia arriba).
            raise handle.panic
        if handle.cancelled_before_complete:
            # Joinear una tarea que fue CANCELADA antes de terminar --
            # típicamente por la cascada de una hermana que panickeó -- es un
            # panic de quien espera, igual que en el nativo (scar_join_wait,
            # rama '!completed'), con el mismo mensaje. Si no, quien espera
            # seguiría ejecutando como si nada.
            raise ScarPanic(
                tr(f"join() on '{handle.name}' never completed -- it was cancelled before "
                f"finishing (probably by the cascade of a sibling task "
                f"that panicked)",
                    f"join() sobre '{handle.name}' nunca completo -- fue cancelada antes "
                f"de terminar (probablemente por la cascada de una tarea "
                f"hermana que panickeó)")
            )
        return handle.result


    def _inject_chan(self, handle: "TaskHandle", chan: "ScarChan", chan_ty: "TypeAnn"):
        """Entrega un canal a una task ya corriendo (inject_chan() en SCAR).
        De las tres condiciones, "la task destino declaró 'accepts' el
        tipo correcto" ya la probó type_checker.py de forma 100% estática
        antes de que este código corra (cuando pudo resolver la task
        concreta -- ver el comentario en type_checker.py sobre 'target is
        None') -- acá quedan las de runtime por naturaleza ("el handle
        sigue vivo", "no hay una inyección previa sin consumir PARA ESE
        TIPO"), verificadas atómicamente bajo el lock del propio handle
        para que dos inject_chan() concurrentes no se pisen en silencio, MÁS
        una repetición defensiva de "el tipo es uno de los aceptados" por si
        el checker no pudo validarlo estáticamente (handle con task destino
        no resuelta en compilación). chan_ty es el tipo estático de 'chan'
        tal como lo infirió el checker en el sitio de la llamada (anotado
        en el nodo Call por type_checker.py, ver 'expr.chan_ty' ahí) --  es
        la clave que decide A CUÁL slot va este canal quedan varios tipos
        aceptados a la vez, cada uno con su propio slot independiente (ver
        TaskHandle.injected_slots). Nunca bloquea: si el slot de ese tipo
        está ocupado, el tipo no es uno de los aceptados, o la task ya
        terminó, devuelve Err de inmediato -- es responsabilidad de quien
        llama reintentar si quiere."""
        if not handle.thread.is_alive():
            return Err(tr(f"the task '{handle.name}' already finished, it cannot be injected",
                f"la task '{handle.name}' ya terminó, no se puede inyectar"))
        with handle.injected_lock:
            if chan_ty not in handle.injected_slots:
                # Defensivo (ver docstring): el checker no siempre puede
                # resolver estáticamente la task destino de un TaskHandle
                # genérico, así que esta condición SÍ puede llegar a pasar
                # en un programa que compiló limpio.
                return Err(
                    tr(f"the task '{handle.name}' did not declare that it accepts "
                    f"{chan_ty!r} by injection",
                        f"la task '{handle.name}' no declaró aceptar "
                    f"{chan_ty!r} por inyección")
                )
            if handle.injected_slots[chan_ty] is not None:
                return Err(
                    tr(f"the task '{handle.name}' already has a pending injection of "
                    f"{chan_ty!r} not consumed yet (accept_chan())",
                        f"la task '{handle.name}' ya tiene una inyección de "
                    f"{chan_ty!r} pendiente sin consumir (accept_chan())")
                )
            handle.injected_slots[chan_ty] = chan
        return Ok(None)

    def _accept_chan(self, expected_ty: "TypeAnn"):
        """Contraparte de _inject_chan(): corre DESDE ADENTRO de la propia
        task, en su propio thread. A propósito no bloqueante (mismo
        criterio que documenta accept_chan() en type_checker.py: "intenta
        recibir un canal extra sin bloquear el resto de su trabajo") --
        consume el slot de expected_ty si hay algo esperando ahí, si no
        devuelve None ya mismo; la task decide sola si vuelve a preguntar
        más adelante. expected_ty viene de la anotación del 'let' que
        recibe esta llamada (ver _exec_LetStmt) -- es la ÚNICA fuente
        posible de T, igual que ya pasaba antes de este cambio, solo que
        ahora además decide de cuál de los slots (uno por tipo aceptado) se
        drena: si la task acepta más de un tipo, cada uno tiene su propio
        slot independiente, así que una inyección de un tipo nunca le tapa
        el paso a una inyección pendiente de otro tipo."""
        handle = self.ctx.own_handle
        if handle is None:
            # Defensivo: el checker ya garantiza que accept_chan() solo
            # aparece dentro de una 'task' (fn.is_task), así que esto no
            # debería pasar nunca en un programa que compiló limpio.
            return NoneVal()
        with handle.injected_lock:
            chan = handle.injected_slots.get(expected_ty)
            if chan is not None:
                handle.injected_slots[expected_ty] = None
        return NoneVal() if chan is None else SomeVal(chan)

    def _cancel_siblings(self, parent_ctx: TaskContext, panicked_handle: "TaskHandle"):
        """Semántica 'nursery': cuando una tarea panickea, sus hermanas (los otros
        hijos de su mismo padre) se cancelan de inmediato — no hace falta esperar a
        que el padre termine o haga join() para dejar de trabajar en vano."""
        for sib in parent_ctx.children:
            if sib is not panicked_handle and sib.thread.is_alive():
                self.trace_msg(
                    tr(f"[nursery] '{panicked_handle.name}' panicked -> "
                    f"cancelling its sibling '{sib.name}'",
                        f"[nursery] '{panicked_handle.name}' panickeó -> "
                    f"cancelando a su hermana '{sib.name}'")
                )
                sib.cancel_event.set()

    # ---- carga del programa ----
    def load(self, program: Program):
        main_file = getattr(program, "main_file", None)
        self.main_file = os.path.basename(main_file) if main_file else None
        # Hace falta el dict de extern_types COMPLETO antes de poder
        # arrancar los workers de FFI -- por eso un pre-paso aparte solo
        # para ExternTypeDecl, ANTES del loop principal (que sigue
        # registrando todo lo demás en un solo pase).
        for item in program.items:
            if isinstance(item, ExternTypeDecl):
                self.extern_types[item.name] = item
            elif isinstance(item, StructDecl):
                # un extern puede usar un struct declarado más abajo
                self.structs[item.name] = item

        extern_decls = [item for item in program.items if isinstance(item, ExternFnDecl)]
        ffi_pool = FfiWorkerPool()
        # Un worker por librería (`from "lib"`), no uno por función: así
        # el estado que una librería mantiene entre llamadas (ej. la
        # ventana viva de scarsdl) sigue funcionando -- ver comentario de
        # cabecera de ffi_worker.py.
        # `extern lib "x" en_proceso`: esas librerías se llaman directo por
        # ctypes, sin worker (el checker ya exigió la marca a las que no se
        # pueden aislar).
        in_process = {item.library for item in program.items if isinstance(item, ExternLibDecl)}
        decls_by_library = {}
        for decl in extern_decls:
            if decl.library is not None:
                decls_by_library.setdefault(decl.library, []).append(decl)

        for item in program.items:
            if isinstance(item, StructDecl):
                self.structs[item.name] = item
            elif isinstance(item, ConstDecl):
                self.table_decls[item.name] = item
            elif isinstance(item, FnDecl):
                self.functions[item.name] = item
            elif isinstance(item, ExternTypeDecl):
                pass  # ya cargado en el pre-paso de arriba
            elif isinstance(item, ExternFnDecl):
                worker = None
                if item.library is not None and item.library not in in_process:
                    try:
                        worker = ffi_pool.get_or_build(
                            item.library, decls_by_library[item.library], self.extern_types
                        )
                    except ScarFfiWorkerError as e:
                        # En modo estricto (SCAR_FFI_STRICT), un
                        # worker que no arranca debe abortar la carga del
                        # programa, no las llamadas individuales -- todavía
                        # no hay llamadas hechas acá, así que el error más
                        # claro es fallar ya mismo, igual que un error de
                        # tipo detectado antes de ejecutar (ver run_file en
                        # main.py, que ahora atrapa esto).
                        raise ScarRuntimeError(str(e))
                self.extern_functions[item.name] = _bind_extern_fn(
                    item, self.extern_types, worker, interp=self,
                    structs={n: d for n, d in self.structs.items() if not d.type_params},
                )

    def run_main(self, args=None):
        root_region = Region("main")
        root_ctx = TaskContext("main", root_region, threading.Event())
        self.ctx = root_ctx
        result = None
        panic = None
        try:
            result = self.call_function("main", args or [])
        except ScarPanic as p:
            if p.task_chain:
                # Llegó por cascada (un join() dentro de main() re-lanzó el panic de
                # una tarea hija).
                p.task_chain.append("main")
                panic = p
            else:
                # propio de main (un segundo join()), con dónde pasó
                panic = ScarPanic(format_panic_message(p), task_chain=["main"])
        except Exception as e:
            # Panic directo en el cuerpo de main() (no dentro de una tarea): antes
            # esto salía como traceback crudo de Python; ahora es un panic más.
            panic = ScarPanic(format_panic_message(e), task_chain=["main"])
        finally:
            # main() se trata como cualquier tarea a efectos de concurrencia
            # estructurada: si termina (normal, por panic, o lo que sea) con hijos
            # vivos sin join(), se cancelan en cascada antes de liberar su región.
            for child in root_ctx.children:
                if child.thread.is_alive():
                    self.trace_msg(tr(f"[cascade] 'main' ends -> cancelling '{child.name}'",
                        f"[cascada] 'main' termina -> cancelando '{child.name}'"))
                    child.cancel_event.set()
                    child.thread.join(timeout=1)
            root_region.release(self.trace_msg)
        if panic is not None:
            raise panic
        return result

    # ---- fn de SCAR como callback de una extern "C" fn ----
    def _ffi_cb_state(self):
        """Estado por hilo de la llamada extern en curso: el panic que haya
        ocurrido adentro de un callback (None si ninguno)."""
        state = getattr(self._local_names, "ffi_cb", None)
        if state is None:
            state = self._local_names.ffi_cb = _FfiCbState()
        return state

    def _ffi_trampoline(self, fv, ann, cfunctype):
        if not isinstance(fv, FnValue):
            raise ScarRuntimeError(tr(f"extern: expected an fn as callback, got {fv!r}",
                f"extern: se esperaba una fn como callback, se dio {fv!r}"))
        cache = self.__dict__.setdefault("_ffi_trampolines", {})
        key = (fv.name, tuple(repr(t) for t in ann.args))
        if key in cache:
            return cache[key][0]
        params, ret = ann.args[:-1], ann.args[-1]

        def py_cb(*c_args):
            state = self._ffi_cb_state()
            if state.error is not None:
                # Ya hubo un panic en esta llamada extern: en el nativo el
                # proceso (o la task) ya no vuelve a ejecutar código SCAR.
                return _CB_DEFAULT[ret.name]
            _flush_c_stdio()
            args = [
                ctypes.string_at(a).decode("utf-8", errors="replace")
                if t.name == "str" and a is not None else
                ("" if t.name == "str" else _ffi_from_c(a, t.name))
                for a, t in zip(c_args, params)
            ]
            try:
                r = self.call_function(fv.name, args)
            except BaseException as e:  # panic/cancelación: se re-lanza al volver de C
                state.error = e
                return _CB_DEFAULT[ret.name]
            finally:
                sys.stdout.flush()
            return r

        tramp = cfunctype(py_cb)
        cache[key] = (tramp,)
        return tramp

    # ---- llamada de función/tarea (misma lógica; task añade thread+región) ----
    def call_function(self, name, arg_values):
        decl = self.functions.get(name)
        if decl is None:
            raise ScarRuntimeError(tr(f"undefined function: {name}",
                f"función no definida: {name}"))
        env = Environment()
        for param, val in zip(decl.params, arg_values):
            env.define(param.name, val)
        try:
            self.exec_block(decl.body, env)
        except ReturnSignal as r:
            return r.value
        except Exception as e:
            if not _is_control(e):
                if decl.is_gpu or getattr(decl, "hidden_frame", False):
                    self._drop_where(e)
                else:
                    self._close_where(e, "main" if getattr(decl, "is_main_result", False) else name)
            raise
        return None

    def spawn_task(self, name, arg_values):
        decl = self.functions.get(name)
        if decl is None:
            raise ScarRuntimeError(tr(f"undefined task: {name}",
                f"tarea no definida: {name}"))

        parent_ctx = self.ctx
        region = Region(name)
        cancel_event = threading.Event()
        handle = TaskHandle(name, None, cancel_event, region, accepted_types=decl.accepts)
        child_ctx = TaskContext(name, region, cancel_event, parent=parent_ctx)
        # La propia task necesita encontrar su TaskHandle desde
        # adentro (accept_chan() corre en su thread, ver comentario en
        # TaskContext) -- se conecta acá, antes de arrancar el thread, para
        # que esté listo desde el primer statement del cuerpo.
        child_ctx.own_handle = handle

        def run():
            self.ctx = child_ctx
            env = Environment()
            for param, val in zip(decl.params, arg_values):
                env.define(param.name, val)
            self.trace_msg(tr(f"[task] starting '{name}' (own region)",
                f"[tarea] iniciando '{name}' (región propia)"))
            result = None
            try:
                self.exec_block(decl.body, env)
            except ReturnSignal as r:
                result = r.value
            except CancelledError:
                self.trace_msg(tr(f"[task] '{name}' cancelled", f"[tarea] '{name}' cancelada"))
                result = Err("cancelada")
                handle.cancelled_before_complete = True
            except ScarPanic as p:
                if not p.task_chain:
                    # propio (un segundo join()): no hay hija de quien decirlo; sí dónde pasó
                    self._close_where(p, name)
                    p.message = format_panic_message(p)
                    self.runtime_notice(tr(f"[PANIC] the task '{name}' died: {p.message}",
                        f"[PANIC] la tarea '{name}' murió: {p.message}"))
                    p.task_chain.append(name)
                    self._cancel_siblings(parent_ctx, handle)
                    handle.panic = p
                    return
                # Esto llegó de un join() sobre una hija que panickeó: el panic se
                # vuelve nuestro también, y sigue subiendo la cadena tarea por tarea.
                p.task_chain.append(name)
                child_task = p.task_chain[-2]
                self.runtime_notice(tr(f"[PANIC] the task '{name}' died because its child '{child_task}' "
                           f"panicked: {p.message}",
                    f"[PANIC] la tarea '{name}' murió porque su hija '{child_task}' "
                           f"panickeó: {p.message}"))
                self._cancel_siblings(parent_ctx, handle)
                handle.panic = p
            except Exception as e:
                # Un panic real y propio de esta tarea (no un Err() manejable): se
                # loguea con mensaje claro, nunca un traceback crudo de Python.
                self._close_where(e, name)
                msg = format_panic_message(e)
                self.runtime_notice(tr(f"[PANIC] the task '{name}' died: {msg}",
                    f"[PANIC] la tarea '{name}' murió: {msg}"))
                panic = ScarPanic(msg, task_chain=[name])
                self._cancel_siblings(parent_ctx, handle)
                handle.panic = panic
            finally:
                # Concurrencia estructurada: si esta tarea termina y aún tiene
                # hijos sin `join()`, se cancelan en cascada antes de liberar la región.
                for child in child_ctx.children:
                    if child.thread.is_alive():
                        self.trace_msg(tr(f"[cascade] '{name}' ends without join() of '{child.name}' -> cancelling",
                            f"[cascada] '{name}' termina sin join() de '{child.name}' -> cancelando"))
                        child.cancel_event.set()
                        child.thread.join(timeout=1)
                region.release(self.trace_msg)
            handle.result = result

        # daemon=True: un thread verdaderamente huérfano (ej. bloqueado para siempre
        # en un recv() sin nadie que lo cancele) no puede retener al proceso entero
        # como rehén cuando el programa decide terminar.
        def run_counted():
            try:
                run()
            finally:
                _threads_add("live", -1)  # Una tarea menos que puede mover algo

        t = threading.Thread(target=run_counted, name=name, daemon=True)
        handle.thread = t
        if len(parent_ctx.children) >= parent_ctx.sweep_at:
            # las que ya terminaron no hace falta cancelarlas: que un spawn en un bucle no las junte
            parent_ctx.children = [c for c in parent_ctx.children if c.thread.is_alive()]
            parent_ctx.sweep_at = max(64, 2 * len(parent_ctx.children))
        parent_ctx.children.append(handle)
        _threads_add("live", 1)
        try:
            t.start()
        except BaseException:
            _threads_add("live", -1)
            raise
        return handle

    # ---- ejecución de statements ----
    def exec_block(self, block: Block, env: Environment):
        # Punto de cancelación único por entrada de bloque (no por statement).
        # Un bloque se re-entra exactamente en los lugares donde el trabajo puede
        # volverse no acotado: cada iteración de un loop (el cuerpo es un bloque),
        # cada llamada a función/tarea (el cuerpo es un bloque), cada rama de un
        # `if` que se toma. Código lineal sin loops ni llamadas es acotado por
        # construcción y no necesita revisión intermedia. Esto es exactamente lo
        # que un compilador real insertaría como "safepoint": en el back-edge de
        # cada loop y en el prólogo de cada función, no en cada instrucción — es
        # el mismo patrón que usan los safepoints de GC en JVM/Go, y evita el
        # costo de revisar una bandera en cada statement una vez que esto compile
        # a código nativo en vez de interpretarse.
        _PROGRESS[0] += 1
        if self._local_names.ctx.cancel_event.is_set():   # cancel_check(), sin sus dos llamadas
            raise CancelledError()
        for stmt in block.stmts:
            # exec_stmt, llamando directo a la función ya resuelta de la sentencia
            f = stmt._ev
            if f is None:
                f = self._resolve_stmt(stmt)
            try:
                f(self, stmt, env)
            except Exception as e:
                if not _is_control(e):
                    if isinstance(e, ScarRuntimeError) and e.stmt is None:
                        e.stmt = stmt      # la sentencia de más adentro: su línea la dice un error en una gpu fn
                    self._note_where(e, stmt)
                raise

    def _note_where(self, e, stmt):
        """Un error que se vuelve panic sube por las sentencias: la de más adentro dice dónde
        ocurrió, y al salir de cada fn (call_function), la sentencia que la llamó se agrega
        como el renglón siguiente de la cadena (panic_trail_lines)."""
        trail = getattr(e, "scar_trail", None)
        if trail is not None and trail[-1][0] is None:
            return      # una sentencia de afuera en la misma fn (el for de un if): ya está
        file = getattr(stmt, "source_file", None)
        where = [None, os.path.basename(file) if file else (self.main_file or "?"), getattr(stmt, "line", 0) or 0]
        if trail is None:
            e.scar_trail = [where]
        else:
            trail.append(where)

    @staticmethod
    def _drop_where(e):
        """Una gpu fn no tiene renglón propio (en el binario tampoco: su cuerpo va también a la
        tarjeta): dónde pasó lo dice la sentencia que la llamó."""
        trail = getattr(e, "scar_trail", None)
        if trail and trail[-1][0] is None:
            trail.pop()
            if not trail:
                del e.scar_trail

    @staticmethod
    def _close_where(e, fn_name):
        """El renglón abierto de la cadena es de esta fn: se le pone su nombre."""
        trail = getattr(e, "scar_trail", None)
        if trail and trail[-1][0] is None:
            trail[-1][0] = fn_name

    def exec_stmt(self, stmt, env: Environment):
        f = stmt._ev
        if f is None:
            f = self._resolve_stmt(stmt)
        f(self, stmt, env)

    def _resolve_stmt(self, stmt):
        """La función que ejecuta `stmt` (su manejador), guardada en stmt._ev."""
        f = self._STMT_DISPATCH.get(type(stmt))
        if f is None:
            raise ScarRuntimeError(tr(f"statement not supported: {type(stmt).__name__}",
                f"statement no soportado: {type(stmt).__name__}"))
        if type(stmt) is LetStmt and not _special_let(stmt):
            # el caso común de un let: evaluar y definir, sin revisar en cada
            # vuelta lo de accept_chan ni lo del f64 (ver _exec_LetStmt)
            name, E = stmt.name, stmt.expr

            def f(interp, st, env):
                env.vars[name] = (E._ev or interp._resolve_eval(E))(interp, E, env)
        stmt._ev = f
        return f

    def _exec_LetStmt(self, stmt, env: Environment):
        if (
            isinstance(stmt.expr, Call)
            and isinstance(stmt.expr.callee, Ident)
            and stmt.expr.callee.name == "accept_chan"
        ):
            # accept_chan() no tiene de dónde sacar su T salvo la anotación
            # de ESTE 'let' -- mismo criterio que type_checker.py (ver el
            # branch dedicado en _check_stmt/LetStmt ahí); además esa T decide de
            # cuál slot (uno por tipo aceptado) se drena, ver _accept_chan.
            # stmt.declared_type es Option<Chan<T>>; .args[0] es Chan<T>,
            # que es la clave que usa TaskHandle.injected_slots.
            expected_ty = stmt.declared_type.args[0]
            value = self._accept_chan(expected_ty)
        else:
            value = (stmt.expr._ev or self._resolve_eval(stmt.expr))(self, stmt.expr, env)
        # 'let z: f64 = 5; let m = z / 2' da 2.5: el intérprete es dinámico
        # y, sin esto, una anotación 'f64' sobre un valor que evalúa a un
        # int de Python (literal i32, u otro entero) dejaría 'z' guardado
        # como int -- _scar_div/_scar_mod deciden
        # truncar o no SOLO mirando el tipo runtime de Python, no lo que
        # type_checker.py ya validó y promovió (mismo criterio que ese
        # checker: i32 -> f64 es una promoción válida en un 'let'
        # anotado). 'bool' es subclase de 'int' en Python -- excluido a
        # propósito, un 'let x: f64 = true' ya es un error de tipo que
        # type_checker.py rechaza antes de llegar acá.
        if (
            stmt.declared_type is not None
            and stmt.declared_type.name == "f64"
            and isinstance(value, int)
            and not isinstance(value, bool)
        ):
            value = float(value)
        env.define(stmt.name, value)

    def _exec_ReturnStmt(self, stmt, env: Environment):
        value = (stmt.expr._ev or self._resolve_eval(stmt.expr))(self, stmt.expr, env) if stmt.expr is not None else None
        raise ReturnSignal(value)

    def _exec_BreakStmt(self, stmt, env: Environment):
        raise BreakSignal()

    def _exec_ExprStmt(self, stmt, env: Environment):
        (stmt.expr._ev or self._resolve_eval(stmt.expr))(self, stmt.expr, env)

    def _exec_AssignStmt(self, stmt, env: Environment):
        value = (stmt.expr._ev or self._resolve_eval(stmt.expr))(self, stmt.expr, env)
        if isinstance(stmt.target, Ident):
            env.set(stmt.target.name, value)
        elif isinstance(stmt.target, FieldAccess):
            obj = (stmt.target.obj._ev or self._resolve_eval(stmt.target.obj))(self, stmt.target.obj, env)
            obj.fields[stmt.target.field] = value
        else:
            raise ScarRuntimeError(tr("invalid assignment target",
                "destino de asignación inválido"))

    def _exec_IfStmt(self, stmt, env: Environment):
        if truthy((stmt.cond._ev or self._resolve_eval(stmt.cond))(self, stmt.cond, env)):
            self.exec_block(stmt.then_block, Environment(env))
        elif stmt.else_block is not None:
            self.exec_block(stmt.else_block, Environment(env))

    def _exec_LendStmt(self, stmt, env: Environment):
        """`lend v { ... }`: el bloque, y al salir se espera a sus tareas. Si se sale por un panic o una
        cancelación, primero se las cancela (como scar_lend_drop del nativo): nadie sigue leyendo v después."""
        tasks = []
        self.ctx.lends.append((tasks, stmt.serial, {}))
        try:
            try:
                self.exec_block(stmt.then_block, Environment(env))
            except (ReturnSignal, BreakSignal):
                self._lend_wait(tasks)
                raise
            self._lend_wait(tasks)
        except (ReturnSignal, BreakSignal):
            raise
        except BaseException:
            for h in tasks:
                h.cancel_event.set()
            for h in tasks:
                h.thread.join()
            raise
        finally:
            self.ctx.lends.pop()

    def _lend_wait(self, tasks):
        """Espera a todas; las que nadie juntó con join() y fallaron hacen fallar a quien las lanzó, como un join()."""
        pending = [h for h in tasks if not h._joined]
        for h in pending:
            self._wait_task(h)
        for h in pending:
            h._joined = True
        failed = [h for h in pending if h.panic is not None] + [h for h in pending if h.cancelled_before_complete]
        if failed:
            self._join_result(failed[0])

    def _exec_WhileStmt(self, stmt, env: Environment):
        while truthy((stmt.cond._ev or self._resolve_eval(stmt.cond))(self, stmt.cond, env)):
            # exec_block() revisa cancelación al entrar; no hace falta
            # duplicarlo acá (ver comentario en exec_block).
            try:
                self.exec_block(stmt.body, Environment(env))
            except BreakSignal:
                break

    def _exec_ForStmt(self, stmt, env: Environment):
        start = self.eval(stmt.start, env)
        end = self.eval(stmt.end, env)
        is_i64 = getattr(stmt, "var_type", "i32") == "i64"
        for i in range(start, end):
            inner_env = Environment(env)
            inner_env.define(stmt.var, I64(i) if is_i64 else i)
            try:
                self.exec_block(stmt.body, inner_env)
            except BreakSignal:
                break

    # ---- evaluación de expresiones ----
    def eval(self, expr, env: Environment):
        # La función de cada nodo se resuelve la primera vez y queda en el nodo
        # (Node._ev): el despacho por tipo y las marcas de ampliación no se
        # revisan en cada una de las millones de evaluaciones de un programa.
        f = expr._ev
        if f is None:
            f = self._resolve_eval(expr)
        return f(self, expr, env)

    def _resolve_eval(self, expr):
        """La función que evalúa `expr`: su manejador, envuelto en la ampliación
        de tipo que marcó el checker si hay una. Queda guardada en expr._ev."""
        handler = self._EVAL_DISPATCH.get(type(expr))
        if handler is None:
            raise ScarRuntimeError(tr(f"expression not supported: {type(expr).__name__}",
                f"expresión no soportada: {type(expr).__name__}"))
        if type(expr) is BinOp:
            handler = _resolved_binop(expr)
        if expr.promote_f64:
            # i32 donde se espera f64 (ver Node.promover_f64), igual
            # que la conversión implícita de C en el nativo.
            def f(interp, e, env):
                return float(handler(interp, e, env))
        elif expr.promote_i64:
            # i32 donde se espera i64 (ver Node.promover_i64).
            def f(interp, e, env):
                return I64(handler(interp, e, env))
        elif expr.promote_to is not None:
            # una ampliación sin pérdida (u8 -> i32, i64, u32, f32, f64; Node.promover_a)
            a = expr.promote_to
            if a == "f64":
                def f(interp, e, env):
                    return float(handler(interp, e, env))
            elif a == "f32":
                def f(interp, e, env):
                    return F32(float(handler(interp, e, env)))   # un u8 cabe exacto en un f32
            else:
                def f(interp, e, env):
                    return _as_int(a, handler(interp, e, env))
        else:
            f = handler
        expr._ev = f
        return f

    def _eval_NumLit(self, expr, env: Environment):
        if expr.lit_f32 is not None:
            return F32(expr.lit_f32)
        if expr.int_type in _INT_CLASS:
            return _as_int(expr.int_type, expr.value)
        return expr.value

    def _eval_StrLit(self, expr, env: Environment):
        return expr.value

    def _eval_BoolLit(self, expr, env: Environment):
        return expr.value

    def _eval_Ident(self, expr, env: Environment):
        # env.lookup(), sin su llamada: es la lectura de cada variable
        _missing = _MISSING
        name = expr.name
        e = env
        value = _missing
        while e is not None:
            value = e.vars.get(name, _missing)
            if value is not _missing:
                break
            e = e.parent
        if value is not _missing:
            return value
        # Una fn top-level referenciada por nombre, sin paréntesis, es
        # un valor función. El checker ya validó que el nombre existe y que
        # el tipo encaja; acá solo se materializa el valor.
        if expr.name in self.functions:
            return FnValue(expr.name)
        return env.get(expr.name)  # mismo error de siempre si no existe

    def _eval_UnaryOp(self, expr, env: Environment):
        if expr.lit_f32 is not None:
            return F32(expr.lit_f32)  # `-0.5` usado como f32: un literal
        if expr.folded_literal is not None:
            # `-N` con N literal es un literal negativo con su tipo.
            v = expr.folded_literal
            return _as_int(expr.int_type, v)
        v = (expr.expr._ev or self._resolve_eval(expr.expr))(self, expr.expr, env)
        if expr.op == "-":
            if _is_i32(v):
                kind = expr.int_type or _int_type(v)
                lo, hi = INT_RANGES[kind]
                if -v < lo or -v > hi:
                    raise ScarRuntimeError(tr(f"{kind} overflow: 0 - {v}",
                        f"desbordamiento de {kind}: 0 - {v}"))
                return _as_int(kind, -v)
            return F32(-v) if isinstance(v, F32) else -v
        if expr.op == "not":
            return not truthy(v)
        # Mismo comportamiento que la cadena de isinstance original: un
        # operador unario no reconocido no tiene otra rama que lo capture,
        # así que cae al mismo error genérico que antes.
        raise ScarRuntimeError(tr(f"expression not supported: {type(expr).__name__}",
            f"expresión no soportada: {type(expr).__name__}"))

    def _eval_BinOp(self, expr, env: Environment):
        if expr.op == "and":
            return truthy(self.eval(expr.left, env)) and truthy(self.eval(expr.right, env))
        if expr.op == "or":
            return truthy(self.eval(expr.left, env)) or truthy(self.eval(expr.right, env))
        l = self.eval(expr.left, env)
        r = self.eval(expr.right, env)
        return apply_binop(expr.op, l, r, expr.int_type)

    def _eval_ConstTable(self, expr, env: Environment):
        # una tabla constante, una sola vez: nadie la puede cambiar
        v = self.tables.get(expr.name)
        if v is None:
            v = ScarVec()
            v.items = [self.eval(e, env) for e in self.table_decls[expr.name].expr.elems]
            self.tables[expr.name] = v
        return v

    def _zero_of(self, name):
        """El valor con todos sus bits en cero de un número, un bool o un struct de esos."""
        if name in NUMERIC_TYPES or name == "bool":
            if name == "bool":
                return False
            return {"f32": F32, "f64": float}[name](0.0) if name in ("f32", "f64") else _as_int(name, 0)
        return StructInstance(name, {f: self._zero_of(t.name) for f, t in self.structs[name].fields})

    def _eval_ArrayLit(self, expr, env: Environment):
        # [a, b, c]: vec_new() + un push por elemento, en orden (los
        # elementos que hay que ampliar ya traen promover_f64/_i64).
        # (un Array<T, N> es la misma lista: el checker no deja que cambie de largo)
        v = ScarVec(len(expr.elems))
        if getattr(expr, "array_zero", False):      # array_new(): todo en cero
            elem, n = self.structs[expr.array_type.name].array
            v.items = [self._zero_of(elem.name) for _ in range(n)]
            return v
        for e in expr.elems:
            v.push(self.eval(e, env))
        return v

    def _eval_StructLit(self, expr, env: Environment):
        fields = {k: self.eval(v, env) for k, v in expr.fields.items()}
        decl = self.structs.get(expr.name)
        return StructInstance(expr.name, fields)

    def _eval_EnumNew(self, expr, env: Environment):
        args = [self.eval(a, env) for a in expr.args]
        cls = _PRELUDE_VALUE_CLASSES.get(expr.variant) if expr.enum in ("Option", "Result") else None
        if cls is not None:
            # una variante del preludio (Paso 7a): el mismo valor que armaba su
            # nodo viejo (SomeVal, NoneVal, Ok, Err son EnumValues con nombre)
            return cls(*args)
        return EnumValue(expr.enum, expr.variant, expr.index_pos, args)

    def _eval_EnumTag(self, expr, env: Environment):
        return self.eval(expr.value_ref, env).index_pos

    def _eval_EnumPayload(self, expr, env: Environment):
        payload = self.eval(expr.value_ref, env).payload_values[expr.j]
        if getattr(expr, "payload_copy", False):
            # el brazo nombra al valor del match: el dato es una copia propia
            # (enum_match._ligaduras), como en el binario
            return scar_copy_value(payload)
        return payload

    def _eval_FieldAccess(self, expr, env: Environment):
        obj = (expr.obj._ev or self._resolve_eval(expr.obj))(self, expr.obj, env)
        if isinstance(obj, StructInstance):
            return obj.fields[expr.field]
        raise ScarRuntimeError(tr(f"invalid field access: {expr.field}",
            f"acceso a campo inválido: {expr.field}"))

    def _eval_SliceExpr(self, expr, env: Environment):
        # v[a..b]: el checker solo lo deja como lado de suma/punto,
        # que solo leen: basta una lista con los mismos elementos. Mismo panic
        # que el nativo (scar_vec_chunk_*).
        obj = (expr.obj._ev or self._resolve_eval(expr.obj))(self, expr.obj, env)
        a = self.eval(expr.from_pos, env)
        b = self.eval(expr.to_pos, env)
        n = len(obj.items)
        if not (0 <= a <= b <= n):
            raise ScarRuntimeError(tr(f"slice out of range: [{a}..{b}] (length {n})",
                f"pedazo fuera de rango: [{a}..{b}] (longitud {n})"))
        # una vista: lo que una fn le escriba a un pedazo cambia el Vec original
        # (un pedazo de un pedazo apunta a la lista de más afuera)
        base, start_from = obj.items, 0
        if isinstance(base, _ListView):
            base, start_from = base.base, base.from_pos
        chunk = ScarVec()
        chunk.items = _ListView(base, start_from + a, b - a, a)
        return chunk

    def _eval_IndexExpr(self, expr, env: Environment):
        # El checker ya garantiza obj: str e índice: i32 en
        # programas que pasan type-check -- lo que queda para runtime es
        # justo lo que el checker NO puede saber en tiempo de compilación:
        # si el índice cae dentro del rango real de este str en particular.
        # Fuera de rango es panic (ver docstring de IndexExpr en parser.py:
        # misma familia que un acceso a campo inexistente, no un caso
        # "esperable" que el programa deba manejar con Option/Result).
        obj = (expr.obj._ev or self._resolve_eval(expr.obj))(self, expr.obj, env)
        idx = (expr.index._ev or self._resolve_eval(expr.index))(self, expr.index, env)
        if isinstance(obj, ScarVec):
            # v[i] de un Vec de números o bool (el checker no deja otro): el
            # elemento, que es un valor inmutable; panic fuera de rango, con el
            # mismo mensaje que set() y que el nativo
            if not (0 <= idx < len(obj.items)):
                raise ScarRuntimeError(
                    tr(f"index out of range: {idx} (length {len(obj.items)})",
                        f"índice fuera de rango: {idx} (longitud {len(obj.items)})")
                )
            return obj.items[idx]
        if isinstance(obj, ScarGpuVec):
            self._local_names.launch.touch(obj, idx, False)
            return obj.items[idx]
        if not isinstance(obj, str):
            raise ScarRuntimeError(tr(f"invalid indexing: expected str, got {type(obj).__name__}",
                f"indexado inválido: se esperaba str, se dio {type(obj).__name__}"))
        if idx < 0 or idx >= len(obj):
            raise ScarRuntimeError(
                tr(f"index out of range: {idx} (length {len(obj)})",
                    f"índice fuera de rango: {idx} (longitud {len(obj)})")
            )
        return obj[idx]

    def _eval_SpawnExpr(self, expr, env: Environment):
        call = expr.call
        if not isinstance(call, Call) or not isinstance(call.callee, Ident):
            raise ScarRuntimeError(tr("spawn requires a call to a task function",
                "spawn requiere una llamada a función tipo task"))
        arg_values = [self.eval(a, env) for a in call.args]
        for j in sorted(expr.pieces):
            self._lend_piece(expr.pieces[j], arg_values[j])
        handle = self.spawn_task(call.callee.name, arg_values)
        if expr.in_lend:
            self.ctx.lends[-1][0].append(handle)
        return handle

    def _lend_piece(self, serial, piece):
        """Un pedazo de `lend mut` (como scar_lend_piece del nativo): no se cruza con otro ya dado en ese lend. Se
        compara por la lista de verdad, así que el mismo Vec con dos nombres también se nota."""
        if not piece.items.length:
            return   # uno vacío no se cruza con nada
        base, lo, start = piece.items.base, piece.items.from_pos, piece.items.from_pos - piece.items.written
        hi = lo + piece.items.length
        given = next(g for _, s, g in reversed(self.ctx.lends) if s == serial).setdefault(id(base), [])
        k = bisect.bisect_right(given, (lo, hi, lo - start))
        # el último que empieza antes (o en el mismo lugar), o el primero que empieza después
        other = given[k - 1] if k > 0 and given[k - 1][1] > lo else given[k] if k < len(given) and given[k][0] < hi else None
        if other is not None:
            a, b = other[2], other[2] + other[1] - other[0]
            raise ScarRuntimeError(tr(f"'lend mut': two tasks would write the same place: [{a}..{b}] and [{lo - start}..{hi - start}] overlap",
                                      f"'lend mut': dos tareas escribirían en el mismo lugar: [{a}..{b}] y [{lo - start}..{hi - start}] se cruzan"))
        given.insert(k, (lo, hi, lo - start))

    def _eval_PrintExpr(self, expr, env: Environment):
        # Cada argumento se pasa a texto apenas se evalúa (lo encontró
        # el fuzzer): en `print(w, f(w))` con f que se queda con el Vec w y le
        # agrega cosas, el intérprete mostraba w DESPUÉS de f (es la misma lista
        # de Python). El valor de w es el del momento en que se lee, que es lo
        # que imprime el nativo (punto 8).
        texts = [scar_str(self.eval(a, env)) for a in expr.args]
        if expr.to_stderr:
            # eprint(...) (and the error of a main -> Result): what was printed
            # before comes out first, and the line goes in a single write, so two
            # tasks do not mix their lines (like printf/fprintf in the binary).
            with self._log_lock:
                sys.stdout.flush()
                sys.stderr.write(" ".join(texts) + "\n")
                sys.stderr.flush()
            return None
        self.log(" ".join(texts))
        return None

    def _eval_Call(self, expr, env: Environment):
        if isinstance(expr.callee, Ident):
            fname = expr.callee.name
            arg_values = [self.eval(a, env) for a in expr.args]
            if fname not in _SPECIAL_CALLS and not expr.math_f32:
                # lo de siempre al final de esta función, sin comparar el nombre
                # con cada uno de los especiales de abajo
                return self._call_by_name(fname, arg_values, env, expr)
            if fname == "sleep":
                self._interruptible_sleep(arg_values[0])
                return None
            if fname == "panic":
                # El mismo camino que un panic de runtime (división
                # por cero, índice fuera de rango): termina la tarea y sigue
                # en cascada.
                raise ScarRuntimeError(arg_values[0])
            if fname == "read_pipe":
                return self._interruptible_read_pipe(arg_values[0])
            if fname == "inject_chan":
                return self._inject_chan(arg_values[0], arg_values[1], expr.chan_ty)
            if fname == "accept_chan":
                # No debería poder llegar acá sin pasar por el camino
                # especial de _exec_LetStmt (ver ahí) -- type_checker.py
                # rechaza en compilación cualquier otro sitio donde
                # aparezca 'accept_chan()' (ver el 'accept_chan() solo
                # puede usarse como...' en type_checker.py). Si esto se
                # dispara, es un programa que compiló limpio pero rompió
                # esa invariante -- mejor un error claro que adivinar un T.
                raise ScarRuntimeError(
                    tr("accept_chan() can only be evaluated as the expression "
                    "of an annotated 'let' (a checker bug if this shows up)",
                        "accept_chan() solo puede evaluarse como la expresión "
                    "de un 'let' anotado (bug del checker si esto se ve)")
                )
            if fname == "rand":
                return self.ctx.rand.next()
            if fname == "seed":
                self.ctx.rand.init(arg_values[0])
                return None
            if fname == "arg":
                return self._builtin_arg(arg_values[0])
            if expr.math_f32:
                return F32(MATH_F32_FNS[fname](*map(float, arg_values)))
            if fname in ("abs", "min", "max"):
                return _abs_min_max(fname, arg_values, expr.int_type)
            if fname in ("wrapping_add", "wrapping_sub", "wrapping_mul"):
                return _wrapping(fname, arg_values[0], arg_values[1], expr.int_type)
            return self._call_by_name(fname, arg_values, env, expr)
        raise ScarRuntimeError(tr(f"invalid call to {expr.callee}",
            f"llamada inválida a {expr.callee}"))

    def _call_by_name(self, fname, arg_values, env, expr):
        """Un builtin común, una extern fn, un valor fn o una fn del programa."""
        if fname in BUILTINS:
            return BUILTINS[fname](*arg_values)
        if fname in self.extern_functions:
            return self.extern_functions[fname](*arg_values)
        # Llamada a través de una variable/parámetro que guarda un
        # valor función ('return f(x)' con 'f: fn(i32) -> i32'). Se
        # consulta antes que self.functions para respetar el shadowing
        # (un parámetro 'f' tapa a una fn top-level 'f', igual que en
        # el checker y en el C generado).
        local = env.lookup(fname, _MISSING)
        if isinstance(local, FnValue):
            return self.call_function(local.name, arg_values)
        if fname in self.functions:
            return self.call_function(fname, arg_values)
        raise ScarRuntimeError(tr(f"invalid call to {expr.callee}",
            f"llamada inválida a {expr.callee}"))

    def _args_nnue(self, expr, env):
        """Los argumentos de acumular_desde y punto_crelu2, en orden (como el C):
        los Vec como (lista, desde, largo), los números como int."""
        return [self._live_side(x, env) if vec_arg_is_read(expr.method, j) else int(self.eval(x, env))
                for j, x in enumerate(expr.args)]

    def _live_side(self, expr, env):
        """(lista, desde, largo) de un Vec o de un pedazo v[a..b], sin copiar:
        acumular escribe y lee en la lista misma, en el mismo orden que el C
        (un pedazo que se pisa con otro del mismo Vec da lo mismo)."""
        if isinstance(expr, SliceExpr):
            v = (expr.obj._ev or self._resolve_eval(expr.obj))(self, expr.obj, env)
            a = self.eval(expr.from_pos, env)
            b = self.eval(expr.to_pos, env)
            n = len(v.items)
            if not (0 <= a <= b <= n):
                raise ScarRuntimeError(tr(f"slice out of range: [{a}..{b}] (length {n})",
                    f"pedazo fuera de rango: [{a}..{b}] (longitud {n})"))
            if isinstance(v.items, _ListView):
                return v.items.base, v.items.from_pos + a, b - a
            return v.items, a, b - a
        v = self.eval(expr, env)
        if isinstance(v.items, _ListView):
            return v.items.base, v.items.from_pos, len(v.items)
        return v.items, 0, len(v.items)

    def _gpu_launch(self, g, expr, env):
        """g.launch(f, n, args...): f para i = 0..n-1, en orden, con la revisión de choques: el resultado
        no puede depender del orden, porque en la tarjeta van todas a la vez."""
        name = expr.args[0].name
        n = int(self.eval(expr.args[1], env))
        args = [scar_copy_value(self.eval(a, env)) for a in expr.args[2:]]
        if n < 0:
            raise ScarRuntimeError(tr(f"gpu.launch: how many times cannot be negative ({n})",
                                      f"gpu.launch: cuántas veces no puede ser negativo ({n})"))
        if not g.can_work("launch", [a for a in args if isinstance(a, ScarGpuVec)]):
            return None
        if self.gpu_writes is None:
            self.gpu_writes = gpu_fn.written_params(self.functions)
        watched = [args[k - 1] for k in self.gpu_writes[name] if k > 0]
        launch = self._local_names.launch = _Launch(watched)
        try:
            for i in range(n):
                launch.i = i
                self.call_function(name, [i] + [a if isinstance(a, ScarGpuVec) else scar_copy_value(a) for a in args])
        except ScarRuntimeError as e:
            line = getattr(e.stmt, "line", None)
            file = getattr(e.stmt, "source_file", None)
            where = (f"{os.path.basename(file)}, " if file else "") + tr(f"line {line}", f"línea {line}")
            raise ScarRuntimeError(f"{e} (gpu fn {name}, {where}, i = {launch.i})") from None
        finally:
            self._local_names.launch = None
        return None

    def _eval_gpu(self, expr, env):
        """g.metodo(...) de una Gpu (el checker marca la llamada con gpu_call). Los chequeos, su
        orden y sus mensajes son los de native/runtime/gpu.c."""
        g = self.eval(expr.obj, env)
        m = expr.method
        if m == "device_name":
            return tr("CPU (the interpreter)", "CPU (el intérprete)") if g.is_open() else tr("closed", "cerrada")
        if m == "on_gpu":
            return False
        if m == "close":
            g.close()
            return None
        if m == "launch":
            return self._gpu_launch(g, expr, env)
        if m == "wait":
            err = g.begin(m)
            return Ok(0) if err is None else err
        if m == "zeros":
            n = int(self.eval(expr.args[0], env))
            if n < 0:
                raise ScarRuntimeError(tr(f"gpu.zeros: the length cannot be negative ({n})",
                                          f"gpu.zeros: el largo no puede ser negativo ({n})"))
            err = g.begin(m, new=n)
            return Ok(ScarGpuVec([_gpu_zero(expr.gpu_elem)] * n, g)) if err is None else err
        if m == "upload":
            xs, xa, xn = self._live_side(expr.args[0], env)
            err = g.begin(m, new=xn)
            return Ok(ScarGpuVec(list(xs[xa:xa + xn]), g)) if err is None else err
        if m in ("upload_into", "download_into"):
            gv = self.eval(expr.args[0], env)
            xs, xa, xn = self._live_side(expr.args[1], env)
            if xn != len(gv.items):
                raise ScarRuntimeError(tr(f"gpu.{m}: the lengths are different (GpuVec {len(gv.items)}, Vec {xn})",
                                          f"gpu.{m}: los largos son distintos (GpuVec {len(gv.items)}, Vec {xn})"))
            err = g.begin(m)
            if err is not None:
                return err
            g.own(gv, m)
            if m == "upload_into":
                gv.items[:] = xs[xa:xa + xn]
            else:
                xs[xa:xa + xn] = gv.items
            return Ok(xn)
        if m == "download":
            gv = self.eval(expr.args[0], env)
            err = g.begin(m)
            if err is not None:
                return err
            g.own(gv, m)
            out = ScarVec()
            out.items = list(gv.items)
            return Ok(out)
        if m == "accumulate_product":
            c, a, b = (self.eval(x, env) for x in expr.args[:3])
            mm, k, n = (int(self.eval(x, env)) for x in expr.args[3:6])
            spans = [(x.items, 0, len(x.items)) for x in (c, a, b)]
            _accumulate_product_check(*spans, mm, k, n)
            if g.can_work(m, (c, a, b)):
                _accumulate_product(*spans, mm, k, n, "f32")
            return None
        if m == "accumulate_product_strided":
            c, a, b = (self.eval(x, env) for x in expr.args[:3])
            ps, pa, pn = self._live_side(expr.args[3], env)
            p = [int(x) for x in ps[pa:pa + pn]]
            _gpu_strided_check(p, len(c.items), len(a.items), len(b.items), a is c, b is c)
            if g.can_work(m, (c, a, b)):
                _gpu_strided(c.items, a.items, b.items, p)
            return None
        raise ScarRuntimeError(tr(f"Gpu has no method '.{m}()'", f"Gpu no tiene método '.{m}()'"))

    def _eval_MethodCall(self, expr, env: Environment):
        if getattr(expr, "gpu_call", False):
            return self._eval_gpu(expr, env)
        if expr.method == "accumulate" and getattr(expr, "reduction_type", None) in NUMERIC_TYPES:
            # a.accumulate(b, k): a[i] = a[i] + k * b[i]; en f32, cada
            # producto y cada suma redondeados a 32 bits, como el nativo
            xs, xa, xn = self._live_side(expr.obj, env)
            ys, already, yn = self._live_side(expr.args[0], env)
            k = self.eval(expr.args[1], env)
            if xn != yn:
                raise ScarRuntimeError(tr(f"accumulate: the Vecs have different lengths ({xn} and {yn})",
                    f"accumulate: los Vec tienen largos distintos ({xn} y {yn})"))
            _accumulate(xs, xa, ys, already, xn, k, expr.reduction_type)
            return None
        if expr.method == "accumulate_product" and getattr(expr, "reduction_type", None) in ("f32", "f64"):
            # c.accumulate_product(a, b, m, k, n): los Vec como (lista, desde, largo),
            # en orden, como el C; mismos chequeos y mensajes
            c = self._live_side(expr.obj, env)
            a = self._live_side(expr.args[0], env)
            b = self._live_side(expr.args[1], env)
            m, k, n = (int(self.eval(x, env)) for x in expr.args[2:5])
            _accumulate_product(c, a, b, m, k, n, expr.reduction_type)
            return None
        if expr.method == "copy_from" and getattr(expr, "reduction_type", None) in NUMERIC_TYPES:
            # a.copy_from(b): a[i] = b[i]; b se copia aparte primero, así dos
            # pedazos del mismo Vec que se pisan dan lo mismo que el memmove del C
            xs, xa, xn = self._live_side(expr.obj, env)
            ys, already, yn = self._live_side(expr.args[0], env)
            if xn != yn:
                raise ScarRuntimeError(tr(f"copy_from: the Vecs have different lengths ({xn} and {yn})",
                    f"copy_from: los Vec tienen largos distintos ({xn} y {yn})"))
            xs[xa:xa + xn] = ys[already:already + yn]
            return None
        if expr.method == "accumulate_from" and getattr(expr, "reduction_type", None) in CRELU_RESULT:
            # d.accumulate_from(o, w1, s1, w2, s2, w3, s3): en orden, como el bucle
            # de C (si algún Vec se pisa con d, da lo mismo)
            d = self._live_side(expr.obj, env)
            o, w1, k1, w2, k2, w3, k3 = self._args_nnue(expr, env)
            long = [d[2], o[2], w1[2], w2[2], w3[2]]
            if len(set(long)) != 1:
                raise ScarRuntimeError(tr("accumulate_from: the Vecs have different lengths (",
                    "accumulate_from: los Vec tienen largos distintos (")
                                       + ", ".join(str(x) for x in long[:-1]) + tr(f" and {long[-1]})",
                                           f" y {long[-1]})"))
            kind = expr.reduction_type
            lo, hi = _INT_LIMITS[kind]
            ds, da, n = d
            for i in range(n):
                r = o[0][o[1] + i] + k1 * w1[0][w1[1] + i] + k2 * w2[0][w2[1] + i] + k3 * w3[0][w3[1] + i]
                if not (lo <= r <= hi):
                    raise ScarRuntimeError(tr(f"accumulate_from: the result does not fit in {kind} (position {i})",
                        f"accumulate_from: el resultado no cabe en {kind} (posición {i})"))
                ds[da + i] = _as_int(kind, r)
            return None
        if expr.method == "dot_crelu2" and getattr(expr, "reduction_type", None) in CRELU_RESULT:
            a = self._live_side(expr.obj, env)
            wa, b, wb, cap = self._args_nnue(expr, env)
            return _dot_crelu2(a, wa, b, wb, cap, expr.reduction_type)
        if expr.method == "prefetch" and getattr(expr, "reduction_type", None) is not None:
            # en el intérprete no hay caché que preparar (el rango de un pedazo ya
            # se revisó al tomarlo)
            self._live_side(expr.obj, env)
            return None
        if expr.method == "dot_crelu" and getattr(expr, "reduction_type", None) in CRELU_RESULT:
            xs, xa, xn = self._live_side(expr.obj, env)
            ys, already, yn = self._live_side(expr.args[0], env)
            cap = int(self.eval(expr.args[1], env))
            return _dot_crelu(xs, xa, xn, ys, already, yn, cap, expr.reduction_type)
        if expr.method == "fill" and getattr(expr, "fill_type", None) is not None:
            # v.fill(x): cada elemento (de la lista o del pedazo) queda en x
            #. El Vec se mira antes de calcular x, como el C
            xs, xa, xn = self._live_side(expr.obj, env)
            x = self.eval(expr.args[0], env)
            for i in range(xa, xa + xn):
                xs[i] = x
            return None
        obj = (expr.obj._ev or self._resolve_eval(expr.obj))(self, expr.obj, env)
        arg_values = [self.eval(a, env) for a in expr.args]
        if expr.method in ("sum", "dot") and isinstance(obj, ScarVec):
            # el tipo del elemento lo anotó el checker (el cero de un Vec vacío)
            return _reduction(expr.method, obj, arg_values[0] if arg_values else None,
                              getattr(expr, "reduction_type", None))
        return self.call_method(obj, expr.method, arg_values)

    # Tablas de despacho por tipo de nodo AST, construidas una sola vez a
    # nivel de clase (no de instancia) apenas termina de definirse la clase
    # más abajo -- ver el bloque _STMT_DISPATCH/_EVAL_DISPATCH después de
    # `class Interpreter`. Un dict por tipo de nodo en vez de una cadena de
    # `isinstance`: el costo de despacho es O(1) por nodo evaluado, no
    # O(posición en la cadena) (con cProfile, la cadena de isinstance se
    # llevaba buena parte del tiempo de eval()).

    def _interruptible_sleep(self, seconds, step=0.02):
        end = time.time() + seconds
        while time.time() < end:
            _PROGRESS[0] += 1  # dormir es avanzar: termina solo
            self.cancel_check()
            remaining = max(0, end - time.time())
            # Mismo jitter que ScarChan.recv (ver ese comentario): con 1000
            # sensores durmiendo con el mismo step, sin jitter se despiertan
            # todos casi en el mismo tick y contienden el GIL en manada.
            jittered_step = step * random.uniform(0.7, 1.3)
            time.sleep(min(jittered_step, remaining))

    def _interruptible_read_pipe(self, fd, timeout=None, step=0.02):
        """Lee de un file descriptor (pipe) de forma bloqueante-pero-cancelable.

        Igual que sleep, necesita el contexto de la tarea actual (self.ctx) para
        poder revisar cancelación en pasos cortos en vez de bloquearse ciego en un
        read() real del sistema operativo — por eso es un builtin especial acá y
        no una entrada de BUILTINS (esas no tienen acceso al intérprete).

        Devuelve Ok(str) con lo leído, o Err("EOF") si el otro extremo cerró el
        pipe sin escribir nada. Si nadie escribe y nadie cancela, dispara
        ScarIOTimeout (ver su docstring: a propósito NO es un ScarPanic, y a
        propósito el timeout es menor que el de join()).
        """
        if not _program_fd(fd):
            # Un fd que el programa no heredó ni abrió puede estar ocupado por
            # el propio intérprete (libffi, un .pyc): leerlo sería leer algo
            # ajeno. Para el programa ese fd no existe, como en el nativo.
            raise ScarRuntimeError(
                tr(f"read_pipe: fd={fd} is not open (it was not inherited at "
                f"startup and does not come from pipe_new())",
                    f"read_pipe: el fd={fd} no está abierto (no se heredó al "
                f"arrancar ni viene de pipe_new())")
            )
        wait = timeout if timeout is not None else _read_io_timeout_env()
        end = time.time() + wait
        while True:
            self.cancel_check()
            remaining = end - time.time()
            if remaining <= 0:
                raise ScarIOTimeout(
                    tr(f"read_pipe: I/O timeout ({wait}s) without data on fd={fd}",
                        f"read_pipe: timeout de I/O ({wait}s) sin datos en fd={fd}")
                )
            ready, _, _ = select.select([fd], [], [], min(step, remaining))
            if ready:
                data = os.read(fd, 4096)
                if not data:
                    return Err("EOF")
                return Ok(data.decode("utf-8", errors="replace"))

    def _interruptible_socket_read(self, sock, timeout=None, step=0.02):
        """Lee de un socket TCP de forma bloqueante-pero-cancelable. Mismo
        mecanismo exacto que _interruptible_read_pipe (select() en pasos
        cortos revisando cancel_check() entre medio), adaptado a un socket
        en vez de un fd de pipe: usa sock.fileno() para select() y
        sock.recv() en vez de os.read() (equivalentes sobre un fd real de
        Linux, pero recv() es la API correcta para un socket)."""
        wait = timeout if timeout is not None else _read_io_timeout_env()
        end = time.time() + wait
        while True:
            self.cancel_check()
            remaining = end - time.time()
            if remaining <= 0:
                raise ScarIOTimeout(
                    tr(f"socket.read: I/O timeout ({wait}s) without data",
                        f"socket.read: timeout de I/O ({wait}s) sin datos")
                )
            ready, _, _ = select.select([sock.fileno()], [], [], min(step, remaining))
            if ready:
                try:
                    data = sock.recv(4096)
                except OSError as e:
                    return Err(tr(f"read error: {e.strerror or str(e)}",
                        f"error de lectura: {e.strerror or str(e)}"))
                if not data:
                    return Err("EOF")
                return Ok(data.decode("utf-8", errors="replace"))

    def _interruptible_socket_read_bytes(self, sock, n, step=0.02, method_name="read_bytes"):
        """EXACTAMENTE n bytes crudos (0..255) en un
        Vec<i32> -- lo que necesita un protocolo binario (un registro SeedLink
        mide 520). Err("EOF") si la otra punta cierra antes; Err("timeout") si
        pasa el timeout de I/O sin ningún byte nuevo (a diferencia de .read(),
        que hace panic: un programa que corre 24/7 tiene que poder
        reconectarse). Mismo contrato que scar_socket_read_bytes."""
        if n < 0:
            raise ScarRuntimeError(f"{method_name}: cantidad negativa ({n})")
        wait = _read_io_timeout_env()
        out = bytearray()
        end = time.time() + wait
        while len(out) < n:
            self.cancel_check()
            remaining = end - time.time()
            if remaining <= 0:
                return Err("timeout")
            ready, _, _ = select.select([sock.fileno()], [], [], min(step, remaining))
            if ready:
                try:
                    data = sock.recv(n - len(out))
                except OSError as e:
                    return Err(tr(f"read error: {e.strerror or str(e)}",
                        f"error de lectura: {e.strerror or str(e)}"))
                if not data:
                    return Err("EOF")
                out += data
                end = time.time() + wait  # el timeout cuenta desde el último byte
        return Ok(_bytes_to_vec(out, method_name))

    def _interruptible_accept(self, listener_sock, timeout=None, step=0.02):
        """Espera una conexión entrante de forma bloqueante-pero-cancelable.
        Mismo mecanismo que _interruptible_socket_read/_interruptible_read_pipe,
        aplicado a accept() en vez de a una lectura."""
        wait = timeout if timeout is not None else _read_io_timeout_env()
        end = time.time() + wait
        while True:
            self.cancel_check()
            remaining = end - time.time()
            if remaining <= 0:
                raise ScarIOTimeout(
                    tr(f"listener.accept: I/O timeout ({wait}s) without an incoming connection",
                        f"listener.accept: timeout de I/O ({wait}s) sin conexión entrante")
                )
            ready, _, _ = select.select([listener_sock.fileno()], [], [], min(step, remaining))
            if ready:
                try:
                    conn, _addr = listener_sock.accept()
                except OSError as e:
                    return Err(tr(f"accept error: {e.strerror or str(e)}",
                        f"error de accept: {e.strerror or str(e)}"))
                return Ok(ScarSocket(conn))

    def call_method(self, obj, method, args):
        if isinstance(obj, ScarGpuVec) and method == "set":      # v[i] = x en una gpu fn
            self._local_names.launch.touch(obj, args[0], True)
            obj.items[args[0]] = args[1]
            return None
        # Vec, str y Map primero: son casi todas las llamadas a métodos. Ningún
        # tipo de estos hereda de otro, así que el orden no cambia qué rama toma
        # cada objeto: solo cuántos isinstance hace antes de llegar.
        if isinstance(obj, ScarVec):
            if method == "push":
                obj.push(args[0])
                return None
            if method == "get":
                return obj.get(args[0])
            if method == "pop":
                return obj.pop()
            if method == "set":
                obj.set(args[0], args[1])
                return None
            if method == "replace":
                return obj.replace(args[0], args[1])
            if method == "len":
                return len(obj)
        if isinstance(obj, str):
            if method == "len":
                return len(obj)
            if method == "contains":
                return args[0] in obj
            if method == "starts_with":
                return obj.startswith(args[0])
            if method == "ends_with":
                return obj.endswith(args[0])
        if isinstance(obj, ScarMap):
            if method == "set":
                obj.set(args[0], args[1])
                return None
            if method == "get":
                return obj.get(args[0])
            if method == "remove":
                return obj.remove(args[0])
            if method == "len":
                return len(obj)
        if isinstance(obj, TaskHandle):
            if method == "join":
                return self.join_task(obj)
        if isinstance(obj, ScarChan):
            if method == "send":
                obj.send(args[0], self.ctx.cancel_event)
                return None
            if method == "recv":
                return obj.recv(self.ctx.cancel_event)
            if method == "try_recv":
                return obj.try_recv()
            if method == "close":
                obj.close()
                return None
            if method == "sender":
                return obj.sender()
            if method == "receiver":
                return obj.receiver()
        if isinstance(obj, ScarGpuVec):
            if method == "len":
                return len(obj.items)
        if isinstance(obj, ScarShared):
            if method == "get":
                return obj.get(args[0])
            if method == "set":
                obj.set(args[0], args[1])
                return None
            if method == "prefetch":
                # en el intérprete no hay caché que preparar: solo el chequeo de rango
                obj._check_value(args[0])
                return None
            if method == "set_pair":
                obj.set_pair(args[0], args[1], args[2])
                return None
            if method == "find_pair":
                return obj.find_pair(args[0], args[1])
            if method == "len":
                return len(obj.payload_values)
            if method == "clone":
                return obj   # la misma tabla: otra referencia, nada se copia
        if isinstance(obj, ScarPipe):
            if method == "read_fd":
                return obj.read_fd
            if method == "write_fd":
                return obj.write_fd
        if isinstance(obj, ScarFile):
            if method == "read_all":
                return obj.read_all()
            if method in ("read_bytes", "read_u8"):
                return obj.read_bytes(args[0], method)
            if method == "write":
                return obj.write(args[0])
            if method == "write_bytes":
                return obj.write_bytes(args[0])
            if method == "read_f32":
                return obj.read_f32(args[0])
            if method == "write_f32":
                return obj.write_f32(args[0])
            if method == "close":
                obj.close()
                return None
        if isinstance(obj, ScarSocket):
            if method == "read":
                if obj.is_closed:
                    return Err("socket cerrado")
                return self._interruptible_socket_read(obj.sock)
            if method in ("read_bytes", "read_u8"):
                if args[0] < 0:
                    raise ScarRuntimeError(f"{method}: cantidad negativa ({args[0]})")
                if obj.is_closed:
                    return Err("socket cerrado")
                return self._interruptible_socket_read_bytes(obj.sock, args[0], method_name=method)
            if method == "write":
                return obj.write(args[0])
            if method == "write_bytes":
                return obj.write_bytes(args[0])
            if method == "close":
                obj.close()
                return None
        if isinstance(obj, ScarListener):
            if method == "accept":
                if obj.is_closed:
                    return Err("listener cerrado")
                return self._interruptible_accept(obj.sock)
            if method == "close":
                obj.close()
                return None
            if method == "port":
                return -1 if obj.is_closed else obj.sock.getsockname()[1]
        raise ScarRuntimeError(tr(f"method not supported: .{method}() on {type(obj).__name__}",
            f"método no soportado: .{method}() sobre {type(obj).__name__}"))


# Tablas de despacho por tipo de nodo AST (ver comentario en Interpreter.eval).
# Se construyen acá, una sola vez a nivel de módulo, mapeando cada clase de
# nodo del AST a su método _exec_<Tipo>/_eval_<Tipo> correspondiente.
Interpreter._STMT_DISPATCH = {
    LetStmt: Interpreter._exec_LetStmt,
    ReturnStmt: Interpreter._exec_ReturnStmt,
    BreakStmt: Interpreter._exec_BreakStmt,
    ExprStmt: Interpreter._exec_ExprStmt,
    AssignStmt: Interpreter._exec_AssignStmt,
    IfStmt: Interpreter._exec_IfStmt,
    LendStmt: Interpreter._exec_LendStmt,
    WhileStmt: Interpreter._exec_WhileStmt,
    ForStmt: Interpreter._exec_ForStmt,
}

Interpreter._EVAL_DISPATCH = {
    NumLit: Interpreter._eval_NumLit,
    StrLit: Interpreter._eval_StrLit,
    BoolLit: Interpreter._eval_BoolLit,
    Ident: Interpreter._eval_Ident,
    ConstTable: Interpreter._eval_ConstTable,
    UnaryOp: Interpreter._eval_UnaryOp,
    BinOp: Interpreter._eval_BinOp,
    StructLit: Interpreter._eval_StructLit,
    ArrayLit: Interpreter._eval_ArrayLit,
    FieldAccess: Interpreter._eval_FieldAccess,
    EnumNew: Interpreter._eval_EnumNew,
    NoValue: lambda self, expr, env: None,     # nunca se lee (parser.NoValue)
    EnumTag: Interpreter._eval_EnumTag,
    EnumPayload: Interpreter._eval_EnumPayload,
    IndexExpr: Interpreter._eval_IndexExpr,
    SliceExpr: Interpreter._eval_SliceExpr,
    SpawnExpr: Interpreter._eval_SpawnExpr,
    PrintExpr: Interpreter._eval_PrintExpr,
    Call: Interpreter._eval_Call,
    MethodCall: Interpreter._eval_MethodCall,
}


# ---------------- utilidades ----------------

def truthy(v):
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    return bool(v)


I32_MIN = -(2 ** 31)
I32_MAX = 2 ** 31 - 1
I64_MIN = -(2 ** 63)
I64_MAX = 2 ** 63 - 1


class I64(int):
    """Un entero de SCAR de tipo i64. Es un int de Python (se imprime,
    se compara y sirve de clave igual), pero lleva su tipo: una cuenta en la
    que entra un I64 desborda con el rango de i64 y da otro I64. Un int pelado
    es un i32."""
    __slots__ = ()


_ffi_worker_mod._VEC_CONV["vec_i64"] = I64  # un i64 que vuelve de C
_ffi_worker_mod._VAL_CONV["i64"] = I64


class U8(int):
    """Un entero de SCAR de tipo u8 (0 a 255, tarea 3.3). Como I64: un int de
    Python que lleva su tipo, así una cuenta en la que entra desborda con el
    rango de u8 y da otro U8."""
    __slots__ = ()


class U32(int):
    """Un entero de SCAR de tipo u32 (0 a 4.294.967.295, tarea 3.4), como U8."""
    __slots__ = ()


# La clase de cada tipo entero en el intérprete (un int pelado es un i32)
class U64(int):
    """Un entero de SCAR de tipo u64 (0 a 18.446.744.073.709.551.615, tarea
    3.5), como U8 y U32."""
    __slots__ = ()


class I16(int):
    """Un entero de SCAR de tipo i16 (-32.768 a 32.767, tarea 3.6), como I64."""
    __slots__ = ()


class I8(int):
    """Un entero de SCAR de tipo i8 (-128 a 127), como I16."""
    __slots__ = ()


_INT_CLASS = {"i64": I64, "u8": U8, "u32": U32, "u64": U64, "i16": I16, "i8": I8}
_CLASS_TYPE = {c: t for t, c in _INT_CLASS.items()}
for _t, _c in _INT_CLASS.items():
    _ffi_worker_mod._VEC_CONV[f"vec_{_t}"] = _c   # un entero que vuelve de C
    _ffi_worker_mod._VAL_CONV[_t] = _c


def _as_int(kind, v):
    """El int `v` con la clase del tipo entero `kind` (sin revisar el rango)."""
    return _INT_CLASS.get(kind, int)(v)


class F32(float):
    """Un decimal de SCAR de tipo f32. Es un float de Python que vale
    exactamente un f32 (ver types_.redondear_f32), y lleva su tipo: una cuenta
    entre dos F32 se redondea a 32 bits y da otro F32. Se imprime con las
    cifras de un f32 (`0.1`, no `0.10000000149011612`). Un float pelado es un
    f64."""
    __slots__ = ()

    def __repr__(self):
        return fmt_f32(self)

    __str__ = __repr__


_ffi_worker_mod._VEC_CONV["vec_f32"] = F32  # un f32 que vuelve de C
_ffi_worker_mod._VAL_CONV["f32"] = F32

def _int_to_f32(n):
    """to_f32 de un entero: el f32 más cercano, redondeando UNA vez (pasar por
    f64 redondearía dos veces un i64 de más de 53 bits), como `(float)n` en C."""
    a = abs(n)
    extra = a.bit_length() - 24
    if extra > 0:
        q, rest, half = a >> extra, a & ((1 << extra) - 1), 1 << (extra - 1)
        if rest > half or (rest == half and q & 1):
            q += 1
        a = q << extra
    return F32(-float(a) if n < 0 else float(a))


def _f32_bits(x):
    """bits_f32(x): los 32 bits del f32 x, como U32. Un nan se arma a mano: un
    float de Python es un double, y pasar por struct 'f' convierte de double a
    float, lo que vuelve silencioso un nan de señal (C solo copia los bytes)."""
    x = float(x)
    if x != x:
        d = struct.unpack("<Q", struct.pack("<d", x))[0]
        return U32(((d >> 63) << 31) | 0x7F800000 | ((d >> 29) & 0x7FFFFF))
    return U32(struct.unpack("<I", struct.pack("<f", x))[0])


def _f32_from_bits(u):
    """f32_from_bits(u): el f32 de esos 32 bits. Un nan queda como el double con
    la misma marca de señal y la misma carga (corrida 29 bits), que _bits_f32
    devuelve tal cual: el viaje de ida y vuelta conserva los 32 bits."""
    u = int(u) & 0xFFFFFFFF
    if (u & 0x7F800000) == 0x7F800000 and (u & 0x7FFFFF):
        d = ((u >> 31) << 63) | (0x7FF << 52) | ((u & 0x7FFFFF) << 29)
        return F32(struct.unpack("<d", struct.pack("<Q", d))[0])
    return F32(struct.unpack("<f", struct.pack("<I", u))[0])


def _builtin_to_f32(x):
    if isinstance(x, int):
        return _int_to_f32(x)
    return F32(round_f32(float(x)))


_INT_LIMITS = INT_RANGES


def _accumulate(xs, xa, ys, already, n, k, kind):
    """a.accumulate(b, k) sobre las listas mismas: xs[xa + i] =
    xs[xa + i] + k * ys[ya + i], en orden; en f32, cada producto y cada suma
    redondeados a 32 bits, como scar_vec_accumulate_* del nativo. Con enteros la
    cuenta de cada elemento es exacta, y el primero que no cabe en el tipo es un
    panic (los anteriores ya quedaron escritos, igual que en el nativo)."""
    if kind in INTEGER_TYPES:
        lo, hi = _INT_LIMITS[kind]
        k = int(k)
        for i in range(n):
            r = int(xs[xa + i]) + k * int(ys[already + i])
            if not (lo <= r <= hi):
                raise ScarRuntimeError(tr(f"accumulate: the result does not fit in {kind} (position {i})",
                    f"accumulate: el resultado no cabe en {kind} (posición {i})"))
            xs[xa + i] = _as_int(kind, r)
    elif kind == "f32":
        k = round_f32(float(k))
        for i in range(n):
            xs[xa + i] = F32(round_f32(float(xs[xa + i]) + round_f32(k * float(ys[already + i]))))
    else:
        k = float(k)
        for i in range(n):
            xs[xa + i] = xs[xa + i] + k * ys[already + i]


def _accumulate_product_check(c, a, b, m, k, n):
    """Las medidas y los largos de accumulate_product, y que c no se pise con a ni con b."""
    (cs, ca, cn), (as_, aa, an), (bs, ba, bn) = c, a, b
    if m < 0 or k < 0 or n < 0:
        raise ScarRuntimeError(tr(f"accumulate_product: m, k and n cannot be negative ({m}, {k} and {n})",
            f"accumulate_product: m, k y n no pueden ser negativos ({m}, {k} y {n})"))
    if cn != m * n or an != m * k or bn != k * n:
        raise ScarRuntimeError(tr(f"accumulate_product: the lengths do not match m = {m}, k = {k} and n = {n} "
                               f"(c: {cn}, a: {an}, b: {bn})",
            f"accumulate_product: los largos no calzan con m = {m}, k = {k} y n = {n} "
                               f"(c: {cn}, a: {an}, b: {bn})"))

    def overwrites(xs, xa, xn):
        return cn > 0 and xn > 0 and xs is cs and ca < xa + xn and xa < ca + cn
    if overwrites(as_, aa, an) or overwrites(bs, ba, bn):
        raise ScarRuntimeError(tr("accumulate_product: c cannot overlap with a or b",
            "accumulate_product: c no puede pisarse con a ni con b"))


def _accumulate_product(c, a, b, m, k, n, kind):
    """c.accumulate_product(a, b, m, k, n): c (m x n) += a (m x k) · b (k x n), fila
    por fila. Cada c[i][j] suma sus k productos en orden (p = 0, 1, ...); en f32,
    cada producto y cada suma redondeados a 32 bits. Es exactamente lo que hace el
    mosaico de scar_vec_accumulate_product_* del nativo, elemento por elemento."""
    _accumulate_product_check(c, a, b, m, k, n)
    (cs, ca, cn), (as_, aa, an), (bs, ba, bn) = c, a, b
    if kind == "f32":
        r = round_f32
        for i in range(m):
            ci = ca + i * n
            row = [float(cs[ci + j]) for j in range(n)]
            for p in range(k):
                x = float(as_[aa + i * k + p])
                bo = ba + p * n
                for j in range(n):
                    row[j] = r(row[j] + r(x * float(bs[bo + j])))
            for j in range(n):
                cs[ci + j] = F32(row[j])
    else:
        for i in range(m):
            ci = ca + i * n
            row = [cs[ci + j] for j in range(n)]
            for p in range(k):
                x = as_[aa + i * k + p]
                bo = ba + p * n
                for j in range(n):
                    row[j] = row[j] + x * bs[bo + j]
            for j in range(n):
                cs[ci + j] = row[j]


def _dot_crelu(xs, xa, xn, ys, already, yn, cap, kind):
    """a.dot_crelu(w, tope): la suma exacta de clamp(a[i], 0, tope) * w[i], con
    los mismos chequeos y mensajes que scar_vec_dot_crelu_* del nativo (el
    orden no importa: la suma es exacta)."""
    if cap < 0:
        raise ScarRuntimeError(tr(f"dot_crelu: the cap cannot be negative ({cap})",
            f"dot_crelu: el tope no puede ser negativo ({cap})"))
    if xn != yn:
        raise ScarRuntimeError(tr(f"dot_crelu: the Vecs have different lengths ({xn} and {yn})",
            f"dot_crelu: los Vec tienen largos distintos ({xn} y {yn})"))
    s = 0
    for i in range(xn):
        x = xs[xa + i]
        if x > 0:
            s += (x if x < cap else cap) * ys[already + i]
    res = CRELU_RESULT[kind]
    lo, hi = _INT_LIMITS[res]
    if not (lo <= s <= hi):
        raise ScarRuntimeError(tr(f"dot_crelu: the result does not fit in {res}",
            f"dot_crelu: el resultado no cabe en {res}"))
    return _as_int(res, s)


def _crelu_sum(xs, xa, ys, already, n, cap):
    s = 0
    for i in range(n):
        x = xs[xa + i]
        if x > 0:
            s += (x if x < cap else cap) * ys[already + i]
    return s


def _dot_crelu2(a, wa, b, wb, cap, kind):
    """a.dot_crelu2(wa, b, wb, tope): a.dot_crelu(wa, tope) +
    b.dot_crelu(wb, tope), exacta; solo la suma tiene que caber."""
    if cap < 0:
        raise ScarRuntimeError(tr(f"dot_crelu2: the cap cannot be negative ({cap})",
            f"dot_crelu2: el tope no puede ser negativo ({cap})"))
    for x, y in ((a, wa), (b, wb)):
        if x[2] != y[2]:
            raise ScarRuntimeError(tr(f"dot_crelu2: the Vecs have different lengths ({x[2]} and {y[2]})",
                f"dot_crelu2: los Vec tienen largos distintos ({x[2]} y {y[2]})"))
    s = _crelu_sum(a[0], a[1], wa[0], wa[1], a[2], cap) + _crelu_sum(b[0], b[1], wb[0], wb[1], b[2], cap)
    res = CRELU_RESULT[kind]
    lo, hi = _INT_LIMITS[res]
    if not (lo <= s <= hi):
        raise ScarRuntimeError(tr(f"dot_crelu2: the result does not fit in {res}",
            f"dot_crelu2: el resultado no cabe en {res}"))
    return _as_int(res, s)


def _reduction(method_name, a, b, kind):
    """v.sum() y a.dot(b), con las mismas
    cuentas que el nativo (scar_vec_sum_*/scar_vec_dot_*). Decimales: el
    elemento i va al carril i % 16, cada carril suma en orden y al final se juntan
    de a pares (k + 8, k + 4, k + 2, k + 1); en f32 cada producto y cada suma se
    redondea a 32 bits. Enteros: la suma exacta, panic si no cabe en el tipo (en
    i64.punto y u64.punto, también si una suma parcial pasa de 128 bits, como en
    el nativo)."""
    xs = a.items
    if method_name == "dot":
        ys = b.items
        if len(xs) != len(ys):
            raise ScarRuntimeError(tr(f"dot: the Vecs have different lengths ({len(xs)} and {len(ys)})",
                f"dot: los Vec tienen largos distintos ({len(xs)} y {len(ys)})"))
    if kind in INTEGER_TYPES:
        s = 0
        lim128 = (-2**127, 2**127 - 1)
        for i in range(len(xs)):
            s += xs[i] if method_name == "sum" else xs[i] * ys[i]
            # i64 y u64 (un producto de dos u64 llega a 2**128 - 2**65 + 1, tarea 3.5)
            if kind in ("i64", "u64") and method_name == "dot" and not (lim128[0] <= s <= lim128[1]):
                raise ScarRuntimeError(tr("dot: the sum does not fit in 128 bits",
                    "dot: la suma no cabe en 128 bits"))
        lo, hi = _INT_LIMITS[kind]
        if not (lo <= s <= hi):
            raise ScarRuntimeError(tr(f"{method_name}: the result does not fit in {kind}",
                f"{method_name}: el resultado no cabe en {kind}"))
        return _as_int(kind, s)
    es32 = kind == "f32"
    net_name = round_f32 if es32 else (lambda x: x)
    s = [0.0] * 16
    for i in range(len(xs)):
        t = float(xs[i]) if method_name == "sum" else net_name(float(xs[i]) * float(ys[i]))
        k = i % 16
        s[k] = net_name(s[k] + t)
    w = 8
    while w >= 1:
        for k in range(w):
            s[k] = net_name(s[k] + s[k + w])
        w //= 2
    return F32(s[0]) if es32 else s[0]


def _int_type(v):
    return _CLASS_TYPE.get(type(v), "i32")


def _type_of_two(l, r):
    """El tipo entero de una cuenta entre dos valores (sin anotar, en el cuerpo
    de una fn genérica): el que contiene al otro (types_.AMPLIA: u8 < i32 <
    i64, u8 < u32 < i64). Si ninguno contiene al otro (u32 con i32, que el
    checker no deja mezclar), i64."""
    a, b = _int_type(l), _int_type(r)
    if a == b or widens_to(b, a):
        return a
    if widens_to(a, b):
        return b
    return "i64"


def _int_value(kind, v, l, op, r):
    """El resultado `v` de `l op r` como entero de tipo `kind`, con el panic
    de desborde de ese tipo (mismo texto que el nativo)."""
    lo, hi = INT_RANGES[kind]
    if v < lo or v > hi:
        raise ScarRuntimeError(tr(f"{kind} overflow: {l} {op} {r}",
            f"desbordamiento de {kind}: {l} {op} {r}"))
    return _as_int(kind, v)


def _is_i32(v):
    # bool es subclase de int en Python, pero nunca es un i32 de SCAR.
    return isinstance(v, int) and not isinstance(v, bool)


def _check_i32(result, l, op, r):
    """El overflow de i32 es panic, igual que en el backend de C
    (scar_iadd/scar_isub/scar_imul/scar_ineg/scar_idiv en codegen/).
    Antes el intérprete usaba los enteros sin límite de Python y nunca
    desbordaba, mientras el nativo hacía overflow con signo (UB en C)."""
    if result < I32_MIN or result > I32_MAX:
        raise ScarRuntimeError(tr(f"i32 overflow: {l} {op} {r}",
            f"desbordamiento de i32: {l} {op} {r}"))
    return result


def _to_i64(x):
    """Los 64 bits bajos de x, leídos en complemento a dos (como un int64_t)."""
    x &= 0xFFFFFFFFFFFFFFFF
    return x - 0x10000000000000000 if x & 0x8000000000000000 else x


def _to_i32(x):
    """Los 32 bits bajos de x, leídos en complemento a dos (como un int32_t)."""
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x & 0x80000000 else x


def _bits(op, l, r, kind=None):
    """Operadores de bits sobre enteros (i32 e i64), con
    la misma semántica que el nativo (codegen: scar_shl/scar_shr). & | ^ ya
    caen en rango. Un corrimiento fuera de 0..31 (0..63 en i64) es un panic
    (en C sería comportamiento indefinido); `<<` descarta los bits que salen
    por arriba (puede cambiar el signo) y `>>` es aritmético (propaga el
    signo), como en Rust. `kind` es el tipo del resultado (el de la izquierda
    en un corrimiento); sin anotar, lo dice el valor."""
    if kind is None:
        if op in ("<<", ">>"):
            kind = _int_type(l)
        else:
            kind = _type_of_two(l, r)
    if op == "&": return _as_int(kind, l & r)
    if op == "|": return _as_int(kind, l | r)
    if op == "^": return _as_int(kind, l ^ r)
    bits = INT_BITS[kind]
    if not 0 <= r < bits:
        raise ScarRuntimeError(tr(f"shift out of range ({l} {op} {r})",
            f"corrimiento fuera de rango ({l} {op} {r})"))
    if op == "<<":
        if kind in UNSIGNED_TYPES:
            # sin signo: los bits que salen por arriba se descartan, sin signo que cambiar
            return _as_int(kind, (l << r) & ((1 << bits) - 1))
        if kind in SMALL_SIGNED_TYPES:
            # i16: los bits bajos, leídos en complemento a dos (puede cambiar el signo)
            x = (l << r) & ((1 << bits) - 1)
            return _as_int(kind, x - (1 << bits) if x >> (bits - 1) else x)
        return _as_int(kind, _to_i64(l << r) if kind == "i64" else _to_i32(l << r))
    return _as_int(kind, l >> r)   # sin signo, nunca negativo: rellena con ceros


# Los nombres que _eval_Call trata aparte antes de buscar un builtin común o una
# fn del programa (tienen que ser exactamente los de sus `if fname == ...`).
_SPECIAL_CALLS = frozenset(("sleep", "panic", "read_pipe", "inject_chan", "accept_chan", "rand",
                                  "seed", "arg", "abs", "min", "max",
                                  "wrapping_add", "wrapping_sub", "wrapping_mul"))

_COMPARE = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, ">": operator.gt,
             "<=": operator.le, ">=": operator.ge}


def _special_let(stmt):
    """Un let que necesita lo de _exec_LetStmt: `let c: Option<Chan<T>> =
    accept_chan()`, o uno anotado f64 (un entero que llega se guarda como f64)."""
    e = stmt.expr
    if isinstance(e, Call) and isinstance(e.callee, Ident) and e.callee.name == "accept_chan":
        return True
    return stmt.declared_type is not None and stmt.declared_type.name == "f64"


def _resolved_binop(expr):
    """La función que evalúa un BinOp, armada una sola vez según su operador y el
    tipo que anotó el checker (Interpreter._resolver_eval). Va directo a lo que
    haría apply_binop con esos valores: una comparación, `and`/`or`, una cuenta de
    dos i32 (los dos `int` pelados, con el mismo panic de desborde) o de dos f64
    (los dos `float` pelados). Cualquier otro caso (f32, i64, u8, u32, bits, el
    cuerpo de una fn genérica) sigue por apply_binop, igual que antes. Los hijos se
    evalúan llamando directo a su función (Node._ev), sin pasar por eval."""
    op, kind, L, R = expr.op, expr.int_type, expr.left, expr.right

    if op == "and":
        def f(interp, e, env):
            g = L._ev or interp._resolve_eval(L)
            if not truthy(g(interp, L, env)):
                return False
            g = R._ev or interp._resolve_eval(R)
            return truthy(g(interp, R, env))
        return f
    if op == "or":
        def f(interp, e, env):
            g = L._ev or interp._resolve_eval(L)
            if truthy(g(interp, L, env)):
                return True
            g = R._ev or interp._resolve_eval(R)
            return truthy(g(interp, R, env))
        return f
    cmp = _COMPARE.get(op)
    if cmp is not None:
        def f(interp, e, env):
            g = L._ev or interp._resolve_eval(L)
            l = g(interp, L, env)
            g = R._ev or interp._resolve_eval(R)
            return cmp(l, g(interp, R, env))
        return f
    if kind == "i32" and op in ("+", "-", "*"):
        count = {"+": operator.add, "-": operator.sub, "*": operator.mul}[op]

        def f(interp, e, env):
            g = L._ev or interp._resolve_eval(L)
            l = g(interp, L, env)
            g = R._ev or interp._resolve_eval(R)
            r = g(interp, R, env)
            if type(l) is int and type(r) is int:
                v = count(l, r)
                if v < I32_MIN or v > I32_MAX:
                    raise ScarRuntimeError(tr(f"i32 overflow: {l} {op} {r}",
                        f"desbordamiento de i32: {l} {op} {r}"))
                return v
            return apply_binop(op, l, r, kind)
        return f
    if kind is None and op in ("+", "-", "*", "/"):
        count = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": _f64_div}[op]

        def f(interp, e, env):
            g = L._ev or interp._resolve_eval(L)
            l = g(interp, L, env)
            g = R._ev or interp._resolve_eval(R)
            r = g(interp, R, env)
            if type(l) is float and type(r) is float:
                return count(l, r)
            return apply_binop(op, l, r, kind)
        return f

    def f(interp, e, env):
        g = L._ev or interp._resolve_eval(L)
        l = g(interp, L, env)
        g = R._ev or interp._resolve_eval(R)
        return apply_binop(op, l, g(interp, R, env), kind)
    return f


def apply_binop(op, l, r, kind=None):
    """`kind`: el tipo entero de la cuenta que anotó el checker ("i32"/"i64");
    sin anotar (el cuerpo de una fn genérica), lo dicen los valores."""
    if op in ("&", "|", "^", "<<", ">>"):
        return _bits(op, l, r, kind)
    if isinstance(l, F32) and isinstance(r, F32) and op in ("+", "-", "*", "/", "%"):
        # la cuenta en 64 bits y redondeada a 32 da lo mismo que en 32
        if op == "+": return F32(round_f32(float(l) + float(r)))
        if op == "-": return F32(round_f32(float(l) - float(r)))
        if op == "*": return F32(round_f32(float(l) * float(r)))
        if op == "/": return F32(round_f32(_f64_div(float(l), float(r))))
        return F32(_scar_mod(float(l), float(r)))  # el resto de dos f32 es un f32 exacto
    if op in ("+", "-", "*", "/", "%") and _is_i32(l) and _is_i32(r):
        if kind is None:
            kind = _type_of_two(l, r)
        if op == "+": return _int_value(kind, l + r, l, op, r)
        if op == "-": return _int_value(kind, l - r, l, op, r)
        if op == "*": return _int_value(kind, l * r, l, op, r)
        if op == "/": return _int_value(kind, _scar_div(l, r), l, op, r)
        return _int_value(kind, _scar_mod(l, r), l, op, r)
    if op == "+": return l + r
    if op == "-": return l - r
    if op == "*": return l * r
    if op == "/": return _scar_div(l, r)
    if op == "%": return _scar_mod(l, r)
    if op == "==": return l == r
    if op == "!=": return l != r
    if op == "<": return l < r
    if op == ">": return l > r
    if op == "<=": return l <= r
    if op == ">=": return l >= r
    raise ScarRuntimeError(tr(f"operator not supported: {op}",
        f"operador no soportado: {op}"))


def _scar_div(l, r):
    """'/' entre dos i32 (Python int) trunca hacia cero, como en C — coincide
    con lo que type_checker.py ya promete (i32 / i32 -> i32). Antes de esto,
    el intérprete usaba división de Python (siempre float) sin que ningún
    ejemplo lo ejerciera: 10 / 3 devolvía 3.3333333333333335 en vez de 3, una
    divergencia real entre el tipo que el checker anuncia y lo que el runtime
    entrega. Si cualquiera de los dos lados es f64 (Python float), la
    división sigue siendo real, sin truncar."""
    if isinstance(l, int) and isinstance(r, int):
        if r == 0:
            # Mismo mensaje que scar_idiv en el nativo (antes salía el
            # ZeroDivisionError crudo de Python).
            raise ScarRuntimeError(tr(f"division by zero ({l} / {r})",
                f"división por cero ({l} / {r})"))
        q = l // r
        if q < 0 and l % r != 0:
            q += 1  # floor// redondea hacia -inf; C trunca hacia 0
        return q
    return _f64_div(float(l), float(r))


def _f64_div(l, r):
    """'/' con f64 sigue IEEE 754, igual que C en el nativo: x / 0.0 es ±inf
    y 0.0 / 0.0 es NaN (Python, en cambio, lanza ZeroDivisionError: antes
    eso era un panic en el intérprete y un inf en el nativo)."""
    if r != 0.0:
        return l / r
    if l != l or l == 0.0:
        return math.nan
    return math.copysign(math.inf, l) * math.copysign(1.0, r)


def _scar_mod(l, r):
    """'%' entre dos i32 (Python int): resto de la división truncada hacia
    cero, igual que en C (y que _scar_div de acá arriba). Python's '%'
    nativo sigue el signo del divisor (floor mod), que difiere de C cuando
    los signos de l y r no coinciden -- ej. -7 % 2 da 1 en Python pero -1
    en C. Se deriva del mismo q truncado que ya usa _scar_div, para que
    'l == (l / r) * r + (l % r)' se cumpla igual que en C, sin duplicar la
    lógica de truncamiento en dos lugares con reglas distintas."""
    if isinstance(l, int) and isinstance(r, int):
        if r == 0:
            raise ScarRuntimeError(tr(f"modulo by zero ({l} % {r})",
                f"módulo por cero ({l} % {r})"))
        return l - _scar_div(l, r) * r
    l, r = float(l), float(r)
    if r == 0.0 or math.isinf(l):
        return math.nan  # fmod() de C; math.fmod de Python lanza ValueError
    return math.fmod(l, r)


def scar_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (StructInstance, EnumValue)):
        return repr(v)
    if isinstance(v, TaskHandle):
        return f"<task {v.name}>"
    if isinstance(v, (ScarVec, ScarMap)):
        return repr(v)
    return str(v)


# int(s) / int64(s), UNA regla en los dos backends (scar_parse_int en
# el nativo): espacios ASCII opcionales al principio y al final, signo opcional
# y dígitos decimales ASCII. Antes el intérprete usaba int() de Python, que
# acepta " 42 ", "1_000" y dígitos de otros alfabetos ("٣"), y el nativo
# strtol, que no: el mismo programa daba Ok en uno y Err en el otro.
_INT_TEXT = re.compile(r"[ \t\n\v\f\r]*([+-]?[0-9]+)[ \t\n\v\f\r]*\Z")


def _parse_int(s, kind):
    m = _INT_TEXT.match(s) if isinstance(s, str) else None
    if m is None:
        return Err(tr(f"could not convert '{s}' to an integer",
            f"no se pudo convertir '{s}' a entero"))
    v = int(m.group(1))
    lo, hi = (I64_MIN, I64_MAX) if kind == "i64" else (I32_MIN, I32_MAX)
    if v < lo or v > hi:
        # Devuelve Result, así que fuera de rango es Err (no panic).
        return Err(tr(f"'{s}' is out of the {kind} range",
            f"'{s}' esta fuera del rango de {kind}"))
    return Ok(I64(v) if kind == "i64" else v)


def _builtin_int(s):
    return _parse_int(s, "i32")


def _builtin_int64(s):
    return _parse_int(s, "i64")


def _builtin_file_open(path, mode):
    if mode not in ("r", "w", "a"):
        return Err(f"mode invalido: '{mode}' (use 'r'/'w'/'a')")
    try:
        handle = open(path, mode, encoding="utf-8")
    except OSError as e:
        return Err(tr(f"could not open '{path}': {e.strerror or str(e)}",
            f"no se pudo abrir '{path}': {e.strerror or str(e)}"))
    return Ok(ScarFile(handle))


def _builtin_tcp_connect(host, port):
    # connect() en sí (a diferencia de leer luego del socket) NO usa el
    # mecanismo de cancelación cooperativa -- se acota con un timeout de
    # socket normal en su lugar, mismo espíritu que file_open() no siendo
    # cancelable: es una operación que termina sola (conecta, falla, o
    # expira), no una espera potencialmente indefinida por datos externos
    # como sí lo es .read()/.accept() después de establecida la conexión.
    if not 0 <= port <= 65535:
        return Err(tr(f"could not connect to {host}:{port}: {_port_out_of_range()}",
            f"no se pudo conectar a {host}:{port}: {_port_out_of_range()}"))
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(_read_io_timeout_env())
    try:
        s.connect((host, port))
    except OSError as e:
        s.close()
        return Err(tr(f"could not connect to {host}:{port}: {e.strerror or str(e)}",
            f"no se pudo conectar a {host}:{port}: {e.strerror or str(e)}"))
    s.settimeout(None)  # de acá en más, .read() controla el bloqueo con select()
    return Ok(ScarSocket(s))


# Un puerto TCP va de 0 a 65535 (0 en tcp_listen: que el sistema elija uno
# libre, y l.port() dice cuál). Fuera de eso es un Err, igual en el nativo
# (antes el intérprete se caía con el OverflowError de Python y el binario
# daba la vuelta: 70000 escuchaba en 4464).
def _port_out_of_range():
    return tr("the port goes from 0 to 65535", "el puerto va de 0 a 65535")


def _builtin_tcp_listen(port):
    if not 0 <= port <= 65535:
        return Err(tr(f"could not listen on port {port}: {_port_out_of_range()}",
            f"no se pudo escuchar en el puerto {port}: {_port_out_of_range()}"))
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("0.0.0.0", port))
        s.listen(5)
    except OSError as e:
        s.close()
        return Err(tr(f"could not listen on port {port}: {e.strerror or str(e)}",
            f"no se pudo escuchar en el puerto {port}: {e.strerror or str(e)}"))
    return Ok(ScarListener(s))


def _libm(f, edge):
    """Una función de math con la semántica de C (la del nativo): donde Python
    lanza ValueError u OverflowError, C devuelve inf/nan. `borde(args)` da ese
    valor."""
    def g(*args):
        args = tuple(float(a) for a in args)
        try:
            return f(*args)
        except (ValueError, OverflowError, ZeroDivisionError):
            return edge(*args)
    return g


def _ln_edge(x):
    if x == 0.0:
        return -math.inf
    return math.nan  # negativo o nan


def _pow_edge(b, e):
    # math.pow lanza en: 0 ** negativo (C: ±inf), base negativa con exponente
    # no entero (C: nan) y desborde (C: ±inf)
    if b == 0.0:
        odd = e == math.floor(e) and abs(e) < 2 ** 53 and int(e) % 2 == 1
        return math.copysign(math.inf, b) if odd else math.inf
    if b < 0.0 and e != math.floor(e):
        return math.nan
    large = math.inf
    if b < 0.0 and e == math.floor(e) and abs(e) < 2 ** 53 and int(e) % 2 == 1:
        large = -math.inf
    return large if abs(b) > 1.0 or (abs(b) < 1.0 and e < 0) else 0.0


def _builtin_chr(n):
    if n < 1 or n > 0x10FFFF or 0xD800 <= n <= 0xDFFF:
        raise ScarRuntimeError(tr(f"chr: invalid code ({n})",
            f"chr: código inválido ({n})"))
    return chr(n)


def _builtin_ord(s):
    if s == "":
        raise ScarRuntimeError(tr("ord: empty str",
            "ord: str vacío"))
    return ord(s[0])


def _builtin_to_i32(x):
    """to_i32(x): de un f64 trunca hacia cero, igual que scar_to_i32 en el
    nativo; de un entero (también i64) lo deja igual. Lo que no cabe
    en i32 es un panic."""
    if isinstance(x, int):
        if not I32_MIN <= x <= I32_MAX:
            raise ScarRuntimeError(tr(f"to_i32: {x} is out of the i32 range",
                f"to_i32: {x} esta fuera del rango de i32"))
        return int(x)
    x = float(x)
    if not (-2147483649.0 < x < 2147483648.0):  # NaN también cae acá
        raise ScarRuntimeError(tr("to_i32: NaN or out of the i32 range",
            "to_i32: NaN o fuera del rango de i32"))
    return int(x)


def _abs_min_max(fname, args, kind):
    """abs/min/max, igual que el nativo. `kind` es el
    tipo entero que anotó el checker (None para f64). abs de un entero es
    exacto, y el del mínimo (que no tiene positivo) es un panic. min/max
    devuelven el primero salvo que el segundo sea menor (mayor): con NaN, el
    primero, como `(b < a) ? b : a` en C."""
    if fname == "abs":
        x = args[0]
        if kind is None:
            r = BUILTINS["abs"](x)
            return F32(r) if isinstance(x, F32) else r
        lo, hi = INT_RANGES[kind]
        if x == lo and lo < 0:
            raise ScarRuntimeError(tr(f"abs: {x} has no absolute value in {kind}",
                f"abs: {x} no tiene valor absoluto en {kind}"))
        return _as_int(kind, abs(int(x)))
    a, b = args
    r = b if (b < a if fname == "min" else b > a) else a
    if kind is not None:
        return _as_int(kind, r)
    return r


def _wrapping(fname, a, b, kind):
    """suma_ciclica / resta_ciclica / mult_ciclica: la cuenta de dos enteros
    sin signo dando la vuelta (los bits bajos), igual que el nativo."""
    v = {"wrapping_add": a + b, "wrapping_sub": a - b, "wrapping_mul": a * b}[fname]
    return _as_int(kind, wrap_around(v, kind))


def _to_unsigned(ty_name):
    """to_u8 / to_u32 / to_u64 / to_i16: de un entero, lo deja igual si cabe en el rango del
    tipo; de un decimal trunca hacia cero. Lo que no cabe (o NaN) es un panic,
    como scar_to_u8 ... scar_to_i16 en el nativo (mismos mensajes)."""
    lo, hi = INT_RANGES[ty_name]
    kind = _INT_CLASS[ty_name]

    def convert_value(x):
        if isinstance(x, int):
            if not lo <= x <= hi:
                raise ScarRuntimeError(tr(f"to_{ty_name}: {x} is out of the {ty_name} range",
                    f"to_{ty_name}: {x} esta fuera del rango de {ty_name}"))
            return kind(x)
        x = float(x)
        if not (lo - 1.0 < x < hi + 1.0):  # NaN también cae acá (son exactos en un f64)
            raise ScarRuntimeError(tr(f"to_{ty_name}: NaN or out of the {ty_name} range",
                f"to_{ty_name}: NaN o fuera del rango de {ty_name}"))
        return kind(int(x))
    return convert_value


_builtin_to_u8 = _to_unsigned("u8")


def _builtin_to_i64(x):
    """to_i64(x): un entero con signo siempre cabe, y un u64 si no pasa de
    I64_MAX (tarea 3.5); un f64 se trunca hacia cero, y NaN o fuera de rango
    es un panic (como scar_to_i64 en el nativo)."""
    if isinstance(x, int):
        if x > I64_MAX:
            raise ScarRuntimeError(tr(f"to_i64: {x} is out of the i64 range",
                f"to_i64: {x} esta fuera del rango de i64"))
        return I64(x)
    x = float(x)
    if not (-9223372036854775808.0 <= x < 9223372036854775808.0):
        raise ScarRuntimeError(tr("to_i64: NaN or out of the i64 range",
            "to_i64: NaN o fuera del rango de i64"))
    return I64(int(x))


# De un f32, un f32. Las cuatro de scar_math_f32.py son las de SCAR; la raíz de un f64 redondeada a f32 es
# la correcta (53 bits alcanzan para 24), y las demás son las de f64, redondeadas (como el nativo).
MATH_F32_FNS = {
    "exp": scar_math_f32.exp, "ln": scar_math_f32.ln, "sin": scar_math_f32.sin, "cos": scar_math_f32.cos,
    "pow": scar_math_f32.pow,
    **{name: (lambda *a, name=name: round_f32(BUILTINS[name](*a))) for name in ("sqrt", "floor", "tan", "atan", "log10")},
}

BUILTINS = {
    # sqrt de un negativo es NaN, como sqrt() de C (math.sqrt lanza ValueError)
    "sqrt": lambda x: math.sqrt(x) if x >= 0 else math.nan,
    "count_ones": lambda x: bin(x & 0xFFFFFFFFFFFFFFFF).count("1"),
    "highest_bit": lambda x: (x & 0xFFFFFFFFFFFFFFFF).bit_length() - 1,
    "trailing_zeros": lambda x: ((x & -x).bit_length() - 1) if x & 0xFFFFFFFFFFFFFFFF else 64,
    "bits_f32": _f32_bits,
    "f32_from_bits": _f32_from_bits,
    # un double de Python ya es un f64: struct 'd' copia los 8 bytes tal cual
    "bits_f64": lambda x: U64(struct.unpack("<Q", struct.pack("<d", float(x)))[0]),
    "f64_from_bits": lambda u: struct.unpack("<d", struct.pack("<Q", int(u) & 0xFFFFFFFFFFFFFFFF))[0],
    "sin": _libm(math.sin, lambda x: math.nan),
    "cos": _libm(math.cos, lambda x: math.nan),
    "tan": _libm(math.tan, lambda x: math.nan),
    "atan": _libm(math.atan, lambda x: math.nan),
    # exp y ln: las de SCAR, con redondeo correcto (scar_math.py), las mismas cuentas
    # que el nativo (native/runtime/exp_ln.c): no dependen de la libm del sistema
    "exp": scar_math.exp,
    "ln": scar_math.ln,
    "log10": _libm(math.log10, _ln_edge),
    "pow": _libm(math.pow, _pow_edge),
    "floor": _libm(lambda x: (float(math.floor(x)) or x * 0.0) if math.isfinite(x) else x, lambda x: x),   # -0 queda
    "abs": _libm(math.fabs, lambda x: math.nan),
    # min/max: ver _abs_min_max (no pasan por acá; están para la lista de
    # builtins que comparan los tests)
    "min": lambda a, b: _abs_min_max("min", (a, b), None),
    "max": lambda a, b: _abs_min_max("max", (a, b), None),
    "to_i32": _builtin_to_i32,
    "to_i64": _builtin_to_i64,
    **{f"to_{t}": _to_unsigned(t) for t in UNSIGNED_TYPES + SMALL_SIGNED_TYPES},
    # las cíclicas no pasan por acá (ver _ciclica, con el tipo que anotó el
    # checker); están para la lista de builtins que comparan los tests
    "wrapping_add": lambda a, b: _wrapping("wrapping_add", a, b, "u8"),
    "wrapping_sub": lambda a, b: _wrapping("wrapping_sub", a, b, "u8"),
    "wrapping_mul": lambda a, b: _wrapping("wrapping_mul", a, b, "u8"),
    "chr": _builtin_chr,
    "to_str": lambda v: scar_str(v),  # el mismo texto que print
    "ord": _builtin_ord,
    "to_f64": lambda n: float(n),
    "to_f32": _builtin_to_f32,
    # rand()/seed() van por el generador de la tarea actual (ver
    # _ScarRand y _eval_Call), no por el random global de Python.
    # now(): reloj MONOTÓNICO (no time.time(), que puede saltar hacia atrás
    # con ajustes de NTP/reloj del sistema) -- pensado para restar dos
    # llamadas y medir latencia/duración, no para timestamps absolutos. Mismo
    # criterio que scar_monotonic_now()/CLOCK_MONOTONIC del lado de C, ver
    # scar_now() en codegen/.
    "now": lambda: time.monotonic(),
    # pin_core(k): en el intérprete no hay hilos que fijar (es un pedido: no
    # cambia lo que el programa calcula)
    "pin_core": lambda k: None,
    "pin_free_core": lambda: -1,
    # los núcleos que el proceso puede usar, como sched_getaffinity del binario (cpu_count.c)
    "cpu_count": lambda: len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1),
    "int": _builtin_int,
    "int64": _builtin_int64,
    "len": lambda x: len(x),
    # cap=0 default: cubre 'chan_new()' (aridad 0, de siempre) tal cual
    # 'chan_new(N)' (aridad 1) -- ver ScarChan.__init__ para por
    # qué 'cap' se guarda pero todavía no se aplica.
    "chan_new": lambda cap=0: ScarChan(cap),
    "vec_new": lambda cap=0: ScarVec(cap),
    "map_new": lambda: ScarMap(),
    "pipe_new": lambda: ScarPipe(),
    "shared_new": lambda n: ScarShared(n),
    "file_open": _builtin_file_open,
    "tcp_connect": _builtin_tcp_connect,
    "tcp_listen": _builtin_tcp_listen,
    "gpu_open": lambda: _builtin_gpu_open("gpu_open"),
    "gpu_open_cpu": lambda: _builtin_gpu_open("gpu_open_cpu"),
}


# ---------------- la GPU: Gpu y GpuVec ----------------
#
# El intérprete no usa la tarjeta: hace las mismas cuentas en la CPU, en el mismo orden que el
# shader y que el respaldo en C del nativo, así los tres dan los mismos bits. Una sola Gpu
# abierta a la vez (como en el nativo); un GpuVec es una lista de números.

_GPU = {"owner": None, "forced": None, "seen": 0}   # la Gpu abierta ahora (None: ninguna)
_GPU_LOCK = threading.Lock()


def _gpu_forced(memory):
    """SCAR_GPU_FAIL=n (la n-ésima llamada que mueve datos o espera falla como si hubiera fallado
    la tarjeta) o memory:n (el n-ésimo GpuVec no encuentra memoria): lo mismo que el nativo."""
    if _GPU["forced"] is None:
        t = os.environ.get("SCAR_GPU_FAIL", "")
        mem = t.startswith("memory:")
        digits = re.match(r"\s*[+]?(\d+)", t[7:] if mem else t)
        _GPU["forced"] = (mem, int(digits.group(1)) if digits else 0)
    want_memory, want = _GPU["forced"]
    if not want or memory != want_memory:
        return False
    _GPU["seen"] += 1
    return _GPU["seen"] == want


def _gpu_zero(elem):
    """El cero de un GpuVec<elem> (zeros), con la clase del intérprete para ese tipo."""
    return F32(0.0) if elem == "f32" else U32(0) if elem == "u32" else 0


class ScarGpu:
    """La Gpu de gpu_open(): un handle, como un File (el checker no deja que dos tareas la
    tengan a la vez). Abierta mientras sea la dueña; close() deja que otra la abra."""
    def __init__(self):
        self.why = None   # por qué falló la tarjeta

    def __repr__(self):
        return "<gpu>"

    def is_open(self):
        return _GPU["owner"] is self

    def close(self):
        with _GPU_LOCK:
            if self.is_open():
                _GPU["owner"] = None

    def begin(self, what, new=None):
        """Antes de mover datos o esperar: None, o el Err si la Gpu está cerrada, falló, o no
        hay memoria para el GpuVec nuevo de `new` números."""
        if not self.is_open():
            return Err(tr(f"gpu.{what}: the Gpu is closed", f"gpu.{what}: la Gpu está cerrada"))
        with _GPU_LOCK:
            if _gpu_forced(False):
                self.why = self.why or "SCAR_GPU_FAIL"
            if self.why:
                return Err(tr(f"gpu.{what}: the card failed: {self.why}", f"gpu.{what}: falló la tarjeta: {self.why}"))
            if new is not None and _gpu_forced(True):
                return Err(tr(f"gpu.{what}: there is no memory for {new} numbers",
                              f"gpu.{what}: no hay memoria para {new} números"))
        return None

    def own(self, gv, what):
        """Un GpuVec trabaja con la Gpu que lo hizo."""
        if gv.gpu is not self:
            raise ScarRuntimeError(tr(f"gpu.{what}: this GpuVec was made by another Gpu (one that was closed)",
                                      f"gpu.{what}: este GpuVec lo hizo otra Gpu (una que se cerró)"))

    def can_work(self, what, gvs):
        """Antes de un producto, que no da un Result: usarlo cerrada es un error del programa; si
        la tarjeta falló no se hace, y lo dice la próxima llamada que mueva datos o espere."""
        if not self.is_open():
            raise ScarRuntimeError(tr(f"gpu.{what}: the Gpu is closed", f"gpu.{what}: la Gpu está cerrada"))
        for gv in gvs:
            self.own(gv, what)
        return self.why is None


class _Launch:
    """La revisión de choques de un launch: en un GpuVec que la gpu fn escribe, una posición que
    escribe un i no la puede leer ni escribir otro. Por posición: quién la escribió y los dos primeros
    que la leyeron (con dos basta para saber que hay otro)."""
    __slots__ = ("i", "seen")

    def __init__(self, written):
        self.i = 0
        self.seen = {id(v): ({}, {}, {}) for v in written}

    def touch(self, v, x, write):
        n = len(v.items)
        if not 0 <= x < n:
            raise ScarRuntimeError(tr(f"index out of range: {x} (length {n})",
                                      f"índice fuera de rango: {x} (longitud {n})"))
        seen = self.seen.get(id(v))
        if seen is None:
            return
        writer, first, second = seen
        i = self.i
        w = writer.get(x)
        if w is not None and w != i:
            raise ScarRuntimeError(tr(
                f"clash: i = {w} writes position {x} of a GpuVec and i = {i} {'writes' if write else 'reads'} it too: on "
                f"the card they go at the same time and the result would change",
                f"choque: i = {w} escribe la posición {x} de un GpuVec e i = {i} también la "
                f"{'escribe' if write else 'lee'}: en la tarjeta van a la vez y el resultado cambiaría"))
        if write:
            r = first.get(x)
            if r is not None and r == i:
                r = second.get(x)
            if r is not None:
                raise ScarRuntimeError(tr(
                    f"clash: i = {r} reads position {x} of a GpuVec and i = {i} writes it: on the card they go at the "
                    f"same time and the result would change",
                    f"choque: i = {r} lee la posición {x} de un GpuVec e i = {i} la escribe: en la tarjeta van a la "
                    f"vez y el resultado cambiaría"))
            writer[x] = i
        elif first.setdefault(x, i) != i:
            second.setdefault(x, i)


class ScarGpuVec:
    """Un GpuVec: números "en la tarjeta". Como un Shared, una referencia: no se copia al
    pasarlo (scar_copy_value lo deja igual). `gpu`: la que lo hizo."""
    def __init__(self, items, gpu):
        self.items = items
        self.gpu = gpu

    def __repr__(self):
        return "<gpuvec>"


def _builtin_gpu_open(name):
    with _GPU_LOCK:
        if _GPU["owner"] is not None:
            return Err(tr(f"{name}: the Gpu is already open, and it has one owner at a time: g.close() lets it "
                          "be opened again",
                          f"{name}: la Gpu ya está abierta, y tiene una dueña a la vez: con g.close() se puede "
                          "volver a abrir"))
        _GPU["owner"] = ScarGpu()
        return Ok(_GPU["owner"])


# Los 20 números de accumulate_product_strided, en orden (los de la herramienta y el shader)
_GPU_STRIDED_NAMES = ("nz1", "m", "k", "n", "nz2", "a_off", "a_z1", "a_z2", "a_i", "a_p",
                      "b_off", "b_z1", "b_z2", "b_p", "b_j", "c_off", "c_z1", "c_z2", "c_i", "c_j")


def _gpu_strided_check(p, nc, na, nb, same_a, same_b):
    """Los chequeos de accumulate_product_strided (los mismos del nativo): 20 números, ninguno
    negativo, cada elemento leído o escrito dentro de su GpuVec, c ni a ni b, y cada lote
    escribiendo en lugares distintos de c (si no, el orden de la GPU cambiaría el resultado)."""
    name = "gpu.accumulate_product_strided"
    if len(p) != 20:
        raise ScarRuntimeError(tr(f"{name}: expects 20 numbers ({', '.join(_GPU_STRIDED_NAMES)}), got {len(p)}",
                                  f"{name}: espera 20 números ({', '.join(_GPU_STRIDED_NAMES)}), se dieron {len(p)}"))
    for nm, x in zip(_GPU_STRIDED_NAMES, p):
        if x < 0:
            raise ScarRuntimeError(tr(f"{name}: {nm} cannot be negative ({x})",
                                      f"{name}: {nm} no puede ser negativo ({x})"))
    if same_a or same_b:
        raise ScarRuntimeError(tr(f"{name}: c cannot be a or b", f"{name}: c no puede ser a ni b"))
    nz1, m, k, n, nz2 = p[:5]

    def last(off, z1, z2, r1, r2, rows, cols):
        return off + (nz1 - 1) * z1 + (nz2 - 1) * z2 + (rows - 1) * r1 + (cols - 1) * r2
    for what, length, (off, z1, z2, r1, r2), rows, cols in (
            ("a", na, p[5:10], m, k), ("b", nb, p[10:15], k, n), ("c", nc, p[15:20], m, n)):
        if nz1 and nz2 and rows and cols and not last(off, z1, z2, r1, r2, rows, cols) < length:
            raise ScarRuntimeError(tr(f"{name}: {what} goes past the end of its GpuVec (length {length}, it reads "
                                      f"up to {last(off, z1, z2, r1, r2, rows, cols)})",
                                      f"{name}: {what} se pasa del final de su GpuVec (largo {length}, lee "
                                      f"hasta {last(off, z1, z2, r1, r2, rows, cols)})"))
    c_off, c_z1, c_z2, c_i, c_j = p[15:20]
    seen = set()
    for z1 in range(nz1):
        for z2 in range(nz2):
            base = c_off + z1 * c_z1 + z2 * c_z2
            for i in range(m):
                for j in range(n):
                    x = base + i * c_i + j * c_j
                    if x in seen:
                        raise ScarRuntimeError(tr(f"{name}: two elements of c fall on the same place ({x}): the "
                                                  f"steps of c have to give a different place to each one",
                                                  f"{name}: dos elementos de c caen en el mismo lugar ({x}): los "
                                                  f"pasos de c tienen que darle un lugar distinto a cada uno"))
                    seen.add(x)


def _gpu_strided(c, a, b, p):
    """c(i, j) += a(i, p)·b(p, j) por cada lote, cada elemento en su lugar por pasos (ver
    native/gpu/shaders/accumulate_product_strided_f32.comp): por cada lote se arman las
    matrices y se hace _accumulate_product, la misma cuenta que el producto de siempre."""
    nz1, m, k, n, nz2 = p[:5]
    a_off, a_z1, a_z2, a_i, a_p = p[5:10]
    b_off, b_z1, b_z2, b_p, b_j = p[10:15]
    c_off, c_z1, c_z2, c_i, c_j = p[15:20]
    for z1 in range(nz1):
        for z2 in range(nz2):
            ba, bb, bc = a_off + z1 * a_z1 + z2 * a_z2, b_off + z1 * b_z1 + z2 * b_z2, c_off + z1 * c_z1 + z2 * c_z2
            ma = [a[ba + i * a_i + q * a_p] for i in range(m) for q in range(k)]
            mb = [b[bb + q * b_p + j * b_j] for q in range(k) for j in range(n)]
            ic = [bc + i * c_i + j * c_j for i in range(m) for j in range(n)]
            mc = [c[x] for x in ic]
            _accumulate_product((mc, 0, len(mc)), (ma, 0, len(ma)), (mb, 0, len(mb)), m, k, n, "f32")
            for x, v in zip(ic, mc):
                c[x] = v


# ---------------- FFI vía ctypes ----------------
# Mismo par (params, ret) que ya usan type_checker.py/codegen/ -- acá se
# traduce una vez, al cargar el programa, a un ctypes._FuncPtr con
# argtypes/restype configurados, para que cada llamada después sea un
# invoke directo sin volver a resolver tipos.

CTYPES_MAP = {
    "i32": ctypes.c_int32,
    "i64": ctypes.c_int64,
    "f32": ctypes.c_float,  # un F32 vale exactamente un float: cruza sin redondeo (3.2b)
    "u8": ctypes.c_uint8,
    "u32": ctypes.c_uint32,
    "u64": ctypes.c_uint64,
    "i16": ctypes.c_int16,
    "i8": ctypes.c_int8,
    "f64": ctypes.c_double,
    "bool": ctypes.c_bool,
    "str": ctypes.c_char_p,
}


def _ctype_for(type_name, extern_types):
    """Tipo de ctypes para un nombre de tipo SCAR en la frontera FFI.
    Generaliza el `CTYPES_MAP[...]` directo de antes
    para que también resuelva un `extern type` declarado por el usuario --
    mismo criterio que `c_type()` en codegen/ (ver su rama nueva para
    `self.extern_types`): un handle opaco es, en runtime, exactamente un
    `void*` sin interpretar, así que `ctypes.c_void_p` es la
    representación correcta (no hace falta un ctypes.Structure ni nada
    más elaborado, igual que en C no hace falta más que el typedef)."""
    if type_name in CTYPES_MAP:
        return CTYPES_MAP[type_name]
    if type_name in extern_types:
        return ctypes.c_void_p
    raise ScarRuntimeError(
        tr(f"extern: type {type_name!r} not supported at runtime (neither in "
        f"CTYPES_MAP nor declared with 'extern type')",
            f"extern: tipo {type_name!r} no soportado en runtime (ni en "
        f"CTYPES_MAP ni declarado con 'extern type')")
    )


# ---- una fn de SCAR como callback de una extern "C" fn ----
# Mismo corte que el nativo (_fn_c_type en codegen/): parámetros
# primitivos (i32/f64/bool/str) y retorno i32/f64/bool/void. El nativo pasa el puntero a
# la función C; acá se pasa un trampolín de ctypes (CFUNCTYPE) que vuelve
# a entrar al intérprete. Un trampolín por (fn, firma), cacheado y vivo
# por el resto del proceso: igual que el puntero del nativo, C puede
# guardarlo y llamarlo más tarde (ej. on_click de scarsdl).

_CB_CTYPES = {
    "i32": ctypes.c_int32,
    "i64": ctypes.c_int64,  # El checker y el binario ya lo aceptaban
    "f32": ctypes.c_float,
    "u8": ctypes.c_uint8,
    "u32": ctypes.c_uint32,
    "u64": ctypes.c_uint64,
    "i16": ctypes.c_int16,
    "i8": ctypes.c_int8,
    "f64": ctypes.c_double,
    "bool": ctypes.c_bool,
    # str de C a SCAR: char* prestado durante la llamada. Un callback que
    # devuelva str lo rechaza el checker (C no podría liberarlo).
    "str": ctypes.c_void_p,
}
_CB_DEFAULT = {**{t: 0 for t in INTEGER_TYPES}, "f32": 0.0, "f64": 0.0, "bool": False, "str": None, "void": None}


def _cfunctype_for(ann):
    params, ret = ann.args[:-1], ann.args[-1]
    for t in ann.args:
        if t.name not in _CB_CTYPES and t.name != "void":
            raise ScarRuntimeError(
                tr(f"extern: an fn(...) callback only allows primitive parameters/return "
                f"({'/'.join(SCALAR_TYPES_STR)}/void), got {t!r}",
                    f"extern: un callback fn(...) solo admite parámetros/retorno "
                f"primitivos ({'/'.join(SCALAR_TYPES_STR)}/void), se dio {t!r}")
            )
    restype = None if ret.name == "void" else _CB_CTYPES[ret.name]
    return ctypes.CFUNCTYPE(restype, *[_CB_CTYPES[t.name] for t in params])


_LIBC_STDIO = None  # las libc cuyo stdout vacía _flush_c_stdio; se cargan al usarse


def _libc_stdio():
    """Las libc a las que hay que hacerles fflush(NULL). En Linux/macOS,
    los símbolos ya cargados en el proceso (CDLL(None)). En Windows no hay
    CDLL(None) (lanza TypeError), y no hay una libc sino varias: ucrtbase
    (la de CPython) y msvcrt (la de una librería compilada con MinGW). Se
    cargan recién acá y no al importar el módulo: antes `import interpreter`
    reventaba en Windows y con él todo cli.py, aunque el programa no usara
    FFI."""
    global _LIBC_STDIO
    if _LIBC_STDIO is None:
        if sys.platform == "win32":
            libs = []
            for name in ("ucrtbase", "msvcrt"):
                try:
                    libs.append(ctypes.CDLL(name))
                except OSError:
                    pass
            _LIBC_STDIO = libs
        else:
            _LIBC_STDIO = [ctypes.CDLL(None)]
    return _LIBC_STDIO

# ---- struct de usuario POR VALOR en la frontera FFI ----
# El nativo pasa el mismo `struct` que genera gen_struct, por valor (ver
# _ffi_c_type en codegen/); el checker solo admite structs no genéricos
# con todos sus campos i32/i64/f32/f64/bool (types_.ffi_tipo_ok). Acá se arma una vez por
# struct un ctypes.Structure con los mismos campos en el mismo orden -- el
# mismo layout de C -- y se convierte en cada cruce.

_FFI_STRUCT_CACHE = {}


def _ffi_struct_ctype(decl):
    cls = _FFI_STRUCT_CACHE.get(decl.name)
    if cls is None:
        cls = type(f"_FfiStruct_{decl.name}", (ctypes.Structure,), {
            "_fields_": [(fname, CTYPES_MAP[fty.name]) for fname, fty in decl.fields],
        })
        _FFI_STRUCT_CACHE[decl.name] = cls
    return cls


def _ffi_struct_to_c(value, decl):
    return _ffi_struct_ctype(decl)(**{f: value.fields[f] for f, _ in decl.fields})


def _ffi_struct_from_c(c_value, decl):
    # un campo i64 que vuelve de C es un I64 (sigue contando en 64 bits), y uno f32 un F32
    return StructInstance(decl.name, {f: _ffi_from_c(getattr(c_value, f), fty.name) for f, fty in decl.fields})


def _ffi_from_c(value, kind):
    """Un escalar que vuelve de C, con su tipo de SCAR: un i64 es un I64 y un f32
    un F32 (los dos llevan su tipo en el intérprete). Un float de C ya es un f32
    exacto: no hace falta redondear."""
    if kind == "i64":
        return I64(value)
    if kind == "f32":
        return F32(value)
    if kind in _INT_CLASS:
        return _as_int(kind, value)
    return value


class _FfiCbState:
    __slots__ = ("error",)

    def __init__(self):
        self.error = None


def _flush_c_stdio():
    """El nativo escribe todo por el stdout de la libc, en orden de
    programa. Acá SCAR imprime por sys.stdout y la librería C por el stdout
    de la libc: cada cruce de la frontera vacía el lado que deja de
    escribir, para que el orden sea el mismo que en el nativo."""
    for libc in _libc_stdio():
        libc.fflush(None)


class _LibcWindows:
    """Un `extern fn` sin `from` busca en la libc. En Windows no hay
    CDLL(None) ni una sola libc: se busca el símbolo en ucrtbase y después en
    msvcrt (ver _libc_stdio), como lo vería una librería de cualquiera de
    las dos."""

    def __init__(self, libs):
        self._libs = libs

    def __getattr__(self, name):
        for lib in self._libs:
            try:
                return getattr(lib, name)
            except AttributeError:
                continue
        raise AttributeError(name)


_LIBRARY_CACHE = {}  # nombre de lib (o None) -> ctypes.CDLL, para no volver a
                       # abrir el mismo .so si dos extern fn comparten 'from'


def _load_library(libname):
    """None -> símbolos ya cargados en el proceso (ctypes.CDLL(None), cubre
    libc siempre; en la práctica también libm en CPython estándar de Linux,
    porque el propio intérprete de Python ya la linkea para su módulo
    `math` -- pero un `from "m"` explícito no depende de ese detalle, abre
    libm.so directo). Con nombre, usa ctypes.util.find_library() para
    resolver el .so real (maneja el sufijo de versión, ej. libm.so.6);
    si eso falla (sistema sin ldconfig/plataforma rara), cae a 'lib<nombre>.so'
    a secas como último intento, mismo criterio conservador que el resto del
    proyecto: fallar con un mensaje claro en vez de silenciar el problema."""
    if libname in _LIBRARY_CACHE:
        return _LIBRARY_CACHE[libname]
    if libname is None and sys.platform == "win32":
        lib = _LibcWindows(_libc_stdio())
    elif libname is None:
        lib = ctypes.CDLL(None)
    else:
        # primero la de SCAR que compiló install.sh (native/lib/)
        path = (native_libs.local_path(libname)
                or ctypes.util.find_library(libname) or f"lib{libname}.so")
        try:
            lib = ctypes.CDLL(path)
        except OSError as e:
            if "cannot open shared object file" in str(e):
                raise ScarRuntimeError(native_libs.explain_missing(libname))
            raise ScarRuntimeError(
                tr(f"could not load the library '{libname}' (tried as "
                f"'{path}'): {e}",
                    f"no se pudo cargar la librería '{libname}' (intentado como "
                f"'{path}'): {e}")
            )
    _LIBRARY_CACHE[libname] = lib
    return lib


# ---------------- FFI: aislamiento por proceso worker ----------
# (ver ffi_worker.py para el diseño completo y por qué). Esta sección queda deliberadamente chica:
# toda la lógica de compilar y hablar con el worker vive en ffi_worker.py,
# acá solo se conecta con _bind_extern_fn.


def _bind_extern_fn(decl: "ExternFnDecl", extern_types, worker=None, interp=None, structs=None):
    """ExternFnDecl -> callable de Python con argtypes/restype ya fijados.
    decl.abi/tipos ya fueron validados por type_checker.py (FFI_SUPPORTED_TYPES
    o un 'extern type' declarado) antes de que esto corra -- acá no se
    revalida, se confía en eso, a diferencia de codegen/ que sí revalida
    (ver su comentario) porque codegen puede invocarse fuera del flujo de
    `check()`. El intérprete siempre pasa por cli.py, que siempre corre
    `check()` primero.

    `extern_types`: dict nombre -> ExternTypeDecl ya
    poblado por Interpreter.load() al momento en que esto se llama --
    necesario para que _ctype_for() sepa resolver un parámetro/retorno de
    tipo opaco a ctypes.c_void_p en vez de fallar con KeyError contra
    CTYPES_MAP (el bug que esta fase cierra).

    `worker` (ver ffi_worker.py): si no es None, la llamada
    real pasa por el proceso worker aislado de esa librería -- Python
    NUNCA hace dlopen/getattr sobre la librería en su propio proceso en
    ese caso, para que un fallo de esa librería no tenga ninguna chance
    de tocar memoria compartida con el intérprete. Solo se cae al ctypes
    directo de siempre (`lib`/`fn` de más abajo) cuando no hay worker:
    símbolo sin `from` (fuera del alcance del aislamiento, documentado en
    ffi_worker.py) o el worker de esa librería no pudo iniciarse
    (degradado con aviso, ver FfiWorkerPool)."""
    ret_ann = decl.return_type
    wraps_result = ret_ann is not None and ret_ann.name == "Result"
    ret_inner = ret_ann.args[0] if wraps_result else ret_ann
    ret_name = ret_inner.name if ret_inner is not None else "void"
    param_types = [p.type_ann.name for p in decl.params]
    has_cb = FN_MARK in param_types
    structs = structs or {}
    # parámetros/retorno struct por valor (ver _ffi_struct_ctype)
    struct_params = {i: structs[t] for i, t in enumerate(param_types) if t in structs}
    ret_struct = structs.get(ret_name)
    # Un Vec<T> de escalares son dos
    # argumentos de C, T* y int64_t; lo que C cambie vuelve al Vec.
    vec_params = {i: (p.type_ann.args[0].name if p.type_ann.args else "i32")
                  for i, p in enumerate(decl.params) if p.type_ann.name == "Vec"}

    if worker is not None:
        def call_raw(*args):
            try:
                return worker.call(decl.name, args)
            except ScarFfiWorkerError as e:
                raise ScarRuntimeError(str(e))
    else:
        lib = _load_library(decl.library)
        try:
            fn = getattr(lib, decl.name)
        except AttributeError:
            libref = decl.library or "el proceso actual"
            raise ScarRuntimeError(
                tr(f"extern '{decl.name}': symbol not found in {libref!r}",
                    f"extern '{decl.name}': símbolo no encontrado en {libref!r}")
            )
        argtypes = [
            _cfunctype_for(p.type_ann) if p.type_ann.name == FN_MARK
            else _ffi_struct_ctype(struct_params[i]) if i in struct_params
            else ctypes.POINTER(CTYPES_MAP[vec_params[i]]) if i in vec_params
            else _ctype_for(p.type_ann.name, extern_types)
            for i, p in enumerate(decl.params)
        ]
        ret_ctype = (None if ret_name == "void"
                     else _ffi_struct_ctype(ret_struct) if ret_struct is not None
                     else _ctype_for(ret_name, extern_types))
        c_argtypes = []
        for i, t in enumerate(argtypes):
            c_argtypes.append(t)
            if i in vec_params:
                c_argtypes.append(ctypes.c_int64)
        fn.argtypes = c_argtypes
        fn.restype = ret_ctype
        call_raw = fn

    # 'str' es el único tipo de FFI_SUPPORTED_TYPES
    # donde el valor de SCAR (str de Python) y el valor de ctypes (bytes,
    # porque c_char_p no acepta str en Python 3) no son el mismo objeto --
    # i32/f64/bool sí lo son, por eso solo 'str' necesita este wrapper.
    if (worker is None and "str" not in param_types and ret_name != "str" and ret_name != "f32" and ret_name not in _INT_CLASS
            and not wraps_result and not has_cb and not struct_params and ret_struct is None
            and not vec_params):
        return call_raw

    param_anns = [p.type_ann for p in decl.params]

    def _call_with_callbacks(c_args):
        # Los FnValue pasan como trampolín; un panic adentro del
        # callback se re-lanza acá, apenas C devuelve el control.
        c_args = [
            interp._ffi_trampoline(a, ann, argtypes[i]) if ann.name == FN_MARK else a
            for i, (a, ann) in enumerate(zip(c_args, param_anns))
        ]
        state = interp._ffi_cb_state()
        prev = state.error
        state.error = None
        sys.stdout.flush()
        try:
            result = call_raw(*c_args)
        finally:
            _flush_c_stdio()
            error, state.error = state.error, prev
        if error is not None:
            raise error
        return result

    def _expand_vecs(c_args):
        # Cada Vec pasa como un arreglo de ctypes con sus elementos y
        # el largo; después de la llamada, los elementos vuelven al Vec.
        flat, fixes = [], []
        for i, a in enumerate(c_args):
            if i in vec_params:
                elem = vec_params[i]
                arr = (CTYPES_MAP[elem] * max(1, len(a.items)))(*a.items)
                fixes.append((a, arr, elem))
                flat += [arr, len(a.items)]
            else:
                flat.append(a)
        return flat, fixes

    def _restore_vecs(fixes):
        for vec, arr, elem in fixes:
            n = len(vec.items)
            vec.items[:] = [_ffi_from_c(arr[k], elem) for k in range(n)]

    def _wrapper(*args):
        c_args = [
            a.encode("utf-8") if t == "str"
            else _ffi_struct_to_c(a, struct_params[i]) if i in struct_params
            else a
            for i, (a, t) in enumerate(zip(args, param_types))
        ]
        if vec_params and worker is None:
            if has_cb:
                c_args = [
                    interp._ffi_trampoline(a, ann, argtypes[i]) if ann.name == FN_MARK else a
                    for i, (a, ann) in enumerate(zip(c_args, param_anns))
                ]
            flat, fixes = _expand_vecs(c_args)
            if has_cb:
                state = interp._ffi_cb_state()
                prev = state.error
                state.error = None
                sys.stdout.flush()
                try:
                    result = call_raw(*flat)
                finally:
                    _flush_c_stdio()
                    error, state.error = state.error, prev
                if error is not None:
                    _restore_vecs(fixes)
                    raise error
            else:
                result = call_raw(*flat)
            _restore_vecs(fixes)
        else:
            result = _call_with_callbacks(c_args) if has_cb else call_raw(*c_args)
        if ret_struct is not None:
            return _ffi_struct_from_c(result, ret_struct)
        if wraps_result:
            # Mismo criterio que _builtin_file_open(): NULL de C (acá,
            # None de ctypes -- c_void_p/c_char_p lo representan así) se
            # traduce a Err(...), nunca a un handle corrupto silencioso.
            if result is None:
                return Err(tr(f"{decl.name} returned NULL", f"{decl.name} devolvió NULL"))
            if ret_name == "str":
                return Ok(result.decode("utf-8", errors="replace"))
            return Ok(_ffi_from_c(result, ret_name))
        if ret_name in ("i64", "f32"):
            return _ffi_from_c(result, ret_name)  # el valor de C entra con su tipo
        if ret_name != "str":
            return result
        # La regla de la frontera FFI ("ajeno a regiones hasta que se
        # demuestre lo contrario") para el caso de retorno:
        # 'result' es un bytes que ctypes YA copió del char* que devolvió
        # C -- el puntero original de C nunca queda expuesto a Python ni a
        # SCAR, así que no hay nada que liberar ni que retener del lado de
        # SCAR. La excepción explícita de la regla (SCAR se queda con una
        # copia propia) ocurre acá mismo, en este único punto, no por
        # inferencia del compilador.
        if result is None:
            raise ScarRuntimeError(
                tr(f"extern '{decl.name}': returned NULL -- a null return pointer "
                "is not supported yet at the FFI boundary (for a "
                "return that can be NULL, declare Result<str>)",
                    f"extern '{decl.name}': devolvió NULL -- puntero nulo de "
                "retorno todavía no soportado en la frontera FFI (para un "
                "retorno que puede ser NULL, declara Result<str>)")
            )
        return result.decode("utf-8", errors="replace")

    return _wrapper

