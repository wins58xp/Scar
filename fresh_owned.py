"""Análisis COMPARTIDO de ownership interprocedural (lo usan el checker y
el codegen).

La pregunta es qué devuelve una fn/task: un valor fresco que pasa a ser del
caller, algo que ya era de otro, o UNO DE SUS PARÁMETROS (`fn paso(m: Modelo,
x: f64) -> Modelo { m.w = ...; return m }`, `fn pasar(v: Vec<i32>) ->
Vec<i32> { let copia = v; return copia }`). Sin saber lo último, el call site
no tiene forma de distinguir "el resultado es el MISMO objeto que le pasé" de
"es otro objeto que no es mío", y las dos respuestas conservadoras fallan:

  - `m = paso(m, x)`: liberar el `m` viejo antes de reasignar sería un
    use-after-free, porque el valor nuevo ES el `m` viejo.
  - `let w = pasar(v)` con `Vec`: `v` se movió a la llamada; si `w` no se
    registra como dueña, se pierde.

Este módulo resuelve, para cada fn/task cuyo tipo de retorno es "ownable"
(lo decide el llamador), la PROCEDENCIA de su valor de retorno, como un
CONJUNTO de orígenes posibles (`ret_set`):

  - "F" (FRESH): un valor recién reservado que pasa a ser del caller (struct
    literal, vec_new()/map_new(), .join(), un productor de Result).
  - ("P", k): el parámetro k mismo, o un alias puro de él (`let copia = v`,
    `w = v`).
  - None en lugar de un conjunto: desconocido (conservador).

Ejemplos: `paso(m) { m.w = ...; return m }` -> {P0}; una función que
arranca con `let mut m = m0` y lo reasigna con valores frescos dentro de un
loop -> {F, P0} (con 0 vueltas devuelve m0 mismo). En una llamada, cada Pk se
reemplaza por la procedencia del argumento k: así `m = paso(m)` deja a `m`
con la misma procedencia que tenía, y una función que solo hace eso sobre
un `m` fresco sigue devolviendo algo fresco.

`fresh` (el booleano de siempre, `codegen.fresh_owned_fns`) es
`ret_set <= {F}`; `ret_param` es k si `ret_set == {Pk}`.

El recorrido de control de flujo es el mismo de `_flow_fresh_block` (if/else
sobre copias del estado fusionadas con `join`; while/while-let/for a punto
fijo contra el estado de antes del loop, y una pasada final con el invariante
para evaluar los `return` de adentro). Lo que cada lado decide con SUS
criterios va inyectado, igual que en `fresh_result_str.py`:

  - `let_type(stmt, types_env)`: el tipo de un `let` (None si no se puede
    inferir: esa variable no se trackea).
  - `infer(expr, types_env)`: tipo de una expresión (None si falla).
  - `is_fresh_source(expr, ret_ty, types_env)`: True si `expr` es una fuente
    terminal de un valor nuevo (todo lo que no es una llamada a una fn de
    usuario: de eso se encarga este módulo, con memoria y detección de
    ciclos)."""

from i18n import tr
from parser import (is_enum_new, AssignStmt, BinOp, BreakStmt, Call, ExprStmt, ExternFnDecl, FieldAccess, FnDecl, ForStmt, Ident, IfStmt,
    IndexExpr, LendStmt, LetStmt, MethodCall, PrintExpr, ReturnStmt, SliceExpr, SpawnExpr, StructLit,
    EnumPayload,
    ArrayLit,
    UnaryOp, WhileStmt, child_nodes, Node,
)
from types_ import TypeAnn
from types_ import SCALAR_TYPES  # familias de tipos (types_.py)
from types_ import COMP_MARK, RC_MARKS, vec_arg_is_lent

FRESH = "F"
# El `x` de `while let Some(x) = v.pop()` (también .get() y
# .recv()) es un valor fresco propio. Hasta B12 se distinguía "FM" (fresco
# de malloc) de "F" (fresco de la arena) para que el llamador supiera cómo
# liberar el bloque; con el origen en el encabezado de cada bloque ya no hace
# falta: los dos son simplemente frescos.
_FRESH_ATOMS = frozenset([FRESH])


def param(k):
    return ("P", k)


def _option_payload(ty):
    """U si `ty` es Option<U> (el único envoltorio cuyo contenido
    sigue este análisis: `return Some(v)` / `return None`), si no None."""
    if getattr(ty, "name", None) == "Option" and getattr(ty, "args", None):
        return ty.args[0]
    return None


def _is_moved_container(ty):
    """Vec<T>, Map<K,V> u Option de ellos. Una fn es dueña de
    todo valor de estos tipos que puede nombrar, salvo los parámetros que
    recibe prestados (resolve_contenedores_prestados), y esos nunca llegan a un
    return ni a otra variable (si no, no serían prestados). Así que devolver
    cualquiera -- un parámetro,
    un local, un alias de otro (`let mut w = v`) -- entrega la propiedad al
    llamador (también `let mut w = v; if c { w = otra }; return w`)."""
    name = getattr(ty, "name", None)
    if name in ("Vec", "Map"):
        return True
    args = getattr(ty, "args", None)
    return name == "Option" and bool(args) and args[0].name in ("Vec", "Map")


def _alias_atom(name):
    """Punto 3: procedencia "alias de la variable local fresca `nombre`"
    (`let b = identidad(a)` con `a` fresca). Vale como fresco al devolverse
    solo si, hasta el `return`, ni el alias ni su raíz se usaron de una forma
    que pueda moverlos (ver _Analyzer._invalidar_alias)."""
    return ("A", name)


def _is_alias_atom(atom):
    return isinstance(atom, tuple) and atom[0] == "A"


def _moving_mentions(node, names, field_inside=False):
    """True si `node` usa alguno de `nombres` en una posición que podría
    moverlo o crearle otro alias: cualquier uso que no sea leer o escribir
    uno de sus campos (`b.w`, `b.w = ...`)."""
    if isinstance(node, Ident):
        return node.name in names and not field_inside
    if isinstance(node, FieldAccess):
        return _moving_mentions(node.obj, names, True)
    return any(_moving_mentions(h, names) for h in child_nodes(node))


def _tracked(ty, ret_ty):
    """Tipos cuya procedencia se sigue en el cuerpo: el de retorno y, si es
    Option<U>, también U (lo que puede ir adentro de un `Some`)."""
    return ty == ret_ty or (ty is not None and ty == _option_payload(ret_ty))


def _join(a, b):
    """Unión de conjuntos de orígenes; desconocido (None) absorbe."""
    if a is None or b is None:
        return None
    return a | b



def _subst_params(t, binds):
    """`t` con cada parámetro de tipo de `binds` reemplazado (Vec<T> -> Vec<i32>)."""
    if t.name in binds and not t.args:
        return binds[t.name]
    if t.args:
        return TypeAnn(t.name, [_subst_params(a, binds) for a in t.args])
    return t

class FnOwnership:
    """Resultado por fn/task: `fresh` (bool, el de siempre) y `ret_param`
    (índice del parámetro que devuelve siempre, o None)."""

    __slots__ = ("ret_set",)

    def __init__(self, ret_set):
        self.ret_set = ret_set  # frozenset de orígenes, o None (desconocido)

    @property
    def fresh(self):
        return self.ret_set is not None and self.ret_set <= _FRESH_ATOMS

    @property
    def ret_param(self):
        if self.ret_set is not None and len(self.ret_set) == 1:
            (atom,) = self.ret_set
            if isinstance(atom, tuple):
                return atom[1]
        return None

    def may_return_param(self, k):
        return self.ret_set is not None and param(k) in self.ret_set

    def __repr__(self):
        return f"FnOwnership({set(self.ret_set) if self.ret_set is not None else None})"


