"""`lend v, mut w { ... }`: prestar un valor a las tareas de un bloque, para leer o, de a pedazos, para escribir.

    lend v {
        let t1 = spawn suma(v, 0, 500)
        let t2 = spawn suma(v, 500, 1000)
        print(t1.join() + t2.join())
    }

Adentro del bloque nadie cambia v: ni quien lo presta, ni las tareas, ni las fn a las que lo pasan. Al
salir (por el final, un return, un break, un `?`, un panic o una cancelación) se espera a las tareas del
bloque antes de que v se pueda soltar o cambiar. Así, sin copiar ni contar referencias, varias tareas
leen lo mismo sin que haya una carrera.

Con `mut`, un Vec de números o bool se presta para escribir. Cada tarea recibe un pedazo (`spawn t(c.px[a..b])`) y nadie
más lo toca: ni quien lo presta, que en el bloque solo le pide `len()`, ni otra tarea, porque dos pedazos que se cruzan son un
panic al lanzarla (lend.c). El resto de `c` queda prestado para leer.

Acá está lo que se decide al compilar:
  - `mark`: qué argumentos de cada `spawn` se prestan y qué parámetros de cada tarea llegan prestados;
  - `resolve_read_only`: qué parámetros de cada fn y tarea solo se leen, también por lo que llaman;
  - `check_body`: que el bloque solo lea lo que prestó.

Es una lista blanca: lo que no se reconoce cuenta como cambiarlo. Un error acá rechaza un programa;
nunca deja pasar uno que cambie lo que otra tarea está leyendo.
"""
from i18n import tr
from parser import (
    AssignStmt, Block, Call, EnumPayload, EnumTag, FnDecl, ForStmt, Ident, LendStmt, LetStmt, MethodCall, Node, ReturnStmt,
    SliceExpr, SpawnExpr, child_nodes,
)
from slices import IDX, _READS, _Walk, is_prefix, path_of, path_text, root_of
from types_ import CHAN_MARK, COMP_MARK, SCALAR_TYPES, SCALAR_TYPES_STR, VEC_LENT_ARGS, vec_arg_is_read

# los métodos que solo leen, sean de lo que sean (un Vec, un Map, un Array, un GpuVec)
READING = frozenset(["len", "get", "sum", "dot", "dot_crelu", "dot_crelu2", "prefetch", "contains", "keys", "values",
                     "is_empty"])
# los argumentos Vec que un método de la Gpu, un File o un Socket lee (download_into lo escribe)
READ_ARGS = {k: v for k, v in VEC_LENT_ARGS.items() if k != "download_into"}

GET, PAYLOAD = "get", "payload"   # pasos de un camino que no son un campo ni un elemento


def names_declared(block):
    """Los nombres que declara un bloque (let, for y lo que liga un match), en cualquier nivel."""
    out, stack = {}, [block]
    while stack:
        n = stack.pop()
        if isinstance(n, LetStmt):
            out.setdefault(n.name, n)
        elif isinstance(n, ForStmt):
            out.setdefault(n.var, n)
            if getattr(n, "for_x", None):
                out.setdefault(n.for_x, n)
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    return out


def _is_place(c, place):
    """¿El camino c es uno de los que nombra `place`? `capas[i].px` son los px de cualquier capa: no se sabe cuál es i,
    así que ninguno se toca, y a las tareas se les da de cualquiera (que no se crucen se mira por la memoria)."""
    return c is not None and len(c) == len(place) and all(a == b or a[0] == IDX and b == (IDX, None) for a, b in zip(c, place))


def _lend_roots(stmt):
    """Con `for c in capas { lend c { ... } }`, c es un lugar de adentro de capas: lo que se presta es capas."""
    named = []
    for v in stmt.lent_vars:
        r = v if isinstance(v, Ident) else root_of(v)
        r = v if r is None else r
        # (un nombre escrito dos veces lo dice el checker)
        if r is v or all(getattr(o, "name", None) != r.name for o in named):
            named.append(r)
    stmt.lent_vars = named


