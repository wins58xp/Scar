"""Qué campos de sus parámetros puede reasignar cada fn.

El codegen lee antes un lugar (`d.b`, el campo de un campo de una variable) si
lo que se evalúa después llama a una fn que recibe esa variable: la fn puede
reasignar el campo, y el intérprete ya leyó el valor viejo (ver
Codegen._fijar_lugar). Pero decidía solo por la raíz: `agregar(s.ev,
analizar(s.red.actual))` copiaba `s.ev` porque `analizar` recibe algo de `s`,
`agregar` agregaba a la copia y la copia se soltaba al terminar la sentencia;
el evento se perdía (el sismógrafo nativo no anotaba ningún evento de la red).
Un struct se presta: lo que la fn le hace tiene que verse afuera.

Ahora se mira el camino entero. Un lugar L = raíz.f1...fn cambia de valor
(su objeto se reemplaza) solo si una llamada recibe un camino P que es un
prefijo propio de L (P = raíz.f1...fk, k < n) y esa fn puede reasignar, en su
parámetro, un prefijo de lo que falta (fk+1...fm, m <= n). Si la fn recibe L
mismo, o algo de adentro de L, o un campo hermano, no puede reemplazar a L
(reasignar el parámetro entero no cambia nada afuera); a lo sumo cambia lo de
adentro, que el intérprete también ve porque comparte el objeto.

`reasignaciones(items, conocidas)` devuelve, por fn, una lista con lo que
puede reasignar cada parámetro: un set de caminos (tuplas de nombres de
campo) o EVERYTHING (no se sabe: un valor fn, una task, un camino demasiado largo).
Es transitivo: si `f(p)` llama a `g(p.a)` y `g` reasigna `q.b`, `f` reasigna
`p.a.b`. Se calcula como punto fijo (las fns se pueden llamar en ciclo).
"""
from i18n import tr
from parser import (AssignStmt, BinOp, Call, FieldAccess, FnDecl, Ident, IndexExpr, LetStmt, MethodCall,
                    PrintExpr, SpawnExpr, StructLit, ArrayLit, child_nodes, EnumNew)

EVERYTHING = "*"
_MAX_LENGTH = 8


def path_of(e):
    """(raíz, (f1, ..., fn)) si `e` es una variable o un campo de un campo de
    una variable; None si no."""
    fields = []
    while isinstance(e, FieldAccess):
        fields.append(e.field)
        e = e.obj
    if not isinstance(e, Ident):
        return None
    return e.name, tuple(reversed(fields))