class _Analyzer:
    def __init__(self, fns, let_type, infer, is_fresh_source, is_struct=None, owned_params=None):
        self.fns = fns  # nombre -> (decl, tipos de params, tipo de retorno)
        self.owned_params = owned_params or {}
        # los parámetros que posee la fn que se está mirando (ver _expr_prov)
        self._owned_names = set()
        # por cada loop abierto, el estado en cada `break` (ver _block)
        self._exits = []
        self.let_type = let_type
        self.infer = infer
        self.is_fresh_source = is_fresh_source
        self.is_struct = is_struct  # ver _opt_fuente
        self.result = {}
        self.visiting = set()

    # ---- resolución con memoria y ciclos ----
    def resolve(self, name):
        if name in self.result:
            return self.result[name]
        if name not in self.fns or name in self.visiting:
            return None
        self.visiting.add(name)
        decl, param_types, ret_ty = self.fns[name]
        prev_owned = self._owned_names
        self._owned_names = {decl.params[i].name for i in self.owned_params.get(name, ())
                             if i < len(decl.params)}
        types_env = {p.name: t for p, t in zip(decl.params, param_types)}
        owned = self.owned_params.get(name, ())
        state = {
            # Un Vec/Map recibido es de la fn (llegó movido): devolverlo
            # entrega la propiedad, igual que un valor fresco. Lo mismo un
            # struct o enum que la fn consume (también si es porque lo devuelve).
            p.name: frozenset([FRESH]) if (_is_moved_container(t) or i in owned) else frozenset([param(i)])
            for i, (p, t) in enumerate(zip(decl.params, param_types))
            if _tracked(t, ret_ty)
        }
        rets = []
        try:
            self._block(decl.body, ret_ty, types_env, state, rets)
        finally:
            self._owned_names = prev_owned
        self.visiting.discard(name)
        ret_set = frozenset()
        for r in rets:
            ret_set = _join(ret_set, r)
        res = FnOwnership(ret_set)
        self.result[name] = res
        return res

    # ---- procedencia de una expresión ----
    def _expr_prov(self, expr, ret_ty, types_env, state, at_return, self_name=None):
        """Conjunto de orígenes de `expr` como valor de tipo `ret_ty` (None si
        no se sabe).

        Un `Ident` propaga sus orígenes, pero si incluye FRESH solo cuando es
        el valor de un `return` o se reasigna sobre sí mismo (`m = paso(m)`):
        `let b = a` con `a` fresca deja DOS nombres para el mismo objeto, y
        el codegen libera `a` al salir -- tratar `b` como fresca habría sido
        el mismo criterio que ya rechazaba `_is_fresh_owned_expr` (un alias
        nunca es fresco)."""
        if self.is_fresh_source(expr, ret_ty, types_env):
            return frozenset([FRESH])
        if isinstance(expr, EnumPayload) and (getattr(expr, "payload_view", False)
                                           or getattr(expr, "payload_copy", False)):
            # lo que liga un brazo de match: una copia propia, o una vista que,
            # si sale de la fn (return), el codegen saca de la casilla del
            # enum (Enums._let_dato_de_enum): en los dos casos, de quien la recibe
            return frozenset([FRESH])
        if isinstance(expr, Call) and isinstance(expr.callee, Ident):
            if getattr(expr.callee, "is_fn_value", False):
                # contrato del tipo fn(...): lo que devuelve una
                # llamada a través de un valor fn es siempre nuevo
                return frozenset([FRESH])
            r = self.resolve(expr.callee.name)
            if r is None or r.ret_set is None:
                return None
            out = frozenset()
            for atom in r.ret_set:
                if atom in _FRESH_ATOMS:
                    out = out | {atom}
                    continue
                k = atom[1]
                if k >= len(expr.args):
                    return None
                sub = self._expr_prov(expr.args[k], ret_ty, types_env, state, at_return, self_name)
                if sub is None:
                    return None
                out = out | sub
            return out
        if isinstance(expr, Ident):
            if state.get(("payload", expr.name)):
                return frozenset([FRESH])
            p = state.get(expr.name)
            if p is None:
                return None
            if at_return and any(_is_alias_atom(a) for a in p):
                # el alias sigue válido (si no, _invalidar_alias lo habría
                # borrado): devolverlo entrega el objeto fresco de su raíz
                p = frozenset(FRESH if _is_alias_atom(a) else a for a in p)
            if _is_moved_container(ret_ty):
                return p  # ver _es_contenedor_movido: todo Vec/Map nombrable es propio
            if expr.name in self._owned_names and p <= _FRESH_ATOMS:
                # un parámetro que la fn posee (lo consume o lo devuelve): `let m = p`
                # le mueve la propiedad a m (el checker mueve p, el codegen le pasa
                # el flag), así que m no es un alias sino la nueva dueña
                return p
            if (p & _FRESH_ATOMS) and not (at_return or expr.name == self_name):
                # `let b = a` con `a` fresca: dos nombres para el mismo objeto.
                # Solo `a` es fresca; `b` queda como su alias (ver _alias_atom).
                if p <= _FRESH_ATOMS:
                    return frozenset([_alias_atom(expr.name)])
                return None
            return p
        if (type(expr).__name__ == "FieldAccess" and isinstance(expr.obj, Ident)
                and ret_ty is not None and ret_ty.name not in ("str", "i32", "f32", "f64", "bool")):
            # No solo en el `return`: `let x = a.campo` también saca
            # el campo de la dueña local (Codegen._try_neutralize_extracted_field),
            # así que `x` queda propia.
            # `return a.campo` con `a` una dueña local fresca: el codegen saca
            # el campo y libera `a` entera (Codegen._take_owned_field), así
            # que lo devuelto es propio de quien llama.
            p = state.get(("local", expr.obj.name))
            if p is None and at_return and expr.obj.name in self._owned_names:
                # `return c.campo` with c a parameter that the fn owns (it keeps
                # it): the codegen takes the field out and frees c whole
                # (_take_owned_field, with the flag of the parameter), so what
                # comes back belongs to the caller, as with a local owner
                # (before, the caller did not free it).
                p = frozenset([FRESH])
            if p is not None and p and p <= _FRESH_ATOMS:
                return frozenset([FRESH])
        if (type(expr).__name__ == "FieldAccess"
                and ret_ty is not None and ret_ty.name not in SCALAR_TYPES):
            # El campo de un temporal fresco
            # (`mk().dato`, `F { .. }.e`) lo saca el codegen del temporal
            # (Codegen._sacar_campo_de_temporal): es propio.
            root = expr
            while type(root).__name__ == "FieldAccess":
                root = root.obj
            if type(root).__name__ in ("StructLit", "EnumNew"):
                return frozenset([FRESH])
            if isinstance(root, Call) and isinstance(root.callee, Ident):
                r = self.resolve(root.callee.name)
                if r is not None and r.ret_set is not None and r.ret_set and r.ret_set <= _FRESH_ATOMS:
                    return frozenset([FRESH])
        return None

    # ---- recorrido ----
    def _invalidate_alias(self, stmt, state):
        """Punto 3: borra la procedencia de todo alias (_alias_atom) cuyo
        nombre o raíz este statement use de una forma que pueda moverlo. Un
        `return` del alias mismo no lo invalida (es justo el caso que se
        quiere reconocer)."""
        if isinstance(stmt, ReturnStmt) and isinstance(stmt.expr, Ident):
            return
        for name, p in list(state.items()):
            if p is None:
                continue
            roots = {a[1] for a in p if _is_alias_atom(a)}
            if roots and _moving_mentions(stmt, roots | {name}):
                state.pop(name, None)

    def _block(self, block, ret_ty, types_env, state, rets):
        for stmt in block.stmts:
            self._invalidate_alias(stmt, state)
            if isinstance(stmt, LetStmt):
                ty = self.let_type(stmt, types_env)
                if ty is None:
                    continue
                types_env[stmt.name] = ty
                # the data of an enum bound by an arm (a view the arm can take
                # out, or a copy of its own): moving that variable hands the data
                # over (the codegen takes it out of its slot), so it is new for
                # whoever gets it, not an alias (Paso 6d.1: `while let Some(x) = o
                # { g = x  o = None }`, which the old `while let` knew)
                if (isinstance(stmt.expr, EnumPayload) and (getattr(stmt.expr, "payload_view", False)
                                                           or getattr(stmt.expr, "payload_copy", False))):
                    state[("payload", stmt.name)] = frozenset([FRESH])
                else:
                    state.pop(("payload", stmt.name), None)
                moved_from = None
                if (isinstance(stmt.expr, Ident) and self.is_struct is not None and self.is_struct(ty)
                        and state.get(stmt.expr.name) and state[stmt.expr.name] <= _FRESH_ATOMS):
                    # `let mut a = vacio` con vacio un struct o enum que es de la fn: el checker
                    # mueve vacio y el codegen le pasa la propiedad a `a` (scar_live_drop de
                    # vacio). Así que `a` es la nueva dueña, no un alias; vacio ya no es nada.
                    # (Antes era un alias: un `a = nuevo(..)` dentro de un if lo borraba y la
                    # fn dejaba de "devolver algo nuevo"; quien llamaba no lo soltaba.)
                    moved_from = stmt.expr.name
                if _tracked(ty, ret_ty):
                    p = (state[moved_from] if moved_from is not None
                         else self._expr_prov(stmt.expr, ty, types_env, state, False))
                    if p is None:
                        state.pop(stmt.name, None)
                    else:
                        state[stmt.name] = p
                else:
                    state.pop(stmt.name, None)
                if moved_from is not None:
                    # movida: ya no aporta nada (vacío, no "no se sabe"). El checker no deja
                    # usarla después; al juntar las ramas de un if vale lo de la otra rama.
                    state[moved_from] = frozenset()
                    state.pop(("local", moved_from), None)
                # dueña local de otro tipo construida acá mismo: un `return
                # nombre.campo` entrega ese campo (ver _expr_prov/FieldAccess)
                if isinstance(stmt.expr, StructLit) or is_enum_new(stmt.expr) or moved_from is not None:
                    state[("local", stmt.name)] = frozenset([FRESH])
                elif self.is_struct is not None and self.is_struct(ty):
                    # También una dueña local que sale de una fn que
                    # siempre devuelve un struct nuevo (`let h = mk()`).
                    pl = self._expr_prov(stmt.expr, ty, types_env, state, False)
                    if pl and pl <= _FRESH_ATOMS:
                        state[("local", stmt.name)] = frozenset([FRESH])
                    else:
                        state.pop(("local", stmt.name), None)
                else:
                    state.pop(("local", stmt.name), None)
            elif isinstance(stmt, AssignStmt):
                if isinstance(stmt.target, Ident):
                    state.pop(("local", stmt.target.name), None)
                if isinstance(stmt.target, Ident) and _tracked(types_env.get(stmt.target.name), ret_ty):
                    nm = stmt.target.name
                    p = self._expr_prov(stmt.expr, types_env[nm], types_env, state, False, self_name=nm)
                    if p is None:
                        state.pop(nm, None)
                    else:
                        state[nm] = p
            elif isinstance(stmt, ReturnStmt):
                if stmt.expr is None:
                    continue
                rets.append(self._expr_prov(stmt.expr, ret_ty, types_env, state, True))
            elif isinstance(stmt, BreakStmt):
                # Con este estado se llega a lo que sigue al loop.
                # (Lo que viene después en este bloque es código muerto; si se
                # sigue recorriendo, solo agrega estados posibles: del lado
                # conservador.)
                if self._exits:
                    self._exits[-1].append(dict(state))
            elif isinstance(stmt, IfStmt):
                then_types, then_state = dict(types_env), dict(state)
                self._block(stmt.then_block, ret_ty, then_types, then_state, rets)
                if stmt.else_block is not None:
                    else_types, else_state = dict(types_env), dict(state)
                    self._block(stmt.else_block, ret_ty, else_types, else_state, rets)
                else:
                    else_types, else_state = dict(types_env), dict(state)
                types_env.update(then_types)
                types_env.update(else_types)
                for nm in set(then_state) | set(else_state):
                    state[nm] = _join(then_state.get(nm), else_state.get(nm))
            elif isinstance(stmt, (WhileStmt, ForStmt)):
                base = dict(state)
                fp = dict(state)
                for _ in range(len(fp) + 4):
                    probe_types, probe_state = dict(types_env), dict(fp)
                    self._exits.append([])
                    try:
                        self._block(stmt.body, ret_ty, probe_types, probe_state, [])
                    finally:
                        self._exits.pop()
                    merged = {nm: _join(base.get(nm), probe_state.get(nm))
                              for nm in set(base) | set(probe_state)}
                    if merged == fp:
                        break
                    fp = merged
                else:
                    # Tope defensivo (no debería alcanzarse): lado conservador.
                    fp = {nm: None for nm in fp}
                final_types, final_state = dict(types_env), dict(fp)
                self._exits.append([])
                try:
                    self._block(stmt.body, ret_ty, final_types, final_state, rets)
                finally:
                    exits = self._exits.pop()
                types_env.update(final_types)
                # A lo que sigue al loop se llega sin vueltas (base),
                # al terminar una vuelta (final_state) o por cada `break`. Antes
                # de `break` solo existían las dos primeras: `if x { r = alias;
                # break } r = fresco` dejaba r "siempre fresca" aunque el loop
                # podía salir con el alias.
                for est in [final_state] + exits:
                    base = {nm: _join(base.get(nm), est.get(nm)) for nm in set(base) | set(est)}
                state.update(base)