def mark(items):
    """Anota cada spawn que está adentro de un lend (`in_lend`), sus argumentos prestados (`lent`: un lugar que
    empieza en una variable prestada, o un pedazo de él), cuáles son para escribir (`pieces`) y los parámetros de cada
    tarea que alguna vez llegan así (`decl.lent_params`, `decl.mut_params`). ¿Hay algún lend?"""
    tasks = {it.name: it for it in items if isinstance(it, FnDecl) and it.is_task}
    other = {}
    for t in tasks.values():
        t.lent_params, t.mut_params = set(), set()
    found = 0

    def visit(n, lent, inside, muts=()):
        nonlocal found
        lends = lambda r: r is not None and (r.name in lent or (r.name in other and other[r.name] & lent))
        if isinstance(n, LendStmt):
            found += 1
            n.serial = found
            _lend_roots(n)
            visit(n.then_block, lent | {v.name for v in n.lent_vars}, True, muts + tuple((path_of(m), found) for m in n.mut_places))
            return
        if isinstance(n, SpawnExpr) and isinstance(n.call, Call):
            n.in_lend = inside
            roots = [root_of(a.obj if isinstance(a, SliceExpr) else a) for a in n.call.args]
            n.lent = frozenset(j for j, r in enumerate(roots) if lends(r))
            n.pieces = {}
            for j, a in enumerate(n.call.args):
                own = [k for place, k in muts if _is_place(path_of(a.obj), place)] if isinstance(a, SliceExpr) else []
                if own:
                    n.pieces[j] = own[-1]
            n.call._pieces = tuple(n.pieces)
            target = tasks.get(n.call.callee.name) if isinstance(n.call.callee, Ident) else None
            if target is not None:
                target.lent_params |= n.lent
                target.mut_params |= set(n.pieces)
        if isinstance(n, (Node, list, tuple, dict)):
            for h in child_nodes(n):
                visit(h, lent, inside, muts)

    for it in items:
        if isinstance(it, FnDecl):
            other = _only_views(it)
            visit(it.body, frozenset(), False)
    return found > 0


class Tables:
    """Lo que hace falta del programa: las fn y tareas, los structs, los enums y los métodos propios."""

    def __init__(self, items, structs, struct_params, enums, enum_params, arrays, method_names, builtins):
        self.fns = {it.name: it for it in items if isinstance(it, FnDecl)}
        self.structs, self.struct_params = structs, struct_params
        self.enums, self.enum_params = enums, enum_params
        self.arrays, self.method_names, self.builtins = arrays, method_names, builtins
        self.locals = set()   # los id de cada nombre que es una variable, aunque una fn se llame igual
        for d in self.fns.values():
            self._find_locals(d.body, {p.name for p in d.params})

    def _find_locals(self, n, scope):
        if isinstance(n, Ident):
            if n.name in scope:
                self.locals.add(id(n))
        elif isinstance(n, Block):
            scope = set(scope)
            for stmt in n.stmts:
                self._find_locals(stmt, scope)
                if isinstance(stmt, LetStmt):
                    scope.add(stmt.name)
        elif isinstance(n, ForStmt):
            self._find_locals(n.start, scope)
            self._find_locals(n.end, scope)
            self._find_locals(n.body, scope | {n.var})
        elif isinstance(n, (Node, list, tuple, dict)):
            for h in child_nodes(n):
                self._find_locals(h, scope)

    def named_fn(self, e):
        """La fn del programa o del lenguaje que nombra `e`, o None si es una variable (o no es un nombre)."""
        return e.name if isinstance(e, Ident) and id(e) not in self.locals else None

    def _substitute(self, ty, names, args):
        if ty is None:
            return None
        for n, a in zip(names, args):
            if ty.name == n and not ty.args:
                return a
        return type(ty)(ty.name, [self._substitute(a, names, args) for a in ty.args]) if ty.args else ty

    def type_of(self, cam, kind):
        """El tipo de un camino desde el de su raíz, o None si no se sabe."""
        for part in cam[1:]:
            if kind is None:
                return None
            args = kind.args
            if part[0] == IDX:
                if kind.name in self.arrays:
                    kind = self.arrays[kind.name][0]
                else:
                    kind = args[0] if kind.name in ("Vec", "GpuVec") and args else None
            elif part[0] == GET:
                inner = args[1] if kind.name == "Map" and len(args) > 1 else args[0] if kind.name == "Vec" and args else None
                kind = None if inner is None else type(kind)("Option", [inner])
            elif part[0] == PAYLOAD:
                _, variant, j = part
                if kind.name == "Option":
                    kind = args[0] if args else None
                elif kind.name == "Result":
                    kind = args[0] if variant == "Ok" and args else args[1] if variant == "Err" and len(args) > 1 else None
                else:
                    kind = self._variant(kind, variant, j)
            else:
                fields = self.structs.get(kind.name)
                kind = None if fields is None else self._substitute(
                    fields.get(part[1]), self.struct_params.get(kind.name) or [], args)
        return kind

    def _variant(self, kind, variant, j):
        for name, types in self.enums.get(kind.name) or ():
            if name == variant and j < len(types):
                return self._substitute(types[j], self.enum_params.get(kind.name) or [], kind.args)
        return None


def _is_copy(t):
    return t is not None and t.name in SCALAR_TYPES_STR and not t.args


