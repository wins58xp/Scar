"""`enum` y `match`: lo que se valida y se baja antes del checker.

Un enum es un tipo propio en todas las capas: el checker, la propiedad, el intérprete y el generador
saben qué es. En el binario es una unión con tag: solo existen los datos de la
variante activa. Acá

    enum Forma {
        Circulo(f64)
        Rect(f64, f64)
        Nada
    }

queda como está (EnumDecl, con `enum_variantes`), y se le agrega una fn
constructora por variante que arma el valor con EnumNuevo:

    fn Circulo(dato1: f64) -> Forma { return EnumNuevo(Forma, Circulo, 0, [dato1]) }
    fn Rect(dato1: f64, dato2: f64) -> Forma { ... }
    fn Nada() -> Forma { ... }

Una llamada a una variante (`Rect(3.0, 4.0)`, y `Nada` suelto) se baja
directo a EnumNuevo, como un struct literal: cada dato entra al valor con la
regla de un campo. La fn constructora queda para usar la variante como un
valor fn. `match f { Circulo(r) => A  Rect(w, h) => B  _ => C }` se baja a
probar la variante (EnumTag) y leer sus datos (EnumDato):

    if EnumTag(f) == 0 { let r = EnumDato(f, Circulo, 0) A }
    else if EnumTag(f) == 1 { let w = EnumDato(f, Rect, 0) let h = EnumDato(f, Rect, 1) B }
    else { C }

con el valor de `f` en una variable propia cuando no es un lugar (una llamada,
por ejemplo), para evaluarlo una sola vez. Un `match` que da un valor va en
tres lugares: `return match` (un `return` por brazo), `x = match` (una
asignación por brazo) y `let x: T = match` (una variable temporal de tipo T,
una asignación por brazo y `let x = temporal`). Un dato del brazo es una
variable propia: un str se copia (la misma regla que `let s = x.campo`); un
dato compuesto (struct, enum, Vec, Map, Option, Result) es una vista de
adentro del valor, sin copiar, y llevárselo deja movido al valor del match
(paso 2b, ver _ligaduras).

Lo propio del enum se resuelve acá o en el checker, con errores que hablan
de enums:
  - acá: variantes desconocidas o repetidas, cantidad de datos de cada
    patrón y de cada llamada a una variante, `_` que no va último,
    exhaustividad (falta una variante y no hay `_`), nombres que chocan,
    tipos de dato no soportados, un match que da valor en un lugar donde
    todavía no se puede;
  - en el checker: que el valor del match sea del enum de sus brazos, que
    nadie lea campos de un enum, lo construya con `{ }` ni lo compare con `==`,
    y que se pueda construir (un enum recursivo necesita una variante que
    corte la cadena: _check_structs_buildable, paso 2c).

Si acá aparece un error, check() devuelve solo estos errores y no corre el
resto del checker (como un error de sintaxis): seguir con un programa a medio
bajar daría errores de más, que confunden.
"""

from i18n import tr
import copy

import slices
import prelude

from parser import (
    AssignStmt, BinOp, Block, BoolLit, BreakStmt, Call, EnumDecl, EnumNew, EnumTag, EnumPayload,
    ExprStmt, IndexExpr,
    FieldAccess, FnDecl, ForStmt, Ident, IfExpr, IfStmt, LetStmt, MatchExpr, Node,
    NumLit, Param, ReturnStmt, StrLit, StructDecl, StructLit, WhileLetStmt, WhileStmt,
    MatchArm, Pattern, PrintExpr,
    ExternFnDecl, ExternTypeDecl,
)
from types_ import INTEGER_TYPES, SCALAR_TYPES_STR, FLOAT_TYPES  # familias de tipos (types_.py)
from types_ import TypeAnn

# los patrones de un match sobre Option o Result
# Los contenedores que pueden ir como dato de una variante (paso 2b): sus
# argumentos siguen la misma regla. Lo demás (Chan, Task, File, Socket...,
# un struct genérico) todavía no.
PAYLOAD_CONTAINERS = ("Vec", "Map", "Option", "Result")
_POSITION_ATTRS = ("line", "col", "source_file")



def _subst(t, binds):
    """`t` con cada parámetro de tipo de `binds` reemplazado (Vec<T> -> Vec<i32>)."""
    if not binds:
        return t
    if t.name in binds and not t.args:
        return binds[t.name]
    if t.args:
        return TypeAnn(t.name, [_subst(a, binds) for a in t.args])
    return t

class EnumError(Exception):
    """Un error de enum/match. check() lo entrega como un error de tipo."""
    def __init__(self, msg, line=None, col=None, file=None):
        self.msg = msg
        self.line = line
        self.col = col
        self.source_file = file
        loc = tr(f" (line {line})",
            f" (línea {line})") if line else ""
        super().__init__(f"{msg}{loc}")


def _payloads(n, es=True):
    if es:
        return "un dato" if n == 1 else f"{n} datos"
    return "one value" if n == 1 else f"{n} values"


def _types_of(kinds):
    return ", ".join(repr(t) for t in kinds)


def _pos(node, src):
    node.line = getattr(src, "line", None)
    node.col = getattr(src, "col", None)
    node.source_file = getattr(src, "source_file", None)
    return node


def is_place(e):
    """`x`, `x.a`, `x.a.b`, y un elemento de un Vec con un índice simple (`v[i]`,
    `x.vs[0]`, el `x` de un `for x in v`; pieza 4): se puede leer varias veces
    sin efectos."""
    if isinstance(e, Ident):
        return True
    if isinstance(e, IndexExpr):
        return isinstance(e.index, (Ident, NumLit)) and is_place(e.obj)
    return isinstance(e, FieldAccess) and is_place(e.obj)


