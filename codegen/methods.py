"""Mixin Metodos de Codegen (paso C6): los métodos de los tipos del lenguaje
(Vec, Map, Chan, Pipe, File, Socket, Listener, str, Option/Result): obj.m(...)
de SCAR a C.
"""

from i18n import tr
from parser import (mark_generic_new, Parser,
    NumLit, StrLit, BoolLit, Ident, Call, FieldAccess, ArrayLit, MethodCall,
)
from types_ import INTEGER_TYPES  # familias de tipos (types_.py)
from types_ import TypeAnn, T_I32, T_STR, T_VOID, T_U64, T_F32, COMP_MARK, OPTION_MARK, vec_arg_is_read

from . import runtime as runtime_c
from .common import (
    panic_c, C_TYPE,
    CHAN_MARK, CodegenError, FILE_MARK, LISTENER_MARK, MAP_MARK, PIPE_MARK,
    SOCKET_MARK, TASK_MARK, VEC_MARK,
)
from .common import GPU_MARK, GPUVEC_MARK, RC_MARKS, RC_C


# Sufijo de los nombres de C de la lectura y escritura de bytes según el tipo
# del elemento del Vec: las de i32 son las de siempre (scar_file_read_bytes);
# las de u8, scar_file_read_u8 y scar_file_write_bytes_u8.
_BYTES_SUFFIX = {"i32": "", "u8": "_u8"}


