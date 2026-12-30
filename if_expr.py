"""if como expresión.

`let x = if c { .. a } else { .. b }` se baja, después de un primer pase del
checker (que dio el tipo del valor en `IfExpr.tipo_if` y todos los errores),
a código de siempre:

    let mut if_1: T = <un valor cualquiera de T>
    if c { ..; if_1 = a } else { ..; if_1 = b }
    let x = if_1

y el checker vuelve a correr sobre el programa bajado (type_checker.check).
El intérprete y el codegen nunca ven un IfExpr: reciben un if normal y una
variable, con todas las reglas de propiedad de siempre (como enum_match con
el match que da un valor).

Formas directas, sin temporal: `x = if ..` asigna `x` en cada rama y
`return if ..` hace `return` en cada rama. Un `else if` se baja a la misma
cadena. En cualquier otro lugar (un argumento, un operando, un campo) el if
va a un temporal, y para no cambiar el orden de evaluación, lo que estaba a
su izquierda en la misma expresión y no es un literal ni un lugar (una
llamada, una cuenta) también va antes a un temporal. De un elemento que no se
copia al leerlo (`f(d.capas[g], if ..)`) van antes solo sus índices. `a and (if ..)` se
baja a `if a { if .. } else { false }` (el if de la derecha solo corre si
hace falta), y `a or (if ..)` igual.
"""

from i18n import tr
import copy

from parser import (is_variant,
    ArrayLit, AssignStmt, BinOp, Block, BoolLit, BreakStmt, Call, EnumDecl, EnumPayload, EnumTag,
    EnumNew, ExprStmt, FieldAccess, FnDecl, NoValue,
    ForStmt, Ident, IfExpr, IfStmt, IndexExpr, LetStmt, MethodCall, Node, NumLit,
    PrintExpr, ReturnStmt, StrLit, StructDecl, StructLit, TryExpr, UnaryOp, WhileStmt,
    is_panic_stmt, child_nodes, _NON_CHILD_ATTRS,
)
import prelude
from enum_match import default_value
from types_ import TypeAnn, T_BOOL, T_VOID

_POSITION = ("line", "col", "source_file")


class IfExprError:
    def __init__(self, msg, node):
        self.msg = msg
        self.line = getattr(node, "line", None)
        self.col = getattr(node, "col", None)
        self.source_file = getattr(node, "source_file", None)


def _pos(node, src):
    for k in _POSITION:
        v = getattr(src, k, None)
        if v is not None:
            setattr(node, k, v)
    return node


def has_if(n):
    """True si en `n` (un nodo, una lista, un bloque) hay algún IfExpr o algún
    `?` (TryExpr, Paso 6d.2): los dos se sacan de la expresión a sentencias
    antes de ella, con las mismas reglas de orden."""
    stack = [n]
    while stack:
        x = stack.pop()
        if isinstance(x, (IfExpr, TryExpr)) or (isinstance(x, IndexExpr) and getattr(x, "temp_obj", False)):
            return True
        if isinstance(x, (Node, list, tuple, dict)):
            stack.extend(h for h in child_nodes(x) if isinstance(h, (Node, list, tuple, dict)))
    return False


def _is_trivial(e):
    """Un literal o un lugar: evaluarlo antes o después da lo mismo, y
    sacarlo a un temporal movería un valor que no es Copy."""
    if (isinstance(e, (NumLit, StrLit, BoolLit, Ident)) or is_variant(e, "None")):
        return True
    while isinstance(e, FieldAccess):
        e = e.obj
    return isinstance(e, Ident)


def _is_view(e):
    """Un lugar con un elemento en el camino (`d.capas[g]`, `m[i].pesos`) de algo que no se copia al leerlo:
    un struct, un Vec... Guardarlo en un temporal sería una copia, o moverlo; se queda donde está."""
    ty = getattr(e, "seen_type", None)
    if ty is None or ty.is_copy() or ty.name == "str":
        return False
    while isinstance(e, (FieldAccess, IndexExpr)):
        e = e.obj
    return isinstance(e, Ident)


def _same_place(a, b):
    if isinstance(a, Ident) and isinstance(b, Ident):
        return a.name == b.name
    if isinstance(a, FieldAccess) and isinstance(b, FieldAccess):
        return a.field == b.field and _same_place(a.obj, b.obj)
    return False


