"""`lend v { ... }`: prestar un valor, en solo lectura, a las tareas de un bloque.

    lend v {
        let t1 = spawn suma(v, 0, 500)
        let t2 = spawn suma(v, 500, 1000)
        print(t1.join() + t2.join())
    }

Adentro del bloque nadie cambia v: ni quien lo presta, ni las tareas, ni las fn a las que lo pasan. Al
salir (por el final, un return, un break, un `?`, un panic o una cancelación) se espera a las tareas del
bloque antes de que v se pueda soltar o cambiar. Así, sin copiar ni contar referencias, varias tareas
leen lo mismo sin que haya una carrera.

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
from slices import IDX, _Walk, path_of, path_text, root_of
from types_ import CHAN_MARK, COMP_MARK, SCALAR_TYPES_STR, VEC_LENT_ARGS, vec_arg_is_read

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
    empieza en una variable prestada) y los parámetros de cada tarea que alguna vez llegan prestados
    (`decl.lent_params`). ¿Hay algún lend?"""
    tasks = {it.name: it for it in items if isinstance(it, FnDecl) and it.is_task}
    other = {}
    for t in tasks.values():
        t.lent_params = set()
    found = False

    def visit(n, lent, inside):
        nonlocal found
        lends = lambda r: r is not None and (r.name in lent or (r.name in other and other[r.name] & lent))
        if isinstance(n, LendStmt):
            found = True
            _lend_roots(n)
            visit(n.then_block, lent | {v.name for v in n.lent_vars}, True)
            return
        if isinstance(n, SpawnExpr) and isinstance(n.call, Call):
            n.in_lend = inside
            roots = [root_of(a) for a in n.call.args]
            n.lent = frozenset(j for j, r in enumerate(roots) if lends(r))
            target = tasks.get(n.call.callee.name) if isinstance(n.call.callee, Ident) else None
            if target is not None:
                target.lent_params |= n.lent
        if isinstance(n, (Node, list, tuple, dict)):
            for h in child_nodes(n):
                visit(h, lent, inside)

    for it in items:
        if isinstance(it, FnDecl):
            other = _only_views(it)
            visit(it.body, frozenset(), False)
    return found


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
        for seg in cam[1:]:
            if kind is None:
                return None
            args = kind.args
            if seg[0] == IDX:
                if kind.name in self.arrays:
                    kind = self.arrays[kind.name][0]
                else:
                    kind = args[0] if kind.name in ("Vec", "GpuVec") and args else None
            elif seg[0] == GET:
                inner = args[1] if kind.name == "Map" and len(args) > 1 else args[0] if kind.name == "Vec" and args else None
                kind = None if inner is None else type(kind)("Option", [inner])
            elif seg[0] == PAYLOAD:
                _, variant, j = seg
                if kind.name == "Option":
                    kind = args[0] if args else None
                elif kind.name == "Result":
                    kind = args[0] if variant == "Ok" and args else args[1] if variant == "Err" and len(args) > 1 else None
                else:
                    kind = self._variant(kind, variant, j)
            else:
                fields = self.structs.get(kind.name)
                kind = None if fields is None else self._substitute(
                    fields.get(seg[1]), self.struct_params.get(kind.name) or [], args)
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
                self.look(a, ("arg_fn", node.call, j) if j in node.lent else ("spawn", node))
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
        if cam[0] in self.alias and len(cam) == 1 and ctx[0] == "destino" and isinstance(ctx[1], AssignStmt) \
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
        if kind == "destino":
            return tr(f"changes {text}", f"cambia {text}")
        if kind == "lee":
            return None
        if kind == "metodo":
            return self._method(ty, ctx[1], text)
        if _is_copy(ty):
            return None   # un número o un texto: se copia
        if ty is not None and ty.name in (CHAN_MARK, COMP_MARK):
            return None   # hechos para que los usen varias tareas a la vez
        if kind == "arg_metodo":
            if vec_arg_is_read(ctx[1].method, ctx[2]) or ctx[2] in READ_ARGS.get(ctx[1].method, ()):
                return None
            own = self._own_method(ctx[1].method)
            if own is not None and all(ctx[2] + 1 in self.read_only.get(f, ()) for f in own):
                return None
            return tr(f"passes {text} to .{ctx[1].method}(), which may keep it", f"le pasa {text} a .{ctx[1].method}(), que se lo puede quedar")
        if kind == "arg_fn":
            return self._call(ctx[1], ctx[2], text)
        if kind == "pedazo":
            return self._slice(ctx[2], text)
        if kind == "spawn":
            return tr(f"gives {text} to a task outside a 'lend'", f"le da {text} a una tarea fuera de un 'lend'")
        if kind == "valor" and isinstance(ctx[1], (EnumTag, EnumPayload)):
            return None   # `match c.m { Some(x) => ... }`: x es otro nombre de lo de adentro
        if kind == "devuelve":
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
        if out[0] == "lee":
            return None
        if out[0] == "metodo" and out[1].method in READING:
            return None
        if out[0] == "arg_metodo" and vec_arg_is_read(out[1].method, out[2]):
            return None
        if out[0] == "arg_fn":
            return self._call(out[1], out[2], text)
        if out[0] == "valor" and isinstance(out[1], (LetStmt, AssignStmt)):
            target = out[1].name if isinstance(out[1], LetStmt) else out[1].target.name if isinstance(out[1].target, Ident) else None
            if target in self.alias:
                return None   # un pedazo guardado: lo que se le haga se mira por su nombre
        return tr(f"uses a slice of {text} to change it or keep it", f"usa un pedazo de {text} para cambiarlo o quedárselo")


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
    roots = {}
    for v in stmt.lent_vars:   # si lo prestado es otro nombre (el `m` de `match c.m`), tampoco se cambia c
        pending = [v.name]
        while pending:
            name = pending.pop()
            if name not in roots:
                roots[name] = (v.name, type_of(name))
                pending.extend(c[0] for c in outer.get(name, ()))
    _Reads(tables, read_only).start(roots, stmt.then_block, changes, outer)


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
    """nombre -> los parámetros que la fn presta a tareas, ella o una que llama."""
    out = {name: set() for name in tables.fns}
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
            if isinstance(n, (Node, list, tuple, dict)):
                stack.extend(child_nodes(n))
    changed = True
    while changed:
        changed = False
        for name, d in tables.fns.items():
            index = {p.name: j for j, p in enumerate(d.params)}
            for _, fns, args in _calls_in(d.body, tables):
                for f in fns or ():
                    for j in out[f]:
                        if j < len(args):
                            new = {index[r] for r in _root_names(args[j], alias[name]) if r in index} - out[name]
                            if new:
                                out[name] |= new
                                changed = True
    return out, alias


def check_calls(tables, read_only, lending, alias, fail):
    """`f(c, c)`: si f presta uno a sus tareas y cambia el otro, cambiaría lo que ellas están leyendo."""
    for name, d in tables.fns.items():
        for n in _fn_values(d, tables):
            j = min(lending[n.name], default=None)
            if j is not None and any(k not in read_only[n.name] for k in range(len(tables.fns[n.name].params)) if k != j):
                fail(tr(f"{n.name}() lends a parameter to tasks and changes another one: it cannot be used as a value, "
                        f"because then it is not known if it gets the same thing twice",
                        f"{n.name}() presta un parámetro a tareas y cambia otro: no se puede usar como valor, porque así no "
                        f"se sabe si recibe lo mismo dos veces"), n)
        for node, fns, args in _calls_in(d.body, tables):
            if len(args) < 2 or fns is None:
                continue
            for f in fns:
                for j in lending[f]:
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