def resolve_fn_ownership(fns, let_type, infer, is_fresh_source, is_struct=None, owned_params=None):
    """`fns`: nombre -> (decl, tipos de los parámetros, tipo de retorno), solo
    las fn/task cuyo retorno el llamador considera ownable. Devuelve nombre ->
    FnOwnership para todas ellas. `is_struct(ty)`: si el tipo es un struct de
    usuario (sin él, ese caso queda como antes). `owned_params`: nombre ->
    índices de los parámetros que la fn recibe como dueña (resolve_consumed_params):
    devolver uno entrega la propiedad, como un valor fresco."""
    a = _Analyzer(fns, let_type, infer, is_fresh_source, is_struct, owned_params)
    for name in fns:
        a.resolve(name)
    return a.result


# ---------------------------------------------------------------------------
# Parámetros consumidos (etapa C)
# ---------------------------------------------------------------------------
#
# Un struct de usuario se recibe PRESTADO en una fn normal (16_structs.scar
# depende de eso): el llamador lo sigue teniendo y lo libera al salir. Pero
# nada impedía que la fn lo CONSUMIERA -- meterlo en un Vec/Map, embeberlo en
# otro struct, envolverlo en Some/Ok/Err o pasarlo a un spawn --, y entonces
# el mismo objeto quedaba con dos dueños: el llamador y el contenedor
# (use-after-free/double-free en el nativo; en el intérprete no se nota
# porque todo es alias). Y si la fn lo consumía solo en ALGUNAS ramas y el
# llamador le pasaba un temporal (`f(c, crear(i))`), en las otras ramas nadie
# lo liberaba.
#
# Esta tabla dice, para cada fn, qué parámetros struct consume en algún
# camino. La consultan los DOS lados, así que no pueden desacordar:
#   - type_checker.py: en el llamador, el argumento queda MOVIDO (igual que
#     ya pasaba con Vec<T>/Map<K,V>): usarlo después es error de compilación.
#   - el codegen: el callee es dueño del parámetro desde la entrada (lo
#     libera en los caminos donde no lo consumió); el llamador deja de serlo.
#
# `chan.send()` NO cuenta: el canal copia el struct (deepcopy_into), el
# emisor sigue siendo dueño de su valor (ver codegen._gen_chan_method).

# send() también consume (mueve el struct al canal).
_CONSUMING_METHODS_LAST_ARG = {"push": 0, "set": -1, "insert": -1, "send": 0, "replace": -1}


