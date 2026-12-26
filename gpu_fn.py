"""`gpu fn`: funciones que corren en la tarjeta.

    gpu fn duplica(i: i32, v: GpuVec<f32>, k: f32) { v[i] = v[i] * k }
    g.launch(duplica, n, v, 2.0)       # para i = 0..n-1, todas a la vez

El cuerpo es SCAR de siempre: lo revisa el checker con sus reglas, y este módulo agrega lo que una
tarjeta no tiene (textos, Vec, memoria, tareas, recursión, f64). Es una lista de lo que sí se puede: lo
que mañana se sume al lenguaje no entra solo. Se revisa sobre el programa ya bajado (los `match`,
`continue` e `if` con valor son sentencias comunes).
"""
from i18n import tr
from parser import (
    ArrayLit, AssignStmt, BinOp, Block, BoolLit, BreakStmt, Call, ConstTable, ExprStmt, FieldAccess, ForStmt, Ident,
    IfExpr,
    IfStmt, IndexExpr, LetStmt, MethodCall, Node, NumLit, ReturnStmt, SliceExpr, StructLit, UnaryOp, WhileStmt,
    child_nodes,
)
from types_ import GPUVEC_MARK

SCALARS = ("i32", "u32", "f32", "bool")
BUILTINS = frozenset({
    "to_f32", "to_i32", "to_u32", "bits_f32", "f32_from_bits", "wrapping_add", "wrapping_mul",
    "min", "max", "abs", "sqrt", "floor", "exp", "ln", "sin", "cos", "pow"})
_NODES = (IfExpr, ArrayLit, AssignStmt, BinOp, Block, BoolLit, BreakStmt, Call, ConstTable, ExprStmt, FieldAccess, ForStmt,
          Ident, IfStmt, IndexExpr, LetStmt, MethodCall, NumLit, ReturnStmt, SliceExpr, StructLit, UnaryOp, WhileStmt)
_NAMES = {
    "StrLit": ("text", "texto"), "PrintExpr": ("print", "print"), "SpawnExpr": ("spawn", "spawn"),
    "TryExpr": ("'?'", "'?'"), "MatchExpr": ("match", "match"), "EnumNew": ("enum", "enum"),
    "EnumTag": ("match", "match"), "EnumPayload": ("match", "match"), "WhileLetStmt": ("while let", "while let"),
}


def type_ok(ty, checker, inside=False):
    """¿Un valor de tipo `ty` puede estar adentro de una gpu fn? i32, u32, f32, bool, y los structs y
    Array que solo llevan eso."""
    if ty.name in SCALARS and not ty.args:
        return True
    if ty.name in checker.arrays:
        return type_ok(checker.arrays[ty.name][0], checker)
    if ty.name in checker.structs and not ty.args and not checker.struct_type_params.get(ty.name):
        return all(type_ok(t, checker) for t in checker.structs[ty.name].values())
    return False


def check_signature(decl, checker):
    """Los parámetros y el retorno de una gpu fn."""
    who = f"gpu fn '{decl.name}'"
    if decl.type_params:
        checker._fail(tr(f"{who}: it cannot be generic", f"{who}: no puede ser genérica"), decl)
    for p in decl.params:
        ty = p.type_ann
        if ty is not None and not (type_ok(ty, checker) or (ty.name == GPUVEC_MARK and ty.args)):
            checker._fail(tr(f"{who}: the parameter '{p.name}' is {ty!r}, and on the card there are i32, u32, f32, "
                             f"bool, structs and Arrays of those, and GpuVec",
                             f"{who}: el parámetro '{p.name}' es {ty!r}, y en la tarjeta hay i32, u32, f32, bool, "
                             f"structs y Array de esos, y GpuVec"), p)
    ret = decl.return_type
    if ret is not None and ret.name != "void" and not type_ok(ret, checker):
        checker._fail(tr(f"{who} returns {ret!r}, and on the card there are i32, u32, f32, bool, and structs and "
                         f"Arrays of those",
                         f"{who} devuelve {ret!r}, y en la tarjeta hay i32, u32, f32, bool, y structs y Array de "
                         f"esos"), decl)