def _place(e):
    """El camino de un lugar, también por el dato de un match (`Some(m)` de `c.m`) y por lo que da un
    `v.get(i)`, que es una vista de adentro. None si es otra cosa."""
    if isinstance(e, EnumPayload):
        c = _place(e.value_ref)
        return None if c is None else c + ((PAYLOAD, e.variant, e.j),)
    if isinstance(e, MethodCall) and e.method == "get":
        c = _place(e.obj)
        return None if c is None else c + ((GET,),)
    if isinstance(e, SliceExpr):
        return _place(e.obj)
    return path_of(e)


def _only_views(decl):
    """nombre -> las raíces de lo que mira, para los nombres de la fn que siempre son otro nombre de algo (el `h`
    de un `for h in cs`, el `m` de un `match c.m`) y nunca un valor propio: `spawn t(h)` presta lo de adentro
    de cs."""
    alias, lets, stack = {}, {p.name: 1 for p in decl.params}, [decl.body]
    _aliases(decl.body, alias)
    while stack:
        n = stack.pop()
        if isinstance(n, LetStmt):
            lets[n.name] = lets.get(n.name, 0) + 1
        elif isinstance(n, ForStmt):
            lets[n.var] = lets.get(n.var, 0) + 1
        elif isinstance(n, AssignStmt) and isinstance(n.target, Ident):
            lets[n.target.name] = lets.get(n.target.name, 0) + 1
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    views = {name: places for name, places in alias.items() if len(places) == lets.get(name)}
    out = {}
    for name in views:
        roots, pending, seen = set(), [name], set()
        while pending:
            k = pending.pop()
            if k in seen:
                continue
            seen.add(k)
            if k in views:
                pending.extend(p[0] for p in views[k])
            else:
                roots.add(k)
        # todas sus raíces: si alguna no se sabe de quién es, no se presta
        out[name] = roots if len(roots) == 1 else set()
    return out


def _aliases(n, out):
    """nombre -> los lugares de los que es otro nombre: un pedazo guardado (también el de un `for x in v`),
    el dato de un match y el resultado de un get. En toda la fn, sin mirar el alcance: de más, nunca de
    menos."""
    if isinstance(n, (LetStmt, AssignStmt)) and isinstance(n.expr, (SliceExpr, EnumPayload, MethodCall)):
        name = n.name if isinstance(n, LetStmt) else n.target.name if isinstance(n.target, Ident) else None
        c = _place(n.expr)
        if name is not None and c is not None:
            out.setdefault(name, []).append(c)
    if isinstance(n, (Node, list, tuple, dict)):
        for h in child_nodes(n):
            _aliases(h, out)