class _ConsumeFinder:
    def __init__(self, fns, is_struct_type, struct_fields=None, borrowed=None):
        self.fns = fns  # nombre -> (decl, tipos de params)
        # nombre -> índices de los parámetros Vec/Map que la fn recibe
        # prestados (resolve_contenedores_prestados): pasarle `p.lista` en uno
        # de esos no se lleva nada de p.
        self.borrowed_map = borrowed or {}
        self.is_struct_type = is_struct_type
        # nombre de struct -> {campo: TypeAnn}. Con esto, mover un campo
        # no-Copy de un parámetro ('let s = p.serie', push(p.serie), return
        # p.serie...) cuenta como consumir p: la fn se queda con una parte
        # de p, así que el llamador ya no puede liberarlo entero. Sin la
        # tabla (None) no se detecta (comportamiento anterior).
        self.struct_fields = struct_fields
        self.param_types = {}
        self.result = {name: frozenset() for name in fns}
        # Por qué la fn se queda con cada parámetro (el primer
        # motivo que se encontró, con su línea), para el mensaje de error del
        # llamador. nombre -> {índice: texto}.
        self.reasons = {name: {} for name in fns}
        self._current = None
        self._names = {}
        # El campo al que se le asigna el resultado de la sentencia que se está mirando
        # (`p.v = f(p.v)` saca p.v y lo vuelve a poner: no se lleva nada)
        self._restores = None

    def run(self):
        changed = True
        while changed:
            changed = False
            for name, (decl, param_types) in self.fns.items():
                idx = {p.name: i for i, (p, t) in enumerate(zip(decl.params, param_types))
                       if self.is_struct_type(t)}
                if not idx:
                    continue
                found = set()
                self.param_types = {i: t for i, t in enumerate(param_types)}
                self._vars_fn = _fn_variables(decl, self.fns)
                self._current = name
                self._names = {i: p.name for p, i in ((p, i) for i, p in enumerate(decl.params))}
                self._block(decl.body, dict(idx), found)
                fs = frozenset(found)
                if fs != self.result[name]:
                    self.result[name] = fs
                    changed = True
        return self.result

    def _consume(self, found, k, node, what):
        """`k` se consume en algún camino (`que`: cómo, para el mensaje)."""
        found.add(k)
        line = getattr(node, "line", None)
        where = tr(f" (line {line})",
            f" (línea {line})") if line else ""
        self.reasons[self._current].setdefault(k, f"{what}{where}")

    def _param_of(self, expr, alias):
        if isinstance(expr, Ident):
            return alias.get(expr.name)
        return None

    # El dato compuesto que liga un brazo de match sobre un parámetro enum
    # (`match p { Pt(q) => ... }`, paso 2b de la 2.7) es una vista de adentro
    # de p: llevárselo (guardarlo, devolverlo, pasarlo a quien se lo queda) se
    # lleva una parte de p, como `let s = p.campo`. Va en `alias` con la clave
    # ("payload", nombre) -> (índice de p, tipo del dato), así sigue los scopes.
    @staticmethod
    def _payload_of(expr, alias):
        if isinstance(expr, Ident):
            return alias.get(("payload", expr.name))
        return None

    def _root_param(self, e, alias):
        """(índice, tipo) de la raíz Ident `e`: un parámetro (o un alias de él)
        o un dato ligado de uno. None si no es ninguno."""
        k = self._param_of(e, alias)
        if k is not None:
            return k, self.param_types.get(k)
        return self._payload_of(e, alias)

    def _param_view(self, expr, alias):
        """Si `expr` es `EnumDato(p, ...)` (o de un campo de p) que el brazo se
        puede llevar, (índice de p, tipo del dato); si no, None."""
        if not (isinstance(expr, EnumPayload) and getattr(expr, "payload_view", False)):
            return None
        e = expr.value_ref
        while isinstance(e, FieldAccess):
            e = e.obj
        r = self._root_param(e, alias)
        if r is None:
            return None
        pty = getattr(expr, "payload_type", None)
        params = getattr(expr, "enum_params", None)
        if pty is not None and params and e is expr.value_ref and r[1] is not None \
                and r[1].name == expr.enum and len(r[1].args) == len(params):
            # un enum genérico (pieza 3): el dato con los T del parámetro
            # (`a: Arbol<i32>`, `Hoja(x)`: x es un i32, una copia, no una vista)
            pty = _subst_params(pty, dict(zip(params, r[1].args)))
            if pty.is_copy() or pty.name == "str":
                return None
        return r[0], pty

    def _param_field_moved(self, expr, alias):
        """si `expr` es `p.c1.c2...` con `p` alias de un parámetro y el
        campo final no es Copy, devuelve el índice de p (moverlo consume p)."""
        if self.struct_fields is None or not isinstance(expr, FieldAccess):
            return None
        fields = []
        e = expr
        while isinstance(e, FieldAccess):
            fields.append(e.field)
            e = e.obj
        r = self._root_param(e, alias)
        if r is None:
            return None
        k, ty = r
        for c in reversed(fields):
            if ty is None:
                return None
            ty = self.struct_fields.get(ty.name, {}).get(c)
        if ty is None or ty.is_copy():
            return None
        if ty.name in RC_MARKS:
            # un Shared/GpuVec no se mueve nunca (como en _move_if_needed): pasar
            # `p.tt` a una task o a una fn la comparte, y p sigue siendo de quien
            # la prestó
            return None
        return k

    def _param_container_field(self, expr, alias, only_option=False):
        """Como _param_field_moved, pero solo si el campo es un Vec/Map (u
        Option de ellos; con solo_option, solo un Option de ellos): el índice del
        parámetro, o None."""
        if self.struct_fields is None or not isinstance(expr, FieldAccess):
            return None
        fields = []
        e = expr
        while isinstance(e, FieldAccess):
            fields.append(e.field)
            e = e.obj
        k = self._param_of(e, alias)
        if k is None:
            return None
        ty = self.param_types.get(k)
        for c in reversed(fields):
            if ty is None:
                return None
            ty = self.struct_fields.get(ty.name, {}).get(c)
        if ty is None or not _is_moved_container(ty):
            return None
        if only_option and ty.name != "Option":
            return None
        return k

    def _consumed_of(self, expr, alias):
        k = self._param_of(expr, alias)
        if k is None:
            d = self._payload_of(expr, alias)
            k = d[0] if d is not None else None
        if k is None:
            k = self._param_field_moved(expr, alias)
        return k

    def _block(self, block, alias, found):
        for stmt in block.stmts:
            self._stmt(stmt, alias, found)

    def _stmt(self, stmt, alias, found):
        if isinstance(stmt, LetStmt):
            self._expr(stmt.expr, alias, found)
            kc = self._param_field_moved(stmt.expr, alias)
            if kc is not None:
                # `let s = p.campo` mueve una parte de p
                self._consume(found, kc, stmt, tr(f"takes a field of '{self._names.get(kc)}' with `let {stmt.name} = {_field_text(stmt.expr)}`",
                    f"`let {stmt.name} = {_field_text(stmt.expr)}` se lleva un campo de '{self._names.get(kc)}'"))
            d = self._payload_of(stmt.expr, alias)
            if d is not None:
                # `let r = q` con q un dato ligado de p: r se lleva ese dato
                self._consume(found, d[0], stmt, tr(f"takes data of '{self._names.get(d[0])}' with `let {stmt.name} = {stmt.expr.name}`",
                    f"`let {stmt.name} = {stmt.expr.name}` se lleva un dato de '{self._names.get(d[0])}'"))
            alias.pop(("payload", stmt.name), None)
            view = self._param_view(stmt.expr, alias)
            if view is not None:
                alias[("payload", stmt.name)] = view
            k = self._param_of(stmt.expr, alias)
            if k is not None:
                alias[stmt.name] = k  # `let x = p`: x es p
            else:
                alias.pop(stmt.name, None)
        elif isinstance(stmt, AssignStmt):
            self._restores = _field_text(stmt.target) if isinstance(stmt.target, FieldAccess) else None
            self._expr(stmt.expr, alias, found)
            self._restores = None
            kc = self._param_field_moved(stmt.expr, alias)
            if kc is not None:
                self._consume(found, kc, stmt, tr(f"assigns {_field_text(stmt.expr)} elsewhere: it takes a field of '{self._names.get(kc)}'",
                    f"asigna {_field_text(stmt.expr)} a otro lado: se lleva un campo de '{self._names.get(kc)}'"))
            d = self._payload_of(stmt.expr, alias)
            if d is not None:
                self._consume(found, d[0], stmt, tr(f"assigns '{stmt.expr.name}', data of '{self._names.get(d[0])}', elsewhere",
                    f"asigna '{stmt.expr.name}', un dato de '{self._names.get(d[0])}', a otro lado"))
            k = self._param_of(stmt.expr, alias)
            if isinstance(stmt.target, Ident):
                # Sobre-aproximación a propósito: si `x` alguna vez fue p,
                # sigue contando como p (consumir `x` después consume p en
                # algún camino).
                if k is not None:
                    alias[stmt.target.name] = k
            elif k is not None:
                # `obj.campo = p`: p queda embebido en obj
                self._consume(found, k, stmt, tr(f"stores '{self._names.get(k)}' in the field of another struct",
                    f"guarda '{self._names.get(k)}' en el campo de otro struct"))
            else:
                self._expr(stmt.target, alias, found)
        elif isinstance(stmt, IfStmt):
            self._expr(stmt.cond, alias, found)
            self._block(stmt.then_block, dict(alias), found)
            if stmt.else_block is not None:
                self._block(stmt.else_block, dict(alias), found)
        elif isinstance(stmt, (WhileStmt, ForStmt)):
            for attr in ("cond", "expr", "start", "end"):
                if hasattr(stmt, attr):
                    self._expr(getattr(stmt, attr), alias, found)
            body_alias = dict(alias)
            self._block(stmt.body, body_alias, found)
        elif isinstance(stmt, ReturnStmt):
            k = self._param_of(stmt.expr, alias)
            if k is not None:
                # `return p`: devolver el parámetro es quedárselo y entregarlo. La
                # fn es su dueña y lo suelta en los caminos que devuelven otra cosa;
                # quien llama recibe siempre un valor propio. Así nadie tiene que
                # preguntar al correr si el resultado es el mismo objeto que el
                # argumento (la identidad era la del puntero): por valor,
                # dos valores no tienen identidad.
                self._consume(found, k, stmt, tr(f"returns '{self._names.get(k)}'",
                    f"devuelve '{self._names.get(k)}'"))
            kc = self._param_field_moved(stmt.expr, alias)
            if kc is not None:
                # `return p.campo` saca una parte de p
                self._consume(found, kc, stmt, tr(f"returns {_field_text(stmt.expr)}, a field of '{self._names.get(kc)}'",
                    f"devuelve {_field_text(stmt.expr)}, un campo de '{self._names.get(kc)}'"))
            d = self._payload_of(stmt.expr, alias)
            if d is not None:
                self._consume(found, d[0], stmt, tr(f"returns '{stmt.expr.name}', data of '{self._names.get(d[0])}'",
                    f"devuelve '{stmt.expr.name}', un dato de '{self._names.get(d[0])}'"))
            self._expr(stmt.expr, alias, found)
        else:
            for v in vars(stmt).values():
                self._expr(v, alias, found)

    def _expr(self, expr, alias, found):
        if expr is None or isinstance(expr, (str, int, float, bool)):
            return
        if isinstance(expr, (list, tuple, dict)):
            for e in child_nodes(expr):  # también los campos de un struct literal
                self._expr(e, alias, found)
            return
        if isinstance(expr, MethodCall):
            pos = _CONSUMING_METHODS_LAST_ARG.get(expr.method)
            if pos is not None and expr.args:
                k = self._consumed_of(expr.args[pos], alias)
                if k is not None:
                    self._consume(found, k, expr, tr(f"stores '{self._names.get(k)}' with .{expr.method}()",
                        f"guarda '{self._names.get(k)}' con .{expr.method}()"))
        elif isinstance(expr, StructLit):
            for v in expr.fields.values():
                k = self._consumed_of(v, alias)
                if k is not None:
                    self._consume(found, k, expr, tr(f"puts '{self._names.get(k)}' inside a new {expr.name}",
                        f"pone '{self._names.get(k)}' adentro de un {expr.name} nuevo"))
        elif is_enum_new(expr):
            for v in expr.args:
                k = self._consumed_of(v, alias)
                if k is not None:
                    # el mismo texto para toda variante (Some(...) o Rect(...)): envolver
                    self._consume(found, k, expr, tr(f"wraps '{self._names.get(k)}' in {expr.variant}(...)",
                        f"envuelve '{self._names.get(k)}' en {expr.variant}(...)"))
        elif isinstance(expr, ArrayLit):
            # [a, b]: cada elemento se empuja al Vec nuevo (como .push)
            for v in expr.elems:
                k = self._consumed_of(v, alias)
                if k is not None:
                    self._consume(found, k, expr, tr(f"puts '{self._names.get(k)}' inside an array [..]",
                        f"pone '{self._names.get(k)}' adentro de un arreglo [..]"))
        elif isinstance(expr, SpawnExpr):
            call = expr.call
            for j, a in enumerate(getattr(call, "args", ())):
                if j in expr.lent:
                    continue   # prestado a la tarea (lend.py)
                k = self._consumed_of(a, alias)
                if k is not None:
                    self._consume(found, k, expr, tr(f"passes '{self._names.get(k)}' to a task",
                        f"le pasa '{self._names.get(k)}' a una task"))
        elif isinstance(expr, Call) and isinstance(expr.callee, Ident):
            consumed = self.result.get(expr.callee.name, frozenset())
            target = self.fns.get(expr.callee.name)
            kinds = target[1] if target is not None else ()
            for j, a in enumerate(expr.args):
                if j in consumed:
                    k = self._consumed_of(a, alias)
                    if k is not None:
                        self._consume(found, k, expr, tr(f"passes '{self._names.get(k)}' to {expr.callee.name}(), which keeps it",
                            f"le pasa '{self._names.get(k)}' a {expr.callee.name}(), que se queda con él"))
                elif (target is None and expr.callee.name in getattr(self, "_vars_fn", ())
                        and self._param_container_field(a, alias, only_option=True) is not None):
                    # una llamada a través de un valor fn (`g(p.lista)`) presta un
                    # Vec/Map, pero se queda con un Option de ellos,
                    # como cualquier fn: si es un campo de un parámetro, consume ese
                    # parámetro (el gemelo del caso de abajo).
                    kc = self._param_container_field(a, alias, only_option=True)
                    self._consume(found, kc, expr, tr(f"passes {_field_text(a)}, a field of '{self._names.get(kc)}', "
                                                   f"to {expr.callee.name}() (a function stored in a variable), "
                                                   f"which keeps it",
                        f"le pasa {_field_text(a)}, un campo de '{self._names.get(kc)}', "
                                                   f"a {expr.callee.name}() (una función guardada en una variable), "
                                                   f"que se queda con él"))
                elif (j < len(kinds) and _is_moved_container(kinds[j])
                        and j not in self.borrowed_map.get(expr.callee.name, ())):
                    # Un Vec/Map (u Option de ellos) que se pasa a una fn normal es de
                    # esa fn (lo libera al terminar). Si el argumento es un campo de un
                    # parámetro, `f(p.lista)`, la fn se lleva una parte de p: igual que
                    # `let s = p.lista`, consume p. Antes no se veía, y quien había prestado p
                    # lo seguía usando y lo liberaba entero: uso después de liberar y double
                    # free en el nativo (el intérprete no lo notaba).
                    kc = self._param_field_moved(a, alias)
                    # `p.v = f(p.v)`: el campo vuelve a su lugar en la misma sentencia (lib/imagen)
                    if kc is not None and _field_text(a) != self._restores:
                        self._consume(found, kc, expr, tr(f"passes {_field_text(a)}, a field of '{self._names.get(kc)}', to {expr.callee.name}(), which keeps it",
                            f"le pasa {_field_text(a)}, un campo de '{self._names.get(kc)}', a {expr.callee.name}(), que se queda con él"))
        for v in child_nodes(expr):
            self._expr(v, alias, found)


