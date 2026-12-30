"""Mixin TiposC de Codegen (paso C6): los tipos de SCAR en C. c_type, las
plantillas por tipo (Vec, Map, Chan, Option/Result, fn), los genéricos
monomorfizados y qué tipo soporta el backend.
"""

from arrays import MAX_VALUE_BYTES, too_big_text
from i18n import tr
import copy

from parser import (FnDecl, LetStmt, ReturnStmt, ExprStmt, IfStmt, Ident, BinOp, UnaryOp, Call,
    PrintExpr, WhileStmt, ForStmt, AssignStmt, FieldAccess, IndexExpr,
    StructLit, ArrayLit, SpawnExpr, MethodCall,
    EnumNew, EnumTag, EnumPayload,
)
from types_ import TypeAnn, T_I32, T_STR, T_F32
import prelude

from . import runtime as runtime_c
from .common import (
    _CONTINUES,
    C_TYPE, CHAN_MARK, CodegenError, FILE_MARK, FN_MARK, GENERIC_NAMES, LISTENER_MARK,
    MAP_MARK, PIPE_MARK, SOCKET_MARK, TASK_MARK, VEC_MARK, COMP_MARK,
)
from .common import GPU_MARK, GPUVEC_MARK, RC_MARKS



def _unnamed_task(ty):
    """El tipo con cada Task<T, nombre> de adentro como Task<T>: el nombre de la
    tarea no cambia nada en C (todo handle es un TaskHandle)."""
    if not ty.args:
        return ty
    args = [_unnamed_task(a) for a in ty.args]
    if ty.name == TASK_MARK:
        args = args[:1]
    if args == list(ty.args):
        return ty
    fresh = TypeAnn(ty.name, args)
    for k, v in vars(ty).items():
        if k not in ("name", "args"):
            setattr(fresh, k, v)
    return fresh