class _Reads(_Walk):
    """Recorre un cuerpo y avisa (`changes(clave, nodo, por qué)`) de cada uso de una raíz que no sea leerla."""

    def __init__(self, tables, read_only):
        self.t, self.read_only = tables, read_only

    def start(self, roots, block, changes, outer=()):
        """roots: nombre -> (clave, tipo)."""
        self.roots, self.changes = roots, changes
        self.alias = dict(outer)
        _aliases(block, self.alias)
        for name in roots:
            self.alias.pop(name, None)
        self.walk_statements(block.stmts)

    def look(self, node, ctx):
        if isinstance(node, SpawnExpr) and isinstance(node.call, Call):
            for j, a in enumerate(node.call.args):
                if j in node.pieces:
                    self.on_use(a.obj, path_of(a.obj), ("piece", node, j))
                    self.look(a.from_pos, _READS)
                    self.look(a.to_pos, _READS)
                else:
                    self.look(a, ("fn_arg", node.call, j) if j in node.lent else ("spawn", node))
            return
        super().look(node, ctx)

    def _bases(self, cam, depth=0):
        """El camino dicho desde las raíces: `h.a`, con h de `for h in c.hijos`, es `c.hijos[..].a`."""
        if cam[0] in self.roots or depth > 8:
            return [cam]
        out = []
        for base in self.alias.get(cam[0], ()):
            out += self._bases(base + cam[1:], depth + 1)
        return out

    def on_use(self, node, cam, ctx):
        if cam[0] in self.alias and len(cam) == 1 and ctx[0] == "target_of" and isinstance(ctx[1], AssignStmt) \
                and ctx[1].target is node:
            return   # `p = v[c..d]`: p pasa a mirar otra cosa
        for c in self._bases(cam):
            root = self.roots.get(c[0])
            if root is not None:
                why = self._why(c, self.t.type_of(c, root[1]), ctx, cam)
                if why:
                    self.changes(root[0], node, why)

    def _why(self, cam, ty, ctx, written):
        """None si ese uso solo lee; si no, por qué no."""
        text = f"'{path_text(tuple(s for s in written if isinstance(s, str) or s[0] in ('.', IDX)))}'"
        kind = ctx[0]
        if kind == "target_of":
            return tr(f"changes {text}", f"cambia {text}")
        if kind == "reads":
            return None
        if kind == "piece":
            return tr(f"gives a slice of {text} to a task that may change it", f"le da un pedazo de {text} a una tarea que lo puede cambiar")
        if kind == "method_of":
            return self._method(ty, ctx[1], text)
        if _is_copy(ty):
            return None   # un número o un texto: se copia
        if ty is not None and ty.name in (CHAN_MARK, COMP_MARK):
            return None   # hechos para que los usen varias tareas a la vez
        if kind == "method_arg":
            if vec_arg_is_read(ctx[1].method, ctx[2]) or ctx[2] in READ_ARGS.get(ctx[1].method, ()):
                return None
            own = self._own_method(ctx[1].method)
            if own is not None and all(ctx[2] + 1 in self.read_only.get(f, ()) for f in own):
                return None
            return tr(f"passes {text} to .{ctx[1].method}(), which may keep it", f"le pasa {text} a .{ctx[1].method}(), que se lo puede quedar")
        if kind == "fn_arg":
            return self._call(ctx[1], ctx[2], text)
        if kind == "cut":
            return self._slice(ctx[2], text)
        if kind == "spawn":
            return tr(f"gives {text} to a task outside a 'lend'", f"le da {text} a una tarea fuera de un 'lend'")
        if kind == "used" and isinstance(ctx[1], (EnumTag, EnumPayload)):
            return None   # `match c.m { Some(x) => ... }`: x es otro nombre de lo de adentro
        if kind == "returned":
            return tr(f"returns {text}", f"devuelve {text}")
        return tr(f"keeps {text}", f"se queda con {text}")

    def _own_method(self, name):
        """Las fn `Tipo.name` de los impl del programa, o None."""
        if name not in self.t.method_names:
            return None
        return [f for f, d in self.t.fns.items() if getattr(d, "method_name", None) == name]

    def _method(self, ty, call, text):
        m = call.method
        if ty is not None:
            own = f"{ty.name}.{m}"
            if own in self.t.fns:
                if 0 in self.read_only.get(own, ()):
                    return None
                return tr(f"calls .{m}() on {text}, which changes it", f"le hace .{m}() a {text}, que lo cambia")
            if _is_copy(ty) or ty.name in (CHAN_MARK, COMP_MARK):
                return None
        elif self._own_method(m) is not None and not all(0 in self.read_only.get(f, ()) for f in self._own_method(m)):
            return tr(f"calls .{m}() on {text}, which may change it", f"le hace .{m}() a {text}, que lo puede cambiar")
        if m in READING or (ty is None and self._own_method(m) is not None):
            return None
        return tr(f"calls .{m}() on {text}", f"le hace .{m}() a {text}")

    def _call(self, call, j, text):
        name = self.t.named_fn(call.callee)
        if name in self.t.builtins and name not in self.t.fns:
            return None   # las que reciben algo que no es un número o un texto solo lo leen
        if name in self.t.fns:
            return None if j in self.read_only.get(name, ()) else \
                tr(f"passes {text} to {name}(), which changes it or keeps it", f"le pasa {text} a {name}(), que lo cambia o se lo queda")
        name = call.callee.name if isinstance(call.callee, Ident) else None
        return tr(f"passes {text} to {name or 'a function'}(), and it is not known what it does with it",
                  f"le pasa {text} a {name or 'una función'}(), y no se sabe qué hace con él")

    def _slice(self, out, text):
        if out[0] == "reads":
            return None
        if out[0] == "method_of" and out[1].method in READING:
            return None
        if out[0] == "method_arg" and vec_arg_is_read(out[1].method, out[2]):
            return None
        if out[0] == "fn_arg":
            return self._call(out[1], out[2], text)
        if out[0] == "used" and isinstance(out[1], (LetStmt, AssignStmt)):
            target = out[1].name if isinstance(out[1], LetStmt) else out[1].target.name if isinstance(out[1].target, Ident) else None
            if target in self.alias:
                return None   # un pedazo guardado: lo que se le haga se mira por su nombre
        return tr(f"uses a slice of {text} to change it or keep it", f"usa un pedazo de {text} para cambiarlo o quedárselo")


