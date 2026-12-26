"""Constantes: `const LADO: i32 = 8`.

Una constante es un nombre para un valor que se conoce al compilar. Esta pasada corre antes que
todas las demás (type_checker.check): calcula cada constante y cambia cada uso por su valor, un
literal con el tipo de la constante (`const_ty`). Desde ahí nadie sabe que hubo un nombre: el
checker, el intérprete y el C ven un número escrito, y por eso no cuesta nada al correr.

El tipo es el del `let` con la misma cuenta (`const N = 8` es i32; `const G: f32 = 2.2`, f32) y no
se adapta a lo que tiene al lado, a diferencia de un número escrito: una constante vale lo mismo en
todos lados. La cuenta la hacen el checker y el intérprete de siempre, no un cálculo aparte: el
valor es, bit a bit, el que daría el programa.

Reglas: van fuera de las funciones, en cualquier orden, sin ciclos; el valor sale de números, textos,
bool, otras constantes, operadores y conversiones entre números (`to_f32(LADO)`). Nada local se puede
llamar como una constante del archivo: la taparía sin aviso.

Una tabla (`const VECINOS: Array<i32, 4> = [-1, 1, -8, 8]`) sigue la misma idea: es su valor. Donde se la
usa entera (en un `let`, un argumento, un campo) queda su `[...]`, un arreglo nuevo de quien lo recibe:
nadie puede cambiar la tabla. Donde solo se la lee (`V[i]`, `V.len()`, `for x in V`) queda el nombre
(ConstTable), que en el binario es un `static const`: no se arma nada. Su declaración se queda en
`program.items`, con sus elementos ya calculados, para que los backends la tengan.
"""
import copy
import math

from i18n import tr
from parser import (
    ArrayLit, AssignStmt, BinOp, BoolLit, Call, ConstDecl, ConstTable, EnumDecl, ExternFnDecl, ExternTypeDecl,
    FnDecl, ForStmt, Ident, IndexExpr, LetStmt, MethodCall, Node, NumLit, Pattern, SliceExpr, StrLit, StructDecl,
    UnaryOp, WhileLetStmt,
)
from types_ import ARRAY_MARK, NUMERIC_TYPES, SCALAR_TYPES, TypeAnn

_SKIP = ("line", "col", "source_file")
_CONVERSIONS = frozenset(f"to_{t}" for t in NUMERIC_TYPES)
_ALLOWED_TYPES = frozenset(NUMERIC_TYPES) | {"str", "bool"}


def lower_constants(program, builtins):
    """Saca los `const` de `program.items`, los deja calculados en `program.constants` y cambia sus
    usos por el valor. Devuelve la lista de errores (TypeError_)."""
    decls = [it for it in program.items if isinstance(it, ConstDecl) and not it.is_table]
    if not decls:
        return []
    return _Lowering(program, decls, builtins).run()


