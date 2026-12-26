"""Los nombres del usuario nunca llegan crudos al C.

El codegen escribía cada nombre del programa tal cual como identificador de C.
Un nombre válido en SCAR podía chocar con algo de C: una variable `exp` tapaba
la función de libm, `printf` o `exit` chocaban con libc, `FILE`, `stdin` o
`errno` con macros y tipos de stdio, `int` o `double` con palabras clave de C.
Entonces el checker lo aceptaba, el intérprete lo corría y el nativo no
compilaba. Que con `malloc` o `strlen` compilara era suerte: dependía de que el
C generado no llamara a esa función en el mismo bloque.

La regla: antes del codegen, una COPIA del programa recibe un prefijo en cada
nombre que eligió el usuario: una letra por clase de nombre, el largo del
nombre y un guion bajo.

    v   variables, parámetros, variable de `for` y de `while let`   v3_exp
    f   fn y task (menos `main`, que el codegen trata aparte)       f6_printf
    S   structs                                                     S4_FILE
    E   enums                                                       E4_Expr
    c   campos de struct                                            c3_int
    k   tablas constantes                                           k7_VECINOS
    A   arreglos de largo fijo: el largo y el nombre del elemento   A6_f32
    g   fn genéricas                                                g6_memcpy
    G   structs genéricos                                           G4_Caja

Ningún prefijo así coincide con lo que usa el runtime (`scar_`, `__scar_`,
`Vec_`, `Option_`, `TaskContext`) ni con libc. El largo hace que la
codificación aguante sufijos: el codegen arma nombres agregando algo al de un
struct o de un genérico (`S5_Punto_free`, la instancia `G4_Caja_i32`), y
ninguno de esos puede ser el nombre de C de otra cosa del usuario: un struct
`Punto_free` es `S10_Punto_free`, una fn `Caja_i32` es `f8_Caja_i32`. Con un
prefijo fijo (`S_`) sí chocaban: el struct `Option_str` generaba el helper
`S_Option_str_free`, que era el nombre de un struct `Option_str_free`.

No llevan prefijo los builtins, las `extern fn` (son símbolos de una librería
de C y tienen que llamarse exactamente así), los `extern type`, ni los
parámetros de tipo de un genérico (`T`).

El intérprete y las herramientas (LSP, autocompletado) siguen usando el
programa original. Lo que el programa muestra (el print de un struct, el
nombre de una task, el mensaje de un Err de inject_chan, un error de
compilación) pasa por `mostrar()`/`desproteger()`, que devuelven el nombre
original."""
import prelude
from i18n import tr
import copy
import re

from parser import (
    Block, Call, ConstDecl, ConstTable, ExternFnDecl, FieldAccess, FnDecl, ForStmt, Ident, LetStmt,
    Node, Param, StructDecl, StructLit, EnumDecl, EnumNew, EnumTag, EnumPayload,
)
from type_checker import BUILTIN_NAMES
from types_ import TypeAnn

ARRAY, TABLE = "A", "k"
VAR, FN, STRUCT, CAMPO, FN_GENERICA, STRUCT_GENERICO, ENUM = "v", "f", "S", "c", "g", "G", "E"

# fn que el codegen reconoce por su nombre: no se renombra.
_FN_NO_PREFIX = frozenset({"main"})


def c_name_of(kind, name):
    """Módulos: un nombre de módulo (`gui.button`) no es un
    identificador de C; se escribe `f3mgui_5_boton`: después del largo del
    módulo va una `m` (en un nombre sin módulo, después de los dígitos viene
    siempre `_`), así que no puede coincidir con ningún otro."""
    # Each part before the last one goes as `<length>m<part>_`, so a method of a
    # type of a module (`geo.Punto.largo`, Paso 6c.3) is `f3mgeo_5mPunto_5_largo`;
    # with one dot it is the name above, and without dots `f5_boton`.
    parts = name.split(".")
    return kind + "".join(f"{len(p)}m{p}_" for p in parts[:-1]) + f"{len(parts[-1])}_{parts[-1]}"


_RE_C_PART = re.compile(r"(\d+)(m|_)")