class _Body(_Reads):
    """El bloque de un lend: además de leer lo prestado, lo que tiene un `mut` no se toca. `muts`: raíz -> los caminos
    prestados para escribir (el de la raíz sola si la variable es otro nombre de algo). `told(nodo, texto)` avisa.
    `carriers`: los nombres que guardan un pedazo adentro, de los que no se sabe cuál."""

    def __init__(self, tables, read_only, serial, muts, carriers, told):
        super().__init__(tables, read_only)
        self.serial, self.muts, self.carriers, self.told = serial, muts, carriers, told

    def on_use(self, node, cam, ctx):
        if cam[0] in self.alias and len(cam) == 1 and ctx[0] == "target_of" and isinstance(ctx[1], AssignStmt) \
                and ctx[1].target is node:
            return   # `p = v[c..d]`: p pasa a mirar otra cosa
        for c in self._bases(cam):
            for place in self.muts.get(c[0], ()):
                through = self._through_carrier(cam[0])
                if through or is_prefix(c, place) or is_prefix(place, c):
                    why = None if not through and self._allowed(c, place, ctx) else self._touches(c, place, cam)
                    if why:
                        self.told(node, why)
                    return
        super().on_use(node, cam, ctx)

    def _through_carrier(self, name):
        pending, seen = [name], set()
        while pending:
            k = pending.pop()
            if k in self.carriers:
                return True
            if k not in seen:
                seen.add(k)
                pending.extend(c[0] for c in self.alias.get(k, ()))
        return False

    def _allowed(self, c, place, ctx):
        """Lo que se puede hacer con lo prestado con `mut`: darle un pedazo a una tarea, o preguntarle el largo (o al
        Vec que lo tiene adentro: `capas.len()`)."""
        if ctx[0] == "piece":
            return ctx[1].pieces[ctx[2]] == self.serial and _is_place(c, place)
        return ctx[0] == "method_of" and ctx[1].method == "len" and len(c) <= len(place)

    def _touches(self, c, place, written):
        lent = path_text(place)
        if len(c) < len(place):
            return tr(f"'{path_text(c)}' has '{lent}' inside, which is lent with 'mut': a task may be writing it. Inside the block "
                      f"use the other fields one by one ('{path_text(c)}.field'), not the whole '{path_text(c)}'",
                      f"'{path_text(c)}' tiene adentro a '{lent}', que está prestado con 'mut': una tarea lo puede estar escribiendo. "
                      f"Adentro del bloque usa los demás campos uno por uno ('{path_text(c)}.campo'), no '{path_text(c)}' entero")
        other = "" if written[0] == place[0] else tr(f" ('{written[0]}' is another name for it)", f" ('{written[0]}' es otro nombre de lo mismo)")
        return tr(f"'{lent}' is lent with 'mut'{other}: a task may be writing it. Inside the block it is only given to a task in slices "
                  f"('spawn t({lent}[a..b])') or asked for its len()",
                  f"'{lent}' está prestado con 'mut'{other}: una tarea lo puede estar escribiendo. Adentro del bloque solo se le da a una "
                  f"tarea de a pedazos ('spawn t({lent}[a..b])') o se le pide len()")


def resolve_read_only(tables):
    """nombre -> los índices de los parámetros que cada fn y tarea solo lee (también lo que llama), y
    nombre -> {índice: (por qué no, línea, archivo)}."""
    table = {name: set(range(len(d.params))) for name, d in tables.fns.items()}
    reasons = {name: {} for name in table}
    walker = _Reads(tables, table)
    changed = True
    while changed:   # se parte de que todas leen y se saca lo que no, hasta que nada cambie
        changed = False
        for name, d in tables.fns.items():
            if not table[name]:
                continue

            def changes(j, node, why, name=name):
                nonlocal changed
                if j in table[name]:
                    table[name].discard(j)
                    reasons[name][j] = (why, getattr(node, "line", None), getattr(node, "source_file", None))
                    changed = True

            walker.start({p.name: (j, p.type_ann) for j, p in enumerate(d.params)}, d.body, changes)
    return table, reasons


def explain(reasons, name, j, depth=0):
    """Por qué la fn `name` no solo lee su parámetro j, siguiendo a las que llama hasta la que lo cambia."""
    r = reasons.get(name, {}).get(j)
    if r is None:
        return ""
    why, line, _ = r
    return f"{name}() {why}" + (tr(f" (line {line})", f" (línea {line})") if line else "")


