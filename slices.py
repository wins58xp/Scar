"""La vida de un pedazo guardado en una variable (`let p = v[a..b]`).

Un pedazo es una vista del buffer de otro Vec: no es dueño de nada. Para que
nunca quede mirando memoria suelta, el checker pide dos cosas, y las dos se
revisan acá, sobre el AST:

  1. El pedazo mismo no cambia de largo ni sale de su bloque: se le puede leer
     y escribir (`p[i]`, `p[i] = x`, `len`, `get`, `set`, `replace`, `suma`,
     `punto`, `acumular`), imprimirlo, tomarle otro pedazo y pasarlo a una fn
     que no le cambia el largo. No se le hace `push` ni `pop`, no se reasigna,
     no se devuelve, no se guarda en otro lado.
  2. Mientras el pedazo se usa, el Vec de origen no cambia de largo ni se va:
     desde el `let` hasta la última sentencia de ese bloque que nombra al
     pedazo (su zona), al Vec de origen (y a lo que lo contiene: `c` y
     `c.pesos` para un pedazo de `c.pesos`) se le aplican las mismas reglas.
     Después de la zona el Vec vuelve a ser libre.

Es una lista blanca: lo que este análisis no reconoce, se rechaza. Un error
acá rechaza un programa; nunca deja pasar uno que agrande o suelte un buffer
que un pedazo está mirando.

También está acá `resolve_vistas`: qué parámetros de cada fn terminan mirados
por un pedazo (la fn les toma uno, o se los pasa a otra que lo hace). El
checker lo usa en cada llamada: el mismo Vec no puede llegar además por otro
parámetro que le cambie el largo.
"""
from i18n import tr
from types_ import is_array_name, vec_arg_is_read
from parser import (
    AssignStmt, BinOp, Block, Call, ExprStmt, FieldAccess, FnDecl, ForStmt, Ident, IfStmt,
    IndexExpr, LetStmt, MethodCall, Node, NumLit, PrintExpr, ReturnStmt, SliceExpr, UnaryOp,
    SpawnExpr, WhileStmt, child_nodes, ArrayLit, StructLit, ExprStmt, IfExpr,
)
from types_ import SCALAR_TYPES  # familias de tipos (types_.py)

# lo que se le puede hacer a un Vec sin cambiarle el largo (la misma lista que
# fresh_owned._METODOS_FIJOS)
FIXED_METHODS = frozenset(["len", "get", "set", "replace", "sum", "dot", "accumulate", "fill",
                           "copy_from", "dot_crelu", "accumulate_from", "dot_crelu2", "prefetch",
                           "accumulate_product"])
# lo que solo lee: lo único que vale sobre lo que contiene al Vec de origen
READING_METHODS = frozenset(["len", "get", "sum", "dot", "dot_crelu", "dot_crelu2", "prefetch"])

IDX = "[]"


def path_of(expr):
    """El camino de un lugar: ('c', ('.', 'pesos'), ('[]', None)) para
    `c.pesos[i]`, y ('m', ('[]', 0)) para `m[0]` (un índice escrito como número
    se recuerda: `m[0]` y `m[1]` no son el mismo elemento). None si no es una
    variable, un campo o un elemento."""
    if isinstance(expr, Ident):
        return (expr.name,)
    if isinstance(expr, FieldAccess):
        c = path_of(expr.obj)
        return None if c is None else c + ((".", expr.field),)
    if isinstance(expr, IndexExpr):
        c = path_of(expr.obj)
        if c is None:
            return None
        return c + (_index_segment(expr.index),)
    return None


def root_of(expr):
    """El Ident del comienzo de un lugar (`m` en `m[i].pesos`), o None."""
    while isinstance(expr, (FieldAccess, IndexExpr)):
        expr = expr.obj
    return expr if isinstance(expr, Ident) else None


def real_sources(cam, ped):
    """El camino `cam`, que empieza en el pedazo guardado `ped`, dicho desde cada
    Vec que el pedazo puede mirar (uno, o varios si se le reasignó otro pedazo:
    `let mut p = v[a..b]` y `p = w[c..d]`, tarea 2.5a): `p` es ese Vec y `p[i]` es
    uno de sus elementos (el `i + desde`, si los dos son números escritos; si no,
    cualquiera)."""
    out = []
    for main_source, start_from in ped.sources_list:
        rest = cam[1:]
        if rest and rest[0][0] == IDX:
            i = rest[0][1]
            rest = ((IDX, i + start_from if i is not None and start_from is not None else None),) + rest[1:]
        c = main_source + rest
        if c not in out:
            out.append(c)
    return out


def _resolve(cam, over, depth=0):
    """`cam` dicho desde lo que de verdad mira: si su raíz es un portador (una
    variable que guarda pedazos, 2.5c) y el camino entra por uno de esos pedazos,
    es el Vec que el pedazo mira."""
    port = over.get(cam[0]) if over else None
    if port is None or depth > 8:
        return [cam]
    return real_sources_port(cam, port, depth + 1)


def real_sources_port(cam, port, depth=0):
    """El camino `cam`, que empieza en el portador `port`, dicho desde los Vec que
    miran los pedazos que guarda: con `let c = Capa { w: params[0..4] }`, `c.w` es
    `params` y `c.w[i]` uno de sus elementos. Lo que no pasa por un pedazo guardado
    (`c.sesgo`, `c` mismo) queda igual: es del portador."""
    g, gg, out, had = cam[1:], _suffix(cam), [], False
    for path, main_source, _, who in port.routes():
        if len(gg) >= len(path) and gg[:len(path)] == path:
            had = True
            rest = g[len(path):]
            if rest and rest[0][0] == IDX:
                rest = ((IDX, None),) + rest[1:]
            for base in _resolve(main_source, who.over, depth + 1):
                if base + rest not in out:
                    out.append(base + rest)
    # (el lugar mismo también: antes de guardar un pedazo ahí, `c.w` era un Vec
    # propio de `c`, y un pedazo tomado entonces mira ese)
    return [cam] + out if had else [cam]


def _field_with_slice(node, cam):
    """Si `node` es justo un lugar donde se guarda un pedazo (`c.w`, `red[i].w`,
    dicho directo o por un pedazo guardado de `red`), ese lugar por su camino
    propio; si no, None. Asignarle (`c.w = ...`) cambia lo que el campo guarda,
    no el Vec que el pedazo miraba."""
    r = root_of(node)
    ped = getattr(r, "_view", None)
    if ped is not None:
        bases = [(c, ped.over.get(c[0])) for c in real_sources(cam, ped)]
    else:
        bases = [(cam, getattr(r, "_carry", None))]
    for c, port in bases:
        if port is None or _suffix(c) not in {rt for rt, _, _, _ in port.routes()}:
            return None
    return [c for c, _ in bases]


def real_paths(expr, cam=None):
    """Como camino(), pero si el lugar empieza en un pedazo guardado (`p[0].pesos`
    con `let p = red[2..5]`) da los caminos desde los Vec de origen
    (`red[2].pesos`): dos nombres para el mismo lugar dan el mismo camino. Lo
    mismo si pasa por un pedazo guardado adentro de un struct o de un Vec (un
    portador, 2.5c). Una lista: un pedazo reasignado puede ser cualquiera de sus
    orígenes, y toda regla se cumple para todos. [] si no es un lugar. Revisor
    deja en cada Ident que nombra un pedazo guardado su `_vista`, y en cada uno
    que nombra una variable que puede guardar pedazos su `_lleva`."""
    if cam is None:
        cam = path_of(expr)
    if cam is None:
        return []
    r = root_of(expr)
    ped = getattr(r, "_view", None) if r is not None else None
    if ped is not None:
        out = []
        for c in real_sources(cam, ped):
            for x in _resolve(c, ped.over):
                if x not in out:
                    out.append(x)
        return out
    port = getattr(r, "_carry", None) if r is not None else None
    return real_sources_port(cam, port) if port is not None else [cam]


def real_path(expr, cam=None):
    """El primero de caminos_reales (o None): para lo que solo necesita un nombre
    del lugar, como un mensaje. Una regla usa caminos_reales."""
    cs = real_paths(expr, cam)
    return cs[0] if cs else None


def _index_segment(i):
    fixed = i.value if isinstance(i, NumLit) and isinstance(i.value, int) and not isinstance(i.value, bool) else None
    return (IDX, fixed)


def has_index(c):
    return any(part[0] == IDX for part in c[1:])


def path_text(c):
    out = c[0]
    for part in c[1:]:
        if part[0] == IDX:
            out += "[i]" if part[1] is None else f"[{part[1]}]"
        else:
            out += "." + part[1]
    return out


def _use_text(node, cam):
    """Cómo se escribió el lugar de un error: el camino real (`red[i].pesos`),
    salvo que pase por el elemento de un `for x in red`, que se escribió `x`
    (`x.pesos`)."""
    def has_x(n):
        while isinstance(n, (FieldAccess, IndexExpr)):
            if getattr(n, "_for_x", None):
                return True
            n = n.obj
        # (o una variable que guarda pedazos: `c.w` se escribió así, aunque mire `params`)
        return getattr(n, "_carry", None) is not None and n.name != cam[0]

    def text(n):
        if isinstance(n, IndexExpr) and getattr(n, "_for_x", None):
            return n._for_x
        if isinstance(n, Ident):
            return n.name
        if isinstance(n, FieldAccess):
            return f"{text(n.obj)}.{n.field}"
        if isinstance(n, IndexExpr):
            i = n.index
            return f"{text(n.obj)}[{i.name if isinstance(i, Ident) else i.value if isinstance(i, NumLit) else 'i'}]"
        return "?"

    return text(node) if has_x(node) else path_text(cam)


def _same_path(a, b):
    """Dos tramos de un camino pueden ser el mismo lugar. Un índice que no es un
    número escrito vale por cualquiera: no se sabe si `m[i]` y `m[j]` son el
    mismo elemento."""
    if a == b:
        return True
    return a[0] == IDX and b[0] == IDX and (a[1] is None or b[1] is None)


def is_prefix(short, long):
    """`corto` es el comienzo de `largo` (o el mismo)."""
    return len(short) <= len(long) and short[0] == long[0] and \
        all(_same_path(a, b) for a, b in zip(short[1:], long[1:]))


def mentions(node, name):
    if isinstance(node, Ident):
        return node.name == name
    if isinstance(node, (Node, list, tuple, dict)):
        return any(mentions(h, name) for h in child_nodes(node))
    return False


def _declares(node, name):
    """True si adentro de `node` se declara una variable `nombre` (un let o la
    variable de un for; lo que liga un brazo, también el de un while let, es un
    let)."""
    if isinstance(node, LetStmt) and node.name == name:
        return True
    if isinstance(node, ForStmt) and node.var == name:
        return True
    if isinstance(node, (Node, list, tuple, dict)):
        return any(_declares(h, name) for h in child_nodes(node))
    return False