class CTypes:
    # ---- soporte de tipos ----
    def _canon(self, ty):
        """Tipo canónico: sustituye los T de la instancia actual (_tbind) y
        cambia todo struct genérico concreto por su monomorfización, a cualquier
        profundidad (Vec<Nodo<f64>> -> Vec<Nodo_f64>)."""
        if ty is None:
            return None
        b = self._tbind
        if b and not ty.args and ty.name in b:
            return b[ty.name]
        if ty.name in self.generic_structs:
            args = [self._canon(a) for a in (ty.args or [T_I32])]
            return TypeAnn(self._ensure_generic_struct_instance(ty.name, args))
        if ty.name in self.generic_enums and ty.args:
            args = [self._canon(a) for a in ty.args]
            return TypeAnn(self._ensure_generic_enum_instance(ty.name, args))
        if ty.args:
            return TypeAnn(ty.name, [self._canon(a) for a in ty.args])
        return ty

    def _mentions_param(self, ty: TypeAnn, type_params) -> bool:
        if ty.name in type_params and not ty.args:
            return True
        return any(self._mentions_param(a, type_params) for a in ty.args)

    def _type_supported_generic_field(self, ty: TypeAnn, type_params) -> bool:
        """Como _type_supported, para el tipo de un campo o parámetro de un struct
        o fn genérico: acepta un T suelto o anidado en un contenedor (Vec<T>, el V
        de Map<K,T>, Option<T>...). El T recién es un tipo real en cada instancia
        (y ahí se valida de verdad), así que esto solo descarta combinaciones que
        el backend nunca podría generar. Un tipo sin ningún T va a
        _type_supported."""
        if ty.name in type_params and not ty.args:
            return True
        if (ty.name in GENERIC_NAMES or ty.name == FN_MARK) and any(
                self._mentions_param(a, type_params) for a in ty.args):
            # Option<T> / Result<T> / fn(T, T) -> bool: se valida al monomorfizar
            return all(self._type_supported_generic_field(a, type_params) for a in ty.args)
        if ty.name in self.generic_structs or ty.name in self.generic_enums:
            # otro struct o enum genérico (Nodo<T>, Arbol<T>) como campo o elemento
            return all(self._type_supported_generic_field(a, type_params) for a in ty.args)
        if ty.name == VEC_MARK:
            inner = ty.args[0] if ty.args else T_I32
            if inner.name in type_params and not inner.args:
                return True
            if (inner.name in self.generic_structs or inner.name in self.generic_enums
                    or self._mentions_param(inner, type_params)):
                # también anidado (Vec<Option<T>>, Vec<Vec<T>>, Vec<Map<str, T>>...)
                return self._type_supported_generic_field(inner, type_params)
            return self._type_supported(ty)
        if ty.name == MAP_MARK:
            key_ty = ty.args[0] if ty.args else T_I32
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            if key_ty.name in type_params:
                return False
            if val_ty.name in type_params and not val_ty.args:
                return key_ty.name in C_TYPE
            if self._mentions_param(val_ty, type_params):
                # Map<K, Vec<T>>, Map<K, Option<T>>...
                return key_ty.name in C_TYPE and self._type_supported_generic_field(val_ty, type_params)
            return self._type_supported(ty)
        if ty.name == CHAN_MARK and ty.args and self._mentions_param(ty.args[0], type_params):
            # Chan<T>, Chan<Vec<T>>... (se valida al monomorfizar)
            inner = ty.args[0]
            return (inner.name in type_params and not inner.args) or \
                self._type_supported_generic_field(inner, type_params)
        return self._type_supported(ty)

    def _is_known_struct(self, name) -> bool:
        """Un struct o un enum del programa, ya registrado o todavía no (2.7,
        pieza 1): mientras se validan los campos, un struct puede nombrar a otro
        de más abajo o a sí mismo."""
        return (name in self.structs or name in self.struct_names
                or name in self.enums or name in self.enum_names)

    def _is_compound(self, name) -> bool:
        """Un struct o un enum del usuario (2.7): en C, un puntero a un bloque
        del heap con su familia de funciones ({T}_free, {T}_free_fields,
        {T}_clone, {T}_moveout, {T}_detach_fields, scar_fmt_{T}), que es lo
        único que mira el resto del generador para soltar, copiar, mover e
        imprimir. Lo que depende de los campos (construir con { }, leer un
        campo) sigue siendo solo de los structs (self.structs)."""
        return name in self.structs or name in self.enums

    def _type_supported(self, ty: TypeAnn) -> bool:
        if ty.name in C_TYPE or self._is_known_struct(ty.name):
            return True
        if ty.name in (FILE_MARK, SOCKET_MARK, LISTENER_MARK, PIPE_MARK):
            # File/Socket/Listener/Pipe como parámetro: un descriptor que la fn usa
            # prestado; pasarlo por valor no cambia quién lo cierra.
            return True
        if ty.name in RC_MARKS:
            # Shared/GpuVec: un puntero a su bloque, con su contador (shared.c, gpu.c)
            return True
        if ty.name == GPU_MARK:
            # la Gpu: un handle sin nada que liberar, como un Socket
            return True
        if ty.name in GENERIC_NAMES:
            # El T de un Option/Result: lo mismo que acepta _generic_c_type, a
            # cualquier profundidad (Option<Result<Option<T>>>...).
            inner = ty.args[0] if ty.args else T_I32
            if inner.name in C_TYPE or self._is_known_struct(inner.name):
                return True
            if inner.name in (FILE_MARK, SOCKET_MARK, LISTENER_MARK, PIPE_MARK, GPU_MARK, *RC_MARKS):
                # Option<Pipe>, Result<GpuVec<f32>>
                return True
            if inner.name in GENERIC_NAMES:
                return self._type_supported(inner)
            if inner.name == CHAN_MARK:
                # Option<Chan<T>>
                return self._type_supported(inner)
            if inner.name == FN_MARK:
                # Option<fn(..)>, lo que da get() sobre un Vec/Map de fns
                return self._type_supported(inner)
            if inner.name == TASK_MARK:
                # Option<Task<T, t>>: el handle apunta al contexto de la tarea, que es
                # de la región madre: el Option no es dueño de nada.
                return len(inner.args) >= 2
            if inner.name in (VEC_MARK, MAP_MARK):
                # Option<Vec<T>>, Result<Map<K,V>>...: el Vec/Map interno se valida con
                # las mismas reglas que uno suelto.
                return self._type_supported(inner)
            return False
        if ty.name == CHAN_MARK:
            # Chan<T>: T primitivo o struct de usuario
            inner = ty.args[0] if ty.args else T_I32
            if inner.name in (VEC_MARK, MAP_MARK, "Option", "Result", FN_MARK, CHAN_MARK):
                # Chan<Vec<T>>, Chan<Map<K,V>>, Option, Result, fn y Chan
                return self._type_supported(inner)
            if inner.name == PIPE_MARK:
                return True  # Chan<Pipe>
            return inner.name in C_TYPE or self._is_known_struct(inner.name)
        if ty.name == VEC_MARK:
            # Vec<T>: T primitivo, str, struct de usuario o Chan (lo que acepte
            # _chan_c_type). Un Chan es una referencia compartida: el Vec no lo libera.
            inner = ty.args[0] if ty.args else T_I32
            return (
                inner.name in C_TYPE
                or self._is_known_struct(inner.name)
                or (inner.name == CHAN_MARK and self._type_supported(inner))
                # un Vec de handles (File/Socket/Listener/Pipe)
                or inner.name in (FILE_MARK, SOCKET_MARK, LISTENER_MARK, PIPE_MARK)
                or (inner.name == FN_MARK and self._type_supported(inner))
                # Vec<Task<T, t>> (los handles de varias tareas)
                or (inner.name == TASK_MARK and len(inner.args) >= 1)
                # Vec<Vec<T>>, a cualquier profundidad
                or (inner.name == VEC_MARK and self._type_supported(inner))
                # Vec<Option<T>> y Vec<Map<K,V>>
                or (inner.name in ("Option", "Result", MAP_MARK) and self._type_supported(inner))
            )
        if ty.name == MAP_MARK:
            # Map<K,V>: K primitivo (hace falta un scar_hash_<K>), V primitivo,
            # struct de usuario o Chan.
            key_ty = ty.args[0] if ty.args else T_I32
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            val_ok = (
                val_ty.name in C_TYPE
                or self._is_known_struct(val_ty.name)
                or (val_ty.name == CHAN_MARK and self._type_supported(val_ty))
                # Map<K, Vec<T>>, Map<K, Map<K2,V2>>, Map<K, Option<T>>, Map<K, fn(..)>,
                # Map<K, Pipe>
                or (val_ty.name in (VEC_MARK, MAP_MARK, "Option", "Result", FN_MARK) and self._type_supported(val_ty))
                or val_ty.name == PIPE_MARK
                or (val_ty.name == TASK_MARK and len(val_ty.args) >= 1)  # Map<K, Task<T, t>>
            )
            return key_ty.name in C_TYPE and val_ok
        if ty.name == FN_MARK:
            # fn(...) -> U: las mismas reglas que _fn_c_type, sin generar nada. No se
            # llama a _fn_c_type porque esto corre al recorrer las declaraciones, antes
            # de saber si hay tasks, y monomorfizar ahí emitía el panic equivocado.
            return all(t.name in C_TYPE or self._is_known_struct(t.name) or self._type_supported(t)
                       for t in ty.args)
        # lo demás no tiene representación en C
        return False

    def c_type(self, ty: TypeAnn) -> str:
        """Tipo de C para un tipo de SCAR. Un struct de usuario es siempre
        puntero; Option/Result, siempre struct por valor (ver el docstring del
        módulo)."""
        if ty.name in C_TYPE:
            return C_TYPE[ty.name]
        # En C todo handle de tarea es igual: Option<Task<i32, a>> y
        # Option<Task<i32, b>> son el mismo tipo de C, y se generan una vez
        # (si no, el typedef Option_Task_i32 salía dos veces).
        ty = _unnamed_task(ty)
        if ty.name in self.generic_structs:
            # struct genérico: c_type() solo ve su instancia concreta ('Caja_i32'),
            # que es un puntero como cualquier struct
            concrete_args = ty.args if ty.args else [T_I32]
            mangled = self._ensure_generic_struct_instance(ty.name, concrete_args)
            return self._compound_c_type(mangled)
        if self._is_compound(ty.name):
            return self._compound_c_type(ty.name)
        if ty.name in self.extern_types:
            # `extern type Nombre`: `typedef void* Nombre;` en el preámbulo, así que
            # en C se llama igual que en SCAR
            return ty.name
        if ty.name in GENERIC_NAMES:
            return self._generic_c_type(ty)
        if ty.name == FN_MARK:
            return self._fn_c_type(ty)
        if ty.name == TASK_MARK:
            # TaskHandle no se monomorfiza: el tipo interno solo importa en .join(),
            # al castear el void* de vuelta
            return "TaskHandle"
        if ty.name == CHAN_MARK:
            return self._chan_c_type(ty)
        if ty.name == PIPE_MARK:
            return self._pipe_c_type()
        if ty.name == COMP_MARK:
            self.needs_shared = True   # el runtime de shared.c
            return "ScarShared*"
        if ty.name in (GPU_MARK, GPUVEC_MARK):
            self._gpu_c_type()
            return "ScarGpu" if ty.name == GPU_MARK else "ScarGpuVec*"
        if ty.name == FILE_MARK:
            return self._file_c_type()
        if ty.name == SOCKET_MARK:
            return self._socket_c_type()
        if ty.name == LISTENER_MARK:
            return self._listener_c_type()
        if ty.name == VEC_MARK:
            return self._vec_c_type(ty)
        if ty.name == MAP_MARK:
            return self._map_c_type(ty)
        raise CodegenError(tr(f"type not supported by the C backend: {ty!r}",
            f"tipo no soportado por el backend de C: {ty!r}"))

    def _mangled_name(self, ty: TypeAnn) -> str:
        """El fragmento de nombre de un tipo dentro del nombre de una
        monomorfización. Para un tipo simple es su nombre; para un tipo con
        argumentos baja recursivamente, así Option<Option<i32>> y
        Option<Option<f64>> no comparten nombre de C."""
        if ty.name in GENERIC_NAMES:
            inner = ty.args[0] if ty.args else T_I32
            return f"{ty.name}_{self._mangled_name(inner)}"
        if ty.name == CHAN_MARK:
            # Chan<T> se llama "Chan" sea cual sea su T: sin esto, Vec<Chan<i32>> y
            # Vec<Chan<f64>> tendrían el mismo nombre de C
            inner = ty.args[0] if ty.args else T_I32
            return f"{ty.name}_{self._mangled_name(inner)}"
        if ty.name == VEC_MARK:
            # lo mismo con Vec: Option<Vec<A>> y Option<Vec<B>> no pueden compartir
            # nombre
            inner = ty.args[0] if ty.args else T_I32
            return f"{ty.name}_{self._mangled_name(inner)}"
        if ty.name == MAP_MARK:
            # Map<K,V> -> "Map_<K>_<V>", el mismo sufijo que arma _map_c_type
            key_ty = ty.args[0] if ty.args else T_I32
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            return f"{ty.name}_{key_ty.name}_{self._mangled_name(val_ty)}"
        if ty.name == FN_MARK:
            # por su firma (Fn_i32_i32), como el typedef de _fn_c_type
            return self._fn_c_type(ty)
        if ty.name == TASK_MARK and ty.args:
            # en C todo handle es un TaskHandle: el nombre va por la T (un
            # Vec<Task<i32, a>> y un Vec<Task<i32>> son el mismo Vec de C)
            return f"Task_{self._mangled_name(ty.args[0])}"
        return ty.name

    def _generic_c_type(self, ty: TypeAnn) -> str:
        inner = ty.args[0] if ty.args else T_I32
        # El T de un Option/Result puede ser: primitivo, str, File/Socket/
        # Listener, un `extern type`, un struct de usuario, otro Option/Result
        # (a cualquier profundidad), Chan, Vec o Map. Todos se guardan por valor en
        # el campo `value`; el typedef interno se genera antes que el externo
        # (c_type(inner) lo agrega a generic_defs primero).
        _SIMPLE_MARKS = (FILE_MARK, SOCKET_MARK, LISTENER_MARK, PIPE_MARK, GPU_MARK, *RC_MARKS)
        # Con Chan<U> adentro, el Option no libera nada (un Chan es una
        # referencia compartida). Con Vec/Map, struct o str adentro, ver
        # {c_name}_free más abajo.
        if (
            inner.name not in C_TYPE
            and inner.name not in _SIMPLE_MARKS
            and not self._is_compound(inner.name)
            and inner.name not in GENERIC_NAMES
            and inner.name not in self.extern_types
            and inner.name != CHAN_MARK
            and inner.name != VEC_MARK
            and inner.name != MAP_MARK
            and inner.name != FN_MARK  # Option<fn(..)> (el get de un Vec/Map de fns)
            and inner.name != TASK_MARK  # Option<Task<T, t>> (una tarea lanzada más tarde)
        ):
            raise CodegenError(
                tr(f"{ty!r}: the C backend only supports {ty.name}<T> with T "
                f"primitive (i32/i64/f64/str/bool), File, Socket, Listener, "
                f"user struct, Chan<U>, Vec<U>, Map<K,V>, a type "
                f"declared with 'extern type', or another Option/Result, got {inner!r}",
                    f"{ty!r}: el backend de C solo soporta {ty.name}<T> con T "
                f"primitivo (i32/i64/f64/str/bool), File, Socket, Listener, "
                f"struct de usuario, Chan<U>, Vec<U>, Map<K,V>, un tipo "
                f"declarado con 'extern type', u otro Option/Result, se dio {inner!r}")
            )
        # La clave es el TypeAnn interno completo, no solo su nombre:
        # Option<Option<i32>> y Option<Option<f64>> tienen el mismo inner.name.
        key = (ty.name, inner)
        if key in self.generic_types:
            return self.generic_types[key]
        c_name = f"{ty.name}_{self._mangled_name(inner)}"
        self.generic_types[key] = c_name
        # The C type of T goes first: its definition (or that of what it holds)
        # has to exist for this enum's one.
        if inner.name != "void":
            self.c_type(inner)
        # An instance of the prelude enums, `enum Option<T> { None  Some(T) }` and
        # `enum Result<T> { Err(str)  Ok(T) }`: it goes in self.enums like any
        # enum, and its functions (constructors, free, clone) are written by the
        # same generator (gen_enum), after the bodies (_prelude_enums_pass), when
        # it is known which instances there are.
        variants = prelude.variants(ty.name, [inner])
        self.enums[c_name] = variants
        self.prelude_instances[c_name] = ty.name
        self._type_def(c_name, self._enum_typedef(c_name, variants),
                       [self._datum_c(t) for _, kinds in variants for t in kinds])
        if ty.name == "Option" and inner.name == "str":
            # Option_str_free frees the str with scar_free
            self.needs_option_str_free = True
        return c_name

    def _fn_c_type(self, ty: TypeAnn) -> str:
        """fn(T1, T2) -> U -> un typedef de puntero a función de C, uno por firma
        (self.fn_types). Se devuelve un nombre de tipo simple, nunca la sintaxis
        de C (`int32_t (*f)(int32_t)`, con el nombre de la variable en el medio),
        así el resto del backend sigue usando `f"{self.c_type(t)} {name}"`."""
        param_tys, ret_ty = ty.args[:-1], ty.args[-1]
        # Primitivos, str, structs y Vec/Map (prestados), Option/Result/Chan en la
        # firma y un struct de retorno: por el contrato del tipo fn
        # (type_checker._chequear_contrato_fn_valor) una llamada a través de él es
        # como cualquier otra: lo que devuelve es nuevo.
        for t in ty.args:
            if t.name in C_TYPE or self._is_compound(t.name):
                continue
            if not self._type_supported(t):
                raise CodegenError(
                    tr(f"{ty!r}: the C backend does not support {t!r} in the signature of a "
                    f"function used as a value",
                        f"{ty!r}: el backend de C no soporta {t!r} en la firma de una "
                    f"función usada como valor")
                )
        key = tuple(ty.args)
        if key in self.fn_types:
            return self.fn_types[key]
        # nombre legible y único: 'Fn_i32_i32' para 'fn(i32) -> i32',
        # 'Fn_str_bool_void' para 'fn(str, bool)'
        c_name = "Fn_" + "_".join(self._mangled_name(t) for t in ty.args)
        self.fn_types[key] = c_name
        # un Vec se presta por puntero, como en la firma de la fn que
        # se guarda: el checker solo deja guardar una que lo recibe prestado
        param_c = ", ".join(C_TYPE[t.name] if t.name in C_TYPE
                            else self.c_type(t) + ("*" if self._lives_in_place(t) else "")
                            for t in param_tys) if param_tys else "void"
        ret_c = C_TYPE[ret_ty.name] if ret_ty.name in C_TYPE else self.c_type(ret_ty)
        # Con un Vec/Map/Option... en la firma, el typedef es uno más de los
        # tipos ordenados (_type_def): va después de los que nombra.
        lines = [f"typedef struct {t.name} {t.name};"   # C11 deja repetirlo
                 for t in ty.args if self._is_compound(t.name)]
        lines.append(f"typedef {ret_c} (*{c_name})({param_c});")
        if self._late_fn(ty):
            self._type_def(c_name, "\n".join(lines),
                           [ret_c] + [p.strip() for p in param_c.split(",")])
        else:
            self.fn_typedefs.extend(lines)
        return c_name

    def _chan_c_type(self, ty: TypeAnn) -> str:
        """Chan<T> -> puntero a una cola enlazada con mutex, monomorfizada por T.
        Un canal es una referencia compartida (como ScarChan en el intérprete):
        chan_new() reserva una vez, y pasar el Chan a una task copia el puntero,
        no la cola. Su vida la lleva un contador de referencias atómico.

        send() mueve el valor al nodo de la cola (el checker ya lo da por movido),
        y recv() se lo entrega al receptor, que queda como su dueño. Un struct
        viaja por valor dentro del nodo, y lo que tenga en la arena del emisor
        pasa a malloc: el nodo cruza de tarea y esa arena puede liberarse antes
        de que el receptor lo lea."""
        (inner, inner_is_struct, inner_is_cont, inner_is_value, suf,
         key) = self._chan_element(
            ty)
        _r = self._chan_already_generated(key)
        if _r is not _CONTINUES:
            return _r
        c_name, inner_c, cont_free, node_name, impl_name, opt_c_name = self._chan_node(
            inner, inner_is_struct, inner_is_cont, inner_is_value, suf, key)
        (cancel_line, send_cancel_line, send_wait_block,
         recv_wait_block) = self._chan_waits(
            inner, inner_is_struct, inner_is_cont, inner_is_value, suf, cont_free)
        return self._chan_assembled(
            inner, inner_is_struct, inner_is_cont, inner_is_value, suf, c_name, inner_c,
            cont_free, node_name, impl_name, opt_c_name, cancel_line, send_cancel_line,
            send_wait_block, recv_wait_block)

    def _chan_element(self, ty):
        """El tipo del elemento (struct, contenedor, valor), su sufijo y los
        chequeos de lo que el backend soporta."""
        inner = ty.args[0] if ty.args else T_I32
        compound = self._is_compound(inner.name)
        # Chan<Struct> con el struct en un bloque: el nodo es ese bloque (el
        # valor es su primer miembro) y recv() lo entrega entero. Por valor, el
        # struct viaja en el nodo como un valor más (inner_is_value).
        inner_is_struct = compound and not self._compound_by_value(inner.name)
        # Chan<Vec<T>>/Chan<Map<K,V>>: el handle viaja por valor en el nodo, send()
        # lo mueve (sacando de la arena del emisor los structs que contenga) y
        # recv() lo entrega entero.
        inner_is_cont = inner.name in (VEC_MARK, MAP_MARK) and self._type_supported(inner)
        # Option/Result, fn, Pipe y otro Chan también viajan por valor en el nodo.
        # Si el canal se libera con mensajes sin leer, un Option/Result con dueño
        # se suelta (_lineas_liberar_dueno) y un Chan descuenta su referencia.
        inner_is_value = (inner.name in ("Option", "Result", FN_MARK, CHAN_MARK) and self._type_supported(inner)) \
            or inner.name == PIPE_MARK or (compound and not inner_is_struct)
        if inner_is_value:
            inner_is_cont = True
        suf = self._mangled_name(inner)
        if inner.name not in C_TYPE and not compound and not inner_is_cont:
            raise CodegenError(
                tr(f"{ty!r}: the C backend only supports Chan<T> with T primitive "
                f"(i32/i64/f64/str/bool), user struct, Vec, Map, Option, Result or "
                f"an fn, got {inner!r}",
                    f"{ty!r}: el backend de C solo soporta Chan<T> con T primitivo "
                f"(i32/i64/f64/str/bool), struct de usuario, Vec, Map, Option, Result o "
                f"una fn, se dio {inner!r}")
            )
        if compound and not self.has_tasks:
            # Chan<Struct> sin ninguna task en el programa no tiene con quién
            # comunicarse: se rechaza.
            raise CodegenError(
                tr(f"{ty!r}: Chan<{suf}> requires the program to have "
                f"at least one 'task' (a Chan<T> without any task has "
                f"nobody to talk to on the other side -- see "
                f"_chan_c_type)",
                    f"{ty!r}: Chan<{suf}> requiere que el programa tenga "
                f"al menos una 'task' (un Chan<T> sin ninguna task no "
                f"tiene con quién comunicarse del otro lado -- ver "
                f"_chan_c_type)")
            )
        self.uses_chan = True
        key = (CHAN_MARK, suf)
        return inner, inner_is_struct, inner_is_cont, inner_is_value, suf, key

    def _chan_already_generated(self, key):
        """Si el Chan de este tipo ya se generó, su nombre."""
        if key in self.chan_types:
            return self.chan_types[key]
        return _CONTINUES

    def _chan_node(self, inner, inner_is_struct, inner_is_cont, inner_is_value, suf, key):
        """El nombre del Chan, el tipo de su valor, el nodo de la cola y su
        liberación (para un elemento struct o contenedor, las funciones de
        apoyo)."""
        # (C8) se asignan solo en algunas ramas y la pasada las devuelve siempre
        cont_free = None
        c_name = f"Chan_{suf}"
        self.chan_types[key] = c_name
        inner_c = self.c_type(inner) if (inner_is_struct or inner_is_cont) else C_TYPE[inner.name]
        # Con T struct, el nodo guarda el struct por valor y como primer miembro:
        # &node->value == (void*)node (C11 6.7.2.1p15). recv() devuelve el nodo
        # como el struct, y el {Struct}_free del receptor libera el bloque entero.
        # Un malloc por mensaje en vez de dos.
        node_value_c = suf if inner_is_struct else inner_c
        if inner_is_value:
            cont_free = None
        elif inner_is_cont:
            if inner.name == VEC_MARK:
                cont_free = f"scar_vec_free_{self._mangled_name(inner.args[0] if inner.args else T_I32)}"
            else:
                k_t = inner.args[0] if inner.args else T_I32
                v_t = inner.args[1] if len(inner.args) > 1 else T_I32
                cont_free = f"scar_map_free_{k_t.name}_{self._mangled_name(v_t)}"
        node_name = f"ScarChanNode_{suf}"
        impl_name = f"ScarChanImpl_{suf}"
        # recv() devuelve Option<T>: Option_<T> tiene que existir antes
        opt_c_name = self._generic_c_type(TypeAnn("Option", [inner]))
        # Chan<Struct>: el struct opaco y su typedef de puntero van temprano, en
        # chan_typedefs (un puntero a un tipo incompleto no necesita su tamaño), y
        # la definición completa, en chan_struct_defs, después de las definiciones de tipos:
        # Option<Chan<Struct>> y Map<K, Chan<Struct>> necesitan el typedef antes.
        if inner_is_struct or inner_is_cont:
            # Prototipos tempranos de incref/decref: los usan funciones de Vec/Map que
            # se emiten antes de las definiciones de tipos, y sin prototipo gcc los declararía
            # implícitos y chocarían con la definición.
            self.chan_typedefs.append(
                f"struct {impl_name};\n"
                f"typedef struct {impl_name} {impl_name};\n"
                f"typedef {impl_name}* {c_name};\n"
                f"static {c_name} scar_chan_incref_{suf}({c_name} c);\n"
                f"static void scar_chan_decref_{suf}({c_name} c);"
            )
            self.chan_struct_defs.append(
                f"typedef struct {node_name} {{\n"
                f"    {node_value_c} value;\n"
                f"    struct {node_name} *next;\n"
                f"}} {node_name};\n"
                f"\n"
                f"struct {impl_name} {{\n"
                f"    {node_name} *head;\n"
                f"    {node_name} *tail;\n"
                # aviso para send() sin el candado: ¿hay nodos para reusar? Va
                # junto a la cola y al candado, que send() toca igual: al final,
                # compartía línea de caché con `giro`, que el otro hilo
                # reescribía en cada espera (medido: la ida y vuelta, ~12 %
                # más lenta). Cambia solo cuando la lista de libres pasa de
                # vacía a no vacía o al revés.
                f"    _Atomic int32_t has_free;\n"
                # avisos para el que gira (sin el candado): ¿hay mensajes?, ¿está
                # lleno? Los escriben send() y recv() bajo el candado, solo cuando
                # cambian (la cola pasa de vacía a no vacía, o se llena o deja de
                # estarlo). El que gira prueba el candado solo si el aviso dice
                # que vale la pena: probarlo todo el rato hacía que el que manda
                # lo encontrara tomado y se durmiera (medido en 12 núcleos:
                # mensajes_grandes, -4 % contra 0.1.0).
                f"    _Atomic int32_t has_messages;\n"
                f"    _Atomic int32_t full;\n"
                f"    int closed;\n"
                f"    pthread_mutex_t mu;\n"
                # Dos condvars, una por dirección: recv() espera en not_empty y send(), en
                # un canal acotado, en not_full. Así el camino normal usa
                # pthread_cond_signal() y despierta a un solo hilo; close() usa broadcast()
                # en las dos. Con una sola condvar despertaban todos los workers por cada
                # mensaje (medido: +36% de ciclos).
                f"    ScarCond not_empty;\n"
                f"    ScarCond not_full;\n"
                f"    _Atomic int refcount;\n"
                f"    int32_t cap;\n"
                f"    int32_t count;\n"
                # presupuesto de giro antes de dormir (scar_spin_adjust en
                # task_context.c): lo tocan solo los que esperan, nunca send()
                f"    _Atomic int32_t spin;\n"
                # el de send() a un canal lleno: va aparte (ver
                # SCAR_SPIN_MIN_SEND_NS en task_context.c)
                f"    _Atomic int32_t spin_send;\n"
                # nodos para reusar (solo canales de valores, no de structs: ver
                # scar_chan_recv); bajo `mu`
                f"    {node_name} *free_list;\n"
                f"    int32_t n_free;\n"
                f"}};"
            )
        else:
            # T primitivo o str: el bloque entero (typedef y funciones) va junto a
            # chan_typedefs
            self.chan_typedefs.append(
                f"typedef struct {node_name} {{\n"
                f"    {node_value_c} value;\n"
                f"    struct {node_name} *next;\n"
                f"}} {node_name};\n"
                f"\n"
                f"typedef struct {{\n"
                f"    {node_name} *head;\n"
                f"    {node_name} *tail;\n"
                # aviso para send() sin el candado: ¿hay nodos para reusar? Va
                # junto a la cola y al candado, que send() toca igual: al final,
                # compartía línea de caché con `giro`, que el otro hilo
                # reescribía en cada espera (medido: la ida y vuelta, ~12 %
                # más lenta). Cambia solo cuando la lista de libres pasa de
                # vacía a no vacía o al revés.
                f"    _Atomic int32_t has_free;\n"
                # avisos para el que gira (sin el candado): ¿hay mensajes?, ¿está
                # lleno? Los escriben send() y recv() bajo el candado, solo cuando
                # cambian (la cola pasa de vacía a no vacía, o se llena o deja de
                # estarlo). El que gira prueba el candado solo si el aviso dice
                # que vale la pena: probarlo todo el rato hacía que el que manda
                # lo encontrara tomado y se durmiera (medido en 12 núcleos:
                # mensajes_grandes, -4 % contra 0.1.0).
                f"    _Atomic int32_t has_messages;\n"
                f"    _Atomic int32_t full;\n"
                f"    int closed;\n"
                f"    pthread_mutex_t mu;\n"
                # Contador de referencias atómico: incref ocurre en el hilo que hace
                # spawn, pero decref puede ocurrir en varios hilos que terminan a la vez.
                # No usa `mu`, que protege la cola, un dato distinto de la vida del canal.
                f"    _Atomic int refcount;\n"
                # cap (0 = sin límite) y count (nodos encolados): se tocan siempre bajo
                # `mu`, como la cola.
                f"    int32_t cap;\n"
                f"    int32_t count;\n"
                # dos condvars, ver la rama de struct de arriba
                f"    ScarCond not_empty;\n"
                f"    ScarCond not_full;\n"
                f"    _Atomic int32_t spin;  // spin budget, see the struct branch\n"
                f"    _Atomic int32_t spin_send;  // the one of send(), see the struct branch\n"
                f"    {node_name} *free_list;   // nodes to reuse, see scar_chan_recv\n"
                f"    int32_t n_free;\n"
                f"}} {impl_name};\n"
                f"\n"
                f"typedef {impl_name}* {c_name};"
            )
        return c_name, inner_c, cont_free, node_name, impl_name, opt_c_name

    def _chan_waits(self, inner, inner_is_struct, inner_is_cont, inner_is_value, suf,
                      cont_free):
        """Las esperas de send y recv, con el chequeo de cancelación de la task, y
        cómo se suelta un nodo."""
        # el chequeo de cancelación solo existe si el programa tiene tasks
        cancel_line = "        scar_cancel_check();\n" if self.has_tasks else ""
        # send() reserva el nodo antes de esperar lugar, así que si lo cancelan
        # mientras espera tiene que soltarlo antes de desenrollar:
        # scar_cancel_check() salta sin pasar por ninguna limpieza. Se suelta como
        # en scar_chan_free_*: {T}_free para un struct (que lleva el encabezado de
        # B12 y los campos movidos), el str copiado y el nodo para str,
        # free(node) para el resto.
        # En un canal de valores (no de structs), send() arma el valor en un nodo
        # local, en la pila, y recién bajo el candado toma el nodo de verdad
        # (__scar_node: uno reusado o uno nuevo, ver scar_chan_send). Soltar es
        # liberar lo que tiene el valor y, si ya lo había, ese nodo.
        node_drop = (
            f"{suf}_free(({suf}*)node);" if inner_is_struct
            else ("".join(l.strip() + " " for l in self._free_owner_lines(inner, "node->value", ""))
                  + "free(__scar_node);") if inner_is_value
            else f"{cont_free}(node->value); free(__scar_node);" if inner_is_cont
            else "scar_free((char*)node->value); free(__scar_node);" if inner.name == "str"
            else "free(__scar_node);"
        )
        send_cancel_line = (
            "        if (__scar_ctx && atomic_load(&__scar_ctx->cancelled)) { " + node_drop + " scar_cancel_unwind(); }\n"
            if self.has_tasks else ""
        )
        # Espera sin timeout (pthread_cond_wait). Quien cancela a esta tarea la
        # despierta a propósito (scar_cancel_notify), así que antes de dormir el
        # hilo se registra en su ctx->wait_mu/wait_cond, todavía bajo c->mu, y se
        # vuelve a mirar `cancelled`: una cancelación puesta entre el chequeo del
        # principio del bucle y el wait se perdería, nadie volvería a señalizar.
        # Solo con tasks: sin ellas no hay TaskContext.
        send_wait_block = (
            "            if (__scar_spin == 0 && scar_worth_spinning()) {\n"
            "                // Before sleeping, check for a while whether room is freed: sleeping and waking\n"
            "                // a thread costs much more. The `full` flag is watched with pauses\n"
            "                // that get longer and longer, and the lock is tried (trylock) only\n"
            "                // when the flag says there is room. Once per call.\n"
            "                __scar_spin = 1;\n"
            "                pthread_mutex_unlock(&c->mu);\n"
            "                // the budget is time (ns): the same on any processor\n"
            "                long long __scar_end = scar_now_ns() + atomic_load_explicit(&c->spin_send, memory_order_relaxed);\n"
            "                int __scar_ready = 0;\n"
            "                for (int __scar_step = 1; ; __scar_step = __scar_step < 64 ? __scar_step * 2 : 64) {\n"
            "                    for (int __k = 0; __k < __scar_step; __k++) scar_cpu_pause();\n"
            "                    if (!atomic_load_explicit(&c->full, memory_order_relaxed)\n"
            "                        && pthread_mutex_trylock(&c->mu) == 0) {\n"
            "                        __scar_ready = c->count < c->cap || c->closed;\n"
            "                        pthread_mutex_unlock(&c->mu);\n"
            "                        if (__scar_ready) break;\n"
            "                    }\n"
            "                    if (scar_now_ns() >= __scar_end || scar_stop_spinning()) break;\n"
            "                }\n"
            "                scar_spin_adjust(&c->spin_send, __scar_ready, SCAR_SPIN_MIN_SEND_NS);\n"
            "                continue;\n"
            "            }\n"
            "            if (__scar_ctx && atomic_load(&__scar_ctx->cancelled)) {\n"
            "                pthread_mutex_unlock(&c->mu);\n"
            "                " + node_drop + "\n"
            "                scar_cancel_unwind();\n"
            "            }\n"
            "            if (__scar_ctx) {\n"
            "                pthread_mutex_lock(&__scar_ctx->wait_lock);\n"
            "                __scar_ctx->wait_mu = &c->mu;\n"
            "                __scar_ctx->wait_cond = &c->not_full;\n"
            "                pthread_mutex_unlock(&__scar_ctx->wait_lock);\n"
            "            }\n"
            "            int __scar_stuck = scar_wait_cond(&c->not_full, &c->mu, &__scar_wait);\n"
            "            if (__scar_ctx) {\n"
            "                pthread_mutex_lock(&__scar_ctx->wait_lock);\n"
            "                __scar_ctx->wait_mu = NULL;\n"
            "                __scar_ctx->wait_cond = NULL;\n"
            "                pthread_mutex_unlock(&__scar_ctx->wait_lock);\n"
            "            }\n"
            "            if (__scar_stuck) {\n"
            "                pthread_mutex_unlock(&c->mu);\n"
            "                " + node_drop + "\n"
            "                scar_panic(\"%s\", SCAR_DEADLOCK_MSG);\n"
            "            }\n"
            if self.has_tasks else
            # sin tasks nadie más puede vaciar el canal: esperar sería colgarse
            # para siempre
            "            pthread_mutex_unlock(&c->mu);\n"
            "            " + node_drop + "\n"
            "            scar_panic_main(\"%s\", SCAR_DEADLOCK_MSG);\n"
        )
        recv_wait_block = (
            "        if (__scar_spin == 0 && scar_worth_spinning()) {\n"
            "            // Before sleeping, check for a while whether a message arrives: sleeping and waking\n"
            "            // a thread costs much more. The `has_messages` flag is watched with\n"
            "            // pauses that get longer and longer, and the lock is tried (trylock)\n"
            "            // only when the flag says there is something. Once per call.\n"
            "            __scar_spin = 1;\n"
            "            pthread_mutex_unlock(&c->mu);\n"
            "            // the budget is time (ns): the same on any processor\n"
            "            long long __scar_end = scar_now_ns() + atomic_load_explicit(&c->spin, memory_order_relaxed);\n"
            "            int __scar_ready = 0;\n"
            "            for (int __scar_step = 1; ; __scar_step = __scar_step < 64 ? __scar_step * 2 : 64) {\n"
            "                for (int __k = 0; __k < __scar_step; __k++) scar_cpu_pause();\n"
            "                if (atomic_load_explicit(&c->has_messages, memory_order_relaxed)\n"
            "                    && pthread_mutex_trylock(&c->mu) == 0) {\n"
            "                    __scar_ready = c->head != NULL || c->closed;\n"
            "                    pthread_mutex_unlock(&c->mu);\n"
            "                    if (__scar_ready) break;\n"
            "                }\n"
            "                if (scar_now_ns() >= __scar_end || scar_stop_spinning()) break;\n"
            "            }\n"
            "            scar_spin_adjust(&c->spin, __scar_ready, SCAR_SPIN_MIN_NS);\n"
            "            continue;\n"
            "        }\n"
            "        if (__scar_ctx && atomic_load(&__scar_ctx->cancelled)) {\n"
            "            pthread_mutex_unlock(&c->mu);\n"
            "            scar_cancel_unwind();\n"
            "        }\n"
            "        if (__scar_ctx) {\n"
            "            pthread_mutex_lock(&__scar_ctx->wait_lock);\n"
            "            __scar_ctx->wait_mu = &c->mu;\n"
            "            __scar_ctx->wait_cond = &c->not_empty;\n"
            "            pthread_mutex_unlock(&__scar_ctx->wait_lock);\n"
            "        }\n"
            "        int __scar_stuck = scar_wait_cond(&c->not_empty, &c->mu, &__scar_wait);\n"
            "        if (__scar_ctx) {\n"
            "            pthread_mutex_lock(&__scar_ctx->wait_lock);\n"
            "            __scar_ctx->wait_mu = NULL;\n"
            "            __scar_ctx->wait_cond = NULL;\n"
            "            pthread_mutex_unlock(&__scar_ctx->wait_lock);\n"
            "        }\n"
            "        if (__scar_stuck) {\n"
            "            pthread_mutex_unlock(&c->mu);\n"
            "            scar_panic(\"%s\", SCAR_DEADLOCK_MSG);\n"
            "        }\n"
            if self.has_tasks else
            "        pthread_mutex_unlock(&c->mu);\n"
            "        scar_panic_main(\"%s\", SCAR_DEADLOCK_MSG);\n"
        )
        return cancel_line, send_cancel_line, send_wait_block, recv_wait_block

    def _chan_assembled(self, inner, inner_is_struct, inner_is_cont, inner_is_value, suf,
                     c_name, inner_c, cont_free, node_name, impl_name, opt_c_name,
                     cancel_line, send_cancel_line, send_wait_block, recv_wait_block):
        """Cómo entra un valor al nodo, y el texto de C de todas las funciones del
        Chan (por pieza)."""
        # Un str se copia al encolarlo (scar_str_concat(value, "")): el receptor
        # es siempre dueño único de un texto propio, venga de un literal o del heap.
        if inner.name == "str":
            self.needs_str_concat = True
        # Struct: ver la rama de abajo
        node_value_stmt = (
            # send() mueve el struct al nodo: lo anidado que estaba en la arena del
            # emisor pasa a malloc, y el bloque del original se suelta (no-op si era de
            # la arena). Copiarlo compartía los Vec/Map con el emisor.
            f"    node->value = *value;\n"
            f"    {suf}_detach_fields(&node->value);\n"
            f"    scar_blk_release(value);\n" if inner_is_struct
            else ("    node->value = value;\n"
                  + "".join(l + "\n" for l in self._detach_lines(inner, "node->value", "    ")))
            if inner_is_cont
            else '    node->value = scar_str_concat(value, "");\n' if inner.name == "str"
            else "    node->value = value;\n"
        )
        # Las funciones de Chan<T> (new/send/recv...). T struct va con su typedef
        # en chan_struct_defs; T primitivo/str, a chan_defs. Option_<T> ya tiene que
        # existir.
        _chan_target = self.chan_struct_defs if (inner_is_struct or inner_is_cont) else self.chan_defs
        _chan_target.append(
            self._chan_c_new_send(c_name, suf, impl_name, send_cancel_line, inner_c,
                                  node_name, inner_is_struct, node_value_stmt,
                                  send_wait_block)
            + self._chan_c_close_recv(suf, c_name, recv_wait_block, opt_c_name,
                                      cancel_line, node_name, inner_is_struct, inner_c)
            + self._chan_c_try_recv(opt_c_name, c_name, suf, node_name, inner_is_struct,
                                    inner_c)
            + f"static void scar_chan_free_{suf}({c_name} c) {{\n"
            f"    {node_name} *node = c->head;\n"
            f"    while (node) {{\n"
            f"        {node_name} *next = node->next;\n"
            + (
                # Struct: {T}_free libera los campos y el bloque, que es el nodo entero
                # (value es su primer miembro). Un free(node) aparte sería un double free.
                f"        {suf}_free(({suf}*)node);\n"
                if inner_is_struct else
                "".join(l + "\n" for l in self._free_owner_lines(inner, "node->value", "        "))
                + f"        free(node);\n"
                if inner_is_value else
                f"        {cont_free}(node->value);\n"
                f"        free(node);\n"
                if inner_is_cont else
                f"        scar_free((char*)node->value);\n"
                f"        free(node);\n"
                if inner.name == "str" else
                f"        free(node);\n"
            )
            + f"        node = next;\n"
            f"    }}\n"
            # los nodos guardados para reusar: vacíos (su valor ya se entregó)
            f"    while (c->free_list) {{\n"
            f"        {node_name} *next = c->free_list->next;\n"
            f"        free(c->free_list);\n"
            f"        c->free_list = next;\n"
            f"    }}\n"
            f"    pthread_mutex_destroy(&c->mu);\n"
            f"    scar_cond_destroy(&c->not_empty);\n"
            f"    scar_cond_destroy(&c->not_full);\n"
            f"    free(c);\n"
            f"}}\n"
            f"\n"
            # scar_chan_new deja refcount = 1 (el `let` que lo crea). Cada copia del
            # puntero (cada argumento Chan<T> de un spawn) suma uno antes de que la
            # task arranque, siempre desde el hilo padre.
            + self._chan_c_refs(suf, c_name)
        )
        return c_name

    def _vec_c_type(self, ty: TypeAnn) -> str:
        """Vec<T> -> struct por valor {data, len, cap} (16 bytes), monomorfizado por
        T. Vive donde viva su dueño (stack, campo de struct, argumentos de una
        task): sin bloque de control en el heap (medido: ~15% más rápido que con
        un puntero opaco). vec_new() no reserva nada ({NULL, 0, 0});
        vec_new(cap) reserva cap de entrada, como reserve() de C++.

        Las funciones que mutan (push, pop, set, grow) reciben `Vec_<T>*`; las de
        solo lectura (get, len) y free, el struct por valor. Sin mutex: un Vec no
        se comparte entre tareas (el checker lo mueve)."""
        inner = ty.args[0] if ty.args else T_I32
        inner_is_struct = self._is_compound(inner.name)
        # Chan<T>: un handle compartido (con refcount), guardado por copia
        inner_is_chan = inner.name == CHAN_MARK
        if inner_is_chan:
            self._chan_c_type(inner)  # fuerza la monomorfización de Chan_<U>
        # File/Socket/Listener (un número de la tabla de handles), una fn
        # o un Pipe: valores sin nada que liberar; el Vec no los cierra.
        inner_is_handle = inner.name in (FILE_MARK, SOCKET_MARK, LISTENER_MARK, PIPE_MARK, FN_MARK)
        # Task<T, t>: el handle apunta al contexto de la tarea, que libera la
        # región madre (con o sin join)
        if inner.name == TASK_MARK and len(inner.args) >= 1:
            inner_is_handle = True
        # Vec<Vec<T>>: el de adentro va por valor en el arreglo y el de afuera es
        # su dueño (free lo libera, get() lo clona, pop()/replace() lo entregan,
        # set() libera el viejo). c_type(inner) genera el de adentro primero.
        inner_is_vec = inner.name == VEC_MARK
        # Vec<Option<T>>: el Option va por valor, como un campo de struct. Si lo
        # de adentro tiene dueño, el Vec es su dueño: get() lo copia, set() libera
        # el viejo y free los libera.
        inner_is_opt = inner.name in ("Option", "Result")  # también Result
        if inner_is_opt and not self._type_supported(inner):
            raise CodegenError(tr(f"{ty!r}: the C backend does not support {inner!r} inside a Vec",
                f"{ty!r}: el backend de C no soporta {inner!r} adentro de un Vec"))
        opt_with_owner = inner_is_opt and self._owned_compound_field(inner)
        # Vec<Map<K,V>>: un Map es un puntero a su tabla; el Vec es su dueño (set
        # libera el viejo, get lo clona, free los libera).
        inner_is_map = inner.name == MAP_MARK
        if inner_is_map and not self._type_supported(inner):
            raise CodegenError(tr(f"{ty!r}: the C backend does not support {inner!r} inside a Vec",
                f"{ty!r}: el backend de C no soporta {inner!r} adentro de un Vec"))
        if (inner.name not in C_TYPE and not inner_is_struct and not inner_is_chan and not inner_is_handle
                and not inner_is_vec and not inner_is_opt and not inner_is_map):
            raise CodegenError(
                tr(f"{ty!r}: the C backend only supports Vec<T> with T primitive "
                f"(i32/i64/f64/str/bool), user struct, Vec<U>, Map<K,V>, Option<U>, Chan<U> or "
                f"File/Socket/Listener, got {inner!r}",
                    f"{ty!r}: el backend de C solo soporta Vec<T> con T primitivo "
                f"(i32/i64/f64/str/bool), struct de usuario, Vec<U>, Map<K,V>, Option<U>, Chan<U> o "
                f"File/Socket/Listener, se dio {inner!r}")
            )
        # _mangled_name y no inner.name: Chan<i32> y Chan<f64> tendrían el mismo
        # nombre de C
        name_part = self._mangled_name(inner)
        key = (VEC_MARK, name_part)
        if key in self.vec_types:
            return self.vec_types[key]
        c_name = f"Vec_{name_part}"
        self.vec_types[key] = c_name
        # Con T struct, el arreglo guarda los structs por valor (inner_c sin '*').
        # Con T Chan<U>, el puntero del handle.
        inner_c = (
            inner.name if inner_is_struct
            else self.c_type(inner) if inner_is_chan or inner_is_handle or inner_is_vec or inner_is_opt or inner_is_map
            else C_TYPE[inner.name]
        )
        inner_vec_part = self._mangled_name(inner.args[0] if inner.args else T_I32) if inner_is_vec else None
        # get()/pop() devuelven Option<T>, que tiene que existir antes. Con T
        # struct, el Option guarda un puntero ({Struct}*), no el struct por valor
        # del arreglo.
        opt_c_name = self._generic_c_type(TypeAnn("Option", [inner]))
        # El typedef es uno de los tipos ordenados (_type_def). Las funciones de
        # Vec<Struct> van a vec_struct_defs: hacen sizeof del struct, que tiene
        # que estar completo.
        self._type_def(c_name, (
            f"typedef struct {{\n"
            f"    {inner_c} *data;\n"
            f"    int32_t len;\n"
            f"    int32_t cap;\n"
            f"}} {c_name};"), [f"{inner_c}*"])
        # Prototipo de free: {Struct}_free (un campo Vec<Struct>) y
        # Option_Vec_<T>_free lo llaman antes de la definición.
        self.vec_struct_free_fwd_decls.append(
            f"static void scar_vec_free_{name_part}({c_name} v);"
        )
        _vec_target = self.vec_struct_defs if (inner_is_struct or self._vec_with_struct(inner)) else self.vec_defs
        _vec_target.append(
            self._vec_c_new_grow(c_name, name_part, inner_c)
            + self._vec_c_push(name_part, c_name, inner_c, inner, inner_is_struct,
                               inner_is_chan, inner_vec_part, inner_is_vec, opt_with_owner,
                               inner_is_map)
            + self._vec_c_get_pop(opt_c_name, c_name, name_part, inner, inner_is_struct,
                                  inner_is_vec, opt_with_owner, inner_is_map)
            + self._vec_c_sum_dot(name_part, c_name, inner)
            + self._vec_c_len_rest(name_part, c_name, inner, inner_is_struct,
                                    inner_is_chan, inner_vec_part, inner_is_vec,
                                    opt_with_owner, inner_is_map)
        )
        return c_name

    def _fn_value_wrapper(self, name) -> str:
        """El nombre de C de la fn `nombre` usada como valor. El contrato del tipo
        fn(...) dice que lo que devuelve es nuevo; si el retorno tiene dueño y
        fresh_owned no puede asegurarlo, se usa un envoltorio que devuelve una
        copia (en el peor caso, una pérdida acotada; nunca que quien llama libere
        algo que no es suyo). Los Vec/Map se prestan igual que en la fn: su
        firma ya es la del tipo fn."""
        params, ret = self.fn_sigs[name]
        if (ret is None or ret.name == "str" or not self._needs_clone(ret)
                or self._ret_with_contract(ret) or self.fresh_owned_fns.get(name, False)):
            return name
        if name in self._fn_wrappers:
            return self._fn_wrappers[name][0]
        wrapper = f"scar_fnv_{name}"
        c_params = [C_TYPE[t.name] if t.name in C_TYPE else self._param_c_type(name, i, t)
                    for i, t in enumerate(params)]
        signature = ", ".join(f"{c} __a{i}" for i, c in enumerate(c_params)) or "void"
        args = ", ".join(f"__a{i}" for i in range(len(c_params)))
        c_ret = self.c_type(ret)
        body = (f"static {c_ret} {wrapper}({signature}) {{\n"
                  f"    {c_ret} __r = {name}({args});\n"
                  f"    return {self._clone_value_expr(ret, '__r')};\n"
                  f"}}")
        self._fn_wrappers[name] = (wrapper, body, f"static {c_ret} {wrapper}({signature});")
        return wrapper

    def _late_fn(self, ty) -> bool:
        """Una fn(...) con algo en la firma que no es primitivo ni struct (un Vec,
        Map, Option...): su typedef va en generic_defs."""
        return ty.name == FN_MARK and any(
            t.name not in C_TYPE and not self._is_compound(t.name) for t in ty.args)

    # ---------- el orden de los tipos en C ----------
    def _type_def(self, c_name, text, members):
        """Registra la definición de C `text` del tipo `c_name`, con los tipos de
        C de lo que lleva adentro (`members`, como se escriben: `int32_t`,
        `Option_i32`, `Punto*`). El orden en que salen lo decide
        _type_defs_in_order, no quien los registra."""
        self.type_defs[c_name] = (text, members)

    def _type_defs_in_order(self):
        """Las definiciones de tipos, cada una después de las que necesita. C
        pide la definición completa de lo que un tipo lleva por valor, y al
        menos el nombre de lo que apunta; un struct o enum del usuario ya tiene
        su nombre antes (`typedef struct S S;`), así que apuntarle no pide
        nada. El orden entre tipos que no dependen uno del otro es el de
        registro, así el C es siempre el mismo. Un ciclo sería un tipo que se
        contiene por valor: no puede pasar, porque un tipo recursivo guarda un
        puntero (_compound_by_value)."""
        named = set(self.structs) | set(self.enums)

        def needs(members):
            for m in members:
                base = m.rstrip("*").strip()
                if base in self.type_defs and not (m != base and base in named):
                    yield base

        order, state = [], {}
        for root in self.type_defs:
            if root in state:
                continue
            state[root] = "open"
            stack = [(root, iter(needs(self.type_defs[root][1])))]
            while stack:
                name, pending = stack[-1]
                dep = next(pending, None)
                if dep is None:
                    stack.pop()
                    state[name] = "done"
                    order.append(self.type_defs[name][0])
                elif state.get(dep) == "open":
                    raise CodegenError(tr(f"a C type that contains itself: {dep} (in {name})",
                                          f"tipo de C que se contiene a sí mismo: {dep} (en {name})"))
                elif dep not in state:
                    state[dep] = "open"
                    stack.append((dep, iter(needs(self.type_defs[dep][1]))))
        return order

    def _vec_with_struct(self, ty) -> bool:
        """Vec<Vec<..<Struct>>>: las funciones del de afuera usan las del de
        adentro, que van en vec_struct_defs (después de los structs), así que las
        suyas también."""
        while ty.name in (VEC_MARK, "Option", "Result") and ty.args:
            ty = ty.args[0]
        return self._is_compound(ty.name)

    def _map_c_type(self, ty: TypeAnn) -> str:
        """Map<K,V> -> puntero a una tabla de direccionamiento abierto (linear
        probing, con tumbas para .remove()), monomorfizada por (K,V). K es
        primitivo: hace falta un scar_hash_<K> (emitidos una vez para todos los
        Map). Sin mutex: un Map no se comparte entre tareas.

        El Map es dueño de lo que guarda: set() sobre una clave que ya estaba
        libera el valor viejo (y la clave nueva, si es un str repetido), remove()
        entrega el valor y libera la clave, y free libera cada entrada ocupada."""
        key_ty = ty.args[0] if ty.args else T_I32
        val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
        if key_ty.name not in C_TYPE:
            raise CodegenError(
                tr(f"{ty!r}: the C backend only supports Map<K,V> with K primitive "
                f"(i32/i64/f64/str/bool), got {key_ty!r}",
                    f"{ty!r}: el backend de C solo soporta Map<K,V> con K primitivo "
                f"(i32/i64/f64/str/bool), se dio {key_ty!r}")
            )
        val_is_struct = self._is_compound(val_ty.name)
        # Map<K,Chan<V>>: un Chan es un handle compartido, guardado por copia
        val_is_chan = val_ty.name == CHAN_MARK
        # Map<K,Vec<T>>: el Vec va por valor en la entrada, y el Map es su dueño
        # (set libera el viejo, get lo clona, remove lo entrega, free los libera).
        val_is_vec = val_ty.name == VEC_MARK
        # Map<K, Map<K2,V2>>: el de adentro es un puntero a su tabla; el de
        # afuera es su dueño
        val_is_map = val_ty.name == MAP_MARK
        # Map<K, Option<T>>: el Option va por valor en la entrada; si lo de
        # adentro tiene dueño, el Map lo guarda propio
        val_is_opt = val_ty.name in ("Option", "Result")  # también Result
        if val_is_opt and not self._type_supported(val_ty):
            raise CodegenError(tr(f"{ty!r}: the C backend does not support {val_ty!r} as the value of a Map",
                f"{ty!r}: el backend de C no soporta {val_ty!r} como valor de un Map"))
        val_opt_owner = val_is_opt and self._owned_compound_field(val_ty)
        # una fn o un Pipe como valor (nada que liberar)
        val_is_handle = val_ty.name in (FN_MARK, PIPE_MARK) or (
            val_ty.name == TASK_MARK and len(val_ty.args) >= 1)  # Map<K, Task<T, t>>
        if (val_ty.name not in C_TYPE and not val_is_struct and not val_is_chan and not val_is_vec
                and not val_is_map and not val_is_opt and not val_is_handle):
            raise CodegenError(
                tr(f"{ty!r}: the C backend only supports Map<K,V> with V primitive, "
                f"user struct, Vec<U>, Map<K2,V2>, Option<U> or Chan<U>, got {val_ty!r}",
                    f"{ty!r}: el backend de C solo soporta Map<K,V> con V primitivo, "
                f"struct de usuario, Vec<U>, Map<K2,V2>, Option<U> o Chan<U>, se dio {val_ty!r}")
            )
        val_vec_part = self._mangled_name(val_ty.args[0] if val_ty.args else T_I32) if val_is_vec else None
        # _mangled_name y no val_ty.name: Chan<i32> y Chan<f64> tendrían el
        # mismo nombre de C
        val_name_part = self._mangled_name(val_ty)
        key = (MAP_MARK, key_ty.name, val_name_part)
        if key in self.map_types:
            return self.map_types[key]
        self.needs_map_runtime = True
        suffix = f"{key_ty.name}_{val_name_part}"
        c_name = f"Map_{suffix}"
        self.map_types[key] = c_name
        key_c = C_TYPE[key_ty.name]
        val_c = self.c_type(val_ty)
        entry_name = f"ScarMapEntry_{suffix}"
        impl_name = f"ScarMapImpl_{suffix}"
        self.map_names[c_name] = (entry_name, suffix, key_ty, val_ty)
        # get()/remove() devuelven Option<V>, que tiene que existir antes
        opt_c_name = self._generic_c_type(TypeAnn("Option", [val_ty]))
        hash_fn = {
            "i32": "scar_hash_i32",
            "i64": "scar_hash_i64",
            "u8": "scar_hash_i32",   # un u8 es exactamente un i32
            "u32": "scar_hash_i64",  # un u32 es exactamente un i64 (no siempre un i32)
            "i16": "scar_hash_i32",  # un i16 cabe entero en un i32
            "i8": "scar_hash_i32",
            "u64": "scar_hash_i64",  # los mismos 64 bits (scar_hash_i64 los vuelve a uint64_t)
            "f64": "scar_hash_f64",
            "f32": "scar_hash_f64",  # un f32 es exactamente un f64
            "str": "scar_hash_str",
            "bool": "scar_hash_bool",
        }[key_ty.name]
        key_eq = (
            "(strcmp(m->entries[slot].key, key) == 0)"
            if key_ty.name == "str"
            else "(m->entries[slot].key == key)"
        )
        # Libera el valor de una entrada ocupada antes de pisarla o descartarla:
        # un struct con {V}_free, un str con scar_free, un Chan con decref; nada si
        # V es un número.
        free_old_value = (
            # con o sin tasks: {T}_free decide por el encabezado
            f"        {val_ty.name}_free(m->entries[idx].value);\n"
            if val_is_struct else
            f"        scar_free((char*)m->entries[idx].value);\n"
            if val_ty.name == "str" else
            # un Chan que ya estaba en esa clave: decref antes de pisarlo
            f"        scar_chan_decref_"
            f"{self._mangled_name(val_ty.args[0] if val_ty.args else T_I32)}"
            f"(m->entries[idx].value);\n"
            if val_is_chan else
            f"        scar_vec_free_{val_vec_part}(m->entries[idx].value);\n"
            if val_is_vec else
            "".join(l + "\n" for l in self._free_owner_lines(val_ty, "m->entries[idx].value", "        "))
            if val_is_map or val_opt_owner else ""
        )
        # La clave str: si la clave ya estaba (mismo texto), la entrante sobra y
        # se libera acá; si no, el Map se queda con ella. Solo str tiene dueño
        # entre los K posibles.
        free_redundant_key = (
            "        scar_free((char*)key);\n"
            if key_ty.name == "str" else ""
        )
        # El typedef es uno de los tipos ordenados (_type_def): la entrada
        # lleva la clave y el valor por valor. Las funciones van a map_defs.
        self._type_def(c_name, (
            f"typedef struct {{\n"
            f"    {key_c} key;\n"
            f"    {val_c} value;\n"
            f"    uint8_t state;  // 0 = empty, 1 = taken, 2 = tombstone (after .remove())\n"
            f"    int64_t order;  // when the key came in (print in insertion order)\n"
            f"}} {entry_name};\n"
            f"\n"
            f"typedef struct {{\n"
            f"    {entry_name} *entries;\n"
            f"    int32_t cap;\n"
            f"    int32_t count;       // taken entries (this is .len())\n"
            f"    int32_t tombstones;  // deleted entries -- they count for the load factor\n"
            f"    int64_t next_up;   // the order of the next new key\n"
            f"}} {impl_name};\n"
            f"\n"
            f"typedef {impl_name}* {c_name};"), [key_c, val_c])
        self.map_free_fwd_decls.append(f"static void scar_map_free_{suffix}({c_name} m);")
        self.map_defs.append(
            self._map_c_new_find(c_name, suffix, impl_name, entry_name, key_c, hash_fn,
                                 key_eq)
            + self._map_c_grow_set(suffix, c_name, entry_name, hash_fn, key_c, val_c,
                                   free_old_value, free_redundant_key)
            + self._map_c_get_remove(opt_c_name, c_name, suffix, key_c, val_ty, val_is_vec,
                                     val_is_map, val_opt_owner, key_ty)
            + self._map_c_len_rest(suffix, c_name, val_ty, val_is_struct, val_is_chan,
                                    val_vec_part, val_is_vec, val_is_map, val_opt_owner,
                                    key_ty)
        )
        return c_name

    def _pipe_c_type(self) -> str:
        """Pipe -> ScarPipe, struct por valor con sus dos descriptores. No es
        genérico: nada que monomorfizar."""
        self.uses_pipe = True
        return "ScarPipe"

    def _file_c_type(self) -> str:
        """File -> ScarFile. Puede ser el T de Result<File> (file_open), así que su
        typedef va antes de generic_defs."""
        self.needs_file_io = True
        self._register_io_results()
        self._register_file_result()
        return "ScarFile"

    def _handles_rt_c(self) -> str:
        """La tabla de handles de File, Socket y Listener. Un handle es
        (generación << 32) | (slot + 1); 0 nunca es válido (el valor de un
        Option vacío). Cerrar suelta el slot y sube su generación, así una copia
        vieja del handle (prestada a una fn que lo cerró, o sacada con get()) se
        ve cerrada y nunca toca un FILE* liberado ni un fd que el sistema ya le
        dio a otro. La tabla es global y vive todo el programa; crece hasta la
        mayor cantidad de handles abiertos a la vez. Con tareas, un mutex la
        protege."""
        if self.has_tasks:
            mu = "static pthread_mutex_t scar_h_mu = PTHREAD_MUTEX_INITIALIZER;\n"
            lock, unlock = "    pthread_mutex_lock(&scar_h_mu);\n", "    pthread_mutex_unlock(&scar_h_mu);\n"
        else:
            mu = lock = unlock = ""
        return runtime_c.template_text(
            "handles",
            MU=mu,
            LOCK=lock,
            UNLOCK=unlock,
        )

    def _register_file_result(self):
        """El runtime de archivos se emite entero, y scar_file_open devuelve
        Result<File>: hay que registrarlo aunque el programa nombre File sin abrir
        ninguno."""
        if getattr(self, "_result_file_ok", False):
            return
        self._result_file_ok = True
        self.c_type(TypeAnn("Result", [TypeAnn(FILE_MARK)]))

    def _register_io_results(self):
        """El runtime de archivos y de red usa Result<str> y Result<i32>: se
        registran aunque el programa use un solo método."""
        if getattr(self, "_results_io_ok", False):
            return
        self._results_io_ok = True
        self.c_type(TypeAnn("Result", [T_STR]))
        self.c_type(TypeAnn("Result", [T_I32]))

    def _register_net_results(self):
        """El runtime de red se emite entero: necesita Result<Socket> y
        Result<Listener> aunque el programa use uno solo."""
        if getattr(self, "_results_network_ok", False):
            return
        self._results_network_ok = True
        self.c_type(TypeAnn("Result", [TypeAnn(SOCKET_MARK)]))
        self.c_type(TypeAnn("Result", [TypeAnn(LISTENER_MARK)]))

    def _socket_c_type(self) -> str:
        """Socket -> ScarSocket (un handle de la tabla). Puede ser el T de
        Result<Socket> (tcp_connect, accept)."""
        self.needs_net_io = True
        self._register_io_results()
        self._register_net_results()
        return "ScarSocket"

    def _gpu_c_type(self):
        """Gpu/GpuVec: trae el runtime de la GPU (native/runtime/gpu.c) y Result<Gpu>
        (gpu_open)."""
        if getattr(self, "needs_gpu", False):
            return
        self.needs_gpu = True
        self.c_type(TypeAnn("Result", [TypeAnn(GPU_MARK)]))
        self.c_type(TypeAnn("Vec", [T_F32]))
        self.c_type(TypeAnn("Vec", [T_I32]))

    def _listener_c_type(self) -> str:
        """Listener -> ScarListener (un handle de la tabla), como Socket."""
        self.needs_net_io = True
        self._register_io_results()
        self._register_net_results()
        return "ScarListener"

    def _expr_subexprs(self, expr):
        """Los hijos directos de `expr` (sin bajar a sentencias). Alimenta
        _iter_struct_lits_in_expr y _iter_calls_in_expr: si el AST gana un nodo
        de expresión con hijos, hay que sumarlo acá o ese caso queda invisible.
        Las hojas devuelven []."""
        if isinstance(expr, BinOp):
            return [expr.left, expr.right]
        if isinstance(expr, UnaryOp):
            return [expr.expr]
        if isinstance(expr, Call):
            return list(expr.args)
        if isinstance(expr, MethodCall):
            return [expr.obj] + list(expr.args)
        if isinstance(expr, FieldAccess):
            return [expr.obj]
        if isinstance(expr, IndexExpr):
            return [expr.obj, expr.index]
        if isinstance(expr, StructLit):
            return list(expr.fields.values())
        if isinstance(expr, EnumNew):
            return list(expr.args)
        if isinstance(expr, (EnumTag, EnumPayload)):
            return [expr.value_ref]
        if isinstance(expr, ArrayLit):
            return list(expr.elems)
        if isinstance(expr, SpawnExpr):
            return [expr.call]
        if isinstance(expr, PrintExpr):
            return list(expr.args)
        return []

    def _iter_struct_lits_in_expr(self, expr):
        """Cada StructLit de `expr` y de todo lo que cuelga de ella (también uno
        dentro de otro)."""
        if isinstance(expr, StructLit):
            yield expr
        for sub in self._expr_subexprs(expr):
            yield from self._iter_struct_lits_in_expr(sub)

    def _substitute_generic_field_type(self, ty, type_params, concrete_args):
        """Sustituye los type_params de `ty` por sus argumentos, recursivamente.
        Copia de _substitute_type_params de type_checker.py (paso C9)."""
        if ty.name in type_params and not ty.args:
            return concrete_args[type_params.index(ty.name)]
        if ty.args:
            return TypeAnn(
                ty.name,
                [self._substitute_generic_field_type(a, type_params, concrete_args) for a in ty.args],
            )
        return ty

    def _ensure_generic_struct_instance(self, struct_name, concrete_args):
        """Genera, si no existe, el struct monomorfizado de una combinación
        ('Caja' + [i32] -> 'Caja_i32') y lo registra en self.structs: desde ahí
        se trata como cualquier otro struct. Cacheado por combinación."""
        key = (struct_name, tuple(concrete_args))
        cached = self.generic_struct_instances.get(key)
        if cached is not None:
            return cached
        type_params = self.generic_structs[struct_name]["type_params"]
        raw_fields = self.generic_structs[struct_name]["fields"]
        mangled = struct_name + "".join(f"_{self._mangled_name(a)}" for a in concrete_args)
        self.generic_struct_instances[key] = mangled
        self._generic_origin[mangled] = (struct_name, list(concrete_args))
        prev_b, self._tbind = self._tbind, None
        try:
            fields = {
                fname: self._canon(self._substitute_generic_field_type(fty, type_params, concrete_args))
                for fname, fty in raw_fields.items()
            }
        finally:
            self._tbind = prev_b
        self.structs[mangled] = fields
        self._check_instance_size(struct_name, mangled)
        return mangled

    def _check_instance_size(self, name, mangled):
        """Una instancia de algo genérico con Arrays adentro tiene el tope de cualquier valor
        (arrays.py ya lo revisó en lo que no es genérico)."""
        if self.arrays:
            size, _, has = self._value_layout(TypeAnn(mangled))
            if has and size > MAX_VALUE_BYTES:
                raise CodegenError(too_big_text(self.c_names_map.display(name), size))

    def _ensure_generic_enum_instance(self, enum_name, concrete_args):
        """Como _ensure_generic_struct_instance, para un enum genérico (pieza 3):
        'Arbol' + [i32] -> 'Arbol_i32', registrado en self.enums con los datos
        de cada variante ya sustituidos. El nombre queda en el caché antes de
        sustituir, así un enum recursivo (Rama(Arbol<T>, Arbol<T>)) se nombra a
        sí mismo sin dar vueltas."""
        key = (enum_name, tuple(concrete_args))
        cached = self.generic_struct_instances.get(key)
        if cached is not None:
            return cached
        tmpl = self.generic_enums[enum_name]
        type_params = tmpl["type_params"]
        mangled = enum_name + "".join(f"_{self._mangled_name(a)}" for a in concrete_args)
        self.generic_struct_instances[key] = mangled
        self._generic_origin[mangled] = (enum_name, list(concrete_args))
        self.enum_names.add(mangled)
        binds = dict(zip(type_params, concrete_args))
        prev_b, self._tbind = self._tbind, None
        try:
            variants = []
            for var, kinds in tmpl["variants"]:
                canon = []
                for j, t in enumerate(kinds):
                    t = self._canon(self._substitute_bound(t, binds))
                    if not self._type_supported(t):
                        raise CodegenError(
                            tr(f"enum '{self.c_names_map.display(enum_name)}': data {j + 1} of the "
                               f"variant '{var}' has type {t!r}, not supported yet by the C backend.",
                               f"enum '{self.c_names_map.display(enum_name)}': el dato {j + 1} de la "
                               f"variante '{var}' tiene tipo {t!r}, todavía no soportado por el "
                               "backend de C."))
                    canon.append(t)
                variants.append((var, canon))
        finally:
            self._tbind = prev_b
        self.enums[mangled] = variants
        self._check_instance_size(enum_name, mangled)
        return mangled

    @staticmethod
    def _substitute_bound(t, binds):
        """`t` con cada T de `binds` reemplazado, a cualquier profundidad."""
        if t.name in binds and not t.args:
            return binds[t.name]
        if t.args:
            return TypeAnn(t.name, [CTypes._substitute_bound(a, binds) for a in t.args])
        return t

    def _concrete_enum(self, expr, env):
        """El enum concreto de un EnumNew/EnumTag/EnumPayload: el de siempre, o
        en un enum genérico la instancia (`Arbol_i32`): para EnumNew, el tipo que
        fijó el checker (enum_ty, canonizado con los T de la instancia de fn
        actual); para los otros, el tipo del valor del match."""
        from parser import EnumNew as _EN
        if expr.enum in prelude.PRELUDE_ENUMS:
            # an Option or a Result (step 6c.2): its instance (`Option_i32`), which
            # c_type registers in self.enums like any enum; a built one (step 7)
            # by the type the checker fixed, like a generic enum's
            t = self._canon(expr.enum_ty) if isinstance(expr, _EN) else self.infer(expr.value_ref, env)
            return self.c_type(t)
        if expr.enum not in self.generic_enums:
            return expr.enum
        if isinstance(expr, _EN):
            return self._canon(expr.enum_ty).name
        return self._canon(self.infer(expr.value_ref, env)).name

    def _bind_generic_struct_type_params(self, fty, actual, type_params, bindings):
        """Unifica el tipo declarado `fty` (puede mencionar type_params) contra el
        tipo real `actual`, recorriendo los args en paralelo, para fijar cada T.
        No revalida inconsistencias: ya lo hizo el checker. Copia de
        _bind_type_params de type_checker.py (paso C9)."""
        if fty.name in type_params and not fty.args:
            bindings.setdefault(fty.name, actual)
            return
        origin = self._generic_origin.get(actual.name)
        if origin is not None and fty.name == origin[0] and len(fty.args) == len(origin[1]):
            # `actual` es la forma canónica (Tape_f64) de Tape<f64>
            for fa, aa in zip(fty.args, origin[1]):
                self._bind_generic_struct_type_params(fa, aa, type_params, bindings)
            return
        if fty.args and actual.args and fty.name == actual.name and len(fty.args) == len(actual.args):
            for fa, aa in zip(fty.args, actual.args):
                self._bind_generic_struct_type_params(fa, aa, type_params, bindings)

    def _generic_struct_concrete_args(self, expr, env, expected_ty=None):
        """Los T de un StructLit genérico, con el mismo criterio que el checker
        (que ya validó inconsistencias y campos faltantes)."""
        type_params = self.generic_structs[expr.name]["type_params"]
        decl_fields = self.generic_structs[expr.name]["fields"]
        bindings = {}
        if expected_ty is not None:
            # El tipo esperado (retorno de la fn, anotación del let) manda: el
            # checker ya validó que los campos coinciden con él. Un campo que toma
            # su tipo de donde va (`None`, `vec_new()`, `[]`) inferido solo da
            # i32: si fijaba T primero, `let q: Q<f64> = Q { o: None }` armaba un
            # Q_i32, más chico que el Q_f64 de la variable. También da
            # el T que ningún campo fija (Grad<T> { idx }).
            exp = self._canon(expected_ty)
            origin = self._generic_origin.get(exp.name)
            if origin is not None and origin[0] == expr.name:
                for tp, a in zip(type_params, origin[1]):
                    bindings.setdefault(tp, a)
        for fname, fty in decl_fields.items():
            if fname in expr.fields:
                self._bind_generic_struct_type_params(
                    fty, self.infer(expr.fields[fname], env), type_params, bindings
                )
        return [bindings.get(tp, T_I32) for tp in type_params]

    def _ensure_generic_fn_instance(self, fn_name, concrete_args):
        """Como _ensure_generic_struct_instance, para una fn genérica: genera, si
        no existe, la instancia ('identidad_i32'), registra su firma sustituida
        en fn_sigs y arma un FnDecl clon en generic_fn_decls; desde ahí gen_fn la
        trata como a cualquier fn. Cacheado por combinación."""
        key = (fn_name, tuple(concrete_args))
        cached = self.generic_fn_instances.get(key)
        if cached is not None:
            return cached
        info = self.generic_fns[fn_name]
        type_params = info["type_params"]
        mangled = fn_name + "".join(f"_{self._mangled_name(a)}" for a in concrete_args)
        self.generic_fn_instances[key] = mangled
        self.generic_fn_bindings[mangled] = dict(zip(type_params, concrete_args))
        prev_b, self._tbind = self._tbind, None
        try:
            params = [
                self._canon(self._substitute_generic_field_type(p, type_params, concrete_args))
                for p in info["params"]
            ]
            ret = self._canon(self._substitute_generic_field_type(info["ret"], type_params, concrete_args))
        finally:
            self._tbind = prev_b
        for p_name, p_ty in zip((p.name for p in info["decl"].params), params):
            if not self._type_supported(p_ty):
                raise CodegenError(
                    tr(f"'{fn_name}<{', '.join(self._mangled_name(a) for a in concrete_args)}>': "
                    f"the parameter '{p_name}' would end up with type {p_ty!r}, not "
                    "supported by the C backend for this combination of types.",
                        f"'{fn_name}<{', '.join(self._mangled_name(a) for a in concrete_args)}>': "
                    f"el parámetro '{p_name}' quedaría con tipo {p_ty!r}, no "
                    "soportado por el backend de C para esta combinación de tipos.")
                )
        if not self._type_supported(ret):
            raise CodegenError(
                tr(f"'{fn_name}<{', '.join(self._mangled_name(a) for a in concrete_args)}>': "
                f"the return would end up with type {ret!r}, not supported by the "
                "C backend for this combination of types.",
                    f"'{fn_name}<{', '.join(self._mangled_name(a) for a in concrete_args)}>': "
                f"el retorno quedaría con tipo {ret!r}, no soportado por el "
                "backend de C para esta combinación de tipos.")
            )
        is_task_fn = info.get("is_task", False)
        if is_task_fn:
            self.task_sigs[mangled] = (params, ret)
        else:
            self.fn_sigs[mangled] = (params, ret)
        decl = info["decl"]
        # cada instancia lleva su propia copia del cuerpo, con los T de los `let`
        # anotados ya sustituidos: los análisis de propiedad y el codegen ven
        # código concreto
        body = copy.deepcopy(decl.body)
        prev_b, self._tbind = self._tbind, self.generic_fn_bindings[mangled]
        try:
            self._canon_declared_types(body, assign=True)
        finally:
            self._tbind = prev_b
        mangled_decl = FnDecl(
            mangled, decl.params, body,
            is_task=is_task_fn, return_type=None,
            accepts=getattr(decl, "accepts", None) if is_task_fn else None, type_params=[],
        )
        mangled_decl.lent_params = decl.lent_params
        mangled_decl.generic_base = decl.name   # el nombre que dice un panic
        mangled_decl.source_file = getattr(decl, "source_file", None)
        mangled_decl.line = getattr(decl, "line", 0)
        mangled_decl.mut_params = decl.mut_params
        self.generic_fn_decls[mangled] = mangled_decl
        if is_task_fn:
            self.task_decls[mangled] = mangled_decl
        return mangled

    def _generic_fn_concrete_args(self, call_expr, env):
        """Los T de una llamada a una fn genérica: unifica cada parámetro declarado
        contra el tipo ya inferido de su argumento en esta llamada."""
        info = self.generic_fns[call_expr.callee.name]
        type_params = info["type_params"]
        decl_params = info["params"]
        bindings = {}
        for p_ty, arg_expr in zip(decl_params, call_expr.args):
            self._bind_generic_struct_type_params(
                p_ty, self.infer(arg_expr, env), type_params, bindings
            )
        return [bindings.get(tp, T_I32) for tp in type_params]

    def _iter_calls_in_expr(self, expr):
        """Cada Call de `expr` y de todo lo que cuelga de ella."""
        if isinstance(expr, Call):
            yield expr
        for sub in self._expr_subexprs(expr):
            yield from self._iter_calls_in_expr(sub)

    def _iter_calls_with_env(self, block, env, finder=None):
        """Recorre las llamadas de un bloque y va armando `env` con cada `let` en
        orden (tipo anotado, o inferido con lo que ya hay en env); entrega (call,
        env). Así se resuelve también una llamada genérica que recibe una variable
        `let`. Un `let` que no se puede inferir acá se salta: esto solo busca
        instancias, gen_fn valida de verdad."""
        env = dict(env)
        for stmt in block.stmts:
            exprs = []
            if isinstance(stmt, LetStmt):
                exprs = [stmt.expr]
            elif isinstance(stmt, (ReturnStmt, ExprStmt)):
                exprs = [stmt.expr] if stmt.expr is not None else []
            elif isinstance(stmt, AssignStmt):
                exprs = [stmt.target, stmt.expr]
            elif isinstance(stmt, (IfStmt, WhileStmt)):
                exprs = [stmt.cond]
            elif isinstance(stmt, ForStmt):
                exprs = [stmt.start, stmt.end]
            for e in exprs:
                for call in (finder or self._iter_calls_in_expr)(e):
                    yield call, env
            if isinstance(stmt, LetStmt):
                ty = self._canon(getattr(stmt, "declared_type", None))
                if ty is None:
                    try:
                        ty = self.infer(stmt.expr, env)
                    except CodegenError:
                        ty = None
                if ty is not None:
                    env[stmt.name] = ty
            elif isinstance(stmt, IfStmt):
                yield from self._iter_calls_with_env(stmt.then_block, env, finder)
                if stmt.else_block is not None:
                    yield from self._iter_calls_with_env(stmt.else_block, env, finder)
            elif isinstance(stmt, WhileStmt):
                yield from self._iter_calls_with_env(stmt.body, env, finder)
            elif isinstance(stmt, ForStmt):
                inner = dict(env)
                inner[stmt.var] = T_I32
                yield from self._iter_calls_with_env(stmt.body, inner, finder)

    def _resolve_generic_fn_instances(self):
        """Pre-pase: busca en todo el programa cada llamada a una fn genérica y
        registra su instancia. Tiene que correr antes de que generate() arme las
        declaraciones a partir de fn_sigs."""
        if not self.generic_fns:
            return
        for item in self.program.items:
            if not isinstance(item, FnDecl) or item.type_params:
                continue
            params, _ret = self.task_sigs[item.name] if item.is_task else self.fn_sigs[item.name]
            env = {p.name: t for p, t in zip(item.params, params)}
            for call, call_env in self._iter_calls_with_env(item.body, env):
                if not isinstance(call.callee, Ident) or call.callee.name not in self.generic_fns:
                    continue
                # la llamada pasa a nombrar su instancia (`tape_get` -> `tape_get_f64`),
                # así los análisis de propiedad la ven como a cualquier fn concreta
                call.callee.name = self._ensure_generic_fn_instance(
                    call.callee.name, self._generic_fn_concrete_args(call, call_env)
                )
        # Cierre transitivo: una fn genérica que llama a otra reenviando su T
        # recién tiene tipos concretos dentro de cada instancia. Se recorre el
        # cuerpo de cada instancia nueva hasta que no aparezcan más.
        scanned = set()
        while True:
            pending = [m for m in list(self.generic_fn_decls) if m not in scanned]
            if not pending:
                break
            for mangled in pending:
                scanned.add(mangled)
                decl = self.generic_fn_decls[mangled]
                params, _ret = (self.task_sigs if decl.is_task else self.fn_sigs)[mangled]
                env = {p.name: t for p, t in zip(decl.params, params)}
                prev_b, self._tbind = self._tbind, self.generic_fn_bindings.get(mangled)
                try:
                    for call, call_env in self._iter_calls_with_env(decl.body, env):
                        if not isinstance(call.callee, Ident) or call.callee.name not in self.generic_fns:
                            continue
                        call.callee.name = self._ensure_generic_fn_instance(
                            call.callee.name, self._generic_fn_concrete_args(call, call_env)
                        )
                    self._canon_declared_types(decl.body)
                finally:
                    self._tbind = prev_b
        # un `let` anotado puede nombrar un struct genérico concreto que ninguna
        # firma menciona; su instancia tiene que existir antes de emitir los
        # structs
        for item in self.program.items:
            if isinstance(item, FnDecl) and not item.type_params:
                self._canon_declared_types(item.body)

    def _canon_declared_types(self, block, assign=False):
        """Canoniza (y así monomorfiza) todo tipo anotado en un `let` de `block` y
        sus bloques anidados. Con `asignar`, además lo reemplaza en el AST (la
        copia propia de una instancia de fn genérica)."""
        for stmt in block.stmts:
            if isinstance(stmt, LetStmt) and getattr(stmt, "declared_type", None) is not None:
                c = self._canon(stmt.declared_type)
                if assign:
                    stmt.declared_type = c
            for attr in ("then_block", "else_block", "body"):
                sub = getattr(stmt, attr, None)
                if sub is not None and hasattr(sub, "stmts"):
                    self._canon_declared_types(sub, assign)

    def _concrete_fn_items(self):
        """Las fn/task concretas del programa más las instancias de las fn
        genéricas (con su cuerpo ya monomorfizado), para los análisis de
        propiedad."""
        for item in self.program.items:
            if isinstance(item, FnDecl) and not item.type_params:
                yield item
        yield from self.generic_fn_decls.values()

    def _resolve_generic_struct_instances(self):
        """Pre-pase: busca cada StructLit de un struct genérico y registra su
        instancia. Tiene que correr antes de que generate() arme los typedefs a
        partir de self.structs (si se resolviera al generar los cuerpos, la
        instancia llegaría tarde)."""
        if not self.generic_structs:
            return
        for item in self.program.items:
            if not isinstance(item, FnDecl) or item.type_params:
                continue
            params, _ret = self.task_sigs[item.name] if item.is_task else self.fn_sigs[item.name]
            env = {p.name: t for p, t in zip(item.params, params)}
            # con el env de los `let`
            for lit, lit_env in self._iter_calls_with_env(item.body, env, self._iter_struct_lits_in_expr):
                if lit.name not in self.generic_structs:
                    continue
                try:
                    args = self._generic_struct_concrete_args(lit, lit_env)
                except CodegenError:
                    continue  # gen_fn lo resuelve (o reporta) con el env completo
                self._ensure_generic_struct_instance(lit.name, args)

    def _is_consumable_wrapper(self, ty) -> bool:
        """Un Option o Result que lleva algo que soltar, sea lo que sea (un str, un Vec, un
        struct o enum por valor o detrás de un puntero, otro Option, el mensaje de un Err). Si
        la fn se lo queda (consumed_params, la regla del checker) llega movido y la fn es su
        dueña; si no, llega prestado. La regla no mira cómo se guarda el contenido: el checker
        tampoco, y donde los dos no coincidían quedaban dos dueños del mismo valor. Un
        Option<Vec>/<Map> se mueve siempre (_is_moved_container_type)."""
        return (ty is not None and ty.name in ("Option", "Result")
                and not self._is_moved_container_type(ty) and self._has_drop(ty))

    def _is_option_struct(self, ty) -> bool:
        return (ty is not None and ty.name == "Option" and bool(ty.args)
                and self._is_compound(ty.args[0].name))