def _outer_aliases(body, block, returned):
    """Los otros nombres que ya existían al entrar al bloque: los de _aliases, y además lo que guarda un pedazo
    adentro (`let k = K { w: v[0..3] }`) o lo recibe de una fn que devuelve uno (`returned`)."""
    out = {}
    _aliases(body, out)
    stack = [body]

    def views(e):
        if isinstance(e, SliceExpr):
            c = _place(e.obj)
            return [] if c is None else [c[:1]]
        if isinstance(e, Call) and isinstance(e.callee, Ident) and e.callee.name in returned:
            return [c[:1] for c in (_place(a) for a in e.args) if c is not None]
        if isinstance(e, (Node, list, tuple, dict)):
            return [c for h in child_nodes(e) for c in views(h)]
        return []

    while stack:
        n = stack.pop()
        name = value = None
        if isinstance(n, LetStmt) and not isinstance(n.expr, SliceExpr):
            name, value = n.name, n.expr
        elif isinstance(n, AssignStmt) and root_of(n.target) is not None and not isinstance(n.expr, SliceExpr):
            name, value = root_of(n.target).name, n.expr
        elif isinstance(n, MethodCall) and root_of(n.obj) is not None:
            name, value = root_of(n.obj).name, n.args
        if value is not None and _keeps_view(value, returned):
            for c in views(value):
                if c[0] != name:
                    out.setdefault(name, []).append(c)
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    inside = names_declared(block)
    return {name: places for name, places in out.items() if name not in inside}


def _keeps_view(e, returned):
    """¿El valor de `e` puede llevar un pedazo adentro? Un `v[0..3].sum()` lo usa y da un número."""
    if isinstance(e, (list, tuple)):
        return any(isinstance(h, SliceExpr) or _keeps_view(h, returned) for h in e)
    if isinstance(e, Call) and isinstance(e.callee, Ident):
        return e.callee.name in returned
    return isinstance(e, Node) and not isinstance(e, (MethodCall, Ident)) and \
        any(isinstance(h, SliceExpr) or _keeps_view(h, returned) for h in _values_of(e))


def _values_of(e):
    out = []
    for h in child_nodes(e):
        out += list(h.values()) if isinstance(h, dict) else list(h) if isinstance(h, (list, tuple)) else [h]
    return [h for h in out if isinstance(h, Node)]


def check_places(stmt, type_of_place, fail):
    """Lo que va después de cada `mut`: un Vec de números o bool, y ninguno dos veces."""
    seen = []
    for m in stmt.mut_places:
        ty, text, place = type_of_place(m), path_text(path_of(m)), path_of(m)
        if ty is not None and not (ty.name == "Vec" and ty.args and ty.args[0].name in SCALAR_TYPES and not ty.args[0].args):
            fail(tr(f"'lend mut' lends a Vec of numbers or bool, to give each task a slice of it, and '{text}' is {ty!r}",
                    f"'lend mut' presta un Vec de números o bool, para darle un pedazo a cada tarea, y '{text}' es {ty!r}")
                 + (tr(". To change the Vecs inside a Vec, move them to the task and get them back (book §9.9)",
                       ". Para cambiar los Vec de adentro de un Vec, muévelos a la tarea y recíbelos de vuelta (libro §9.9)")
                    if ty.name == "Vec" and ty.args and ty.args[0].name == "Vec" else ""), m)
        elif place in seen:
            fail(tr(f"'{text}' is twice in the same 'lend'", f"'{text}' está dos veces en el mismo 'lend'"), m)
        seen.append(place)


def check_body(stmt, body, type_of, returned, tables, read_only, reasons, fail):
    """El bloque de un lend: `body` es el cuerpo de la fn donde está, `type_of` da el tipo de una variable y
    `returned` son las fn que devuelven un pedazo de lo que reciben."""
    declared = names_declared(stmt.then_block)
    for v in stmt.lent_vars:
        if v.name in declared:
            fail(tr(f"inside 'lend {v.name}' another variable cannot be called '{v.name}'",
                    f"adentro de 'lend {v.name}' otra variable no se puede llamar '{v.name}'"), declared[v.name])
    said = set()

    def changes(name, node, why):
        line = getattr(node, "line", None)
        if (name, line) in said:
            return
        said.add((name, line))
        extra = ""
        for call, j in _calls_with(stmt.then_block, node):
            chain, seen, at = [], set(), (call, j)
            while at is not None and at not in seen and len(chain) < 6:
                seen.add(at)
                text = explain(reasons, *at)
                if text:
                    chain.append(text)
                at = _next(tables, reasons, at)
            if chain:
                extra = ": " + "; ".join(chain)
        fail(tr(f"'{name}' is lent: inside 'lend' it is only read, and here the program {why}{extra}",
                f"'{name}' está prestada: adentro de 'lend' solo se lee, y aquí el programa {why}{extra}"), node)

    outer = _outer_aliases(body, stmt.then_block, returned)
    muts = {}
    for m in stmt.mut_places:
        place = path_of(m)
        muts.setdefault(place[0], []).append(place)
        # si la variable es otro nombre de algo (el `c` de `for c in capas`), de ese algo no se toca nada
        pending, seen = [b[0] for b in outer.get(place[0], ())], {place[0]}
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                muts.setdefault(name, []).append((name,))
                pending.extend(b[0] for b in outer.get(name, ()))
    roots = {}
    for v in stmt.lent_vars:   # si lo prestado es otro nombre (el `m` de `match c.m`), tampoco se cambia c
        pending = [v.name]
        while pending:
            name = pending.pop()
            if name not in roots:
                roots[name] = (v.name, type_of(name))
                pending.extend(c[0] for c in outer.get(name, ()))
    if not muts:
        _Reads(tables, read_only).start(roots, stmt.then_block, changes, outer)
        return
    exact = {}
    _aliases(body, exact)
    carriers = {name for name, places in outer.items() if len(places) > len(exact.get(name, ()))}

    def told(node, why):
        line = getattr(node, "line", None)
        if (why, line) not in said:
            said.add((why, line))
            fail(why, node)

    _Body(tables, read_only, stmt.serial, muts, carriers, told).start(roots, stmt.then_block, changes, outer)