def _fn_variables(decl, fns):
    """los nombres que en `decl` guardan una función (un valor fn):
    los parámetros de tipo `fn(...)` y los `let` anotados así o que reciben el
    nombre de una fn (`let g = doble`) u otra de estas variables. Una llamada
    `g(...)` con uno de estos nombres es una llamada a través de un valor fn.
    Sobre-aproxima (no mira el alcance de cada let): en el peor caso, una
    llamada cuenta como por valor fn y mueve un campo Vec/Map de más."""
    names = {p.name for p in decl.params
               if p.type_ann is not None and p.type_ann.name == "__Fn"}

    seen = set()

    def visit_node(n):
        if id(n) in seen or not isinstance(n, Node):
            return
        seen.add(id(n))
        if isinstance(n, LetStmt):
            ann = getattr(n, "declared_type", None)
            if ((ann is not None and ann.name == "__Fn")
                    or (isinstance(n.expr, Ident) and (n.expr.name in fns or n.expr.name in names))):
                names.add(n.name)
        for v in vars(n).values():
            if isinstance(v, list):
                for x in v:
                    visit_node(x)
            else:
                visit_node(v)

    visit_node(decl.body)
    return names


def is_struct_compound(t, structs):
    """Option<Struct> o Result<Struct>: un Result tiene la forma de un Option,
    así que la fn puede quedarse con su contenido de la misma manera
    (`match r { Ok(p) => v.push(p) ... }`). El checker y el codegen usan esta
    misma regla para saber qué parámetros se consumen: no pueden desacordar."""
    return t.name in ("Option", "Result") and bool(t.args) and t.args[0].name in structs