class _Note:
    """Lo que este análisis anota en un nodo (`_view`, `_carry`). Es información sobre la variable,
    no parte del nodo: una copia del nodo la comparte. Sin esto, copiar un nombre copiaba también
    el resto de su bloque (`rest`), que es medio programa."""
    __slots__ = ()

    def __deepcopy__(self, memo):
        return self


class _Slice(_Note):
    __slots__ = ("name_str", "line_no", "sources_list", "by_for", "text_str", "mutable", "rest", "over", "by_call")

    def __init__(self, name, line, sources, by_for=None, mutable=False):
        self.by_for = by_for  # (x, v) si es el pedazo de un `for x in v`
        self.text_str = None       # cómo se escribió el Vec de origen, si no es su camino real
        self.name_str = name    # la variable
        self.line_no = line      # la línea de su let
        # lo que puede mirar: (camino del Vec de más afuera, dónde empieza en él si
        # es un número escrito). Uno, o más si es `let mut` y se le reasigna otro
        # pedazo (2.5a): las reglas valen para todos, todo el tiempo que se lo usa
        self.sources_list = sources
        self.mutable = mutable
        self.rest = ()         # las sentencias de su bloque después de su let
        self.over = {}         # raíz de una fuente -> el portador que es (2.5c)
        self.by_call = None  # la fn, si es el resultado de `mitad(w)` usado directo

    def real_sources_of(self):
        out = []
        for f, _ in self.sources_list:
            for c in _resolve(f, self.over):
                if c not in out:
                    out.append(c)
        return out

    @property
    def main_source(self):
        """El primer Vec que mira (el de su let): para los mensajes."""
        return self.sources_list[0][0]


# contextos de un lugar
_READS = ("reads",)


class _Walk:
    """Recorre sentencias y avisa de cada lugar (variable, campo, elemento) con
    lo que se hace con él: `uso(nodo, camino, contexto)`. Los contextos:
    ("reads",), ("method_of", llamada), ("method_arg", llamada, j), ("fn_arg",
    llamada, j), ("cut", nodo, contexto del pedazo), ("target_of", sentencia),
    ("returned", sentencia) y ("used", padre) para todo lo demás."""
    root = None  # si se sigue una sola variable: otra con su nombre corta el recorrido

    def on_use(self, node, cam, ctx):
        raise NotImplementedError

    shadowed = 0   # > 0: adentro de un bloque donde otra variable tapa a la raíz
    still_shadowed = False  # seguir mirando igual (por los otros nombres del mismo lugar)

    def walk_statements(self, stmts):
        shadowed = False
        for stmt in stmts:
            self.look(stmt, _READS)
            if self.root is not None and isinstance(stmt, LetStmt) and stmt.name == self.root:
                # otra variable con ese nombre: lo que sigue ya no es esta
                if not self.still_shadowed:
                    return
                if not shadowed:
                    shadowed = True
                    self.shadowed += 1
        if shadowed:
            self.shadowed -= 1

    def _indices_of(self, node):
        """Las expresiones de los índices de un lugar (`i` en `m[i].pesos`)."""
        while not isinstance(node, Ident):
            if isinstance(node, IndexExpr):
                self.look(node.index, _READS)
            node = node.obj

    def look(self, node, ctx):
        if node is None or isinstance(node, (str, int, float, bool)):
            return
        if isinstance(node, (list, tuple, dict)):
            for h in child_nodes(node):
                self.look(h, ctx)
            return
        cam = path_of(node)
        if cam is not None:
            self.on_use(node, cam, ctx)
            self._indices_of(node)
            return
        if isinstance(node, Block):
            self.walk_statements(node.stmts)
            return
        if isinstance(node, LetStmt):
            self.look(node.expr, ("used", node))
            return
        if isinstance(node, AssignStmt):
            self.look(node.target, ("target_of", node))
            self.look(node.expr, ("used", node))
            return
        if isinstance(node, ReturnStmt):
            self.look(node.expr, ("returned", node))
            return
        if isinstance(node, ExprStmt):
            self.look(node.expr, _READS)
            return
        if isinstance(node, (IfStmt, WhileStmt)):
            self.look(node.cond, _READS)
            for h in child_nodes(node):
                if isinstance(h, Block):
                    self.look(h, _READS)
            return
        if isinstance(node, ForStmt):
            self.look(node.start, _READS)
            self.look(node.end, _READS)
            if self.root is None or node.var != self.root:
                self.look(node.body, _READS)
            elif self.still_shadowed:
                self.shadowed += 1
                self.look(node.body, _READS)
                self.shadowed -= 1
            return
        if isinstance(node, SliceExpr):
            self.look(node.obj, ("cut", node, ctx))
            self.look(node.from_pos, _READS)
            self.look(node.to_pos, _READS)
            return
        if isinstance(node, MethodCall):
            cam = path_of(node.obj) if node.method in ("set", "replace") and node.args else None
            if cam is not None:
                # `x.set(i, valor)` (y `x[i] = valor`) es asignarle al lugar x[i]
                self.on_use(node.obj, cam + (_index_segment(node.args[0]),), ("target_of", node))
                self._indices_of(node.obj)
            else:
                self.look(node.obj, ("method_of", node))
            for j, a in enumerate(node.args):
                self.look(a, ("method_arg", node, j))
            return
        if isinstance(node, SpawnExpr) and isinstance(node.call, Call):
            for j, a in enumerate(node.call.args):
                self.look(a, _READS if j in node.lent else ("fn_arg", node.call, j))
            return
        if isinstance(node, Call):
            if not isinstance(node.callee, Ident):
                self.look(node.callee, ("used", node))
            for j, a in enumerate(node.args):
                self.look(a, ("fn_arg", node, j))
            return
        if isinstance(node, (PrintExpr, BinOp, UnaryOp)):
            for h in child_nodes(node):
                self.look(h, _READS)
            return
        if not isinstance(node, Node):
            return
        for h in child_nodes(node):
            # un bloque adentro (una rama de un match, de un if que da valor) no
            # es un valor: sus sentencias se miran como cualquiera
            self.look(h, _READS if isinstance(h, Block) else ("used", node))


class _FixedOnly(_Walk):
    """¿`nombre` (un Vec) se usa solo de formas que no le cambian el largo ni lo
    mueven? (leerlo, sus elementos, los métodos fijos, una fn que no lo agranda)."""

    def __init__(self, name, vec_fixed):
        self.name_str = name
        self.fixed_vecs = vec_fixed
        self.fixed = True

    def on_use(self, node, cam, ctx):
        if cam[0] != self.name_str or len(cam) > 1:
            return
        what = ctx[0]
        if what in ("reads", "cut"):
            return
        if what == "method_of" and ctx[1].method in FIXED_METHODS:
            return
        if what == "method_arg" and vec_arg_is_read(ctx[1].method, ctx[2]):
            return
        if what == "fn_arg" and isinstance(ctx[1].callee, Ident) \
                and not getattr(ctx[1], "_callee_is_local", False) \
                and ctx[2] in self.fixed_vecs.get(ctx[1].callee.name, ()):
            return
        self.fixed = False


class _Carrier(_Note):
    """Una variable (un struct, un Vec) que guarda pedazos adentro (2.5c): `let c
    = Capa { w: params[0..4] }`, `red.push(c)`. `directas`: (ruta adentro de la
    variable, camino del Vec que mira, nodo); `incluye`: (ruta, otro portador que
    se movió ahí, nodo). Toda variable de un let lo es en potencia; cuenta si
    `rutas()` da algo. Como en un pedazo reasignado, las reglas valen para todo
    lo que guardó o va a guardar, todo el tiempo que se usa."""
    __slots__ = ("name_str", "line_no", "rest", "direct", "includes", "alias", "over",
                 "by_for", "text_str", "mutable", "by_call")
    is_carrier = True

    def __init__(self, name, line, rest):
        self.name_str = name
        self.line_no = line
        self.rest = rest
        self.direct = []
        self.includes = []
        self.alias = set()      # pedazos guardados que miran adentro de ella
        self.by_call = None  # la fn, si es lo que devuelve `armar(p)` usado directo
        self.over = {}
        self.by_for = None
        self.text_str = None
        self.mutable = False

    def routes(self, _chain=()):
        """[(ruta, camino del Vec mirado, nodo, portador donde se guardó)]"""
        if id(self) in _chain:
            return []
        out = [(r, f, n, self) for r, f, n in self.direct]
        for pref, other, node in self.includes:
            out += [(pref + r, f, node, q) for r, f, _, q in other.routes(_chain + (id(self),))]
        return out

    def real_sources_of(self):
        out = []
        for _, f, _, q in self.routes():
            for c in _resolve(f, q.over):
                if c not in out:
                    out.append(c)
        return out

    @property
    def carrier_sources(self):
        return [(c, None) for c in self.real_sources_of()]

    @property
    def main_source(self):
        return self.real_sources_of()[0]


def _slice_of(views, name):
    v = views.get(name)
    return v if isinstance(v, _Slice) else None


def _carrier_of(views, name):
    v = views.get(name)
    return v if isinstance(v, _Carrier) else None


