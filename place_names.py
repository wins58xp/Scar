"""Ponerle nombre a un lugar para leerlo: `let o = a.pose`, `let p = v[i]`.

Un `let` que nombra un campo o un elemento y después solo se lee es un préstamo, como un parámetro que
la fn solo lee: no se lleva nada. Se baja antes del checker escribiendo el lugar en cada uso del nombre
(`o.x` pasa a ser `a.pose.x`), así que para el checker, el intérprete y el C es el mismo programa que
uno escribiría a mano, con todas sus reglas. Una fn que hacía `let a = q.p` para leer `a.x` ya no se
queda con `q`, y `let p = v[i]` de un `Vec` de structs deja de ser un error.

Solo cuando es lo mismo leer el lugar en cada uso que haberlo sacado una vez. Después del `let`, en el
resto de su bloque:
- el nombre no se reasigna ni se vuelve a declarar, y no se usa solo, salvo como argumento (ahí lo
  revisa la regla de cualquier argumento): se usa por sus campos o elementos (`o.x`, `o.pts[2]`);
- la variable de la que sale el lugar y las de sus índices no cambian: no se reasignan ni se vuelven a
  declarar, no se pasan enteras a una fn ni se llama un método sobre ellas, y de la de afuera solo se
  tocan otros campos (`a.n`, no `a.pose` ni nada adentro de él). En un elemento (`v[i]`) del Vec solo
  se leen elementos y su largo.
Si algo de eso no se cumple, el `let` queda como estaba (mueve, con las reglas de siempre).
"""
import copy

from parser import (AssignStmt, Block, Call, FieldAccess, FnDecl, ForStmt, Ident, IndexExpr, LetStmt,
                    MethodCall, Node, NumLit, PrintExpr, SliceExpr, WhileLetStmt, child_nodes)


def lower(program):
    for item in program.items:
        if isinstance(item, FnDecl) and isinstance(item.body, Block):
            _blocks(item.body)


def _blocks(node):
    if isinstance(node, Block):
        _block(node)
    for h in child_nodes(node):
        if isinstance(h, (Node, list, tuple, dict)):
            _blocks(h)


def _block(block):
    k = 0
    while k < len(block.stmts):
        st = block.stmts[k]
        if (isinstance(st, LetStmt) and not st.mutable and not getattr(st, "hidden", False)
                and _place_path(st.expr) is not None and not isinstance(st.expr, Ident)):
            rest = block.stmts[k + 1:]
            # lo que pasa después del último uso del nombre no cambia lo que se lee
            last = max((j for j, s in enumerate(rest) if _mentions(s, st.name)), default=-1)
            if last >= 0 and _can_lend(st.name, st.expr, rest[:last + 1]):
                for s in rest:
                    _replace(s, st.name, st.expr)
                del block.stmts[k]
                continue
        k += 1


def _mentions(node, name):
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, Ident) and n.name == name:
            return True
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(h for h in child_nodes(n) if isinstance(h, (Node, list, tuple, dict)))
    return False


def _place_path(e):
    """(raíz, [pasos]) de un lugar: `a.pose.x` -> ("a", [".pose", ".x"]); `v[i].p` -> ("v", ["[]", ".p"]),
    con los nombres de los índices aparte. None si no es un lugar."""
    steps = []
    while isinstance(e, (FieldAccess, IndexExpr)):
        if isinstance(e, FieldAccess):
            steps.append("." + e.field)
        else:
            if not isinstance(e.index, (Ident, NumLit)):
                return None     # un índice con cuentas: se calcularía en cada uso
            steps.append("[]")
        e = e.obj
    if not isinstance(e, Ident):
        return None
    return e.name, list(reversed(steps))


def _index_names(e):
    out = set()
    while isinstance(e, (FieldAccess, IndexExpr)):
        if isinstance(e, IndexExpr) and isinstance(e.index, Ident):
            out.add(e.index.name)
        e = e.obj
    return out


