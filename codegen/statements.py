"""Mixin Sentencias de Codegen (paso C6): gen_stmt, gen_block y gen_fn. Cada
sentencia de SCAR a C, el cuerpo de cada fn, y las preguntas sobre un bloque
(si siempre retorna, si es recto, qué reasigna).
"""

from arrays import value_layout
from i18n import tr
import copy
import os
import re

from parser import (mark_generic_new,
    FnDecl, LendStmt, LetStmt, SpawnExpr, ReturnStmt, ExprStmt, IfStmt, StrLit, Ident, Call, PrintExpr,
    WhileStmt, ForStmt, AssignStmt, FieldAccess, IndexExpr, MethodCall, block_always_returns,
    BreakStmt, block_never_falls_through, EnumPayload, WhileLetStmt,
)
from types_ import T_I32, TypeAnn, numeric_result, COMP_MARK, LEND_MARK

from .common import (
    CHAN_MARK, CodegenError, _expr_mentions_name, MAP_MARK, _root_end_c,
    _root_start_c, SCAR_MALLOPT_PROLOGUE, SCAR_RAND_SEED_LINE, _ShadowSubBlock,
    VEC_MARK, _field_path, _live_truncate_returns, _frame_pop_returns, strip_outer_parens,
)
from .common import GPU_MARK, GPUVEC_MARK, RC_MARKS, literal_c



# El marco de un panic (tls.c): sus renglones, para sacarlos de una fn que no lo necesita.
_LOCAL_C_NAME = re.compile(r"v\d+_")     # una variable (un valor fn que se llama)
_SCAR_AT_LINE = re.compile(r"^\s*SCAR_AT\((\d+)\);\s*$")
# las marcas de la cadena de un panic dentro del C de una fn: como palabra entera (un nombre del programa puede
# contenerlas: un struct SCAR_LEAF_MARK es S14_SCAR_LEAF_MARK; scripts/test_c_names.py)
_SCAR_AT_CALL = re.compile(r"(?<![A-Za-z0-9_])SCAR_AT\(")
_LEAF_MARK_WORD = re.compile(r"(?<![A-Za-z0-9_])SCAR_LEAF_MARK(?![A-Za-z0-9_])")
_SCAR_AT_ARG = re.compile(r"(?<![A-Za-z0-9_])SCAR_AT\(\d+\), ")
# lo que una fn llama sin poder terminar en un panic (_may_panic)
_C_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_NEVER_PANICS = frozenset("""
if while for switch return sizeof SCAR_AT SCAR_FRAME SCAR_ROOT_FRAME SCAR_FRAME_POP scar_sar_k
sqrtf sqrt floorf floor ceilf ceil fabsf fabs sinf sin cosf cos tanf tan atanf atan atan2f atan2
expf exp logf log log10f log10 powf pow fminf fmaxf fmin fmax roundf round truncf trunc
scar_exp scar_ln scar_f32_bits scar_f32_from
""".split())
_NEVER_PANICS_RE = re.compile(r"scar_(min|max)_(i32|i64|u8|u16|u32|u64|i8|i16|f32|f64)"
                              r"|scar_(sin|cos|tan|atan|exp|ln|pow|sqrt|floor)_f32")


# Las llamadas que pueden llevar a un panic y saben escribir la línea solo en ese camino (SCAR_L_*, tls.c)
_WRAP_IN = re.compile(r"scar_vec_(in|place)_\w+")
_WRAP_ARITH = {"scar_iadd": ("add", "int32_t"), "scar_isub": ("sub", "int32_t"), "scar_imul": ("mul", "int32_t"),
               "scar_ladd": ("add", "int64_t"), "scar_lsub": ("sub", "int64_t"), "scar_lmul": ("mul", "int64_t")}
_WRAP_DIV = {"scar_idiv": ("int32_t", "INT32_MIN"), "scar_imod": ("int32_t", "INT32_MIN"),
             "scar_ldiv": ("int64_t", "INT64_MIN"), "scar_lmod": ("int64_t", "INT64_MIN")}
_WRAPPED = re.compile(r"SCAR_L_(IN|PLACE|ARITH|DIV|MOD)\(")


def _call_args(text, open_at):
    """Los argumentos de la llamada cuyo `(` está en open_at, y dónde termina (el `)`)."""
    depth, args, start, i = 0, [], open_at + 1, open_at
    while i < len(text):
        ch = text[i]
        if ch in "\"'":
            q = ch
            i += 1
            while i < len(text) and text[i] != q:
                i += 2 if text[i] == "\\" else 1
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append(text[start:i].strip())
                return args, i
        elif ch == "," and depth == 1:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return None, None


def _wrap_line_calls(text, line, dst):
    """(texto, si todas las llamadas que se pudieron envolver quedaron envueltas): cada índice o cuenta de
    enteros revisada de `text` pasa a escribir la línea solo camino de su panic. Las de adentro primero."""
    out, i = [], 0
    while True:
        m = re.search(r"\b(scar_\w+)\(", text[i:])
        if m is None:
            out.append(text[i:])
            return "".join(out), True
        name = m.group(1)
        start = i + m.start()
        open_at = i + m.end() - 1
        if not (_WRAP_IN.fullmatch(name) or name in _WRAP_ARITH or name in _WRAP_DIV):
            out.append(text[i:open_at + 1])
            i = open_at + 1
            continue
        args, close = _call_args(text, open_at)
        if args is None or len(args) != 2:
            return text, False
        args = [_wrap_line_calls(a, line, dst)[0] for a in args]
        out.append(text[i:start])
        if _WRAP_IN.fullmatch(name):
            kind = "IN" if name.startswith("scar_vec_in_") else "PLACE"
            out.append(f"SCAR_L_{kind}({dst}, {line}, {name}, {args[0]}, {args[1]})")
        elif name in _WRAP_ARITH:
            op, ty = _WRAP_ARITH[name]
            out.append(f"SCAR_L_ARITH({dst}, {line}, {op}, {name}, {ty}, {args[0]}, {args[1]})")
        else:
            ty, least = _WRAP_DIV[name]
            kind = "DIV" if name.endswith("div") else "MOD"
            out.append(f"SCAR_L_{kind}({dst}, {line}, {name}, {ty}, {least}, {args[0]}, {args[1]})")
        i = close + 1


def _strip_wrapped(text):
    """`text` sin los nombres de las llamadas ya envueltas (para ver si queda otra que pueda llevar a un panic)."""
    for name in list(_WRAP_ARITH) + list(_WRAP_DIV):
        text = text.replace(f", {name}, ", ", ")
    return re.sub(r"(SCAR_L_(?:IN|PLACE)\([^,]*, \d+, )scar_vec_\w+, ", r"\1", _WRAPPED.sub("", text))