class _Carried(_Walk):
    """Lo que no se le puede hacer a una variable que guarda pedazos (o a lo que,
    adentro de ella, contiene uno): sacarla de la fn o del hilo, o pasarla a
    quien podría cambiar algo adentro. Lo que se le hace al pedazo mismo (`c.w`)
    ya lo miran las reglas del Vec de origen, por su camino real."""

    def __init__(self, rev, port):
        self.rev = rev
        self.p = port
        self.routes = {r for r, _, _, _ in port.routes()}

    def on_use(self, node, cam, ctx):
        r = root_of(node)
        if getattr(r, "_carry", None) is self.p:
            cams = [cam]
        elif getattr(r, "_view", None) is not None:
            ped = r._view
            cams = [c for c in real_sources(cam, ped) if ped.over.get(c[0]) is self.p]
        else:
            return
        for c in cams:
            g = _suffix(c)
            if any(len(rt) > len(g) and rt[:len(g)] == g for rt in self.routes):
                return self._rule(node, cam, ctx)

    def _rule(self, node, cam, ctx):
        what = ctx[0]
        if what == "cut" and ctx[2][0] == "fn_arg":
            ctx = ctx[2]    # `f(red[0..2])`: como pasarle red
            what = "fn_arg"
        if what in ("reads", "cut"):
            return
        if what == "target_of":
            if isinstance(ctx[1], MethodCall) and ctx[1].method == "replace":
                return self.error(node, cam, tr("with .replace() one of those that keep a slice would come out of there",
                    "con .replace() saldría de ahí uno de los que guardan un pedazo"))
            return
        if what == "method_of":
            m = ctx[1].method
            if m in ("len", "push", "get"):
                return
            return self.error(node, cam, tr(f"no .{m}() is done on it",
                f"no se le hace .{m}()"))
        if what == "fn_arg":
            call, j = ctx[1], ctx[2]
            fname = call.callee.name if isinstance(call.callee, Ident) else None
            if fname is not None and not self.rev.is_variable(fname, call) \
                    and j in self.rev.still.get(fname, ()):
                return
            because = self.rev.still_reasons.get(fname, {}).get(j)
            return self.error(node, cam, tr(f"it is not passed to {fname or 'that function'}(), which could change the "
                              f"length of something inside or keep it",
                f"no se le pasa a {fname or 'esa función'}(), que podría cambiarle el "
                              f"largo a algo de adentro o quedarse con él") + (f" ({because})" if because else ""))
        if what in ("used", "method_arg", "returned") and getattr(node, "_move_ok", False):
            # se mueve a otra variable de la fn, que pasa a guardar lo mismo; o se
            # devuelve entera, y quien llama la recibe sabiendo qué guarda
            return
        if what == "returned":
            return self.error(node, cam, tr("it is returned whole ('return c'), not a part",
                "se devuelve entera ('return c'), no una parte"))
        return self.error(node, cam, tr("it is not sent to a task or through a channel, nor stored in something that is not "
                          "a variable of this fn",
            "no se manda a una tarea ni por un canal, ni se guarda en algo que no "
                          "sea una variable de esta fn"))

    def error(self, node, cam, what):
        p = self.p
        who = _use_text(node, cam)
        source = "', '".join(path_text(c) for c in p.real_sources_of()[:3])
        if p.by_call:
            subject = tr(f"what {p.by_call}() returns keeps slices of '{source}' (line {p.line_no})",
                f"lo que devuelve {p.by_call}() guarda pedazos de '{source}' (línea {p.line_no})")
        else:
            subject = (tr(f"'{who}' keeps slices of '{source}'",
                f"'{who}' guarda pedazos de '{source}'")
                      + (tr(f" ('{p.name_str}', line {p.line_no})",
                          f" ('{p.name_str}', línea {p.line_no})") if who != p.name_str else tr(f" (line {p.line_no})",
                          f" (línea {p.line_no})")))
        self.rev.fail(subject
                        + tr(f": {what}. What keeps a slice is used in the fn that builds it, and is lent to "
                        f"functions that only read or write its numbers",
                            f": {what}. Lo que guarda un pedazo se usa en la fn que lo arma, y se presta a "
                        f"funciones que solo leen o escriben sus números"), node)


class _Frozen(_Walk):
    """Busca usos de `camino_s` (o de lo que lo contiene) que le cambien el
    largo, lo suelten o lo muevan."""

    def __init__(self, rev, ped, path_s, is_slice):
        self.rev = rev
        self.slice_ref = ped
        self.s = path_s
        self.is_slice = is_slice
        self.root = path_s[0]
        self.still_shadowed = not is_slice

    # -- un uso ------------------------------------------------------------
    def on_use(self, node, cam, ctx):
        if not self.is_slice:
            # otro pedazo guardado puede ser otro nombre del mismo lugar:
            # `p[0]` con `let p = m[0..2]` es una fila de `m`
            r = root_of(node)
            if self.shadowed and getattr(r, "_view", None) is None and getattr(r, "_carry", None) is None:
                return  # otra variable, que tapa a la del Vec de origen
            view = getattr(r, "_view", None)
            if (view is not None and len(cam) == 1 and ctx[0] in ("target_of", "used")
                    and isinstance(ctx[1], AssignStmt) and getattr(ctx[1], "_reassigns_slice", False)):
                return  # `p = q` / `p = w[..]`: cambia qué mira p, no toca el Vec (2.5a)
            if view is not None and len(cam) == 1 and all(len(f) == len(self.s) for f, _ in view.sources_list):
                return  # un pedazo de este mismo Vec, entero: ya lo miran sus propias reglas
            # de los caminos posibles, los que llegan a este Vec; si hay varios, el
            # más corto (lo que lo contiene pide más que el Vec mismo)
            possible = None
            if ctx[0] == "target_of" and isinstance(ctx[1], AssignStmt) and ctx[1].target is node:
                possible = _field_with_slice(node, cam)
            if possible is None:
                possible = real_paths(node, cam)
            touch = [c for c in possible if is_prefix(c, self.s)]
            if not touch:
                return
            cam = min(touch, key=len)
        if not is_prefix(cam, self.s):
            return
        equal = len(cam) == len(self.s)
        what = ctx[0]
        if what == "reads":
            return
        if what == "method_of":
            m = ctx[1].method
            if m in (FIXED_METHODS if equal else READING_METHODS):
                return
            return self.error(node, ("method_of", m, equal, cam))
        if what == "method_arg":
            if vec_arg_is_read(ctx[1].method, ctx[2]):
                return  # el otro lado de punto/acumular solo se lee
            return self.error(node, ("used", cam))
        if what == "fn_arg":
            call, j = ctx[1], ctx[2]
            fname = call.callee.name if isinstance(call.callee, Ident) else None
            if fname is not None and not self.rev.is_variable(fname, call):
                if equal and j in self.rev.fixed_vecs.get(fname, ()):
                    return
                if not self.is_slice and j in self.rev.still.get(fname, ()):
                    return  # la fn no le cambia el largo a nada de lo que recibe ahí
            return self.error(node, ("fn_arg", fname, j, equal, cam))
        if what == "cut":
            if equal:
                return  # otro pedazo del mismo Vec no le cambia el largo
            if getattr(ctx[1], "_from_for", None) and not self.is_slice:
                # `for x in m` con un pedazo de `m[0]` a la vista: el pedazo del for
                # no tiene nombre, y cada `x` es `m[cualquiera]` por su camino real,
                # así que lo que el cuerpo le haga a `x` se revisa acá mismo, uso
                # por uso (`x.push(1)` choca; `x.len()` no)
                return
            return self.error(node, ("cut", ctx[1], cam))
        if what == "returned" and not self.is_slice:
            r = root_of(node)
            if r is not None and r.name == self.s[0] and getattr(r, "_view", None) is None:
                return  # devolver el Vec mismo termina la fn: el pedazo ya no se usa
            # (por otro nombre no: `return c.w`, con `c.w` un pedazo guardado de este
            # Vec, devolvería una vista como si fuera un Vec propio)
            return self.error(node, ("used", cam))
        if what == "returned" and self.rev.returns_view and len(cam) == 1:
            return  # `return p` en una fn que devuelve pedazos de sus parámetros (2.5b)
        if (what == "used" and self.is_slice and len(cam) == 1 and isinstance(ctx[1], AssignStmt)
                and getattr(ctx[1], "_reassigns_slice", False) and ctx[1].expr is node):
            return  # `p = q`: p mira lo mismo que q, y sus reglas valen para eso (2.5a)
        if what == "target_of":
            if (self.is_slice and self.slice_ref.mutable and isinstance(ctx[1], AssignStmt)
                    and getattr(ctx[1], "_reassigns_slice", False) and len(cam) == 1):
                return  # `p = w[c..d]` con `let mut p`: otro pedazo (2.5a)
            if (self.is_slice and not self.slice_ref.mutable and isinstance(ctx[1], AssignStmt)
                    and len(cam) == 1 and self._rhs_sources(ctx[1]) is not None):
                return  # `p = w[c..d]` sin `mut`: el checker ya dice "declárala con 'let mut'"
            return self.error(node, ("target_of", isinstance(ctx[1], MethodCall), cam))
        return self.error(node, ("used", cam))

    def _rhs_sources(self, assignment):
        """Lo que mira el lado derecho de `p = ...`, si es un pedazo (o None)."""
        e = assignment.expr
        if isinstance(e, Ident) and getattr(e, "_view", None) is not None:
            return e._view.sources_list
        if isinstance(e, SliceExpr) and path_of(e.obj) is not None:
            return []
        return None

    def error(self, node, reason):
        p = self.slice_ref
        kind = reason[0]
        if self.is_slice:
            base = tr(f"'{p.name_str}' is a slice of '{path_text(p.main_source)}' (line {p.line_no})",
                f"'{p.name_str}' es un pedazo de '{path_text(p.main_source)}' (línea {p.line_no})")
            if getattr(p, "by_call", None):
                base = (tr(f"what {p.by_call}() returns is a slice of '{path_text(p.main_source)}' "
                        f"(line {p.line_no})",
                    f"lo que devuelve {p.by_call}() es un pedazo de '{path_text(p.main_source)}' "
                        f"(línea {p.line_no})"))
            if kind == "method_of":
                msg = (tr(f"{base}, and a slice neither grows nor shrinks: .{reason[1]}() cannot be "
                       f"done on it",
                    f"{base}, y un pedazo no se agranda ni se achica: no se le puede hacer "
                       f".{reason[1]}()"))
            elif kind == "fn_arg":
                msg = self.rev.arg_reason(reason[1], reason[2], is_slice=True) or \
                    tr(f"{base}: it cannot be passed to {reason[1] or 'that function'}()",
                        f"{base}: no se le puede pasar a {reason[1] or 'esa función'}()")
            elif kind == "target_of":
                msg = (tr(f"{base}: another slice is assigned to it only if it was declared with 'let mut {p.name_str} = ...', "
                       f"and what is assigned to it must be a slice ('{p.name_str} = w[a..b]')",
                    f"{base}: se le asigna otro pedazo solo si se declaró con 'let mut {p.name_str} = ...', "
                       f"y lo que se le asigna tiene que ser un pedazo ('{p.name_str} = w[a..b]')")
                       if not p.mutable else
                       tr(f"{base}: only another slice is assigned to a slice ('{p.name_str} = w[a..b]'); a Vec "
                       f"of its own is not, because nobody would release it",
                           f"{base}: a un pedazo solo se le asigna otro pedazo ('{p.name_str} = w[a..b]'); un Vec "
                       f"propio no, porque nadie lo soltaría"))
            else:
                msg = (tr(f"{base}: it is a view of that Vec, not a Vec of its own, so it cannot be "
                       f"returned, stored elsewhere or moved. For a copy, build a new Vec with push",
                    f"{base}: es una vista de ese Vec, no un Vec propio, así que no se puede "
                       f"devolver, guardar en otro lado ni mover. Para una copia, arma un Vec nuevo con push"))
        else:
            cam = reason[-1]
            source = p.text_str if p.text_str and self.s == p.main_source else path_text(self.s)
            if p.by_for:
                base = (tr(f"'{source}' cannot change its length while it is walked with "
                        f"'for {p.by_for[0]} in {p.by_for[1]}' (line {p.line_no})",
                    f"'{source}' no puede cambiar de largo mientras se recorre con "
                        f"'for {p.by_for[0]} in {p.by_for[1]}' (línea {p.line_no})"))
            elif getattr(p, "by_call", None):
                base = (tr(f"'{source}' cannot change its length while what "
                        f"{p.by_call}() returns is in use, which looks inside it (line {p.line_no})",
                    f"'{source}' no puede cambiar de largo mientras se usa lo que devuelve "
                        f"{p.by_call}(), que mira adentro de él (línea {p.line_no})"))
            elif getattr(p, "is_carrier", False):
                base = (tr(f"'{source}' cannot change its length while '{p.name_str}' is in use, which keeps a "
                        f"slice of it (line {p.line_no})",
                    f"'{source}' no puede cambiar de largo mientras se usa '{p.name_str}', que guarda un "
                        f"pedazo de él (línea {p.line_no})"))
            else:
                base = (tr(f"'{source}' cannot change its length while the slice '{p.name_str}' is in use "
                        f"(line {p.line_no})",
                    f"'{source}' no puede cambiar de largo mientras se usa el pedazo '{p.name_str}' "
                        f"(línea {p.line_no})"))
            here = f"'{_use_text(node, cam)}'" if len(cam) != len(self.s) or kind == "target_of" and reason[1] else "se"
            if kind == "method_of":
                msg = (tr(f"{base}: here .{reason[1]}() is done on it",
                    f"{base}: acá se le hace .{reason[1]}()") if reason[2] and _use_text(node, cam) == path_text(cam) else
                       tr(f"{base}: here .{reason[1]}() is done on '{_use_text(node, cam)}'",
                           f"{base}: acá a '{_use_text(node, cam)}' se le hace .{reason[1]}()"))
            elif kind == "fn_arg":
                fname = reason[1] or tr("a function", "una función")
                because = self.rev.arg_reason(reason[1], reason[2], is_slice=False) if reason[3] else None
                if because:
                    msg = tr(f"{base}: here it is passed to {fname}(), which {because}",
                        f"{base}: acá se le pasa a {fname}(), que {because}")
                elif reason[3]:
                    msg = tr(f"{base}: here it is passed to {fname}(), which may change its length",
                        f"{base}: acá se le pasa a {fname}(), que puede cambiarle el largo")
                else:
                    because = self.rev.still_reasons.get(reason[1], {}).get(reason[2])
                    msg = (tr(f"{base}: here '{_use_text(node, cam)}' is passed to {fname}(), which could change it",
                        f"{base}: acá '{_use_text(node, cam)}' se le pasa a {fname}(), que podría cambiarlo")
                           + (f" ({because})" if because else ""))
            elif kind == "cut" and getattr(reason[1], "_from_for", None):
                x, text = reason[1]._from_for
                msg = (tr(f"{base}: here '{text}' is walked with 'for {x} in {text}', and through '{x}' it "
                       f"could be changed",
                    f"{base}: acá se recorre '{text}' con 'for {x} in {text}', y por '{x}' se lo "
                       f"podría cambiar"))
            elif kind == "cut":
                msg = (tr(f"{base}: here a slice of '{path_text(cam)}' is taken, which contains it, and through that "
                       f"slice it could be changed",
                    f"{base}: acá se toma un pedazo de '{path_text(cam)}', que lo contiene, y por ese "
                       f"pedazo se lo podría cambiar"))
            elif kind == "target_of" and reason[1]:
                msg = tr(f"{base}: here the element {here} is changed, and that releases the one that was there",
                    f"{base}: acá se cambia el elemento {here}, y eso suelta el que había")
            elif kind == "target_of":
                msg = (tr(f"{base}: here it is given another value",
                    f"{base}: acá se le asigna otro valor") if here == "se" else
                       tr(f"{base}: here {here} is given another value",
                           f"{base}: acá a {here} se le asigna otro valor"))
            else:
                msg = (tr(f"{base}: here it is moved or stored elsewhere",
                    f"{base}: acá se mueve o se guarda en otro lado") if here == "se" else
                       tr(f"{base}: here {here} is moved or stored elsewhere",
                           f"{base}: acá {here} se mueve o se guarda en otro lado"))
            if getattr(p, "by_call", None):
                pass
            elif p.by_for:
                msg += (tr(f". Do it after the for, or walk the indices ('for i in 0..{p.by_for[1]}.len()')",
                    f". Hazlo después del for, o recorre los índices ('for i in 0..{p.by_for[1]}.len()')"))
            else:
                msg += (tr(f". Use '{p.name_str}' only before this line",
                    f". Usa '{p.name_str}' solo antes de esta línea") if getattr(p, "is_carrier", False) else
                        tr(f". Use '{p.name_str}' only before this line, or take the slice again afterwards",
                            f". Usa '{p.name_str}' solo antes de esta línea, o toma el pedazo de nuevo después"))
        self.rev.fail(msg, node)