class _Lowering:
    def __init__(self, program, decls, builtins):
        self.program = program
        self.decls = decls
        self.builtins = builtins
        self.consts = {}
        self.values = {}       # nombre -> el literal que lo reemplaza
        self.in_progress = []
        self.errors = []

    def fail(self, en, es, node):
        from type_checker import TypeError_
        self.errors.append(TypeError_(tr(en, es), getattr(node, "line", None), getattr(node, "col", None),
                                      getattr(node, "source_file", None)))

    def run(self):
        self._check_names()
        if self.errors:
            return self._sorted_errors()
        for d in self.decls:
            self._value_of(d.name, d)
        self.program.items = [it for it in self.program.items if not isinstance(it, ConstDecl) or it.is_table]
        self.program.constants = [d for d in self.decls if not d.is_table]
        for it in self.program.items:
            if not isinstance(it, ConstDecl):
                self._replace_in(it)
        return self._sorted_errors()

    def _sorted_errors(self):
        return sorted(self.errors, key=lambda e: (e.source_file or "", e.line or 0))

    # -- nombres --
    def _check_names(self):
        others = {}
        for it in self.program.items:
            if isinstance(it, (FnDecl, ExternFnDecl, StructDecl, EnumDecl, ExternTypeDecl)):
                others.setdefault(it.name, it)
                for v in getattr(it, "variants", None) or []:
                    others.setdefault(v.name, v)
        for d in self.decls:
            prev = self.consts.get(d.name) or others.get(d.name)
            if d.name in self.builtins:
                self.fail(f"'{d.name}' is a builtin function: a constant cannot have that name (choose another one)",
                          f"'{d.name}' es una función builtin: una constante no puede llamarse así (elige otro nombre)", d)
            elif prev is not None:
                en = f" (on line {prev.line})" if prev.line else ""
                es = f" (en la línea {prev.line})" if prev.line else ""
                self.fail(f"'{d.name}' is already declared{en}: a constant needs its own name",
                          f"'{d.name}' ya está declarado{es}: una constante necesita su propio nombre", d)
            self.consts.setdefault(d.name, d)
        for it in self.program.items:
            if isinstance(it, FnDecl):
                # lo local de un módulo no lleva prefijo; sus constantes sí (`geo.LADO`)
                prefix = it.name.split(".")[0] + "." if it.source_file else ""
                self._check_locals(it, prefix)

    def _check_locals(self, fn, prefix):
        def clash(name, node):
            d = self.consts.get(prefix + name)
            if d is not None and node is not None:
                self.fail(f"'{name}' is the name of a constant (line {d.line}): a variable with that name would "
                          f"hide it, choose another one",
                          f"'{name}' es el nombre de una constante (línea {d.line}): una variable con ese nombre la "
                          f"taparía, elige otro", node)

        for p in fn.params:
            clash(p.name, p if p.line else fn)
        stack = [fn.body]
        while stack:
            n = stack.pop()
            if isinstance(n, LetStmt):
                clash(n.name, n)
            elif isinstance(n, ForStmt):
                clash(n.var, n)
            elif isinstance(n, WhileLetStmt) and isinstance(n.pattern, str):
                clash(n.pattern, n)
            elif isinstance(n, Pattern):
                if n.name in self.consts:
                    self.fail(f"'{n.name}' is a constant, and a match arm needs a variant of an enum: compare with "
                              f"'if x == {n.name}'",
                              f"'{n.name}' es una constante, y un brazo de match necesita una variante de un enum: "
                              f"compara con 'if x == {n.name}'", n)
                for b in n.binds or []:
                    clash(b.name, b)
            stack.extend(_children(n))

    # -- valores --
    def _value_of(self, name, use):
        """El literal de la constante `name`, o None si tiene un error (ya dicho)."""
        if name in self.values:
            return self.values[name]
        d = self.consts[name]
        if name in self.in_progress:
            cycle = self.in_progress[self.in_progress.index(name):] + [name]
            self.fail("a constant cannot depend on itself: " + " -> ".join(cycle),
                      "una constante no puede depender de sí misma: " + " -> ".join(cycle), use)
            return None
        self.in_progress.append(name)
        n_errors = len(self.errors)
        if self._is_table(d):
            lit = self._table(d)
            self.in_progress.pop()
            self.values[name] = lit
            return lit
        self._only_constant(d.expr)
        lit = self._compute(d) if len(self.errors) == n_errors else None
        self.in_progress.pop()
        self.values[name] = lit
        return lit

    # -- tablas --
    @staticmethod
    def _is_table(d):
        return isinstance(d.expr, ArrayLit) or (d.declared_type is not None and d.declared_type.name == ARRAY_MARK)

    def _table(self, d):
        """El `[...]` de una tabla con sus elementos calculados, o None si tiene un error (ya dicho)."""
        ty = d.declared_type
        if ty is None or ty.name != ARRAY_MARK or len(ty.args) != 2:
            self.fail(f"a table says its type: const {d.name}: Array<i32, 4> = [...]",
                      f"una tabla dice su tipo: const {d.name}: Array<i32, 4> = [...]", d)
            return None
        if not isinstance(d.expr, ArrayLit):
            self.fail(f"the value of the table '{d.name}' is written whole: [a, b, c]",
                      f"el valor de la tabla '{d.name}' se escribe entero: [a, b, c]", d)
            return None
        elem, n = ty.args
        if elem.args or elem.name not in SCALAR_TYPES:
            self.fail(f"for now a table holds numbers or bool, not {elem!r}",
                      f"por ahora una tabla guarda números o bool, no {elem!r}", d)
            return None
        length = n.name
        if isinstance(length, str) and length in self.consts:
            size = self._value_of(length, d)
            if size is None:
                return None
            length = getattr(size, "value", None)
        if isinstance(length, int) and length != len(d.expr.elems):
            self.fail(f"the table '{d.name}' has {length} elements in its type and here there are {len(d.expr.elems)}",
                      f"la tabla '{d.name}' tiene {length} elementos en su tipo y acá hay {len(d.expr.elems)}", d)
            return None
        n_errors = len(self.errors)
        values = []
        for e in d.expr.elems:
            one = ConstDecl(d.name, e, TypeAnn(elem.name))
            for k in _SKIP:
                setattr(one, k, getattr(e, k, None) if getattr(e, "line", None) else getattr(d, k))
            self._only_constant(one.expr)
            if len(self.errors) == n_errors:
                values.append(self._compute(one))
            if len(self.errors) > n_errors:
                return None
        d.expr.elems = values
        d.expr.table_type = ty
        d.is_table = True
        return d.expr

    def _only_constant(self, e):
        """`e` tiene solo lo que se puede calcular al compilar; los nombres de otras constantes
        quedan cambiados por su valor."""
        if isinstance(e, (NumLit, StrLit, BoolLit)):
            return
        if isinstance(e, Ident):
            if e.name in self.consts:
                lit = self._value_of(e.name, e)
                if isinstance(lit, ArrayLit):
                    self.fail(f"'{e.name}' is a table: it cannot be used in the value of another constant (yet)",
                              f"'{e.name}' es una tabla: no se puede usar en el valor de otra constante (todavía)", e)
                elif lit is not None:
                    self._put(e, lit)
                elif not self.errors:
                    self.fail(f"'{e.name}' has no value", f"'{e.name}' no tiene valor", e)
            else:
                self.fail(f"'{e.name}' is not a constant: the value of a constant is made of numbers, texts, bools and "
                          f"other constants",
                          f"'{e.name}' no es una constante: el valor de una constante sale de números, textos, bool y "
                          f"otras constantes", e)
            return
        if isinstance(e, BinOp):
            self._only_constant(e.left)
            self._only_constant(e.right)
            return
        if isinstance(e, UnaryOp):
            self._only_constant(e.expr)
            return
        if isinstance(e, Call) and isinstance(e.callee, Ident) and e.callee.name in _CONVERSIONS:
            for a in e.args:
                self._only_constant(a)
            return
        if isinstance(e, Call) and isinstance(e.callee, Ident):
            self.fail(f"a constant is computed when compiling: it cannot call '{e.callee.name}' (only the conversions "
                      f"between numbers, like to_f32)",
                      f"una constante se calcula al compilar: no puede llamar a '{e.callee.name}' (solo las conversiones "
                      f"entre números, como to_f32)", e)
            return
        self.fail("the value of a constant is a number, a text or a bool, or a calculation between them",
                  "el valor de una constante es un número, un texto o un bool, o una cuenta entre ellos", e)

    def _compute(self, d):
        from interpreter import Environment, Interpreter, ScarPanic, ScarRuntimeError
        from type_checker import TypeEnv, TypeError_
        if d.declared_type is not None and (d.declared_type.args or d.declared_type.name not in _ALLOWED_TYPES):
            self.fail(f"a constant is a number, a str or a bool, not {d.declared_type!r}",
                      f"una constante es un número, un str o un bool, no {d.declared_type!r}", d)
            return None
        # la regla de tipos es la de `let NOMBRE: T = cuenta`
        checker, env = self._new_checker(), TypeEnv()
        let = LetStmt(d.name, d.expr, False, d.declared_type)
        let.line, let.col, let.source_file = d.line, d.col, d.source_file
        try:
            checker._check_stmt(let, env, None, None)
            ty = env.get(d.name, d)
        except TypeError_ as e:
            checker.errors.append(e)
        if checker.errors:
            self.errors.extend(checker.errors)
            return None
        try:
            value = Interpreter(verbose=False).eval(d.expr, Environment())
        except (ScarRuntimeError, ScarPanic) as e:
            self.fail(f"the constant '{d.name}' cannot be computed: {e}",
                      f"la constante '{d.name}' no se puede calcular: {e}", d)
            return None
        if isinstance(value, float) and not math.isfinite(value):
            self.fail(f"the constant '{d.name}' cannot be computed: the result is not a finite number",
                      f"la constante '{d.name}' no se puede calcular: el resultado no es un número finito", d)
            return None
        lit = _literal(value, ty, d.name)
        d.const_ty, d.value = TypeAnn(ty.name), lit
        return lit

    @staticmethod
    def _new_checker():
        from type_checker import Checker
        return Checker()

    # -- usos --
    def _put(self, node, lit):
        """El nodo de un uso pasa a ser, en su lugar, el literal."""
        where = {k: getattr(node, k) for k in _SKIP if k in node.__dict__}
        node.__dict__.clear()
        node.__class__ = lit.__class__
        if isinstance(lit, ArrayLit):
            node.elems = copy.deepcopy(lit.elems)
            node.table_type = lit.table_type     # el suyo, sin mirar qué se espera al lado
            for n in node.elems:
                n.__dict__.update(where)
                if isinstance(n, UnaryOp):
                    n.expr.__dict__.update(where)
            node.__dict__.update(where)
            return
        for k, v in vars(lit).items():
            if isinstance(v, Node):
                inner = v.__class__.__new__(v.__class__)
                inner.__dict__.update(vars(v))
                inner.__dict__.update(where)
                v = inner
            node.__dict__[k] = v
        node.__dict__.update(where)

    def _replace_in(self, root):
        # en lo que viene de un módulo, un nombre sin prefijo es siempre algo local (modules.py): no
        # es la constante del programa que se llama igual
        consts = {k for k in self.consts if "." in k} if root.source_file else set(self.consts)
        tables = {k for k in consts if isinstance(self.values.get(k), ArrayLit)}
        stack = [root]
        while stack:
            n = stack.pop()
            if isinstance(n, (IndexExpr, SliceExpr, MethodCall)) and isinstance(n.obj, Ident) and n.obj.name in tables:
                # solo se la lee: queda el nombre (lo que no se le puede hacer lo dice el checker)
                n.obj.__class__ = ConstTable
                if getattr(n, "from_index", False):
                    self.fail(f"'{n.obj.name}' is a constant: its elements never change",
                              f"'{n.obj.name}' es una constante: sus elementos no cambian nunca", n)
            if isinstance(n, ConstTable):
                continue
            if isinstance(n, Ident):
                lit = self.values.get(n.name) if n.name in consts else None
                if lit is not None:
                    self._put(n, lit)
                continue
            if isinstance(n, Call) and isinstance(n.callee, Ident) and n.callee.name in consts:
                name = n.callee.name
                self.fail(f"'{name}' is a constant, not a function: it is written without '()'",
                          f"'{name}' es una constante, no una función: se escribe sin '()'", n)
                stack.extend(n.args)
                continue
            if isinstance(n, AssignStmt) and isinstance(n.target, Ident) and n.target.name in consts:
                name = n.target.name
                self.fail(f"'{name}' is a constant: its value never changes",
                          f"'{name}' es una constante: su valor no cambia nunca", n)
                stack.append(n.expr)
                continue
            stack.extend(_children(n))