class _IfLowering:
    def __init__(self, program):
        self.structs = {it.name: it for it in program.items if isinstance(it, StructDecl)}
        enum_decls = [it for it in program.items if isinstance(it, EnumDecl)]
        self.enums = {it.name: [(v.name, list(v.types)) for v in it.variants] for it in enum_decls}
        self.enum_type_params = {it.name: list(it.type_params) for it in enum_decls}
        self.used = set()
        self._collect_names(program)
        self.n = 0
        self.error_list = []

    def _collect_names(self, program):
        stack = [program]
        while stack:
            x = stack.pop()
            if isinstance(x, Node):
                for k in ("name", "pattern", "var"):
                    v = getattr(x, k, None)
                    if isinstance(v, str):
                        self.used.add(v)
            if isinstance(x, (Node, list, tuple, dict)):
                stack.extend(h for h in child_nodes(x) if isinstance(h, (Node, list, tuple, dict)))
        # parámetros
        for it in program.items:
            for p in getattr(it, "params", None) or []:
                self.used.add(p.name)

    def _fresh_name(self):
        while True:
            self.n += 1
            name = f"if_{self.n}"
            if name not in self.used:
                self.used.add(name)
                return name

    def _default_value(self, t, src):
        """Un valor cualquiera de tipo t, para declarar el temporal (se pisa en
        la rama que corre). None si t no tiene uno que se pueda escribir. Es la
        misma función que usa enum_match (también para un enum)."""
        if t is None:
            return None
        return default_value(t, src, self.structs, self.enums, self.enum_type_params)

    # ---------- sentencias ----------
    def run_pass(self, program):
        for it in program.items:
            body = getattr(it, "body", None)
            if isinstance(it, FnDecl) and isinstance(body, Block):
                self._slice_block(body)

    def _slice_block(self, block):
        if not has_if(block):
            return
        new = []
        for st in block.stmts:
            new.extend(self._statement(st))
        block.stmts = new

    def _statement(self, st):
        if isinstance(st, LetStmt):
            if isinstance(st.expr, IfExpr):
                tmp = self._temp(st.expr)
                if tmp is None:
                    return [st]
                decl, name = tmp
                chain = self._chain(st.expr, ("assign", _pos(Ident(name), st)))
                st.expr = _pos(Ident(name), st.expr)
                return [decl] + chain + [st]
            before = []
            st.expr = self._drop(st.expr, before)
            return before + [st]
        if isinstance(st, AssignStmt):
            if isinstance(st.expr, IfExpr):
                return self._chain(st.expr, ("assign", st.target))
            before = []
            st.expr = self._drop(st.expr, before)
            return before + [st]
        if isinstance(st, ReturnStmt):
            if isinstance(st.expr, IfExpr):
                return self._chain(st.expr, ("return",))
            if st.expr is None:
                return [st]
            before = []
            st.expr = self._drop(st.expr, before)
            return before + [st]
        if isinstance(st, ExprStmt):
            before = []
            st.expr = self._drop(st.expr, before)
            return before + [st]
        if isinstance(st, IfStmt):
            # An if that gives a value in the condition goes to a temporary just
            # before this if. In an `else if`, the else block holds that if, so
            # its temporary goes inside the else block (it runs only if needed).
            before = []
            st.cond = self._drop(st.cond, before)
            self._slice_block(st.then_block)
            if st.else_block is not None:
                self._slice_block(st.else_block)
            return before + [st]
        if isinstance(st, WhileStmt) and has_if(st.cond):
            # `while c { body }` with an if that gives a value in c becomes
            #     while true { <what c needs first>  if not c' { break }  body }
            # so c is worked out again on every turn, also after a `continue`
            # (continue_stmt already turned it into ifs inside the body).
            before = []
            cond = self._drop(st.cond, before)
            leave = _pos(IfStmt(_pos(UnaryOp("not", cond), st.cond),
                                _pos(Block([_pos(BreakStmt(), st.cond)]), st.cond), None), st.cond)
            self._slice_block(st.body)
            st.body.stmts = before + [leave] + list(st.body.stmts)
            st.cond = _pos(BoolLit(True), st.cond)
            return [st]
        if isinstance(st, ForStmt) and (has_if(st.start) or has_if(st.end)):
            # the range is worked out once, before the loop: what its `?` needs
            # goes just before the for (Paso 6d.2)
            before = []
            st.start = self._drop(st.start, before)
            st.end = self._drop(st.end, before)
            self._slice_block(st.body)
            return before + [st]
        if isinstance(st, (WhileStmt, ForStmt)):
            self._slice_block(st.body)
            return [st]
        return [st]

    def _temp(self, e):
        """`let mut if_N: T = <defecto>` para el valor de `e`."""
        kind = getattr(e, "if_type", None)
        d = self._default_value(kind, e)
        if d is None and kind is not None:
            # una Gpu, un File, una Task...: no hay un valor cualquiera que escribir, y no hace falta:
            # cada rama le da uno o se va de la fn
            d = _pos(NoValue(copy.deepcopy(kind)), e)
        if d is None:
            return None
        name = self._fresh_name()
        decl = _pos(LetStmt(name, d, True, copy.deepcopy(kind)), e)
        decl.hidden = True
        return decl, name

    def _chain(self, e, shape):
        """El IfStmt (y lo que va antes, si la condición tiene algo que sacar)
        que hace en cada rama lo que dice `forma`: ("assign", lugar) o
        ("return",)."""
        before = []
        cond = self._drop(e.cond, before)
        then_b = _pos(Block(self._branch(e.then_block, shape)), e.then_block)
        else_b = _pos(Block(self._branch(e.else_block, shape)), e.else_block)
        return before + [_pos(IfStmt(cond, then_b, else_b), e)]

    def _branch(self, block, shape):
        body = _pos(Block(list(block.stmts[:-1])), block)
        self._slice_block(body)
        last = block.stmts[-1]
        if is_panic_stmt(last):
            final = [last]
        elif isinstance(last.expr, IfExpr):
            final = self._chain(last.expr, shape)
        else:
            before = []
            value = self._drop(last.expr, before)
            if shape[0] == "return":
                final = before + [_pos(ReturnStmt(value), last)]
            elif _same_place(shape[1], value):
                final = before  # `x = if c { x } else { 0 }`: esa rama no cambia nada
            else:
                final = before + [_pos(AssignStmt(copy.deepcopy(shape[1]), value), last)]
        return body.stmts + final

    # ---------- expresiones ----------
    def _drop(self, e, before):
        """Devuelve `e` sin IfExpr, agregando a `antes` lo que tiene que correr
        primero (en el orden en que corría adentro de la expresión)."""
        if isinstance(e, TryExpr):
            return self._drop_try(e, before)
        if isinstance(e, IndexExpr) and getattr(e, "temp_obj", False):
            # el elemento de un Vec recién hecho: el Vec va a una variable justo antes (la suelta al
            # cerrar su bloque), y el índice se lee después, como antes
            obj = self._drop(e.obj, before)
            name = self._fresh_name()
            kind = getattr(e.obj, "seen_type", None)
            decl = _pos(LetStmt(name, obj, False, copy.deepcopy(kind) if kind is not None else None), e.obj)
            decl.hidden = True
            before.append(decl)
            e.obj = _pos(Ident(name), e.obj)
            e.temp_obj = False
            e.index = self._drop(e.index, before)
            return e
        if isinstance(e, IfExpr):
            tmp = self._temp(e)
            if tmp is None:
                return e
            decl, name = tmp
            before.append(decl)
            before.extend(self._chain(e, ("assign", _pos(Ident(name), e))))
            return _pos(Ident(name), e)
        if not has_if(e):
            return e
        if isinstance(e, BinOp) and e.op in ("and", "or") and has_if(e.right):
            si = _pos(ExprStmt(e.right), e.right)
            short = _pos(ExprStmt(_pos(BoolLit(e.op == "or"), e)), e)
            if e.op == "and":
                fresh = IfExpr(e.left, _pos(Block([si]), e.right), _pos(Block([short]), e))
            else:
                fresh = IfExpr(e.left, _pos(Block([short]), e), _pos(Block([si]), e.right))
            _pos(fresh, e)
            fresh.if_type = T_BOOL
            return self._drop(fresh, before)
        pending = []
        for get, put in self._places(e):
            v = get()
            if v is None:
                continue
            if has_if(v):
                for g2, p2 in pending:
                    w = g2()
                    if _is_view(w):
                        self._indices_first(w, before)
                    elif not _is_trivial(w):
                        name = self._fresh_name()
                        kind = getattr(w, "seen_type", None)
                        if kind is not None and kind == T_VOID:
                            kind = None
                        decl = _pos(LetStmt(name, w, False,
                                            copy.deepcopy(kind) if kind is not None else None), w)
                        decl.hidden = True
                        before.append(decl)
                        p2(_pos(Ident(name), w))
                pending = []
                put(self._drop(v, before))
            else:
                pending.append((get, put))
        return e

    def _indices_first(self, e, before):
        """Los índices de un lugar que se queda en su sitio se calculan antes, en el orden en que se leen."""
        if isinstance(e, FieldAccess):
            self._indices_first(e.obj, before)
        elif isinstance(e, IndexExpr):
            self._indices_first(e.obj, before)
            if not isinstance(e.index, NumLit):
                name = self._fresh_name()
                kind = getattr(e.index, "seen_type", None)
                decl = _pos(LetStmt(name, e.index, False, copy.deepcopy(kind)), e.index)
                decl.hidden = True
                before.append(decl)
                e.index = _pos(Ident(name), e.index)

    def _drop_try(self, e, before):
        """`e?` (Paso 6d.2) is the match of the enum, written out:

            let t = e
            if t is Err { return Err(its message) }      (an Option: return None)
            <the data of t, bound as an arm binds it>

        What `e` needs runs first (its own `?` or ifs), in order. The data is a
        view of t that can be taken out (`let x = f()?` takes it), as
        in an arm of a match; a number or a str is read or copied."""
        inner = self._drop(e.expr, before)
        whole = getattr(e.expr, "seen_type", None)
        enum = "Option" if whole is not None and whole.name == "Option" else "Result"
        variants = prelude.PRELUDE_ENUMS[enum].variants
        bad_idx = 0                       # None / Err: the first variant
        good = variants[1]                # Some / Ok
        name = self._fresh_name()
        decl = _pos(LetStmt(name, inner, False, copy.deepcopy(whole) if whole is not None else None), e)
        decl.hidden = True
        before.append(decl)
        tag = _pos(BinOp("==", _pos(EnumTag(_pos(Ident(name), e), enum), e), _pos(NumLit(bad_idx), e)), e)
        if enum == "Option":
            back = _pos(EnumNew("Option", "None", bad_idx, []), e)
        else:
            msg = _pos(EnumPayload(_pos(Ident(name), e), "Result", variants[0].name, bad_idx, 0), e)
            msg.payload_copy = False
            msg.payload_view = False
            msg.payload_type = variants[0].types[0]
            msg.enum_params = list(prelude.PRELUDE_ENUMS["Result"].type_params)
            back = _pos(EnumNew("Result", "Err", bad_idx, [msg]), e)
        before.append(_pos(IfStmt(tag, _pos(Block([_pos(ReturnStmt(back), e)]), e), None), e))
        value_ty = whole.args[0] if whole is not None and whole.args else None
        data = _pos(EnumPayload(_pos(Ident(name), e), enum, good.name, 1, 0), e)
        data.payload_copy = False
        data.payload_view = value_ty is not None and value_ty.name != "str" and not value_ty.is_copy()
        data.payload_type = good.types[0]
        data.enum_params = list(prelude.PRELUDE_ENUMS[enum].type_params)
        bound = self._fresh_name()
        let = _pos(LetStmt(bound, data), e)
        let.hidden = True
        let.match_payload = True
        before.append(let)
        return _pos(Ident(bound), e)

    @staticmethod
    def _places(e):
        """Los hijos expresión de `e`, en el orden en que se evalúan, como
        pares (leer, escribir)."""
        def attr(name):
            return (lambda: getattr(e, name), lambda v: setattr(e, name, v))

        def item(items, i):
            return (lambda: items[i], lambda v: items.__setitem__(i, v))

        def field_c(d, k):
            return (lambda: d[k], lambda v: d.__setitem__(k, v))

        if isinstance(e, Call):
            out = [] if isinstance(e.callee, Ident) else [attr("callee")]
            return out + [item(e.args, i) for i in range(len(e.args))]
        if isinstance(e, MethodCall):
            return [attr("obj")] + [item(e.args, i) for i in range(len(e.args))]
        if isinstance(e, StructLit):
            if isinstance(e.fields, dict):
                return [field_c(e.fields, k) for k in list(e.fields)]
            return []
        if isinstance(e, (ArrayLit,)):
            return [item(e.elems, i) for i in range(len(e.elems))]
        if isinstance(e, PrintExpr):
            return [item(e.args, i) for i in range(len(e.args))]
        if isinstance(e, BinOp):
            return [attr("left"), attr("right")]
        if isinstance(e, IndexExpr):
            return [attr("obj"), attr("index")]
        out = []
        for k, v in list(vars(e).items()):
            if k in _POSITION:
                continue
            if isinstance(v, Node) and not isinstance(v, (Block, TypeAnn)):
                out.append(attr(k))
            elif isinstance(v, list):
                out.extend(item(v, i) for i in range(len(v)) if isinstance(v[i], Node))
        return out