class SliceChecker:
    """Revisa los `let p = v[a..b]` de una fn. `fallar(msg, nodo)` registra un
    error. Marca cada pedazo guardado (`_pedazo_ok`) para que el checker lo
    deje pasar."""

    def __init__(self, functions, vec_fixed, fixed_reasons, borrowed, still, still_reasons, fail,
                 returned=None, carried=None):
        self.returned_fns = returned or {}    # nombre -> de qué parámetros devuelve un pedazo (2.5b)
        self.returns_view = False         # la fn que se revisa devuelve pedazos
        # nombre -> (ruta, parámetro, camino): lo que devuelve la fn guarda, en esa
        # ruta, un pedazo de ese parámetro (`fn capa(p: Vec<f64>) -> Capa { return
        # Capa { w: p[0..4] } }` da {((".", "w"),), 0, ())})
        self.carried = carried or {}
        self._returns_list = []
        self.functions_map = functions          # nombre -> FnDecl
        self.fixed_vecs = vec_fixed
        self.fixed_reasons = fixed_reasons
        self.borrowed_map = borrowed
        self.still = still
        self.still_reasons = still_reasons
        self._fail_fn = fail
        self._seen = set()
        self._locals_set = [set()]

    def fail(self, msg, node):
        key = (id(node), msg)
        if key not in self._seen:
            self._seen.add(key)
            self._fail_fn(msg, node)

    def is_variable(self, name, call):
        """True si `nombre(...)` llama a un valor fn guardado en una variable (o a
        algo que no es una fn del programa): no se sabe qué hace con el Vec."""
        return getattr(call, "_callee_is_local", False) or name not in self.functions_map \
            or bool(self.functions_map[name].type_params) or self.functions_map[name].is_task

    def arg_reason(self, fname, j, is_slice):
        """Por qué el parámetro j de fname no puede recibir un pedazo (o un Vec que
        un pedazo mira)."""
        decl = self.functions_map.get(fname)
        if decl is None or j >= len(decl.params):
            return None
        p = decl.params[j]
        if j in self.borrowed_map.get(fname, ()):
            because = self.fixed_reasons.get(fname, {}).get(j)
            if is_slice:
                return (tr(f"a slice cannot be passed to {fname}() in '{p.name}': it may change its length",
                    f"a {fname}() no se le puede pasar un pedazo en '{p.name}': puede cambiarle el largo")
                        + (f" ({because})" if because else "") + tr(", and a slice neither grows nor shrinks",
                            ", y un pedazo no se agranda ni se achica"))
            return tr("may change its length", "puede cambiarle el largo") + (f" ({because})" if because else "")
        if is_slice:
            return (tr(f"a slice cannot be passed to {fname}() in '{p.name}': it keeps that Vec "
                    f"(receives it moved), and a slice is a view of another Vec, not a Vec of its own",
                f"a {fname}() no se le puede pasar un pedazo en '{p.name}': se queda con ese Vec "
                    f"(lo recibe movido), y un pedazo es una vista de otro Vec, no un Vec propio"))
        return tr("it keeps it (receives it moved)",
            "se queda con él (lo recibe movido)")

    # -- la fn ---------------------------------------------------------------
    def calls_view(self, expr):
        """`f(...)` con f una fn del programa que devuelve un pedazo de un parámetro."""
        return (isinstance(expr, Call) and isinstance(expr.callee, Ident)
                and bool(self.returned_fns.get(expr.callee.name)) and not self.is_variable(expr.callee.name, expr))

    def calls_carry(self, expr):
        """`f(...)` con f una fn del programa que devuelve algo que guarda un pedazo
        de un parámetro."""
        return (isinstance(expr, Call) and isinstance(expr.callee, Ident)
                and bool(self.carried.get(expr.callee.name)) and not self.is_variable(expr.callee.name, expr))

    def collect(self, decl):
        """Solo la primera pasada (sin reglas ni errores): qué guarda, y de qué
        parámetros, lo que devuelve cada `return` de la fn. [(sentencia, {(ruta,
        índice de parámetro o None, camino)})]"""
        self._mark_variable_calls(decl)
        self.returns_view = bool(self.returned_fns.get(decl.name))
        self._pending = []
        self._carriers = []
        self._returns_list = []
        self._over_acc = {}
        self._slice_block(decl.body.stmts, {})
        params = {p.name: i for i, p in enumerate(decl.params)}
        out = []
        for node, port, local_names in self._returns_list:
            entries = set()
            for path, f, _, q in port.routes():
                for c in _resolve(f, q.over):
                    if c[0] in local_names or c[0] not in params or len(c) > 7:
                        entries.add((path, None, ()))
                    else:
                        entries.add((path, params[c[0]], _suffix(c)))
            out.append((node, entries))
        return out

    def check_fn(self, decl):
        self._mark_variable_calls(decl)
        self.returns_view = bool(self.returned_fns.get(decl.name))
        self._returns_list = []
        # primero, qué pedazos hay y a qué nombra cada nombre (un pedazo guardado
        # es otro nombre de un trozo de su Vec); después, las reglas de cada uno
        self._pending = []
        self._carriers = []
        self._over_acc = {}
        self._slice_block(decl.body.stmts, {})
        for ped, is_slice, cam, stmts in self._pending:
            if ped is None:
                self.fail(is_slice, cam)  # un error del let mismo: (None, mensaje, nodo, None)
            elif is_slice:
                _Frozen(self, ped, cam, True).walk_statements(stmts)
            else:
                # cada Vec que el pedazo puede mirar (ya están todos: las
                # reasignaciones se juntaron en la primera pasada)
                for main_source in ped.real_sources_of():
                    if main_source[0] != ped.name_str:
                        _Frozen(self, ped, main_source, False).walk_statements(stmts)
        for port in self._carriers:
            self._carrier_rules(port)

    def _carrier_rules(self, port):
        """Una variable que guarda pedazos (2.5c): lo que mira existe desde antes
        que ella y no cambia de largo mientras ella (o un pedazo de ella) se usa,
        y ella no sale de la fn."""
        routes = port.routes()
        if not routes:
            return
        bad = False
        for _, f, node, q in routes:
            for c in _resolve(f, q.over):
                if _declares(port.rest, c[0]):
                    bad = True
                    self.fail(tr(f"'{port.name_str}' (line {port.line_no}) starts keeping a slice of '{c[0]}', "
                                f"which is declared after '{port.name_str}': it could stop existing "
                                f"while '{port.name_str}' still looks at it. Declare '{c[0]}' before "
                                f"'{port.name_str}'",
                        f"'{port.name_str}' (línea {port.line_no}) pasa a guardar un pedazo de '{c[0]}', "
                                f"que se declara después que '{port.name_str}': podría dejar de existir "
                                f"mientras '{port.name_str}' todavía lo mira. Declara '{c[0]}' antes que "
                                f"'{port.name_str}'"), node)
        if bad:
            return
        names = {port.name_str} | port.alias
        last = -1
        for k, st in enumerate(port.rest):
            if any(mentions(st, n) for n in names):
                last = k
        zone = port.rest[:last + 1]
        for main_source in port.real_sources_of():
            if main_source[0] != port.name_str:
                _Frozen(self, port, main_source, False).walk_statements(zone)
        _Carried(self, port).walk_statements(port.rest)

    def _mark_variable_calls(self, decl):
        """Marca las llamadas `f(...)` donde f es un parámetro o una variable (un
        valor fn), no una fn del programa."""
        local_names = {p.name for p in decl.params}

        def join(n):
            if isinstance(n, LetStmt):
                local_names.add(n.name)
            if isinstance(n, (Node, list, tuple, dict)):
                for h in child_nodes(n):
                    join(h)
        join(decl.body)

        def mark(n):
            if isinstance(n, Call) and isinstance(n.callee, Ident) and n.callee.name in local_names:
                n._callee_is_local = True
            if isinstance(n, (Node, list, tuple, dict)):
                for h in child_nodes(n):
                    mark(h)
        mark(decl.body)

    def _slice_block(self, stmts, pieces):
        """`pedazos`: nombre -> _Pedazo de los que están a la vista."""
        pieces = dict(pieces)
        for i, stmt in enumerate(stmts):
            if isinstance(stmt, LetStmt) and (isinstance(stmt.expr, SliceExpr) or self.calls_view(stmt.expr)):
                self._let_slice(stmt, stmts[i + 1:], pieces)
                continue
            if isinstance(stmt, LetStmt):
                # otra variable con ese nombre. Toda variable puede llegar a guardar
                # pedazos adentro (2.5c): `let c = Capa { w: v[0..4] }`, o más
                # adelante `red.push(c)`, `c.w = v[a..b]`
                self._descend(stmt.expr, pieces)
                port = _Carrier(stmt.name, getattr(stmt, "line", None), stmts[i + 1:])
                port.by_call = getattr(stmt, "from_call", None)
                self._carriers.append(port)
                if stmt.expr is not None:
                    self._store(port, (), self._payload(stmt.expr, pieces), pieces)
                pieces[stmt.name] = port
                continue
            self._descend(stmt, pieces)

    def _descend(self, node, pieces):
        if isinstance(node, Ident):
            node._view = _slice_of(pieces, node.name)
            node._carry = _carrier_of(pieces, node.name)
        elif isinstance(node, MethodCall) and node.method == "push" and len(node.args) == 1 \
                and path_of(node.obj) is not None:
            # `red.push(Capa { w: v[0..4] })`, `red.push(c)`: red pasa a guardar eso
            self._descend(node.obj, pieces)
            self._descend(node.args[0], pieces)
            self._insert(path_of(node.obj), ((IDX, None),), node.args[0], pieces)
        elif isinstance(node, AssignStmt) and _slice_of(pieces, getattr(node.target, "name", None)) is None \
                and path_of(node.target) is not None \
                and not (isinstance(node.target, Ident)
                         and (isinstance(node.expr, SliceExpr) or self.calls_view(node.expr))):
            # `c.w = v[a..b]`, `red[i] = Capa { ... }`, `c = otra`
            self._descend(node.target, pieces)
            self._descend(node.expr, pieces)
            self._insert(path_of(node.target), (), node.expr, pieces)
        elif isinstance(node, ReturnStmt) and not self.returns_view and node.expr is not None:
            # `return c`, `return Capa { w: p[a..b] }`, `return armar(p)`: lo devuelto
            # puede guardar pedazos de los parámetros (resolve_llevadas revisa que no
            # sean de algo local); quien llama lo recibe como una variable que los guarda
            self._descend(node.expr, pieces)
            self._over_acc = {}
            load = self._payload(node.expr, pieces)
            if load:
                port = _Carrier("lo devuelto", getattr(node, "line", None), ())
                self._store(port, (), load, pieces)
                self._returns_list.append((node, port, set(pieces)))
        elif isinstance(node, ReturnStmt) and self.returns_view:
            # `return v[a..b]`, `return p`, `return otra(v)`: la fn devuelve pedazos
            # de sus parámetros (resolve_devueltas ya revisó que todos lo sean)
            self._descend(node.expr, pieces)
            self._sources_of(node.expr, pieces)
        elif (isinstance(node, AssignStmt) and isinstance(node.target, Ident) and _slice_of(pieces, node.target.name)
              and not pieces[node.target.name].mutable and isinstance(node.expr, SliceExpr)):
            # `p = w[c..d]` sin `mut`: el error es del checker ("declárala con 'let
            # mut'"); el pedazo de la derecha no suma otro error
            node.target._view = pieces[node.target.name]
            self._descend(node.expr, pieces)
            if path_of(node.expr.obj) is not None:
                node.expr._slice_ok = True
        elif (isinstance(node, AssignStmt) and isinstance(node.target, Ident)
              and _slice_of(pieces, node.target.name) and pieces[node.target.name].mutable):
            # `p = w[c..d]` con `let mut p = v[a..b]`: p puede mirar también w
            ped = pieces[node.target.name]
            node.target._view = ped
            self._descend(node.expr, pieces)
            self._over_acc = {}
            new = self._sources_of(node.expr, pieces)
            if new is None:
                return  # no es un pedazo: lo dice la regla del pedazo mismo (destino)
            node._reassigns_slice = True
            self._note_over(ped)
            for f in new:
                if _declares(ped.rest, f[0][0]):
                    # un Vec declarado después que el pedazo puede dejar de existir
                    # antes (el de un bloque de adentro, seguro): el pedazo quedaría
                    # mirando memoria suelta. Lo que mira un pedazo existe desde antes
                    self._pending.append((None, (
                        tr(f"'{ped.name_str}' (line {ped.line_no}) is assigned a slice of '{f[0][0]}', which is "
                        f"declared after '{ped.name_str}': it could stop existing while "
                        f"'{ped.name_str}' still looks at it. Declare '{f[0][0]}' before '{ped.name_str}'",
                            f"a '{ped.name_str}' (línea {ped.line_no}) se le asigna un pedazo de '{f[0][0]}', que se "
                        f"declara después que '{ped.name_str}': podría dejar de existir mientras "
                        f"'{ped.name_str}' todavía lo mira. Declara '{f[0][0]}' antes que '{ped.name_str}'")),
                        node, None))
                elif f not in ped.sources_list:
                    ped.sources_list.append(f)
        elif isinstance(node, Block):
            self._slice_block(node.stmts, pieces)
        elif isinstance(node, ForStmt):
            self._descend(node.start, pieces)
            self._descend(node.end, pieces)
            inside = dict(pieces)
            inside.pop(node.var, None)
            self._slice_block(node.body.stmts, inside)
        elif isinstance(node, (Node, list, tuple, dict)):
            for h in child_nodes(node):
                self._descend(h, pieces)

    def _note_over(self, who):
        """Lo que `_fuentes_de` acaba de ver que es de un portador: `quien` (un
        pedazo o un portador) mira adentro de él."""
        for name, port in self._over_acc.items():
            if who.over.get(name, port) is not port:
                # dos variables distintas con el mismo nombre (una tapa a la otra)
                # y `quien` mira adentro de las dos: no se sigue cuál es cuál
                self._pending.append((None, (
                    tr(f"'{who.name_str}' looks inside two different variables named '{name}': "
                    f"give one of them another name",
                        f"'{who.name_str}' mira adentro de dos variables distintas que se llaman '{name}': "
                    f"ponle otro nombre a una de las dos")), port.rest[0] if port.rest else None, None))
                continue
            who.over[name] = port
            if isinstance(who, _Slice):
                port.alias.add(who.name_str)
            else:
                port.alias.add(who.name_str)
                port.alias |= who.alias

    def _payload(self, expr, pieces):
        """Los pedazos que `expr` lleva adentro: [(ruta, camino del Vec mirado o
        None, portador que se mueve o None, nodo)]. Un pedazo o una fn que
        devuelve uno, un struct o un `[...]` que los tiene, o una variable que ya
        guarda alguno. Marca los pedazos para que el checker los deje pasar."""
        if isinstance(expr, StructLit):
            return [(((".", field_c),) + r, f, q, n)
                    for field_c, e in expr.fields.items() for r, f, q, n in self._payload(e, pieces)]
        if isinstance(expr, ArrayLit):
            return [(((IDX, None),) + r, f, q, n) for e in expr.elems for r, f, q, n in self._payload(e, pieces)]
        if isinstance(expr, Ident):
            port = _carrier_of(pieces, expr.name)
            return [((), None, port, expr)] if port is not None else []
        if isinstance(expr, SliceExpr) or self.calls_view(expr):
            sources = self._sources_of(expr, pieces)
            return [((), f, None, expr) for f, _ in sources or ()]
        if self.calls_carry(expr):
            # `armar(params)`: lo que devuelve guarda pedazos de lo que se le pasó
            expr._carry_ok = True
            out = []
            for path, k, suf in sorted(self.carried[expr.callee.name], key=repr):
                if k is None or k >= len(expr.args):
                    continue
                a = expr.args[k]
                if self.calls_view(a):
                    bases = [b for b, _ in self._sources_of(a, pieces) or ()]
                else:
                    cam = path_of(a.obj if isinstance(a, SliceExpr) else a)
                    if cam is None:
                        self._pending.append((None, (
                            tr(f"what {expr.callee.name}() returns keeps a slice of what it receives, and here "
                            f"it receives a Vec that is not in any variable: nobody would release it. Store "
                            f"the Vec first ('let v = ...') and pass it 'v'",
                                f"lo que devuelve {expr.callee.name}() guarda un pedazo de lo que recibe, y acá "
                            f"recibe un Vec que no está en ninguna variable: nadie lo soltaría. Guarda "
                            f"primero el Vec ('let v = ...') y pásale 'v'")), a, None))
                        continue
                    prev = _slice_of(pieces, cam[0])
                    if prev is not None:
                        self._over_acc.update(prev.over)
                    elif _carrier_of(pieces, cam[0]):
                        self._over_acc[cam[0]] = pieces[cam[0]]
                    bases = real_sources(cam, prev) if prev is not None else [cam]
                out += [(path, b + suf, None, expr) for b in bases]
            return out
        return []

    def _targets(self, cam, pieces):
        """A qué variables de la fn (portadores) pertenece el lugar `cam`, y por qué
        camino adentro de cada una: [(portador, ruta)]. [] si no es de una variable
        de un let de esta fn (un parámetro, la variable de un bucle)."""
        port = _carrier_of(pieces, cam[0])
        if port is not None:
            return [(port, _suffix(cam))]
        ped = _slice_of(pieces, cam[0])
        if ped is None:
            return []
        out = []
        for c in real_sources(cam, ped):
            port = ped.over.get(c[0])
            if port is None:
                return []
            out.append((port, _suffix(c)))
        return out

    def _insert(self, cam, extra, expr, pieces):
        self._over_acc = {}
        load = self._payload(expr, pieces)
        if not load:
            return
        targets = self._targets(cam, pieces)
        if not targets:
            for _, f, _, node in load:
                if f is not None:
                    self._pending.append((None, (
                        tr(f"a slice is only kept inside a variable of this fn (a 'let'): "
                        f"'{path_text(cam)}' comes from outside (a parameter, the variable of a loop), and "
                        f"the slice could still be there when the Vec it looks at no longer exists",
                            f"un pedazo se guarda solo adentro de una variable de esta fn (un 'let'): "
                        f"'{path_text(cam)}' viene de afuera (un parámetro, la variable de un bucle), y "
                        f"el pedazo podría seguir ahí cuando el Vec que mira ya no exista")), node, None))
            return  # (una variable que guarda pedazos: lo dice su regla, _Llevado)
        for port, path in targets:
            self._store(port, path + extra, load, pieces, record=False)
        for port, _ in targets:
            self._note_over(port)

    def _store(self, port, path, load, pieces, record=True):
        for r, f, other, node in load:
            if other is not None:
                if other is not port:
                    port.includes.append((path + r, other, node))
                node._move_ok = True
            else:
                port.direct.append((path + r, f, node))
        if record:
            self._note_over(port)

    def _sources_of(self, expr, pieces):
        """Lo que mira el pedazo `expr` (un `v[a..b]`, o el nombre de otro pedazo
        guardado): la lista de (camino del Vec de más afuera, desde). None si
        `expr` no es un pedazo de un lugar."""
        if isinstance(expr, Ident) and _slice_of(pieces, expr.name):
            self._over_acc.update(pieces[expr.name].over)
            return list(pieces[expr.name].sources_list)
        if self.calls_view(expr):
            # `mitad(w)`: un pedazo de lo que se le pasó en los parámetros de los
            # que la fn devuelve un pedazo (2.5b)
            expr._view_ok = True
            out = []
            for k, suf in sorted(self.returned_fns[expr.callee.name], key=repr):
                if k is None or k >= len(expr.args):
                    continue
                a = expr.args[k]
                if self.calls_view(a):
                    # `mitad(mitad(w))`: un pedazo de lo que mira el de adentro
                    for base, _ in self._sources_of(a, pieces) or ():
                        if (base + suf, None) not in out:
                            out.append((base + suf, None))
                    continue
                cam = path_of(a.obj if isinstance(a, SliceExpr) else a)
                if cam is None:
                    self._pending.append((None, (
                        tr(f"{expr.callee.name}() returns a slice of what it receives, and here it receives a Vec that is not "
                        f"in any variable: nobody would release it, and the slice would be looking at released "
                        f"memory. Store the Vec first ('let v = ...') and pass it 'v'",
                            f"{expr.callee.name}() devuelve un pedazo de lo que recibe, y acá recibe un Vec que no "
                        f"está en ninguna variable: nadie lo soltaría, y el pedazo quedaría mirando memoria "
                        f"suelta. Guarda primero el Vec ('let v = ...') y pásale 'v'")), a, None))
                    continue
                prev = _slice_of(pieces, cam[0])
                if prev is not None:
                    self._over_acc.update(prev.over)
                elif _carrier_of(pieces, cam[0]):
                    self._over_acc[cam[0]] = pieces[cam[0]]
                for base in (real_sources(cam, prev) if prev is not None else [cam]):
                    if (base + suf, None) not in out:
                        out.append((base + suf, None))
            return out or None
        if not isinstance(expr, SliceExpr):
            return None
        cam = path_of(expr.obj)
        if cam is None:
            return None
        expr._slice_ok = True
        d = expr.from_pos
        start_from = d.value if isinstance(d, NumLit) and isinstance(d.value, int) and not isinstance(d.value, bool) else None
        prev = _slice_of(pieces, cam[0])
        if prev is None:
            if _carrier_of(pieces, cam[0]):
                self._over_acc[cam[0]] = pieces[cam[0]]
            return [(cam, start_from)]
        self._over_acc.update(prev.over)
        # un pedazo de un pedazo (o de algo de adentro de uno: `p[0][a..b]`) mira
        # el Vec de más afuera
        out = []
        for f in prev.sources_list:
            c = real_sources(cam, _Slice(prev.name_str, None, [f]))[0]
            d0 = f[1]
            dd = start_from + d0 if len(cam) == 1 and start_from is not None and d0 is not None else None
            if (c, dd) not in out:
                out.append((c, dd))
        return out

    def _let_slice(self, stmt, rest, pieces):
        self._descend(stmt.expr, pieces)
        self._over_acc = {}
        sources = self._sources_of(stmt.expr, pieces)
        if sources is None:
            return  # no es un lugar: el checker ya lo dice
        ped = _Slice(stmt.name, getattr(stmt, "line", None), sources, getattr(stmt, "from_for", None),
                      mutable=stmt.mutable)
        ped.rest = rest
        ped.by_call = getattr(stmt, "from_call", None)
        self._note_over(ped)
        main_source = ped.main_source
        if isinstance(stmt.expr, SliceExpr):
            ped.text_str = _use_text(stmt.expr.obj, main_source)
        # 1. el pedazo mismo, hasta el final del bloque
        self._pending.append((ped, True, (stmt.name,), rest))
        # 2. el Vec de origen, mientras el pedazo se usa
        last = -1
        for k, s in enumerate(rest):
            if mentions(s, stmt.name):
                last = k
            if isinstance(s, LetStmt) and s.name == stmt.name:
                break  # otra variable con ese nombre: lo que sigue ya no es este pedazo
        self._pending.append((ped, False, None, rest[:last + 1]))
        pieces[stmt.name] = ped