def check_body(decl, checker):
    """Lo que hay en el cuerpo: solo lo que la tarjeta tiene."""
    stack, said = [decl.body], set()

    def fail(en, es, node):
        if (en, node.line) not in said:
            said.add((en, node.line))
            checker._fail(tr(f"in a gpu fn there is no {en}", f"en una gpu fn no hay {es}"), node)

    at = decl
    while stack:
        n = stack.pop()
        if isinstance(n, (list, tuple, dict)):
            stack.extend(n.values() if isinstance(n, dict) else n)
            continue
        if not isinstance(n, Node):
            continue
        if n.line is not None:
            at = n
        if not isinstance(n, _NODES):
            en, es = _NAMES.get(type(n).__name__, (type(n).__name__, type(n).__name__))
            fail(en, es, at)
            continue
        if isinstance(n, MethodCall) and n.method not in ("len", "set"):   # set: v[i] = x
            fail(f"'.{n.method}()'", f"'.{n.method}()'", at)
        if isinstance(n, Call) and isinstance(n.callee, Ident):
            name = n.callee.name
            target = checker.functions.get(name)
            if not (name in BUILTINS or name == "array_new" or (target is not None and target.is_gpu)):
                if target is not None:
                    checker._fail(tr(f"'{name}' does not run on the card: a gpu fn only calls other gpu fn (write "
                                     f"'gpu fn {name}(...)')",
                                     f"'{name}' no corre en la tarjeta: una gpu fn solo llama a otras gpu fn "
                                     f"(escribe 'gpu fn {name}(...)')"), n)
                else:
                    fail(f"'{name}'", f"'{name}'", at)
            stack.extend(n.args)
            continue
        stack.extend(child_nodes(n))


def _calls(decl):
    out, stack = [], [decl.body]
    while stack:
        n = stack.pop()
        if isinstance(n, Call) and isinstance(n.callee, Ident):
            out.append((n.callee.name, n))
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    return out


def check_no_cycles(functions, checker):
    """Una gpu fn no puede llamarse a sí misma, tampoco pasando por otra: la tarjeta no tiene pila."""
    calls = {name: _calls(d) for name, d in functions.items() if d.is_gpu}
    state = {}

    def visit(name, path):
        state[name] = 1
        for other, node in calls[name]:
            if other not in calls:
                continue
            if state.get(other) == 1:
                way = " -> ".join(path[path.index(other):] + [other])
                checker._fail(tr(f"a gpu fn cannot call itself (the card has no stack): {way}",
                                 f"una gpu fn no puede llamarse a sí misma (la tarjeta no tiene pila): {way}"), node)
            elif other not in state:
                visit(other, path + [other])
        state[name] = 2

    for name in calls:
        if name not in state:
            visit(name, [name])


def written_params(functions):
    """Qué parámetros GpuVec escribe cada gpu fn, directo o por otra que llama: nombre -> {índice}. La
    revisión de choques mira solo esos: leer lo que nadie escribe nunca choca."""
    out = {name: set() for name, d in functions.items() if d.is_gpu}
    index = {name: {p.name: k for k, p in enumerate(functions[name].params)
                    if p.type_ann is not None and p.type_ann.name == GPUVEC_MARK} for name in out}
    changed = True
    while changed:
        changed = False
        for name in out:
            stack = [functions[name].body]
            while stack:
                n = stack.pop()
                touched = None
                if isinstance(n, MethodCall) and getattr(n, "from_index", False) and isinstance(n.obj, Ident):
                    touched = [n.obj.name]
                elif isinstance(n, Call) and isinstance(n.callee, Ident) and n.callee.name in out:
                    touched = [a.name for k, a in enumerate(n.args)
                               if k in out[n.callee.name] and isinstance(a, Ident)]
                for t in touched or ():
                    k = index[name].get(t)
                    if k is not None and k not in out[name]:
                        out[name].add(k)
                        changed = True
                if isinstance(n, (Node, list, tuple, dict)):
                    stack.extend(child_nodes(n))
    return out


# ---- choques: los que no pueden ocurrir ----
# Una posición es un polinomio de enteros: un dict {monomio: coeficiente}, donde un monomio es la tupla
# ordenada de lo que se multiplica ((), una constante). `i * nx + x` es {(nx, i): 1, (x,): 1}.