def _children(n):
    if isinstance(n, Node):
        return [v for k, v in vars(n).items() if k not in _SKIP and isinstance(v, (Node, list, tuple, dict))]
    if isinstance(n, dict):
        return list(n.values())
    if isinstance(n, (list, tuple)):
        return [v for v in n if isinstance(v, (Node, list, tuple, dict))]
    return []


def _literal(value, ty, name):
    """El literal de `value` con el tipo fijo `ty`. Uno negativo es `-N`, como se escribe: ninguna
    otra pasada tiene que aprender que un NumLit puede ser negativo."""
    if ty.name == "str":
        lit = StrLit(value)
        return lit
    if ty.name == "bool":
        return BoolLit(bool(value))
    is_float = ty.name in ("f32", "f64")
    value = float(value) if is_float else int(value)
    negative = math.copysign(1.0, value) < 0 if is_float else value < 0
    num = NumLit(-value if negative else value)
    num.written = name     # los mensajes citan el nombre
    lit = UnaryOp("-", num) if negative else num
    for n in (num, lit):
        n.const_ty = TypeAnn(ty.name)
        if not is_float:
            n.int_type = ty.name
    if ty.name == "f32":
        lit.lit_f32 = value
        num.lit_f32 = abs(value)
    if negative and not is_float:
        lit.folded_literal = value
    return lit