def any_if_expr(program):
    """Si hay algo que bajar: un if que da un valor, un `?`, o el elemento de un Vec recién hecho
    (`[10, 20, 30][i]`, `two()[1]`), que se marca acá (temp_obj) para que el checker lo deje pasar."""
    found = False
    stack = [program]
    while stack:
        x = stack.pop()
        if (isinstance(x, IndexExpr) and not _is_place_expr(x.obj) and not isinstance(x.obj, StrLit)
                # array_new() toma su tipo de donde va: solo, sin un lugar, no tiene uno (y lo dice el checker)
                and not (isinstance(x.obj, Call) and getattr(x.obj.callee, "name", None) == "array_new")):
            x.temp_obj = True
            found = True
        if isinstance(x, (IfExpr, TryExpr)):
            found = True
        if isinstance(x, (Node, list, tuple, dict)):
            stack.extend(h for h in child_nodes(x) if isinstance(h, (Node, list, tuple, dict)))
    return found


def _is_place_expr(e):
    from parser import Parser
    return Parser._is_place(e)


def _lend_through_branches(node):
    """`f(x, if c { a } else { b })` donde f solo lee ese parámetro (el checker marcó el if con
    lends_to_call): la llamada va a cada rama, `if c { f(x, a) } else { f(x, b) }`, y así el if presta
    lo que da en vez de moverlo a un temporal. Los otros argumentos son lugares o literales
    (escribirlos en cada rama no cambia nada). Una llamada que no da nada, sola en su sentencia,
    queda como un if normal; la que da un valor, como un if que da ese valor."""
    for key, value in list(vars(node).items()) if isinstance(node, Node) else ():
        if key in _NON_CHILD_ATTRS:
            continue
        if isinstance(value, list):
            for k, item in enumerate(value):
                value[k] = _lend_call(item)
                if isinstance(value[k], (Node, list)):
                    _lend_through_branches(value[k])
        elif isinstance(value, Node):
            fresh = _lend_call(value)
            setattr(node, key, fresh)
            _lend_through_branches(fresh)