class Statements:
    # ---- lvalues (destino de asignación): variable o campo encadenado ----
    @staticmethod
    def _target_through_index(target):
        """True si el destino de una asignación pasa por un v[i] (v[i].campo)."""
        node = target
        while isinstance(node, (FieldAccess, IndexExpr)):
            if isinstance(node, IndexExpr):
                return True
            node = node.obj
        return False

    def _assign_root(self, target):
        node = target
        while isinstance(node, (FieldAccess, IndexExpr)):  # v[i].campo: la raíz es v
            node = node.obj
        if not isinstance(node, Ident):
            raise CodegenError(
                tr(f"assignment target not supported by the C backend: "
                f"{type(target).__name__}",
                    f"destino de asignación no soportado por el backend de C: "
                f"{type(target).__name__}")
            )
        return node

    def _block_reassigns_via_concat(self, name: str, stmts) -> bool:
        """True si en `stmts` (también en sus bloques anidados) hay una asignación
        a `name` cuyo valor es un str nuevo (o cualquier cosa que no sea un
        literal). LetStmt lo usa para que un `let mut s: str` (o un Option/Result
        prestado) reasignado nazca dueño de una copia propia. Sobre-aproximar es seguro: en el peor caso
        reserva un str que no hacía falta."""
        for s in stmts:
            if isinstance(s, AssignStmt):
                root = self._assign_root(s.target)
                # cualquier valor que no sea un literal: un str nuevo (s[i], r.err(), una
                # fn), o `a = b` con otra variable, un campo o una llamada, que la deja
                # con su propia copia (si no, `primera = linea` la dejaba apuntando al
                # texto de `linea`, liberado en la reasignación siguiente)
                if root.name == name and not isinstance(s.expr, StrLit):
                    return True
            elif isinstance(s, IfStmt):
                if self._block_reassigns_via_concat(name, s.then_block.stmts):
                    return True
                if s.else_block is not None and self._block_reassigns_via_concat(name, s.else_block.stmts):
                    return True
            elif isinstance(s, (WhileStmt, ForStmt)):
                if self._block_reassigns_via_concat(name, s.body.stmts):
                    return True
        return False

    def _ident_root_name(self, expr):
        """El nombre de la variable de la que parte `expr` (o.inner.valor -> 'o'),
        o None si es una llamada, un literal o un temporal. Como
        _lvalue_root_name del checker."""
        node = expr
        while isinstance(node, FieldAccess):
            node = node.obj
        if isinstance(node, Ident):
            return node.name
        return None

    # ---- liberar al cerrar un scope ----
    def _block_is_straight_line(self, block) -> bool:
        """True si se pueden emitir los free de las dueñas de este bloque en su
        llave de cierre. Un return, un break, un if o un loop anidados no lo
        impiden: el return y el break liberan ellos mismos lo que dejan atrás
        (_emit_return_frees, _gen_break), y todo camino que no pasa por ellos
        llega al cierre. Un panic o una cancelación pueden saltar desde
        cualquier sentencia: eso lo cubre el registro de dueñas vivas, no este
        análisis.

        Solo depende del árbol: se guarda por bloque (una cadena de else-if lo
        volvía a recorrer entero en cada eslabón)."""
        cache = self.__dict__.setdefault("_straight_cache", {})
        r = cache.get(id(block))
        if r is None:
            r = cache[id(block)] = (block, self._block_is_straight_line_calc(block))
        return r[1]

    def _block_is_straight_line_calc(self, block) -> bool:
        for stmt in block.stmts:
            if isinstance(stmt, IfStmt):
                if not self._block_is_straight_line(stmt.then_block):
                    return False
                if stmt.else_block is not None and not self._block_is_straight_line(stmt.else_block):
                    return False
            if isinstance(stmt, (WhileStmt, ForStmt)):
                if not self._block_is_straight_line(stmt.body):
                    return False
        return True

    def _block_always_returns(self, block) -> bool:
        """True si toda ejecución que entra a este bloque sale por un `return`:
        los free del cierre serían código muerto. La regla es
        parser.block_always_returns, la misma que usa el checker."""
        return block_always_returns(block)

    def _emit_main_root_epilogue(self, out, pad):
        """Las líneas que cierran el TaskContext __scar_root de main: cancelar a
        las hijas sin join, destruir el mutex de children y liberar la
        arena raíz. Las emite cada `return` de main (con
        in_main_root_scope) y el final del cuerpo, para el camino que no
        retorna."""
        out.append(f"{pad}scar_cancel_children(&__scar_root);")
        out.append(f"{pad}pthread_mutex_destroy(&__scar_root.children_mu);")
        out.append(f"{pad}pthread_mutex_destroy(&__scar_root.wait_lock);")
        out.append(f"{pad}free(__scar_root.panic_msg);")
        out.append(f"{pad}scar_arena_free(&__scar_root.arena);")

    # ---- statements ----
    def gen_stmt(self, stmt, env, out, indent, rest=None):
        # Los flags de propiedad que este statement apagó (_note_owner_transfer)
        # se escriben después de él, cuando la transferencia ya ocurrió. Cada
        # statement anidado escribe los suyos.
        prev_clears = self._pending_flag_clears
        self._pending_flag_clears = []
        prev_takes = self._pending_takes
        self._pending_takes = []
        prev_vo = self._live_out
        self._live_out = (out, "    " * indent)
        if self._gpu_now:
            out.append(f"{'    ' * indent}{self._gpu_line_c(stmt)}")
        elif self._frame_now:
            line = getattr(stmt, "line", 0) or 0
            # adentro de un if o match de la misma línea, la línea ya está puesta (en un loop no:
            # la vuelta siguiente llega con la última del cuerpo)
            if (line, False) != (self._frame_lines[-1] if self._frame_lines else None):
                out.append(f"{'    ' * indent}SCAR_AT({line});")
        # El AST de una fn genérica es compartido por todas sus instancias: el
        # tipo anotado de un `let` se canoniza para esta.
        decl_ty = getattr(stmt, "declared_type", None) if isinstance(stmt, LetStmt) else None
        if decl_ty is not None:
            stmt.declared_type = self._canon(decl_ty)
        self._frame_lines.append((getattr(stmt, "line", 0) or 0,
                                  isinstance(stmt, (WhileStmt, ForStmt, WhileLetStmt))))
        try:
            self._gen_stmt_body(stmt, env, out, indent, rest)
        finally:
            self._frame_lines.pop()
            self._live_out = prev_vo
            if decl_ty is not None:
                stmt.declared_type = decl_ty
            for flag in dict.fromkeys(self._pending_flag_clears):
                out.append(f"{'    ' * indent}{flag} = false;")
            self._pending_flag_clears = prev_clears
            for o in dict.fromkeys(self._pending_takes):
                self._emit_take(o, out, '    ' * indent)
            self._pending_takes = prev_takes
        self._live_sync(env, out, "    " * indent)

    # _gen_stmt_body: tipo de nodo -> el método que lo genera. Ningún nodo
    # hereda de otro, así que buscar type(stmt) equivale a la cadena de
    # isinstance que había.
    _STATEMENT_DISPATCH = {
        LetStmt: "_gen_let_stmt",
        BreakStmt: "_gen_break_stmt",
        ReturnStmt: "_gen_return_stmt",
        ExprStmt: "_gen_expr_stmt",
        IfStmt: "_gen_if_stmt",
        LendStmt: "_gen_lend_stmt",
        AssignStmt: "_gen_assign_stmt",
        WhileStmt: "_gen_while_stmt",
        ForStmt: "_gen_for_stmt",
    }

    def _gen_stmt_body(self, stmt, env, out, indent, rest=None):
        pad = "    " * indent
        # Temporales por statement: los de uno anterior nunca pasan a este (ver
        # pending_expr_temps en __init__).
        self.pending_expr_temps = []
        self._can_capture_arg_temps = isinstance(stmt, (LetStmt, AssignStmt, ReturnStmt, ExprStmt))
        method_name = self._STATEMENT_DISPATCH.get(type(stmt))
        if method_name is None:
            raise CodegenError(tr(f"statement not supported by the C backend: {type(stmt).__name__}",
                f"statement no soportado por el backend de C: {type(stmt).__name__}"))
        return getattr(self, method_name)(stmt, env, out, indent, rest, pad)

    def _gen_let_stmt(self, stmt, env, out, indent, rest, pad):
        # un let tapa a una vista de dato de enum con el mismo nombre
        self._shadow_enum_view(stmt.name)
        new_mark, ty, code = self._let_type(stmt, env, out, pad)
        if isinstance(stmt.expr, EnumPayload) and self._owned_payload(ty):
            return self._let_enum_payload(stmt, env, out, pad, ty, code, rest)
        if (isinstance(stmt.expr, EnumPayload) and ty.name == "str"
                and not getattr(stmt.expr, "payload_copy", False)):
            # Paso 6b: the str of a variant is bound as a view, like the str that
            # a `while let Some(s)` binds: no copy and no owner. The arm does not
            # name the value of the match, so the text lives until the arm ends;
            # whoever keeps it (push, return, a field) copies it, as with any str
            # that is not owned. If the arm names the value, payload_copy is set
            # and it goes on below as an owned copy.
            out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
            self._flush_pending_expr_temps(out, pad)
            return
        return self._let_ownership(stmt, env, out, rest, pad, new_mark, ty, code)

    def _let_type(self, stmt, env, out, pad):
        """El tipo de la variable: el declarado, el de un Vec/Map/Chan nuevo según
        su marca genérica, o el que se infiere; y el código de la expresión."""
        # (C8) se asignan solo en algunas ramas y la pasada las devuelve siempre
        ty = None
        code = None
        new_mark = mark_generic_new(stmt.expr)
        if stmt.declared_type is not None and new_mark is not None:
            # chan_new()/vec_new()/map_new() no dicen su T: sale de la anotación
            # del let (sin esto quedaría el T=i32 de BUILTIN_SIGS). Misma regla que
            # marca_new_generico de parser.py.
            ty = stmt.declared_type
            if ty.name != new_mark or not ty.args:
                raise CodegenError(
                    tr(f"'{stmt.name}': the annotation of {stmt.expr.callee.name}() "
                    f"must be {new_mark}<T>, got {ty!r}",
                        f"'{stmt.name}': la anotación de {stmt.expr.callee.name}() "
                    f"debe ser {new_mark}<T>, se dio {ty!r}")
                )
            self.c_type(ty)  # fuerza la monomorfización de Chan_<T>/Vec_<T>/Map_<K>_<V>
            if new_mark == MAP_MARK:
                if len(ty.args) < 2:
                    raise CodegenError(
                        tr(f"'{stmt.name}': the annotation of map_new() must be "
                        f"Map<K,V>, got {ty!r}",
                            f"'{stmt.name}': la anotación de map_new() debe ser "
                        f"Map<K,V>, se dio {ty!r}")
                    )
                key_ty, val_ty = ty.args[0], ty.args[1]
                code = f"scar_map_new_{key_ty.name}_{self._mangled_name(val_ty)}()"
            else:
                inner = ty.args[0]
                fn_prefix = "scar_chan_new_" if new_mark == CHAN_MARK else "scar_vec_new_"
                inner_part = self._mangled_name(inner)
                if new_mark in (CHAN_MARK, VEC_MARK):
                    # La capacidad de chan_new(cap)/vec_new(cap) se pasa; sin ella, 0.
                    cap_arg = (
                        self.gen_expr(stmt.expr.args[0], env, out, pad, expected_ty=T_I32)
                        if stmt.expr.args else "0"
                    )
                    code = f"{fn_prefix}{inner_part}({cap_arg})"
                else:
                    code = f"{fn_prefix}{inner_part}()"
        elif (
            stmt.declared_type is not None
            and isinstance(stmt.expr, Call)
            and isinstance(stmt.expr.callee, Ident)
            and stmt.expr.callee.name == "accept_chan"
        ):
            # accept_chan() tampoco dice su T: sale de la anotación, que el checker
            # ya validó (Option<Chan<T>> con T en el `accepts` de la task).
            ty = stmt.declared_type
            code = self._gen_accept_chan(stmt.expr, ty, env, out, pad)
        else:
            # declared_type es el tipo esperado de un None sin anotación propia
            # (`let x: Option<str> = None`).
            ty = self.infer(stmt.expr, env, expected_ty=stmt.declared_type)
            code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=stmt.declared_type)
            if stmt.declared_type is not None:
                # Con anotación manda la anotación: `let z: f64 = 7` es f64 aunque el
                # valor sea i32 (el checker ya validó la compatibilidad). Lo usa la
                # promoción de cada BinOp que lea z.
                ty = stmt.declared_type
        env[stmt.name] = ty
        return new_mark, ty, code

    def _let_ownership(self, stmt, env, out, rest, pad, new_mark, ty, code):
        """Quién es dueño del valor nuevo y cómo se declara en C: str que se va a
        concatenar, tipos anidados, str prestado, valor fresco u otra dueña."""
        # Un `let mut x: str` que más adelante (en este bloque o anidado) se
        # reasigna con concatenación es dueña desde el arranque, con una copia
        # del valor inicial. Así la marca queda en el frame de este let y no en
        # el de un loop anidado, y cada reasignación solo libera lo viejo.
        str_mut_will_concat = (
            ty.name == "str"
            and stmt.mutable
            and rest is not None
            and self._block_reassigns_via_concat(stmt.name, rest)
        )
        if str_mut_will_concat and not self._let_creates_fresh_owner(stmt.expr, new_mark, env):
            return self._let_str_concatenable(stmt, out, pad, ty, code)
        if self._is_nested(ty) and not (
                isinstance(stmt.expr, Ident)
                and self._is_owner(stmt.expr.name)):
            return self._let_nested(stmt, env, out, pad, ty, code)
        if (ty.name in ("Option", "Result") and stmt.mutable and rest is not None
                and self._is_ownable_type(ty)
                and not (isinstance(stmt.expr, Ident) and stmt.expr.name in self._opt_payload_of)
                and not self._transferable_value(stmt.expr, env)
                and self._block_reassigns_via_concat(stmt.name, rest)):
            # `let mut o = v.get(i)` (o un campo de otro) que después se reasigna: lo mismo que
            # un str, nace dueña de una copia propia. Si naciera prestada, un `if` que la
            # reasigna la dejaría dueña en un camino y prestada en el otro.
            out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {self._clone_value_expr(ty, code)};")
            self._flush_pending_expr_temps(out, pad)
            self._mark_owner(stmt.name, "plain")
            return
        if self._is_ownable_type(ty) and (
                self._let_creates_fresh_owner(stmt.expr, new_mark, env)):
            code = self._let_fresh_value(stmt, env, ty, code)
        elif ty.name in RC_MARKS and self.owner_stack:
            # Chan/Shared/GpuVec: cada variable cuenta su propia referencia, venga nueva
            # (chan_new(), shared_new(), .clone(), una fn que devuelve una) o de otro lugar (`let t = s.c`,
            # `let t = u`). Sin contarla, `t` quedaba apuntando a memoria soltada en cuanto ese
            # lugar recibía otra: el intercambio `let t = q.a; q.a = q.b; q.b = t`.
            code = self._comp_owned(stmt.expr, code, env, out, pad)
            self._mark_owner(stmt.name, "comp")
        elif self._is_ownable_type(ty) and self._let_from_param_returning_call(stmt, ty):
            # `let r = f(..., a, ...)` con f que devuelve siempre su parámetro k:
            # r es el objeto a (lo resuelve el helper).
            pass
        elif ty.name == "str" and (
            isinstance(stmt.expr, (Ident, EnumPayload, IndexExpr))
            or (isinstance(stmt.expr, FieldAccess) and self._temp_field(stmt.expr, env) is None)
        ):
            # `let s = t` / `let s = d.b` con str: s es un valor propio, no un
            # puntero al texto de otro (si ese otro se liberaba, use-after-free).
            # También el dato str de un brazo de match (EnumDato) con dato_copia:
            # el brazo nombra al valor del match, que puede reasignarlo o soltarlo.
            # (Sin dato_copia es una vista: lo ve _gen_let_stmt, paso 6b.)
            # Si el checker movió t, la propiedad pasa a s; si no (un
            # campo, o una variable no dueña), s recibe una copia.
            main_source = stmt.expr.name if isinstance(stmt.expr, Ident) else None
            if (main_source is not None and getattr(stmt.expr, "moves", False)
                    and self._is_owner(main_source)):
                origin = self._owner_origin(main_source) or "plain"
                out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
                self._flush_pending_expr_temps(out, pad)
                self._clear_loop_flag(main_source, ty)
                self._unmark_owner(main_source)
                self._mark_owner(stmt.name, origin)
            else:
                self.needs_str_concat = True
                out.append(f"{pad}{self.c_type(ty)} {stmt.name} = scar_str_concat({code}, \"\");")
                self._flush_pending_expr_temps(out, pad)
                self._mark_owner(stmt.name, "plain")
            if self.owner_stack:
                self._decl_frame[stmt.name] = len(self.owner_stack) - 1
            return
        elif self._is_ownable_type(ty) and isinstance(stmt.expr, FieldAccess):
            # `let a = r.campo` con campo Vec/Map/struct/Result y r dueña: el
            # campo se mueve a `a` y en r queda vacío (_try_neutralize_extracted_field),
            # así {R}_free no lo libera dos veces. La declaración va
            # antes de vaciar, o `a` leería el campo ya vacío. Si no aplica (r no
            # es dueña, o el campo es str), `a` es un alias.
            out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
            self._flush_pending_expr_temps(out, pad)
            if self._try_neutralize_extracted_field(stmt.expr, ty, env, out, pad):
                self._mark_owner(stmt.name, "plain")
            else:
                root_name = self._ident_root_name(stmt.expr)
                if root_name is not None:
                    self._alias_root[stmt.name] = self._resolve_alias_root(root_name)
            if self.owner_stack:
                self._decl_frame[stmt.name] = len(self.owner_stack) - 1
            return
        elif (
            self._is_ownable_type(ty)
            and ty.name != "str"
            and isinstance(stmt.expr, Ident)
            and self._is_owner(stmt.expr.name)
        ):
            # `let b = a` mueve: el checker garantiza que a no se vuelve
            # a leer sin reasignarse, así que la propiedad pasa entera a b con el
            # mismo origen.
            origin = self._owner_origin(stmt.expr.name) or "plain"
            out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
            self._flush_pending_expr_temps(out, pad)
            self._clear_loop_flag(stmt.expr.name, ty)
            self._unmark_owner(stmt.expr.name)
            self._mark_owner(stmt.name, origin)
            if self.owner_stack:
                self._decl_frame[stmt.name] = len(self.owner_stack) - 1
            return
        elif (
            self._is_ownable_type(ty)
            and ty.name != "str"
            and isinstance(stmt.expr, Ident)
            and isinstance(self._opt_payload_of.get(stmt.expr.name), tuple)
        ):
            # `let b = q` with q the data of an enum bound by an arm, as a view of
            # its slot: b takes it. The slot is left empty at the end
            # of the statement (_note_owner_transfer -> _emit_take), so the enum
            # is freed without it, and b owns it. Before, b was an alias: the
            # enum freed what b had changed (a Vec that b popped from).
            out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
            self._flush_pending_expr_temps(out, pad)
            self._note_owner_transfer(stmt.expr, ty)
            self._mark_owner(stmt.name, "plain")
            if self.owner_stack:
                self._decl_frame[stmt.name] = len(self.owner_stack) - 1
            return
        else:
            # Alias de algo que no es dueño (un parámetro, un campo): b no se
            # marca dueña. Se anota su raíz (_alias_root, resuelta por cadenas)
            # para que un `return b` sepa qué entrega (_returned_owner_names).
            # Solo si b es de un tipo con dueño: `let v = c.valor` con un i32 es
            # una copia, no un alias de c (devolver v no entrega c).
            root_name = self._ident_root_name(stmt.expr)
            if root_name is not None and self._is_ownable_type(ty):
                self._alias_root[stmt.name] = self._resolve_alias_root(root_name)
            # Frame de nacimiento del alias, aunque no sea dueño: si después se le
            # asigna un valor fresco, AssignStmt lo marca dueño en este frame
            # (_decl_frame_of).
            if self._is_ownable_type(ty) and self.owner_stack:
                self._decl_frame[stmt.name] = len(self.owner_stack) - 1
        out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
        self._flush_pending_expr_temps(out, pad)
        return

    def _let_str_concatenable(self, stmt, out, pad, ty, code):
        """Un str mutable que después se reasigna con +: nace en el heap aunque
        el valor sea un literal, así la concatenación puede liberarlo."""
        # scar_str_concat(x, "") copia a heap sin depender de strdup (POSIX,
        # no C11: _GNU_SOURCE solo se define con tasks/canales/red).
        self.needs_str_concat = True
        code = f"scar_str_concat({code}, \"\")"
        self._mark_owner(stmt.name, "plain")
        self._str_mut_promoted.add(stmt.name)
        out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
        self._flush_pending_expr_temps(out, pad)
        return

    def _let_nested(self, stmt, env, out, pad, ty, code):
        """Un tipo con dueños anidados (Option<Vec<str>>, Vec<Struct>...) que no
        viene de una dueña: se clona para que la variable tenga el suyo."""
        # Un Option/Result anidado (Option<Result<str>>...) posee todo lo de
        # adentro, como un campo de ese tipo: lo propio se toma, lo
        # prestado se copia entero y se libera recursivamente (origen
        # "anidado"). El campo de una dueña se saca (queda None); el de otro
        # struct, se copia. `let b = a` con a dueña va por la rama de mover.
        if isinstance(stmt.expr, FieldAccess):
            out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
            self._flush_pending_expr_temps(out, pad)
            if not self._try_neutralize_extracted_field(stmt.expr, ty, env, out, pad):
                out.append(f"{pad}{stmt.name} = {self._clone_value_expr(ty, stmt.name)};")
        else:
            if not self._owned_compound_value(stmt.expr, ty, env):
                code = self._clone_value_expr(ty, code)
            out.append(f"{pad}{self.c_type(ty)} {stmt.name} = {code};")
            self._flush_pending_expr_temps(out, pad)
        self._mark_owner(stmt.name, "anidado")
        if self.owner_stack:
            self._decl_frame[stmt.name] = len(self.owner_stack) - 1
        return

    def _let_fresh_value(self, stmt, env, ty, code):
        """El valor de una variable que nace dueña de un valor fresco: el código de
        C de la expresión, con el caso de un Result<str> que viene de una
        temporal, y su origen de propiedad."""
        code, origin = self._fresh_value_and_origin(stmt.expr, env, ty, code)
        self._mark_owner(stmt.name, origin)
        return code

    def _fresh_value_and_origin(self, expr, env, ty, code):
        """(código, origen) de un valor fresco que pasa a tener dueña: la de un
        `let`, o el temporal de un valor descartado (_gen_expr_stmt). Las dos
        con la misma regla: si no, `f()` suelto con f -> Result<str> liberaba
        solo el .err y perdía el .value (encontrado con ajedrez-scar)."""
        # Dueña solo si el lado derecho es un valor nuevo en el heap
        # (_let_creates_fresh_owner) o un None que empieza vacío. Un `let x`
        # que redeclara otra x del mismo scope deja la anterior sin liberar
        # (límite conocido). El origen solo distingue cómo liberar lo de
        # adentro: struct, Vec, Map y str son "plain" ({T}_free decide
        # malloc o arena por el encabezado; un str fresco siempre es de
        # scar_malloc).
        # A new Result<str> (from a fn, an extern fn, read_pipe, a File/Socket
        # method, the field of a temporary) brings its own .value, like every
        # str handed over: its origin is "plain" and its {T}_free frees it.
        if self._option_payload_is_malloc(expr, ty, env):
            # `let o = c.recv()` / `v.get(i)` / `v.pop()` con Option<Struct>: el
            # contenido es una copia propia en un bloque malloc.
            origin = "opt_malloc"
        else:
            origin = "plain"
        return code, origin

    def _gen_break_stmt(self, stmt, env, out, indent, rest, pad):
        self._gen_break(env, out, pad)
        return

    def _gen_return_stmt(self, stmt, env, out, indent, rest, pad):
        # Lo que se arma en el return (variante, struct literal) y sus capas
        # siguen la regla de un dato con el return como último uso
        # (_payload_to_store, _built_in_return).
        self._return_expr = stmt.expr
        # Un `return` libera en su punto todo lo vivo en todos los scopes
        # abiertos (_live_owners_at_return), salvo lo que entrega.
        if stmt.expr is None:
            self._emit_owner_frees(self._live_owners_at_return(None), env, out, pad)
            if self.in_main_root_scope:
                self._emit_main_root_epilogue(out, pad)
            # main de SCAR es void pero en C es `int main`: un `return` sin valor
            # es `return 0;` (clang rechaza `return;` en una fn int).
            if self.cur_fn_name == "main":
                out.append(f"{pad}return 0;")
            else:
                out.append(f"{pad}return;")
            return
        if isinstance(stmt.expr, FieldAccess):
            # `return c.campo` con c dueña: el campo se saca y c se libera entera
            # (ver _take_owned_field); también un str, que si no el contrato de
            # abajo copiaría.
            try:
                f_ty = self.infer(stmt.expr, env)
            except CodegenError:
                f_ty = None
            if self._can_take_field(stmt.expr, f_ty, at_return=True):
                code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=self.cur_ret_ty)
                taken = self._take_owned_field(stmt.expr, f_ty, code, env, out, pad, at_return=True)
                self._flush_pending_expr_temps(out, pad)
                self._emit_owner_frees(self._live_owners_at_return(set()), env, out, pad)
                if self.in_main_root_scope:
                    self._emit_main_root_epilogue(out, pad)
                out.append(f"{pad}return {taken};")
                return
        # Contrato único de str: ver _str_return_owned.
        fresh = self._str_return_owned(stmt.expr, env)
        if fresh is not stmt.expr:
            stmt = ReturnStmt(fresh)
        if self._ret_with_contract(self.cur_ret_ty) and not self._owned_return(
                stmt.expr, self.cur_ret_ty, env):
            # Contrato único (_ret_con_contrato): lo prestado sale como copia
            # completa y todas las dueñas de la fn se liberan.
            code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=self.cur_ret_ty)
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(self.cur_ret_ty)} {tmp} = "
                       f"{self._clone_value_expr(self.cur_ret_ty, code)};")
            self._flush_pending_expr_temps(out, pad)
            self._emit_owner_frees(self._live_owners_at_return(set()), env, out, pad)
            if self.in_main_root_scope:
                self._emit_main_root_epilogue(out, pad)
            out.append(f"{pad}return {tmp};")
            return
        # Una dueña devuelta tal cual, o envuelta en Ok()/Some() (que no
        # copian), se transfiere a quien llama: no se libera.
        exclude_name = self._returned_owner_name(stmt.expr)
        # `live` excluye toda transferencia directa (_returned_owner_names),
        # salvo la raíz de un alias devuelto (`let mut m = m0; ...
        # m = f(m) ...; return Ok(m)`): si m se reasignó ya no es m0, así que
        # se decide en runtime (_emit_alias_return_guards).
        alias_guards = self._alias_return_guards(stmt.expr, env)
        live = self._live_owners_at_return(
            self._returned_owner_names(stmt.expr, env) - set(alias_guards)
        )
        # Devolver el contenido de una dueña Option<Struct> (`p` de un
        # `while let Some(p) = o`) lo saca de o antes de liberarla.
        takes = [self._opt_payload_of[n] for n in self._returned_owner_names(stmt.expr, env)
                 if n in self._opt_payload_of]
        guarded = {r: live.pop(r) for r in list(alias_guards) if r in live}
        if not live and not guarded:
            # Nada vivo que liberar: el return queda directo.
            code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=self.cur_ret_ty)
            if self.pending_expr_temps:
                # `code` lee un temporal pendiente: se evalúa en una variable, recién
                # ahí se liberan los temporales y se devuelve la variable.
                cap = self._new_tmp()
                out.append(f"{pad}{self.c_type(self.cur_ret_ty)} {cap} = {code};")
                self._flush_pending_expr_temps(out, pad)
                code = cap
            if self.in_main_root_scope:
                self._emit_main_root_epilogue(out, pad)
            out.append(f"{pad}return {code};")
            return
        code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=self.cur_ret_ty)
        captured = False
        if self._pending_takes:
            # Generar el valor movió un dato ligado de un enum (`Ok(v) => return
            # f(v)`, también el `?`: `return f(g()?)`): el take vacía su casilla, y
            # la ligada puede estar atada a ella por puntero (_binds_to_slot). El
            # movimiento ocurre en la llamada, así que el valor se lee antes de
            # vaciarla.
            cap = self._new_tmp()
            out.append(f"{pad}{self.c_type(self.cur_ret_ty)} {cap} = {code};")
            code = cap
            captured = True
        live = self._return_transfers(
            live, self._returned_owner_names(stmt.expr, env) - set(alias_guards), out, pad)
        if exclude_name is not None:
            # `code` es la dueña excluida: liberar las otras no la toca.
            if takes and not captured and any(n in self._bound_ptrs
                             for n in self._returned_owner_names(stmt.expr, env)):
                # Lo devuelto es una vista atada a su casilla (_binds_to_slot): vive en
                # la casilla que el take vacía, así que se lee antes de vaciarla.
                cap = self._new_tmp()
                out.append(f"{pad}{self.c_type(self.cur_ret_ty)} {cap} = {code};")
                code = cap
            for o in takes:
                self._emit_take(o, out, pad)
            self._emit_owner_frees(live, env, out, pad)
            self._emit_alias_return_guards(guarded, alias_guards, env, out, pad)
            if self.in_main_root_scope:
                self._emit_main_root_epilogue(out, pad)
            out.append(f"{pad}return {code};")
            return
        # El valor puede leer memoria que se va a liberar (`return
        # externa.valor` con externa dueña): se evalúa en una variable antes de
        # liberar nada.
        if captured:
            tmp = code
        else:
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(self.cur_ret_ty)} {tmp} = {code};")
        self._flush_pending_expr_temps(out, pad)
        for o in takes:
            self._emit_take(o, out, pad)
        self._emit_owner_frees(live, env, out, pad)
        self._emit_alias_return_guards(guarded, alias_guards, env, out, pad)
        if self.in_main_root_scope:
            self._emit_main_root_epilogue(out, pad)
        out.append(f"{pad}return {tmp};")
        return

    def _gen_expr_stmt(self, stmt, env, out, indent, rest, pad):
        if isinstance(stmt.expr, PrintExpr):
            self.gen_print(stmt.expr, env, out, pad)
            # gen_print ya usó cada argumento: sus temporales se pueden liberar.
            self._flush_pending_expr_temps(out, pad)
            return
        if isinstance(stmt.expr, SpawnExpr):
            stmt.expr.alone = True
        code = self.gen_expr(stmt.expr, env, out, pad)
        # Una llamada suelta que devuelve un str fresco: se captura para
        # liberarlo (nadie más tiene el puntero).
        code = self._capture_fresh_str_concat_arg(stmt.expr, code, env, out, pad)
        # (void) explícito: evita -Wunused-value de un `f.write(...)?` suelto.
        # Un valor fresco que no es str (de .pop()/.get()/.join(), una llamada
        # fresca...) descartado se captura en un temporal y se libera en el
        # acto, con la misma pregunta que haría un let.
        try:
            disc_ty = self.infer(stmt.expr, env)
        except CodegenError:
            disc_ty = None
        if disc_ty is not None and disc_ty.name in RC_MARKS and self._comp_fresh(stmt.expr, env):
            # `t.clone()` o `crear()` sueltos: esa referencia nueva no la guarda
            # nadie (si no, la tabla no se liberaba nunca)
            out.append(f"{pad}{self._rc_c(disc_ty)[2]}({code});")
            self._flush_pending_expr_temps(out, pad)
            return
        # Métodos cuyo valor es fresco, y una llamada a fn que devuelve un
        # valor fresco ({T}_free decide malloc o arena por el encabezado).
        if (
            disc_ty is not None
            and disc_ty.name != "str"
            and (
                (isinstance(stmt.expr, MethodCall)
                 and (stmt.expr.method in ("pop", "remove", "get", "recv", "try_recv", "join", "replace")
                      # `f.read_all()`, `s.read()`: el mismo Result fresco que en un let
                      or self._is_fresh_result_producer(stmt.expr, env)))
                or isinstance(stmt.expr, Call)
            )
            and self._is_ownable_type(disc_ty)
            and self._let_creates_fresh_owner(stmt.expr, mark_generic_new(stmt.expr), env)
        ):
            # el mismo origen que tendría con un let (el .value de un Result<str>
            # se libera solo si es propio)
            code, origin = self._fresh_value_and_origin(stmt.expr, env, disc_ty, code)
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(disc_ty)} {tmp} = {code};")
            self._flush_pending_expr_temps(out, pad)
            tmp_env = dict(env)
            tmp_env[tmp] = disc_ty
            self._emit_owner_frees({tmp: origin}, tmp_env, out, pad)
            return
        out.append(f"{pad}(void)({code});")
        self._flush_pending_expr_temps(out, pad)
        return

    def _gen_lend_stmt(self, stmt, env, out, indent, rest, pad):
        """`lend v { ... }`: el bloque, con las tareas que lanza anotadas en una dueña más (lend.c). Se suelta antes
        que cualquier otra en cada salida (_emit_owner_frees), y soltarla es esperar a las tareas."""
        name = f"{self._new_tmp()}_lend{len(self._lends):03d}"
        out.append(f"{pad}{{")
        self._push_owner_scope()
        inner = dict(env)
        inner[name] = TypeAnn(LEND_MARK)
        out.append(f"{pad}    ScarLend {name} = {{ 0 }};")
        self._mark_owner(name, "plain")
        self._live_sync(inner, out, pad + "    ")
        self._lends.append(name)
        self._lend_names[stmt.serial] = name
        self._gen_if_stmt(stmt, inner, out, indent + 1, rest, pad + "    ")
        self._lends.pop()
        owners = self._pop_owner_scope()
        if not block_never_falls_through(stmt.then_block):
            self._emit_owner_frees(owners, inner, out, pad + "    ")
        self._live_close(owners, out, pad + "    ")
        out.append(f"{pad}}}")

    def _gen_if_stmt(self, stmt, env, out, indent, rest, pad):
        """La sentencia if: condición, cada rama en su scope, lo que consume una
        sola rama, y el armado en C (partida en sus pasos)."""
        start_if, cond_code = self._if_condition(stmt, env, out, pad)
        cond_code = strip_outer_parens(cond_code)     # if (a == b), no if ((a == b))
        (outer_before, owner_snapshot, live_before, then_ret, else_ret, idx_if,
         owners_before, flags_before, then_env, then_out, then_straight, consumed_by_then,
         live_then, then_flags, then_cond) = self._if_then_branch(
            stmt, env, out, indent, pad, cond_code)
        else_out, else_straight, consumed_by_else, else_env = self._if_else_branch(
            stmt, env, indent, pad, outer_before, owner_snapshot, live_before, then_ret,
            else_ret, then_env, consumed_by_then, then_cond)
        synthetic_else_frees, after_if_frees = self._if_consumptions(
            stmt, out, pad, outer_before, then_ret, else_ret, idx_if, owners_before,
            flags_before, then_env, then_out, then_straight, consumed_by_then,
            then_flags, else_out, else_straight, consumed_by_else, else_env)
        return self._if_close(
            stmt, env, out, pad, start_if, cond_code, live_before, then_ret, else_ret,
            then_out, live_then, else_out, synthetic_else_frees, after_if_frees)

    def _if_condition(self, stmt, env, out, pad):
        """La condición, evaluada una sola vez, con sus temporales liberados
        apenas se calcula."""
        start_if = len(out)
        # La condición se evalúa una sola vez: sus temporales (copias de
        # get(), str frescos) se liberan apenas se calculó el bool.
        self._can_capture_arg_temps = True
        cond_code = self.gen_expr(stmt.cond, env, out, pad)
        self._can_capture_arg_temps = False
        if self.pending_expr_temps:
            c_tmp = self._new_tmp()
            out.append(f"{pad}bool {c_tmp} = ({cond_code});")
            self._flush_pending_expr_temps(out, pad)
            cond_code = c_tmp
        return start_if, cond_code

    def _if_then_branch(self, stmt, env, out, indent, pad, cond_code):
        """La rama then en su scope, con lo que mueve de afuera y los flags que
        nacen en ella."""
        # Una dueña de un scope exterior que una sola rama consume (`if c {
        # push(m) } else { push(x) }`) sigue viva en la otra: se le inyecta el
        # free al final de esa otra rama, si llega a su cierre (si retorna,
        # su return ya la libera). Lo encontró
        # 83_buffer_memory_fifo_reservoir.scar.
        outer_before = self._live_owners_at_return(None)
        owner_snapshot = [dict(f) for f in self.owner_stack]
        live_before = dict(self._live_pub)
        # Una rama que siempre retorna, o que sale con `break`, no llega al
        # código de después del if (lo que movió cuenta después del loop, ver
        # _fin_de_loop).
        then_ret = block_never_falls_through(stmt.then_block)
        else_ret = stmt.else_block is not None and block_never_falls_through(stmt.else_block)
        # Flags de loop que nazcan adentro de una rama (ver abajo).
        idx_if = len(out)
        owners_before = self._current_owners()
        flags_before = set(self._fn_flags)
        out.append(f"{pad}if ({cond_code}) {{")
        then_env = dict(env)
        then_out = []
        self._push_owner_scope()  # then_block es su propio scope léxico
        self.gen_block(stmt.then_block, then_env, then_out, indent + 1)
        then_owners = self._pop_owner_scope()
        then_straight = self._block_is_straight_line(stmt.then_block) and not self._block_always_returns(stmt.then_block)
        outer_after_then = self._live_owners_at_return(None)
        consumed_by_then = {n for n in outer_before if n not in outer_after_then}
        if then_straight:
            # Dueñas locales al then que siguen vivas en su cierre.
            self._emit_owner_frees(then_owners, then_env, then_out, pad + "    ")
        self._live_close(then_owners, then_out, pad + "    ")
        live_then = dict(self._live_pub)
        then_flags = set(self._fn_flags) - flags_before
        # Una variable de afuera que un `break` en esta rama pudo dejar movida
        # pasa a origen "cond:flag" (_fin_de_loop). El else empieza de la foto
        # de antes del if: no puede pisar ese origen.
        then_cond = {}
        for frame, copy in zip(self.owner_stack, owner_snapshot):
            for n, o in frame.items():
                if o.startswith("cond:") and copy.get(n) != o:
                    then_cond[n] = o
        return (outer_before, owner_snapshot, live_before, then_ret, else_ret, idx_if,
                owners_before, flags_before, then_env, then_out, then_straight,
                consumed_by_then, live_then, then_flags, then_cond)

    def _if_else_branch(self, stmt, env, indent, pad, outer_before, owner_snapshot,
                      live_before, then_ret, else_ret, then_env, consumed_by_then,
                      then_cond):
        """La rama else (si hay) en su scope, igual que la then."""
        else_out = []
        else_owners = {}
        else_straight = False
        consumed_by_else = set()
        else_env = then_env
        if stmt.else_block is not None:
            else_env = dict(env)
            # El else ve la propiedad como estaba antes del if, no como la dejó el
            # then: si then movió `l2`, en runtime else no corrió eso y `l2` sigue
            # siendo suya. Se restauran los frames exteriores (los mismos dicts) y
            # al terminar else se reaplican las bajas de then; la rama que no
            # consumió recibe su free sintético más abajo.
            for frame, copy in zip(self.owner_stack, owner_snapshot):
                frame.clear()
                frame.update(copy)
            self._live_pub = dict(live_before)  # Idem para el registro
            self._push_owner_scope()  # else_block, scope propio y separado
            self.gen_block(stmt.else_block, else_env, else_out, indent + 1)
            else_owners = self._pop_owner_scope()
            else_straight = self._block_is_straight_line(stmt.else_block) and not self._block_always_returns(stmt.else_block)
            outer_after_else = self._live_owners_at_return(None)
            consumed_by_else = {n for n in outer_before if n not in outer_after_else}
            if else_straight:
                self._emit_owner_frees(else_owners, else_env, else_out, pad + "    ")
            self._live_close(else_owners, else_out, pad + "    ")
            if else_ret and not then_ret:
                # solo el camino then sigue después del if
                self._restore_owners(consumed_by_else, owner_snapshot)
            if not then_ret:
                for n in consumed_by_then:
                    self._unmark_owner(n, emit=False)
                # El flag nació (o se encendió) antes del if: en el camino else vale lo
                # que la variable era, así que el origen condicional sirve para los dos.
                for n, o in then_cond.items():
                    frame = next((f for f in reversed(self.owner_stack) if n in f), None)
                    if frame is None:
                        continue
                    current = frame[n]
                    if current.startswith("cond:") and current != o and not else_ret:
                        # cada rama tiene su flag: al final de else, el de then toma su valor
                        # y desde ahí manda uno solo
                        else_out.append(f"{pad}    {o[len('cond:'):]} = {current[len('cond:'):]};")
                    frame[n] = o
        elif then_ret:
            # sin else: si then siempre retorna, después del if solo se llega por el
            # camino falso, donde lo que then consumió sigue siendo de esta fn
            self._restore_owners(consumed_by_then, owner_snapshot)
        return else_out, else_straight, consumed_by_else, else_env

    def _if_consumptions(self, stmt, out, pad, outer_before, then_ret, else_ret, idx_if,
                     owners_before, flags_before, then_env, then_out, then_straight,
                     consumed_by_then, then_flags, else_out, else_straight,
                     consumed_by_else, else_env):
        """Lo que consume una sola rama: los flags de loop que nacieron adentro y
        los frees que van en la otra rama o después del if."""
        # Un loop dentro de una rama que mueve y reasigna una variable de afuera
        # le crea un flag que decide su free final. Si la rama no
        # corre, el flag quedaba en false y el valor no se liberaba: antes del
        # if el flag toma lo que la variable era, y una rama que la movió sin
        # loop lo apaga al terminar.
        for flag in [f for f in self._fn_flags if f not in flags_before]:
            n = self._flag_var.get(flag)
            if n is None or n not in outer_before:
                continue
            value = "true" if n in owners_before else "false"
            out.insert(idx_if, f"{pad}{flag} = {value};")
            branches = [(then_out, consumed_by_then, then_ret, flag in then_flags)]
            if stmt.else_block is not None:
                branches.append((else_out, consumed_by_else, else_ret, flag not in then_flags))
            for branch_out, consumed, returns, created in branches:
                if n in consumed and not returns and not created:
                    branch_out.append(f"{pad}    {flag} = false;")
        only_then = consumed_by_then - consumed_by_else
        only_else = consumed_by_else - consumed_by_then
        synthetic_else_frees = {}
        after_if_frees = {}
        if only_else and then_straight and not else_ret:
            self._emit_owner_frees({n: outer_before[n] for n in only_else}, then_env, then_out, pad + "    ")
            self._clear_flags(only_else, then_out, pad + "    ")
        if only_then and not then_ret:
            if stmt.else_block is not None and else_straight:
                self._emit_owner_frees({n: outer_before[n] for n in only_then}, else_env, else_out, pad + "    ")
                self._clear_flags(only_then, else_out, pad + "    ")
            elif stmt.else_block is None:
                # Sin else escrito: si then siempre retorna, se libera después del if
                # sin condición; si no, en un else sintético con solo el free (después
                # del if sería double free cuando then sí la consumió).
                if self._block_always_returns(stmt.then_block):
                    after_if_frees = {n: outer_before[n] for n in only_then}
                else:
                    synthetic_else_frees = {n: outer_before[n] for n in only_then}
        return synthetic_else_frees, after_if_frees

    def _if_close(self, stmt, env, out, pad, start_if, cond_code, live_before, then_ret,
                   else_ret, then_out, live_then, else_out, synthetic_else_frees,
                   after_if_frees):
        """Las vivas y el armado del if en C, con su else y los frees de
        después; y si quedó como una sola sentencia, la marca para un else-if
        plano."""
        # Después del if el registro de vivas puede tener las entradas de
        # cualquiera de los caminos: la reconciliación del statement los iguala
        if then_ret and not else_ret:
            live_end = dict(self._live_pub if stmt.else_block is not None else live_before)
        elif else_ret and not then_ret:
            live_end = dict(live_then)
        else:
            live_end = dict(live_then)
            live_end.update(self._live_pub if stmt.else_block is not None else live_before)
        self._live_pub = live_end
        out.extend(then_out)
        out.append(f"{pad}}}")
        if stmt.else_block is not None:
            simple = self._if_simple
            if simple is not None and simple[0] is else_out and simple[1:] == (0, len(else_out)):
                # `else if` plano: con `else { if ... }` cada eslabón de una cadena
                # anidaba llaves y clang se caía con unos cientos.
                out.append(f"{pad}else")
                out.extend(else_out)
            else:
                out.append(f"{pad}else {{")
                out.extend(else_out)
                out.append(f"{pad}}}")
        elif synthetic_else_frees:
            out.append(f"{pad}else {{")
            self._emit_owner_frees(synthetic_else_frees, env, out, pad + "    ")
            self._clear_flags(synthetic_else_frees, out, pad + "    ")
            out.append(f"{pad}}}")
        if after_if_frees:
            self._emit_owner_frees(after_if_frees, env, out, pad)
            self._clear_flags(after_if_frees, out, pad)
        # Este if quedó como una sola sentencia de C (nada antes de su `if (`
        # ni después de su cierre): el if de afuera puede ponerlo como `else if`
        # plano.
        if out[start_if:start_if + 1] == [f"{pad}if ({cond_code}) {{"] and not after_if_frees:
            # la lista misma, no su id(): un id() liberado se reusa
            self._if_simple = (out, start_if, len(out))
        else:
            self._if_simple = None
        return

    def _assign_shared(self, stmt, name, target_code, expr_code, env, out, pad):
        """`t = otra` con t una variable Chan/Shared/GpuVec, siempre dueña de su referencia (la contó
        su let; un parámetro no se reasigna): el valor
        nuevo pasa a ser propio (_comp_owned) y recién después se suelta la vieja (así `t = t`
        no libera nada)."""
        ctype, _, decref = self._rc_c(self.infer(stmt.target, env))
        code = self._comp_owned(stmt.expr, expr_code, env, out, pad)
        tmp = self._new_tmp()
        out.append(f"{pad}{ctype} {tmp} = {code};")
        self._flush_pending_expr_temps(out, pad)
        out.append(f"{pad}{decref}({target_code});")
        out.append(f"{pad}{target_code} = {tmp};")

    def _gen_assign_stmt(self, stmt, env, out, indent, rest, pad):
        """`X.f = valor`: mientras se genera, X.f cuenta como un lugar que se
        suelta y se pisa (_owned_field_root): lo que el valor se lleve de ahí
        queda vacío antes del free del viejo."""
        path = _field_path(stmt.target) if isinstance(stmt.target, FieldAccess) else None
        if path is None:
            return self._gen_assign_stmt_inner(stmt, env, out, indent, rest, pad)
        self._field_reassign_targets.append(path)
        try:
            return self._gen_assign_stmt_inner(stmt, env, out, indent, rest, pad)
        finally:
            self._field_reassign_targets.pop()

    def _gen_assign_stmt_inner(self, stmt, env, out, indent, rest, pad):
        if isinstance(stmt.target, FieldAccess) and self._target_through_index(stmt.target):
            # `v[i].campo = x`: el checker
            # solo lo deja con un campo de números o bool. El valor va primero a un
            # temporal y recién después se calcula la dirección del elemento: si
            # el valor agrandara el Vec, una dirección calculada antes quedaría
            # apuntando al buffer viejo.
            field_ty = self.infer(stmt.target, env)
            expr_code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=field_ty)
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(field_ty)} {tmp} = {expr_code};")
            target_code = self.gen_expr(stmt.target, env, out, pad)
            out.append(f"{pad}{target_code} = {tmp};")
            self._flush_pending_expr_temps(out, pad)
            return
        if getattr(stmt, "_reassigns_slice", False):
            # `p = w[c..d]` con `let mut p = v[a..b]` (slices.py, 2.5a): un pedazo
            # no es dueño de nada (cap = 0), así que no se suelta lo que miraba ni
            # se anota como dueño lo nuevo: solo cambia qué mira
            target_code = self.gen_expr(stmt.target, env, out, pad)
            expr_code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=env.get(stmt.target.name))
            out.append(f"{pad}{target_code} = {expr_code};")
            self._flush_pending_expr_temps(out, pad)
            return
        root = self._assign_root(stmt.target)
        if root.name not in env:
            raise CodegenError(tr(f"undeclared variable: {root.name}",
                f"variable no declarada: {root.name}"))
        target_code = self.gen_expr(stmt.target, env, out, pad)
        # El tipo del destino se pasa como esperado: `c = None` con
        # c: Option<Chan<i32>> tiene que ser Option_Chan_i32_None(), no el
        # Option<i32> por defecto.
        root_for_expected = self._assign_root(stmt.target)
        expected_ty_for_expr = env.get(root_for_expected.name) if isinstance(stmt.target, Ident) else None
        if isinstance(stmt.target, FieldAccess):
            # también un campo: `l.items = vec_new()` es Vec<str> si el campo lo
            # es
            expected_ty_for_expr = self.infer(stmt.target, env)
        expr_code = self.gen_expr(stmt.expr, env, out, pad, expected_ty=expected_ty_for_expr)
        # Un str dueño de su valor actual: el valor viejo se libera antes de
        # pisarlo, pero después de evaluar el nuevo (`linea = linea + "]"`
        # todavía lo lee), así que el valor nuevo va primero a un temporal. No
        # se vuelve a marcar: la entrada ya está en el frame del let, y
        # marcarla acá la ataría al frame de un loop/if anidado.
        root_ty = env.get(root.name)
        if (
            isinstance(stmt.target, Ident)
            and root_ty is not None
            and root_ty.name in RC_MARKS
        ):
            return self._assign_shared(stmt, root.name, target_code, expr_code, env, out, pad)
        if (
            isinstance(stmt.target, Ident)
            and root_ty is not None
            and root_ty.name == "str"
            and not self._is_owner(root.name)
            and (root.name in self._str_mut_promoted or root.name in self._unmarked)
            and self._decl_frame_of(root.name) is not None
            and self._decl_frame_of(root.name) < len(self.owner_stack)
        ):
            # Un str que es o fue dueña (y se movió a un struct, un Vec, una
            # task...): asignarle algo la vuelve dueña en el frame donde nació,
            # copiando si el valor no es nuevo. Si no, quedaba apuntando
            # a un literal o a un str ajeno, y el free de la otra rama de un if lo
            # liberaba.
            if not self._let_creates_fresh_owner(stmt.expr, mark_generic_new(stmt.expr), env):
                self.needs_str_concat = True
                expr_code = f'scar_str_concat({expr_code}, "")'
            out.append(f"{pad}{target_code} = {expr_code};")
            self._flush_pending_expr_temps(out, pad)
            self.owner_stack[self._decl_frame_of(root.name)][root.name] = "plain"
            return
        if (
            isinstance(stmt.target, Ident)
            and root_ty is not None
            and root_ty.name == "str"
            and self._is_owner(root.name)
        ):
            # Un valor que no es nuevo (un literal, otra variable) se copia: la
            # variable tiene que ser dueña de lo que apunta, o su próximo free
            # libera un literal o un buffer ajeno.
            if not self._let_creates_fresh_owner(stmt.expr, mark_generic_new(stmt.expr), env):
                self.needs_str_concat = True
                expr_code = f'scar_str_concat({expr_code}, "")'
            tmp = self._new_tmp()
            out.append(f"{pad}const char* {tmp} = {expr_code};")
            self._flush_pending_expr_temps(out, pad)
            origin = self._owner_origin(root.name) or "plain"
            if origin.startswith("cond:"):
                # dueña solo si su flag lo dice (un break pudo haberla movido); el
                # valor nuevo sí es suyo
                flag = origin[len("cond:"):]
                out.append(f"{pad}if ({flag}) {{ scar_free((char*){target_code}); }}")
                out.append(f"{pad}{target_code} = {tmp};")
                out.append(f"{pad}{flag} = true;")
                return
            out.append(f"{pad}scar_free((char*){target_code});")
            out.append(f"{pad}{target_code} = {tmp};")
            return
        # `a = b` con Vec/Map/struct: se libera el valor viejo de `a` (después
        # de evaluar el nuevo, que puede leerlo: `cuerpo = f(cuerpo)`) y, si b
        # es dueña, la propiedad pasa a `a` (_note_owner_transfer). Si no, las
        # dos liberaban el mismo buffer y el viejo de `a` se perdía.
        if (
            isinstance(stmt.target, Ident)
            and root_ty is not None
            and root_ty.name != "str"
            and self._is_ownable_type(root_ty)
        ):
            return self._assign_to_owner(
                stmt, env, out, pad, root, target_code, expr_code, root_ty)
        if isinstance(stmt.target, FieldAccess):
            if self._gen_field_assign_move(stmt, target_code, expr_code, env, out, pad):
                return
        out.append(f"{pad}{target_code} = {expr_code};")
        self._flush_pending_expr_temps(out, pad)
        return

    def _emit_enum_takes_now(self, expr, ty, env, out, pad):
        """Vacía ya las casillas de los datos de enum que la derecha se llevó
        (los takes ("payload", casilla, vacío) de _let_enum_payload), en vez de al
        final de la sentencia. Va después de evaluar el valor nuevo y antes de
        soltar el viejo: en `actual = a`, con `a` una vista de adentro de
        `actual` (paso 2c), la casilla de `a` tiene que quedar vacía en el valor
        viejo antes de soltarlo, o se soltaría `a` con él."""
        if (isinstance(expr, FieldAccess) and isinstance(expr.obj, Ident)
                and isinstance(self._opt_payload_of.get(expr.obj.name), tuple)):
            # `actual = n.sig`, con n una vista de adentro de `actual`: el campo
            # se vacía en n ya, antes de soltar el valor viejo (que suelta a n)
            if self._try_neutralize_extracted_field(expr, ty, env, out, pad):
                self._neutralized_early.add(id(expr))
        now = [t for t in self._pending_takes if isinstance(t, tuple)]
        if isinstance(expr, Ident) and isinstance(self._opt_payload_of.get(expr.name), tuple):
            # `actual = a`: lo anotaría _note_owner_transfer, ya tarde
            now.append(self._opt_payload_of[expr.name])
            self._taken_early.add(expr.name)
        if not now:
            return
        for t in dict.fromkeys(now):
            self._emit_take(t, out, pad)
        self._pending_takes = [t for t in self._pending_takes if not isinstance(t, tuple)]

    def _assign_to_owner(self, stmt, env, out, pad, root, target_code, expr_code, root_ty):
        """Asignar a una variable dueña (str, struct, Vec, Map, Option...): soltar
        el valor viejo, tomar el nuevo y dejar el registro de propiedad al día."""
        if self._is_owner(root.name):
            origin = self._owner_origin(root.name)
            assert origin is not None, f"'{root.name}' es dueña sin origen"
            c_ty = self.c_type(root_ty)
            if root_ty.name in ("Option", "Result") and not self._transferable_value(stmt.expr, env, origin):
                # `t = p` con un Option y p un valor que no es de nadie acá (un
                # parámetro): t recibe una copia propia, como un str.
                expr_code = self._clone_value_expr(root_ty, expr_code)
            tmp = self._new_tmp()
            out.append(f"{pad}{c_ty} {tmp} = {expr_code};")
            self._flush_pending_expr_temps(out, pad)
            self._emit_enum_takes_now(stmt.expr, root_ty, env, out, pad)
            # La derecha se llevó el valor viejo (2.7, tipos recursivos): `c =
            # Nodo { v: i, sig: Some(c) }` o `c = agregar(c, i)`. Con una dueña de
            # flag (origen "cond:"), mover su valor no la desmarca: deja el flag
            # para apagar al final de la sentencia (_note_owner_transfer). Si el
            # flag está en esa lista, el valor viejo ya es parte del nuevo: no se
            # suelta (sería soltar lo que el nuevo usa) y el flag no se apaga (la
            # dueña sí es dueña del valor nuevo). Sin flag, la transferencia ya
            # desmarcó a la dueña y esto ni se llama (rama de abajo).
            flag_target = origin[len("cond:"):] if origin.startswith("cond:") else None
            carried_old = (flag_target is not None
                                 and flag_target in self._pending_flag_clears)
            if carried_old:
                self._pending_flag_clears = [
                    f for f in self._pending_flag_clears if f != flag_target]
            # Un Vec o un Map que la fn devuelve tal cual (`v.set(..); return v`)
            # vuelve con el mismo buffer: se compara. Un struct o enum, nunca (ver
            # _same_object_cond): si la derecha se llevó el valor viejo, ya cayó en
            # carried_old o la dueña quedó desmarcada.
            same = self._same_object_cond(root_ty, target_code, tmp)
            if carried_old:
                pass
            elif same is not None:
                out.append(f"{pad}if (!({same})) {{")
                self._emit_owner_frees({root.name: origin}, env, out, pad + "    ")
                out.append(f"{pad}}}")
            else:
                self._emit_owner_frees({root.name: origin}, env, out, pad)
            out.append(f"{pad}{target_code} = {tmp};")
            if origin and origin.startswith("cond:"):
                # El valor nuevo es de esta fn; con un flag de break, lo mismo (ver
                # _fin_de_loop).
                out.append(f"{pad}{origin[len('cond:'):]} = true;")
        else:
            # El destino no es dueño ahora (se movió antes, p. ej. como argumento)
            # y esto lo trae de vuelta (`cuerpo = chequeo.cuerpo`): no hay valor
            # viejo que liberar.
            #
            # Salvo dentro de un loop: el cuerpo se genera una vez y corre N
            # vueltas, así que desde la segunda sí hay un valor viejo (el de la
            # vuelta anterior). Un flag de loop, que solo runtime conoce, lo
            # distingue: falso en la primera vuelta, verdadero después (
            # también para Vec/Map: `v = duplicar(v)`).
            #
            # Un Option o Result es dueño de lo que lleva, como los demás: `w = f(w)`
            # lo mueve a la fn y lo trae de vuelta. Lo que no es de nadie acá
            # (`t = p`, un parámetro prestado) entra como copia propia, igual que
            # cuando el destino ya es dueño.
            wrapper = root_ty.name in ("Option", "Result")
            origin = "anidado" if self._is_nested(root_ty) else "plain"
            if (wrapper and self._decl_frame_of(root.name) is not None
                    and not self._transferable_value(stmt.expr, env, origin)):
                expr_code = self._clone_value_expr(root_ty, expr_code)
            loop_frame = self._loop_frames[-1] if self._loop_frames else None
            # Salvo que el valor viejo sea un argumento Vec/Map de la propia
            # llamada (`v = f(..., v, ...)`): la fn ya lo liberó al cerrar su
            # scope, y liberarlo acá sería double free.
            vecmap_already_freed_by_callee = root_ty.name in (VEC_MARK, MAP_MARK) and (
                self._is_vecmap_consumed_by_call(stmt.expr, root.name)
            )
            use_loop_flag = (
                loop_frame is not None
                and (self._is_compound(root_ty.name) or root_ty.name in (VEC_MARK, MAP_MARK)
                     or wrapper)
                and self._decl_frame_of(root.name) is not None
                and not vecmap_already_freed_by_callee
            )
            if use_loop_flag:
                # un solo flag por variable en loops anidados
                flag = self._loop_flag(root.name) or loop_frame["flags"].get(root.name)
                if flag is None:
                    flag = self._new_tmp()
                    loop_frame["flags"][root.name] = flag
                    # Se declara antes del loop, en el `out` de afuera del cuerpo, en
                    # false: todavía no corrió ninguna vuelta.
                    loop_frame["out"].insert(
                        loop_frame["idx"],
                        f'{loop_frame["pad"]}bool {flag} = false;',
                    )
                # El valor nuevo va a un temporal antes de tocar el destino: puede
                # leer el viejo (`m = entrenar(m, ...)?`).
                c_ty = self.c_type(root_ty)
                tmp = self._new_tmp()
                out.append(f"{pad}{c_ty} {tmp} = {expr_code};")
                self._flush_pending_expr_temps(out, pad)
                self._emit_enum_takes_now(stmt.expr, root_ty, env, out, pad)
                # La derecha se llevó el valor viejo (2.7, tipos recursivos): `c =
                # Nodo { v: i, sig: Some(c) }` o `c = agregar(c, i)` en un loop.
                # Moverlo desmarcó al destino (por eso se llega acá) y dejó su flag
                # para apagar al final de la sentencia. El valor viejo ya es parte
                # del nuevo: no se suelta (soltarlo dejaba al nuevo apuntando a un
                # bloque libre) y el flag no se apaga (el destino es dueño del
                # nuevo, que se suelta al final del scope).
                carried_old = flag in self._pending_flag_clears
                if carried_old:
                    self._pending_flag_clears = [
                        f for f in self._pending_flag_clears if f != flag]
                elif root_ty.name in (VEC_MARK, MAP_MARK):
                    # Una fn que muta in-place y devuelve el mismo Vec/Map (`v.set(...);
                    # return v`) deja el mismo buffer de los dos lados: se libera solo si
                    # cambió. Vec es por valor (se compara .data); Map es un puntero.
                    if root_ty.name == VEC_MARK:
                        out.append(
                            f"{pad}if ({flag} && (void*){target_code}.data != (void*){tmp}.data) {{"
                        )
                    else:
                        out.append(f"{pad}if ({flag} && (void*){target_code} != (void*){tmp}) {{")
                else:
                    # Un struct o enum: la derecha nunca es el valor viejo (ver
                    # _same_object_cond), así que `same` es None y se suelta si es dueña.
                    same = self._same_object_cond(root_ty, target_code, tmp)
                    if same is not None:
                        out.append(f"{pad}if ({flag} && !({same})) {{")
                    else:
                        out.append(f"{pad}if ({flag}) {{")
                if not carried_old:
                    self._emit_owner_frees({root.name: origin}, env, out, pad + "    ")
                    out.append(f"{pad}}}")
                out.append(f"{pad}{target_code} = {tmp};")
                out.append(f"{pad}{flag} = true;")
                # Origen "cond:<flag>": el mismo flag protege el free final del scope
                # (o de un return). Si el loop no corrió, la variable sigue siendo el
                # alias original y no se libera.
                frame = self._decl_frame_of(root.name)
                if wrapper:
                    self._cond_base[flag] = origin
                self.owner_stack[frame][root.name] = f"cond:{flag}"
                if not self._try_neutralize_extracted_field(stmt.expr, root_ty, env, out, pad):
                    self._note_owner_transfer(stmt.expr, root_ty)
                return
            out.append(f"{pad}{target_code} = {expr_code};")
            self._flush_pending_expr_temps(out, pad)
            # El valor recién adquirido es fresco: el destino vuelve a ser dueño en
            # el frame donde nació (_decl_frame_of), nunca en el más interno (un
            # alias reasignado en un if dentro de un loop se liberaría en cada
            # vuelta). Struct, Vec y Map son "plain" ({T}_free decide malloc
            # o arena por el encabezado).
            if root_ty.name in (VEC_MARK, MAP_MARK):
                frame = self._decl_frame_of(root.name)
                if frame is not None:
                    self.owner_stack[frame][root.name] = "plain"
            elif self._is_compound(root_ty.name) or wrapper:
                frame = self._decl_frame_of(root.name)
                if frame is not None:
                    self.owner_stack[frame][root.name] = origin
        # En los dos casos: si el valor nuevo es otra dueña viva (`cuerpo =
        # recortado`) o un campo de una (`cuerpo = chequeo.cuerpo`), se le saca
        # la propiedad, o su free libera lo que el destino acaba de heredar. Un
        # campo se vacía en su struct (_try_neutralize_extracted_field), que
        # sigue liberando el resto.
        if not self._try_neutralize_extracted_field(stmt.expr, root_ty, env, out, pad):
            self._note_owner_transfer(stmt.expr, root_ty)
        return

    def _gen_while_stmt(self, stmt, env, out, indent, rest, pad):
        # El safepoint de cancelación de la task está en el back-edge. Sin
        # tasks no se emite. Se revisa cada 256 vueltas, no en cada una: el
        # atomic_load por vuelta impedía que gcc desenrollara el loop, y la cancelación ya es "pronto", no "ya". El contador es un
        # temporal por loop.
        #
        # El frame de loop se empuja antes de emitir nada: `idx` es dónde, en
        # el `out` de afuera, se declaran los flags de las reasignaciones del
        # cuerpo. Se saca al final aunque no tenga flags.
        self._loop_frames.append({"idx": len(out), "pad": pad, "out": out, "flags": {},
                                 "depth": len(self.owner_stack), "owners": self._current_owners()})
        self._owners_with_flag(stmt)
        sp_tmp = self._new_tmp() if self.has_tasks and not self._gpu_now else None
        if sp_tmp:
            out.append(f"{pad}uint32_t {sp_tmp} = 0;")
        # La condición se genera aparte. Si necesita sentencias previas
        # (temporales de get(), str frescos...), no pueden ir antes del
        # `while (...)` (correrían una vez): el bucle pasa a `while (1) {
        # previas; bool c = cond; liberar; if (!c) break; ... }`, y `continue`
        # recalcula la condición.
        cond_pre = []
        if self._gpu_now:
            # la condición corre otra vez después del cuerpo: su error es de esta sentencia
            cond_pre.append(f"{pad}    {self._gpu_line_c(stmt)}")
        self._can_capture_arg_temps = True
        cond_code = strip_outer_parens(self.gen_expr(stmt.cond, env, cond_pre, pad + "    "))
        self._can_capture_arg_temps = False
        if self._frame_now:
            # la condición corre otra vez después del cuerpo: su panic es de esta sentencia
            at = f"SCAR_AT({getattr(stmt, 'line', 0) or 0})"
            if cond_pre or self.pending_expr_temps:
                cond_pre.insert(0, f"{pad}    {at};")
            else:
                cond_code = f"({at}, {cond_code})"
        if cond_pre or self.pending_expr_temps:
            out.append(f"{pad}while (1) {{")
            out.extend(cond_pre)
            c_tmp = self._new_tmp()
            out.append(f"{pad}    bool {c_tmp} = ({cond_code});")
            self._flush_pending_expr_temps(out, pad + "    ")
            out.append(f"{pad}    if (!{c_tmp}) break;")
        else:
            out.append(f"{pad}while ({cond_code}) {{")
        body_out = []
        if self.has_tasks and not self._gpu_now:   # una gpu fn no es de ninguna tarea: corre en los hilos del launch
            body_out.append(
                f"{pad}    if (({sp_tmp}++ & 0xFFu) == 0) scar_safepoint();"
            )
        body_env = dict(env)
        self._loop_body(stmt.body, body_env, body_out, indent, pad)
        out.extend(body_out)
        out.append(f"{pad}}}")
        self._loop_end(self._loop_frames.pop())
        return

    def _gen_for_stmt(self, stmt, env, out, indent, rest, pad):
        start_ty = self.infer(stmt.start, env)
        end_ty = self.infer(stmt.end, env)
        if not (start_ty.is_integer() and end_ty.is_integer()):
            raise CodegenError(
                tr(f"the 'for' range must be of integers, got "
                f"{start_ty}..{end_ty}",
                    f"el rango de 'for' debe ser de enteros, se dio "
                f"{start_ty}..{end_ty}")
            )
        # i32..i32 da una variable i32; con un extremo i64, i64.
        var_ty = numeric_result(start_ty, end_ty)
        var_c = self.c_type(var_ty)
        var = stmt.var
        # Mismo frame de loop que WhileStmt.
        self._loop_frames.append({"idx": len(out), "pad": pad, "out": out, "flags": {},
                                 "depth": len(self.owner_stack), "owners": self._current_owners()})
        self._owners_with_flag(stmt)
        # El rango se evalúa una vez, como `range(start, end)` del intérprete:
        # `for i in 0..v.len()` con un cuerpo que empuja en v no puede cambiar
        # las vueltas.
        self._can_capture_arg_temps = True
        start_code = self.gen_expr(stmt.start, env, out, pad)
        end_code = self.gen_expr(stmt.end, env, out, pad)
        self._can_capture_arg_temps = False
        bound_tmp = self._new_tmp()
        out.append(f"{pad}{var_c} {bound_tmp}_start = {start_code};")
        out.append(f"{pad}{var_c} {bound_tmp}_end = {end_code};")
        self._flush_pending_expr_temps(out, pad)
        start_code, end_code = f"{bound_tmp}_start", f"{bound_tmp}_end"
        # Mismo safepoint que WhileStmt, con `var` como contador (el AND sobre
        # un int32_t negativo está definido; la fase no importa).
        out.append(
            f"{pad}for ({var_c} {var} = {start_code}; {var} < {end_code}; "
            f"{var}++) {{"
        )
        inner_env = dict(env)
        inner_env[var] = var_ty
        body_out = []
        if self.has_tasks and not self._gpu_now:   # una gpu fn no es de ninguna tarea: corre en los hilos del launch
            body_out.append(
                f"{pad}    if (({var} & 0xFF) == 0) scar_safepoint();"
            )
        self._loop_body(stmt.body, inner_env, body_out, indent, pad)
        out.extend(body_out)
        out.append(f"{pad}}}")
        self._loop_end(self._loop_frames.pop())
        return

    def _loop_body(self, body, body_env, body_out, indent, pad):
        """El cuerpo de un while o un for en su propio scope. Las dueñas locales
        al cuerpo mueren en cada vuelta, antes de volver a evaluar la condición
        (si el cuerpo siempre retorna, cada return ya liberó)."""
        self._push_owner_scope()
        self.gen_block(body, body_env, body_out, indent + 1)
        body_owners = self._pop_owner_scope()
        if (self._block_is_straight_line(body)
                and not self._block_always_returns(body)):
            self._emit_owner_frees(body_owners, body_env, body_out, pad + "    ")
        self._live_close(body_owners, body_out, pad + "    ")

    def gen_block(self, block, env, out, indent):
        self._gen_stmts_shadow_safe(block.stmts, env, out, indent)

    def _let_from_param_returning_call(self, stmt, ty) -> bool:
        """`let r = f(..., a, ...)` donde f devuelve siempre su parámetro k
        (fresh_owned.py) y el argumento k es una variable o un campo. r es el
        mismo objeto que a:
          - struct (se recibe prestado): r es un alias de a, anotado en
            _alias_root para que un `return r` no libere a;
          - Vec/Map (se mueven a la llamada): el buffer vuelve, y r es su
            dueña.
        True si aplicó (el llamador no hace nada más)."""
        expr = stmt.expr
        if not (isinstance(expr, Call) and isinstance(expr.callee, Ident)):
            return False
        own = self.fn_ownership.get(expr.callee.name)
        k = own.ret_param if own is not None else None
        if k is None or k >= len(expr.args):
            return False
        if ty.name in (VEC_MARK, MAP_MARK):
            self._mark_owner(stmt.name, "plain")
            return True
        if self._is_compound(ty.name):
            root_name = self._ident_root_name(expr.args[k])
            if root_name is None:
                return False
            self._alias_root[stmt.name] = self._resolve_alias_root(root_name)
            return True
        return False

    def _gen_stmts_shadow_safe(self, stmts, env, out, indent, declared_init=None):
        """Genera un bloque recto donde un `let` puede redeclarar un nombre del
        mismo bloque (el checker y el intérprete lo aceptan; en C sería
        "redefinition"). No se renombran variables: desde el `let` que
        redeclara, el resto del bloque va en un `{}` propio (con su frame de
        owner_stack y sus free antes de cerrar), y el sombreado de C hace el
        resto. Cada nueva redeclaración anida otro `{}`.

        Límite conocido: los análisis por nombre sobre `rest`
        (_block_reassigns_via_concat) no saben que un `let` posterior
        sombrea; ningún programa del repo lo ejercita."""
        pad = "    " * indent
        declared = set(declared_init or ())
        n = len(stmts)
        self._live_sync(env, out, pad)  # Nacidas al abrir el bloque (while let, for)
        for i, stmt in enumerate(stmts):
            if isinstance(stmt, LetStmt) and stmt.name in declared:
                sub_stmts = stmts[i:]
                sub_block = _ShadowSubBlock(sub_stmts)
                name = stmt.name
                # El valor viejo de `name` se copia a un temporal antes de abrir el
                # scope nuevo:
                #  1. `let x = x + 1`: dentro de `T x = <rhs>;` la `x` de C ya es la
                #     nueva, sin inicializar; el lado derecho lee el temporal
                #     (self._shadow_rhs).
                #  2. La dueña vieja pasa a llamarse como el temporal, visible desde
                #     los scopes hijos: un `return` de adentro junta los frames por
                #     nombre y si no la perdía.
                old_ty = env.get(name)
                rhs_uses_old = _expr_mentions_name(stmt.expr, name)
                old_is_owner = any(name in frame for frame in self.owner_stack)
                shadow_tmp = None
                if old_ty is not None and (rhs_uses_old or old_is_owner):
                    shadow_tmp = f"__scar_shadow_{name}_{self._new_tmp()[len('__scar_tmp'):]}"
                    # lo prestado por puntero (un Vec, o un compuesto por valor) se lee
                    # como en cualquier otro lado (_gen_ident)
                    c_old = f"(*{name})" if self._is_current_borrowed_vec(name) else name
                    out.append(f"{pad}{self.c_type(old_ty)} {shadow_tmp} = {c_old};")
                    env[shadow_tmp] = old_ty
                    if old_is_owner:
                        # La dueña vieja pasa al temporal (_handoff_shadowed_owner): su
                        # entrada del registro apuntaba a la variable vieja, que desde el `{` de
                        # abajo queda tapada.
                        for frame in reversed(self.owner_stack):
                            if name in frame:
                                prev_vo = self._live_out
                                self._live_out = (out, pad)
                                self._live_immediate_drop(frame, name)
                                self._live_out = prev_vo
                                break
                inner_env = dict(env)
                out.append(f"{pad}{{")
                self._push_owner_scope()
                # El `let` que redeclara va primero y aparte: su lado derecho todavía
                # ve el valor viejo, registrado con su nombre (la nueva se registra
                # después), así que si lo consume (`let v = pasar(v)`) la transferencia
                # lo encuentra y el temporal no hereda nada.
                if shadow_tmp is not None and rhs_uses_old:
                    self._shadow_rhs[name] = shadow_tmp
                try:
                    self.gen_stmt(stmt, inner_env, out, indent + 1, rest=sub_stmts[1:])
                finally:
                    self._shadow_rhs.pop(name, None)
                if shadow_tmp is not None:
                    self._handoff_shadowed_owner(name, shadow_tmp)
                self._gen_stmts_shadow_safe(sub_stmts[1:], inner_env, out, indent + 1,
                                            declared_init={name})
                sub_owners = self._pop_owner_scope()
                if (self._block_is_straight_line(sub_block)
                        and not self._block_always_returns(sub_block)):
                    # Si todo camino de este `{}` termina en un `return`, ese return ya
                    # liberó: el free acá sería código muerto.
                    self._emit_owner_frees(sub_owners, inner_env, out, pad + "    ")
                self._live_close(sub_owners, out, pad + "    ")
                out.append(f"{pad}}}")
                return
            if isinstance(stmt, LetStmt) and stmt.name in env:
                # Sombreado entre bloques: el nombre viene de un bloque de afuera (C lo
                # permite sin `{}` propio), con los mismos dos problemas.
                declared.add(stmt.name)
                self._gen_cross_block_shadow_let(stmt, env, out, indent, rest=stmts[i + 1:])
                continue
            if isinstance(stmt, LetStmt):
                declared.add(stmt.name)
            self.gen_stmt(stmt, env, out, indent, rest=stmts[i + 1:])

    def _gen_cross_block_shadow_let(self, stmt, env, out, indent, rest):
        """`let x = ...` dentro de un bloque cuando hay una `x` visible de un
        bloque de afuera:
          - si el lado derecho lee la `x` vieja, se copia antes a un temporal
            y el lado derecho lee de ahí;
          - si la `x` vieja es dueña en un frame de afuera, un `return` desde
            adentro la libera a través del temporal (_shadow_free_alias). A
            diferencia del mismo bloque, la dueña no se renombra: al cerrar
            el bloque la `x` de afuera vuelve a ser visible."""
        pad = "    " * indent
        name = stmt.name
        old_ty = env.get(name)
        rhs_uses_old = _expr_mentions_name(stmt.expr, name)
        cur = len(self.owner_stack) - 1
        owner_idx = None
        for idx in range(cur - 1, -1, -1):
            if name in self.owner_stack[idx]:
                owner_idx = idx
                break
        if old_ty is None or (not rhs_uses_old and owner_idx is None):
            self.gen_stmt(stmt, env, out, indent, rest=rest)
            return
        shadow_tmp = f"__scar_shadow_{name}_{self._new_tmp()[len('__scar_tmp'):]}"
        c_old = f"(*{name})" if self._is_current_borrowed_vec(name) else name
        out.append(f"{pad}{self.c_type(old_ty)} {shadow_tmp} = {c_old};")
        env[shadow_tmp] = old_ty
        if rhs_uses_old:
            self._shadow_rhs[name] = shadow_tmp
        try:
            self.gen_stmt(stmt, env, out, indent, rest=rest)
        finally:
            self._shadow_rhs.pop(name, None)
        # Solo si la dueña vieja sigue viva (el lado derecho pudo consumirla).
        if owner_idx is not None and name in self.owner_stack[owner_idx]:
            self._shadow_free_alias[(owner_idx, name)] = (shadow_tmp, cur)

    # ---- funciones y programa ----

    def _is_leaf(self, decl):
        """¿Puede esta fn saltarse la revisión de pila y el safepoint de prólogo?
        Sí, si no está en ningún ciclo de llamadas (no puede recursar, directa ni
        indirectamente): entonces cada llamada termina en un número acotado de
        pasos salvo por sus loops, que traen su propio safepoint, y por las fn
        que llama, que traen el suyo si lo necesitan. Las que llaman a algo que
        no se sabe qué es (una fn recibida como valor) o lanzan tareas, se
        quedan con el prólogo. (Medido en ajedrez-scar: el prólogo era casi la
        mitad de las instrucciones del motor.)"""
        cache = self.__dict__.setdefault("_leaf_fns", {})
        if not cache:
            self._compute_leaves(cache)
        return cache.get(decl.name, False)

    def _compute_leaves(self, cache):
        from parser import Call, MethodCall, Ident, FnDecl as _Fn
        fns = [it for it in self.program.items if isinstance(it, _Fn) and not it.is_task]
        names = {f.name for f in fns}
        edges = {}
        doubtful = set()
        builtin = self._builtin_names()
        methods = self._builtin_methods()
        for f in fns:
            targets = set()
            stack = [f.body]
            while stack:
                n = stack.pop()
                if isinstance(n, (list, tuple)):
                    stack.extend(n)
                    continue
                if not hasattr(n, "__dict__"):
                    continue
                name = type(n).__name__
                if name.startswith(("Spawn", "Lambda", "Closure")):
                    doubtful.add(f.name)
                if isinstance(n, Ident) and n.name in names:
                    # una llamada, o la fn pasada como valor: arista igual
                    targets.add(n.name)
                if isinstance(n, Call) and not isinstance(n.callee, Ident):
                    doubtful.add(f.name)
                if isinstance(n, Call) and isinstance(n.callee, Ident):
                    c = n.callee.name
                    if c not in names and c not in builtin and c not in self.fn_sigs:
                        doubtful.add(f.name)
                if isinstance(n, MethodCall):
                    if n.method not in methods:
                        doubtful.add(f.name)
                for v in n.__dict__.values():
                    if isinstance(v, (list, tuple)) or hasattr(v, "__dict__"):
                        stack.append(v)
            edges[f.name] = targets
        # en un ciclo: se alcanza a sí misma
        for f in fns:
            if f.name in doubtful:
                cache[f.name] = False
                continue
            seen = set()
            stack = list(edges[f.name])
            cycle = False
            while stack:
                x = stack.pop()
                if x == f.name:
                    cycle = True
                    break
                if x in seen:
                    continue
                seen.add(x)
                stack.extend(edges.get(x, ()))
            cache[f.name] = not cycle

    def _builtin_names(self):
        from type_checker import BUILTIN_NAMES
        return BUILTIN_NAMES

    def _builtin_methods(self):
        return {"len", "push", "pop", "clear", "contains", "get", "set", "insert", "remove",
                "keys", "values", "trim", "split", "starts_with", "ends_with", "find", "replace",
                "to_upper", "to_lower", "is_empty", "slice", "chars", "bytes", "byte_at"}

    def _gpu_line_c(self, stmt):
        """En una gpu fn, la sentencia que corre: lo que dice un panic de un launch (gpu_launch.c),
        como el intérprete (la de más adentro, y su archivo si no es el principal)."""
        file = getattr(stmt, "source_file", None)
        file_c = literal_c(os.path.basename(file)) if file else "NULL"
        return f"scar_gpul.line = {getattr(stmt, 'line', 0) or 0}; scar_gpul.file = {file_c};"

    def gen_fn(self, decl: FnDecl):
        if decl.is_gpu:
            # su C para la CPU usa el runtime de la gpu (gpu_launch.c: dónde fue un panic, las divisiones),
            # también si solo la llama una fn y nadie abre una Gpu. Acá y no al registrarla: los tipos que
            # trae se arman ya sabiendo si hay tareas (su panic es otro)
            self._gpu_c_type()
        prev_gpu, self._gpu_now = self._gpu_now, decl.is_gpu
        # una gpu fn no: su cuerpo también va a la tarjeta, y un panic suyo lo dice el launch
        prev_frame, self._frame_now = self._frame_now, not decl.is_gpu and not getattr(decl, "hidden_frame", False)
        prev_lines, self._frame_lines = self._frame_lines, []
        try:
            return self._gen_fn(decl)
        finally:
            self._gpu_now = prev_gpu
            self._frame_now = prev_frame
            self._frame_lines = prev_lines

    def _may_panic(self, decl, out):
        """Si el C de la fn puede terminar en un panic: llama a algo que no está en la lista de lo que
        nunca falla (las cuentas de C y de math_f32.c, min y max, los constructores de structs, que
        arman un valor sin pedir memoria). Las cuentas de enteros revisadas (scar_iadd...), los índices,
        las otras fns y los panic son llamadas. main y las tasks siempre tienen su marco: empiezan la cadena."""
        if decl.is_task or decl.name == "main" or getattr(decl, "is_main_result", False):
            return True
        return any(self._calls_may_panic(ln) for ln in out)

    def _needed_lines(self, out, dst="__scar_fr.line"):
        """(Ver abajo.) Si lo único que puede llevar a un panic en el tramo de una sentencia son índices y
        cuentas de enteros, la línea no se escribe al empezar: cada una de esas llamadas la escribe en
        `dst` solo camino del panic (SCAR_L_IN, tls.c)."""
        marks = [k for k, ln in enumerate(out) if _SCAR_AT_LINE.match(ln)]
        new = list(out)
        drop = set()
        for n, k in enumerate(marks):
            end = marks[n + 1] if n + 1 < len(marks) else len(out)
            line = int(_SCAR_AT_LINE.match(out[k]).group(1))
            if not any(self._calls_may_panic(out[j]) for j in range(k + 1, end)):
                drop.add(k)
                continue
            wrapped = [_wrap_line_calls(out[j], line, dst) for j in range(k + 1, end)]
            if all(ok for _, ok in wrapped) and not any(
                    self._calls_may_panic(_strip_wrapped(text)) for text, _ in wrapped):
                for j, (text, _) in zip(range(k + 1, end), wrapped):
                    new[j] = text
                drop.add(k)
        return [ln for k, ln in enumerate(new) if k not in drop]

    def _needed_lines_plain(self, out):
        """Una sentencia deja su línea solo si hasta la sentencia siguiente hay algo que puede terminar
        en un panic o llamar a otra fn (_may_panic): en una cuenta de f32 nadie la va a leer, y en un
        loop de píxeles esa escritura se nota."""
        marks = [k for k, ln in enumerate(out) if _SCAR_AT_LINE.match(ln)]
        drop = set()
        for n, k in enumerate(marks):
            end = marks[n + 1] if n + 1 < len(marks) else len(out)
            if not any(self._calls_may_panic(out[j]) for j in range(k + 1, end)):
                drop.add(k)
        return [ln for k, ln in enumerate(out) if k not in drop]

    def _calls_may_panic(self, line):
        ctors = getattr(self, "_struct_ctor_names", None)
        if ctors is None:
            ctors = self._struct_ctor_names = {f"{n}_new" for n in self.structs}
        if _SCAR_AT_CALL.search(line) and not _SCAR_AT_LINE.match(line):
            line = _SCAR_AT_ARG.sub("", line)
        return any(not (name in _NEVER_PANICS or name in ctors or _NEVER_PANICS_RE.fullmatch(name))
                   for name in _C_CALL.findall(line))

    def _frame_name(self, decl):
        """El nombre con que un panic nombra a la fn: el del programa, como el intérprete."""
        if getattr(decl, "is_main_result", False):
            return "main"     # main -> Result<i32> (enum_match.lower_main_result)
        name = getattr(decl, "generic_base", None) or decl.name
        return self.c_names_map.display(name) if hasattr(self, "c_names_map") else name

    def _is_frame_leaf(self, decl, out):
        """Una fn que no llama a ninguna otra del programa (ni a una extern fn, ni por un valor fn): nadie
        se encadena debajo de ella, así que deja quién es y su línea en dos lugares fijos (tls.c,
        SCAR_LEAF) en vez de un ScarFrame en la pila. main y las tasks no: empiezan la cadena."""
        if decl.is_task or decl.name == "main" or getattr(decl, "is_main_result", False):
            return False
        program = getattr(self, "_program_fn_names", None)
        if program is None:
            program = self._program_fn_names = set(self.fn_sigs) | set(self.task_sigs)
        for ln in out:
            for name in _C_CALL.findall(ln):
                if name in program or name.startswith("scar_ext_") or _LOCAL_C_NAME.match(name):
                    return False
        return True

    def _with_frame(self, decl, ret, out, leaf=False):
        """El ScarFrame de la fn (tls.c): se pone al entrar y cada salida lo saca. Lo que
        devuelve un return se calcula antes de sacarlo (un panic ahí es de esta fn)."""
        file = getattr(decl, "source_file", None) or getattr(self.program, "main_file", None)
        file_c = literal_c(os.path.basename(file) if file else "?")
        root = decl.is_task or decl.name == "main" or getattr(decl, "is_main_result", False)
        kind = "LEAF_INFO" if leaf == "cold" else ("LEAF" if leaf else ("ROOT_FRAME" if root else "FRAME"))
        push = f"    SCAR_{kind}({literal_c(self._frame_name(decl))}, {file_c});"
        if decl.name == "main":
            return [push] + out     # la raíz: ningún return la tiene que sacar
        if leaf == "cold":
            return [push] + out     # nada que sacar: solo se escribe camino del panic
        if leaf:
            out = [_SCAR_AT_CALL.sub("SCAR_LEAF_AT(", ln) for ln in out]
        pop = "SCAR_LEAF_POP()" if leaf else "SCAR_FRAME_POP()"
        ret_c = None if ret.name == "void" else self.c_type(ret)
        out = [_frame_pop_returns(ln, ret_c, pop) for ln in out]
        if not self._block_always_returns(decl.body):
            out.append(f"    {pop};")
        return [push] + out

    def _gen_fn(self, decl: FnDecl):
        (params, ret, env, param_list, out, prev_tbind, prev_ret_ty, prev_tmp,
         prev_fn_name, prev_live, live_used) = self._fn_prologue(
            decl)
        body_env = self._fn_params(decl, params, env, out)
        out = self._fn_body_c(
            decl, out, prev_tbind, prev_ret_ty, prev_tmp, prev_fn_name, prev_live,
            live_used, body_env)
        return self._fn_epilogue(decl, ret, param_list, out)

    def _fn_prologue(self, decl):
        """La firma, el entorno de los parámetros y el estado por función que
        gen_fn guarda para restaurar al final."""
        # (C8) se asignan solo en algunas ramas y la pasada las devuelve siempre
        param_list = None
        # Una task se compila igual que una fn; además se envuelve en un
        # wrapper de pthread (_gen_task_support), y solo se llama por spawn.
        params, ret = self.task_sigs[decl.name] if decl.is_task else self.fn_sigs[decl.name]
        env = {p.name: t for p, t in zip(decl.params, params)}
        if decl.is_task:
            param_list = self._task_c_param_list(decl, params)
        else:
            param_list = ", ".join(f"{self._param_c_type(decl.name, j, t)} {p.name}"
                                   for j, (p, t) in enumerate(zip(decl.params, params)))
            self._borrowed_vecs_of[decl.name] = {
                p.name for j, (p, t) in enumerate(zip(decl.params, params))
                if self._borrowed_vec(decl.name, j, t)}
        out = []
        prev_tbind = self._tbind
        self._tbind = self.generic_fn_bindings.get(decl.name)
        prev_ret_ty, prev_tmp, prev_fn_name = self.cur_ret_ty, self.tmp_counter, self.cur_fn_name
        self.cur_ret_ty = ret
        self.cur_fn_name = decl.name
        self.tmp_counter = 0
        self._alias_root = {}  # no se arrastra entre funciones
        self._shadow_rhs = {}  # idem
        self._shadow_free_alias = {}  # idem
        self._consume_flags = {}  # idem
        self._opt_payload_of = {}  # idem
        self._enum_views = []  # idem
        self._take_result = {}  # idem
        self._pending_takes = []
        self._pending_flag_clears = []
        self._decl_frame = {}  # idem, ver constructor
        self._str_mut_promoted = set()  # ver LetStmt (str_mut_will_concat) y AssignStmt
        self._unmarked = set()  # ver _unmark_owner
        self._loop_frames = []  # idem, ver constructor
        self._fn_flags = []  # flags de loop, declarados al principio
        self._flag_var = {}     # flag -> variable de la que dice si es dueña
        self._cond_base = {}    # flag -> origen que tenía la variable antes del break
        # Registro de vivas, por función.
        prev_live = (self._live_fn_on, self._live_pub, self._live_hist)
        self._live_fn_on = True  # también sin tasks (panic de main)
        self._live_pub = {}
        self._live_hist = {}
        live_used = False
        self._push_owner_scope()  # Scope raíz de la función/task
        return (params, ret, env, param_list, out, prev_tbind, prev_ret_ty, prev_tmp,
                prev_fn_name, prev_live, live_used)

    def _fn_params(self, decl, params, env, out):
        """Qué parámetros recibe la fn como dueña, y el safepoint de prólogo."""
        # Qué parámetros recibe esta fn como dueña:
        #   - Vec, Map y Option de ellos: en una task siempre; en una fn, salvo un
        #     Vec/Map que recibe prestado (resolve_contenedores_prestados); quien
        #     llama los movió (_is_moved_container_type).
        #   - En una task: str (dueña si la llamada movió un str propio, flag
        #     oculto de _gen_spawn), Chan (la referencia que _gen_spawn
        #     incrementó), struct y Option<Struct> (movidos por spawn).
        #   - En una fn: el struct u Option<Struct> que consume en algún camino
        #     (lo recibe por valor).
        # Un struct que una fn no consume se recibe prestado: quien llama lo
        # sigue usando y liberando.
        for j, (p, t) in enumerate(zip(decl.params, params)):
            if not decl.is_task and self._borrowed_container(decl.name, j, t):
                # prestado: es de quien llama, que lo libera
                pass
            elif self._lent_param(decl, j, t):
                # en algún spawn llega prestado (lend.py): el cuerpo solo lo lee, como el de una fn que lo recibe
                # prestado, y si era suyo lo suelta su envoltorio (_task_wrapper)
                pass
            elif self._is_moved_container_type(t):
                # Si este callee no se queda con el Vec/Map, nadie lo libera: quien
                # llama ya soltó la propiedad (_note_owner_transfer).
                self._mark_owner(p.name, "plain")
            elif decl.is_task and t.name == "str":
                self._mark_owner(p.name, f"cond:{self._str_owned_flag_name(p.name)}")
                self.needs_task_str_free = True
            elif decl.is_task and t.name in RC_MARKS:
                # el spawn le dio su propia referencia: la suelta al terminar
                self._mark_owner(p.name, "comp")
            elif decl.is_task and (self._is_compound(t.name) or self._is_option_struct(t)):
                # Un struct (o un Option<Struct>) que llega por spawn llegó movido: la
                # task es su dueña.
                self._mark_owner(p.name, "plain")
            elif (not decl.is_task and self._is_consumable_wrapper(t)
                    and decl.params.index(p) in self.consumed_params.get(decl.name, ())):
                # Un Option<Struct> cuyo contenido la fn puede quedarse (un `while let
                # Some(x) = p` que mueve x): lo recibe por valor y es su dueña. Donde lo
                # consume, el take de _note_owner_transfer lo deja en None; al salir se
                # libera lo que quede.
                self._mark_owner(p.name, "plain")
            elif (not decl.is_task and self._is_compound(t.name)
                    and decl.params.index(p) in self.consumed_params.get(decl.name, ())):
                # Un struct que la fn consume en algún camino se recibe por valor: la
                # fn es su dueña y lo libera donde no lo consumió. Como
                # puede consumirlo solo en algunos caminos (un loop dentro de un `else
                # if`), la propiedad se sigue en runtime con un flag que cada
                # transferencia apaga (origen "cond:<flag>").
                flag = f"__scar_own_{p.name}"
                out.append(f"    bool {flag} = true;")
                self._consume_flags[p.name] = flag
                self._mark_owner(p.name, f"cond:{flag}")
        body_env = dict(env)
        # Safepoint de prólogo también en una fn (una task ya trae el suyo en
        # el wrapper): sin él, una recursión sin loops no veía la cancelación.
        # Uno por llamada, sin máscara: el costo de la llamada ya domina.
        # Los parámetros que esta fn posee se registran antes del safepoint
        # (cancelar ahí también tiene que soltarlos).
        self._live_sync(body_env, out, "    ")
        if self.has_tasks and not decl.is_task and not decl.is_gpu and not self._is_leaf(decl):
            out.append("    scar_safepoint();  // fn prologue safepoint\n")
        return body_env

    def _fn_body_c(self, decl, out, prev_tbind, prev_ret_ty, prev_tmp, prev_fn_name,
                   prev_live, live_used, body_env):
        """El cuerpo (con la raíz de main si hay tasks), los flags de loop y el
        registro de vivas."""
        # Solo main, y solo con tasks: el __scar_root que cerrar (ver
        # in_main_root_scope en __init__).
        is_main_root = decl.name == "main" and self.has_tasks
        if is_main_root:
            self.in_main_root_scope = True
        try:
            # En C los parámetros comparten scope con el bloque de afuera del
            # cuerpo: se cuentan como ya declarados, así `let x = x * 2` sobre un
            # parámetro abre su `{}` propio.
            self._gen_stmts_shadow_safe(decl.body.stmts, body_env, out, 1,
                                        declared_init={p.name for p in decl.params})
        finally:
            if is_main_root:
                self.in_main_root_scope = False
            fn_owners = self._pop_owner_scope()
            if (self._block_is_straight_line(decl.body)
                    and not self._block_always_returns(decl.body)):
                # Las dueñas vivas al llegar al cierre de la fn (locales y parámetros
                # que posee) se liberan antes de la llave. Si el cuerpo siempre
                # retorna, cada return ya liberó.
                self._emit_owner_frees(fn_owners, body_env, out, "    ")
            self._live_close(fn_owners, out, "    ")
            live_used = self._live_fn_on and any("scar_live_" in ln for ln in out)
            (self._live_fn_on, self._live_pub, self._live_hist) = prev_live
            self._tbind = prev_tbind
            self.cur_ret_ty, self.tmp_counter, self.cur_fn_name = prev_ret_ty, prev_tmp, prev_fn_name
        if self._frame_now and not self._may_panic(decl, out):
            # nunca va a estar en la cadena de un panic: sin su marco (las cuentas cortas de vectores,
            # llamadas millones de veces, no pagan nada)
            out = [_SCAR_AT_ARG.sub("", ln) for ln in out if not _SCAR_AT_LINE.match(ln)]
        elif self._frame_now:
            leaf = self._is_frame_leaf(decl, out)
            lines = self._needed_lines(out, "SCAR_LEAF_MARK" if leaf else "SCAR_FRAME_MARK")
            # una hoja que solo puede fallar en esos caminos no escribe nada mientras nada falla
            cold = leaf and not any(_SCAR_AT_CALL.search(ln) for ln in lines)   # también la de una condición de while
            if not leaf:
                lines = [_LEAF_MARK_WORD.sub("SCAR_FRAME_MARK", ln) for ln in lines]
            elif not cold:
                lines = [_LEAF_MARK_WORD.sub("SCAR_LEAF_AT", ln) for ln in lines]
            out = self._with_frame(decl, (self.task_sigs if decl.is_task else self.fn_sigs)[decl.name][1],
                                   lines, leaf="cold" if cold else leaf)
        out = [f"    bool {f} = false;" for f in self._fn_flags] + out
        if live_used:
            # El registro arranca donde estaba al entrar y cada return lo deja así
            # (lo devuelto lo registra quien llamó).
            out = ["    int __scar_vbase = scar_n_live;"] + [_live_truncate_returns(ln) for ln in out]
        else:
            out = [ln for ln in out if "scar_live_" not in ln]
        return out

    # Hasta acá, los arreglos de una fn caben de sobra en SCAR_STACK_MARGIN (también con lo que gcc le
    # fusione adentro) y no hace falta nada.
    _SMALL_ARRAY_FRAME = 4096

    def _array_frame_bytes(self, text) -> int:
        """Una cota de lo que ocupan en la pila los Array (y lo que los lleva adentro) de una fn, desde
        su texto en C: cada mención de un tipo así y cada llamada que recibe o devuelve uno, por el
        doble (la variable y su temporal). 0 si son chicos."""
        if not self.arrays:
            return 0
        sizes = self.__dict__.setdefault("_array_sizes", {})
        for name in list(self.structs) + list(self.enums):
            if name not in sizes:
                size, _, has = self._value_layout(TypeAnn(name))
                sizes[name] = size if has else 0
        total = sum(2 * size * len(re.findall(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", text))
                    for name, size in sizes.items() if size)
        for name, (params, ret) in list(self.fn_sigs.items()) + list(self.task_sigs.items()):
            weight = sum(self._value_layout(t)[0] for t in list(params) + [ret]
                         if t is not None and self._value_layout(t)[2])
            if weight:
                total += 2 * weight * len(re.findall(rf"\b{re.escape(name)}\(", text))
        return total if total > self._SMALL_ARRAY_FRAME else 0

    def _value_layout(self, ty):
        """(bytes, alineación, si lleva un Array) de un valor de tipo `ty` (arrays.value_layout)."""
        def fields_of(name):
            return list(self.structs[name].values()) if name in self.structs else None

        def variants_of(name):
            return [kinds for _, kinds in self.enums[name]] if name in self.enums else None

        ty = self._canon(ty)
        return value_layout(ty, fields_of, self.arrays.get, variants_of)

    def _fn_epilogue(self, decl, ret, param_list, out):
        """El final de main, la lista de parámetros de C y la función entera como
        texto."""
        big = self._array_frame_bytes("\n".join(out) + param_list + self.c_type(ret))
        if not getattr(self, "_check_stack", False):
            big = 0
        if big and decl.name == "main":
            out.insert(0, "    SCAR_STACK_CHECK_FRAME();")
        # main de SCAR devuelve void; en C, int.
        if decl.name == "main":
            if self.has_tasks:
                # main es una task más para la concurrencia estructurada (como
                # run_main() del intérprete): TaskContext raíz sin padre y su propio
                # sigsetjmp, al que llega un panic de main o uno propagado por un
                # .join(). Antes de salir cancela a las hijas sin join.
                body = "\n".join(out)
                # Si el cuerpo siempre termina en un `return`, cada uno ya emitió el
                # epílogo: esta copia es para el main que cae al final.
                tail = (
                    ""
                    if self._block_always_returns(decl.body)
                    else _root_end_c() + "    return 0;\n"
                )
                # Con tareas, main de C solo elige el modo (SCAR_TASKS) y corre
                # el main de verdad: tal cual con hilos, como la primera fibra con
                # tareas livianas (scar_run_main, scheduler.c).
                return (
                    f"static int scar_main_real(int argc, char** argv);\n"
                    f"{self._main_sig()} {{\n"
                    # scar_ffi_worker_start_all() va antes que todo, incluso
                    # SCAR_MALLOPT_PROLOGUE: su fork() tiene que ver el proceso todavía
                    # single-thread.
                    f"{'    scar_ffi_worker_start_all();' + chr(10) if self.pipe_isolated_libs else ''}"
                    f"{SCAR_MALLOPT_PROLOGUE}"
                    f"{self._main_arg_init()}"
                    f"    return scar_run_main(scar_main_real, {'argc, argv' if self.uses_arg else '0, NULL'});\n"
                    f"}}\n"
                    f"static int scar_main_real(int argc, char** argv) {{\n"
                    f"    (void)argc; (void)argv;\n"
                    # con SCAR_TASKS=threads main corre en un hilo propio
                    # (scar_main_on_stack): al terminar suelta su registro de
                    # dueñas vivas, como sin tareas (eran los 768 B que el LEEME
                    # de ajedrez-scar le achacaba a gui.window)
                    f"    scar_main_on_finish_set(scar_live_free_registry);\n"
                    f"{SCAR_RAND_SEED_LINE if self.needs_rand else ''}"
                    f"{'    scar_extern_install_guard();' + chr(10) if self.extern_sigs else ''}"
                    f"{_root_start_c('main')}"
                    "    if (sigsetjmp(__scar_root.panic_env, 1) != 0) {\n"
                    f"{_root_end_c('        ')}"
                    "        return 1;\n"
                    "    }\n"
                    f"{body}\n"
                    f"{tail}"
                    "}"
                )
            out.append("    return 0;")
            # Sin tareas, main de C también deja el main de verdad en otro hilo,
            # con una pila de SCAR (scar_main_on_stack, stacks.c): todo el código de
            # SCAR corre en una pila de SCAR.
            return (
                f"static int scar_main_real(int argc, char** argv);\n"
                f"{self._main_sig()} {{\n"
                # Igual que con tasks: antes que nada.
                + ("    scar_ffi_worker_start_all();\n" if self.pipe_isolated_libs else "")
                + SCAR_MALLOPT_PROLOGUE
                + self._main_arg_init()
                + f"    return scar_main_on_stack(scar_main_real, {'argc, argv' if self.uses_arg else '0, NULL'});\n"
                + "}\n"
                + "static int scar_main_real(int argc, char** argv) {\n"
                + "    (void)argc; (void)argv;\n"
                + "    scar_main_on_finish_set(scar_live_free_registry);\n"
                + (SCAR_RAND_SEED_LINE if self.needs_rand else "")
                + ("    scar_extern_install_guard();\n" if self.extern_sigs else "")
                + "\n".join(out)
                + "\n}"
            )
        body = "\n".join(out)
        # `static` (salvo main): el programa es un único .c, así que ninguna fn
        # se llama desde otra unidad, y gcc puede fusionarla en su único
        # llamador (medido: ~4-5% en 53_sensor_advanced_net). Si algún día se
        # compila en varios .c, hay que revisar esto.
        static_kw = "" if decl.name == "main" else "static "
        if decl.is_gpu:
            # una gpu fn: su cuerpo, y por fuera la que deja la línea de quien la llamó como estaba
            # (un panic después de la llamada es de la sentencia de afuera, como en el intérprete)
            inner = f"{decl.name}_gpu"
            args = "" if param_list.strip() in ("", "void") else ", ".join(
                re.search(r"(\w+)\s*$", p).group(1) for p in param_list.split(","))
            ty = self.c_type(ret)
            check = f"    SCAR_STACK_CHECK_BIG({big});\n" if big else ""
            keep = "    int32_t scar_l = scar_gpul.line;\n    const char* scar_f = scar_gpul.file;\n"
            back = "    scar_gpul.line = scar_l;\n    scar_gpul.file = scar_f;\n"
            if ret.name == "void":
                tail = f"    {inner}({args});\n{back}"
            else:
                tail = f"    {ty} scar_r = {inner}({args});\n{back}    return scar_r;\n"
            alone = "__attribute__((noinline)) " if big else ""   # la pila se revisa antes de su marco
            code = (f"{alone}static {ty} {inner}({param_list}) {{\n{body}\n}}\n"
                    f"static {ty} {decl.name}({param_list}) {{\n{check}{keep}{tail}}}")
            return f"{code}\n{self._gpu_free(code)}"
        if big and decl.name != "main":
            # arreglos grandes: la pila se revisa antes de reservar el marco (stack.c)
            inner = f"{decl.name}_big"
            args = "" if param_list.strip() in ("", "void") else ", ".join(
                re.search(r"(\w+)\s*$", p).group(1) for p in param_list.split(","))
            call = f"{inner}({args});"
            return (f"__attribute__((noinline)) static {self.c_type(ret)} {inner}({param_list}) {{\n{body}\n}}\n"
                    f"static {self.c_type(ret)} {decl.name}({param_list}) {{\n"
                    f"    SCAR_STACK_CHECK_BIG({big});\n"
                    f"    {call if ret.name == 'void' else 'return ' + call}\n}}")
        if decl.name != "main" and getattr(self, "_check_stack", False) and not self._is_leaf(decl):
            # ¿queda pila? (stack.c)
            body = "    SCAR_STACK_CHECK();\n" + body
        return f"{static_kw}{self.c_type(ret)} {decl.name}({param_list}) {{\n{body}\n}}"