def resolve_consumed_option_params(fns, is_option_struct_type):
    """Como resolve_consumed_params, pero para parámetros
    Option<Struct>: qué parámetros pueden terminar con su CONTENIDO guardado
    en otro lado (empujado, embebido, devuelto...) a través del `x` que liga
    un brazo de un match sobre p (`Some(x) => ...`; un while let es un match). El codegen lo usa para decidir si puede liberar
    una copia temporal (`f(v.get(0))`) después de la llamada: si la fn la
    consume, no la libera (leak acotado, nunca un double-free). No cambia la
    semántica de mover de la etapa C, que sigue siendo solo para structs."""
    # Las mismas reglas que resolve_consumed_params: el `x` que liga un brazo
    # sobre p es un dato de p (_param_view), y devolverlo, guardarlo o pasarlo a
    # quien se lo queda consume p. Antes había un modo aparte que solo veía el
    # `x` de un WhileLetStmt, y desde que el match y el while let son el match
    # del enum no veía nada.
    return _ConsumeFinder(fns, is_option_struct_type).run()


def resolve_consumed_params(fns, is_struct_type, struct_fields=None, reasons=None, borrowed=None):
    """`fns`: nombre -> (decl, tipos de los parámetros) de las fn normales
    (no task, no genéricas). Devuelve nombre -> frozenset de índices de los
    parámetros struct que la fn consume en algún camino. Si se pasa
    `motivos` (un dict), se llena con nombre -> {índice: por qué} (
    para el mensaje de error del llamador)."""
    f = _ConsumeFinder(fns, is_struct_type, struct_fields=struct_fields, borrowed=borrowed)
    r = f.run()
    if reasons is not None:
        reasons.update(f.reasons)
    return r


def _field_text(expr):
    """`p.mundo.n` como texto (para un mensaje)."""
    parts = []
    while isinstance(expr, FieldAccess):
        parts.append(expr.field)
        expr = expr.obj
    root = getattr(expr, "name", "?")
    return ".".join([root] + list(reversed(parts)))


# ---------------------------------------------------------------------------
# Vec y Map prestados
# ---------------------------------------------------------------------------
#
# Una fn normal recibe un Vec o un Map PRESTADO, como un struct: quien llama
# lo sigue teniendo después (y ve lo que la fn le cambió). Antes se movía
# siempre, y pasar una lista a `norma(v)` obligaba a devolverla o a clonarla.
#
# La fn se queda con el parámetro (lo recibe movido, como antes) si en algún
# camino hace con él algo que no sea prestarlo: devolverlo, guardarlo en una
# variable, en un campo o en otro contenedor, envolverlo, mandarlo a una task,
# pasarlo a una fn que se queda con él, asignarle otro valor o declarar otra
# variable con el mismo nombre. La regla es una lista blanca a propósito: lo
# que no está en ella cuenta como quedarse. Así, si alguna vez el análisis se
# equivoca, se equivoca hacia lo de antes (mover), nunca hacia liberar algo
# ajeno.
#
# Lo que cuenta como prestar: usarlo para llamar un método (`v.push(x)`,
# `m.get(k)`), indexarlo (`v[i]`) o tomarle un pedazo (`v[a..b]`), pasarlo a una builtin o a print, al otro
# lado de `a.dot(v)` o de `a.accumulate(v, k)`, a un parámetro prestado de otra fn, a una extern fn
# sin `own`, o leerlo en una operación.
#
# Las task, las fn genéricas y las export fn siguen recibiendo sus Vec/Map
# movidos. Un valor fn presta, y por eso una fn que se queda con un Vec/Map que
# recibe no se puede usar como valor (type_checker._chequear_contrato_fn_valor).

_MOVING_BUILTINS = frozenset(["inject_chan"])


def _is_vec_or_map(ty):
    return getattr(ty, "name", None) in ("Vec", "Map")