def _add(a, b, k=1):
    out = dict(a)
    for m, c in b.items():
        out[m] = out.get(m, 0) + k * c
        if out[m] == 0:
            del out[m]
    return out


def _mul(a, b):
    out = {}
    for ma, ca in a.items():
        for mb, cb in b.items():
            out = _add(out, {tuple(sorted(ma + mb)): ca * cb})
    return out


_I = ("", "i")   # la i del launch; los demás átomos: ("p", nombre...) un parámetro o su campo, ("x", n) la de un for


class _Touches:
    """Los polinomios de las posiciones que una gpu fn toca en cada GpuVec, también por las gpu fn que llama."""

    def __init__(self, functions, name):
        self.functions = functions
        self.touched = {}   # índice del GpuVec -> [polinomio], o None si hay una posición que no se entiende
        self.ranges = {}    # la variable de un for -> (desde, hasta) en polinomios
        params = functions[name].params
        self.vecs = {p.name: k for k, p in enumerate(params) if p.type_ann is not None and p.type_ann.name == GPUVEC_MARK}
        values = {p.name: {(("p", p.name),): 1} for p in params[1:] if p.name not in self.vecs}
        values[params[0].name] = {(_I,): 1}
        self.visit(name, values, self.vecs)

    def note(self, vec, poly):
        if vec is not None:
            seen = self.touched.setdefault(vec, [])
            if poly is None or seen is None:
                self.touched[vec] = None
            elif poly not in seen:
                seen.append(poly)

    def visit(self, fname, values, vecs):
        """values: parámetro -> polinomio o None; vecs: parámetro -> cuál GpuVec de la fn que se lanza es."""
        decl = self.functions[fname]
        names, lets, loops, stack = {p.name: 1 for p in decl.params}, {}, {}, [decl.body]
        while stack:   # un nombre que se liga más de una vez o cambia de valor (o un campo suyo) no se sigue
            n = stack.pop()
            if isinstance(n, LetStmt):
                names[n.name] = names.get(n.name, 0) + (2 if n.mutable else 1)
                lets[n.name] = n.expr
            elif isinstance(n, ForStmt):
                names[n.var] = names.get(n.var, 0) + 1
                loops[n.var] = n
            elif isinstance(n, AssignStmt):
                root = n.target
                while isinstance(root, (FieldAccess, IndexExpr)):
                    root = root.obj
                changed = root.name if isinstance(root, Ident) else root if isinstance(root, str) else None
                names[changed] = names.get(changed, 0) + 2
            if isinstance(n, (Node, list, tuple, dict)):
                stack.extend(child_nodes(n))
        known = {}

        def value(e):
            if isinstance(e, NumLit) and type(e.value) is int:
                return {(): e.value} if e.value else {}
            if isinstance(e, Ident):
                if names.get(e.name, 0) != 1:
                    return None
                if e.name in loops:
                    if e.name not in known:
                        known[e.name] = None   # (mientras se miran sus extremos)
                        lo, hi = value(loops[e.name].start), value(loops[e.name].end)
                        if lo is not None and hi is not None:
                            atom = ("x", len(self.ranges))
                            self.ranges[atom] = (lo, hi)
                            known[e.name] = {(atom,): 1}
                    return known[e.name]
                if e.name in lets:
                    if e.name not in known:
                        known[e.name] = None
                        known[e.name] = value(lets[e.name])
                    return known[e.name]
                return values.get(e.name)
            if isinstance(e, FieldAccess):   # `caja.nx`: un campo de un parámetro, que vale lo mismo para todas las i
                path, o = [e.field], e.obj
                while isinstance(o, FieldAccess):
                    path.append(o.field)
                    o = o.obj
                base = value(o) if isinstance(o, Ident) else None
                if base is None or len(base) != 1:
                    return None
                (m, c), = base.items()
                return {(m[0] + tuple(reversed(path)),): 1} if len(m) == 1 and c == 1 and m[0][0] == "p" else None
            if isinstance(e, BinOp) and e.op in ("+", "-", "*"):
                a, b = value(e.left), value(e.right)
                if a is None or b is None:
                    return None
                out = _mul(a, b) if e.op == "*" else _add(a, b, 1 if e.op == "+" else -1)
                return out if len(out) <= 32 else None
            return None

        def vec_of(e):
            return vecs.get(e.name) if isinstance(e, Ident) else None

        stack = [decl.body]
        while stack:
            n = stack.pop()
            if isinstance(n, IndexExpr) and vec_of(n.obj) is not None:
                self.note(vec_of(n.obj), value(n.index))
                stack.append(n.index)
            elif isinstance(n, MethodCall) and vec_of(n.obj) is not None:
                if n.method != "len":   # set: v[x] = y
                    self.note(vec_of(n.obj), value(n.args[0]) if n.method == "set" else None)
                stack.extend(n.args)
            elif isinstance(n, Call) and isinstance(n.callee, Ident) and n.callee.name in self.functions:
                params = self.functions[n.callee.name].params
                self.visit(n.callee.name, {p.name: value(a) for p, a in zip(params, n.args) if vec_of(a) is None},
                           {p.name: vec_of(a) for p, a in zip(params, n.args) if vec_of(a) is not None})
                stack.extend(a for a in n.args if vec_of(a) is None)
            elif isinstance(n, Ident):
                self.note(vec_of(n), None)   # un GpuVec en un lugar que no se conoce
            elif isinstance(n, (Node, list, tuple, dict)):
                stack.extend(child_nodes(n))

    def extremes(self, poly):
        """El menor y el mayor valor de un polinomio, sin las variables de los for (cada una va de `desde` a
        `hasta - 1`), o None si no se sabe."""
        ends = []
        for high in (False, True):
            p = poly
            for _ in range(8):
                loop = next((m for m in p if any(a in self.ranges for a in m)), None)
                if loop is None:
                    break
                if len(loop) != 1:
                    return None   # la variable de un for por algo que no se sabe si es negativo
                c = p[loop]
                lo, hi = self.ranges[loop[0]]
                p = _add(_add(p, {loop: c}, -1), _add(hi, {(): 1}, -1) if (c > 0) == high else lo, c)
            else:
                return None
            ends.append(p)
        return ends