# ---------------------------------------------------------------------------
# Fns que devuelven un pedazo de un parámetro (2.5b)
# ---------------------------------------------------------------------------

LOCAL = (None, ())   # un pedazo de algo que no es de un parámetro


def _suffix(cam):
    """Los tramos de un camino después de su raíz, con cualquier índice."""
    return tuple((IDX, None) if part[0] == IDX else part for part in cam[1:])


def _cap(sources):
    """Un camino que no para de crecer (una fn recursiva que devuelve un pedazo de
    `c.sub`, de `c.sub.sub`, ...) no se sigue: cuenta como algo que no es de un
    parámetro, y la fn da su error en vez de colgar al compilador."""
    return {f if f[0] is None or len(f[1]) <= 6 else LOCAL for f in sources}


def lift_calls(items, name_of, counter):
    """Baja el uso directo de lo que devuelve una fn de pedazos (`print(mitad(w))`,
    `mitad(w).sum()`, `f(mitad(w))`, `armar(p).w`) a lo que ya tiene sus reglas:

        let _vistaK = mitad(w)     # justo antes de la sentencia
        print(_vistaK)

    `nombre_de(call)` da el nombre de la fn si la llamada devuelve un pedazo (o
    algo que guarda uno), o None. Solo se sube lo que se evalúa una vez y antes
    que cualquier otra llamada de la sentencia (el orden en que corren las cosas
    no cambia). `contador` ([n]) es del programa: los nombres no dependen de qué
    se compiló antes en el mismo proceso. No se sube desde la condición de un while, ni del lado derecho de
    and/or, ni si antes hay otra llamada. Lo que no se sube queda como estaba, y
    el checker pide guardarlo con let. Devuelve cuántas subió."""
    count = [0]

    def roots(st):
        if isinstance(st, (ExprStmt, LetStmt, ReturnStmt)):
            return ["expr"]
        if isinstance(st, AssignStmt):
            return ["target", "expr"]
        if isinstance(st, IfStmt):
            return ["cond"]
        if isinstance(st, ForStmt):
            return ["start", "end"]
        return []

    def block(blk):
        i = 0
        while i < len(blk.stmts):
            st = blk.stmts[i]
            new = []
            dirty = [False]

            def look_at(n, where):
                """Recorre en el orden en que se evalúa; devuelve el nodo o su reemplazo."""
                if isinstance(n, (Block, IfExpr)) or not isinstance(n, Node):
                    return n
                if isinstance(n, BinOp) and n.op in ("and", "or"):
                    n.left = look_at(n.left, "op")
                    dirty[0] = True   # el lado derecho puede no correr: nada de ahí se sube
                    return n
                fname = name_of(n) if isinstance(n, Call) else None
                if fname is not None and not dirty[0] and where in ("print", "obj", "arg", "op", "field"):
                    counter[0] += 1
                    name = f"_vista{counter[0]}"
                    let = LetStmt(name, n).at(n)
                    let.hidden = True
                    let.from_call = fname
                    new.append(let)
                    count[0] += 1
                    return Ident(name).at(n)
                if isinstance(n, PrintExpr):
                    n.args = [look_at(a, "print") for a in n.args]
                elif isinstance(n, MethodCall):
                    n.obj = look_at(n.obj, "obj")
                    n.args = [look_at(a, "push" if n.method == "push" else "arg") for a in n.args]
                    if n.method not in READING_METHODS:
                        dirty[0] = True   # (los que solo leen no cambian nada: no importa el orden)
                elif isinstance(n, Call):
                    is_view = fname is not None
                    n.args = [look_at(a, "anidada" if is_view else "arg") for a in n.args]
                    if not (isinstance(n.callee, Ident) and n.callee.name in _PURE_FNS):
                        dirty[0] = True
                elif isinstance(n, (IndexExpr, SliceExpr)):
                    n.obj = look_at(n.obj, "obj")
                    for k in ("index", "from_pos", "to_pos"):
                        if hasattr(n, k):
                            setattr(n, k, look_at(getattr(n, k), "other"))
                elif isinstance(n, FieldAccess):
                    n.obj = look_at(n.obj, "field")
                elif isinstance(n, BinOp):
                    n.left = look_at(n.left, "op")
                    n.right = look_at(n.right, "op")
                elif isinstance(n, UnaryOp):
                    n.expr = look_at(n.expr, "op")
                else:
                    # cualquier otra cosa (un literal de struct, Some(...), spawn, ?):
                    # nada de adentro se sube, y lo que sigue ya no es lo primero
                    if any(isinstance(h, Node) for h in child_nodes(n)):
                        dirty[0] = True
                return n

            for attr in roots(st):
                setattr(st, attr, look_at(getattr(st, attr), "root"))
            blk.stmts[i:i] = new
            i += len(new) + 1

    def find(n):
        if isinstance(n, Block):
            block(n)
        if isinstance(n, (Node, list, tuple, dict)):
            for h in child_nodes(n):
                find(h)

    for it in items:
        if isinstance(it, FnDecl):
            find(it.body)
    return count[0]