def _is_element(e):
    """¿El lugar pasa por un elemento de un Vec (`v[i]`, `v[i].a`)?"""
    while isinstance(e, (FieldAccess, IndexExpr)):
        if isinstance(e, IndexExpr):
            return True
        e = e.obj
    return False


def _root(e):
    while isinstance(e, (FieldAccess, IndexExpr)):
        e = e.obj
    return e.name


def _same_place(a, b):
    if isinstance(a, Ident) and isinstance(b, Ident):
        return a.name == b.name
    if isinstance(a, FieldAccess) and isinstance(b, FieldAccess):
        return a.field == b.field and _same_place(a.obj, b.obj)
    return False


def _is_panic(e):
    return isinstance(e, Call) and isinstance(e.callee, Ident) and e.callee.name == "panic"


def default_value(t, src, structs, enums, enum_type_params, depth=0, path=frozenset()):
    """A value of type t, any one (to fill the data of the other variants, and
    the temporary of `let x: T = match` or of an if that gives a value: it is
    overwritten in the branch that runs). None if t has none that can be
    written. `structs`: name -> StructDecl; `enums`: name -> [(variant,
    [TypeAnn])]; `enum_type_params`: name -> [T, ...]. The one function for
    enum_match and if_expr."""
    if depth > 8:
        return None
    n = t.name
    if n in INTEGER_TYPES:
        return _pos(NumLit(0), src)  # en un lugar i64, el checker lo amplía
    if n in FLOAT_TYPES:
        return _pos(NumLit(0.0), src)  # en un lugar f32, el checker lo marca f32
    if n == "bool":
        return _pos(BoolLit(False), src)
    if n == "str":
        return _pos(StrLit(""), src)
    if n in enums and len(t.args) == len(enum_type_params.get(n, ())):
        # la primera variante que se pueda escribir sin volver a pedir un
        # tipo que ya se está armando: en un enum recursivo (2c) la primera
        # puede pedir otro del mismo enum (`Suma(Expr, Expr)`). En un enum
        # genérico (pieza 3), con sus T ya reemplazados (`Quizas<i32>`).
        if n in path:
            return None
        binds = dict(zip(enum_type_params.get(n, ()), t.args))
        for v, kinds in enums[n]:
            args = [default_value(_subst(x, binds), src, structs, enums, enum_type_params,
                                       depth + 1, path | {n})
                    for x in kinds]
            if all(a is not None for a in args):
                return _pos(Call(_pos(Ident(v), src), args), src)
        return None
    if n == "Option":
        return _pos(EnumNew("Option", "None", prelude.tag("Option", "None"), []), src)
    if n == "Result":
        if not t.args:
            return None
        d = default_value(t.args[0], src, structs, enums, enum_type_params, depth + 1, path)
        return None if d is None else _pos(EnumNew("Result", "Ok", prelude.tag("Result", "Ok"), [d]), src)
    if n == "Vec" or n == "Map":
        return _pos(Call(_pos(Ident("vec_new" if n == "Vec" else "map_new"), src), []), src)
    if n in structs and not t.args and not structs[n].type_params:
        if n in path:
            return None
        if structs[n].array is not None:
            return _pos(Call(_pos(Ident("array_new"), src), []), src)
        fields = {}
        for fname, ftype in structs[n].fields:
            d = default_value(ftype, src, structs, enums, enum_type_params, depth + 1, path | {n})
            if d is None:
                return None
            fields[fname] = d
        return _pos(StructLit(n, fields), src)
    return None


def has_enums(program):
    """True si el programa usa enum o match (si no, bajar_enums no toca nada)."""
    stack = [program]
    while stack:
        n = stack.pop()
        if isinstance(n, (EnumDecl, MatchExpr)):
            return True
        if isinstance(n, Node):
            for k, v in vars(n).items():
                if k not in _POSITION_ATTRS:
                    stack.append(v)
        elif isinstance(n, (list, tuple)):
            stack.extend(n)
        elif isinstance(n, dict):
            stack.extend(n.values())
    return False