def disjoint_params(functions, name):
    """Los GpuVec de la gpu fn `name` que seguro no chocan: dos i nunca tocan la misma posición. Cada `v[p]`,
    también en las gpu fn que llama, tiene p = i * S + R con el mismo S para todas, y 0 <= R < S. Por
    ejemplo `v[i]`, `v[4*i + 3]`, o la fila entera: `v[i * nx + x]` con `for x in 0..nx`. Devuelve sus
    índices. De lo que no se entiende no se dice nada: ese GpuVec se vigila al correr (gpu_launch.c).
    Supone que cada parámetro es otro GpuVec: si se pasa el mismo dos veces, lo ve el runtime.

    Los lados que no se conocen (nx) pueden valer cualquier cosa: la cuenta tiene que cerrar sin saberlos,
    es decir que R mayor y S se comparan restando y queda un número. Con un nx de 0 o negativo no hay ninguna
    vuelta del for, así que tampoco una posición."""
    t = _Touches(functions, name)

    def apart(polys):
        if polys is None:
            return False
        step, low, high = None, [], []
        for p in polys:
            with_i = {m: c for m, c in p.items() if _I in m}
            s = {}
            for m, c in with_i.items():
                if m.count(_I) != 1 or any(a in t.ranges for a in m):
                    return False
                rest = list(m)
                rest.remove(_I)
                s[tuple(rest)] = c
            if not s or (step is not None and s != step):
                return False
            step = s
            ends = t.extremes({m: c for m, c in p.items() if _I not in m})
            if ends is None:
                return False
            low.append(ends[0])
            high.append(ends[1])
        if not polys:
            return True
        if set(step) == {()} and step[()] < 0:   # v[k - 4*i]
            step = {(): -step[()]}
        # todas contra la primera: el menor es un número, y el mayor, S - 1 menos un número
        base = low[0]
        lows, highs = [_add(p, base, -1) for p in low], [_add(_add(step, _add(p, base, -1), -1), {(): 1}, -1) for p in high]
        if any(set(p) - {()} for p in lows + highs):
            return False
        least = min(p.get((), 0) for p in lows)
        return all(p.get((), 0) + least >= 0 for p in highs)

    return {k for k in t.vecs.values() if apart(t.touched.get(k, []))}