_PURE_FNS = frozenset(["to_f64", "to_f32", "to_i32", "to_i64", "len", "to_str", "abs", "sqrt", "count_ones", "trailing_zeros", "highest_bit",
                                    "bits_f32", "f32_from_bits", "bits_f64", "f64_from_bits",
                                    "min", "max"])


def _returns_of(decl, table):
    """Los `return` de una fn, cada uno con lo que mira lo que devuelve:
    [(sentencia, fuentes o None)]. `fuentes` es un conjunto de (índice del
    parámetro, camino desde él) -- (0, ()) para `return v[a..b]` con v el primer
    parámetro, (1, ((".", "pesos"),)) para `return c.pesos[a..b]` -- o LOCAL si el
    pedazo es de un Vec que no llegó por un parámetro. None si no devuelve un
    pedazo. Sigue los pedazos guardados (`let p = v[a..b]`, `p = w[c..d]`) y las
    llamadas a otras fns de `tabla`, con el alcance de cada nombre."""
    views = {}      # id del let -> conjunto de fuentes (crece hasta un punto fijo)
    returns = []
    change = [True]

    def of_place(expr, env):
        c = path_of(expr)
        if c is None:
            return {LOCAL}
        v = env.get(c[0])
        if isinstance(v, int) and not isinstance(v, bool):
            return _cap({(v, _suffix(c))})
        if isinstance(v, set):
            return _cap({(k, s + _suffix(c)) if k is not None else LOCAL for k, s in v})
        return {LOCAL}

    def view(expr, env):
        if isinstance(expr, SliceExpr):
            return of_place(expr.obj, env)
        if isinstance(expr, Ident) and isinstance(env.get(expr.name), set):
            return set(env[expr.name])
        if (isinstance(expr, Call) and isinstance(expr.callee, Ident) and expr.callee.name not in env
                and table.get(expr.callee.name)):
            out = set()
            for k, suf in table[expr.callee.name]:
                if k is None or k >= len(expr.args):
                    continue
                a = expr.args[k]
                base = view(a, env)
                if base is None:
                    base = of_place(a, env)
                out |= {(kk, s + suf) if kk is not None else LOCAL for kk, s in base}
            return _cap(out)
        return None

    def block(stmts, env):
        env = dict(env)
        for st in stmts:
            look_at(st, env)

    def look_at(node, env):
        if isinstance(node, Block):
            return block(node.stmts, env)
        if isinstance(node, LetStmt):
            look_at(node.expr, env)
            v = view(node.expr, env)
            if v is None:
                env[node.name] = None
            else:
                s = views.setdefault(id(node), set())
                if not v <= s:
                    s |= v
                    change[0] = True
                env[node.name] = s
            return
        if isinstance(node, AssignStmt) and isinstance(node.target, Ident) \
                and isinstance(env.get(node.target.name), set):
            v = view(node.expr, env)
            s = env[node.target.name]
            if v is not None and not v <= s:
                s |= v
                change[0] = True
            return
        if isinstance(node, ReturnStmt):
            look_at(node.expr, env)
            returns.append((node, view(node.expr, env) if node.expr is not None else None))
            return
        if isinstance(node, ForStmt):
            look_at(node.start, env)
            look_at(node.end, env)
            inside = dict(env)
            inside[node.var] = None
            return block(node.body.stmts, inside)
        if isinstance(node, (Node, list, tuple, dict)):
            for h in child_nodes(node):
                look_at(h, env)

    env0 = {p.name: i for i, p in enumerate(decl.params)}
    while change[0]:
        change[0] = False
        returns.clear()
        block(decl.body.stmts, env0)
    return returns