class _Lowering:
    def __init__(self, program, names_builtin):
        self.program = program
        self.builtins = names_builtin
        self.error_list = []
        self.enums = {}          # nombre -> [(variante, [TypeAnn])]
        self.variant_names = {}      # variante -> (enum, índice, [TypeAnn])
        self.enum_type_params = {}   # nombre -> [T, ...] (pieza 3; [] si no es genérico)
        # The prelude enums (Option, Result): their variants are matched like
        # those of any enum (step 6c.2), but they are not the program's own
        # enums (self.enums), which other rules look at.
        self.prelude_enums = {name: [(v.name, list(v.types)) for v in decl.variants]
                              for name, decl in prelude.PRELUDE_ENUMS.items()}
        self.prelude_params = {name: list(decl.type_params)
                               for name, decl in prelude.PRELUDE_ENUMS.items()}
        for name, variants in self.prelude_enums.items():
            for idx, (v, kinds) in enumerate(variants):
                self.variant_names[v] = (name, idx, kinds)
        self.structs = {}        # nombre -> StructDecl del usuario
        self.used = set()
        self.n_temp = 0

    # ---------- errores y nombres ----------
    def _err(self, msg, node):
        self.error_list.append(EnumError(msg, getattr(node, "line", None), getattr(node, "col", None),
                                      getattr(node, "source_file", None)))

    def _collect_names(self):
        """Todos los nombres del programa, para que un temporal nunca choque."""
        stack = [self.program]
        while stack:
            n = stack.pop()
            if isinstance(n, Node):
                for k, v in vars(n).items():
                    if k in _POSITION_ATTRS:
                        continue
                    if isinstance(v, str):
                        self.used.add(v)
                    else:
                        stack.append(v)
            elif isinstance(n, (list, tuple)):
                stack.extend(n)
            elif isinstance(n, dict):
                self.used.update(k for k in n if isinstance(k, str))
                stack.extend(n.values())
            elif isinstance(n, str):
                self.used.add(n)

    def _temp(self):
        while True:
            self.n_temp += 1
            name = f"match_{self.n_temp}"
            if name not in self.used:
                self.used.add(name)
                return name

    # ---------- declaraciones ----------
    def run_pass(self):
        self._collect_names()
        globals_ = {}
        for it in self.program.items:
            name = getattr(it, "name", None)
            if name is not None and not isinstance(it, EnumDecl):
                globals_[name] = it
            if isinstance(it, StructDecl):
                self.structs[it.name] = it
        reserved_types = set(SCALAR_TYPES_STR) | {"void", "Vec", "Map", "Option",
                            "Result", "Chan", "File", "Socket", "Listener", "Pipe"}
        # Some, None, Ok y Err son variantes (de Option y Result) desde el Paso 7b,
        # no palabras reservadas: una fn, un struct o un enum con ese nombre choca
        # con ellas, la misma regla que una variante de un enum del programa
        for it in self.program.items:
            name = getattr(it, "name", None)
            if (name in self.variant_names and self.variant_names[name][0] in self.prelude_enums
                    and getattr(it, "method_of", None) is None):
                self._err(tr(f"'{name}' is a variant of the enum '{self.variant_names[name][0]}' "
                          f"and clashes with this name: choose another one",
                    f"'{name}' es una variante del enum '{self.variant_names[name][0]}' "
                          f"y choca con este nombre: elige otro"), it)
        for it in self.program.items:
            if not isinstance(it, EnumDecl):
                continue
            if it.name in globals_ or it.name in self.enums or it.name in reserved_types:
                self._err(tr(f"the name '{it.name}' is already in use: the enum needs another one",
                    f"el nombre '{it.name}' ya está en uso: el enum necesita otro"), it)
                continue
            if not it.variants:
                self._err(tr(f"the enum '{it.name}' has no variants",
                    f"el enum '{it.name}' no tiene variantes"), it)
                continue
            variants = []
            for idx, v in enumerate(it.variants):
                if not v.name.split(".")[-1][0].isupper():  # gui.Rojo (módulos)
                    self._err(tr(f"the variant '{v.name}' must start with an uppercase letter "
                              f"(like a type: that way it is not confused with a variable)",
                        f"la variante '{v.name}' tiene que empezar con mayúscula "
                              f"(como un tipo: así no se confunde con una variable)"), v)
                if v.name in self.variant_names:
                    other = self.variant_names[v.name][0]
                    if other == it.name:
                        self._err(tr(f"the variant '{v.name}' appears twice in the enum '{it.name}'",
                            f"la variante '{v.name}' está dos veces en el enum '{it.name}'"), v)
                    else:
                        self._err(tr(f"the variant '{v.name}' already belongs to the enum '{other}': "
                                  f"variants are written without the enum name, so "
                                  f"they cannot repeat across enums",
                            f"la variante '{v.name}' ya es del enum '{other}': las "
                                  f"variantes se escriben sin el nombre del enum, así que "
                                  f"no se pueden repetir entre enums"), v)
                    continue
                if v.name in globals_ or v.name in self.builtins or v.name in self.enums:
                    self._err(tr(f"the variant '{v.name}' clashes with another name in the program "
                              f"(an fn, a struct or a builtin): choose another one",
                        f"la variante '{v.name}' choca con otro nombre del programa "
                              f"(una fn, un struct o un builtin): elige otro"), v)
                    continue
                for t in v.types:
                    bad = self._unsupported_type(t)
                    if bad is not None:
                        self._err(tr(f"the variant '{v.name}' carries data of type '{t!r}': "
                                  f"{bad}",
                            f"la variante '{v.name}' lleva un dato de tipo '{t!r}': "
                                  f"{bad}"), v)
                self.variant_names[v.name] = (it.name, idx, list(v.types))
                variants.append((v.name, list(v.types)))
            self.enums[it.name] = variants
            self.enum_type_params[it.name] = list(it.type_params)

        # Cada enum queda en su lugar, con sus constructoras justo después
        # (los backends ordenan las declaraciones de tipos por lo que cada una
        # pide).
        items = []
        for it in self.program.items:
            if isinstance(it, EnumDecl):
                if it.name in self.enums:
                    items.extend(self._enum_and_constructors(it))
            else:
                items.append(it)
        self.program.items = items

        for it in self.program.items:
            if isinstance(it, FnDecl):
                for p in it.params:
                    self._local_name(p.name, p)
                if getattr(it, "is_variant", False):
                    continue
                self._slice_block(it.body)
        return self.error_list

    def _unsupported_type(self, t):
        """Por qué `t` no puede ser todavía el dato de una variante, o None si
        puede: un escalar, str, un struct del usuario sin parámetros de tipo,
        otro enum, o Vec/Map/Option/Result de eso. Un tipo que no existe lo
        avisa el checker (tipo desconocido)."""
        n = t.name
        if n in SCALAR_TYPES_STR:
            return None if not t.args else tr(f"'{n}' takes no type parameters",
                f"'{n}' no lleva parámetros de tipo")
        if n in PAYLOAD_CONTAINERS:
            for a in t.args:
                r = self._unsupported_type(a)
                if r is not None:
                    return r
            return None
        if n in self.structs:
            # también un struct genérico (pieza 3): `Caja<T>` o `Caja<i32>`
            for a in t.args:
                r = self._unsupported_type(a)
                if r is not None:
                    return r
            return None
        if n in ("Chan", "Task", "File", "Pipe", "Socket", "Listener", "Shared", "Gpu", "GpuVec", "fn"):
            return (tr(f"for now the data of a variant are numbers, bool, str, "
                    f"structs, other enums and Vec, Map, Option or Result of those (a "
                    f"'{n}' is not)",
                f"por ahora los datos de una variante son números, bool, str, "
                    f"structs, otros enums y Vec, Map, Option o Result de eso (un "
                    f"'{n}' no)"))
        return None   # otro enum, o un nombre que el checker revisa

    def _variants(self, enum):
        """[(variant, [types])] of an enum of the program or of the prelude."""
        return self.enums[enum] if enum in self.enums else self.prelude_enums[enum]

    def _type_params(self, enum):
        return self.enum_type_params.get(enum) or self.prelude_params.get(enum, [])

    def _default_value(self, t, src, depth=0, path=frozenset()):
        """Un valor cualquiera de tipo t (ver default_value)."""
        return default_value(t, src, self.structs, self.enums, self.enum_type_params, depth, path)

    def _enum_and_constructors(self, e):
        """El enum queda como tipo propio (EnumDecl, con `enum_variantes`: los
        nombres y tipos de los datos de cada variante, que miran el checker y
        los backends) y una fn constructora por variante que arma el valor con
        EnumNuevo: `Rect(3.0, 4.0)` es una llamada a esa fn."""
        e.enum_variants = [(v.name, list(v.types)) for v in e.variants]
        out = [e]
        # un enum genérico (pieza 3): cada constructora es una fn genérica con
        # los mismos T (`fn Algo<T>(dato1: T) -> Quizas<T>`)
        own_ty = TypeAnn(e.name, [TypeAnn(p) for p in e.type_params])
        for idx, v in enumerate(e.variants):
            params = []
            args = []
            for j, t in enumerate(v.types):
                pname = f"dato{j + 1}"
                params.append(_pos(Param(pname, t), v))
                args.append(_pos(Ident(pname), v))
            fresh = _pos(EnumNew(e.name, v.name, idx, args), v)
            body = _pos(Block([_pos(ReturnStmt(fresh), v)]), v)
            fn = _pos(FnDecl(v.name, params, body, False, own_ty,
                             type_params=list(e.type_params),
                             type_bounds=dict(e.type_bounds)), v)
            fn.is_variant = e.name
            out.append(fn)
        return out

    def _local_name(self, name, node):
        if name in self.variant_names:
            self._err(tr(f"'{name}' is a variant of the enum '{self.variant_names[name][0]}': "
                      f"a variable cannot have that name",
                f"'{name}' es una variante del enum '{self.variant_names[name][0]}': "
                      f"una variable no puede llamarse así"), node)

    # ---------- sentencias ----------
    def _slice_block(self, block):
        new = []
        for st in block.stmts:
            new.extend(self._statement(st))
        block.stmts = new

    def _statement(self, st):
        if isinstance(st, LetStmt):
            self._local_name(st.name, st)
            if isinstance(st.expr, MatchExpr):
                return self._match_let(st)
            st.expr = self._expr(st.expr)
            return [st]
        if isinstance(st, AssignStmt):
            st.target = self._expr(st.target)
            if isinstance(st.expr, MatchExpr):
                return self._match(st.expr, ("asignar", st.target, st))
            st.expr = self._expr(st.expr)
            return [st]
        if isinstance(st, ReturnStmt):
            if isinstance(st.expr, MatchExpr):
                return self._match(st.expr, ("return",))
            if st.expr is not None:
                st.expr = self._expr(st.expr)
            return [st]
        if isinstance(st, ExprStmt):
            if isinstance(st.expr, MatchExpr) and st.expr.is_statement:
                return self._match(st.expr, ("sentencia",))
            st.expr = self._expr(st.expr)
            return [st]
        if isinstance(st, IfStmt):
            st.cond = self._expr(st.cond)
            self._slice_block(st.then_block)
            if st.else_block is not None:
                self._slice_block(st.else_block)
            return [st]
        if isinstance(st, WhileStmt):
            st.cond = self._expr(st.cond)
            self._slice_block(st.body)
            return [st]
        if isinstance(st, WhileLetStmt):
            # Paso 6d.1: `while let Some(x) = e { body }` is
            #     while true { match e { Some(x) => { body }  _ => { break } } }
            # with the rules of the match of any enum (a view, taking the data
            # out, a copy if the body names the value). `e` is worked out on
            # every turn; `break` and `continue` in the body are the while's.
            self._local_name(st.pattern, st)
            bind = _pos(Ident(st.pattern), st)
            some = _pos(MatchArm(_pos(Pattern("Some", [bind]), st), st.body), st)
            some.from_while_let = True   # (the messages say 'while let')
            leave = _pos(MatchArm(_pos(Pattern("_", None), st),
                                  _pos(Block([_pos(BreakStmt(), st)]), st)), st)
            m = _pos(MatchExpr(st.expr, [some, leave], is_statement=True), st)
            loop = _pos(WhileStmt(_pos(BoolLit(True), st),
                                  _pos(Block([_pos(ExprStmt(m), st)]), st)), st)
            return self._statement(loop)
        if isinstance(st, ForStmt):
            self._local_name(st.var, st)
            st.start = self._expr(st.start)
            st.end = self._expr(st.end)
            self._slice_block(st.body)
            return [st]
        if isinstance(st, BreakStmt):
            return [st]
        return [st]

    # ---------- expresiones ----------
    def _expr(self, e):
        if isinstance(e, MatchExpr):
            return self._match_as_if(e)
        if isinstance(e, Ident):
            if e.name in self.variant_names:
                enum, idx, kinds = self.variant_names[e.name]
                if kinds:
                    self._err(tr(f"the variant '{e.name}' carries {_payloads(len(kinds), False)} "
                              f"({_types_of(kinds)}): it is written {e.name}(...)",
                        f"la variante '{e.name}' lleva {_payloads(len(kinds))} "
                              f"({_types_of(kinds)}): se escribe {e.name}(...)"), e)
                    return e
                return _pos(EnumNew(enum, e.name, idx, []), e)
            return e
        if isinstance(e, Call) and isinstance(e.callee, Ident):
            v = self.variant_names.get(e.callee.name)
            if v is not None and not v[2]:
                self._err(tr(f"the variant '{e.callee.name}' carries no data: it is written without "
                          f"parentheses ({e.callee.name})",
                    f"la variante '{e.callee.name}' no lleva datos: se escribe sin "
                          f"paréntesis ({e.callee.name})"), e)
            e.args = [self._expr(a) for a in e.args]
            if v is not None and v[2]:
                enum, idx, kinds = v
                if len(e.args) != len(kinds):
                    self._err(tr(f"the variant '{e.callee.name}' carries {_payloads(len(kinds), False)} "
                              f"({_types_of(kinds)}) and it was "
                              f"{'given' if len(e.args) == 1 else 'given'} {len(e.args)}",
                        f"la variante '{e.callee.name}' lleva {_payloads(len(kinds))} "
                              f"({_types_of(kinds)}) y se le "
                              f"{'dio' if len(e.args) == 1 else 'dieron'} {len(e.args)}"), e)
                    return e
                # `Rect(a, b)` arma el valor ahí mismo (EnumNuevo), como un struct
                # literal: cada dato entra con la regla de un campo, sin pasar por
                # los parámetros de la fn constructora (que copiaban un Option o un
                # Result recién armado en vez de quedárselo). La fn constructora
                # queda para usar la variante como un valor fn.
                return _pos(EnumNew(enum, e.callee.name, idx, e.args), e)
            return e
        if isinstance(e, StructLit):
            for k in list(e.fields):
                e.fields[k] = self._expr(e.fields[k])
            return e
        if isinstance(e, Node):
            for k, v in list(vars(e).items()):
                if k in _POSITION_ATTRS:
                    continue
                if isinstance(v, Node):
                    setattr(e, k, self._expr(v))
                elif isinstance(v, list):
                    setattr(e, k, [self._expr(x) if isinstance(x, Node) else x for x in v])
            return e
        return e

    # ---------- match ----------
    def _arms(self, m):
        """Valida los brazos. Devuelve (enum, [(brazo, índice o None si es '_')])
        o None si hubo un error."""
        enum = None
        seen = {}
        output = []
        ok = True
        for i, arm in enumerate(m.arms):
            p = arm.pattern
            if p.name == "_":
                if p.binds is not None:
                    self._err(tr("'_' carries no data: it is the arm for all the variants "
                              "that were not named",
                        "'_' no lleva datos: es el brazo para todas las variantes "
                              "que no se nombraron"), p)
                    ok = False
                if i != len(m.arms) - 1:
                    self._err(tr("the '_' arm must be the last one: the ones after it would "
                              "never be reached",
                        "el brazo '_' tiene que ser el último: los que siguen no se "
                              "alcanzarían nunca"), p)
                    ok = False
                output.append((arm, None))
                continue
            if p.name not in self.variant_names:
                self._err(tr(f"'{p.name}' is not a variant of any enum",
                    f"'{p.name}' no es una variante de ningún enum"), p)
                ok = False
                continue
            e, idx, kinds = self.variant_names[p.name]
            if enum is None:
                enum = e
            elif e != enum:
                self._err(tr(f"the match mixes variants of '{enum}' and of '{e}' "
                          f"('{p.name}' is from '{e}')",
                    f"el match mezcla variantes de '{enum}' y de '{e}' "
                          f"('{p.name}' es de '{e}')"), p)
                ok = False
                continue
            if p.name in seen:
                self._err(tr(f"the variant '{p.name}' already has an arm in this match "
                          f"(the second one would never be reached)",
                    f"la variante '{p.name}' ya tiene un brazo en este match "
                          f"(el segundo no se alcanzaría nunca)"), p)
                ok = False
                continue
            seen[p.name] = idx
            if kinds and p.binds is None:
                self._err(tr(f"the variant '{p.name}' carries {_payloads(len(kinds), False)}: the pattern "
                          f"is {p.name}({', '.join(['x'] * len(kinds))}), with '_' for "
                          f"the unused ones",
                    f"la variante '{p.name}' lleva {_payloads(len(kinds))}: el patrón "
                          f"es {p.name}({', '.join(['x'] * len(kinds))}), con '_' para "
                          f"los que no se usan"), p)
                ok = False
            elif not kinds and p.binds is not None:
                self._err(tr(f"the variant '{p.name}' carries no data: the pattern is "
                          f"{p.name}, without parentheses",
                    f"la variante '{p.name}' no lleva datos: el patrón es "
                          f"{p.name}, sin paréntesis"), p)
                ok = False
            elif kinds and len(p.binds) != len(kinds):
                self._err(tr(f"the variant '{p.name}' carries {_payloads(len(kinds), False)} and the pattern "
                          f"names {len(p.binds)}",
                    f"la variante '{p.name}' lleva {_payloads(len(kinds))} y el patrón "
                          f"nombra {len(p.binds)}"), p)
                ok = False
            if p.binds:
                names = set()
                for b in p.binds:
                    if b.name == "_":
                        continue
                    if b.name in names:
                        self._err(tr(f"the name '{b.name}' appears twice in the pattern",
                            f"el nombre '{b.name}' está dos veces en el patrón"), b)
                        ok = False
                    names.add(b.name)
                    if b.name in self.variant_names:
                        self._err(tr(f"'{b.name}' is a variant: the data needs another "
                                  f"name",
                            f"'{b.name}' es una variante: el dato necesita otro "
                                  f"nombre"), b)
                        ok = False
            output.append((arm, idx))
        if enum is None and ok:
            self._err(tr("a match needs at least one arm with a variant",
                "un match necesita al menos un brazo con una variante"), m)
            return None
        if not ok:
            return None
        any_wildcard = output[-1][1] is None
        if any_wildcard and len(seen) == len(self._variants(enum)):
            self._err(tr(f"all the variants of '{enum}' already have an arm: the '_' would "
                      f"never be reached",
                f"todas las variantes de '{enum}' ya tienen un brazo: el '_' no se "
                      f"alcanzaría nunca"), output[-1][0].pattern)
            return None
        if not any_wildcard:
            missing = [v for v, _ in self._variants(enum) if v not in seen]
            if missing:
                self._err(tr(f"the match does not cover all the variants of '{enum}': "
                          f"missing{'' if len(missing) > 1 else ''} {', '.join(missing)} "
                          f"(add an arm for each one, or '_')",
                    f"el match no cubre todas las variantes de '{enum}': "
                          f"falta{'n' if len(missing) > 1 else ''} {', '.join(missing)} "
                          f"(agrega un brazo para cada una, o '_')"), m)
                return None
        return enum, output

    def _match_as_if(self, m):
        """A match that gives a value anywhere in an expression (step 6c.1b) is
        an if that gives a value:

            if tag == k { <the arm's bindings>  value } else if ... else { last }

        and if_expr.bajar takes it wherever it is needed (an argument, an
        operand, the condition of an if or a while), keeping the order of
        evaluation and the short cut of `and`/`or`. The bindings are those of
        any arm (_bindings: a view, or a copy if the arm names the value). If
        the value of the match is not a place, it goes to a temporary inside
        `if true { let t = value  <the chain> } else { panic }`, so it is worked
        out once and at its place in the expression."""
        r = self._arms(m)
        if r is None:
            return m
        enum, arms = r
        scrut = self._expr(m.scrutinee)
        wrap = None
        if is_place(scrut):
            place = scrut
        else:
            tmp = self._temp()
            wrap = _pos(LetStmt(tmp, scrut), m.scrutinee)
            wrap.hidden = True
            place = _pos(Ident(tmp), m.scrutinee)

        def value_block(arm, idx):
            stmts = self._bindings(arm, idx, place)
            body = arm.body
            if isinstance(body, Block):
                self._err(tr("in a match that gives a value, each arm is an expression, without "
                          "braces (for example `Circle(r) => 3.0 * r * r`)",
                    "en un match que da un valor, cada brazo es una expresión, sin "
                          "llaves (por ejemplo `Circulo(r) => 3.0 * r * r`)"), body)
                return _pos(Block(stmts), arm)
            stmts.append(_pos(ExprStmt(self._expr(body)), body))
            return _pos(Block(stmts), arm)

        def impossible():
            return _pos(Block([_pos(ExprStmt(_pos(Call(_pos(Ident("panic"), m),
                [_pos(StrLit("match: variante imposible"), m)]), m)), m)]), m)

        # (_arms asks for at least one arm with a variant, and `_` goes last)
        n = len(arms)
        if n == 1:
            arm, idx = arms[0]
            chain = _pos(IfExpr(self._cond_tag(place, enum, idx, arm.pattern),
                                value_block(arm, idx), impossible()), m)
        else:
            last_arm, last_idx = arms[-1]
            tail = value_block(last_arm, last_idx)
            chain = None
            for arm, idx in reversed(arms[:-1]):
                else_b = tail if chain is None else _pos(Block([_pos(ExprStmt(chain), m)]), m)
                chain = _pos(IfExpr(self._cond_tag(place, enum, idx, arm.pattern),
                                    value_block(arm, idx), else_b), arm)
        if wrap is None:
            return chain
        return _pos(IfExpr(_pos(BoolLit(True), m),
                           _pos(Block([wrap, _pos(ExprStmt(chain), m)]), m), impossible()), m)

    def _match_let(self, st):
        m = st.expr
        if st.declared_type is None:
            # without the type written, the if that gives a value works it out
            # from its branches (step 6c.1b)
            st.expr = self._match_as_if(m)
            return [st]
        tmp = self._temp()
        default = self._default_value(st.declared_type, st)
        if default is None:
            self._err(tr(f"a match that gives a '{st.declared_type!r}' cannot be stored "
                      f"with let yet: use `return match ...` or assign it to a variable "
                      f"that already exists",
                f"un match que da un '{st.declared_type!r}' todavía no se puede "
                      f"guardar con let: usa `return match ...` o asígnalo a una variable "
                      f"que ya existe"), st)
            return [st]
        decl_tmp = _pos(LetStmt(tmp, default, True, copy.deepcopy(st.declared_type)), st)
        decl_tmp.hidden = True
        chain = self._match(m, ("asignar", _pos(Ident(tmp), st)))
        st.expr = _pos(Ident(tmp), st)
        return [decl_tmp] + chain + [st]

    def _match(self, m, shape):
        r = self._arms(m)
        if r is None:
            return []
        enum, arms = r
        before = []
        scrut = self._expr(m.scrutinee)
        if is_place(scrut):
            place = scrut
        else:
            tmp = self._temp()
            let_tmp = _pos(LetStmt(tmp, scrut), m.scrutinee)
            let_tmp.hidden = True
            before.append(let_tmp)
            place = _pos(Ident(tmp), m.scrutinee)

        branches = []
        n = len(arms)
        for k, (arm, idx) in enumerate(arms):
            body = self._bindings(arm, idx, place) + self._body(arm, shape)
            if idx is None or k == n - 1:
                cond = None
            else:
                cond = self._cond_tag(place, enum, idx, arm.pattern)
            branches.append((cond, _pos(Block(body), arm), arm, idx))

        # el último brazo va sin condición (el match es exhaustivo); con un
        # solo brazo, la condición queda y el else es un panic que no corre.
        if n == 1:
            cond, blk, arm, idx = branches[0]
            cond = self._cond_tag(place, enum, idx, arm.pattern)
            panic = _pos(ExprStmt(_pos(Call(_pos(Ident("panic"), m),
                                            [_pos(StrLit("match: variante imposible"), m)]), m)), m)
            return before + [_pos(IfStmt(cond, blk, _pos(Block([panic]), m)), m)]
        chain = branches[-1][1]
        for cond, blk, arm, idx in reversed(branches[:-1]):
            chain = _pos(Block([_pos(IfStmt(cond, blk, chain), arm)]), arm)
        return before + chain.stmts

    def _cond_tag(self, place, enum, idx, src):
        tag = _pos(EnumTag(copy.deepcopy(place), enum), src)
        return _pos(BinOp("==", tag, _pos(NumLit(idx), src)), src)

    @staticmethod
    def _names_place(body, root):
        """¿El brazo nombra al valor del match (`raiz`)? Sí, salvo un caso
        (paso 2c): la última sentencia del brazo lo reasigna (`actual = a`) y
        no aparece en ningún otro lado. Ahí el valor viejo se reemplaza
        después de usar todo lo ligado, así lo ligado puede ser una vista y la
        asignación sacarlo de su casilla: bajar por una cadena (una lista, un
        árbol) no copia lo que queda debajo en cada paso."""
        stmts = body.stmts if hasattr(body, "stmts") else None
        if stmts:
            last = stmts[-1]
            if (isinstance(last, AssignStmt) and isinstance(last.target, Ident)
                    and last.target.name == root
                    and not slices.mentions(last.expr, root)
                    and not any(slices.mentions(st, root) for st in stmts[:-1])):
                return False
        return slices.mentions(body, root)

    def _bindings(self, arm, idx, place):
        p = arm.pattern
        if idx is None or not p.binds:
            return []
        lets = []
        names = [b.name for b in p.binds if b.name != "_"]
        clashes = _root(place) in names
        # Un dato compuesto (struct, Vec, Map, Option, Result, enum) se liga
        # como una vista de adentro del valor, sin copiarlo; si el brazo se lo
        # lleva, lo saca del valor (checker: el valor del match queda movido).
        # Si el brazo nombra al valor (puede reasignarlo, soltarlo o moverlo
        # mientras la vista vive), el dato es una copia propia (`dato_copia`,
        # que leen el checker y los dos backends). Un str también es una vista
        # (paso 6b, como el que liga un `while let Some(s)`): no se lo puede
        # llevar, y quien lo guarda (push, return, un campo) lo copia.
        if _is_element(place):
            # un elemento de un Vec (pieza 4): lo ligado es una vista mientras el
            # brazo no nombre al Vec (que podría cambiarlo o soltarlo con la vista
            # viva); si lo nombra, una copia
            copy_val = clashes or slices.mentions(arm.body, _root(place))
        else:
            copy_val = clashes or self._names_place(arm.body, _root(place))
        late = []
        for j, b in enumerate(p.binds):
            if b.name == "_":
                continue
            enum_v, idx_v, types_v = self.variant_names[p.name]
            fa = _pos(EnumPayload(copy.deepcopy(place), enum_v, p.name, idx_v, j), b)
            fa.payload_copy = copy_val
            # una vista que el brazo se puede llevar (fresh_owned la sigue)
            fa.payload_view = (not copy_val and types_v[j].name != "str"
                             and not types_v[j].is_copy())
            fa.payload_type = types_v[j]
            # los T del enum (pieza 3): payload_type puede mencionarlos, y quien
            # lo mira (fresh_owned) los reemplaza con el tipo del valor
            fa.enum_params = list(self._type_params(enum_v))
            if clashes:
                # `match r { Rect(r, h) => ... }`: si `r` se declarara primero,
                # `h` se leería del dato y no del enum. Se lee todo antes.
                t = self._temp()
                let_t = _pos(LetStmt(t, fa), b)
                let_t.hidden = True
                lets.append(let_t)
                last = _pos(LetStmt(b.name, _pos(Ident(t), b)), b)
                last.match_payload = True
                last.from_while_let = getattr(arm, "from_while_let", False)
                late.append(last)
            else:
                payload = _pos(LetStmt(b.name, fa), b)
                payload.match_payload = True     # no se reasigna
                payload.from_while_let = getattr(arm, "from_while_let", False)
                lets.append(payload)
        return lets + late

    def _body(self, arm, shape):
        body = arm.body
        kind = shape[0]
        if kind == "sentencia":
            if isinstance(body, Block):
                self._slice_block(body)
                return list(body.stmts)
            if isinstance(body, MatchExpr):
                return self._match(body, ("sentencia",))
            return [_pos(ExprStmt(self._expr(body)), body)]
        if isinstance(body, Block):
            self._err(tr("in a match that gives a value, each arm is an expression, without "
                      "braces (for example `Circle(r) => 3.0 * r * r`)",
                "en un match que da un valor, cada brazo es una expresión, sin "
                      "llaves (por ejemplo `Circulo(r) => 3.0 * r * r`)"), body)
            return []
        if _is_panic(body):
            return [_pos(ExprStmt(self._expr(body)), body)]
        if isinstance(body, MatchExpr):
            return self._match(body, shape)
        if kind == "return":
            return [_pos(ReturnStmt(self._expr(body)), body)]
        target = shape[1]
        value = self._expr(body)
        if _same_place(target, value):
            return []      # `total = match op { ... _ => total }`: no cambia nada
        assign = _pos(AssignStmt(copy.deepcopy(target), value), body)
        assign.match_arm = True
        if len(shape) > 2:
            # `x = match` con x sin mut es un error, una vez y en
            # la línea del match (no una por brazo)
            assign.match_position = (shape[2].line, shape[2].col)
        return [assign]