class _BorrowFinder:
    def __init__(self, items, builtins):
        self.builtins = frozenset(builtins) - _MOVING_BUILTINS
        self.fns = {it.name: it for it in items
                    if isinstance(it, FnDecl) and not it.is_task and not it.type_params}
        # quien recibe todo movido: las task y las fn genéricas
        self.moves_all = {it.name for it in items
                            if isinstance(it, FnDecl) and (it.is_task or it.type_params)}
        self.extern_own = {it.name: {i for i, p in enumerate(it.params) if p.consumes}
                           for it in items if isinstance(it, ExternFnDecl)}
        self.consumed_set = {}
        self.reasons = {name: {} for name in self.fns}
        self.candidates = {}
        for name, decl in self.fns.items():
            idx = {p.name: i for i, p in enumerate(decl.params) if _is_vec_or_map(p.type_ann)}
            self.candidates[name] = idx
            self.consumed_set[name] = set()
            if idx and getattr(decl, "exported", False):
                # el envoltorio de C de una export fn arma el Vec y se lo entrega
                for p, i in idx.items():
                    self._keep(name, i, None, tr("it is an export fn", "es una export fn"))

    def _keep(self, fn, k, node, what):
        if k in self.consumed_set[fn]:
            return False
        self.consumed_set[fn].add(k)
        line = getattr(node, "line", None)
        where = tr(f" (line {line})",
            f" (línea {line})") if line else ""
        self.reasons[fn].setdefault(k, f"{what}{where}")
        return True

    def lends(self, callee, j):
        """True si la fn `callee` recibe prestado su parámetro j (hoy)."""
        decl = self.fns.get(callee)
        return (decl is not None and j < len(decl.params)
                and j in self.candidates.get(callee, {}).values() and j not in self.consumed_set[callee])

    def run(self):
        change = True
        while change:
            change = False
            for name, decl in self.fns.items():
                idx = {p: i for p, i in self.candidates[name].items() if i not in self.consumed_set[name]}
                if not idx:
                    continue
                self._current = name
                self._idx = idx
                self._vars_fn = _fn_variables(decl, self.fns)
                self._changed = False
                self._visit(decl.body, False, None)
                change = change or self._changed
        return {name: frozenset(i for i in idx.values() if i not in self.consumed_set[name])
                for name, idx in self.candidates.items()}

    def _mark(self, k, node, what):
        if self._keep(self._current, k, node, what):
            self._changed = True

    def _call_args(self, expr):
        """Para cada argumento de `expr` (un Call), si ese lugar presta."""
        callee = expr.callee.name
        out = []
        for j, _ in enumerate(expr.args):
            if callee in self._vars_fn:
                # un valor fn presta sus Vec/Map, como una llamada directa a una fn
                # que presta (el checker exige que la fn usada como valor preste)
                out.append(True)
            elif callee in self.moves_all or callee in _MOVING_BUILTINS:
                out.append(False)
            elif callee in self.fns:
                out.append(self.lends(callee, j))
            elif callee in self.extern_own:
                out.append(j not in self.extern_own[callee])
            else:
                # una builtin nunca se queda con un Vec/Map; cualquier otra cosa
                # (la instancia de una fn genérica, que el codegen renombra) sí
                out.append(callee in self.builtins)
        return out

    def _visit(self, node, lends, parent):
        if isinstance(node, Ident):
            k = self._idx.get(node.name)
            if k is not None and not lends:
                self._mark(k, parent if parent is not None else node, self._reason(node.name, parent))
            return
        if node is None or isinstance(node, (str, int, float, bool)):
            return
        if isinstance(node, (list, tuple, dict)):
            for h in child_nodes(node):
                self._visit(h, False, parent)
            return
        if isinstance(node, (LetStmt, ForStmt)):
            name = node.name if isinstance(node, LetStmt) else node.var
            k = self._idx.get(name) if isinstance(name, str) else None
            if k is not None:
                self._mark(k, node, tr(f"declares another variable '{name}' with the same name",
                    f"declara otra variable '{name}' con el mismo nombre"))
        if isinstance(node, AssignStmt) and isinstance(node.target, Ident):
            k = self._idx.get(node.target.name)
            if k is not None:
                self._mark(k, node, tr(f"gives '{node.target.name}' another value",
                    f"le asigna otro valor a '{node.target.name}'"))
            self._visit(node.expr, False, node)
            return
        if isinstance(node, MethodCall):
            self._visit(node.obj, True, node)
            for j, a in enumerate(node.args):
                # el otro Vec de dot y accumulate, el que sube a la tarjeta o va a un archivo
                self._visit(a, vec_arg_is_lent(node.method, j), node)
            return
        if isinstance(node, (IndexExpr, SliceExpr)):
            # indexar o tomar un pedazo (v[a..b]) solo lee
            for k, v in vars(node).items():
                if k == "obj":
                    self._visit(v, True, node)
                elif k not in ("line", "col"):
                    self._visit(v, False, node)
            return
        if isinstance(node, SpawnExpr):
            for j, a in enumerate(getattr(node.call, "args", ())):
                self._visit(a, j in node.lent, node)  # una task se queda con todo lo que recibe, salvo lo prestado
            return
        if isinstance(node, Call):
            if isinstance(node.callee, Ident):
                for a, ok in zip(node.args, self._call_args(node)):
                    self._visit(a, ok, node)
                return
            self._visit(node.callee, False, node)
            for a in node.args:
                self._visit(a, False, node)
            return
        if isinstance(node, (PrintExpr, BinOp, UnaryOp, ExprStmt)):
            for h in node.args if isinstance(node, PrintExpr) else child_nodes(node):
                self._visit(h, True, node)
            return
        if isinstance(node, (IfStmt, WhileStmt)):
            self._visit(node.cond, True, node)
            for k, v in vars(node).items():
                if k not in ("cond", "line", "col", "lent_vars", "mut_places", "serial"):
                    self._visit(v, False, node)
            return
        if not isinstance(node, Node):
            return
        for h in child_nodes(node):
            self._visit(h, False, node)

    def _reason(self, name, parent):
        if isinstance(parent, ReturnStmt):
            return tr(f"returns '{name}'", f"devuelve '{name}'")
        if isinstance(parent, LetStmt):
            return tr(f"stores it in the variable '{parent.name}'",
                f"lo guarda en la variable '{parent.name}'")
        if isinstance(parent, AssignStmt):
            return tr("stores it somewhere else with an assignment", "lo guarda en otro lado con una asignación")
        if isinstance(parent, MethodCall):
            return tr(f"passes it to .{parent.method}(), which keeps it",
                f"se lo pasa a .{parent.method}(), que se queda con él")
        if isinstance(parent, Call) and isinstance(parent.callee, Ident):
            n = parent.callee.name
            if n in self._vars_fn:
                return tr(f"passes it to {n}() (a function stored in a variable), which keeps it",
                    f"se lo pasa a {n}() (una función guardada en una variable), que se queda con él")
            return tr(f"passes it to {n}(), which keeps it",
                f"se lo pasa a {n}(), que se queda con él")
        if isinstance(parent, StructLit):
            return tr(f"puts it inside a new {parent.name}", f"lo pone adentro de un {parent.name} nuevo")
        if is_enum_new(parent):
            return tr(f"wraps it in {parent.variant}(...)", f"lo envuelve en {parent.variant}(...)")
        if isinstance(parent, SpawnExpr):
            return tr("passes it to a task with spawn", "se lo pasa a una task con spawn")
        if isinstance(parent, ArrayLit):
            return tr("puts it inside an array [..]",
                "lo pone adentro de un arreglo [..]")
        return tr(f"uses '{name}' in a way that takes it",
            f"usa '{name}' de una forma que se lo lleva")


# ---------------------------------------------------------------------------
# Parámetros Vec que nunca cambian de largo (pedazos como argumento)
# ---------------------------------------------------------------------------
#
# A un parámetro Vec prestado se le puede pasar un pedazo `v[a..b]` (una vista
# del buffer de v, sin copiar) solo si la fn nunca lo agranda ni lo achica: un
# push en una vista haría realloc de un puntero que no es del comienzo del
# buffer. La fn puede leerlo y escribir sus elementos: len, get, set, replace,
# suma, punto, acumular, llenar, v[i], v[a..b], imprimirlo, compararlo, y pasarlo a otro
# parámetro que tampoco cambia de largo. Cualquier otra cosa (push, pop, una
# builtin, una fn que lo agranda) lo saca de la lista. Lista blanca, como la de
# los préstamos: un error del análisis rechaza un programa, nunca deja pasar uno
# que libere o agrande una vista.

_FIXED_METHODS_SET = frozenset(["len", "get", "set", "replace", "sum", "dot", "accumulate", "fill",
                            "copy_from", "dot_crelu", "accumulate_from", "dot_crelu2", "prefetch",
                            "accumulate_product"])