# ---- el mismo valor por dos parámetros ----

def _root_names(e, alias, depth=0):
    c = _place(e)
    if c is None:
        return set()
    if c[0] not in alias or depth > 8:
        return {c[0]}
    return {c[0]}.union(*[_root_names(Ident(b[0]), alias, depth + 1) for b in alias[c[0]]])


def _same_value(a, b, alias):
    """¿Los argumentos a y b pueden llevar a lo mismo? Una raíz común a los dos, o None. Dos caminos de la misma
    variable que se separan en un campo (`a.d` y `a.u`) son cosas distintas; dos elementos no se sabe."""
    common = _root_names(a, alias) & _root_names(b, alias)
    if not common:
        return None
    ca, cb = _place(a), _place(b)
    if common == {ca[0]} == {cb[0]} and ca[0] not in alias:
        for x, y in zip(ca[1:], cb[1:]):
            if x[0] == y[0] == "." and x[1] != y[1]:
                return None
            if x != y and not x[0] == y[0] == IDX:
                break   # un get, un dato de un enum: no se sigue comparando
    return sorted(common)[0]


def _calls_in(body, tables):
    """(nodo, fns que puede llamar o None si no se sabe, argumentos) de cada llamada de un cuerpo."""
    stack = [body]
    while stack:
        n = stack.pop()
        if isinstance(n, Call) and tables.named_fn(n.callee) not in tables.builtins:
            name = tables.named_fn(n.callee)
            yield n, [name] if name in tables.fns else None, n.args
        elif isinstance(n, MethodCall) and n.method in tables.method_names:
            yield n, [f for f, d in tables.fns.items() if getattr(d, "method_name", None) == n.method], [n.obj] + list(n.args)
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))


def _fn_values(decl, tables):
    """Los nombres de fn que el cuerpo usa como valor (`aplicar(f, x)`)."""
    out, stack = [], [decl.body]
    while stack:
        n = stack.pop()
        if tables.named_fn(n) in tables.fns:
            out.append(n)
        if isinstance(n, Call) and isinstance(n.callee, Ident):
            stack.extend(n.args)
        elif isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    return out


def resolve_lending(tables):
    """nombre -> los parámetros que la fn presta a tareas, ella o una que llama; lo mismo, de los que presta con
    `mut`; y los otros nombres de cada fn."""
    out = {name: set() for name in tables.fns}
    writing = {name: set() for name in tables.fns}
    alias = {}
    for name, d in tables.fns.items():
        alias[name] = {}
        _aliases(d.body, alias[name])
        index = {p.name: j for j, p in enumerate(d.params)}
        stack = [d.body]
        while stack:
            n = stack.pop()
            if isinstance(n, LendStmt):
                for v in n.lent_vars:
                    out[name] |= {index[r] for r in _root_names(v, alias[name]) if r in index}
                for m in n.mut_places:
                    writing[name] |= {index[r] for r in _root_names(m, alias[name]) if r in index}
            if isinstance(n, (Node, list, tuple, dict)):
                stack.extend(child_nodes(n))
    changed = True
    while changed:
        changed = False
        for name, d in tables.fns.items():
            index = {p.name: j for j, p in enumerate(d.params)}
            for _, fns, args in _calls_in(d.body, tables):
                for table in (out, writing):
                    for f in fns or ():
                        for j in table[f]:
                            if j < len(args):
                                new = {index[r] for r in _root_names(args[j], alias[name]) if r in index} - table[name]
                                if new:
                                    table[name] |= new
                                    changed = True
    return out, writing, alias