def _lend_call(node):
    stmt = node if isinstance(node, ExprStmt) else None
    call = stmt.expr if stmt is not None else node
    if not isinstance(call, Call):
        return node
    j = next((k for k, a in enumerate(call.args)
              if isinstance(a, IfExpr) and getattr(a, "lends_to_call", None) is call), None)
    if j is None:
        return node
    kind = getattr(call, "seen_type", None)
    void = kind is None or kind == T_VOID
    if void and stmt is None:
        return node      # (una llamada sin valor adentro de una expresión no pasa el checker)

    def spread(if_e):
        def branch(block):
            last = block.stmts[-1]
            if is_panic_stmt(last) or not isinstance(last, ExprStmt):
                return block
            value = last.expr
            if isinstance(value, IfExpr):
                inner = spread(value)
                new_last = _pos(ExprStmt(inner), last) if not void else inner
            else:
                args = [copy.deepcopy(a) if k != j else value for k, a in enumerate(call.args)]
                fresh = _pos(copy.copy(call), call)
                fresh.args = args
                new_last = _pos(ExprStmt(fresh), last)
            return _pos(Block(list(block.stmts[:-1]) + [new_last]), block)
        if void:
            return _pos(IfStmt(if_e.cond, branch(if_e.then_block), branch(if_e.else_block)), if_e)
        fresh = _pos(IfExpr(if_e.cond, branch(if_e.then_block), branch(if_e.else_block)), if_e)
        fresh.if_type = kind
        fresh.seen_type = kind
        return fresh
    out = spread(call.args[j])
    return out if (void or stmt is None) else _pos(ExprStmt(out), stmt)


def lower_if_expr(program):
    """Baja todos los IfExpr del programa (en el lugar). Devuelve la lista de
    errores (un if cuyo tipo no tiene un valor por defecto que escribir)."""
    _lend_through_branches(program)
    b = _IfLowering(program)
    b.run_pass(program)
    return b.error_list
