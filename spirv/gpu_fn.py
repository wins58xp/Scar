"""De una `gpu fn` a SPIR-V, igual bit a bit al C del binario y al intérprete.

translate(cg, nombre, escribe) da el Shader de una gpu fn que se lanza: sus palabras de SPIR-V y sus
sitios de error. Trabaja sobre el mismo programa ya bajado que el C (codegen/), con los tipos que da el
Codegen (`infer`), así que las dos traducciones parten de lo mismo.

El shader:
- Corre 64 `i` por grupo. Constantes (4 uint): dónde empiezan los argumentos, el lugar para el error,
  el primer i y cuántos.
- Buffers: 0, los argumentos (el largo de cada GpuVec y después los demás, palabra por palabra); 1, los
  errores; desde el 2, los GpuVec. Todos de uint: un f32 se guarda y se lee con sus bits.
- Una función por cada (gpu fn, buffers que recibe): SPIR-V no deja pasar un buffer como parámetro. No
  hay recursión, así que son finitas. Un struct o un Array se pasan por referencia, como en SCAR.
- f32: + - * con un redondeo cada una (NoContraction). Vulkan no promete el resultado de la división, así
  que `/`, `%`, sqrt, exp, ln, sin, cos y pow van propias (spirv/f32_math.py).
- Los errores (un índice, un desborde, una división por cero) son los mismos que en la CPU. Cada
  comprobación es un sitio con su número; el que falla lo anota y termina. Se anota con mínimos
  atómicos de (i << 12 | dato): todos los datos que quedan son del menor i que falló, sin candados.
  El mensaje no se arma acá: el sitio trae la llamada de C que da ese error (`blame`).
- `--fast` es una constante que se fija al armar el programa: sin ella, el compilador de la tarjeta
  borra las comprobaciones que el C tampoco hace.

NotOnCard: lo que no se puede traducir igual. El launch corre entonces en la CPU, con los mismos bits.
"""
import math
import os

from parser import (
    ArrayLit, AssignStmt, BinOp, BoolLit, BreakStmt, Call, ConstTable, ExprStmt, FieldAccess, ForStmt, Ident,
    IfStmt, IndexExpr, LetStmt, MethodCall, Node, NumLit, ReturnStmt, SliceExpr, StructLit, UnaryOp, WhileStmt,
    child_nodes,
)
from spirv import f32_math
from spirv.builder import (
    BUILTIN_GLOBAL_INVOCATION_ID, CAP_ROUNDING_MODE_RTE, DEC_ALIASED, Function,
    MODE_ROUNDING_MODE_RTE, Module, SCOPE_DEVICE, SC_FUNCTION, SC_INPUT, SC_PRIVATE, SC_PUSH_CONSTANT,
    SC_STORAGE_BUFFER,
)
from types_ import GPUVEC_MARK, INT_RANGES, MATH_F32, T_BOOL, T_F32, T_I32, T_U32, round_f32

LOCAL_SIZE = 64
ERR_WORDS = 8          # por lanzamiento: (i, sitio), 3 pedazos de cada uno de los dos valores, y uno libre
SITE_BITS = 12
FIRST_VEC = 2          # el binding del primer GpuVec


class NotOnCard(Exception):
    """Esta gpu fn no se puede correr igual en la tarjeta: corre en la CPU."""


class Shader:
    def __init__(self, words, sites, n_vecs):
        self.words, self.sites, self.n_vecs = words, sites, n_vecs


class _Place:
    """Un lugar: una variable y el camino hasta adentro ('ptr'), o unas palabras de los argumentos
    ('arg': `offset` fijas más `dyn`, los índices que se calculan al correr)."""
    def __init__(self, kind, ty, base=None, storage=None, path=(), offset=0, dyn=None):
        self.kind, self.ty, self.base, self.storage, self.path = kind, ty, base, storage, tuple(path)
        self.offset, self.dyn = offset, dyn


def _assigned(decl):
    """Los nombres que la función cambia (`x = ...`, `x.y = ...`, `x[i] = ...`)."""
    out, stack = set(), [decl.body]

    def root(e):
        while isinstance(e, (FieldAccess, IndexExpr)):
            e = e.obj
        return e.name if isinstance(e, Ident) else None

    while stack:
        n = stack.pop()
        if isinstance(n, AssignStmt):
            out.add(root(n.target))
        elif isinstance(n, MethodCall) and n.method == "set":
            out.add(root(n.obj))
        if isinstance(n, (Node, list, tuple, dict)):
            stack.extend(child_nodes(n))
    return out


def _written(e):
    """El valor de un número escrito (`3`, `-0.5`), o None."""
    if not isinstance(e, (NumLit, UnaryOp)):
        return None
    if e.lit_f32 is not None:
        return e.lit_f32
    if isinstance(e, NumLit):
        return e.value
    if e.folded_literal is not None:
        return e.folded_literal
    return -e.expr.value if e.op == "-" and isinstance(e.expr, NumLit) else None


def translate(cg, name, writes):
    return _Program(cg, name, writes).shader