def check_calls(tables, read_only, lending, writing, alias, fail):
    """`f(c, c)`: si f presta uno a sus tareas y cambia el otro, cambiaría lo que ellas están leyendo. Si lo presta con
    `mut`, tampoco puede leer el otro."""
    def copied(f, k):
        params = tables.fns[f].params
        return k < len(params) and (_is_copy(params[k].type_ann) or getattr(params[k].type_ann, "name", None) in (CHAN_MARK, COMP_MARK))

    for name, d in tables.fns.items():
        for n in _fn_values(d, tables):
            j = min(writing[n.name], default=None)
            if j is not None and any(k != j and not copied(n.name, k) for k in range(len(tables.fns[n.name].params))):
                fail(tr(f"{n.name}() lends a parameter to tasks with 'mut' and gets another one: it cannot be used as a value, "
                        f"because then it is not known if it gets the same thing twice",
                        f"{n.name}() presta un parámetro a tareas con 'mut' y recibe otro: no se puede usar como valor, porque así no "
                        f"se sabe si recibe lo mismo dos veces"), n)
                continue
            j = min(lending[n.name], default=None)
            if j is not None and any(k not in read_only[n.name] for k in range(len(tables.fns[n.name].params)) if k != j):
                fail(tr(f"{n.name}() lends a parameter to tasks and changes another one: it cannot be used as a value, "
                        f"because then it is not known if it gets the same thing twice",
                        f"{n.name}() presta un parámetro a tareas y cambia otro: no se puede usar como valor, porque así no "
                        f"se sabe si recibe lo mismo dos veces"), n)
        for node, fns, args in _calls_in(d.body, tables):
            if len(args) < 2 or fns is None:
                continue
            pieces = getattr(node, "_pieces", ())
            for f in fns:
                for j in writing[f]:
                    for k in range(len(args)):
                        who = _same_value(args[j], args[k], alias[name]) if j < len(args) and k != j and not copied(f, k) else None
                        if who is not None and not (j in pieces and k in pieces):   # dos pedazos: se revisan al lanzarla
                            fail(tr(f"{f}() gets '{who}' twice and lends it to tasks with 'mut': through the other one it could read or "
                                    f"change what they are writing",
                                    f"{f}() recibe '{who}' dos veces y la presta a tareas con 'mut': por la otra podría leer o cambiar lo que "
                                    f"ellas están escribiendo"), node)
                for j in lending[f] - writing[f]:
                    for k in range(len(args)):
                        who = _same_value(args[j], args[k], alias[name]) if j < len(args) and k != j else None
                        if who is not None and k not in read_only.get(f, ()):
                            fail(tr(f"{f}() gets '{who}' twice, lends it to tasks and changes the other one: they would be "
                                    f"reading what it changes",
                                    f"{f}() recibe '{who}' dos veces, la presta a tareas y cambia la otra: estarían leyendo lo que "
                                    f"cambia"), node)


def _calls_with(block, node):
    """(fn, índice) de la llamada que recibe `node` como argumento."""
    stack = [block]
    while stack:
        n = stack.pop()
        if isinstance(n, Call) and isinstance(n.callee, Ident):
            for j, a in enumerate(n.args):
                if a is node or (isinstance(a, SliceExpr) and a.obj is node):
                    return [(n.callee.name, j)]
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    return []


def _next(tables, reasons, at):
    """Si la fn no lo cambia ella sino una que llama, cuál y en qué parámetro."""
    name, j = at
    r = reasons.get(name, {}).get(j)
    d = tables.fns.get(name)
    if r is None or d is None:
        return None
    param, stack = d.params[j].name, [d.body]
    while stack:
        n = stack.pop()
        if isinstance(n, Call) and isinstance(n.callee, Ident) and getattr(n, "line", None) == r[1]:
            for k, a in enumerate(n.args):
                root = root_of(a)
                if root is not None and root.name == param and k in reasons.get(n.callee.name, {}):
                    return n.callee.name, k
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    return None


def stores(block, inside):
    """(nodo, valor) de cada valor del bloque que se devuelve, se le pasa a otra fn o tarea, o se guarda en una
    variable que no es del bloque (`inside`: las que sí)."""
    def outside(place):
        root = root_of(place)
        return root is None or root.name not in inside

    stack = [block]
    while stack:
        n = stack.pop()
        if isinstance(n, ReturnStmt) and n.expr is not None:
            yield n, n.expr
        elif isinstance(n, AssignStmt) and outside(n.target):
            yield n, n.expr
        elif isinstance(n, MethodCall) and outside(n.obj):
            yield from ((n, a) for a in n.args)
        elif isinstance(n, Call) and not (isinstance(n.callee, Ident) and n.callee.name == "inject_chan"):
            yield from ((n, a) for a in n.args)
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