class CNames:
    """Lo que hizo proteger(): el nombre original de cada nombre de C."""

    def __init__(self):
        self.originals = {}   # nombre en C -> nombre del usuario

    def record(self, c_name, original):
        self.originals[c_name] = original
        return c_name

    def _split(self, w):
        """`G4_Caja_i32` -> ("Caja", "_i32") si empieza con un nombre de C
        del usuario; None si no."""
        # `f5_boton`, `f3mgui_5_boton` or `f3mgeo_5mPunto_5_largo` (see c_name_of):
        # parts `<length>m<part>_` and then the last one, `<length>_<part>`
        if w and w[0] == ARRAY:
            # `A4_S5_Punto`: el nombre conocido más largo con el que empieza
            base = max((n for n in self.originals if n[0] == ARRAY and (w == n or w.startswith(n + "_"))),
                       key=len, default=None)
            return None if base is None else (self.originals[base], w[len(base):])
        if not w or w[0] not in "vfScgGEk":
            return None
        pos = 1
        while True:
            m = _RE_C_PART.match(w, pos)
            if m is None:
                return None
            end = m.end() + int(m.group(1))
            if m.group(2) == "_":
                base = w[:end]
                break
            if w[end:end + 1] != "_":
                return None
            pos = end + 1
        if base not in self.originals:
            return None
        return self.originals[base], w[len(base):]

    def display(self, c_name):
        """El nombre que vio el usuario. Una instancia de un struct genérico
        (`G4_Caja_i32`) se muestra con el nombre del genérico (`Caja`), como
        en el intérprete."""
        parts = self._split(c_name)
        return c_name if parts is None else parts[0]

    _RE_PALABRA = re.compile(r"\b[A-Za-z_]\w*\b")

    def unprotect(self, text):
        """Devuelve un mensaje (p. ej. un error de compilación) con los
        nombres del usuario como los escribió (una instancia, `Caja_i32`)."""
        def change(m):
            parts = self._split(m.group(0))
            return m.group(0) if parts is None else parts[0] + parts[1]
        return self._RE_PALABRA.sub(change, text)


def protect(program):
    """Devuelve (copia del programa con los nombres protegidos, Nombres)."""
    prog = copy.deepcopy(program)
    names = CNames()
    # nombre del usuario -> clase
    structs = {it.name: STRUCT_GENERICO if it.type_params else STRUCT
               for it in prog.items if isinstance(it, StructDecl)}
    # un enum es un tipo como un struct, con su propia clase de nombre
    structs.update({it.name: ENUM for it in prog.items if isinstance(it, EnumDecl)})
    fns = {it.name: FN_GENERICA if it.type_params else FN
           for it in prog.items
           if isinstance(it, FnDecl) and it.name not in _FN_NO_PREFIX}
    externs = {it.name for it in prog.items if isinstance(it, ExternFnDecl)}
    r = _Renamer(names, structs, fns, externs)
    r.arrays = {it.name: it.array for it in prog.items if isinstance(it, StructDecl) and it.array is not None}
    for item in prog.items:
        r.item(item)
    return prog, names