class _Program:
    """El módulo entero de una gpu fn que se lanza."""

    def __init__(self, cg, name, writes):
        self.cg, self.decls = cg, cg.gpu_fns
        self.m = m = Module()
        self.uint, self.int, self.float, self.bool, self.void = m.t_uint(), m.t_int(), m.t_float(), m.t_bool(), m.t_void()
        self.sites = []        # (línea, archivo o None, la llamada de C que da el error)
        self._types, self._tables, self._fns, self._helpers = {}, {}, {}, {}
        self.math_tables = {}  # las tablas de f32_math.py
        decl = self.decls[name]
        vecs = [(k, p) for k, p in enumerate(decl.params) if (p.type_ann or T_I32).name == GPUVEC_MARK]
        self.args = m.storage_buffer(self.uint, 4, 0, True, "Args")
        self.err = m.storage_buffer(self.uint, 4, 1, False, "Err")
        self.vecs = []
        for b, (k, p) in enumerate(vecs):
            var = m.storage_buffer(self.uint, 4, FIRST_VEC + b, k not in writes, f"V{b}")
            m.decorate(var, DEC_ALIASED)     # el mismo GpuVec puede llegar dos veces
            self.vecs.append(var)
        self.push = m.push_constants(4)
        gid = m.builtin_input(BUILTIN_GLOBAL_INVOCATION_ID, m.t_vec(self.uint, 3), "gid")
        self.checked = m.spec_bool(0, "revisa")
        self.failed = m.global_var(SC_PRIVATE, self.bool, "fallo", m.c_bool(False))
        self.rel = m.global_var(SC_PRIVATE, self.uint, "rel", m.c_uint(0))
        self.args_at = m.global_var(SC_PRIVATE, self.uint, "args_en", m.c_uint(0))
        self.lens = [m.global_var(SC_PRIVATE, self.uint, f"largo{b}", m.c_uint(0)) for b in range(len(vecs))]

        f = Function(m, self.void)
        u = m.c_uint

        def push(k):
            return f.load(self.uint, f.chain(SC_PUSH_CONSTANT, self.uint, self.push, u(k)))

        g3 = f.load(m.t_vec(self.uint, 3), gid)
        rel = f.op("CompositeExtract", self.uint, g3, 0)
        self._leave_if(f, f.op("UGreaterThanEqual", self.bool, rel, push(3)))
        # un lanzamiento anterior falló: lo que hay en los GpuVec no vale, y el programa ya termina ahí
        first = f.load(self.uint, f.chain(SC_STORAGE_BUFFER, self.uint, self.err, u(0), u(0)))
        self._leave_if(f, f.op("ULessThan", self.bool, first, push(1)))
        f.store(self.rel, rel)
        f.store(self.args_at, push(0))
        for b, var in enumerate(self.lens):
            f.store(var, self.arg_word(f, b, None))
        # los argumentos sueltos, en palabras, después de los largos
        args, off, b = [], len(vecs), 0
        for k, p in enumerate(decl.params):
            ty = p.type_ann or T_I32
            if k == 0:
                args.append(("turn", None))
            elif ty.name == GPUVEC_MARK:
                args.append(("vec", b))
                b += 1
            else:
                args.append(("arg", off))
                off += self.size(ty)
        body = _Fn(self, decl, args)
        f.emit("FunctionCall", self.void, m.new_id(), body.f.id)
        f.ret_void()
        m.capability(CAP_ROUNDING_MODE_RTE)
        m.compute_entry(f, (LOCAL_SIZE, 1, 1), True)
        m.exec_modes.append(m.inst("ExecutionMode", f.id, MODE_ROUNDING_MODE_RTE, 32))
        if len(self.sites) >= 1 << SITE_BITS:
            raise NotOnCard(f"{len(self.sites)} comprobaciones")
        self.shader = Shader(m.words(), self.sites, len(vecs))

    def _leave_if(self, f, cond):
        then, merge = f.if_(cond)
        f.begin(then)
        f.ret_void()
        f.begin(merge)

    def arg_word(self, f, offset, dyn):
        at = f.op("IAdd", self.uint, f.load(self.uint, self.args_at), self.m.c_uint(offset))
        if dyn is not None:
            at = f.op("IAdd", self.uint, at, dyn)
        return f.load(self.uint, f.chain(SC_STORAGE_BUFFER, self.uint, self.args, self.m.c_uint(0), at))

    # --- tipos ---
    def fields(self, ty):
        return self.cg.structs[ty.name]

    def is_array(self, ty):
        return ty.name in self.cg.arrays

    def is_scalar(self, ty):
        return ty.name in ("i32", "u32", "f32", "bool")

    def type(self, ty):
        n = ty.name
        if n not in self._types:
            if n in ("i32", "u32", "f32", "bool"):
                t = {"i32": self.int, "u32": self.uint, "f32": self.float, "bool": self.bool}[n]
            elif self.is_array(ty):
                elem, count = self.cg.arrays[n]
                t = self.m.t_array(self.type(elem), count)
            elif n in self.cg.structs:
                members = [self.type(t) for t in self.fields(ty).values()]
                if not members:
                    raise NotOnCard("un struct sin campos")
                t = self.m.struct(members)
            else:
                raise NotOnCard(f"el tipo {ty!r}")
            self._types[n] = t
        return self._types[n]

    def pair(self, t):
        """El struct {bajo, alto} que da un producto de 32 x 32 bits."""
        if ("par", t) not in self._types:
            self._types[("par", t)] = self.m.struct([t, t])
        return self._types[("par", t)]

    def size(self, ty):
        """Cuántas palabras ocupa en los argumentos."""
        if self.is_scalar(ty):
            return 1
        if self.is_array(ty):
            elem, count = self.cg.arrays[ty.name]
            return count * self.size(elem)
        return sum(self.size(t) for t in self.fields(ty).values())

    def table(self, name):
        """Una tabla constante: una variable con sus valores puestos."""
        if name not in self._tables:
            d = self.cg.tables[name]
            ty = d.declared_type
            elem = self.cg.arrays[ty.name][0]
            values = [self.constant(e, elem) for e in d.expr.elems]
            t = self.type(ty)
            self._tables[name] = (ty, self.m.global_var(SC_PRIVATE, t, None, self.m.c_composite(t, values)))
        return self._tables[name]

    def constant(self, e, ty):
        if isinstance(e, BoolLit):
            return self.m.c_bool(e.value)
        v = _written(e)
        if v is None:
            raise NotOnCard("un elemento de una tabla que no es un literal")
        return self.number(v, ty)

    def number(self, v, ty):
        if ty.name == "f32":
            return self.m.c_float(round_f32(float(v)))
        lo, hi = INT_RANGES[ty.name]
        if not lo <= int(v) <= hi:
            raise NotOnCard(f"{v} no entra en un {ty!r}")
        return self.m.c_int(int(v)) if ty.name == "i32" else self.m.c_uint(int(v))

    # --- errores ---
    def site(self, stmt, call):
        file = getattr(stmt, "source_file", None)
        key = (getattr(stmt, "line", 0) or 0, os.path.basename(file) if file else None, call)
        if key not in self.sites:
            self.sites.append(key)
        return self.sites.index(key)

    def blame(self):
        """err(sitio, a, b): anota el error de este i (ver el docstring del módulo) y queda en `fallo`."""
        if "blame" not in self._helpers:
            m, u = self.m, self.m.c_uint
            f = Function(m, self.void, (self.uint,) * 3, "err")
            site, a, b = f.params
            slot = f.load(self.uint, f.chain(SC_PUSH_CONSTANT, self.uint, self.push, u(1)))
            base = f.op("IAdd", self.uint, f.op("IMul", self.uint, slot, u(ERR_WORDS)), u(ERR_WORDS))
            key = f.op("ShiftLeftLogical", self.uint, f.load(self.uint, self.rel), u(SITE_BITS))

            def lower(at, value):
                p = f.chain(SC_STORAGE_BUFFER, self.uint, self.err, u(0), at)
                f.emit("AtomicUMin", self.uint, m.new_id(), p, u(SCOPE_DEVICE), u(0), value)

            lower(base, f.op("BitwiseOr", self.uint, key, site))
            for k, (v, shift) in enumerate([(a, 0), (a, 12), (a, 24), (b, 0), (b, 12), (b, 24)]):
                part = f.op("BitwiseAnd", self.uint, f.op("ShiftRightLogical", self.uint, v, u(shift)), u(0xFFF))
                lower(f.op("IAdd", self.uint, base, u(k + 1)), f.op("BitwiseOr", self.uint, key, part))
            lower(u(0), slot)
            f.store(self.failed, m.c_bool(True))
            f.ret_void()
            self._helpers["blame"] = f.id
        return self._helpers["blame"]

    # --- funciones ---
    def fn(self, decl, vecs):
        """La función de `decl` con esos buffers en sus parámetros GpuVec."""
        key = (decl.name, tuple(vecs))
        if key not in self._fns:
            args, b = [], iter(vecs)
            for p in decl.params:
                args.append(("vec", next(b)) if (p.type_ann or T_I32).name == GPUVEC_MARK else ("param", None))
            self._fns[key] = _Fn(self, decl, args)
        return self._fns[key]

    def f32_op(self, which):
        if which not in self._helpers:
            self._helpers[which] = getattr(f32_math, which)(self)
        return self._helpers[which]