# ---------- main -> Result<i32> ----------
MAIN_RESULT = "__main_result"


def lower_main_result(program):
    """`fn main() -> Result<i32> { cuerpo }` se baja a

        fn __main_result() -> Result<i32> { cuerpo }
        fn main() -> i32 {
            match __main_result() {
                Ok(n) => { return n }
                Err(e) => { print("error:", e)   (a stderr)   return 1 }
            }
        }

    Así `?` funciona en main y nada de los backends cambia: Ok(n) sale con n
    (como main -> i32) y Err sale con 1 y el mensaje en stderr, igual en los
    dos. El print del Err lleva la marca `a_stderr` (solo la pone esta
    bajada). Va antes de bajar_enums, que baja ese match. Devuelve la lista de
    errores (ErrorEnum)."""
    errors = []
    for i, item in enumerate(program.items):
        if not (isinstance(item, FnDecl) and item.name == "main" and not item.is_task):
            continue
        rt = item.return_type
        if rt is None or rt.name != "Result":
            return errors
        if not rt.args or rt.args[0].name != "i32":
            errors.append(EnumError(
                tr(f"'main' returns nothing, an i32 or a Result<i32> (the program's exit "
                f"code, and in an Err the message), not {rt!r}",
                    f"'main' devuelve nada, un i32 o un Result<i32> (el código de salida del "
                f"programa, y en un Err el mensaje), no {rt!r}"),
                getattr(item, "line", None), getattr(item, "col", None)))
            return errors
        if any(isinstance(x, FnDecl) and x.name == MAIN_RESULT for x in program.items):
            errors.append(EnumError(tr(f"'{MAIN_RESULT}' is a reserved name",
                f"'{MAIN_RESULT}' es un nombre reservado"), None, None))
            return errors
        item.name = MAIN_RESULT
        item.is_main_result = True
        call = _pos(Call(_pos(Ident(MAIN_RESULT), item), []), item)
        print_error = _pos(PrintExpr([_pos(StrLit("error:"), item), _pos(Ident("e"), item)],
                                     to_stderr=True), item)
        ok = MatchArm(_pos(Pattern("Ok", [_pos(Ident("n"), item)]), item),
                      _pos(Block([_pos(ReturnStmt(_pos(Ident("n"), item)), item)]), item))
        err = MatchArm(_pos(Pattern("Err", [_pos(Ident("e"), item)]), item),
                       _pos(Block([_pos(ExprStmt(print_error), item),
                                   _pos(ReturnStmt(_pos(NumLit(1), item)), item)]), item))
        _pos(ok, item)
        _pos(err, item)
        m = _pos(MatchExpr(call, [ok, err], is_statement=True), item)
        # (the match is an if/else whose two arms return: nothing after it)
        wrapper = _pos(FnDecl("main", [], _pos(Block([_pos(ExprStmt(m), item)]), item),
                                 is_task=False, return_type=TypeAnn("i32")), item)
        program.items.insert(i + 1, wrapper)
        return errors
    return errors


def lower_enums(program, names_builtin):
    """Baja los enum y match de `program` (en el lugar). Devuelve la lista de
    errores (ErrorEnum); vacía si todo está bien. Sin enum ni match, no toca
    nada."""
    if not has_enums(program):
        return []
    return _Lowering(program, names_builtin).run_pass()