def _walk(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(x for x in child_nodes(n) if not isinstance(x, (str, int, float, bool)) and x is not None)


def _calls(node):
    """(nombre o None, args) de cada llamada (y spawn) dentro de `nodo`.
    None: no se sabe a qué fn llama (un spawn, un callee que no es un
    nombre)."""
    for n in _walk(node):
        if isinstance(n, SpawnExpr):
            c = n.call
            if isinstance(c, Call):
                yield None, c.args
        elif isinstance(n, Call):
            if isinstance(n.callee, Ident):
                yield n.callee.name, n.args
            else:
                yield None, n.args


def reassignments(items, known):
    """`items`: los del programa ya juntado (con los módulos). `conocidas`:
    nombres de builtins y extern fns, que no reasignan campos de un struct
    de SCAR. Cualquier otro nombre que no sea una fn del programa (un valor
    fn guardado en una variable) puede hacer cualquier cosa."""
    fns = {d.name: d for d in items if isinstance(d, FnDecl)}
    effect = {name: [set() for _ in d.params] for name, d in fns.items()}

    def add(target, i, c):
        if target[i] == EVERYTHING:
            return False
        if c == EVERYTHING or len(c) > _MAX_LENGTH:
            target[i] = EVERYTHING
            return True
        if c in target[i]:
            return False
        target[i].add(c)
        return True

    def one(d, target):
        # alias: nombre local -> {(índice del parámetro, prefijo)}
        alias = {p.name: {(i, ())} for i, p in enumerate(d.params)}
        change = False
        for _ in range(4):          # los alias de alias, en el orden que sea
            new = False
            for n in _walk(d.body):
                if isinstance(n, LetStmt) and n.expr is not None:
                    c = path_of(n.expr)
                    if c is not None and c[0] in alias:
                        for i, pre in list(alias[c[0]]):
                            pair = (i, pre + c[1])
                            if pair not in alias.setdefault(n.name, set()):
                                alias[n.name].add(pair)
                                new = True
                elif isinstance(n, AssignStmt) and isinstance(n.target, Ident):
                    c = path_of(n.expr)
                    if c is not None and c[0] in alias:
                        for i, pre in list(alias[c[0]]):
                            pair = (i, pre + c[1])
                            if pair not in alias.setdefault(n.target.name, set()):
                                alias[n.target.name].add(pair)
                                new = True
            if not new:
                break
        for n in _walk(d.body):
            if isinstance(n, AssignStmt) and isinstance(n.target, FieldAccess):
                c = path_of(n.target)
                if c is not None and c[0] in alias:
                    for i, pre in alias[c[0]]:
                        change |= add(target, i, pre + c[1])
        for name, args in _calls(d.body):
            for k, a in enumerate(args):
                c = path_of(a)
                if c is None or c[0] not in alias:
                    continue
                if name is None or (name not in fns and name not in known):
                    for i, _pre in alias[c[0]]:
                        change |= add(target, i, EVERYTHING)
                    continue
                if name not in fns or k >= len(effect[name]):
                    continue
                own = effect[name][k]
                for i, pre in alias[c[0]]:
                    if own == EVERYTHING:
                        change |= add(target, i, EVERYTHING)
                    else:
                        for g in list(own):
                            change |= add(target, i, pre + c[1] + g)
        return change

    had = True
    while had:
        had = False
        for name, d in fns.items():
            had |= one(d, effect[name])
    return effect


def can_replace(effect, known, expr, place, same_root):
    """Si evaluar `expr` puede reemplazar el objeto del lugar `lugar` (o uno
    que lo contiene), el nombre de la fn que lo puede hacer ("una fn
    guardada en una variable o una task" si no se sabe cuál); si no, None.
    Ver el docstring del módulo. `misma_raiz(n)` dice si la variable `n` es
    la raíz del lugar o un alias suyo."""
    if path_of(place) is None:
        return False
    for name, args in _calls(expr):
        who = call_can_replace(effect, known, name, args, place, same_root)
        if who is not None:
            return who
    return None


def call_can_replace(effect, known, name, args, place, same_root):
    """Lo mismo que puede_reemplazar, para una sola llamada (`nombre`, `args`),
    sin mirar las llamadas de adentro de sus argumentos. La usa también el
    checker para la llamada que recibe el lugar mismo: `f(c, c.pesos)` con una f
    que reasigna `p.pesos` le reemplaza a `c.pesos` el objeto que recibe por el
    otro parámetro."""
    c_place = path_of(place)
    if c_place is None:
        return None
    fields = c_place[1]
    for k, a in enumerate(args):
        c = path_of(a)
        if c is None or not same_root(c[0]):
            continue
        p = c[1] if c[0] == c_place[0] else ()
        if len(p) >= len(fields) or fields[:len(p)] != p:
            continue        # L mismo, algo de adentro de L o un hermano
        rest = fields[len(p):]
        if name is None or (name not in effect and name not in known):
            return name or tr("an fn stored in a variable or a task", "una fn guardada en una variable o una task")
        if name not in effect or k >= len(effect[name]):
            continue
        own = effect[name][k]
        if own == EVERYTHING or any(g and rest[:len(g)] == g for g in own):
            return name
    return None


def in_order(n):
    """Las partes de `n` que el intérprete evalúa una después de la otra, de
    izquierda a derecha (los argumentos de una llamada, el receptor de un
    método y sus argumentos, los campos de un struct literal en el orden
    del fuente, los dos lados de una operación, un índice). [] si `n` no es
    de esos."""
    if isinstance(n, Call):
        return list(n.args) if isinstance(n.callee, Ident) else [n.callee] + list(n.args)
    if isinstance(n, MethodCall):
        return [n.obj] + list(n.args)
    if isinstance(n, StructLit):
        return list(n.fields.values()) if isinstance(n.fields, dict) else [v for _k, v in n.fields]
    if isinstance(n, EnumNew):
        return list(n.args)
    if isinstance(n, ArrayLit):
        return list(n.elems)
    if isinstance(n, BinOp):
        return [n.left, n.right]
    if isinstance(n, IndexExpr):
        return [n.obj, n.index]
    if isinstance(n, PrintExpr):
        return list(n.args)
    return []