class _Fn:
    """Una función de SPIR-V: la traducción de una gpu fn."""

    def __init__(self, prog, decl, args):
        self.p, self.cg, self.m, self.decl = prog, prog.cg, prog.m, decl
        self.ret = decl.return_type
        self.has_value = self.ret is not None and self.ret.name != "void"
        self.can_fail = False
        self.changed = _assigned(decl)
        self.env, self.binds = {}, {}
        self.stmt = decl
        params = []
        for p, (kind, _) in zip(decl.params, args):
            ty = p.type_ann or T_I32
            if kind == "param":
                t = prog.type(ty)
                params.append(t if prog.is_scalar(ty) else self.m.t_ptr(SC_FUNCTION, t))
        self.f = f = Function(self.m, prog.type(self.ret) if self.has_value else prog.void,
                              tuple(params), decl.name)
        ids = iter(f.params)
        for p, (kind, x) in zip(decl.params, args):
            ty, name = p.type_ann or T_I32, p.name
            self.env[name] = ty
            if kind == "vec":
                self.binds[name] = ("vec", x)
            elif kind == "arg":
                place = _Place("arg", ty, offset=x)
                if prog.is_scalar(ty) and name not in self.changed:
                    self.binds[name] = ("val", self.load(place))
                elif name in self.changed or self._given_away(name):
                    var = f.local(prog.type(ty))      # cada i, su copia
                    f.store(var, self.load(place))
                    self.binds[name] = ("var", var, SC_FUNCTION)
                else:
                    self.binds[name] = ("place", place)
            else:
                if kind == "turn":
                    x = self._turn()
                else:
                    x = next(ids)
                if prog.is_scalar(ty) and name in self.changed:
                    var = f.local(prog.type(ty))
                    f.store(var, x)
                    self.binds[name] = ("var", var, SC_FUNCTION)
                elif prog.is_scalar(ty):
                    self.binds[name] = ("val", x)
                else:
                    self.binds[name] = ("var", x, SC_FUNCTION)
        self.open = True
        self.loops = []
        self.block(decl.body.stmts)
        if self.open:
            if self.has_value:
                f.emit("Unreachable")    # el checker exige un return en cada camino
            else:
                f.ret_void()

    def _turn(self):
        """El i de esta vuelta, en la función que se lanza."""
        p, u = self.p, self.m.c_uint
        start = self.f.load(p.uint, self.f.chain(SC_PUSH_CONSTANT, p.uint, p.push, u(2)))
        return self.f.op("Bitcast", p.int, self.f.op("IAdd", p.uint, start, self.f.load(p.uint, p.rel)))

    def _given_away(self, name):
        """¿Se le pasa entero (o un pedazo) a otra gpu fn? La recibe por referencia: tiene que ser una
        variable."""
        stack = [self.decl.body]
        while stack:
            n = stack.pop()
            if isinstance(n, Call) and isinstance(n.callee, Ident) and n.callee.name in self.p.decls:
                for a in n.args:
                    while isinstance(a, (FieldAccess, IndexExpr)):
                        a = a.obj
                    if isinstance(a, Ident) and a.name == name:
                        return True
            if isinstance(n, (Node, list, tuple, dict)):
                stack.extend(child_nodes(n))
        return False

    # --- sentencias ---
    def block(self, stmts):
        env, binds = dict(self.env), dict(self.binds)
        for s in stmts:
            if not self.open:
                break
            self.stmt = s
            self.statement(s)
        self.env, self.binds = env, binds

    def jump(self, target):
        if self.open:
            self.f.branch(target)
        self.open = False

    def start(self, label):
        self.f.begin(label)
        self.open = True

    def statement(self, s):
        f = self.f
        if isinstance(s, LetStmt):
            self.let(s)
        elif isinstance(s, AssignStmt):
            self.assign(s)
        elif isinstance(s, ExprStmt):
            if isinstance(s.expr, MethodCall) and s.expr.method == "set":
                self.set_item(s.expr)
            else:
                self.expr(s.expr)
        elif isinstance(s, ReturnStmt):
            if s.expr is None:
                f.ret_void()
            else:
                f.emit("ReturnValue", self.as_(s.expr, self.ret))
            self.open = False
        elif isinstance(s, IfStmt):
            cond = self.expr(s.cond)
            has_else = s.else_block is not None and s.else_block.stmts
            if has_else:
                then, other, merge = f.if_else(cond)
            else:
                then, merge = f.if_(cond)
            reached = not has_else
            self.start(then)
            self.block(s.then_block.stmts)
            reached |= self.open
            self.jump(merge)
            if has_else:
                self.start(other)
                self.stmt = s
                self.block(s.else_block.stmts)
                reached |= self.open
                self.jump(merge)
            self.start(merge)
            if not reached:
                f.emit("Unreachable")
                self.open = False
        elif isinstance(s, WhileStmt):
            head, cond_b, body, cont, merge = f.loop()
            f.loop_header(head, cond_b, merge, cont)
            self.start(cond_b)
            f.branch_cond(self.expr(s.cond), body, merge)
            self.loop_body(s.body, body, cont, merge)
            self.start(cont)
            f.branch(head)
            self.start(merge)
        elif isinstance(s, ForStmt):
            self.for_(s)
        elif isinstance(s, BreakStmt):
            self.jump(self.loops[-1])
        else:
            raise NotOnCard(type(s).__name__)

    def loop_body(self, body, label, cont, merge):
        self.start(label)
        self.loops.append(merge)
        self.block(body.stmts)
        self.loops.pop()
        self.jump(cont)

    def for_(self, s):
        f, p = self.f, self.p
        ty = T_I32
        for e in (s.start, s.end):
            t = self.infer(e)
            if t.name not in ("i32", "u32"):
                raise NotOnCard(f"un for de {t!r}")
            if t.name == "u32":
                ty = T_U32
        start, end = self.as_(s.start, ty), self.as_(s.end, ty)
        t = p.type(ty)
        var = f.local(t)
        f.store(var, start)
        head, cond_b, body, cont, merge = f.loop()
        f.loop_header(head, cond_b, merge, cont)
        self.start(cond_b)
        now = f.load(t, var)
        f.branch_cond(f.op("SLessThan" if ty == T_I32 else "ULessThan", p.bool, now, end), body, merge)
        env, binds = dict(self.env), dict(self.binds)
        self.env[s.var] = ty
        self.binds[s.var] = ("var", var, SC_FUNCTION) if s.var in self.changed else ("val", now)
        self.loop_body(s.body, body, cont, merge)
        self.env, self.binds = env, binds
        self.start(cont)
        f.store(var, f.op("IAdd", t, f.load(t, var), self.p.number(1, ty)))
        f.branch(head)
        self.start(merge)

    def let(self, s):
        if isinstance(s.expr, SliceExpr):
            # lo que recorre un `for x in a`: a mismo, que no cambia mientras tanto (slices.py)
            place = self.place(s.expr.obj)
            self.env[s.name] = place.ty
            self.binds[s.name] = ("place", place)
            return
        ty = s.declared_type or self.infer(s.expr)
        value = self.as_(s.expr, ty)
        self.env[s.name] = ty
        if self.p.is_scalar(ty) and not s.mutable and s.name not in self.changed:
            self.binds[s.name] = ("val", value)
            return
        var = self.f.local(self.p.type(ty))
        self.f.store(var, value)
        self.binds[s.name] = ("var", var, SC_FUNCTION)

    def assign(self, s):
        # el valor primero y después el lugar, como el C
        ty = self.type_of_place(s.target)
        value = self.as_(s.expr, ty)
        self.store(self.place(s.target), value)

    def set_item(self, e):
        """`v[i] = x`: el índice, el valor, y recién ahí el rango."""
        obj_ty = self.infer(e.obj)
        index = self.as_(e.args[0], T_I32)
        if obj_ty.name == GPUVEC_MARK:
            elem = obj_ty.args[0]
            value = self.as_(e.args[1], elem)
            self.store_vec(self.vec(e.obj), index, value, elem)
            return
        elem, n = self.cg.arrays[obj_ty.name]
        value = self.as_(e.args[1], elem)
        self.store(self.element(self.place(e.obj), index, e.args[0]), value)

    # --- lugares ---
    def infer(self, e):
        return self.cg.infer(e, self.env)

    def type_of_place(self, e):
        if isinstance(e, Ident):
            return self.env[e.name]
        if isinstance(e, FieldAccess):
            return self.p.fields(self.type_of_place(e.obj))[e.field]
        ty = self.type_of_place(e.obj)
        return ty.args[0] if ty.name == GPUVEC_MARK else self.cg.arrays[ty.name][0]

    def place(self, e):
        """El lugar de `e`: una variable, un campo o un elemento de un Array; un valor recién hecho, una
        variable nueva."""
        p = self.p
        if isinstance(e, ConstTable):
            ty, var = p.table(e.name)
            return _Place("ptr", ty, var, SC_PRIVATE)
        if isinstance(e, Ident):
            bind = self.binds[e.name]
            if bind[0] == "place":
                return bind[1]
            if bind[0] == "var":
                return _Place("ptr", self.env[e.name], bind[1], bind[2])
            if bind[0] == "vec":
                raise NotOnCard("un GpuVec usado como un valor")
        elif isinstance(e, FieldAccess):
            obj = self.place(e.obj)
            fields = p.fields(obj.ty)
            names = list(fields)
            k = names.index(e.field)
            ty = fields[e.field]
            if obj.kind == "arg":
                before = sum(p.size(fields[n]) for n in names[:k])
                return _Place("arg", ty, offset=obj.offset + before, dyn=obj.dyn)
            return _Place("ptr", ty, obj.base, obj.storage, obj.path + (self.m.c_uint(k),))
        elif isinstance(e, IndexExpr) and self.infer(e.obj).name != GPUVEC_MARK:
            obj = self.place(e.obj)
            return self.element(obj, self.as_(e.index, T_I32), e.index)
        ty = self.infer(e)
        var = self.f.local(p.type(ty))
        self.f.store(var, self.as_(e, ty))
        return _Place("ptr", ty, var, SC_FUNCTION)

    def element(self, obj, index, index_expr):
        p, f = self.p, self.f
        elem, n = self.cg.arrays[obj.ty.name]
        if not isinstance(index_expr, NumLit):
            # (un índice escrito ya lo vio el checker, adentro)
            self.check_range(index, self.m.c_uint(n))
        if obj.kind == "arg":
            step = f.op("IMul", p.uint, f.op("Bitcast", p.uint, index), self.m.c_uint(p.size(elem)))
            dyn = step if obj.dyn is None else f.op("IAdd", p.uint, obj.dyn, step)
            return _Place("arg", elem, offset=obj.offset, dyn=dyn)
        return _Place("ptr", elem, obj.base, obj.storage, obj.path + (index,))

    def pointer(self, place):
        if not place.path:
            return place.base
        return self.f.chain(place.storage, self.p.type(place.ty), place.base, *place.path)

    def store(self, place, value):
        if place.kind == "arg":
            raise AssertionError("un argumento que cambia tiene su variable")
        self.f.store(self.pointer(place), value)

    def load(self, place):
        p, f = self.p, self.f
        if place.kind == "ptr":
            return f.load(p.type(place.ty), self.pointer(place))
        ty = place.ty
        if p.is_scalar(ty):
            return self.from_bits(p.arg_word(f, place.offset, place.dyn), ty)
        if p.is_array(ty):
            elem, n = self.cg.arrays[ty.name]
            tys = [elem] * n
        else:
            tys = list(p.fields(ty).values())
        parts, at = [], place.offset
        for t in tys:
            parts.append(self.load(_Place("arg", t, offset=at, dyn=place.dyn)))
            at += p.size(t)
        return f.op("CompositeConstruct", p.type(ty), *parts)

    def from_bits(self, word, ty):
        if ty.name == "u32":
            return word
        if ty.name == "bool":
            return self.f.op("INotEqual", self.p.bool, word, self.m.c_uint(0))
        return self.f.op("Bitcast", self.p.type(ty), word)

    def to_bits(self, value, ty):
        return value if ty.name == "u32" else self.f.op("Bitcast", self.p.uint, value)

    # --- GpuVec ---
    def vec(self, e):
        if not isinstance(e, Ident) or self.binds[e.name][0] != "vec":
            raise NotOnCard("un GpuVec que no es un parámetro")
        return self.binds[e.name][1]

    def vec_at(self, b, index):
        p, f = self.p, self.f
        self.check_range(index, f.load(p.uint, p.lens[b]))
        return f.chain(SC_STORAGE_BUFFER, p.uint, p.vecs[b], self.m.c_uint(0), index)

    def store_vec(self, b, index, value, elem):
        self.f.store(self.vec_at(b, index), self.to_bits(value, elem))

    # --- comprobaciones ---
    def check(self, bad, call, a, b, fast=False):
        """Si `bad`, el error de `call` (C, con A y B: los bits de a y b) y termina la función. `fast`: el
        C tampoco lo revisa con --fast."""
        p, f = self.p, self.f
        zero = self.m.c_uint(0)
        if fast:
            bad = f.op("LogicalAnd", p.bool, p.checked, bad)
        blame = p.blame()
        then, merge = f.if_(bad)
        f.begin(then)
        f.emit("FunctionCall", p.void, self.m.new_id(), blame, self.m.c_uint(p.site(self.stmt, call)),
               zero if a is None else a, zero if b is None else b)
        self.give_up()
        f.begin(merge)
        self.can_fail = True

    def give_up(self):
        if self.has_value:
            self.f.emit("ReturnValue", self.m.c_null(self.p.type(self.ret)))
        else:
            self.f.ret_void()

    def check_range(self, index, n):
        f, p = self.f, self.p
        x = f.op("Bitcast", p.uint, index)
        self.check(f.op("UGreaterThanEqual", p.bool, x, n), "scar_gpul_range((int32_t)A, (int32_t)B)", x, n, fast=True)

    # --- valores ---
    def as_(self, e, ty):
        """El valor de `e` como un `ty`: las mismas conversiones que hace el C al guardarlo."""
        lit = self.literal(e, ty)
        if lit is not None:
            return lit
        return self.convert(self.expr(e), self.infer(e), ty)

    def literal(self, e, ty):
        """Un número escrito, ya como `ty`; None si `e` no lo es."""
        if not isinstance(e, (NumLit, UnaryOp)) or not self.p.is_scalar(ty) or ty.name == "bool":
            return None
        v = _written(e)
        if v is None:
            return None
        if isinstance(v, float) and ty.name != "f32":
            raise NotOnCard("un decimal donde va un entero")
        return self.p.number(v, ty)

    def convert(self, value, have, want):
        if have.name == want.name:
            return value
        f, p = self.f, self.p
        pair = (have.name, want.name)
        if pair in (("i32", "u32"), ("u32", "i32")):
            return f.op("Bitcast", p.type(want), value)
        if pair == ("i32", "f32"):
            return f.op("ConvertSToF", p.float, value)
        if pair == ("u32", "f32"):
            return f.op("ConvertUToF", p.float, value)
        raise NotOnCard(f"un {have!r} como {want!r}")

    def expr(self, e):
        p, f = self.p, self.f
        if isinstance(e, BoolLit):
            return self.m.c_bool(e.value)
        if isinstance(e, NumLit):
            ty = self.infer(e)
            lit = self.literal(e, T_F32 if ty.name == "f32" else ty)
            if lit is None:
                raise NotOnCard(f"un literal {ty!r}")
            return lit
        if isinstance(e, ConstTable):
            return self.load(self.place(e))
        if isinstance(e, Ident):
            bind = self.binds[e.name]
            return bind[1] if bind[0] == "val" else self.load(self.place(e))
        if isinstance(e, FieldAccess):
            return self.load(self.place(e))
        if isinstance(e, IndexExpr):
            obj_ty = self.infer(e.obj)
            if obj_ty.name == GPUVEC_MARK:
                b = self.vec(e.obj)
                at = self.vec_at(b, self.as_(e.index, T_I32))
                return self.from_bits(f.load(p.uint, at), obj_ty.args[0])
            return self.load(self.place(e))
        if isinstance(e, UnaryOp):
            return self.unary(e)
        if isinstance(e, BinOp):
            return self.binary(e)
        if isinstance(e, Call):
            return self.call(e)
        if isinstance(e, MethodCall) and e.method == "len":
            ty = self.infer(e.obj)
            if ty.name == GPUVEC_MARK:
                return f.op("Bitcast", p.int, f.load(p.uint, p.lens[self.vec(e.obj)]))
            if isinstance(e.obj, (Ident, FieldAccess)):
                ty = self.place(e.obj).ty
            return self.m.c_int(self.cg.arrays[ty.name][1])
        if isinstance(e, StructLit):
            ty = self.infer(e)
            fields = p.fields(ty)
            made = {n: self.as_(v, fields[n]) for n, v in e.fields.items()}     # en el orden escrito
            return f.op("CompositeConstruct", p.type(ty), *[made[n] for n in fields])
        if isinstance(e, ArrayLit):
            ty = e.array_type
            if getattr(e, "array_zero", False):
                return self.m.c_null(p.type(ty))
            elem = self.cg.arrays[ty.name][0]
            return f.op("CompositeConstruct", p.type(ty), *[self.as_(x, elem) for x in e.elems])
        raise NotOnCard(type(e).__name__)

    def unary(self, e):
        p, f = self.p, self.f
        ty = self.infer(e)
        lit = self.literal(e, ty)
        if lit is not None:
            return lit
        v = self.expr(e.expr)
        if e.op == "not":
            return f.op("LogicalNot", p.bool, v)
        ty = self.infer(e.expr)
        if ty.name == "f32":
            # solo cambia el signo (un FNegate podría tocar un nan)
            bits = f.op("BitwiseXor", p.uint, f.op("Bitcast", p.uint, v), self.m.c_uint(0x80000000))
            return f.op("Bitcast", p.float, bits)
        if ty.name != "i32":
            raise NotOnCard(f"menos un {ty!r}")
        self.check(f.op("IEqual", p.bool, v, self.m.c_int(-2**31)), "scar_ineg((int32_t)A)",
                   self.to_bits(v, ty), None, fast=True)
        return f.op("ISub", p.int, self.m.c_int(0), v)

    def _simple(self, e):
        """¿Se puede calcular siempre, aunque el `and` no lo necesite? (No puede fallar ni llama.)"""
        if isinstance(e, (NumLit, BoolLit)):
            return True
        if isinstance(e, Ident):
            return True
        if isinstance(e, FieldAccess):
            return self._simple(e.obj)
        if isinstance(e, UnaryOp):
            return self._simple(e.expr) and (e.op == "not" or self.infer(e.expr).name == "f32"
                                             or e.folded_literal is not None)
        if isinstance(e, BinOp):
            if not (self._simple(e.left) and self._simple(e.right)):
                return False
            if e.op in ("and", "or", "==", "!=", "<", ">", "<=", ">=", "&", "|", "^"):
                return True
            return e.op in ("+", "-", "*") and self.infer(e).name == "f32"
        return False

    def binary(self, e):
        p, f, op = self.p, self.f, e.op
        if op in ("and", "or"):
            left = self.expr(e.left)
            if self._simple(e.right):
                return f.op("LogicalAnd" if op == "and" else "LogicalOr", p.bool, left, self.expr(e.right))
            out = f.local(p.bool)
            f.store(out, left)
            then, merge = f.if_(left if op == "and" else f.op("LogicalNot", p.bool, left))
            f.begin(then)
            f.store(out, self.expr(e.right))
            f.branch(merge)
            f.begin(merge)
            return f.load(p.bool, out)
        lt, rt = self.infer(e.left), self.infer(e.right)
        if op in ("==", "!=", "<", ">", "<=", ">="):
            return self.compare(e, lt, rt)
        if op in ("<<", ">>"):
            return self.shift(e, lt, rt)
        ty = self.infer(e)
        a, b = self.as_(e.left, ty), self.as_(e.right, ty)
        if ty.name == "f32":
            if op in ("/", "%"):
                return f.op("FunctionCall", p.float, p.f32_op("div" if op == "/" else "mod"), a, b)
            return f.fop({"+": "FAdd", "-": "FSub", "*": "FMul"}[op], a, b)
        if ty.name not in ("i32", "u32"):
            raise NotOnCard(f"'{op}' de {ty!r}")
        t = p.type(ty)
        if op in ("&", "|", "^"):
            return f.op({"&": "BitwiseAnd", "|": "BitwiseOr", "^": "BitwiseXor"}[op], t, a, b)
        return (self.int_op if ty.name == "i32" else self.uint_op)(op, a, b)

    def compare(self, e, lt, rt):
        p, f, op = self.p, self.f, e.op
        x, y = _written(e.left), _written(e.right)
        if x is not None and y is not None:
            return self.m.c_bool({"==": x == y, "!=": x != y, "<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op])
        names = {lt.name, rt.name}
        if not names <= {"i32", "u32", "f32", "f64", "bool"}:
            raise NotOnCard(f"comparar {lt!r} con {rt!r}")
        ty = T_F32 if names & {"f32", "f64"} else T_BOOL if names == {"bool"} else T_U32 if "u32" in names else T_I32
        a, b = self.as_(e.left, ty), self.as_(e.right, ty)
        if ty is T_F32:
            name = {"==": "FOrdEqual", "!=": "FUnordNotEqual", "<": "FOrdLessThan", ">": "FOrdGreaterThan",
                    "<=": "FOrdLessThanEqual", ">=": "FOrdGreaterThanEqual"}[op]
        elif op in ("==", "!="):
            kind = "Logical" if ty is T_BOOL else "I"
            name = kind + ("Equal" if op == "==" else "NotEqual")
        else:
            name = ("U" if ty is T_U32 else "S") + {"<": "LessThan", ">": "GreaterThan", "<=": "LessThanEqual",
                                                    ">=": "GreaterThanEqual"}[op]
        return f.op(name, p.bool, a, b)

    def shift(self, e, lt, rt):
        p, f = self.p, self.f
        ty = self.infer(e)
        if ty.name not in ("i32", "u32") or rt.name not in ("i32", "u32"):
            raise NotOnCard(f"'{e.op}' de {ty!r}")
        a, n = self.as_(e.left, ty), self.expr(e.right)
        if not (isinstance(e.right, NumLit) and 0 <= e.right.value <= 31):
            bits = self.to_bits(n, rt)
            fn = "scar_" + ("u32" if ty.name == "u32" else "") + ("shl" if e.op == "<<" else "shr")
            how = "(int64_t)(int32_t)B" if rt.name == "i32" else "(int64_t)B"
            self.check(f.op("UGreaterThan", p.bool, bits, self.m.c_uint(31)),
                       f"{fn}({'(int32_t)' if ty.name == 'i32' else ''}A, {how})", self.to_bits(a, ty), bits)
        name = "ShiftLeftLogical" if e.op == "<<" else (
            "ShiftRightArithmetic" if ty.name == "i32" else "ShiftRightLogical")
        return f.op(name, p.type(ty), a, n)

    def int_op(self, op, a, b):
        p, f = self.p, self.f
        zero, lowest = self.m.c_int(0), self.m.c_int(-2**31)
        A, B = self.to_bits(a, T_I32), self.to_bits(b, T_I32)
        if op in ("+", "-"):
            r = f.op("IAdd" if op == "+" else "ISub", p.int, a, b)
            # desborda si el signo del resultado no puede ser: + con los dos lados del otro signo; - con
            # lados de signos distintos y el resultado del signo de b
            one = f.op("BitwiseXor", p.int, a, r)
            two = f.op("BitwiseXor", p.int, b if op == "+" else a, r if op == "+" else b)
            bad = f.op("SLessThan", p.bool, f.op("BitwiseAnd", p.int, one, two), zero)
            self.check(bad, f"scar_i{'add' if op == '+' else 'sub'}((int32_t)A, (int32_t)B)", A, B, fast=True)
            return r
        if op == "*":
            both = f.op("SMulExtended", p.pair(p.int), a, b)
            low = f.op("CompositeExtract", p.int, both, 0)
            high = f.op("CompositeExtract", p.int, both, 1)
            sign = f.op("ShiftRightArithmetic", p.int, low, self.m.c_uint(31))
            self.check(f.op("INotEqual", p.bool, high, sign), "scar_imul((int32_t)A, (int32_t)B)", A, B, fast=True)
            return low
        call = f"scar_i{'div' if op == '/' else 'mod'}((int32_t)A, (int32_t)B)"
        minus = f.op("IEqual", p.bool, b, self.m.c_int(-1))
        bad = f.op("IEqual", p.bool, b, zero)
        if op == "/":
            most = f.op("LogicalAnd", p.bool, minus, f.op("IEqual", p.bool, a, lowest))
            self.check(f.op("LogicalOr", p.bool, bad, most), call, A, B)
            return f.op("SDiv", p.int, a, b)
        self.check(bad, call, A, B)
        # a % -1 es 0 (el mínimo / -1 no entra); el resto lleva el signo de a, como en C
        d = f.op("Select", p.int, minus, self.m.c_int(1), b)
        return f.op("ISub", p.int, a, f.op("IMul", p.int, f.op("SDiv", p.int, a, d), d))

    def uint_op(self, op, a, b):
        p, f = self.p, self.f
        if op in ("+", "-"):
            r = f.op("IAdd" if op == "+" else "ISub", p.uint, a, b)
            bad = f.op("ULessThan", p.bool, *((r, a) if op == "+" else (a, b)))
            self.check(bad, f"scar_u32{'add' if op == '+' else 'sub'}(A, B)", a, b)
            return r
        if op == "*":
            both = f.op("UMulExtended", p.pair(p.uint), a, b)
            high = f.op("CompositeExtract", p.uint, both, 1)
            self.check(f.op("INotEqual", p.bool, high, self.m.c_uint(0)), "scar_u32mul(A, B)", a, b)
            return f.op("CompositeExtract", p.uint, both, 0)
        self.check(f.op("IEqual", p.bool, b, self.m.c_uint(0)), f"scar_u32{'div' if op == '/' else 'mod'}(A, B)", a, b)
        return f.op("UDiv" if op == "/" else "UMod", p.uint, a, b)

    # --- llamadas ---
    def call(self, e):
        name = e.callee.name
        if name in self.p.decls:
            return self.call_fn(e, self.p.decls[name])
        p, f = self.p, self.f
        if name in MATH_F32:
            if self.infer(e).name != "f32" or not hasattr(f32_math, name):
                raise NotOnCard(name)
            return f.op("FunctionCall", p.float, p.f32_op(name), *(self.as_(a, T_F32) for a in e.args))
        if name in ("min", "max"):
            ty = self.infer(e)
            a, b = self.as_(e.args[0], ty), self.as_(e.args[1], ty)
            kind = {"f32": "FOrd", "i32": "S", "u32": "U"}.get(ty.name)
            if kind is None:
                raise NotOnCard(f"{name} de {ty!r}")
            # el primero, salvo que el segundo sea menor (mayor): con un nan, el primero
            cond = f.op(kind + ("LessThan" if name == "min" else "GreaterThan"), p.bool, b, a)
            return f.op("Select", p.type(ty), cond, b, a)
        if name in ("wrapping_add", "wrapping_mul"):
            if e.int_type != "u32":
                raise NotOnCard(f"{name} de {e.int_type}")
            a, b = self.as_(e.args[0], T_U32), self.as_(e.args[1], T_U32)
            return f.op("IAdd" if name == "wrapping_add" else "IMul", p.uint, a, b)
        if len(e.args) != 1:
            raise NotOnCard(name)
        arg = e.args[0]
        ty = self.infer(arg)
        if name == "to_f32":
            return self.as_(arg, T_F32)     # un entero, o un número escrito, se redondea una vez
        if name in ("to_i32", "to_u32") and _written(arg) is not None:
            v = _written(arg)
            want = T_I32 if name == "to_i32" else T_U32
            if isinstance(v, int):
                return p.number(v, want)
            lo, hi = (-2.0**31 - 1, 2.0**31) if want is T_I32 else (-1.0, 2.0**32)
            if not (math.isfinite(v) and lo < v < hi):
                raise NotOnCard(f"{name} de un número que no entra")
            return p.number(int(v), want)
        if name == "abs":
            v = self.expr(arg)
            if ty.name == "f32":
                bits = f.op("BitwiseAnd", p.uint, f.op("Bitcast", p.uint, v), self.m.c_uint(0x7FFFFFFF))
                return f.op("Bitcast", p.float, bits)
            if ty.name == "u32":
                return v
            self.check(f.op("IEqual", p.bool, v, self.m.c_int(-2**31)), "scar_abs_i32((int32_t)A)",
                       self.to_bits(v, ty), None)
            neg = f.op("SLessThan", p.bool, v, self.m.c_int(0))
            return f.op("Select", p.int, neg, f.op("ISub", p.int, self.m.c_int(0), v), v)
        if name == "bits_f32":
            return f.op("Bitcast", p.uint, self.as_(arg, T_F32))
        if name == "f32_from_bits":
            return f.op("Bitcast", p.float, self.as_(arg, T_U32))
        if name in ("to_i32", "to_u32"):
            return self.to_int(name, self.expr(arg), ty)
        raise NotOnCard(name)

    def to_int(self, name, v, ty):
        p, f = self.p, self.f
        signed = name == "to_i32"
        if ty.name == ("i32" if signed else "u32"):
            return v
        A = self.to_bits(v, ty)
        if ty.name in ("i32", "u32"):
            # el otro entero: entra si no tiene el bit de arriba
            bad = f.op("UGreaterThan", p.bool, A, self.m.c_uint(0x7FFFFFFF))
            call = "scar_i32_from_i64((int64_t)A)" if signed else "scar_u32_from_i64((int64_t)(int32_t)A)"
            self.check(bad, call, A, None)
            return f.op("Bitcast", p.type(T_I32 if signed else T_U32), v)
        if ty.name != "f32":
            raise NotOnCard(f"{name} de {ty!r}")
        low = f.op("FOrdGreaterThanEqual", p.bool, v, self.m.c_float(-2.0**31)) if signed else \
            f.op("FOrdGreaterThan", p.bool, v, self.m.c_float(-1.0))
        high = f.op("FOrdLessThan", p.bool, v, self.m.c_float(2.0**31 if signed else 2.0**32))
        bad = f.op("LogicalNot", p.bool, f.op("LogicalAnd", p.bool, low, high))    # un nan, también
        self.check(bad, ("scar_to_i32" if signed else "scar_to_u32") + "((double)scar_gpul_f32(A))", A, None)
        if signed:
            return f.op("ConvertFToS", p.int, v)
        # entre -1 y 0 es 0: ConvertFToU de un negativo no está definido
        neg = f.op("FOrdLessThan", p.bool, v, self.m.c_float(0.0))
        return f.op("ConvertFToU", p.uint, f.op("Select", p.float, neg, self.m.c_float(0.0), v))

    def call_fn(self, e, decl):
        p, f = self.p, self.f
        vecs, args, back, roots = [], [], [], []
        for prm, a in zip(decl.params, e.args):
            ty = prm.type_ann or T_I32
            if ty.name == GPUVEC_MARK:
                vecs.append(self.vec(a))
                continue
            if p.is_scalar(ty):
                args.append(self.as_(a, ty))
                continue
            # por referencia: SPIR-V deja pasar una variable entera, no un pedazo
            place = self.place(a)
            root = a
            while isinstance(root, (FieldAccess, IndexExpr)):
                root = root.obj
            root = root.name if isinstance(root, Ident) else None
            if place.kind == "ptr" and place.storage == SC_FUNCTION and not place.path:
                args.append(place.base)
            else:
                # una copia de ida y, si la función lo cambia, de vuelta
                var = f.local(p.type(ty))
                f.store(var, self.load(place))
                args.append(var)
                if self._changes(decl, prm.name):
                    if place.kind == "arg" or place.storage != SC_FUNCTION:
                        raise NotOnCard("cambiar algo que no es una variable")
                    back.append((place, var))
                if root in roots:
                    raise NotOnCard("dos pedazos de lo mismo en una llamada")
            if root is not None:
                if back and root in roots:
                    raise NotOnCard("dos pedazos de lo mismo en una llamada")
                roots.append(root)
        fn = p.fn(decl, vecs)
        out = f.op("FunctionCall", p.type(decl.return_type) if fn.has_value else p.void, fn.f.id, *args)
        if fn.can_fail:
            then, merge = f.if_(f.load(p.bool, p.failed))
            f.begin(then)
            self.give_up()
            f.begin(merge)
            self.can_fail = True
        for place, var in back:
            self.store(place, f.load(p.type(place.ty), var))
        return out

    def _changes(self, decl, name):
        """¿`decl` cambia su parámetro `name`, o se lo da a otra que lo cambia?"""
        if name in _assigned(decl):
            return True
        stack = [decl.body]
        while stack:
            n = stack.pop()
            if isinstance(n, Call) and isinstance(n.callee, Ident) and n.callee.name in self.p.decls:
                other = self.p.decls[n.callee.name]
                for prm, a in zip(other.params, n.args):
                    while isinstance(a, (FieldAccess, IndexExpr)):
                        a = a.obj
                    if isinstance(a, Ident) and a.name == name and not self.p.is_scalar(prm.type_ann or T_I32) \
                            and (prm.type_ann or T_I32).name != GPUVEC_MARK and self._changes(other, prm.name):
                        return True
            if isinstance(n, (Node, list, tuple, dict)):
                stack.extend(child_nodes(n))
        return False