def _can_lend(name, place, rest):
    root, steps = _place_path(place)
    indices = _index_names(place)
    through_index = "[]" in steps
    ok = [True]

    def bad():
        ok[0] = False

    def visit(n, parent, how):
        if not ok[0]:
            return
        if isinstance(n, LetStmt) and n.name in ({name, root} | indices):
            return bad()                     # se vuelve a declarar
        if isinstance(n, ForStmt) and n.var in ({name, root} | indices):
            return bad()
        if isinstance(n, WhileLetStmt):
            binds = {b.name for b in (n.pattern.binds or ())}
            if binds & ({name, root} | indices):
                return bad()
        if isinstance(n, AssignStmt):
            target_root = _root(n.target)
            if target_root in ({name} | indices):
                return bad()
            if target_root == root and (through_index or _overlaps(_place_path(n.target), steps)):
                return bad()
            visit(n.target, n, "target")
            visit(n.expr, n, "read")
            return
        if isinstance(n, Ident):
            if n.name == name and how not in ("base", "arg"):
                return bad()                 # el nombre solo, en una cuenta o guardado: queda el let
            if n.name in indices and how == "arg":
                return
            if n.name == root and not (how == "base" or (how == "arg" and False)):
                return bad()                 # la de afuera entera: a una fn, un método, otra variable
            return
        if isinstance(n, (FieldAccess, IndexExpr)):
            path = _place_path(n)
            r = _root(n)
            if r == root and path is not None and not through_index and _overlaps(path, steps) \
                    and how in ("arg", "method", "target"):
                return bad()                 # el lugar mismo, o algo de adentro, a algo que puede cambiarlo
            if r == root and through_index and how in ("method", "target"):
                return bad()
            visit(n.obj, n, "base")
            if isinstance(n, IndexExpr):
                visit(n.index, n, "read")
            return
        if isinstance(n, MethodCall):
            r = _root(n.obj)
            if r == root and through_index and not (n.method in ("len", "get") and isinstance(n.obj, Ident)):
                return bad()                 # push, set, replace...: el Vec cambia
            if r == name:
                visit(n.obj, n, "base")      # o.pts.len(), o.m(): como cualquier uso de un lugar
            else:
                visit(n.obj, n, "method")
            for a in n.args:
                visit(a, n, "arg")
            return
        if isinstance(n, Call):
            for a in n.args:
                visit(a, n, "arg")
            if not isinstance(n.callee, Ident):
                visit(n.callee, n, "read")
            return
        if isinstance(n, PrintExpr):
            for a in n.args:
                visit(a, n, "arg")
            return
        if isinstance(n, SliceExpr):
            visit(n.obj, n, "base")
            visit(n.from_pos, n, "read")
            visit(n.to_pos, n, "read")
            return
        for h in child_nodes(n):
            if isinstance(h, (Node, list, tuple, dict)):
                visit(h, n, "read")

    for s in rest:
        visit(s, None, "read")
    return ok[0]


def _root(e):
    while isinstance(e, (FieldAccess, IndexExpr, SliceExpr)):
        e = e.obj
    return e.name if isinstance(e, Ident) else None


def _overlaps(path, steps):
    """Dos caminos desde la misma raíz se tocan si uno empieza con el otro (`a.pose` y `a.pose.x`)."""
    if path is None:
        return True
    other = path[1]
    n = min(len(other), len(steps))
    return other[:n] == steps[:n]


def _replace(node, name, place):
    """Cada `name` de `node` (un nodo o una lista) pasa a ser una copia de `place`, en su posición."""
    if isinstance(node, list):
        for i, v in enumerate(node):
            if isinstance(v, Ident) and v.name == name:
                node[i] = _at(copy.deepcopy(place), v)
            elif isinstance(v, (Node, list, dict)):
                _replace(v, name, place)
        return
    if isinstance(node, dict):
        for k, v in list(node.items()):
            if isinstance(v, Ident) and v.name == name:
                node[k] = _at(copy.deepcopy(place), v)
            elif isinstance(v, (Node, list, dict)):
                _replace(v, name, place)
        return
    if not isinstance(node, Node):
        return
    from parser import _NON_CHILD_ATTRS
    for k, v in list(vars(node).items()):
        if k in _NON_CHILD_ATTRS:
            continue
        if isinstance(v, Ident) and v.name == name:
            setattr(node, k, _at(copy.deepcopy(place), v))
        elif isinstance(v, (Node, list, dict)):
            _replace(v, name, place)


def _at(fresh, where):
    """`fresh` con la línea y la columna del nombre que reemplaza (un error dice dónde se usó)."""
    stack = [fresh]
    while stack:
        n = stack.pop()
        for k in ("line", "col", "source_file"):
            if hasattr(where, k):
                setattr(n, k, getattr(where, k))
        stack.extend(h for h in (getattr(n, "obj", None), getattr(n, "index", None)) if isinstance(h, Node))
    return fresh