class Methods:
    def _gen_method_call(self, expr: "MethodCall", env, out, pad) -> str:
        obj_ty = self.infer(expr.obj, env)
        if obj_ty.name == CHAN_MARK:
            return self._gen_chan_method(expr, obj_ty, env, out, pad)
        if obj_ty.name == PIPE_MARK:
            return self._gen_pipe_method(expr, env, out, pad)
        if obj_ty.name == COMP_MARK:
            return self._gen_shared_method(expr, env, out, pad)
        if obj_ty.name == GPU_MARK:
            return self._gen_gpu_method(expr, env, out, pad)
        if obj_ty.name == GPUVEC_MARK:
            return self._gen_gpuvec_len(expr, env, out, pad)
        if obj_ty.name == FILE_MARK:
            return self._gen_file_method(expr, env, out, pad)
        if obj_ty.name == SOCKET_MARK:
            return self._gen_socket_method(expr, env, out, pad)
        if obj_ty.name == LISTENER_MARK:
            return self._gen_listener_method(expr, env, out, pad)
        if obj_ty.name in (VEC_MARK, MAP_MARK):
            # un Vec/Map fresco que nadie guarda (`f().len()`, `mk().vals.len()`):
            # el método se llama sobre un temporal que se libera al terminar la
            # sentencia
            fresh_receiver = isinstance(expr.obj, (Call, ArrayLit)) or (
                isinstance(expr.obj, FieldAccess) and self._temp_field(expr.obj, env) is not None)
            if (self._can_capture_arg_temps and fresh_receiver
                    and self._let_creates_fresh_owner(expr.obj, mark_generic_new(expr.obj), env)):
                drop = self._live_drop_fn(obj_ty, "plain")
                if drop is not None:
                    tmp = self._new_tmp()
                    out.append(f"{pad}{self.c_type(obj_ty)} {tmp} = {self.gen_expr(expr.obj, env, out, pad)};")
                    self.pending_expr_temps.append(f"dropfree:{drop}:{tmp}")
                    env = dict(env)
                    env[tmp] = obj_ty
                    expr = MethodCall(Ident(tmp), expr.method, expr.args)
        if obj_ty.name == VEC_MARK:
            return self._gen_vec_method(expr, obj_ty, env, out, pad)
        if obj_ty.name == MAP_MARK:
            return self._gen_map_method(expr, obj_ty, env, out, pad)
        if obj_ty.name == "str":
            return self._gen_str_method(expr, env, out, pad)
        if obj_ty.name != TASK_MARK:
            raise CodegenError(
                tr(f"'.{expr.method}()' on {obj_ty!r} not supported yet by the "
                "C backend.",
                    f"'.{expr.method}()' sobre {obj_ty!r} todavía no soportado por el "
                "backend de C.")
            )
        if expr.method != "join":
            raise CodegenError(tr(f"Task has no method '.{expr.method}()' in the C backend",
                f"Task no tiene método '.{expr.method}()' en el backend de C"))
        inner_ty = obj_ty.args[0] if obj_ty.args else T_VOID
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        # scar_join_wait() espera en la condvar de la tarea; si a quien hace join
        # lo cancelan, sale, y si la tarea joineada hizo panic, lo re-lanza acá
        # (no vuelve)
        if inner_ty.name == "void":
            out.append(f"{pad}scar_join_wait({obj_code}.ctx);")
            return "((void)0)"
        tmp_void = self._new_tmp()
        out.append(f"{pad}void* {tmp_void} = scar_join_wait({obj_code}.ctx);")
        c_inner = self.c_type(inner_ty)
        if self._is_compound(inner_ty.name) and self._compound_is_own_block(inner_ty.name):
            # un struct de usuario ya es un puntero: el void* del join es ese puntero
            return f"(({c_inner}){tmp_void})"
        tmp_val = self._new_tmp()
        out.append(f"{pad}{c_inner} {tmp_val} = *({c_inner}*){tmp_void};")
        out.append(f"{pad}free({tmp_void});")
        return tmp_val

    def _gen_chan_method(self, expr: "MethodCall", obj_ty, env, out, pad) -> str:
        """.send()/.recv()/.close()/.sender()/.receiver() de Chan<T> ->
        scar_chan_*_<T>(). .sender()/.receiver() devuelven el mismo puntero (un
        canal es una referencia compartida), como el intérprete."""
        inner = obj_ty.args[0] if obj_ty.args else T_I32
        self.c_type(obj_ty)  # fuerza la monomorfización de Chan_<T> si aún no ocurrió
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        if expr.method == "send":
            if inner.name in ("Option", "Result"):
                # `c.send(None)` necesita saber de qué Option es
                arg_code = self.gen_expr(expr.args[0], env, out, pad, expected_ty=inner)
            else:
                arg_code = self.gen_expr(expr.args[0], env, out, pad)
            # Qué pasa con el valor que se manda: un str se copia al nodo, así que el
            # del emisor sigue siendo suyo (y lo libera su scope); un struct se mueve
            # al nodo, y _struct_moved_into decide si va tal cual o como
            # copia; Vec/Map, Option/Result: la dueña deja de serlo. El checker lo da
            # por movido en todos los casos, así que no se puede usar después.
            if self._is_compound(inner.name):
                arg_code = self._struct_moved_into(expr.args[0], inner, arg_code, env, out, pad)
            elif inner.name == CHAN_MARK:
                # Chan<Chan<T>>: el canal de adentro viaja con su propia referencia (como
                # al guardarlo en un Vec)
                arg_code = self._chan_for_container(
                    expr.args[0], inner.args[0] if inner.args else T_I32, arg_code, env, out, pad)
            elif inner.name in ("Option", "Result"):
                # como en Vec<Option<T>>: lo propio se entrega, lo prestado se copia (la
                # variable de origen sigue siendo de quien era)
                if (self._owned_compound_field(inner)
                        and not self._owned_compound_value(expr.args[0], inner, env)):
                    arg_code = self._clone_value_expr(inner, arg_code)
            elif inner.name != "str":
                self._note_owner_transfer(expr.args[0], inner)
            if inner.name == "str":
                # scar_chan_send_str copia el valor al nodo: un str fresco pasado directo
                # (concatenación, s[i], llamada, `algo?`) va a un temporal que se libera al
                # terminar la sentencia
                arg_code = self._capture_fresh_str_concat_arg(expr.args[0], arg_code, env, out, pad)
            out.append(f"{pad}scar_chan_send_{self._mangled_name(inner)}({obj_code}, {arg_code});")
            return "((void)0)"
        if expr.method == "recv":
            return f"scar_chan_recv_{self._mangled_name(inner)}({obj_code})"
        if expr.method == "try_recv":
            return f"scar_chan_try_recv_{self._mangled_name(inner)}({obj_code})"
        if expr.method == "close":
            out.append(f"{pad}scar_chan_close_{self._mangled_name(inner)}({obj_code});")
            return "((void)0)"
        if expr.method in ("sender", "receiver"):
            return obj_code
        raise CodegenError(tr(f"Chan has no method '.{expr.method}()' in the C backend",
            f"Chan no tiene método '.{expr.method}()' en el backend de C"))

    def _chan_for_container(self, arg_expr, chan_inner, code, env, out, pad):
        """Un Chan que se guarda en un Vec o un Map: el contenedor necesita su
        propia referencia. Si el canal es de alguien (una variable, un campo),
        incref; si es nuevo (`v.push(chan_new())`), esa única referencia pasa al
        contenedor. El C de la expresión se evalúa una sola vez."""
        if self._let_creates_fresh_owner(arg_expr, mark_generic_new(arg_expr), env):
            return code
        if not self._RE_C_IDENT.fullmatch(code) and not self._expr_simple(arg_expr):
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(TypeAnn(CHAN_MARK, [chan_inner]))} {tmp} = {code};")
            code = tmp
        out.append(f"{pad}scar_chan_incref_{self._mangled_name(chan_inner)}({code});")
        return code

    def _gen_shared_method(self, expr: "MethodCall", env, out, pad) -> str:
        """Con un Shared recién hecha (`shared_new(4).get(0)`, el
        resultado de una fn), nadie más la tiene: se usa y se suelta acá (antes
        quedaba sin soltar)."""
        if not Parser._is_place(expr.obj) and expr.method != "clone":
            table = self._new_tmp()
            out.append(f"{pad}ScarShared* {table} = {self.gen_expr(expr.obj, env, out, pad)};")
            kind = self.infer(expr, env)
            code = self._gen_shared_method_in(expr, table, env, out, pad)
            if kind.name == "void":
                out.append(f"{pad}{code};")
                out.append(f"{pad}scar_shared_decref({table});")
                return "((void)0)"
            res = self._new_tmp()
            out.append(f"{pad}{self.c_type(kind)} {res} = {code};")
            out.append(f"{pad}scar_shared_decref({table});")
            return res
        return self._gen_shared_method_in(expr, self.gen_expr(expr.obj, env, out, pad), env, out, pad)

    def _gen_gpu_method(self, expr: "MethodCall", env, out, pad) -> str:
        """g.metodo(...) de la Gpu (native/runtime/gpu.c). Primero g y después cada argumento a
        un temporal, en orden, como el intérprete (en C el orden de los argumentos no está
        fijado). Un GpuVec o un Vec recién hecho que se pasa (`g.download(g.zeros(4))`) se
        suelta al terminar la sentencia."""
        from type_checker import Checker
        elem = TypeAnn(getattr(expr, "gpu_elem", "f32"))
        params, ret = Checker.gpu_method_sig(expr.method, elem)
        vals = []
        code = self.gen_expr(expr.obj, env, out, pad)
        tmp = self._new_tmp()
        out.append(f"{pad}ScarGpu {tmp} = {code};")
        vals.append(tmp)
        for a, pty in zip(expr.args, params):
            code = self.gen_expr(a, env, out, pad, expected_ty=pty)
            if pty.name == GPUVEC_MARK:
                code = self._capture_fresh_comp_arg(a, code, env, out, pad)
            elif pty.name == VEC_MARK:
                code = self._capture_fresh_owned_arg(a, code, env, out, pad)
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(pty)} {tmp} = {code};")
            if pty.name == VEC_MARK and expr.method != "accumulate_product_strided":
                # el lado Vec<T> de subir y bajar va como (largo, datos): una función de gpu.c
                # para f32, u32 e i32
                vals += [f"{tmp}.len", f"{tmp}.data"]
            else:
                vals.append(tmp)
        if expr.method == "download":
            # el Vec<T> nuevo del largo del GpuVec, y gpu.c lo llena
            vec_ty = self.c_type(ret)
            res = self._new_tmp()
            out.append(f"{pad}{vec_ty} {res} = scar_vec_new_{self._mangled_name(elem)}({vals[1]}->n);")
            out.append(f"{pad}{res}.len = {vals[1]}->n;")
            out.append(f"{pad}scar_gpu_m_download({vals[0]}, {vals[1]}, {res}.data);")
            return res
        call = f"scar_gpu_m_{expr.method}({', '.join(vals)})"
        if ret.name == "void":
            out.append(f"{pad}{call};")
            return "((void)0)"
        return call

    def _gen_gpuvec_len(self, expr: "MethodCall", env, out, pad) -> str:
        """x.len() de un GpuVec: cuántos f32 tiene."""
        code = self.gen_expr(expr.obj, env, out, pad)
        code = self._capture_fresh_comp_arg(expr.obj, code, env, out, pad)
        return f"({code})->n"

    def _gen_shared_method_in(self, expr: "MethodCall", obj_code, env, out, pad) -> str:
        """leer/poner/precargar/poner_par/buscar_par/largo/clonar de un Shared (shared.c). clonar() da
        otra referencia contada al MISMO arreglo: quien la recibe es su dueña."""
        args = [self.gen_expr(a, env, out, pad) for a in expr.args]
        if expr.method in ("set_pair", "find_pair"):
            # en orden, como el intérprete (en C el orden de los argumentos no está fijado)
            vals = []
            for c in [obj_code] + args:
                tmp = self._new_tmp()
                out.append(f"{pad}__auto_type {tmp} = {c};")
                vals.append(tmp)
            obj_code, args = vals[0], vals[1:]
        if expr.method == "get":
            return f"scar_shared_read({obj_code}, {args[0]})"
        if expr.method == "set":
            return f"scar_shared_put({obj_code}, {args[0]}, (uint64_t)({args[1]}))"
        if expr.method == "prefetch":
            return f"scar_shared_prefetch({obj_code}, {args[0]})"
        if expr.method == "set_pair":
            return f"scar_shared_put_pair({obj_code}, {args[0]}, (uint64_t)({args[1]}), (uint64_t)({args[2]}))"
        if expr.method == "find_pair":
            # los dos de una vez a dos temporales, y el Option según la clave
            opt = self.c_type(TypeAnn(OPTION_MARK, [T_U64]))
            ta, tb, to = self._new_tmp(), self._new_tmp(), self._new_tmp()
            out.append(f"{pad}uint64_t {ta}, {tb};")
            out.append(f"{pad}scar_shared_read_pair({obj_code}, {args[0]}, &{ta}, &{tb}, \"buscar_par\");")
            out.append(f"{pad}{opt} {to} = {ta} == (uint64_t)({args[1]}) ? {opt}_Some({tb}) : {opt}_None();")
            return to
        if expr.method == "len":
            return f"({obj_code})->n"
        if expr.method == "clone":
            return f"scar_shared_incref({obj_code})"
        raise CodegenError(tr(f"Shared has no method '.{expr.method}()' in the C backend",
            f"Shared no tiene método '.{expr.method}()' en el backend de C"))

    def _gen_pipe_method(self, expr: "MethodCall", env, out, pad) -> str:
        """.read_fd()/.write_fd() de Pipe: los campos de ScarPipe, como en el
        intérprete."""
        if expr.method not in ("read_fd", "write_fd"):
            raise CodegenError(tr(f"Pipe has no method '.{expr.method}()' in the C backend",
                f"Pipe no tiene método '.{expr.method}()' en el backend de C"))
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        return f"{obj_code}.{expr.method}"

    def _gen_file_method(self, expr: "MethodCall", env, out, pad) -> str:
        """.read_all()/.write()/.close() de File -> scar_file_*(), como ScarFile
        en el intérprete."""
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        if expr.method == "read_all":
            self.c_type(TypeAnn("Result", [T_STR]))  # registra Result_str
            self.needs_file_io = True
            return f"scar_file_read_all({obj_code})"
        done = self._bytes_method(expr, obj_code, env, out, pad, "file", "needs_file_io")
        if done is not None:
            return done
        if expr.method in ("read_f32", "write_f32"):
            # un Vec<f32> entero de una vez (native/runtime/file_f32.c)
            self.needs_file_io = True
            self.needs_file_f32 = True
            self.c_type(TypeAnn("Result", [TypeAnn(VEC_MARK, [T_F32])]))
            self.c_type(TypeAnn("Result", [T_STR]))
            self.c_type(TypeAnn("Result", [T_I32]))
            arg_code = self.gen_expr(expr.args[0], env, out, pad)
            if expr.method == "write_f32":
                arg_code = self._capture_fresh_owned_arg(expr.args[0], arg_code, env, out, pad)
            return f"scar_file_{expr.method}({obj_code}, {arg_code})"
        if expr.method == "close":
            self.needs_file_io = True
            out.append(f"{pad}scar_file_close({obj_code});")
            return "((void)0)"
        raise CodegenError(tr(f"File has no method '.{expr.method}()' in the C backend",
            f"File no tiene método '.{expr.method}()' en el backend de C"))

    def _bytes_method(self, expr, obj_code, env, out, pad, kind, flag):
        """.read_bytes(n), .read_u8(n), .write(s) y .write_bytes(v) de un File o
        un Socket (`tipo` "file" o "socket"; `flag`, el needs_* de su runtime,
        que se emite entero y también usa Result_str/_i32). None si es otro
        método. El str armado de un write (`f.write(a + b)`) y el Vec de un
        write_bytes van a un temporal. read_bytes da un Vec<i32> y read_u8 un
        Vec<u8>; write_bytes escribe un Vec<i32> o un Vec<u8>. Cada uno usa las
        funciones de su tipo de elemento (ver _read_bytes_helpers_c)."""
        if expr.method in ("read_bytes", "read_u8"):
            elem = "u8" if expr.method == "read_u8" else "i32"
            n_code = self.gen_expr(expr.args[0], env, out, pad)
            setattr(self, flag, True)
            self._read_bytes_used.add((kind, elem))
            self.c_type(TypeAnn("Result", [TypeAnn(VEC_MARK, [TypeAnn(elem)])]))  # registra Vec/Result
            self.c_type(TypeAnn("Result", [T_STR]))
            self.c_type(TypeAnn("Result", [T_I32]))
            return f"scar_{kind}_{expr.method}({obj_code}, {n_code})"
        if expr.method == "write":
            arg_code = self.gen_expr(expr.args[0], env, out, pad)
            arg_code = self._capture_fresh_str_concat_arg(expr.args[0], arg_code, env, out, pad)
            self.c_type(TypeAnn("Result", [T_I32]))  # registra Result_i32
            setattr(self, flag, True)
            return f"scar_{kind}_write({obj_code}, {arg_code})"
        if expr.method == "write_bytes":
            elem = self.infer(expr.args[0], env).args[0].name
            arg_code = self.gen_expr(expr.args[0], env, out, pad)
            arg_code = self._capture_fresh_owned_arg(expr.args[0], arg_code, env, out, pad)
            setattr(self, flag, True)
            self._read_bytes_used.add((kind + "_w", elem))
            self.c_type(TypeAnn("Result", [TypeAnn(VEC_MARK, [TypeAnn(elem)])]))
            self.c_type(TypeAnn("Result", [T_STR]))
            self.c_type(TypeAnn("Result", [T_I32]))
            return f"scar_{kind}_write_bytes{_BYTES_SUFFIX[elem]}({obj_code}, {arg_code})"
        return None

    def _gen_socket_method(self, expr: "MethodCall", env, out, pad) -> str:
        """.read()/.write()/.close() de Socket -> scar_socket_*(), como ScarSocket
        en el intérprete. .read() espera con select(), timeout y cancelación."""
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        if expr.method == "read":
            self.c_type(TypeAnn("Result", [T_STR]))  # registra Result_str
            self.needs_net_io = True
            return f"scar_socket_read({obj_code})"
        done = self._bytes_method(expr, obj_code, env, out, pad, "socket", "needs_net_io")
        if done is not None:
            return done
        if expr.method == "close":
            self.needs_net_io = True
            out.append(f"{pad}scar_socket_close({obj_code});")
            return "((void)0)"
        raise CodegenError(tr(f"Socket has no method '.{expr.method}()' in the C backend",
            f"Socket no tiene método '.{expr.method}()' en el backend de C"))

    def _read_bytes_helpers_c(self):
        """Lectura y escritura binaria con el contrato del intérprete: a y de un
        Vec<i32> de bytes 0..255 (read_bytes, de antes de u8) o un Vec<u8>
        (read_u8). Las dos salen de las mismas plantillas de native/runtime/,
        con el tipo del elemento; las de i32 conservan sus nombres de siempre y
        las de u8 llevan "_u8". Marcas de las plantillas: METODO (read_bytes o
        read_u8, nombre de la función y de sus mensajes), T y CT (el elemento:
        i32/int32_t o u8/uint8_t), SUF ("" o "_u8"), y en la escritura BYTES y
        SOLTAR (un Vec<i32> se pasa a bytes revisando cada valor y se libera esa
        copia; los datos de un Vec<u8> ya son los bytes). Mientras junta bytes,
        el Vec está en el registro de dueñas vivas, para que una cancelación o
        un panic en la espera lo suelte."""
        panic = panic_c(self.has_tasks)
        now = "scar_monotonic_now()" if self.has_tasks else "__scar_io_monotonic_now()"
        # con tasks, cada vuelta de la espera mira si la cancelaron y le deja el
        # trabajador 0 a main si espera (ver scar_yield_to_main en scheduler.c)
        cancel = ("        scar_cancel_check();\n#ifdef SCAR_SCHEDULER\n"
                  "        scar_yield_to_main();\n#endif\n") if self.has_tasks else ""
        used = self._read_bytes_used
        c = ""
        for elem in ("i32", "u8"):
            if not any(e == elem for _, e in used):
                continue
            suf = _BYTES_SUFFIX[elem]
            vec = self.c_type(TypeAnn(VEC_MARK, [TypeAnn(elem)]))
            res = self.c_type(TypeAnn("Result", [TypeAnn(VEC_MARK, [TypeAnn(elem)])]))
            c += (
                f"static void scar_drop_bytes_tmp{suf}(void *slot) {{ scar_vec_free_{elem}(*({vec}*)slot); }}\n"
                f"static {res} scar_bytes_err{suf}(const char *msg) {{\n"
                f"    size_t n = strlen(msg);\n"
                f"    char *e = scar_malloc(n + 1);\n"
                f"    memcpy(e, msg, n + 1);\n"
                f"    return {res}_Err(e);\n"
                f"}}\n"
            )
            # escribir: un Vec<i32> se pasa a bytes revisando cada valor
            # (scar_bytes_from_vec); los datos de un Vec<u8> ya son los bytes
            writes = [t for t in ("file_w", "socket_w") if (t, elem) in used]
            if writes and elem == "i32":
                c += runtime_c.template_text("read_bytes_vec", VEC=str(vec), PANIC=str(panic))
            bytes_ = "scar_bytes_from_vec(v)" if elem == "i32" else "v.data"
            release = "free(b);" if elem == "i32" else "(void)b;"
            if "file_w" in writes:
                c += runtime_c.template_text("file_write_bytes", VEC=str(vec), SUF=suf,
                                     BYTES=bytes_, SOLTAR=release)
            if "socket_w" in writes:
                c += runtime_c.template_text("socket_write_bytes", VEC=str(vec), SUF=suf,
                                     BYTES=bytes_, SOLTAR=release)
            method_name = "read_bytes" if elem == "i32" else "read_u8"
            if ("file", elem) in used:
                c += runtime_c.template_text("file_read_bytes", RES=str(res), PANIC=str(panic), VEC=str(vec),
                                     METODO=method_name, T=elem, CT=C_TYPE[elem], SUF=suf)
            if ("socket", elem) in used:
                c += runtime_c.template_text("socket_read_bytes", RES=str(res), PANIC=str(panic), VEC=str(vec),
                                     METODO=method_name, T=elem, CT=C_TYPE[elem], SUF=suf,
                                     AHORA=str(now), CANCEL=str(cancel))
        return c

    def _file_f32_c(self):
        """scar_file_read_f32 / scar_file_write_f32 (native/runtime/file_f32.c),
        con su constructor de Err."""
        vec = self.c_type(TypeAnn(VEC_MARK, [T_F32]))
        res = self.c_type(TypeAnn("Result", [TypeAnn(VEC_MARK, [T_F32])]))
        return (
            f"static {res} scar_f32_err(const char *msg) {{\n"
            f"    size_t n = strlen(msg);\n"
            f"    char *e = scar_malloc(n + 1);\n"
            f"    memcpy(e, msg, n + 1);\n"
            f"    return {res}_Err(e);\n"
            f"}}\n"
            + runtime_c.template_text("file_f32", RES=str(res), VEC=str(vec), PANIC=str(panic_c(self.has_tasks)))
        )

    def _gen_listener_method(self, expr: "MethodCall", env, out, pad) -> str:
        """.accept()/.close()/.port() de Listener -> scar_listener_*(). .accept() espera
        con select(), timeout y cancelación, como scar_socket_read()."""
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        if expr.method == "accept":
            self.c_type(TypeAnn("Result", [TypeAnn(SOCKET_MARK)]))  # registra Result_Socket
            self.needs_net_io = True
            return f"scar_listener_accept({obj_code})"
        if expr.method == "close":
            self.needs_net_io = True
            out.append(f"{pad}scar_listener_close({obj_code});")
            return "((void)0)"
        if expr.method == "port":
            self.needs_net_io = True
            return f"scar_listener_port({obj_code})"
        raise CodegenError(tr(f"Listener has no method '.{expr.method}()' in the C backend",
            f"Listener no tiene método '.{expr.method}()' en el backend de C"))

    def _gen_vec_method(self, expr: "MethodCall", obj_ty, env, out, pad) -> str:
        """.push()/.get()/.pop()/.set()/.replace()/.len() de Vec<T> ->
        scar_vec_*_<T>(). Las que mutan reciben la dirección del struct Vec del
        que llama, así que obj_code tiene que ser una lvalue de C (una variable,
        un campo, un índice): se valida acá con un mensaje claro en vez de dejar
        que gcc falle con `&` de un rvalue."""
        inner = obj_ty.args[0] if obj_ty.args else T_I32
        self.c_type(obj_ty)  # fuerza la monomorfización de Vec_<T> si aún no ocurrió
        # _mangled_name y no inner.name, y el mismo nombre que las definiciones de
        # _vec_c_type, o el C no linkea
        name_part = self._mangled_name(inner)
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        if expr.method in ("push", "pop", "set", "replace"):
            # un lugar que pasa por v[i] (m[i].push(x), red[k].pesos.push(x)) es una
            # lvalue de C aunque lleve paréntesis (*scar_vec_place_...)
            if not self._is_c_lvalue(obj_code) and not Parser._is_place(expr.obj):
                raise CodegenError(
                    tr(f"'.{expr.method}()' on a Vec requires a real variable or field "
                    f"(not an intermediate expression); assign it to a variable "
                    f"with 'let' first.",
                        f"'.{expr.method}()' sobre Vec requiere una variable o campo "
                    f"real (no una expresión intermedia); asígnalo a una variable "
                    f"con 'let' primero.")
                )
        if expr.method in ("push", "set", "replace"):
            # replace toma el valor como set; además devuelve el viejo
            value_arg = expr.args[1] if expr.method in ("set", "replace") else expr.args[0]
            idx_pre = None
            if expr.method in ("set", "replace"):
                # el índice se evalúa antes que el valor, como en el intérprete
                idx_pre = self.gen_expr(expr.args[0], env, out, pad)
                if not self._expr_simple(expr.args[0]):
                    t_idx = self._new_tmp()
                    out.append(f"{pad}int32_t {t_idx} = {idx_pre};")
                    idx_pre = t_idx
            if inner.name in ("Option", "Result", VEC_MARK, MAP_MARK):
                # `v.push(None)` necesita saber de qué Option es, y `m.push(vec_new())`
                # de qué Vec (sin esto salía un Vec<i32> y el C no compilaba)
                arg_code = self.gen_expr(value_arg, env, out, pad, expected_ty=inner)
            else:
                arg_code = self.gen_expr(value_arg, env, out, pad)
            # set() transfiere el valor que entra igual que push(); además libera el
            # viejo (scar_vec_set). Con T struct, el bloque de donde se copiaron los
            # campos (shell_free_var) se suelta después de emitir la llamada.
            shell_free_var = None
            if inner.name == "str":
                # str: el Vec es dueño de un texto propio. Un str fresco sin otra dueña
                # (concatenación, s[i], una llamada) se mueve tal cual; lo demás (un
                # literal, una variable, que sigue siendo de quien era) se copia con
                # scar_str_concat(x, "").
                if not (self._is_fresh_str_concat_expr(value_arg, env) or self._is_fresh_str_call(value_arg)):
                    arg_code = self._capture_fresh_str_concat_arg(value_arg, arg_code, env, out, pad)
                    arg_code = f'scar_str_concat({arg_code}, "")'
                    self.needs_str_concat = True
            elif self._is_compound(inner.name):
                # struct: scar_vec_push_<T> recibe el struct por valor y lo copia al slot;
                # esa copia mueve todos sus campos con dueño al Vec. El bloque de donde
                # salió (shell) queda vacío y se suelta sin liberar sus campos (con
                # {T}_free serían double free). arg_code puede ser una llamada (X_new(...)):
                # va a un temporal para evaluarla una sola vez. La variable de origen deja
                # de ser dueña (_note_owner_transfer). `v.push(c.dato)` con c viva saca el
                # campo a un temporal y c se libera entera al salir.
                taken = None
                if isinstance(value_arg, FieldAccess):
                    taken = self._take_owned_field(value_arg, inner, arg_code, env, out, pad)
                if taken is not None:
                    arg_code = self._compound_contents_c(inner.name, taken)
                    shell_free_var = taken
                    if expr.method == "push":
                        out.append(f"{pad}scar_vec_push_{name_part}(&{obj_code}, {arg_code});")
                    elif expr.method == "replace":
                        old = self._new_tmp()
                        out.append(f"{pad}{self._compound_c_type(inner.name)} {old} = "
                                   f"scar_vec_replace_{name_part}(&{obj_code}, {idx_pre}, {arg_code});")
                        out.extend(self._release_shell_lines(inner.name, shell_free_var, pad))
                        return old
                    else:
                        out.append(f"{pad}scar_vec_set_{name_part}(&{obj_code}, {idx_pre}, {arg_code});")
                    out.extend(self._release_shell_lines(inner.name, shell_free_var, pad))
                    return "((void)0)"
                tmp = self._new_tmp()
                out.append(f"{pad}{self._compound_c_type(inner.name)} {tmp} = {arg_code};")
                arg_code = self._compound_contents_c(inner.name, tmp)
                # el origen de la variable se consulta antes de _note_owner_transfer, que
                # la desmarca
                shell_is_plain_malloc = (
                    isinstance(value_arg, Ident)
                    and self._owner_origin(value_arg.name) == "plain"
                )
                self._note_owner_transfer(value_arg, inner)
                # el shell vacío se suelta siempre: si era de la arena, scar_blk_release
                # no hace nada
                shell_free_var = tmp
            elif inner.name in ("Option", "Result"):
                # Vec<Option<T>>: como un campo Option de un struct: lo propio
                # se entrega, lo prestado se copia; un Option de números va tal cual
                if (self._owned_compound_field(inner)
                        and not self._owned_compound_value(value_arg, inner, env)):
                    arg_code = self._clone_value_expr(inner, arg_code)
            elif inner.name in (VEC_MARK, MAP_MARK):
                # Vec<Vec<T>> / Vec<Map<K,V>>: el de afuera se queda con el de adentro
                # (_valor_entregado: uno fresco tal cual, una dueña transferida, un campo
                # sacado, uno prestado copiado)
                arg_code = self._delivered_value(value_arg, inner, arg_code, env, out, pad)
            elif inner.name == CHAN_MARK:
                # Chan<T>: el Vec guarda una referencia más (incref). Quien lo pushea
                # sigue siendo dueño de la suya, y el Vec puede sobrevivir a su scope.
                chan_inner = inner.args[0] if inner.args else T_I32
                arg_code = self._chan_for_container(expr.args[0], chan_inner, arg_code, env, out, pad)
            if expr.method == "replace":
                old = self._new_tmp()
                ret_c = (self._compound_c_type(inner.name) if self._is_compound(inner.name)
                         else self.c_type(inner))
                out.append(f"{pad}{ret_c} {old} = scar_vec_replace_{name_part}(&{obj_code}, {idx_pre}, {arg_code});")
                if shell_free_var is not None:
                    out.extend(self._release_shell_lines(inner.name, shell_free_var, pad))
                return old
            if expr.method == "push":
                out.append(f"{pad}scar_vec_push_{name_part}(&{obj_code}, {arg_code});")
            else:
                out.append(f"{pad}scar_vec_set_{name_part}(&{obj_code}, {idx_pre}, {arg_code});")
            if shell_free_var is not None:
                out.extend(self._release_shell_lines(inner.name, shell_free_var, pad))
            return "((void)0)"
        if expr.method == "get":
            idx_code = self.gen_expr(expr.args[0], env, out, pad)
            return f"scar_vec_get_{name_part}({obj_code}, {idx_code})"
        if expr.method == "pop":
            return f"scar_vec_pop_{name_part}(&{obj_code})"
        if expr.method == "len":
            return f"scar_vec_len_{name_part}({obj_code})"
        if expr.method == "sum":
            return f"scar_vec_sum_{name_part}({obj_code})"
        if expr.method == "dot":
            other = self.gen_expr(expr.args[0], env, out, pad)
            return f"scar_vec_dot_{name_part}({obj_code}, {other})"
        if expr.method == "fill":
            # v.fill(x): el Vec (o el pedazo) va por valor y
            # se escribe por su puntero a los datos. x es una lectura simple (lo pide
            # el checker), así que no cambia el Vec antes de llenarlo.
            x = self.gen_expr(expr.args[0], env, out, pad, expected_ty=inner)
            if ("fill", name_part) not in self.vec_chunk_defs:
                self.vec_chunk_defs[("fill", name_part)] = \
                    self._vec_c_fill(name_part, self.c_type(obj_ty), inner)
            out.append(f"{pad}scar_vec_fill_{name_part}({obj_code}, {x});")
            return "((void)0)"
        if expr.method == "copy_from":
            other = self.gen_expr(expr.args[0], env, out, pad)
            if ("copy_from", name_part) not in self.vec_chunk_defs:
                self.vec_chunk_defs[("copy_from", name_part)] = \
                    self._vec_c_copy(name_part, self.c_type(obj_ty), inner)
            out.append(f"{pad}scar_vec_copy_from_{name_part}({obj_code}, {other});")
            return "((void)0)"
        if expr.method in ("accumulate_from", "dot_crelu2", "prefetch"):
            # cada argumento a un temporal, en orden (como el intérprete): en C
            # el orden de los argumentos de una llamada no está fijado
            vals = []
            for j, a in enumerate([expr.obj] + list(expr.args)):
                if j == 0:
                    code = obj_code
                elif vec_arg_is_read(expr.method, j - 1):
                    code = self.gen_expr(a, env, out, pad)
                else:
                    code = self.gen_expr(a, env, out, pad, expected_ty=inner)
                tmp = self._new_tmp()
                out.append(f"{pad}__auto_type {tmp} = {code};")
                vals.append(tmp)
            fn = name_part
            extra = ()
            if expr.method == "accumulate_from":
                # las filas pueden ser de un entero más angosto (pesos de i8)
                row_ty = self.infer(expr.args[1], env)
                row = row_ty.args[0] if row_ty.args else inner
                if row.name != inner.name:
                    fn = f"{name_part}_de_{row.name}"
                    extra = (row, self.c_type(row_ty))
            key = (expr.method, fn)
            if key not in self.vec_chunk_defs:
                make = {"accumulate_from": self._vec_c_accumulate_from, "dot_crelu2": self._vec_c_dot_crelu2,
                         "prefetch": self._vec_c_prefetch}[expr.method]
                self.vec_chunk_defs[key] = make(name_part, self.c_type(obj_ty), inner, *extra)
            call = f"scar_vec_{expr.method}_{fn}({', '.join(vals)})"
            if expr.method == "dot_crelu2":
                return call
            out.append(f"{pad}{call};")
            return "((void)0)"
        if expr.method == "accumulate_product":
            # cada argumento a un temporal, en orden (como el intérprete)
            vals = []
            tmp = self._new_tmp()
            out.append(f"{pad}__auto_type {tmp} = {obj_code};")
            vals.append(tmp)
            for j, a in enumerate(expr.args):
                code = self.gen_expr(a, env, out, pad) if j < 2 else self.gen_expr(a, env, out, pad, expected_ty=T_I32)
                tmp = self._new_tmp()
                out.append(f"{pad}__auto_type {tmp} = {code};")
                vals.append(tmp)
            if ("accumulate_product", name_part) not in self.vec_chunk_defs:
                self.vec_chunk_defs[("accumulate_product", name_part)] = runtime_c.template_text(
                    "accumulate_product", NP=name_part, VEC=self.c_type(obj_ty), T=self.c_type(inner),
                    PANIC=panic_c(self.has_tasks))
            out.append(f"{pad}scar_vec_accumulate_product_{name_part}({', '.join(vals)});")
            return "((void)0)"
        if expr.method == "dot_crelu":
            other = self.gen_expr(expr.args[0], env, out, pad)
            cap = self.gen_expr(expr.args[1], env, out, pad, expected_ty=inner)
            if ("dot_crelu", name_part) not in self.vec_chunk_defs:
                self.vec_chunk_defs[("dot_crelu", name_part)] = \
                    self._vec_c_dot_crelu(name_part, self.c_type(obj_ty), inner)
            return f"scar_vec_dot_crelu_{name_part}({obj_code}, {other}, {cap})"
        if expr.method == "accumulate":
            # el Vec (o el pedazo) va por valor: escribe por su puntero a los datos
            other = self.gen_expr(expr.args[0], env, out, pad)
            k = self.gen_expr(expr.args[1], env, out, pad, expected_ty=inner)
            # el otro puede ser de un entero más angosto (pesos de i8): su propia función
            other_ty = self.infer(expr.args[0], env)
            other_inner = other_ty.args[0] if other_ty.args else inner
            fn = name_part if other_inner.name == inner.name else f"{name_part}_de_{other_inner.name}"
            if inner.name in INTEGER_TYPES and ("accumulate", fn) not in self.vec_chunk_defs:
                self.vec_chunk_defs[("accumulate", fn)] = \
                    self._vec_c_accumulate_int(name_part, self.c_type(obj_ty), inner, other_inner,
                                                self.c_type(other_ty))
            out.append(f"{pad}scar_vec_accumulate_{fn}({obj_code}, {other}, {k});")
            return "((void)0)"
        raise CodegenError(tr(f"Vec has no method '.{expr.method}()' in the C backend",
            f"Vec no tiene método '.{expr.method}()' en el backend de C"))

    @staticmethod
    def _is_c_lvalue(code: str) -> bool:
        """True si `code` (C ya generado) es una lvalue con dirección propia: un
        identificador, o una cadena de `.campo`/`->campo`/`[índice]` sobre uno.
        Un paréntesis delata una llamada u otra expresión intermedia."""
        return "(" not in code and ")" not in code

    def _gen_map_method(self, expr: "MethodCall", obj_ty, env, out, pad) -> str:
        """.set()/.get()/.remove()/.len() de Map<K,V> -> scar_map_*_<K>_<V>()."""
        key_ty = obj_ty.args[0] if obj_ty.args else T_I32
        val_ty = obj_ty.args[1] if len(obj_ty.args) > 1 else T_I32
        self.c_type(obj_ty)  # fuerza la monomorfización de Map_<K>_<V> si aún no ocurrió
        # _mangled_name y no val_ty.name, y el mismo nombre que las definiciones
        # de _map_c_type, o el C no linkea
        suffix = f"{key_ty.name}_{self._mangled_name(val_ty)}"
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        if expr.method == "set":
            key_code = self.gen_expr(expr.args[0], env, out, pad)
            if not self._expr_simple(expr.args[0]) and not self._expr_simple(expr.args[1]):
                # la clave se evalúa antes que el valor (ver _secuenciar)
                t_key = self._new_tmp()
                out.append(f"{pad}{self.c_type(self.infer(expr.args[0], env))} {t_key} = {key_code};")
                key_code = t_key
            if val_ty.name in ("Option", "Result"):
                # `m.set(k, None)` necesita saber de qué Option es
                val_code = self.gen_expr(expr.args[1], env, out, pad, expected_ty=val_ty)
            else:
                val_code = self.gen_expr(expr.args[1], env, out, pad)
            # Clave o valor str: el Map es dueño de un texto propio. Un str fresco
            # (concatenación, s[i], una llamada) se mueve; lo demás (un literal, una
            # variable que sigue siendo de quien era) se copia con scar_str_concat(x,
            # "").
            if key_ty.name == "str":
                if not (self._is_fresh_str_concat_expr(expr.args[0], env) or self._is_fresh_str_call(expr.args[0])):
                    key_code = self._capture_fresh_str_concat_arg(expr.args[0], key_code, env, out, pad)
                    key_code = f'scar_str_concat({key_code}, "")'
                    self.needs_str_concat = True
            if val_ty.name == "str":
                if not (self._is_fresh_str_concat_expr(expr.args[1], env) or self._is_fresh_str_call(expr.args[1])):
                    val_code = self._capture_fresh_str_concat_arg(expr.args[1], val_code, env, out, pad)
                    val_code = f'scar_str_concat({val_code}, "")'
                    self.needs_str_concat = True
            else:
                # V struct: set() transfiere el puntero (la raíz deja de ser dueña, como
                # en el checker). `m.set(k, c.dato)` con c viva saca el campo a un
                # temporal, y c se libera entera al salir.
                taken = None
                if val_ty.name in ("Option", "Result"):
                    # Map<K, Option<T>>: como Vec<Option<T>>
                    if (self._owned_compound_field(val_ty)
                            and not self._owned_compound_value(expr.args[1], val_ty, env)):
                        val_code = self._clone_value_expr(val_ty, val_code)
                elif val_ty.name in (VEC_MARK, MAP_MARK):
                    # Map<K,Vec<T>> / Map<K,Map<..>>: la misma regla que el push de
                    # Vec<Vec<T>>
                    val_code = self._delivered_value(expr.args[1], val_ty, val_code, env, out, pad)
                elif isinstance(expr.args[1], FieldAccess):
                    taken = self._take_owned_field(expr.args[1], val_ty, val_code, env, out, pad)
                if val_ty.name in (VEC_MARK, MAP_MARK, "Option", "Result"):
                    pass
                elif taken is not None:
                    val_code = taken
                else:
                    self._note_owner_transfer(expr.args[1], val_ty)
                if val_ty.name == CHAN_MARK:
                    # Chan<T>: el Map guarda una referencia más (incref), como el push de
                    # Vec
                    chan_inner = val_ty.args[0] if val_ty.args else T_I32
                    val_code = self._chan_for_container(expr.args[1], chan_inner, val_code, env, out, pad)
            out.append(f"{pad}scar_map_set_{suffix}({obj_code}, {key_code}, {val_code});")
            return "((void)0)"
        if expr.method == "get":
            key_code = self.gen_expr(expr.args[0], env, out, pad)
            return f"scar_map_get_{suffix}({obj_code}, {key_code})"
        if expr.method == "remove":
            key_code = self.gen_expr(expr.args[0], env, out, pad)
            return f"scar_map_remove_{suffix}({obj_code}, {key_code})"
        if expr.method == "len":
            return f"scar_map_len_{suffix}({obj_code})"
        raise CodegenError(tr(f"Map has no method '.{expr.method}()' in the C backend",
            f"Map no tiene método '.{expr.method}()' en el backend de C"))

    def _gen_str_method(self, expr: "MethodCall", env, out, pad) -> str:
        """Métodos de solo lectura de str -> funciones de <string.h> (o una
        expresión corta cuando no hay una directa). obj y arg van siempre a
        temporales: el código de C podría tener efectos (scar_str_concat) y
        sustituirlo más de una vez lo evaluaría más de una vez."""
        tmp_o = self._new_tmp()
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        if (self._is_place_expr(expr.obj) and expr.args
                and self._reaches_place(expr.args[0], expr.obj, env)):
            # Un receptor leído del campo de una variable, con un argumento que
            # llama a una fn que puede reasignar ese campo (`p.b.contains(f(p).b)`):
            # se usa una copia (el intérprete ve el valor de ese momento), liberada al
            # terminar la sentencia. El campo de un temporal (`f().b`) ya es propio.
            self.needs_str_concat = True
            out.append(f'{pad}const char* {tmp_o} = scar_str_concat({obj_code}, "");')
            self.pending_expr_temps.append(tmp_o)
            obj_code = None
        else:
            out.append(f"{pad}const char* {tmp_o} = {obj_code};")
        # si el receptor era un str fresco (`(a + b).len()`), tmp_o es el único
        # nombre de ese texto: va a pending_expr_temps
        if obj_code is not None and (
                self._is_fresh_str_concat_expr(expr.obj, env) or self._is_fresh_str_call(expr.obj)):
            # también un str fresco de una llamada, `f().len()`
            self.pending_expr_temps.append(tmp_o)
        if expr.method == "len":
            self.needs_utf8_len = True
            return f"scar_utf8_len({tmp_o})"
        if expr.method in ("contains", "starts_with", "ends_with"):
            tmp_a = self._new_tmp()
            arg_code = self.gen_expr(expr.args[0], env, out, pad)
            out.append(f"{pad}const char* {tmp_a} = {arg_code};")
            if self._is_fresh_str_concat_expr(expr.args[0], env) or self._is_fresh_str_call(expr.args[0]):
                self.pending_expr_temps.append(tmp_a)
            if expr.method == "contains":
                return f"(strstr({tmp_o}, {tmp_a}) != NULL)"
            if expr.method == "starts_with":
                return f"(strncmp({tmp_o}, {tmp_a}, strlen({tmp_a})) == 0)"
            # ends_with: el && corta antes del strcmp si tmp_o es más corto que
            # tmp_a, así nunca se calcula un puntero antes del principio
            return (
                f"(strlen({tmp_o}) >= strlen({tmp_a}) && "
                f"strcmp({tmp_o} + strlen({tmp_o}) - strlen({tmp_a}), {tmp_a}) == 0)"
            )
        raise CodegenError(tr(f"str has no method '.{expr.method}()' in the C backend",
            f"str no tiene método '.{expr.method}()' en el backend de C"))

    @staticmethod
    def _expr_simple(e) -> bool:
        """Sin efectos ni panics al evaluarse: un literal, una variable o una
        cadena de campos de una variable."""
        while isinstance(e, FieldAccess):
            e = e.obj
        return isinstance(e, (Ident, NumLit, StrLit, BoolLit))