class _Renamer:
    def __init__(self, names, structs, fns, externs):
        self.n = names
        self.structs = structs
        self.fns = fns
        self.externs = externs
        self.arrays = {}           # nombre de cada Array<T, N> -> (elemento, largo)
        self.seen_set = set()      # id() de TypeAnn ya renombrados (pueden estar compartidos)
        self.scopes = []

    # -- nombres --
    def _c(self, kind, name):
        return self.n.record(c_name_of(kind, name), name)

    def var(self, name):
        return self._c(VAR, name)

    def fn(self, name):
        if name in _FN_NO_PREFIX:
            return name
        return self._c(self.fns[name], name)

    def struct(self, name):
        if name in self.arrays:
            elem, n = self.arrays[name]
            c_elem = self.struct(elem.name) if elem.name in self.structs else elem.name
            return self.n.record(f"{ARRAY}{n}_{c_elem}", name)
        return self._c(self.structs[name], name)

    def field_c(self, name):
        return self._c(CAMPO, name)

    def rename_type(self, ty):
        if not isinstance(ty, TypeAnn) or id(ty) in self.seen_set:
            return
        self.seen_set.add(id(ty))
        if ty.name in self.structs:
            ty.name = self.struct(ty.name)
        if ty.name == "Task" and len(ty.args) >= 2:
            # Task<T, tarea> escrito a mano (Option<Task<i32, t>>): el segundo
            # argumento nombra la tarea, que se renombra como una fn (igual
            # que el tipo que arma spawn), no como un struct.
            name = ty.args[1]
            if isinstance(name, TypeAnn) and id(name) not in self.seen_set:
                self.seen_set.add(id(name))
                if name.name in self.fns:
                    name.name = self.fn(name.name)
            self.rename_type(ty.args[0])
            return
        for a in ty.args:
            self.rename_type(a)

    # -- scopes --
    def declare_local(self, name):
        self.scopes[-1].add(name)
        return self.var(name)

    def is_local(self, name):
        return any(name in s for s in self.scopes)

    def ident(self, node):
        """Una referencia: la variable más cercana, si no una fn del usuario;
        si no es ninguna de las dos (builtin, extern fn), queda igual."""
        if self.is_local(node.name):
            node.name = self.var(node.name)
        elif node.name in self.fns:
            node.name = self.fn(node.name)

    def callee(self, node):
        """`nombre(...)`. A diferencia de una referencia, una variable solo
        gana si es de tipo fn: `let exp = 2.0` y después `exp(1.0)` llama al
        builtin (type_checker, Call). El checker marca ese caso con
        `es_valor_fn`; sin la marca (un AST que no pasó por el checker) una
        variable gana solo si el nombre no es de ninguna función."""
        if not isinstance(node, Ident):
            self.expr(node)
        elif getattr(node, "is_fn_value", False):
            node.name = self.var(node.name)
        elif node.name in self.fns:
            node.name = self.fn(node.name)
        elif self.is_local(node.name) and node.name not in self.externs \
                and node.name not in BUILTIN_NAMES:
            node.name = self.var(node.name)

    # -- recorrido --
    def item(self, item):
        if isinstance(item, ConstDecl):
            item.name = self._c(TABLE, item.name)
            self.rename_type(item.declared_type)
            return
        if isinstance(item, StructDecl):
            item.name = self.struct(item.name)
            if item.array is not None:
                elem, n = item.array
                item.array = (TypeAnn(self.struct(elem.name) if elem.name in self.structs else elem.name), n)
            new = []
            for fname, fty in item.fields:
                self.rename_type(fty)
                new.append((self.field_c(fname), fty))
            item.fields = new
        elif isinstance(item, EnumDecl):
            # las variantes no son identificadores de C (se muestran en el
            # print tal cual); sus constructoras son fn y se renombran como fn
            item.name = self.struct(item.name)
            for v in item.variants:
                for t in v.types:
                    self.rename_type(t)
            item.enum_variants = [(v, list(ts)) for v, ts in item.enum_variants]
            for _, ts in item.enum_variants:
                for t in ts:
                    self.rename_type(t)
        elif isinstance(item, FnDecl):
            item.name = self.fn(item.name)
            self.rename_type(item.return_type)
            for t in item.accepts:
                self.rename_type(t)
            self.scopes = [set()]
            for p in item.params:
                self.rename_type(p.type_ann)
                p.name = self.declare_local(p.name)
            self.rename_block(item.body, new_scope=False)
            self.scopes = []
        elif isinstance(item, ExternFnDecl):
            # el nombre es el símbolo de C; los parámetros no se usan como
            # identificadores en ningún cuerpo, pero sus tipos sí pueden ser
            # structs del usuario
            for p in item.params:
                self.rename_type(p.type_ann)
            self.rename_type(item.return_type)
        else:
            self.generic(item)

    def rename_block(self, block, new_scope=True):
        if new_scope:
            self.scopes.append(set())
        for st in block.stmts:
            self.stmt(st)
        if new_scope:
            self.scopes.pop()

    def stmt(self, st):
        if isinstance(st, LetStmt):
            # el lado derecho se resuelve ANTES de declarar el nombre:
            # `let x = x + 1` lee la x de afuera
            self.expr(st.expr)
            self.rename_type(st.declared_type)
            st.name = self.declare_local(st.name)
        elif isinstance(st, ForStmt):
            self.expr(st.start)
            self.expr(st.end)
            self.scopes.append(set())
            st.var = self.declare_local(st.var)
            self.rename_block(st.body)
            self.scopes.pop()
        elif isinstance(st, Block):
            self.rename_block(st)
        else:
            self.generic(st)

    def expr(self, e):
        if isinstance(e, ConstTable):
            e.name = self._c(TABLE, e.name)
        elif isinstance(e, Ident):
            self.ident(e)
        elif isinstance(e, StructLit):
            if e.name in self.structs:
                e.name = self.struct(e.name)
            e.fields = {self.field_c(k): v for k, v in e.fields.items()}
            for v in e.fields.values():
                self.expr(v)
        elif isinstance(e, FieldAccess):
            self.expr(e.obj)
            e.field = self.field_c(e.field)
        elif isinstance(e, (EnumNew, EnumTag, EnumPayload)):
            if e.enum not in prelude.PRELUDE_ENUMS:
                # (Option and Result keep their names: the C has always called
                # their instances Option_T / Result_T)
                e.enum = self.struct(e.enum)
            self.generic(e, skip=("enum",))
        elif isinstance(e, Call):
            self.callee(e.callee)
            for a in e.args:
                self.expr(a)
            self.generic(e, skip=("callee", "args"))
        else:
            self.generic(e)

    def generic(self, node, skip=()):
        """Cualquier otro nodo: recorre sus atributos (sub-nodos, bloques,
        listas, tipos) sin cambiar nada propio."""
        for k, v in vars(node).items():
            if k in skip:
                continue
            self._value(v)

    def _value(self, v):
        if isinstance(v, Block):
            self.rename_block(v)
        elif isinstance(v, (LetStmt, ForStmt)):
            self.stmt(v)
        elif isinstance(v, Node):
            if isinstance(v, (Param, FnDecl, StructDecl)):
                raise AssertionError(tr(f"nombres_c: {type(v).__name__} in an unexpected place",
                    f"nombres_c: {type(v).__name__} en un lugar inesperado"))
            # una sentencia sin nombre propio (if, while, return, asignación,
            # expresión) o una expresión: mismo trato
            self.expr(v) if not _is_stmt(v) else self.generic(v)
        elif isinstance(v, TypeAnn):
            self.rename_type(v)
        elif isinstance(v, (list, tuple)):
            for x in v:
                self._value(x)
        elif isinstance(v, dict):
            for x in v.values():
                self._value(x)


def _is_stmt(node):
    from parser import AssignStmt, ExprStmt, IfStmt, ReturnStmt, WhileStmt
    return isinstance(node, (AssignStmt, ExprStmt, IfStmt, ReturnStmt, WhileStmt))
