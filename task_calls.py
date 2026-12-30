"""Llamar directo a una task: `suma(v)` sin `spawn`.

`spawn suma(v)` corre suma en otra tarea, y por eso se queda con lo que recibe. `suma(v)` la corre acá, y es llamar a una fn: lo
que solo mira lo recibe prestado, y acepta un pedazo. Las dos cosas piden tablas y C distintos, así que de cada task que se
llama directo sale, además, una fn igual (su gemela), y esas llamadas van a ella. Del resto del compilador, nada se entera.

Lo mismo con una task usada como valor (`aplicar(suma, 3)`): quien la recibe la llama directo.

`lower(program)` corre antes del checker, que revisa la task y su gemela; un error del cuerpo sale una vez, con el nombre
que escribió quien la programó (`real_names`).
"""
import copy

from i18n import tr
from parser import Block, Call, FnDecl, ForStmt, Ident, LetStmt, SpawnExpr, WhileLetStmt, child_nodes


class TaskCallError(Exception):
    def __init__(self, msg, node):
        super().__init__(msg)
        self.msg, self.line, self.col = msg, getattr(node, "line", None), getattr(node, "col", None)
        self.source_file = getattr(node, "source_file", None)


def lower(program):
    """Los errores (una lista). Deja en `program.task_twins` gemela -> task."""
    tasks = {it.name: it for it in program.items if isinstance(it, FnDecl) and it.is_task}
    program.task_twins = {}
    if not tasks:
        return []
    names, twins, errors = {getattr(it, "name", None) for it in program.items}, {}, []

    def twin_of(name):
        if name not in twins:
            twin = name + "_here"
            while twin in names:
                twin += "_"
            names.add(twin)
            twins[name] = twin
        return twins[name]

    def visit(n, hidden):
        """`hidden`: las variables a la vista, que tapan a una task con el mismo nombre."""
        if isinstance(n, (list, tuple)):
            for h in n:
                visit(h, hidden)
        elif isinstance(n, Block):
            hidden = set(hidden)
            for st in n.stmts:
                visit(st, hidden)
                if isinstance(st, LetStmt):
                    hidden.add(st.name)
        elif isinstance(n, (ForStmt, WhileLetStmt)):
            binds = [n.var] if isinstance(n, ForStmt) else [b.name for b in n.pattern.binds or ()]
            for h in child_nodes(n):
                if h is not getattr(n, "pattern", None):
                    visit(h, hidden | set(binds) if h is n.body else hidden)
        elif isinstance(n, SpawnExpr) and isinstance(n.call, Call):
            visit(n.call.args, hidden)
        elif isinstance(n, Ident):
            if n.name in tasks and n.name not in hidden:
                if tasks[n.name].accepts:
                    errors.append(TaskCallError(
                        tr(f"task {n.name}() gets messages ('accepts'), and they are sent through what 'spawn' gives: it runs with "
                           f"'spawn {n.name}(...)', it cannot be called directly",
                           f"la tarea {n.name}() recibe mensajes ('accepts'), y se le mandan por lo que da 'spawn': corre con "
                           f"'spawn {n.name}(...)', no se puede llamar directo"), n))
                else:
                    n.name = twin_of(n.name)
        elif n is not None and hasattr(n, "__dict__"):
            for h in child_nodes(n):
                visit(h, hidden)

    for it in program.items:
        if isinstance(it, FnDecl):
            visit(it.body, {p.name for p in it.params})
    if errors:
        return errors
    items = []
    for it in program.items:
        items.append(it)
        if isinstance(it, FnDecl) and it.name in twins:   # su cuerpo ya llama a las gemelas
            twin = copy.deepcopy(it)
            twin.name, twin.is_task = twins[it.name], False
            items.append(twin)
    program.items = items
    program.task_twins = {twin: name for name, twin in twins.items()}
    return []


def real_names(program, text):
    """El texto de un error, con el nombre de la task en vez del de su gemela."""
    for twin, name in getattr(program, "task_twins", {}).items():
        text = text.replace(twin, name)
    return text