def resolve_carried(items, returned, structs, problems=None):
    """nombre -> frozenset de (ruta, índice de parámetro, camino): lo que devuelve
    la fn guarda en `ruta` un pedazo de ese parámetro. Con `fn capa(p: Vec<f64>,
    a: i32) -> Capa { return Capa { w: p[a..a + 4] } }`, en quien llama `let c =
    capa(params, 0)` es una variable que guarda un pedazo de `params` (2.5c). Se
    deduce con la primera pasada del Revisor, hasta un punto fijo. Un pedazo de
    algo que no llegó por un parámetro queda en `problemas`. Solo fns normales
    que devuelven un struct o un Vec."""
    functions = {it.name: it for it in items if isinstance(it, FnDecl)}
    fns = {name: d for name, d in functions.items()
           if not d.is_task and not d.type_params
           and getattr(d.return_type, "name", None) in set(structs) | {"Vec"}
           and not returned.get(name)}
    table = {name: frozenset() for name in fns}

    def returns(decl):
        rev = SliceChecker(functions, {}, {}, {}, {}, {}, lambda *a, **k: None,
                      returned=returned, carried=table)
        return rev.collect(decl)

    change = True
    iterations = 0
    while change and iterations < 12:
        change = False
        iterations += 1
        for name, decl in fns.items():
            together = set()
            for _, entries in returns(decl):
                together |= entries
            if not together <= table[name]:
                table[name] = table[name] | frozenset(together)
                change = True
    if problems is not None:
        for name, decl in fns.items():
            if not table[name]:
                continue
            for st, entries in returns(decl):
                if any(k is None for _, k, _ in entries):
                    problems.append((st, (
                        tr(f"what '{name}' returns keeps a slice of a Vec that did not arrive through a "
                        f"parameter: that Vec stops existing when the fn returns, and the slice would be "
                        f"pointing at nothing. Keep slices of a parameter, or a Vec of its own",
                            f"lo que devuelve '{name}' guarda un pedazo de un Vec que no llegó por un "
                        f"parámetro: ese Vec deja de existir cuando la fn vuelve, y el pedazo quedaría "
                        f"apuntando a nada. Guarda pedazos de un parámetro, o un Vec propio"))))
    return table


def resolve_returned(items, problems=None):
    """nombre -> frozenset de (índice de parámetro, camino desde él): de qué
    devuelve un pedazo cada fn (`fn mitad(v: Vec<f64>) -> Vec<f64> { return
    v[0..v.len() / 2] }` da {(0, ())}). Vacío si la fn no devuelve pedazos. En
    quien llama, `let p = mitad(w)` es un pedazo de `w`.

    Una fn devuelve siempre pedazos o siempre un Vec propio (quien recibe el
    resultado tiene que saber si lo suelta), y un pedazo devuelto es de algo que
    llegó por un parámetro (lo local deja de existir al volver). Lo que no cumple
    queda en `problemas` (una lista de (nodo, mensaje)). Solo fns normales: ni
    tasks ni genéricas."""
    fns = {it.name: it for it in items
           if isinstance(it, FnDecl) and not it.is_task and not it.type_params
           and getattr(it.return_type, "name", None) == "Vec"}
    table = {name: frozenset() for name in fns}
    change = True
    while change:
        change = False
        for name, decl in fns.items():
            sources = set()
            for _, v in _returns_of(decl, table):
                if v is not None:
                    sources |= v
            if not sources <= table[name]:
                table[name] = table[name] | frozenset(sources)
                change = True
    if problems is not None:
        for name, decl in fns.items():
            if not table[name]:
                continue
            for st, v in _returns_of(decl, table):
                if v is None:
                    problems.append((st, (
                        tr(f"'{name}' returns a slice in another 'return' and here a Vec of its own: an fn always returns "
                        f"slices or always a Vec of its own, because whoever receives the result has to "
                        f"know whether to release it. To return the whole Vec as a slice, 'return v[0..v.len()]'",
                            f"'{name}' devuelve un pedazo en otro 'return' y acá un Vec propio: una fn devuelve "
                        f"siempre pedazos o siempre un Vec propio, porque quien recibe el resultado tiene que "
                        f"saber si lo suelta. Para devolver el Vec entero como pedazo, 'return v[0..v.len()]'"))))
                elif LOCAL in v:
                    problems.append((st, (
                        tr(f"'{name}' returns a slice of a Vec that did not arrive through a parameter: that Vec stops "
                        f"existing when the fn returns, and the slice would be pointing at nothing. Return the Vec "
                        f"itself, or a slice of a parameter. (This also shows up if the slice is of "
                        f"something deeper and deeper inside the parameter, as in a recursive fn: that "
                        f"is not tracked yet)",
                            f"'{name}' devuelve un pedazo de un Vec que no llegó por un parámetro: ese Vec deja de "
                        f"existir cuando la fn vuelve, y el pedazo quedaría apuntando a nada. Devuelve el Vec "
                        f"mismo, o un pedazo de un parámetro. (También sale esto si el pedazo es de "
                        f"algo cada vez más adentro del parámetro, como en una fn recursiva: eso "
                        f"todavía no se sigue)"))))
    return table


def tasks_returning_slices(items, returned, carried, structs):
    """[(tarea, sentencia)]: los `return` de una task que devuelven un pedazo, o algo que guarda uno. Lo que mira
    (un parámetro o un Vec suyo) se suelta cuando la task termina, o es de quien se lo prestó: no puede salir."""
    functions, out = {it.name: it for it in items if isinstance(it, FnDecl)}, []
    for d in functions.values():
        kind = getattr(d.return_type, "name", None) if d.is_task else None
        if kind == "Vec":
            out += [(d, st) for st, v in _returns_of(d, returned) if v is not None]
        if kind in set(structs) | {"Vec"}:
            rev = SliceChecker(functions, {}, {}, {}, {}, {}, lambda *a, **k: None, returned=returned, carried=carried)
            out += [(d, st) for st, entries in rev.collect(d) if entries]
    return out


# ---------------------------------------------------------------------------
# Parámetros mirados por un pedazo
# ---------------------------------------------------------------------------

