"""Mixin Frescura de Codegen (paso C6): si un valor es nuevo. Decide cuándo
un valor (un str concatenado, el resultado de una llamada, un pop, un recv, un
campo sacado de una temporal) ya es propio y se puede entregar sin copiar: el
contrato de str, qué parámetros consume una fn y las capturas de
argumentos frescos. Es análisis: no emite frees (eso es Propiedad).
"""

from parser import (is_enum_new, mark_generic_new, pop_element,
    StrLit, Ident, BinOp, Call, FieldAccess, IndexExpr, StructLit, ArrayLit, MethodCall,
)
from types_ import T_I32, T_STR, COMP_MARK, TypeAnn
from fresh_owned import (
    resolve_consumed_params, resolve_borrowed_containers,
    resolve_fn_ownership,
)

from .common import BUILTIN_SIGS
from .common import GPU_MARK, GPUVEC_MARK, RC_MARKS
from .common import (
    CHAN_MARK, CodegenError, FILE_MARK, FN_MARK, LISTENER_MARK, MAP_MARK, SOCKET_MARK,
    TASK_MARK, VEC_MARK,
)


class Freshness:
    # Builtins que devuelven Result<T> cuyo `.err`, si existe, es siempre un
    # str propio (scar_malloc), nunca memoria estática.
    RESULT_FRESH_BUILTINS = frozenset({
        "int", "int64", "read_pipe", "file_open", "tcp_connect", "tcp_listen", "gpu_open",
        "gpu_open_cpu",
    })

    # ---- Contrato único de str ----
    #
    # Toda fn/task que devuelve `str` (o `Result<str>`) entrega un str propio:
    # quien llama es siempre dueño del resultado. En cada `return`, lo que ya es
    # propio se entrega tal cual y lo que no (un literal, un parámetro, un
    # campo, un parámetro de task de dueño condicional) se copia.

    def _is_fresh_str_concat_expr(self, expr, env) -> bool:
        """True si `expr` reserva un str nuevo: un `+` de str (scar_str_concat), un
        s[i] (scar_str_index) o un campo str sacado de un struct temporal. La
        misma condición que usa _let_creates_fresh_owner."""
        if isinstance(expr, IndexExpr):
            # s[i] reserva un str nuevo; v[i] de un Vec de números da un número
            return self.infer(expr.obj, env).name == "str"
        if isinstance(expr, FieldAccess):
            # un campo str sacado de un struct temporal
            info = self._temp_field(expr, env)
            return info is not None and info[2].name == "str"
        return isinstance(expr, BinOp) and expr.op == "+" and self.infer(expr, env).name == "str"

    def _is_fresh_result_producer(self, expr, env) -> bool:
        """True si `expr` produce un Result<T> nuevo, sin alias: un Ok(...)/Err(...)
        (el constructor arma el struct desde cero, y Err copia su texto), una
        llamada a un builtin de RESULT_FRESH_BUILTINS, o read_all/read/write/
        accept de File/Socket/Listener (funciones scar_* que siempre arman un
        Result nuevo). Sirve para saber que `.err` se puede liberar."""
        if isinstance(expr, Call) and isinstance(expr.callee, Ident):
            if expr.callee.name in self.RESULT_FRESH_BUILTINS:
                return True
        if isinstance(expr, MethodCall):
            try:
                obj_ty = self.infer(expr.obj, env)
            except CodegenError:
                return False
            if obj_ty.name == FILE_MARK and expr.method in ("read_all", "read_bytes", "read_u8", "write", "write_bytes",
                                                            "read_f32", "write_f32"):
                return True
            if obj_ty.name == SOCKET_MARK and expr.method in ("read", "read_bytes", "read_u8", "write", "write_bytes"):
                return True
            if obj_ty.name == LISTENER_MARK and expr.method == "accept":
                return True
            if obj_ty.name == GPU_MARK:
                # zeros, upload, download...: el Result se arma en la llamada
                return self.infer(expr, env).name == "Result"
        return False

    def _is_fresh_extern_call(self, expr) -> bool:
        """True si `expr` llama a una extern fn que entrega un valor nuevo: con retorno
        struct (se arma con {Name}_new a partir del struct por valor), str (llega
        copiado con scar_malloc) o Result<T> (se arma en la llamada). La pregunta es
        una sola para la regla del let (_let_creates_fresh_owner) y para el análisis de
        las fns (_is_fresh_owned_expr, fresh_owned.py): si no coinciden, una fn que
        devuelve `getenv(...)` queda como prestada y lo que entrega no se libera."""
        if not (isinstance(expr, Call) and isinstance(expr.callee, Ident)
                and expr.callee.name in self.extern_sigs):
            return False
        ret = self.extern_sigs[expr.callee.name][1]
        return ret.name in self.structs or ret.name in ("str", "Result")

    def _is_fresh_str_call(self, expr) -> bool:
        """True si `expr` es una llamada que devuelve un str nuevo: una fn/task
        (contrato único de str), una extern fn con retorno str (siempre
        una copia), r.err() o una llamada a través de un valor fn. No
        necesita `env`: alcanza con mirar a quién se llama."""
        if isinstance(expr, MethodCall) and getattr(expr, "gpu_call", False):
            # g.device_name(): una copia (gpu.c)
            return expr.method == "device_name"
        if isinstance(expr, MethodCall) and expr.method == "err" and not expr.args:
            # r.err(): el único método `err` es el de Result, y devuelve una copia
            # del mensaje
            return True
        if isinstance(expr, MethodCall) and expr.method in ("replace", "join"):
            # v.replace(i, x): el viejo, que salió del Vec; h.join(): lo que devolvió la tarea
            t = getattr(expr, "replace_type", None)
            if t is not None:
                return self._canon(t) == T_STR
            return bool(getattr(expr, "returns_str", False))
        if not (isinstance(expr, Call) and isinstance(expr.callee, Ident)):
            return False
        name = expr.callee.name
        if getattr(expr.callee, "is_fn_value", False):
            # una llamada a través de un valor fn (`f(x)` con f: fn(f64) -> str):
            # también entrega un str propio (contrato único).
            ret = getattr(expr.callee, "fn_value_return", None)
            return ret is not None and ret.name == "str"
        if name in ("chr", "to_str") and name not in self.fn_sigs:
            return True  # builtin: siempre un buffer nuevo
        if self.fresh_str_fns.get(name, False):
            return True
        return self._is_fresh_extern_call(expr) and self.extern_sigs[name][1].name == "str"

    def _str_deliverable(self, e, env) -> bool:
        """True si devolver `e` entrega un str propio sin copiarlo: una dueña
        incondicional ("plain") o una expresión que reserva uno nuevo."""
        if isinstance(e, Ident):
            return self._is_owner(e.name) and (self._owner_origin(e.name) or "plain") == "plain"
        if isinstance(e, StrLit):
            return False
        if isinstance(e, FieldAccess) and self._temp_field(e, env) is not None:
            # `mk().b` se saca del temporal y es propio. Copiarlo (`mk().b
            # + ""`) perdía esa extracción y el temporal no se liberaba.
            return True
        try:
            return bool(self._let_creates_fresh_owner(e, None, env))
        except CodegenError:
            return False

    @staticmethod
    def _str_copy(e):
        n = BinOp("+", e, StrLit(""))  # scar_str_concat(e, ""): un buffer propio
        n.line, n.col = e.line, e.col
        return n

    def _str_return_owned(self, expr, env):
        """El `expr` de un `return`, reescrito si hace falta para cumplir el
        contrato único de str."""
        ret = self.cur_ret_ty
        if ret is None:
            return expr
        if ret.name == "str":
            return expr if self._str_deliverable(expr, env) else self._str_copy(expr)
        return expr

    def _resolve_fresh_str_fns(self):
        """Con el contrato único de str, toda fn/task que devuelve str queda
        "fresca". El diccionario se conserva porque lo consultan varios sitios
        (_is_fresh_str_call, el envoltorio de una task, los campos str de un
        struct)."""
        self.fresh_str_fns = {}
        for item in self._concrete_fn_items():
            params, ret = self.task_sigs[item.name] if item.is_task else self.fn_sigs[item.name]
            if ret.name == "str":
                self.fresh_str_fns[item.name] = True

    def _is_fresh_owned_expr(self, expr, ret_ty, types_env) -> bool:
        """True si `expr` es una fuente terminal de un valor nuevo del tipo
        `ret_ty`: un struct literal, vec_new()/map_new(), .join() de una
        Task<Struct>, replace(), pop() o get() de un Vec<Struct>, un Ok/Err
        nuevo... Lo usa el análisis de flujo de fresh_owned.py, que se ocupa de
        las llamadas a otras fns. Tiene que coincidir con _let_creates_fresh_owner:
        si dos sitios no acuerdan quién es fresco, hay un double free o una
        pérdida."""
        if isinstance(expr, StructLit) or is_enum_new(expr):
            return True  # un struct literal o un valor de una variante (2.7)
        if isinstance(expr, ArrayLit):
            return ret_ty.name == VEC_MARK  # [a, b]: un Vec nuevo
        new_mark = mark_generic_new(expr)
        if new_mark is not None and new_mark == ret_ty.name:
            return True
        if isinstance(expr, MethodCall) and expr.method == "join":
            try:
                obj_ty = self.infer(expr.obj, types_env)
            except CodegenError:
                return False
            return obj_ty.name == TASK_MARK
        if self._is_vec_replace(expr, types_env):
            # `return v.replace(i, x)` devuelve el viejo, propio
            try:
                return self.infer(expr, types_env) == ret_ty
            except CodegenError:
                return False
        if ret_ty.name == "Result" and self._is_fresh_result_producer(expr, types_env):
            return True
        if self._is_fresh_extern_call(expr):
            # la misma regla que el let: lo que entrega una extern fn es nuevo
            try:
                if self.infer(expr, types_env) == ret_ty:
                    return True
            except CodegenError:
                return False
        if ret_ty.name == "Option" and isinstance(expr, MethodCall) and expr.method in ("pop", "get"):
            # `return v.pop()` (y get() de un Vec<Struct>, que copia) entrega un
            # Option nuevo: quien llama es su dueño
            try:
                if ((self._is_fresh_vec_pop(expr, types_env)
                     or self._is_fresh_vec_get_struct(expr, types_env))
                        and self.infer(expr, types_env) == ret_ty):
                    return True
            except CodegenError:
                return False
        if ret_ty.name == "str" and (self._is_fresh_str_concat_expr(expr, types_env)
                                     or self._is_fresh_str_call(expr)):
            # el str de un `Some(...)` que se devuelve
            return True
        # una llamada a otra fn/task la resuelve fresh_owned.py (con memoria y
        # detección de ciclos), no esta función
        return False

    def _resolve_fresh_owned_fns(self):
        """Para cada fn/task que devuelve un struct, Vec, Map, Result u
        Option<...> con dueño: True si siempre entrega un valor nuevo (nunca un
        alias de un parámetro o de un campo). Lo decide el análisis de flujo de
        fresh_owned.py sobre todo el cuerpo, que también entiende el patrón
        acumulador (`let mut r = P {..}; while ... { r = P {..} }; return r`) y
        propaga lo fresco a través de envoltorios (`fn leer(s) { return s.read()
        }`). Corre antes de generar cualquier fn (una puede llamar a otra
        declarada más abajo). Resultado en fresh_owned_fns."""
        owned_fn_decls = {}
        for item in self._concrete_fn_items():
            params, ret = self.task_sigs[item.name] if item.is_task else self.fn_sigs[item.name]
            if self._is_compound(ret.name) or ret.name in (VEC_MARK, MAP_MARK, "Result"):
                owned_fn_decls[item.name] = (item, params, ret)
            elif ret.name == "Option" and ret.args and (
                    ret.args[0].name in (VEC_MARK, MAP_MARK, "str") or self._is_compound(ret.args[0].name)):
                # Option<Vec>, Option<Map>, Option<str>, Option<Struct>: quien llama es
                # dueño del contenido si la fn devuelve siempre Some(fresco) o None
                owned_fn_decls[item.name] = (item, params, ret)

        # El recorrido (flujo, memoria, ciclos) vive en fresh_owned.py; acá solo
        # se aportan los criterios del codegen (el tipo de un `let`, qué expresión
        # es una fuente fresca terminal).
        def let_type(stmt, types_env):
            new_mark = mark_generic_new(stmt.expr)
            try:
                if stmt.declared_type is not None and new_mark is not None:
                    return stmt.declared_type
                return self.infer(stmt.expr, types_env, expected_ty=stmt.declared_type)
            except CodegenError:
                # no debería pasar (el programa ya pasó el checker): esa variable no se
                # sigue
                return None

        def infer(expr, types_env):
            try:
                return self.infer(expr, types_env)
            except CodegenError:
                return None

        self.fn_ownership = resolve_fn_ownership(
            owned_fn_decls, let_type, infer, self._is_fresh_owned_expr,
            is_struct=lambda t: self._is_compound(t.name),
            owned_params=self.consumed_params,
        )
        self.fresh_owned_fns = {name: r.fresh for name, r in self.fn_ownership.items()}
        for item in self._concrete_fn_items():
            _params, ret = self.task_sigs[item.name] if item.is_task else self.fn_sigs[item.name]
            if self._ret_with_contract(ret):
                # contrato único (ver _ret_con_contrato): el `return` copia lo que no es
                # propio, así que toda llamada entrega un valor nuevo
                self.fresh_owned_fns[item.name] = True

    def _ret_with_contract(self, ty) -> bool:
        """Tipos de retorno con contrato único, como str: Option<str>,
        Option<Chan<T>> y los Option/Result anidados. Una fn los recibe siempre
        prestados, así que devolver un parámetro hacía que quien llama liberara
        dos veces lo mismo. El `return` entrega siempre un valor propio: lo que
        es de la fn tal cual, lo prestado como copia (_retorno_propio)."""
        if ty is not None and ty.name in RC_MARKS:
            # una referencia contada: quien llama recibe siempre una referencia contada
            # (_comp_fresca); una prestada (un parámetro, un alias, un campo) sale
            # con incref (_clone_value_expr)
            return True
        if ty is None or ty.name != "Option" and ty.name != "Result":
            return False
        if self._is_nested(ty):
            return True
        return ty.name == "Option" and bool(ty.args) and ty.args[0].name == "str"

    def _owned_return(self, expr, ty, env) -> bool:
        """True si `return expr` (de un tipo con contrato) ya entrega algo que es
        de la fn: una dueña (se transfiere), Some/Ok de una dueña o de algo
        fresco, None, Err, una llamada. Lo demás se copia."""
        if ty is not None and ty.name in RC_MARKS:
            # una dueña de la fn se transfiere; una tabla nueva ya es propia
            if isinstance(expr, Ident):
                return self._owner_origin(expr.name) == "comp"
            return self._comp_fresh(expr, env)
        if isinstance(expr, Ident):
            return self._is_owner(expr.name)
        return self._owned_compound_value(expr, ty, env)

    def _resolve_consumed_params(self):
        """Qué parámetros struct consume cada fn (los guarda en un contenedor, los
        embebe, los envuelve, los pasa a un spawn o a otra fn que los consume).
        Lo calcula fresh_owned.resolve_consumed_params, la misma función que usa
        el checker para mover el argumento en quien llama: los dos lados no
        pueden desacordar. La fn es dueña del parámetro desde la entrada (gen_fn)
        y quien llama deja de serlo (Call)."""
        fns = {}
        for item in self._concrete_fn_items():
            if not item.is_task and item.name in self.fn_sigs:
                fns[item.name] = (item, self.fn_sigs[item.name][0])
        # Los Vec/Map que cada fn normal recibe prestados (la misma tabla que el
        # checker). Las instancias de las fn genéricas no están: reciben movido.
        from type_checker import BUILTIN_NAMES
        self.borrowed_containers = resolve_borrowed_containers(self.program.items, BUILTIN_NAMES)
        # La misma regla que el checker (Checker.consumed_params): un struct o enum,
        # o un Option/Result de cualquier contenido, que la fn se queda (lo devuelve, lo guarda,
        # devuelve lo que lleva...). Antes el C tenía una tabla aparte solo para Option/Result
        # de un struct: un Result<Vec> que la fn se quedaba (`unwrap_or`) le llegaba prestado y
        # quien llamaba lo soltaba igual.
        self.consumed_params = resolve_consumed_params(
            fns, lambda t: self._is_compound(t.name) or t.name in ("Option", "Result"), self.structs,
            borrowed=self.borrowed_containers)

    def _capture_fresh_option_arg(self, fn_name, index, expr, code, env, out, pad):
        """Una sola regla para un Option/Result recién armado que se pasa
        directo a una fn que lo recibe prestado: es como `let tmp = <arg>`. La
        sentencia es su dueña, con el mismo origen que le daría ese let
        (_origen_de_temporal), y se suelta entero al terminar la sentencia, sea
        cual sea su contenido (str, primitivo, struct, Vec, anidado...).

        Antes había un camino por caso (Option<str>, Result<str>, Option<Struct>,
        anidados) y los que faltaban perdían memoria: Err(..) a un Result<i32>,
        Ok(struct nuevo) a un Result<Struct>.

        No se suelta (se deja como está: en el peor caso una pérdida acotada,
        nunca un free inválido) si la fn se queda con el contenido (Option o
        Result de un struct que mueve a otro lado, o un Option<Vec/Map>, que
        siempre recibe como dueña), si no es una fn normal (task, extern,
        genérica), si el argumento es de alguien (una variable o un campo) o si
        es la condición de un if/while/for."""
        if not self._can_capture_arg_temps or fn_name is None:
            return code
        if fn_name not in self.fn_sigs or fn_name in self.task_sigs:
            return code
        if fn_name not in self.consumed_params:
            return code  # sin el análisis de consumo no se sabe: no se suelta
        params = self.fn_sigs[fn_name][0]
        if index >= len(params) or params[index] is None:
            return code
        ty = params[index]
        if ty.name not in ("Option", "Result") or self._is_moved_container_type(ty):
            return code
        if isinstance(expr, (Ident, FieldAccess)):
            return code
        if index in self.consumed_params[fn_name] and self._is_consumable_wrapper(ty):
            # la fn se queda con el Option/Result entero (lo recibe movido y suelta también
            # el mensaje de un Err cuando termina): pasa tal cual
            return code
        origin = self._temp_origin(expr, ty, env)
        if origin is None:
            return code
        drop = self._live_drop_fn(ty, origin)
        if drop is None:
            return code
        tmp = self._new_tmp()
        out.append(f"{pad}{self.c_type(ty)} {tmp} = {code};")
        self.pending_expr_temps.append(f"dropfree:{drop}:{tmp}")
        return tmp

    def _temp_origin(self, expr, ty, env):
        """El origen que tendría `let tmp: ty = expr`, para soltar un Option/Result
        temporal con la misma lógica que una variable; None si ese let no sería
        dueño de nada (un Some/Ok de algo prestado: el contenido sigue siendo de
        quien era)."""
        if self._is_nested(ty):
            return "anidado" if self._owned_compound_value(expr, ty, env) else None
        # Lo demás, con la misma regla del let: dueño si `let tmp = expr` sería
        # dueño de un valor nuevo (_let_creates_fresh_owner, la que ve también
        # v.pop(), m.remove(k), c.recv(), c.try_recv()...), con el origen que le
        # daría ese let (_fresh_value_and_origin). Antes había una lista propia de
        # productores (una fn, un join, un método de File...) y lo que faltaba en
        # ella perdía memoria: `h(v.pop())`, `v.pop().unwrap_or("")`.
        if not self._is_ownable_type(ty) or isinstance(expr, (Ident, FieldAccess)):
            return None
        if not self._let_creates_fresh_owner(expr, mark_generic_new(expr), env):
            return None
        return self._fresh_value_and_origin(expr, env, ty, "")[1]

    # Tipos de campo que se pueden sacar de un struct temporal, dejando un
    # valor vacío que {T}_free tolera.
    def _temp_field(self, expr, env):
        """Si `expr` lee un campo con dueño (str, struct, Vec, Map) de un struct
        fresco que nadie más tiene (`mk().s`, `F { e: E {..} }.e`): (raíz,
        camino, tipo del campo, tipo de la raíz, free de la raíz). Si no, None."""
        if not isinstance(expr, FieldAccess):
            return None
        root, path_of = expr, []
        while isinstance(root, FieldAccess):
            path_of.append(root.field)
            root = root.obj
        if isinstance(root, Ident):
            return None
        try:
            field_ty = self.infer(expr, env)
            root_ty = self.infer(root, env)
        except CodegenError:
            return None
        if not (field_ty.name == "str" or self._is_compound(field_ty.name)
                or field_ty.name in (VEC_MARK, MAP_MARK)
                or self._owned_compound_field(field_ty)):
            return None
        free_fn = self._struct_free_fn(root_ty)
        if free_fn is None:
            return None
        if not self._let_creates_fresh_owner(root, mark_generic_new(root), env):
            return None
        return root, list(reversed(path_of)), field_ty, root_ty, free_fn

    def _take_temp_field(self, expr, env, out, pad):
        """`mk().s`, `F { e: E {..} }.e.s`: la raíz va a un temporal, el campo a
        otro, en la raíz queda un valor vacío (NULL, o {0} para Vec/Map) y la
        raíz se libera en el acto, con todo lo demás que colgaba de ella. El
        valor sacado es fresco: quien lo recibe es su dueña (también para el
        checker). Entre crear la raíz y liberarla no hay ninguna llamada: nada
        puede cancelar ni hacer panic ahí."""
        info = self._temp_field(expr, env)
        if info is None:
            return None
        root, path_of, field_ty, root_ty, free_fn = info
        root_code = self.gen_expr(root, env, out, pad)
        tr = self._new_tmp()
        out.append(f"{pad}{self.c_type(root_ty)} {tr} = {root_code};")
        path = self._field_path_c(root_ty, tr, path_of)
        tv = self._new_tmp()
        field_c = self.c_type(field_ty)
        if field_ty.name in RC_MARKS:
            # se comparte: el valor sacado cuenta su propia referencia y la
            # raíz suelta la suya (nunca queda un NULL para su decref)
            out.append(f"{pad}{field_c} {tv} = {self._clone_value_expr(field_ty, path)};")
            out.append(f"{pad}{free_fn}({tr});")
            return tv
        out.append(f"{pad}{field_c} {tv} = {path};")
        # Vec/Map por valor y Option/Result: {0} es vacío (None, o un Err sin
        # mensaje); {S}_free no libera nada de eso
        if field_ty.name in (VEC_MARK, MAP_MARK, "Option", "Result"):
            empty = f"({field_c}){{0}}"
        elif self._is_compound(field_ty.name):
            empty = self._empty_compound_c(self._compound_name(field_ty))
        else:
            empty = "NULL"  # un str
        out.append(f"{pad}{path} = {empty};")
        out.append(f"{pad}{free_fn}({tr});")
        return tv

    def _capture_fresh_struct_temp(self, expr, code, env, out, pad):
        """Un struct fresco que se usa sin que nadie sea su dueña (`rect(...,
        color(1, 2, 3))`, `mk().campo`): va a un temporal que se libera al
        terminar la sentencia."""
        if not self._can_capture_arg_temps:
            return code
        try:
            ty = self.infer(expr, env)
        except CodegenError:
            return code
        free_fn = self._struct_free_fn(ty)
        if free_fn is None:
            return code
        if not self._let_creates_fresh_owner(expr, mark_generic_new(expr), env):
            return code
        tmp = self._new_tmp()
        out.append(f"{pad}{self.c_type(ty)} {tmp} = {code};")
        self.pending_expr_temps.append(f"structfree:{free_fn}:{tmp}")
        return tmp

    def _capture_fresh_owned_arg(self, expr, code, env, out, pad):
        """Un Vec/Map/struct fresco pasado a algo que solo lo lee
        (`s.write_bytes(armar())`): temporal liberado al terminar la sentencia."""
        if not self._can_capture_arg_temps:
            return code
        try:
            ty = self.infer(expr, env)
        except CodegenError:
            return code
        if ty.name == "str" or not self._is_ownable_type(ty):
            return code
        if not self._let_creates_fresh_owner(expr, mark_generic_new(expr), env):
            return code
        # el mismo origen que tendría en un `let`: un Result<str> fresco
        # (`getenv(x).is_err()`) suelta también su `.value`
        origin = self._print_fresh_result_origin(expr, ty, env) or "plain"
        drop = self._live_drop_fn(ty, origin)
        if drop is None:
            return code
        tmp = self._new_tmp()
        out.append(f"{pad}{self.c_type(ty)} {tmp} = {code};")
        self.pending_expr_temps.append(f"dropfree:{drop}:{tmp}")
        return tmp

    def _capture_fresh_struct_arg(self, fn_name, index, expr, code, env, out, pad):
        """Un struct fresco pasado a una fn que solo lo presta (ni lo consume ni
        puede devolverlo), o por valor a una extern fn (que copia los campos):
        nadie lo libera después de la llamada, así que va a un temporal."""
        if fn_name is None:
            return code
        if fn_name in self.extern_sigs:
            return self._capture_fresh_struct_temp(expr, code, env, out, pad)
        if fn_name in env and env[fn_name].name == FN_MARK and fn_name not in self.fn_sigs:
            # un valor fn presta los structs que recibe y nunca devuelve uno de
            # ellos (contrato): un struct fresco se suelta al terminar la sentencia
            return self._capture_fresh_struct_temp(expr, code, env, out, pad)
        if fn_name not in self.fn_sigs or fn_name in self.task_sigs:
            return code
        if index in self.consumed_params.get(fn_name, ()):
            return code
        params = self.fn_sigs[fn_name][0]
        if index < len(params) and params[index] is not None and params[index].name in ("Option", "Result"):
            # un Option/Result recién armado (también Some(..) u Ok(..), que desde el
            # Paso 7c.2 son valores de una variante) va por su propia regla,
            # _capture_fresh_option_arg, que sabe cuándo la fn se lo queda
            return code
        ret_ty = self.fn_sigs[fn_name][1]
        if ret_ty is not None and self._struct_free_fn(ret_ty) is not None:
            # la fn devuelve un struct: si puede ser este mismo argumento, el
            # resultado es su dueño, no el temporal
            own = self.fn_ownership.get(fn_name)
            if own is None or own.ret_set is None or own.may_return_param(index):
                return code
        return self._capture_fresh_struct_temp(expr, code, env, out, pad)

    def _capture_fresh_str_concat_arg(self, expr, code, env, out, pad):
        """Un str fresco usado como argumento (de una llamada, un método o print)
        sin pasar por un `let`: un `+` (_is_fresh_str_concat_expr) o una llamada
        que devuelve un str propio (_is_fresh_str_call). Va a un temporal que
        _flush_pending_expr_temps libera al terminar la sentencia. Si no es
        fresco, devuelve `code` sin tocar. (Un `algo?` ya no llega acá: if_expr
        lo bajó a un let escondido, Paso 6d.2.)"""
        if not (self._is_fresh_str_concat_expr(expr, env) or self._is_fresh_str_call(expr)):
            return code
        tmp = self._new_tmp()
        out.append(f"{pad}const char* {tmp} = {code};")
        self.pending_expr_temps.append(tmp)
        return tmp

    def _delivered_value(self, inner, payload, code, env, out, pad):
        """El valor `inner` (struct, Vec o Map), ya generado como `code`,
        entregado a quien lo guarda como propio: fresco tal cual, de una dueña
        transferido, de un campo sacado, y lo prestado copiado."""
        if getattr(inner, "_slice_ok", False) or getattr(inner, "_view_ok", False):
            # un pedazo (`v[a..b]`, o el que devuelve una fn) guardado adentro de otro
            # Vec (2.5c): va tal cual, con cap = 0; no es dueño de nada y nadie lo
            # suelta (slices.py cuida que el Vec que mira siga ahí)
            return code
        if self._let_creates_fresh_owner(inner, mark_generic_new(inner), env):
            return code
        if isinstance(inner, Ident):
            root = inner.name
            if self._is_compound(payload.name):
                root = self._resolve_alias_root(root)
            if (root in self._opt_payload_of or self._is_owner(root)
                    or self._consume_flags.get(root) is not None):
                self._note_owner_transfer(inner, payload)
                return code
        elif isinstance(inner, FieldAccess):
            taken = self._take_owned_field(inner, payload, code, env, out, pad)
            if taken is not None:
                return taken
        return self._clone_value_expr(payload, code)

    def _owned_compound_value(self, expr, ty, env) -> bool:
        """True si `expr` (Option/Result/Chan) entrega algo ya propio que se puede
        guardar en un campo sin copiar: None, Some/Ok de algo fresco, Err (copia
        su mensaje), un Chan nuevo, o lo que en un `let` sería una dueña. Un
        literal adentro, una variable o un campo de otro struct se copian."""
        if isinstance(expr, (Ident, FieldAccess)):
            return False
        return self._let_creates_fresh_owner(expr, mark_generic_new(expr), env)

    def _option_payload_is_malloc(self, expr, ty, env) -> bool:
        """True si `expr` es c.recv() de un Chan<Struct>, v.get(i)/v.pop() de un
        Vec<Struct> o m.get(k) de un Map<K,Struct>: un Option<Struct> cuyo
        contenido es una copia propia en un bloque de malloc. No incluye
        Map.remove()."""
        if not (ty.name == "Option" and ty.args and self._is_compound(ty.args[0].name)):
            return False
        if not (isinstance(expr, MethodCall) and expr.method in ("recv", "try_recv", "get", "pop")):
            return False
        try:
            obj_ty = self.infer(expr.obj, env)
        except CodegenError:
            return False
        if expr.method in ("recv", "try_recv"):
            return obj_ty.name == CHAN_MARK
        if expr.method == "get" and obj_ty.name == MAP_MARK:
            return True  # Map.get() también clona
        return obj_ty.name == VEC_MARK

    def _program_uses_shared(self) -> bool:
        """True si el programa nombra el tipo Shared o llama a
        compartida_nueva (se mira una vez). Si no, _comp_fresca no pregunta
        nada: el resto de los programas genera el mismo C que antes."""
        uses = self._uses_shared
        if uses is None:
            from parser import Node
            seen = set()

            def looks(obj):
                if id(obj) in seen or obj is None or isinstance(obj, (str, int, float, bool)):
                    return False
                seen.add(id(obj))
                if isinstance(obj, TypeAnn):
                    return obj.name in RC_MARKS or any(looks(a) for a in obj.args)
                if isinstance(obj, Ident):
                    return obj.name in ("shared_new", "gpu_open", "gpu_open_cpu", "chan_new", "accept_chan")
                if isinstance(obj, (list, tuple)):
                    return any(looks(x) for x in obj)
                if isinstance(obj, dict):
                    return any(looks(x) for x in obj.values())
                if isinstance(obj, Node):
                    return any(looks(x) for x in vars(obj).values())
                return False

            uses = looks(self.program.items)
            self._uses_shared = uses
        return uses

    def _comp_fresh(self, expr, env) -> bool:
        """True si `expr` entrega una referencia contada nueva a un Chan, un Shared o un
        GpuVec: chan_new(n), shared_new(n), t.clone(), o una fn que devuelve una (siempre da una
        contada: ver _gen_return). Lo demás (una variable, un parámetro, un campo)
        es una referencia de otro."""
        if not self._program_uses_shared():
            return False   # el programa no usa ninguna: nada que preguntar
        try:
            if isinstance(expr, FieldAccess):
                # `mk().c`: el campo sale del struct temporal con su referencia (_take_temp_field)
                return self.infer(expr, env).name in RC_MARKS and self._temp_field(expr, env) is not None
            if isinstance(expr, Call) and isinstance(expr.callee, Ident):
                if expr.callee.name in ("shared_new", "chan_new"):
                    return True
                if expr.callee.name in BUILTIN_SIGS:
                    return False
                return self.infer(expr, env).name in RC_MARKS
            if isinstance(expr, MethodCall) and expr.method == "clone":
                return self.infer(expr.obj, env).name == COMP_MARK
            if isinstance(expr, MethodCall) and expr.method == "join":
                return self.infer(expr, env).name in RC_MARKS   # lo que devuelve una task
            if self._is_vec_replace(expr, env):
                return self.infer(expr, env).name in RC_MARKS   # el elemento viejo sale propio
        except CodegenError:
            return False
        return False

    def _comp_owned(self, expr, code, env, out, pad):
        """Una referencia propia a lo que da `expr`: la nueva tal cual, la de
        otro con incref (el C de la expresión se evalúa una sola vez)."""
        if self._comp_fresh(expr, env):
            return code
        ctype, incref, _ = self._rc_c(self.infer(expr, env))
        if not self._RE_C_IDENT.fullmatch(code) and not self._expr_simple(expr):
            tmp = self._new_tmp()
            out.append(f"{pad}{ctype} {tmp} = {code};")
            code = tmp
        return f"{incref}({code})"

    def _capture_fresh_comp_arg(self, expr, code, env, out, pad):
        """`f(shared_new(n))`, `f(t.clone())`: nadie es dueño de esa
        referencia, así que va a un temporal que se suelta al terminar la
        sentencia (la fn la usa prestada; si la devuelve, devuelve una suya).

        `f(s, s.c)`: la fn puede poner otra en `s.c` mientras usa la que recibió, así que la
        sentencia cuenta la suya hasta que termina. Una variable no hace falta contarla: solo
        quien llama puede reasignarla."""
        if not self._program_uses_shared():
            return code
        if not self._comp_fresh(expr, env):
            if isinstance(expr, Ident):
                return code
            try:
                if self.infer(expr, env).name not in RC_MARKS:
                    return code
            except CodegenError:
                return code
            code = self._comp_owned(expr, code, env, out, pad)
        ty = self.infer(expr, env)
        tmp = self._new_tmp()
        out.append(f"{pad}{self.c_type(ty)} {tmp} = {code};")
        drop = self._live_drop_fn(ty, "comp")
        self.pending_expr_temps.append(f"dropfree:{drop}:{tmp}")
        return tmp

    def _let_creates_fresh_owner(self, expr, new_mark, env) -> bool:
        """True si `expr` (el lado derecho de un `let`) entrega un valor nuevo,
        del que la variable pasa a ser dueña: un struct literal, vec_new()/
        map_new(), .join() de una Task<Struct>, un `+` o un s[i] de str, una
        llamada a una fn/task que siempre entrega uno nuevo (fresh_str_fns,
        fresh_owned_fns, el contrato de un valor fn), una extern fn con retorno
        struct/str/Result, recv()/pop()/get()/replace(), `algo?` fresco, un
        Some/Ok de algo fresco... Lo demás (una variable, un campo, una llamada
        que puede devolver un alias) no es fresco: la variable no queda dueña
        (sin double free). Tiene que coincidir con el checker
        (_is_fresh_str_concat) sobre quién es dueño de qué."""
        if new_mark in (VEC_MARK, MAP_MARK) or isinstance(expr, (StructLit, ArrayLit)) or is_enum_new(expr):
            return True
        if isinstance(expr, Call) and isinstance(expr.callee, Ident) and expr.callee.name == "accept_chan":
            # the reference that inject_chan() already counted, taken out of its
            # slot: the variable owns it (Paso 6d.1; before, the `while let`
            # that took it apart was its owner, and the `let` copied it)
            return True
        if self._comp_fresh(expr, env):
            return True
        if isinstance(expr, FieldAccess) and self._temp_field(expr, env) is not None:
            return True  # campo sacado de un struct temporal
        if isinstance(expr, MethodCall) and expr.method == "join":
            obj_ty = self.infer(expr.obj, env)
            return obj_ty.name == TASK_MARK
        if self._is_fresh_str_call(expr):
            return True
        # una llamada directa a una fn/task que fresh_owned_fns marcó siempre
        # fresca
        if isinstance(expr, Call) and isinstance(expr.callee, Ident) and self.fresh_owned_fns.get(
            expr.callee.name, False
        ):
            return True
        if (isinstance(expr, Call) and isinstance(expr.callee, Ident)
                and getattr(expr.callee, "is_fn_value", False)):
            # contrato del tipo fn(...): una llamada a través de un valor fn
            # devuelve siempre algo nuevo
            ret = getattr(expr.callee, "fn_value_return", None)
            return ret is not None and self._is_ownable_type(ret)
        if isinstance(expr, Call) and isinstance(expr.callee, Ident):
            # una fn que devuelve siempre su parámetro k, llamada con un valor fresco
            # en k (`pasar(armar(4))`): el resultado es ese valor fresco
            own = self.fn_ownership.get(expr.callee.name)
            k = own.ret_param if own is not None else None
            if k is not None and k < len(expr.args) and \
                    self._let_creates_fresh_owner(expr.args[k], mark_generic_new(expr.args[k]), env):
                return True
        # una extern fn con retorno struct, str o Result<T>: siempre fresco
        if self._is_fresh_extern_call(expr):
            return True
        if self._is_fresh_map_remove(expr, env):
            return True
        if self._is_fresh_vec_pop(expr, env):
            return True
        if self._is_vec_replace(expr, env):
            return True  # el valor viejo sale del Vec, propio
        if self._is_fresh_vec_get_struct(expr, env):
            return True
        if isinstance(expr, MethodCall) and expr.method == "get":
            # Map.get() también devuelve una copia propia
            try:
                ty = self.infer(expr, env)
            except CodegenError:
                ty = None
            if ty is not None and self._option_payload_is_malloc(expr, ty, env):
                return True
        if self._is_fresh_result_producer(expr, env):
            return True
        # `let a = ch.recv()` de un Chan<str>/Chan<Struct>: siempre fresco, el
        # nodo trae su propia copia.
        if isinstance(expr, MethodCall) and expr.method in ("recv", "try_recv"):
            obj_ty = self.infer(expr.obj, env)
            if obj_ty.name == CHAN_MARK:
                inner = obj_ty.args[0] if obj_ty.args else T_I32
                # el Vec/Map de un Chan<Vec<T>>/Chan<Map<K,V>> llega movido (también un
                # Option/Result con dueño)
                return self._element_has_owner(inner)
        return self._is_fresh_str_concat_expr(expr, env)

    def _element_has_owner(self, ty) -> bool:
        """An element (of a Vec, a Map or a Chan) that has an owner of its own:
        pop(), remove() and recv() hand it over, and whoever gets it owns it. A
        struct or enum, a str, a Vec or a Map, a Chan (a counted reference: Bug
        #107), or an Option/Result with an owner inside. The one list for those
        three and for `let` (before it was written five times, and the Chan was
        missing in some)."""
        return (self._is_compound(ty.name) or ty.name in ("str", VEC_MARK, MAP_MARK, *RC_MARKS)
                or (ty.name in ("Option", "Result") and self._owned_compound_field(ty)))

    def _is_fresh_vec_pop(self, expr, env) -> bool:
        """True si `expr` es .pop() de un Vec cuyo elemento tiene dueño (struct,
        str, Vec, Option con dueño): pop() baja len antes de envolver el valor,
        así que el Vec deja de ser su dueño (free solo recorre [0, len)) y el
        Some(...) no tiene otra dueña que la variable que lo recibe."""
        inner_ty = pop_element(expr, lambda e: self.infer(e, env))
        if inner_ty is None:
            return False
        # Vec<Vec<T>> (el de adentro, movido), Vec<Option<T>> con dueño, Vec<Chan>
        return self._element_has_owner(inner_ty)

    def _is_vec_replace(self, expr, env) -> bool:
        """`v.replace(i, x)`: devuelve el elemento que estaba, que ya no es parte
        del Vec; quien lo recibe es su dueño."""
        if not (isinstance(expr, MethodCall) and expr.method == "replace"):
            return False
        try:
            return self.infer(expr.obj, env).name == VEC_MARK
        except CodegenError:
            return False

    def _is_fresh_vec_get_struct(self, expr, env) -> bool:
        """True si `expr` es .get() de un Vec<Struct> (o de un Vec/Map cuyo
        elemento se clona): get() devuelve una copia propia, sin alias con el
        contenedor (el slot no tiene una dirección estable: un push puede
        reallocar el buffer)."""
        if not (isinstance(expr, MethodCall) and expr.method == "get"):
            return False
        obj_ty = self.infer(expr.obj, env)
        if obj_ty.name == MAP_MARK:
            # Map<K,Vec<T>>.get() y Map<K,Map<..>>.get() clonan lo guardado (propio)
            val_ty = obj_ty.args[1] if len(obj_ty.args) > 1 else T_I32
            return val_ty.name in (VEC_MARK, MAP_MARK) or (
                val_ty.name in ("Option", "Result") and self._owned_compound_field(val_ty))
        if obj_ty.name != VEC_MARK:
            return False
        inner_ty = obj_ty.args[0] if obj_ty.args else T_I32
        # Vec<Vec<T>>.get() clona el de adentro; también Vec<Option<T>> con dueño
        return (self._is_compound(inner_ty.name) or inner_ty.name in (VEC_MARK, MAP_MARK)
                or (inner_ty.name in ("Option", "Result") and self._owned_compound_field(inner_ty)))

    def _is_fresh_map_remove(self, expr, env) -> bool:
        """True si `expr` es .remove() de un Map cuyo valor tiene dueño (struct,
        str, Vec, Map): remove() deja una tumba en la entrada antes de devolver
        el valor, así que el Map deja de ser su dueño (free solo recorre las
        entradas ocupadas) y el Some(...) no tiene otra dueña. El Map siempre
        guarda un str propio (set() lo copia), así que un str sacado también es
        propio."""
        if not (isinstance(expr, MethodCall) and expr.method == "remove"):
            return False
        obj_ty = self.infer(expr.obj, env)
        if obj_ty.name != MAP_MARK:
            return False
        val_ty = obj_ty.args[1] if len(obj_ty.args) > 1 else T_I32
        # también Map<K,Vec<T>> (remove entrega el Vec guardado), un Map y un Chan
        return self._element_has_owner(val_ty)

    def _is_fresh_chan_recv(self, expr, env) -> bool:
        """`c.recv()`/`c.try_recv()` entrega lo que llegó por el canal, sin otro
        dueño: un str (el nodo lo copió), un struct, un Vec/Map o un Option/
        Result con dueño."""
        if not (isinstance(expr, MethodCall) and expr.method in ("recv", "try_recv")):
            return False
        try:
            obj_ty = self.infer(expr.obj, env)
        except CodegenError:
            return False
        if obj_ty.name != CHAN_MARK:
            return False
        inner = obj_ty.args[0] if obj_ty.args else T_I32
        return self._element_has_owner(inner)

    def _option_fresh_owned_kind(self, expr, env):
        """Si `expr` es un get()/pop()/remove() que entrega un Option fresco (ver
        las funciones de arriba), el nombre con el que se libera lo de adentro:
        'str' o el nombre de un struct. Si no, None. Sirve para un Option fresco
        usado directo, sin variable (`print(v.get(i))`)."""
        if (self._is_fresh_vec_get_struct(expr, env) or self._is_fresh_vec_pop(expr, env)
                or self._is_fresh_map_remove(expr, env) or self._is_fresh_chan_recv(expr, env)):
            # el tipo de lo que trae el Option (en un Map no es el primer argumento:
            # ese es la clave)
            opt_ty = self.infer(expr, env)
            return (opt_ty.args[0] if opt_ty.args else T_I32).name
        return None