class _FixedFinder:
    def __init__(self, items, borrowed):
        self.fns = {it.name: it for it in items
                    if isinstance(it, FnDecl) and not it.is_task and not it.type_params}
        self.fixed_vecs = {}
        self.reasons = {name: {} for name in self.fns}
        for name, decl in self.fns.items():
            self.fixed_vecs[name] = {i for i in borrowed.get(name, ())
                                if getattr(decl.params[i].type_ann, "name", None) == "Vec"}
        # las task que reciben un pedazo para escribir (lend.py): la misma pregunta, por ese parámetro
        self.tasks = frozenset(it.name for it in items if isinstance(it, FnDecl) and it.is_task and it.mut_params)
        for it in items:
            if isinstance(it, FnDecl) and it.name in self.tasks:
                self.fns[it.name] = it
                self.reasons[it.name] = {}
                self.fixed_vecs[it.name] = {j for j in it.mut_params if getattr(it.params[j].type_ann, "name", None) == "Vec"}

    def run(self):
        change = True
        while change:
            change = False
            for name, decl in self.fns.items():
                if not self.fixed_vecs[name]:
                    continue
                self._current = name
                self._idx = {decl.params[i].name: i for i in self.fixed_vecs[name]}
                self._changed = False
                self._visit(decl.body, False, None)
                change = change or self._changed
        return {name: frozenset(v) for name, v in self.fixed_vecs.items()}

    def _drop(self, k, node, what):
        if k in self.fixed_vecs[self._current]:
            self.fixed_vecs[self._current].discard(k)
            line = getattr(node, "line", None)
            self.reasons[self._current].setdefault(k, what + (tr(f" (line {line})",
                f" (línea {line})") if line else ""))
            self._changed = True

    def _visit(self, node, ok, parent):
        if isinstance(node, Ident):
            k = self._idx.get(node.name)
            if k is not None and not ok and k in self.fixed_vecs[self._current]:
                if isinstance(parent, MethodCall):
                    what = tr(f"calls .{parent.method}() on it", f"le hace .{parent.method}()")
                elif isinstance(parent, Call) and isinstance(parent.callee, Ident):
                    what = tr(f"passes it to {parent.callee.name}(), which may change its length",
                        f"se lo pasa a {parent.callee.name}(), que puede cambiarle el largo")
                else:
                    what = tr("uses it in a way that may change its length",
                             "lo usa de una forma que puede cambiarle el largo")
                self._drop(k, parent if parent is not None else node, what)
            return
        if node is None or isinstance(node, (str, int, float, bool)):
            return
        if isinstance(node, (list, tuple, dict)):
            for h in child_nodes(node):
                self._visit(h, False, parent)
            return
        if isinstance(node, MethodCall):
            self._visit(node.obj, node.method in _FIXED_METHODS_SET, node)
            for j, a in enumerate(node.args):
                self._visit(a, vec_arg_is_lent(node.method, j), node)
            return
        if isinstance(node, (IndexExpr, SliceExpr)):
            for k, v in vars(node).items():
                if k == "obj":
                    self._visit(v, True, node)
                elif k not in ("line", "col"):
                    self._visit(v, False, node)
            return
        if isinstance(node, SpawnExpr) and isinstance(node.call, Call):
            for j, a in enumerate(node.call.args):
                self._visit(a, j in node.lent, node.call)
            return
        if isinstance(node, LendStmt):   # prestar no cambia el largo de nada: solo lo que hace el bloque
            self._visit(node.then_block, False, node)
            return
        if isinstance(node, (LetStmt, ForStmt)):
            name = node.name if isinstance(node, LetStmt) else node.var
            k = self._idx.get(name) if isinstance(name, str) else None
            if k is not None:
                self._drop(k, node, tr(f"declares another variable '{name}' with the same name",
                                       f"declara otra variable '{name}' con el mismo nombre"))
        if isinstance(node, Call):
            if isinstance(node.callee, Ident) and node.callee.name in self.fns and node.callee.name not in self.tasks:
                for j, a in enumerate(node.args):
                    self._visit(a, j in self.fixed_vecs.get(node.callee.name, ()), node)
                return
            self._visit(node.callee, False, node)
            for a in node.args:
                self._visit(a, False, node)
            return
        if isinstance(node, (PrintExpr, BinOp, UnaryOp, ExprStmt)):
            for h in node.args if isinstance(node, PrintExpr) else child_nodes(node):
                self._visit(h, True, node)
            return
        if not isinstance(node, Node):
            return
        for h in child_nodes(node):
            self._visit(h, False, node)


def resolve_fixed_vecs(items, borrowed, reasons=None, tasks=None):
    """nombre -> frozenset de los índices de los parámetros Vec prestados que la
    fn nunca agranda ni achica: a esos se les puede pasar un pedazo v[a..b].
    `prestados`: lo que dio resolve_contenedores_prestados. Si se pasa `motivos`,
    se llena con nombre -> {índice: por qué ese parámetro puede cambiar de largo}. Si se pasa `tasks`, ahí van las
    task que reciben un pedazo para escribir."""
    f = _FixedFinder(items, borrowed)
    r = f.run()
    if reasons is not None:
        reasons.update(f.reasons)
    if tasks is not None:
        tasks.update((name, r[name]) for name in f.tasks)
    return {name: v for name, v in r.items() if name not in f.tasks}


def resolve_borrowed_containers(items, builtins, reasons=None):
    """`items`: los items del programa. Devuelve nombre -> frozenset de los
    índices de los parámetros Vec/Map que cada fn normal recibe prestados (los
    demás los recibe movidos). El checker y el codegen usan esta misma
    función: no pueden desacordar. `builtins`: los nombres de las builtins
    (type_checker.NOMBRES_BUILTIN). Si se pasa `motivos` (un dict), se llena
    con nombre -> {índice: por qué la fn se queda con ese parámetro}."""
    f = _BorrowFinder(items, builtins)
    r = f.run()
    if reasons is not None:
        reasons.update(f.reasons)
    return r


# ---------------------------------------------------------------------------
# Parámetros devueltos
# ---------------------------------------------------------------------------
#
# Un struct se recibe PRESTADO en una fn normal. Si la fn lo devuelve
# (`fn identidad(m: M) -> M { return m }`), `let b = identidad(a)` deja dos
# nombres para el MISMO objeto. Después, `xs.push(a)` movía `a` al Vec y el
# bloque se soltaba, pero `b` seguía apuntándolo: use-after-free en el nativo
# (el checker no sabía que `b` era `a`). Con semántica de valor, una variable
# y un elemento de un contenedor nunca son el mismo objeto: guardar ese
# resultado mueve el argumento, igual que `let b = a`. Esta tabla dice, para
# cada fn, qué parámetros struct puede devolver como el mismo objeto
# (directo, por un alias local o por otra fn que a su vez lo devuelve). La
# usa type_checker.py (_move_if_needed).

def resolve_returned_params(fns, is_struct_type):
    """`fns`: nombre -> (decl, tipos de los parámetros). Devuelve nombre ->
    frozenset de índices de parámetros struct que la fn puede devolver."""
    result = {name: frozenset() for name in fns}

    def main_source(expr, alias):
        if isinstance(expr, Ident):
            return set(alias.get(expr.name, ()))
        if type(expr).__name__ == "TryExpr":
            return main_source(expr.expr, alias)
        if isinstance(expr, Call) and isinstance(expr.callee, Ident):
            out = set()
            for k in result.get(expr.callee.name, ()):
                if k < len(expr.args):
                    out |= main_source(expr.args[k], alias)
            return out
        return set()

    def walk_nodes(block, alias, found):
        for stmt in block.stmts:
            if isinstance(stmt, LetStmt):
                src = main_source(stmt.expr, alias)
                if src:
                    alias[stmt.name] = src
                else:
                    alias.pop(stmt.name, None)
            elif isinstance(stmt, AssignStmt) and isinstance(stmt.target, Ident):
                src = main_source(stmt.expr, alias)
                if src:  # sobre-aproximación: si alguna vez fue p, sigue contando
                    alias[stmt.target.name] = set(alias.get(stmt.target.name, ())) | src
            elif isinstance(stmt, ReturnStmt):
                if stmt.expr is not None:
                    found |= main_source(stmt.expr, alias)
            elif isinstance(stmt, IfStmt):
                walk_nodes(stmt.then_block, dict(alias), found)
                if stmt.else_block is not None:
                    walk_nodes(stmt.else_block, dict(alias), found)
            elif isinstance(stmt, (WhileStmt, ForStmt)):
                internal = dict(alias)
                walk_nodes(stmt.body, internal, found)
                walk_nodes(stmt.body, internal, found)  # segunda vuelta: alias del cuerpo

    changed = True
    while changed:
        changed = False
        for name, (decl, param_types) in fns.items():
            idx = {p.name: {i} for i, (p, t) in enumerate(zip(decl.params, param_types))
                   if is_struct_type(t)}
            if not idx:
                continue
            found = set()
            walk_nodes(decl.body, dict(idx), found)
            fs = frozenset(found)
            if fs != result[name]:
                result[name] = fs
                changed = True
    return result