def resolve_views(items, structs=None, generics=None, deep_views=None):
    """nombre -> frozenset de los índices de los parámetros de los que la fn toma
    un pedazo (`v[a..b]`, de él o de algo suyo: `c.pesos[a..b]`), o que le pasa a
    otra fn que lo hace. Mientras esa fn corre hay una vista de ese parámetro: el
    mismo Vec no puede llegarle además por otro parámetro que lo agrande.

    Si se pasa `hondas` (un dict), se llena con nombre -> frozenset de los
    parámetros mirados *por adentro*: el pedazo no es del parámetro mismo sino de
    algo que tiene adentro (`a[0][x..y]`, `c.pesos[x..y]`), o es de un Vec cuyos
    elementos tienen Vec adentro (por ese pedazo se llega a ellos). Para esos no
    alcanza con que el otro parámetro no cambie de largo: `b[0].push(x)` no le
    cambia el largo a `b` y suelta el buffer que `a[0][x..y]` mira. El otro
    tiene que ser quieto. `structs` y `genericos`, como en resolve_quietos."""
    fns = {it.name: it for it in items if isinstance(it, FnDecl)}
    views = {name: set() for name in fns}
    is_deep = {name: set() for name in fns}

    def look_at(node, idx, kinds, found, inside):
        if isinstance(node, SliceExpr):
            c = path_of(node.obj)
            if c is not None and c[0] in idx:
                k = idx[c[0]]
                found.add(k)
                t = path_type(c, kinds[k], structs or {}, generics or {}) if kinds[k] is not None else None
                of_numbers = t is not None and t.name == "Vec" and bool(t.args) and _is_number(t.args[0])
                if len(c) > 1 or not of_numbers:
                    inside.add(k)
        elif isinstance(node, Call) and isinstance(node.callee, Ident) and node.callee.name in fns:
            for j in views[node.callee.name]:
                if j < len(node.args):
                    c = path_of(node.args[j])
                    if c is not None and c[0] in idx:
                        found.add(idx[c[0]])
                        if len(c) > 1 or j in is_deep[node.callee.name]:
                            inside.add(idx[c[0]])
        if isinstance(node, (Node, list, tuple, dict)):
            for h in child_nodes(node):
                look_at(h, idx, kinds, found, inside)

    change = True
    while change:
        change = False
        for name, decl in fns.items():
            idx = {p.name: i for i, p in enumerate(decl.params)}
            kinds = [p.type_ann for p in decl.params]
            found, inside = set(), set()
            look_at(decl.body, idx, kinds, found, inside)
            if not found <= views[name] or not inside <= is_deep[name]:
                views[name] |= found
                is_deep[name] |= inside
                change = True
    if deep_views is not None:
        deep_views.update({name: frozenset(v) for name, v in is_deep.items()})
    return {name: frozenset(v) for name, v in views.items()}


# ---------------------------------------------------------------------------
# Parámetros quietos
# ---------------------------------------------------------------------------
#
# Un parámetro es quieto si la fn no le cambia el largo ni le suelta ningún Vec,
# ni a él ni a nada de lo que tiene adentro (los Vec de sus campos, los Vec de
# un Vec de Vec): solo lee, escribe números (`c.pesos[i] = x`, `c.columnas = 3`)
# y lo pasa a parámetros que también son quietos. Mientras un pedazo mira un Vec
# de `c`, a una fn se le puede pasar `c` solo por un parámetro quieto. Es lo
# mismo que "no cambia de largo" (fresh_owned.resolve_vec_fijos), pero mirando
# también hacia adentro, con los tipos de los campos. Lista blanca.

_SCALARS = SCALAR_TYPES


def _is_number(t):
    return t is not None and t.name in _SCALARS and not t.args


def _is_copy(t):
    """Un valor que se copia al leerlo: un número, un bool o un str."""
    return t is not None and t.name in _SCALARS + ("str",) and not t.args


def path_type(cam, kind, structs, generics):
    """El tipo de un lugar, bajando por los campos y los elementos desde el tipo
    de su raíz. None si no se sabe (un struct genérico, algo que no es un Vec)."""
    for part in cam[1:]:
        if kind is None:
            return None
        if part[0] == IDX:
            kind = kind.args[0] if kind.name == "Vec" and kind.args else None
        else:
            fields = structs.get(kind.name)
            if fields is None or generics.get(kind.name) or kind.args:
                return None
            kind = fields.get(part[1])
    return kind


class _Still(_Walk):
    def __init__(self, items, structs, generics):
        self.fns = {it.name: it for it in items
                    if isinstance(it, FnDecl) and not it.is_task and not it.type_params}
        self.structs = structs
        self.generics = generics
        self.still = {name: set(range(len(d.params))) for name, d in self.fns.items()}
        self.reasons = {name: {} for name in self.fns}

    def run(self):
        change = True
        while change:
            change = False
            for name, decl in self.fns.items():
                if not self.still[name]:
                    continue
                self._current = name
                self._params = {p.name: (i, p.type_ann) for i, p in enumerate(decl.params)}
                self._locals_set = set()
                _merge_locals(decl.body, self._locals_set)
                # los pedazos guardados (`let p = c.capas[a..b]`, el de un `for x in
                # c.capas`) son otro nombre de un lugar: lo que se haga por ellos
                # cuenta para el parámetro
                self._alias = {}
                _merge_aliases(decl.body, self._alias)
                for item_name in self._params:
                    self._alias.pop(item_name, None)
                self._changed = False
                self.walk_statements(decl.body.stmts)
                change = change or self._changed
        return {name: frozenset(v) for name, v in self.still.items()}

    def _drop(self, k, node, cam, what):
        if k in self.still[self._current]:
            self.still[self._current].discard(k)
            line = getattr(node, "line", None)
            self.reasons[self._current].setdefault(
                k, what.replace("{}", f"'{path_text(cam)}'") + (tr(f" (line {line})",
                    f" (línea {line})") if line else ""))
            self._changed = True

    def _unalias(self, cam, depth=0):
        bases = self._alias.get(cam[0])
        if not bases or depth > 6:
            return [cam]
        rest = cam[1:]
        if rest and rest[0][0] == IDX:
            rest = ((IDX, None),) + rest[1:]
        out = []
        for base in bases:
            out += self._unalias(base + rest, depth + 1)
        return out

    def on_use(self, node, cam, ctx):
        if cam[0] in self._alias:
            if (len(cam) == 1 and ctx[0] == "target_of" and isinstance(ctx[1], AssignStmt)
                    and ctx[1].target is node and isinstance(ctx[1].expr, SliceExpr)):
                return  # `p = v[c..d]`: el pedazo pasa a mirar otra cosa
            for c in self._unalias(cam):
                if c[0] not in self._alias:
                    self._on_use(node, c, ctx)
            return
        self._on_use(node, cam, ctx)

    def _on_use(self, node, cam, ctx):
        info = self._params.get(cam[0])
        if info is None:
            return
        k, type_root = info
        if k not in self.still[self._current]:
            return
        t = path_type(cam, type_root, self.structs, self.generics)
        what = ctx[0]
        if what == "reads":
            return
        if what == "method_of":
            m = ctx[1].method
            if m in READING_METHODS or m in ("accumulate", "fill", "copy_from", "accumulate_from"):
                return
            if m in ("set", "replace") and t is not None and t.name == "Vec" and t.args and _is_number(t.args[0]):
                return
            if m == "set" and is_array_name(t):
                return  # `caja[i] = x` en un Array: ni cambia de largo ni suelta nada
            if t is not None and t.name not in ("Vec", "Map") and t.name not in self.structs:
                return  # un método de un str, de un canal...: no toca ningún Vec
            return self._drop(k, node, cam, tr(f"calls .{m}() on {{}}", f"le hace .{m}() a {{}}"))
        if _is_copy(t):
            return  # un número o un texto: se copia
        if what == "method_arg":
            if vec_arg_is_read(ctx[1].method, ctx[2]):
                return
            return self._drop(k, node, cam, tr("moves or stores {}", "mueve o guarda {}"))
        if what == "fn_arg":
            call, j = ctx[1], ctx[2]
            fname = call.callee.name if isinstance(call.callee, Ident) else None
            if fname in self.fns and fname not in self._locals_set and j in self.still[fname]:
                return
            return self._drop(k, node, cam, tr(f"passes {{}} to {fname or 'a function'}(), which may change it",
                f"le pasa {{}} a {fname or 'una función'}(), que puede cambiarlo"))
        if what == "cut":
            if is_array_name(t):
                return  # `for x in caja`: el arreglo no cambia de largo ni suelta nada
            if t is not None and t.name == "Vec" and t.args and _is_number(t.args[0]):
                return  # un pedazo de un Vec de números nunca le cambia el largo
            out = ctx[2]
            if out[0] == "used" and isinstance(out[1], (LetStmt, AssignStmt)) and out[1].expr is ctx[1] \
                    and (isinstance(out[1], LetStmt) or isinstance(out[1].target, Ident)) \
                    and getattr(out[1], "name", getattr(getattr(out[1], "target", None), "name", None)) in self._alias:
                return  # un pedazo guardado: lo que se haga por él se mira por su nombre
            if out[0] == "fn_arg":
                call, j = out[1], out[2]
                fname = call.callee.name if isinstance(call.callee, Ident) else None
                if fname in self.fns and fname not in self._locals_set and j in self.still[fname]:
                    return  # se le pasa a una fn que tampoco cambia nada
            return self._drop(k, node, cam, tr("takes a slice of {}",
                "toma un pedazo de {}"))
        if what == "target_of":
            return self._drop(k, node, cam, tr("gives {} another value",
                "le asigna otro valor a {}"))
        return self._drop(k, node, cam, tr("moves, stores or returns {}", "mueve, guarda o devuelve {}"))


def _merge_aliases(n, alias):
    """nombre -> los lugares de los que es un pedazo guardado (`let p = v[a..b]`,
    `p = w[c..d]`), en toda la fn y sin mirar el alcance (de más, nunca de menos)."""
    if isinstance(n, LetStmt) and isinstance(n.expr, SliceExpr):
        c = path_of(n.expr.obj)
        if c is not None:
            alias.setdefault(n.name, []).append(c)
    elif isinstance(n, AssignStmt) and isinstance(n.target, Ident) and isinstance(n.expr, SliceExpr):
        c = path_of(n.expr.obj)
        if c is not None:
            alias.setdefault(n.target.name, []).append(c)
    if isinstance(n, (Node, list, tuple, dict)):
        for h in child_nodes(n):
            _merge_aliases(h, alias)


def _merge_locals(n, local_names):
    if isinstance(n, LetStmt):
        local_names.add(n.name)
    if isinstance(n, (Node, list, tuple, dict)):
        for h in child_nodes(n):
            _merge_locals(h, local_names)


def resolve_still(items, structs, generics, reasons=None):
    """nombre -> frozenset de los índices de los parámetros quietos de cada fn
    normal. `structs`: nombre -> {campo: tipo}; `genericos`: nombre -> parámetros
    de tipo del struct. Si se pasa `motivos`, se llena con nombre -> {índice: por
    qué ese parámetro no es quieto}."""
    q = _Still(items, structs, generics)
    r = q.run()
    if reasons is not None:
        reasons.update(q.reasons)
    return r
