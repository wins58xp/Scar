"""Mixin Propiedad de Codegen (paso C6): quién libera cada valor. El registro
de dueñas por scope, los frees al cerrar un scope o al salir con return/break,
los movimientos (let, argumentos, campos, push/send), los flags de propiedad
y el registro de vivas para panic/cancelación. Si un valor es nuevo (y se
puede entregar sin copiar) lo decide Frescura.
"""

import re

from parser import (is_enum_new, mark_generic_new,
    Ident, Call, FieldAccess, StructLit, SpawnExpr, 
)
from types_ import TypeAnn, T_I32, T_STR, moved_message, COMP_MARK
from prelude import TAG_SOME_OK, TAG_NONE_ERR
import places

from .common import (
    panic_c,
    BUILTIN_SIGS, CHAN_MARK, CodegenError, _expr_mentions_path, _field_path, literal_c,
    MAP_MARK, VEC_MARK,
)
from .common import GPU_MARK, GPUVEC_MARK, RC_MARKS, RC_C


class Ownership:
    # ---- Registro de dueñas vivas (runtime) ----
    #
    # Una task cancelada (o que hace panic) salta con siglongjmp hasta su
    # envoltorio y se saltea los free() que el codegen emite al cerrar cada
    # scope. Para no perder lo vivo, cada dueña de owner_stack se refleja en un
    # registro por hilo (alta al nacer, baja al morir) y scar_live_release()
    # suelta todo antes del salto.
    #
    # Cuándo:
    #   - después de cada sentencia y al empezar cada bloque se reconcilia con
    #     owner_stack (_vivos_sync);
    #   - un movimiento (spawn, send, push, una fn que consume...) da de baja en
    #     el acto, antes de la llamada que se queda con el valor (si no, al
    #     cancelar se soltaría dos veces);
    #   - al cerrar un scope, baja de todo lo que se registró en él;
    #   - un return trunca el registro a lo que había al entrar a la función.
    # Alta y baja son idempotentes, así que dos caminos (if/else) nunca
    # duplican una entrada.

    def _new_tmp(self) -> str:
        self.tmp_counter += 1
        return f"__scar_tmp{self.tmp_counter}"

    def _flush_pending_expr_temps(self, out, pad):
        """Libera cada temporal de pending_expr_temps y vacía la lista.

        Se llama solo cuando el código que usa esos temporales ya se emitió
        (asignado, impreso, devuelto): antes sería un use-after-free. Por eso
        solo desde las sentencias que se evalúan una vez (let, asignación,
        return, expresión suelta), nunca desde la condición de un if/while/for:
        C la vuelve a evaluar en cada vuelta."""
        self._live_temps(out, pad)
        self._emit_pending_temp_frees(self.pending_expr_temps, out, pad)
        self.pending_expr_temps = []

    def _emit_pending_temp_frees(self, temps, out, pad):
        """Libera cada temporal de `temps` (el formato de pending_expr_temps) sin
        tocar la lista: al terminar la sentencia, y en la salida anticipada de un
        `?`."""
        for tmp in temps:
            if tmp.startswith("optfree:"):
                # una copia Option<Struct> de get()/pop()/recv() pasada directo como
                # argumento (ver _capture_fresh_option_arg)
                _, struct_name, name = tmp.split(":", 2)
                out.append(f"{pad}if ({name}.tag == {TAG_SOME_OK}) {struct_name}_free({self._payload_c(name)});")
                continue
            if tmp.startswith("structfree:"):
                # un struct fresco usado sin dueña (ver _capture_fresh_struct_temp)
                _, free_fn, name = tmp.split(":", 2)
                if self._has_drop(TypeAnn(free_fn[:-len("_free")])):
                    out.append(f"{pad}{free_fn}({name});")
                continue
            if tmp.startswith("dropfree:"):
                # un Vec/Map fresco usado sin dueña (ver _gen_method_call)
                _, drop, name = tmp.split(":", 2)
                out.append(f"{pad}{drop}(&{name});")
                continue
            out.append(f"{pad}scar_free((char*){tmp});")

    def _struct_free_fn(self, ty):
        """Nombre de la función que libera un struct de usuario de tipo `ty`, o
        None."""
        if ty is None:
            return None
        if self._is_compound(ty.name):
            return f"{ty.name}_free"
        if ty.name in self.generic_structs:
            return f"{self._ensure_generic_struct_instance(ty.name, ty.args)}_free"
        return None

    def _transferable_value(self, expr, env, origin_target=None) -> bool:
        """True si quien recibe `expr` en una asignación se puede quedar con él sin
        copiarlo: un valor fresco, una variable dueña (o la raíz dueña de su
        alias), o un campo de una dueña (se saca y queda vacío). Un Some/Ok con
        un str adentro, solo si ese str es fresco: con una variable, el str
        seguía siendo de ella y se liberaba al cerrar su bloque."""
        if origin_target == "anidado":
            # el destino es dueño de todo lo de adentro (_es_anidado): se queda con
            # otra dueña, con un campo que se saca de una dueña o con un valor propio;
            # lo demás se copia
            if isinstance(expr, Ident):
                return self._is_owner(expr.name)
            if not isinstance(expr, FieldAccess):
                try:
                    ty = self.infer(expr, env)
                except CodegenError:
                    return False
                return self._owned_compound_value(expr, ty, env)
        if self._let_creates_fresh_owner(expr, mark_generic_new(expr), env):
            return True
        if isinstance(expr, Ident):
            return self._is_owner(expr.name) or self._is_owner(self._resolve_alias_root(expr.name))
        if isinstance(expr, FieldAccess):
            if isinstance(expr.obj, Ident) and self._root_with_owned_fields(expr.obj.name):
                # `actual = x.sig` con x la ligada de un while-let sobre un Option
                # propio (o el contenido de un Option<Struct> dueño): el campo se
                # saca y queda vacío (_try_neutralize_extracted_field, la misma
                # regla), así que se mueve sin copiar. Copiarlo además costaba
                # recorrer el resto: recorrer una lista era n² (2.7).
                return True
            root = expr
            while isinstance(root, FieldAccess):
                root = root.obj
            return isinstance(root, Ident) and self._is_owner(root.name)
        return False

    def _struct_moved_into(self, arg_expr, ty, code, env, out, pad) -> str:
        """El C de un struct que pasa a ser de otro (lo mueve
        scar_chan_send_<T>, que además suelta su bloque). Si quien llama es su
        dueño (un valor fresco, una variable dueña, un parámetro consumido), se
        entrega tal cual; un campo de un struct vivo sale y queda NULL; lo demás
        (un alias, el contenido de un Option ajeno) va como copia completa
        (_clone), para no quitárselo a su dueño."""
        if self._let_creates_fresh_owner(arg_expr, mark_generic_new(arg_expr), env):
            return code
        if isinstance(arg_expr, Ident):
            root = self._resolve_alias_root(arg_expr.name)
            if self._is_owner(arg_expr.name) or self._is_owner(root):
                self._note_owner_transfer(arg_expr, ty)
                return code
        if (isinstance(arg_expr, FieldAccess) and isinstance(arg_expr.obj, Ident)
                and self._root_with_owned_fields(arg_expr.obj.name)):
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(ty)} {tmp} = {code};")
            self._try_neutralize_extracted_field(arg_expr, ty, env, out, pad)
            return tmp
        return f"{ty.name}_clone({code})"

    # ---- propiedad: qué tipos tienen dueño, y el registro de dueñas ----
    def _is_ownable_type(self, ty: TypeAnn) -> bool:
        """True si un valor de este tipo puede tener un dueño que lo libera: un
        struct de usuario (también genérico), Vec, Map, str, Result (su .err es
        siempre un str propio), Option<struct | str | Vec | Map> y los
        Option/Result anidados (_es_anidado).

        Es una propiedad del tipo: si una variable puntual es dueña lo decide
        quien la marca (_let_creates_fresh_owner, LetStmt, gen_fn...). No tienen
        dueño los números, un Option de números (struct por valor sin nada en el
        heap), Pipe, Chan (una referencia compartida, con su contador) ni Task
        (su vida la lleva el runtime de tareas)."""
        return (
            self._is_compound(ty.name)
            # struct genérico: `ty.name` puede ser el nombre crudo ('Caja')
            or ty.name in self.generic_structs
            or ty.name in (VEC_MARK, MAP_MARK, "str", "Result")
            or self._is_nested(ty)
            or (
                ty.name == "Option"
                and ty.args
                and (self._is_compound(ty.args[0].name)
                     or ty.args[0].name in ("str", VEC_MARK, MAP_MARK))
            )
        )

    def _is_nested(self, ty) -> bool:
        """Un Option/Result de otro Option/Result/Chan con algo propio adentro
        (Option<Result<str>>, Option<Option<str>>, Option<Chan<T>>...). Una
        variable o un campo de estos tipos es dueña de todo lo de adentro: al
        construirla se toma lo propio y se copia lo prestado, y se libera entera
        con el origen "anidado"."""
        return (ty is not None and ty.name in ("Option", "Result") and bool(ty.args)
                and ty.args[0].name in ("Option", "Result", CHAN_MARK)
                and self._needs_clone(ty))

    def _str_owned_flag_name(self, param_name: str) -> str:
        """Nombre del bool oculto que acompaña a cada parámetro str de una task:
        dice si en este spawn puntual la hija recibió el str como dueña (ver
        _gen_spawn). Se decide en runtime, porque depende de quién lanzó la
        task."""
        return f"__scar_owned_{param_name}"

    def _push_owner_scope(self):
        self.owner_stack.append({})

    def _pop_owner_scope(self):
        """Saca y devuelve el frame más interno: {nombre: origen} de las dueñas
        que siguen siéndolo al cerrar ese scope (las que _emit_owner_frees
        libera)."""
        frame = self.owner_stack.pop()
        if self._enum_views:
            self._close_enum_views(len(self.owner_stack))
        # los alias de liberación de un shadowing entre bloques valen solo
        # mientras el bloque que sombrea siga abierto
        if self._shadow_free_alias:
            depth = len(self.owner_stack)
            self._shadow_free_alias = {k: v for k, v in self._shadow_free_alias.items()
                                       if v[1] < depth}
        return frame

    def _live_temps(self, out, pad):
        """Los temporales de una sentencia (str frescos, copias de get()) también
        se registran: alta justo después de declararlos, baja justo antes de su
        free."""
        if not self._live_active() or not self.pending_expr_temps:
            return
        add_lines, drops = [], []
        for tmp in self.pending_expr_temps:
            if tmp.startswith("optfree:"):
                _, struct_name, name = tmp.split(":", 2)
                drop = self._live_drop_temp_opt(struct_name)
            elif tmp.startswith("structfree:"):
                _, free_fn, name = tmp.split(":", 2)
                drop = self._live_drop_temp_struct(free_fn)
            elif tmp.startswith("dropfree:"):
                _, drop, name = tmp.split(":", 2)
            else:
                name = tmp
                drop = self._live_drop_fn(T_STR, "plain")
            if drop is None or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                continue
            decl = re.compile(r"^\s*[A-Za-z_][\w\s\*]*\b" + re.escape(name) + r"\s*=")
            idx = next((i for i in range(len(out) - 1, -1, -1) if decl.match(out[i])), None)
            if idx is None:
                continue  # declarado en otra lista (condición de loop): no se registra
            add_lines.append((idx, f"{pad}scar_live_push(&{name}, {drop}, NULL);"))
            drops.append(f"{pad}scar_live_drop(&{name}, __scar_vbase);")
        # cada alta va justo después de su declaración: entre un temporal y el
        # siguiente hay una llamada, y si la task se cancela ahí el primero tiene
        # que estar registrado
        for idx, add_line in sorted(add_lines, key=lambda t: t[0], reverse=True):
            out.insert(idx + 1, add_line)
        if add_lines:
            out.extend(reversed(drops))

    def _live_drop_temp_struct(self, free_fn):
        """Drop de un temporal struct (_capture_fresh_struct_temp): `Nombre*`,
        liberado con Nombre_free."""
        key = ("tmp_struct", free_fn)
        if key in self._live_drop_cache:
            return self._live_drop_cache[key]
        cname = free_fn[:-len("_free")]
        if not self._has_drop(TypeAnn(cname)):
            return None  # nada que soltar (_has_drop): no se registra
        ct = self._compound_c_type(free_fn[:-len("_free")])
        fname = f"scar_drop_{len(self._live_drop_defs)}"
        self._live_drop_defs.append(
            f"static void {fname}(void *__scar_slot) {{\n"
            f"    {free_fn}(*({ct}*)__scar_slot);\n"
            f"}}"
        )
        self._live_drop_fwd.append(f"static void {fname}(void *__scar_slot);")
        self._live_drop_cache[key] = fname
        return fname

    def _live_drop_temp_opt(self, struct_name):
        key = ("tmp_opt", struct_name)
        if key in self._live_drop_cache:
            return self._live_drop_cache[key]
        fname = f"scar_drop_{len(self._live_drop_defs)}"
        self._live_drop_defs.append(
            f"static void {fname}(void *__scar_slot) {{\n"
            f"    Option_{struct_name} __scar_dv = *(Option_{struct_name}*)__scar_slot;\n"
            f"    if (__scar_dv.tag == {TAG_SOME_OK}) {struct_name}_free({self._payload_c('__scar_dv')});\n"
            f"}}"
        )
        self._live_drop_fwd.append(f"static void {fname}(void *__scar_slot);")
        self._live_drop_cache[key] = fname
        return fname

    def _live_active(self):
        return self._live_fn_on

    def _live_c_name(self, name):
        c = name
        return c if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c) else None

    def _live_drop_fn(self, ty, origin):
        """Función de C `void drop(void* slot)` que suelta el valor de una
        variable de tipo `ty` con ese origen, con la misma lógica que
        _emit_owner_frees. None si no hay nada que soltar."""
        if self._is_compound(ty.name) and not self._has_drop(ty):
            return None  # nada que soltar (_has_drop): no se registra
        if origin.startswith("cond:"):
            # el origen de antes del break (ver _cond_base)
            base = getattr(self, "_cond_base", {}).get(origin[len("cond:"):], "plain")
        else:
            base = origin
        key = (repr(ty), base)
        cache = self._live_drop_cache
        if key in cache:
            return cache[key]
        lines = []
        saved = self._shadow_free_alias
        self._shadow_free_alias = {}
        prev_on = self._live_fn_on
        self._live_fn_on = False
        try:
            self._emit_owner_frees({"__scar_dv": base}, {"__scar_dv": ty}, lines, "    ")
        finally:
            self._shadow_free_alias = saved
            self._live_fn_on = prev_on
        if not lines:
            cache[key] = None
            return None
        fname = f"scar_drop_{len(self._live_drop_defs)}"
        ct = self.c_type(ty)
        self._live_drop_defs.append(
            f"static void {fname}(void *__scar_slot) {{\n"
            f"    {ct} __scar_dv = *({ct}*)__scar_slot;\n"
            + "\n".join(lines) + "\n}"
        )
        self._live_drop_fwd.append(f"static void {fname}(void *__scar_slot);")
        cache[key] = fname
        return fname

    def _live_sync(self, env, out, pad):
        if not self._live_active():
            return
        live = {}
        for frame in self.owner_stack:
            for name, origin in frame.items():
                live[(id(frame), name)] = (origin, frame)
        pub = self._live_pub
        for key in list(pub):
            if key not in live and key[0] in self._live_open_frames():
                c = self._live_c_name(key[1])
                if c is not None:
                    out.append(f"{pad}scar_live_drop(&{c}, __scar_vbase);")
                del pub[key]
        for key, (origin, frame) in live.items():
            if pub.get(key) == origin:
                continue
            name = key[1]
            if name in self._live_exclude:
                continue
            ty = env.get(name)
            c = self._live_c_name(name)
            if ty is None or c is None:
                continue
            drop = self._live_drop_fn(ty, origin)
            if drop is None:
                continue
            flag = f"&{origin[len('cond:'):]}" if origin.startswith("cond:") else "NULL"
            hist = self._live_hist.setdefault(id(frame), [])
            if name not in hist and frame is self.owner_stack[-1]:
                # primera vez en este scope (el más interno): en runtime no puede estar
                # registrada (cada cierre de scope la da de baja)
                out.append(f"{pad}scar_live_push(&{c}, {drop}, {flag});")
            else:
                out.append(f"{pad}scar_live_add(&{c}, {drop}, {flag}, __scar_vbase);")
            pub[key] = origin
            if name not in hist:
                hist.append(name)

    def _live_open_frames(self):
        return {id(f) for f in self.owner_stack}

    def _live_immediate_drop(self, frame, name):
        if not self._live_active() or self._live_out is None:
            return
        key = (id(frame), name)
        if key not in self._live_pub:
            return
        out, pad = self._live_out
        c = self._live_c_name(name)
        if c is not None:
            out.append(f"{pad}scar_live_drop(&{c}, __scar_vbase);")
        del self._live_pub[key]

    def _live_close(self, frame, out, pad):
        """Al cerrar el scope de `frame` (ya sacado de owner_stack): baja de todo
        lo que alguna vez se registró en él, siga o no siendo dueña."""
        if not self._live_active():
            return
        fid = id(frame)
        for name in reversed(self._live_hist.pop(fid, [])):
            c = self._live_c_name(name)
            if c is not None:
                out.append(f"{pad}scar_live_drop(&{c}, __scar_vbase);")
        for key in [k for k in self._live_pub if k[0] == fid]:
            del self._live_pub[key]

    def _mark_owner(self, name: str, origin: str):
        """Registra `name` como dueña de su valor en el scope más interno, con su
        origen, que dice cómo liberarlo:
          "plain": propio, se libera con su free de siempre ({T}_free sabe si el
                    bloque es de la arena o de malloc);
          "cond:<flag>": dueña solo si el flag de C es true (un parámetro
                    consumido, un str recibido por una task, una dueña
                    condicional);
          "chan": un Chan: se resta su referencia;
          "anidado": un Option/Result anidado, se libera entero.

        También anota en _decl_frame el frame donde nació: una reasignación
        tiene que escribir ahí, no en el frame más interno del momento (ver
        _decl_frame_of)."""
        if self.owner_stack:
            self.owner_stack[-1][name] = origin
            self._decl_frame[name] = len(self.owner_stack) - 1

    def _mark_owner_in_its_frame(self, name: str, origin: str):
        """Como _mark_owner, pero en el frame donde `name` se declaró (una
        reasignación dentro de un if o un loop no la ata a ese frame, que la
        soltaría al cerrarlo). Un parámetro no tiene frame anotado: es el de la
        raíz de la fn."""
        frame = self._decl_frame_of(name)
        if frame is None:
            frame = 0
        if self.owner_stack:
            self.owner_stack[frame][name] = origin
            self._decl_frame[name] = frame

    def _decl_frame_of(self, name: str):
        """El índice en owner_stack del frame donde `name` se declaró por última
        vez (no cambia aunque pierda y recupere la propiedad), o None. Un alias
        de struct no pasa por _mark_owner: se sigue hasta su raíz, que sí tiene
        frame (si no, una reasignación del alias dentro de un if en un loop
        escribía en el frame del if y se liberaba en cada vuelta)."""
        frame = self._decl_frame.get(name)
        if frame is not None:
            return frame
        root = self._resolve_alias_root(name)
        if root != name:
            return self._decl_frame.get(root)
        return None

    def _unmark_owner(self, name: str, emit: bool = True):
        """Quita a `name` de dueña, buscando el scope de adentro hacia afuera
        (como mark_moved del checker). Se usa cuando la propiedad se transfiere
        (_note_owner_transfer)."""
        for scope in reversed(self.owner_stack):
            if name in scope:
                del scope[name]
                # una variable que dejó de ser dueña (se movió) vuelve a serlo de lo que
                # se le asigne después
                self._unmarked.add(name)
                if emit:
                    self._live_immediate_drop(scope, name)
                return

    def _is_owner(self, name: str) -> bool:
        """True si `name` es dueña en algún frame de owner_stack, sin sacarla.
        Una asignación consulta con esto y nunca llama a _mark_owner: marcarla
        en el frame de un while (donde se reasigna) haría que se libere al
        cerrar cada vuelta."""
        for scope in reversed(self.owner_stack):
            if name in scope:
                return True
        return False

    def _owner_origin(self, name: str):
        """El origen guardado para `name` (ver _mark_owner), o None si no es
        dueña. Una asignación lo usa para saber cómo liberar el valor viejo."""
        for scope in reversed(self.owner_stack):
            if name in scope:
                return scope[name]
        return None

    def _struct_clone_def(self, name, fields):
        """Copia profunda de un struct con dueño propio de todo: bloque nuevo, str
        copiados, structs anidados clonados y Vec/Map clonados (_clone_fn). Es
        para los que copian (Vec.get(), Map.get()): original y copia se liberan
        cada uno por su lado. {T}_deepcopy queda para los que mueven."""
        lines = []
        for fname, fty in fields.items():
            src, copy = self._field_c(name, "src", fname), self._field_at_c("copy", fname)
            if self._is_compound(fty.name):
                lines.append("    " + self._if_present_c(
                    fty.name, src, f"{copy} = {fty.name}_clone({src});"))
            elif fty.name == "str":
                self.needs_str_concat = True
                lines.append(f'    {copy} = scar_str_concat({src}, "");')
            elif fty.name in (VEC_MARK, MAP_MARK):
                lines.append(f"    {copy} = {self._clone_fn(fty)}({src});")
            elif self._owned_compound_field(fty):
                # Option/Result/Chan
                lines.append(f"    {copy} = {self._clone_value_expr(fty, src)};")
        return self._clone_def_c(name, "".join(l + "\n" for l in lines))

    def _clone_value_expr(self, ty, src):
        """C que copia con dueño propio un valor `src` de tipo `ty` (un elemento de
        Vec, una clave o un valor de Map)."""
        if ty.name == "str":
            self.needs_str_concat = True
            return f'scar_str_concat({src}, "")'
        if self._is_compound(ty.name):
            return f"{ty.name}_clone({src})"
        if ty.name in (VEC_MARK, MAP_MARK) or self._is_option_struct(ty):
            return f"{self._clone_fn(ty)}({src})"
        if ty.name in ("Option", "Result", CHAN_MARK) and self._needs_clone(ty):
            return f"{self._clone_fn(ty)}({src})"
        if ty.name in RC_MARKS:
            # un Shared/GpuVec se comparte: copiarla es contar una referencia más
            return f"{RC_C[ty.name][1]}_incref({src})"
        return src

    def _needs_clone(self, ty) -> bool:
        """True si una copia de un valor de `ty` tiene algo que duplicar (o, para
        un Chan, una referencia que contar)."""
        if ty.name == "str" or self._is_compound(ty.name) or ty.name in (VEC_MARK, MAP_MARK, CHAN_MARK,
                                                                           *RC_MARKS):
            return True
        if ty.name == "Result":
            return True  # el mensaje de Err es siempre un str propio
        if ty.name == "Option":
            return bool(ty.args) and self._needs_clone(ty.args[0])
        return False

    def _free_value_lines(self, ty, lvalue, pad="    "):
        """Las líneas que liberan un valor `lvalue` de tipo `ty`: las mismas que
        _emit_owner_frees emite para una dueña "plain" de ese tipo (con una
        variable de mentira que después se reemplaza por el lugar real)."""
        lines = []
        saved = self._shadow_free_alias
        self._shadow_free_alias = {}
        prev_on = self._live_fn_on
        self._live_fn_on = False
        try:
            self._emit_owner_frees({"__scar_fv": "plain"}, {"__scar_fv": ty}, lines, pad)
        finally:
            self._shadow_free_alias = saved
            self._live_fn_on = prev_on
        return [l.replace("__scar_fv", f"({lvalue})") for l in lines]

    def _free_owner_lines(self, ty, lv, pad="    "):
        """Las líneas que liberan un valor `lv` de tipo `ty` que es propio de
        quien lo guarda (un campo, el contenido de un Option/Result propio): se
        suelta el miembro en uso, recursivamente. A diferencia de una variable
        Result<str> (que puede traer el valor prestado), acá todo es propio."""
        if ty.name in ("Option", "Result"):
            # a prelude enum: its {T}_free (gen_enum) frees the variant in use;
            # if no variant has anything to free, there is no call
            cname = self.c_type(ty)
            return [f"{pad}{cname}_free({lv});"] if self._enum_drops(cname) else []
        if ty.name == CHAN_MARK:
            ci = ty.args[0] if ty.args else T_I32
            return [f"{pad}scar_chan_decref_{self._mangled_name(ci)}({lv});"]
        if ty.name in RC_MARKS:
            return [f"{pad}{RC_C[ty.name][1]}_decref({lv});"]
        if ty.name == "str":
            return [f"{pad}scar_free((char*)({lv}));"]
        free_fn = self._struct_free_fn(ty)
        if free_fn is not None:
            return [f"{pad}{free_fn}({lv});"]
        if ty.name in (VEC_MARK, MAP_MARK):
            return self._free_value_lines(ty, lv, pad)
        return []

    def _owned_compound_field(self, ty) -> bool:
        """Un campo Option/Result/Chan cuyo valor el struct posee: lo libera su
        {T}_free, lo copia su {T}_clone y, al construir o asignar, se toma lo
        propio y se copia lo prestado."""
        if ty.name in RC_MARKS:
            return True   # su referencia contada, como un campo Chan
        if ty.name not in ("Option", "Result", CHAN_MARK) or not self._needs_clone(ty):
            return False
        # también un Option/Result anidado: se saca del campo y se
        # libera con la misma regla
        return bool(self._free_owner_lines(ty, "x"))

    def _clone_fn(self, ty):
        """Name of `T scar_clone_N(T)` for a Vec/Map/Chan, generated once per
        type; for an Option/Result, its `{T}_clone` (the one of any enum)."""
        c_t = self.c_type(ty)
        if ty.name in ("Option", "Result"):
            # a prelude enum: its {T}_clone, the one of any enum (gen_enum)
            return f"{c_t}_clone"
        fname = self._clone_names.get(c_t)
        if fname is not None:
            return fname
        fname = f"scar_clone_{len(self._clone_names)}"
        self._clone_names[c_t] = fname
        self.clone_protos.append(f"static {c_t} {fname}({c_t} src);")
        if ty.name == VEC_MARK:
            inner = ty.args[0] if ty.args else T_I32
            elem_c = self.c_type(inner) if not self._is_compound(inner.name) else inner.name
            body = [
                f"    {c_t} out;",
                "    out.len = src.len;",
                "    out.cap = 0;",
                "    out.data = NULL;",
                "    if (src.len) {",
                "        size_t usable;",
                f"        out.data = scar_vbuf_get(sizeof({elem_c}) * (size_t)src.len, &usable);",
                f"        out.cap = (int32_t)(usable / sizeof({elem_c}));",
                "    }",
                "    for (int32_t i = 0; i < src.len; i++) {",
            ]
            if self._is_compound(inner.name):
                body += self._clone_into_slot_lines(inner.name, "out.data[i]", "src.data[i]",
                                                    "        ")
            elif inner.name == CHAN_MARK:
                ci = inner.args[0] if inner.args else T_I32
                body += [f"        out.data[i] = src.data[i];", f"        scar_chan_incref_{self._mangled_name(ci)}(src.data[i]);"]
            else:
                body.append(f"        out.data[i] = {self._clone_value_expr(inner, 'src.data[i]')};")
            body += ["    }", "    return out;"]
        elif ty.name == CHAN_MARK:
            # un Chan es una referencia compartida: copiarlo es contar una más
            ci = ty.args[0] if ty.args else T_I32
            body = [f"    scar_chan_incref_{self._mangled_name(ci)}(src);", "    return src;"]
        else:
            key_ty = ty.args[0] if ty.args else T_STR
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            suffix = f"{key_ty.name}_{self._mangled_name(val_ty)}"
            if val_ty.name == CHAN_MARK:
                ci = val_ty.args[0] if val_ty.args else T_I32
                val_line = [f"        scar_chan_incref_{self._mangled_name(ci)}(src->entries[i].value);",
                            "        __typeof__(src->entries[i].value) __v = src->entries[i].value;"]
            else:
                val_line = [f"        __typeof__(src->entries[i].value) __v = "
                            f"{self._clone_value_expr(val_ty, 'src->entries[i].value')};"]
            body = [
                f"    {c_t} out = scar_map_new_{suffix}();",
                "    for (int32_t i = 0; i < src->cap; i++) {",
                "        if (src->entries[i].state != 1) continue;",
                f"        __typeof__(src->entries[i].key) __k = {self._clone_value_expr(key_ty, 'src->entries[i].key')};",
            ] + val_line + [
                f"        scar_map_set_{suffix}(out, __k, __v);",
                "    }",
                "    return out;",
            ]
        self.clone_defs.append(f"static {c_t} {fname}({c_t} src) {{\n" + "\n".join(body) + "\n}")
        return fname

    def _retval_free_fn(self, ret):
        """Nombre de un liberador `void f(void*)` para la caja del valor que
        devuelve una task sin join, de tipo Vec/Map/str: saca el T de adentro,
        lo libera como una dueña "plain" de ese tipo y después libera la caja."""
        c_t = self.c_type(ret)
        fname = self._retval_free_names.get(c_t)
        if fname is not None:
            return fname
        fname = f"scar_retval_free_{len(self._retval_free_names)}"
        self._retval_free_names[c_t] = fname
        body = []
        self._emit_owner_frees({"__scar_rv": "plain"}, {"__scar_rv": ret}, body, "    ")
        self.retval_free_defs.append(
            f"static void {fname}(void *box) {{\n"
            f"    {c_t} __scar_rv = *({c_t}*)box;\n"
            + "\n".join(body) + ("\n" if body else "")
            + f"    free(box);\n"
            f"}}"
        )
        return fname

    def _try_neutralize_extracted_field(self, expr, ty: TypeAnn, env, out, pad) -> bool:
        """`a = b.campo` con b una dueña viva y el campo un Vec, Map, struct u
        Option/Result con dueño: el campo se deja vacío ({0} para Vec/Map/
        Option/Result, NULL para un struct: {T}_free(NULL) no hace nada) en vez
        de desmarcar a b entera, así b se libera entera al cerrar su scope y el
        valor queda en `a`. Un str no pasa por acá. Devuelve True si
        lo vació (quien llama no debe llamar a _note_owner_transfer), False si
        no aplica."""
        if id(expr) in self._neutralized_early:
            # ya se vació antes de soltar el valor viejo (_emit_enum_takes_now)
            self._neutralized_early.discard(id(expr))
            return True
        compound = ty.name in ("Option", "Result") and self._owned_compound_field(ty)
        if ty.name not in (VEC_MARK, MAP_MARK) and not self._is_compound(ty.name) and not compound:
            return False
        # a cualquier profundidad (`v.q.d`): lo que manda es que la raíz sea dueña viva
        root = self._owned_field_root(expr)
        if root is None:
            # no es un campo de una dueña viva: no hay contenedor que preservar
            return False
        if compound:
            # un Option/Result que el struct posee: {0} es None / un Err sin mensaje
            empty = f"({self.c_type(ty)}){{0}}"
        elif self._is_compound(ty.name):
            empty = self._empty_compound_c(self._compound_name(ty))
        else:
            empty = f"({self.c_type(ty)}){{0}}"
        obj_code = self.gen_expr(expr.obj, env, out, pad)
        obj_name = self._compound_name(self.infer(expr.obj, env))
        out.append(f"{pad}{self._field_c(obj_name, obj_code, expr.field)} = {empty};")
        return True

    def _can_take_field(self, f_expr, f_ty, at_return=False) -> bool:
        if f_ty is None:
            return False
        if f_ty.name == "str":
            # Un str es un valor: `c.nombre` se puede volver a leer después, así
            # que se copia. Solo en un `return`, el último uso de todo lo local, se
            # saca, y solo si `c` no aparece en otra parte de lo devuelto (si no,
            # `return Par(c.nombre, f(c))` le pasaría a f el campo ya vacío).
            return (at_return and isinstance(f_expr, FieldAccess)
                    and isinstance(f_expr.obj, Ident)
                    and self._root_with_owned_fields(f_expr.obj.name)
                    and self._return_uses_once(f_expr.obj.name))
        compound = f_ty.name in ("Option", "Result") and self._owned_compound_field(f_ty)
        if f_ty.name not in (VEC_MARK, MAP_MARK) and not self._is_compound(f_ty.name) and not compound:
            return False
        return self._owned_field_root(f_expr) is not None

    def _owned_field_root(self, expr):
        """El nombre de la raíz si `expr` es un campo (a cualquier profundidad: `v.q`,
        `v.q.d`) de una dueña viva (_root_with_owned_fields); si no, None. Un campo así
        se puede sacar dejándolo vacío en su lugar. Antes solo valía a un nivel, y
        `v.q = Q { s: "x", d: v.q.d }` compartía `d` con el valor viejo."""
        if not isinstance(expr, FieldAccess):
            return None
        path = _field_path(expr)
        if path is None:
            return None
        if self._root_with_owned_fields(path[0]):
            return path[0]
        # Dentro del valor nuevo de `X.f = ...`: X.f se suelta y se pisa después,
        # así que lo que se saque de X.f (o de algo adentro) tiene que quedar
        # vacío ahí, aunque la raíz sea un parámetro prestado (`c.v = f(c.v)` en
        # una fn que recibe c). Si no, el free del viejo soltaba lo que el valor
        # nuevo ya se había llevado.
        if any(path[:len(t)] == t for t in self._field_reassign_targets):
            return path[0]
        return None

    def _root_with_owned_fields(self, name) -> bool:
        """True si los campos de `name` son de alguien vivo que los liberará: una
        dueña, o el contenido de un Option<Struct> dueño (el match sobre o, también
        un while let, _opt_payload_of: s apunta al struct de adentro de o).
        Sacar un campo de esos lo deja vacío en su lugar; compartirlo lo liberaba
        dos veces (bug 3 de ajedrez-scar: `match v.get(i) { Some(s) =>
        f(P { e: s.e }) }`)."""
        return self._is_owner(name) or name in self._opt_payload_of

    @staticmethod
    def _is_place_expr(e) -> bool:
        """El campo (o el campo de un campo) de una variable. Su valor lo puede
        cambiar una fn del usuario que recibe esa variable: si lo que se evalúa
        después llama a una, el lugar se lee antes (_fijar_lugar)."""
        if not isinstance(e, FieldAccess):
            return False
        while isinstance(e, FieldAccess):
            e = e.obj
        return isinstance(e, Ident)

    def _reaches_place(self, expr, place, env=None) -> bool:
        """True si evaluar `expr` puede cambiar lo que vale `lugar`, o soltarlo.

        Cambiarlo: solo una fn/task del usuario (también a través de un valor
        fn) que recibe un prefijo propio del camino (`s` o `s.red` para
        `s.red.actual`) y puede reasignar lo que falta (places.py). No hay
        variables globales. Con solo la raíz no alcanzaba: `agregar(s.ev,
        analizar(s.red.actual))` copiaba `s.ev` y agregar modificaba la copia.

        Soltarlo: una llamada que se lleva la raíz o un camino hasta el lugar
        (`tomar(c)` para `c.nombre`, con una fn que se queda con `c`; ver
        _se_lleva_lugar). La fn es su dueña y lo suelta antes de que se lea el
        lugar si el lugar se lee después (08-12-2026)."""
        if self._takes_place(expr, place, env):
            return True
        root = place
        while isinstance(root, FieldAccess):
            root = root.obj
        if not isinstance(root, Ident):
            return False
        r = self._resolve_alias_root(root.name)
        if self._reassignments is None:
            known = set(BUILTIN_SIGS) | set(self.extern_sigs)
            self._reassignments = (places.reassignments(self.program.items, known), known)
        effect, known = self._reassignments
        return places.can_replace(
            effect, known, expr, place,
            lambda n: n == root.name or self._resolve_alias_root(n) == r) is not None

    def _takes_place(self, expr, place, env=None) -> bool:
        """True si evaluar `expr` mueve el lugar, su raíz o un camino entre los
        dos (`c`, `c.a` para `c.a.b`) a una fn o task que pasa a ser su dueña
        (_arg_se_mueve, la misma regla que usa la llamada para moverlo). En el
        intérprete el lugar se lee antes, de izquierda a derecha; en C, si la
        llamada va primero, la fn ya lo soltó: `print(c.nombre, tomar(c))`,
        `largo(d.nombre, tomar(d))` (uso después de soltar)."""
        cl = places.path_of(place)
        if cl is None:
            return False
        root, fields = cl
        r = self._resolve_alias_root(root)
        env = env if env is not None else {}

        def is_on_path(arg):
            ca = places.path_of(arg)
            if ca is None:
                return False
            if ca[0] != root and self._resolve_alias_root(ca[0]) != r:
                return False
            return fields[:len(ca[1])] == ca[1]

        for n in places._walk(expr):
            if isinstance(n, SpawnExpr):
                # una task se lleva todo lo que recibe
                c = n.call
                if isinstance(c, Call) and any(is_on_path(a) for a in c.args):
                    return True
                continue
            if not isinstance(n, Call) or not isinstance(n.callee, Ident):
                continue
            name = n.callee.name
            sig = self.fn_sigs.get(name) or self.task_sigs.get(name)
            if sig is None:
                continue
            for j, (a, p_ty) in enumerate(zip(n.args, sig[0])):
                if not (is_on_path(a) and self._arg_moves(n, name, j, p_ty, env)):
                    continue
                # Un Vec/Map se saca de su lugar aunque sea un campo (_move_arg_out);
                # un struct o un Option<Struct> solo se transfiere si es la variable
                # entera: un campo pasa como copia y el original sigue en su sitio.
                if isinstance(a, Ident) or self._is_moved_container_type(p_ty):
                    return True
        return False

    def _arg_moves(self, call, name, j, p_ty, env) -> bool:
        """True si el argumento j de la llamada a la fn del usuario `name` pasa
        a ser de la fn (que lo suelta al terminar o lo guarda): un Vec/Map (o
        un Option de uno) que no recibe prestado, un Option<Struct> o un struct
        que la fn consume (_resolve_consumed_params). Una sola regla para
        _call_fn_usuario, que mueve el argumento, y para _se_lleva_lugar, que
        decide si lo que se lee antes de la llamada se tiene que leer ya."""
        if p_ty is None or self._arg_is_borrowed(call, name, j, p_ty, env):
            return False
        if self._is_moved_container_type(p_ty):
            return True
        if self._is_consumable_wrapper(p_ty) and j in self.consumed_params.get(name, ()):
            return True
        return j in self.consumed_params.get(name, ()) and self._is_compound(p_ty.name)

    def _pin_place(self, expr, code, env, out, pad, ty=None):
        """Lee ya el lugar `expr`, antes de lo que se evalúa después: el
        intérprete lee cada operando, argumento o campo de izquierda a derecha,
        en su momento. Un número va a un temporal; algo con dueño (str, struct,
        Vec...) se copia entero y la copia se suelta al terminar la sentencia
        (guardar solo el puntero no alcanza: la fn libera el valor viejo al
        reasignar el campo). Si quien llama ya transformó el código (una copia,
        un temporal), se guarda tal cual."""
        if ty is None:
            try:
                ty = self.infer(expr, env)
            except CodegenError:
                return code
        if ty is None or ty.name == "void":
            return code
        raw = self.gen_expr(expr, env, [], pad)
        tmp = self._new_tmp()
        if code == raw and self._needs_clone(ty):
            out.append(f"{pad}{self.c_type(ty)} {tmp} = {self._clone_value_expr(ty, code)};")
            if ty.name == "str":
                self.pending_expr_temps.append(tmp)
            else:
                drop = self._live_drop_fn(ty, "plain")
                if drop is not None:
                    self.pending_expr_temps.append(f"dropfree:{drop}:{tmp}")
        else:
            out.append(f"{pad}{self.c_type(ty)} {tmp} = {code};")
        return tmp

    def _sequence(self, exprs, codes, env, out, pad, tys=None, bufs=None, fixed=()):
        """Evalúa los argumentos de izquierda a derecha, como el intérprete (C no
        fija el orden: gcc los evalúa de derecha a izquierda en x86-64). En
        orden, las sentencias previas de cada argumento y, si después viene algo
        que se evalúa, su valor a un temporal. Devuelve los códigos nuevos. Las
        sentencias de un argumento no pueden correr antes que las de uno
        anterior (`Dato { a: traza(4), b: s[9] }`)."""
        if bufs is None:
            bufs = [[] for _ in exprs]
        n = len(exprs)
        codes = list(codes)

        def simple(i):
            return self._expr_simple(exprs[i]) or self._RE_C_IDENT.fullmatch(codes[i])

        for i in range(n):
            out.extend(bufs[i])
            if i in fixed:
                continue
            if (self._is_place_expr(exprs[i]) and not self._RE_C_IDENT.fullmatch(codes[i])
                    and any(self._reaches_place(exprs[j], exprs[i], env) for j in range(i + 1, n))):
                # un campo, antes de una llamada que lo puede reasignar
                ty = tys[i] if tys is not None and i < len(tys) and tys[i] is not None else None
                codes[i] = self._pin_place(exprs[i], codes[i], env, out, pad, ty)
                continue
            if simple(i):
                continue
            # también si más a la derecha se lee un campo que esta llamada puede
            # reasignar (`f(c.n + sube(c), c.n)`)
            if not any(bufs[j] or not simple(j)
                       or (self._is_place_expr(exprs[j]) and self._reaches_place(exprs[i], exprs[j], env))
                       for j in range(i + 1, n)):
                continue
            ty = tys[i] if tys is not None and i < len(tys) and tys[i] is not None else None
            if ty is None:
                try:
                    ty = self.infer(exprs[i], env)
                except CodegenError:
                    ty = None
            if ty is None or ty.name == "void":
                continue
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(ty)} {tmp} = {codes[i]};")
            codes[i] = tmp
        return codes

    def _restore_owners(self, names, owner_snapshot):
        """Vuelve a marcar como dueñas (con su origen de antes del if) las
        variables de `nombres` que consumió una rama que siempre retorna. En
        orden fijo: el orden decide el de los scar_live_add, y un set lo hacía
        depender de PYTHONHASHSEED."""
        for n in sorted(names):
            for frame, copy in zip(self.owner_stack, owner_snapshot):
                if n in copy:
                    frame[n] = copy[n]

    def _take_owned_field(self, f_expr, f_ty, code, env, out, pad, at_return=False):
        """`c.campo` (Vec/Map/struct) de una dueña viva, usado donde se mueve (un
        campo de un struct literal, `B { v: a.v }`, o un `return a.v`): se saca
        a un temporal y el campo queda vacío, así `c` se libera entera más tarde
        sin tocar lo que se llevó. Devuelve el temporal, o None si no aplica."""
        if not self._can_take_field(f_expr, f_ty, at_return):
            return None
        tmp = self._new_tmp()
        out.append(f"{pad}{self.c_type(f_ty)} {tmp} = {code};")
        if f_ty.name == "str":
            # el campo queda en NULL: el {T}_free de c lo salta (scar_free(NULL))
            obj_code = self.gen_expr(f_expr.obj, env, out, pad)
            obj_name = self._compound_name(self.infer(f_expr.obj, env))
            out.append(f"{pad}{self._field_c(obj_name, obj_code, f_expr.field)} = NULL;")
        else:
            self._try_neutralize_extracted_field(f_expr, f_ty, env, out, pad)
        return tmp

    def _borrowed_container(self, fn_name, j, ty) -> bool:
        """True si el parámetro j de la fn `fn_name` es un Vec/Map que la fn
        recibe prestado: quien llama lo sigue teniendo."""
        return (ty is not None and ty.name in (VEC_MARK, MAP_MARK)
                and j in self.borrowed_containers.get(fn_name, ()))

    def _borrowed_vec(self, fn_name, j, ty) -> bool:
        """El parámetro j de `fn_name` llega por puntero: es prestado y vive
        entero en su lugar (_lives_in_place). Un Vec prestado (`Vec_T*`: la fn
        puede agrandarlo y quien llama ve el cambio; un Map ya es un puntero), y
        un struct o enum por valor que la fn no se queda (consumed_params; una
        task recibe siempre movido)."""
        if ty is None:
            return False
        if ty.name == VEC_MARK:
            return self._borrowed_container(fn_name, j, ty)
        if self._is_moved_container_type(ty):
            # an Option<Vec>/Option<Map>: a fn always gets it moved (it owns it),
            # although it lives in its place (_lives_in_place)
            return False
        if not self._lent_compound(ty) or fn_name not in self.fn_sigs or fn_name in self.task_sigs:
            return False
        # la misma regla que el checker: prestado, salvo que la fn se lo quede (también un
        # Option/Result que devuelve lo que lleva); entonces lo recibe movido y es su dueña
        return j not in self.consumed_params.get(fn_name, ())

    def _param_c_type(self, fn_name, j, ty) -> str:
        c = self.c_type(ty)
        return c + "*" if self._borrowed_vec(fn_name, j, ty) else c

    def _is_current_borrowed_vec(self, name) -> bool:
        """`nombre` es un parámetro Vec prestado de la fn que se está generando
        (en C, un puntero: se lee como `(*nombre)`)."""
        if name in self._unptr:
            return False  # un `let` con su nombre lo tapa (_shadow_enum_view)
        return name in self._borrowed_vecs_of.get(self.cur_fn_name, ()) or name in self._bound_ptrs

    def _is_moved_container_type(self, ty) -> bool:
        """Vec, Map y Option de uno de ellos: los tipos que una fn o task recibe
        siempre como dueña."""
        if ty.name in (VEC_MARK, MAP_MARK):
            return True
        return (ty.name == "Option" and bool(ty.args)
                and ty.args[0].name in (VEC_MARK, MAP_MARK))

    def _moves_owned_field(self, arg_expr, ty) -> bool:
        # la misma regla que _try_neutralize_extracted_field, que es quien lo vacía
        return (ty is not None and ty.name in (VEC_MARK, MAP_MARK)
                and self._owned_field_root(arg_expr) is not None)

    def _capture_args_reading_moved_fields(self, args, tys, args_code, env, out, pad, borrowed=()):
        """_move_arg_out vacía el campo antes de la llamada: si otro argumento de
        la misma llamada lo lee (`f(c.data.len(), c.data)`), se evalúa antes en
        un temporal. Los argumentos de `prestados` (índices) no se mueven: un campo
        prestado (`f(c.data, c.data[0..2])`) queda en su lugar, y su código ya es
        una dirección que no se copia a un temporal."""
        paths = [_field_path(a) for k, (a, t) in enumerate(zip(args, tys))
                 if k not in borrowed and self._moves_owned_field(a, t)]
        if not paths:
            return
        for k, (a, t) in enumerate(zip(args, tys)):
            if k in borrowed or self._moves_owned_field(a, t):
                continue
            if any(_expr_mentions_path(a, pth) for pth in paths):
                try:
                    a_ty = self.infer(a, env)
                except CodegenError:
                    continue
                tmp = self._new_tmp()
                out.append(f"{pad}{self.c_type(a_ty)} {tmp} = {args_code[k]};")
                args_code[k] = tmp

    def _move_arg_out(self, arg_expr, ty, code, env, out, pad) -> str:
        """Mueve un Vec/Map/Option<Vec|Map> pasado a una fn o un spawn (que pasa
        a ser su dueño). Si es el campo de un struct vivo (`f(c.data)`), el
        valor se saca a un temporal y el campo queda vacío, así el struct se
        libera entero."""
        if self._moves_owned_field(arg_expr, ty):
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(ty)} {tmp} = {code};")
            self._try_neutralize_extracted_field(arg_expr, ty, env, out, pad)
            return tmp
        self._note_owner_transfer(arg_expr, ty)
        return code

    def _gen_field_assign_move(self, stmt, target_code, expr_code, env, out, pad) -> bool:
        """`obj.campo = valor` con un campo que el struct posee (Vec, Map, struct,
        str). El checker lo trata como un movimiento: el campo recibe un valor
        propio y la raíz de origen deja de ser dueña, como al construir el
        struct. Orden: (1) el valor nuevo a un temporal (puede leer el viejo:
        `c.nombre = c.nombre + "x"`), (2) liberar el viejo, (3) asignar, (4)
        transferir la propiedad.

        El viejo se suelta siempre. Lo que el valor nuevo se lleva de él
        (`c.data = f(c.data)`, `v.q = Q { d: v.q.d }`) ya quedó vacío en su lugar
        (_owned_field_root con _field_reassign_targets), así que soltarlo no
        toca lo que pasó al nuevo.

        Devuelve False si el campo no es de un tipo que el struct posea (quien
        llama emite el `=` de siempre)."""
        fty = self.infer(stmt.target, env)
        if fty is None:
            return False
        if self._owned_compound_field(fty):
            # Option/Result/Chan que el struct posee: lo propio se entrega, lo
            # prestado se copia (un Chan cuenta una referencia más). Mismo orden que
            # arriba.
            if self._owned_compound_value(stmt.expr, fty, env):
                val = expr_code
            else:
                val = self._clone_value_expr(fty, expr_code)
            tmp = self._new_tmp()
            out.append(f"{pad}{self.c_type(fty)} {tmp} = {val};")
            self._flush_pending_expr_temps(out, pad)
            out.extend(self._free_owner_lines(fty, target_code, pad))
            out.append(f"{pad}{target_code} = {tmp};")
            return True
        is_generic = fty.name in self.generic_structs
        if not (self._is_compound(fty.name) or is_generic
                or fty.name in (VEC_MARK, MAP_MARK, "str")):
            return False
        if fty.name == "str":
            # str: el campo queda con un str propio; una dueña local "plain" se
            # transfiere, lo fresco se entrega y todo lo demás (literal, prestado) se
            # copia
            simple_env = env
            if (self._is_fresh_str_concat_expr(stmt.expr, simple_env)
                    or self._is_fresh_str_call(stmt.expr)):
                val = expr_code
            elif (isinstance(stmt.expr, Ident) and self._is_owner(stmt.expr.name)
                    and self._owner_origin(stmt.expr.name) == "plain"):
                val = expr_code
                self._unmark_owner(stmt.expr.name)
            else:
                self.needs_str_concat = True
                val = f'scar_str_concat({expr_code}, "")'
            tmp = self._new_tmp()
            out.append(f"{pad}const char* {tmp} = {val};")
            self._flush_pending_expr_temps(out, pad)
            out.append(f"{pad}scar_free((char*){target_code});")
            out.append(f"{pad}{target_code} = {tmp};")
            return True
        # (1) el valor nuevo, a un temporal. Lo que pasa del viejo al nuevo ya quedó
        # vacío en el campo mientras se calculaba: un argumento que se entrega
        # (_move_arg_out), un campo de un struct literal (_take_owned_field).
        c_ty = self.c_type(fty)
        tmp = self._new_tmp()
        out.append(f"{pad}{c_ty} {tmp} = {expr_code};")
        self._flush_pending_expr_temps(out, pad)
        # (2) si el valor nuevo es un campo de una dueña (`v.q = v.q`, `a.q = b.q`), ese
        # campo se vacía antes de soltar el viejo: si es el mismo, soltarlo no suelta lo
        # que se guarda.
        neutralized = self._try_neutralize_extracted_field(stmt.expr, fty, env, out, pad)
        # (3) lo que queda del valor viejo se suelta siempre ({S}_free sabe si el bloque
        # es de malloc o de la arena; un campo vacío no suelta nada). Antes se saltaba si
        # la expresión nombraba a la raíz (`v.q = otra(v)`), y lo viejo se perdía.
        self._emit_field_value_free(fty, target_code, out, pad)
        # (4) el nuevo se guarda tal cual
        out.append(f"{pad}{target_code} = {tmp};")
        if not neutralized:
            self._note_owner_transfer(stmt.expr, fty)
        return True

    def _emit_field_value_free(self, fty, code, out, pad):
        """Libera el valor que tiene ahora un campo Vec/Map/struct, como lo haría
        {S}_free del contenedor. Un campo ya extraído quedó vacío y liberarlo no
        hace nada."""
        if fty.name == VEC_MARK:
            inner = fty.args[0] if fty.args else T_I32
            out.append(f"{pad}scar_vec_free_{self._mangled_name(inner)}({code});")
        elif fty.name == MAP_MARK:
            key_ty = fty.args[0] if fty.args else T_I32
            val_ty = fty.args[1] if len(fty.args) > 1 else T_I32
            out.append(f"{pad}scar_map_free_{key_ty.name}_{self._mangled_name(val_ty)}({code});")
        else:
            sname = (self._ensure_generic_struct_instance(fty.name, fty.args)
                     if fty.name in self.generic_structs else fty.name)
            out.append(f"{pad}{sname}_free({code});")

    def _note_owner_transfer(self, arg_expr, arg_ty: TypeAnn):
        """Si arg_expr es (la raíz de) una dueña de algo con dueño, deja de serlo:
        su valor pasa a otro (spawn, send, push, una fn que lo consume, un
        campo). No emite C para quitarla de owner_stack; sí da de baja en el
        registro de vivas."""
        if not self._is_ownable_type(arg_ty):
            return
        root_name = self._ident_root_name(arg_expr)
        if root_name is None:
            return
        if isinstance(arg_expr, Ident) and root_name in self._opt_payload_of:
            # p es el contenido de una dueña Option<Struct> (_opt_payload_of):
            # moverlo deja al Option en None, así su free no libera nada
            if root_name in self._taken_early:
                # ya se vació antes de soltar el valor viejo (_emit_enum_takes_now)
                self._taken_early.discard(root_name)
                return
            self._pending_takes.append(self._opt_payload_of[root_name])
            return
        # Mover un alias de struct (`let b = a; xs.push(b)`) mueve el objeto de
        # su raíz: se desmarca a `a` (desmarcar solo a b dejaba a `a` liberándose
        # mientras el contenedor también lo liberaba). Solo structs: un Vec/Map no
        # se aliasa (`let b = a` lo mueve).
        if self._is_compound(arg_ty.name):
            root_name = self._resolve_alias_root(root_name)
        flag = self._consume_flags.get(root_name)
        if flag is None or self._owner_origin(root_name) != f"cond:{flag}":
            # una variable de afuera de un loop que el cuerpo mueve: se apaga su
            # flag de loop
            flag = self._loop_flag(root_name) if self._loop_frames else None
        if flag is not None and self._owner_origin(root_name) == f"cond:{flag}":
            # un parámetro consumido con flag: no se desmarca (eso valdría para
            # todos los caminos); se apaga el flag en runtime al terminar la sentencia
            self._pending_flag_clears.append(flag)
            # el registro de vivas no espera al fin de la sentencia: la fn llamada
            # es dueña desde su entrada (se registra sola).
            for scope in reversed(self.owner_stack):
                if root_name in scope:
                    self._live_immediate_drop(scope, root_name)
                    break
            return
        self._clear_loop_flag(root_name, arg_ty)
        self._unmark_owner(root_name)

    def _gen_break(self, env, out, pad):
        """`break`: antes de saltar libera lo vivo en los scopes de adentro del
        loop (como un return libera los de la función) y lo da de baja del
        registro de vivas. No toca owner_stack: los caminos que no pasan por el
        break siguen viéndolas vivas. Una variable de afuera que este camino ya
        movió queda con su flag en false, y al cerrar el loop su free depende
        del flag (_fin_de_loop)."""
        loop = self._loop_frames[-1]
        depth = loop["depth"]
        live = {}
        for idx, scope in enumerate(self.owner_stack):
            if idx < depth:
                continue
            for name, origin in scope.items():
                alias = self._shadow_free_alias.get((idx, name))
                live[alias[0] if alias is not None else name] = origin
        self._emit_owner_frees(live, env, out, pad)
        if self._live_active():
            for frame in reversed(self.owner_stack[depth:]):
                for name in reversed(self._live_hist.get(id(frame), [])):
                    c = self._live_c_name(name)
                    if c is not None:
                        out.append(f"{pad}scar_live_drop(&{c}, __scar_vbase);")
        now = self._current_owners()
        for n in sorted(loop["duenas"]):
            i = self._decl_frame_of(n)
            if n in now or i is None or i >= depth:
                continue
            flag = self._loop_flag(n)
            if flag is None:
                continue
            out.append(f"{pad}{flag} = false;")
            loop.setdefault("salen_movidas", {})[n] = flag
        out.append(f"{pad}break;")

    def _loop_end(self, loop):
        """Al cerrar un loop: las variables de afuera que algún `break` dejó
        movidas siguen siendo dueñas en los caminos que no pasaron por él, así
        que su free pasa a depender del flag, con el origen que tenían."""
        for n, flag in loop.get("salen_movidas", {}).items():
            scope = next((sc for sc in reversed(self.owner_stack) if n in sc), None)
            if scope is None:
                # el codegen la ve movida porque el cuerpo siempre sale por un break,
                # pero si el loop no dio ninguna vuelta sigue siendo de acá: vuelve a su
                # frame, con flag
                i = self._decl_frame_of(n)
                if i is None or i >= len(self.owner_stack):
                    continue
                scope = self.owner_stack[i]
                origin = loop["duenas"].get(n, "plain")
            else:
                origin = scope[n]
            if origin != f"cond:{flag}":
                if origin.startswith("cond:"):
                    origin = self._cond_base.get(origin[len("cond:"):], "plain")
                self._cond_base[flag] = origin
                scope[n] = f"cond:{flag}"

    def _owners_with_flag(self, stmt):
        """Al entrar a un loop, una variable de afuera que el cuerpo mueve
        (stmt.mueve_de_afuera, del checker) pasa a ser dueña según su flag de
        loop (origen "cond:<flag>"), como un parámetro consumido: moverla apaga
        el flag, darle otro valor libera el viejo solo si el flag dice que es
        suyo y lo prende, y el free del final de su alcance depende del flag.
        Hace falta porque el cuerpo se genera una sola vez: al ver `v = nuevo()`
        no se sabe que más abajo se mueve."""
        for node in getattr(stmt, "moves_from_outside", ()) or ():
            n = self._resolve_alias_root(node.name)
            i = self._decl_frame_of(n)
            if i is None or i >= len(self.owner_stack) or n not in self.owner_stack[i]:
                continue
            origin = self.owner_stack[i][n]
            if origin.startswith("cond:"):
                continue
            flag = self._loop_flag(n)
            if flag is None:
                continue
            self._cond_base[flag] = origin
            self.owner_stack[i][n] = f"cond:{flag}"

    def _check_moved(self, expr, out, pad):
        """Un uso de una variable que una vuelta anterior pudo mover en una sola
        rama de un if (lo marca el checker): su flag de dueña dice en runtime si
        todavía es suya; si no, panic con el mismo mensaje que el intérprete."""
        root = self._resolve_alias_root(expr.name)
        flag = self._consume_flags.get(root)
        if flag is None or self._owner_origin(root) != f"cond:{flag}":
            flag = self._loop_flag(root)
        if flag is None:
            return
        text = moved_message(self.c_names_map.display(expr.name))
        text = text.replace("%", "%%")
        fn_panic = panic_c(self.has_tasks)
        out.append(f'{pad}if (!{flag}) {fn_panic}({literal_c(text)});')

    def _clear_loop_flag(self, root_name, ty):
        """`for .. { xs.push(v); v = nuevo }`: moverla dentro del loop apaga su
        flag (que se crea acá si la asignación, más abajo en el cuerpo, todavía
        no lo creó). Si no, la asignación de la vuelta siguiente liberaba lo que
        ya tenía el Vec."""
        if not (self._is_compound(ty.name) or ty.name in (VEC_MARK, MAP_MARK, "Option", "Result")):
            return
        flag = self._loop_flag(root_name)
        if flag is not None:
            self._pending_flag_clears.append(flag)

    def _loop_flag(self, root_name):
        """El flag de loop de `root_name`, uno por variable: vive en el
        loop más externo de los que están dentro del alcance de la variable, se
        declara al principio de la función (_flags_de_fn, así lo ve el free del
        final de su alcance) y se reinicia antes de ese loop. None si la
        variable es del cuerpo del loop más interno."""
        i = self._decl_frame_of(root_name)
        if i is None:
            return None
        frame = next((f for f in self._loop_frames if f.get("depth", 0) > i), None)
        if frame is None:
            return None
        flag = frame["flags"].get(root_name)
        if flag is None:
            flag = self._new_tmp()
            frame["flags"][root_name] = flag
            self._flags_de_fn.append(flag)
            # al entrar al loop la variable es dueña si ya lo era antes (un `let` de
            # afuera): si el loop no da ninguna vuelta, el free del final igual la
            # libera. Un parámetro prestado no es dueño: false.
            initial = "true" if root_name in frame.get("duenas", ()) else "false"
            frame["out"].insert(frame["idx"], f'{frame["pad"]}{flag} = {initial};')
            self._flag_var[flag] = root_name
        return flag

    def _flag_if_any(self, root_name):
        """El flag de loop que ya tiene `root_name`, sin crearlo; None si no
        tiene."""
        i = self._decl_frame_of(root_name)
        if i is None:
            return None
        frame = next((f for f in self._loop_frames if f.get("depth", 0) > i), None)
        if frame is None:
            return None
        return frame["flags"].get(root_name)

    def _clear_flags(self, names, out, pad):
        """Después del free sintético de la rama que no movió una variable, la
        variable ya no es dueña en ningún camino: si tiene flag de loop, esta
        rama también lo apaga (la que la movió ya lo hace). Si no, una
        reasignación después del if liberaba de nuevo (`if hay { xs.push(a) };
        a = nuevo()` en un loop: double free)."""
        for n in sorted(names):
            flag = self._flag_if_any(n)
            if flag is not None:
                out.append(f"{pad}{flag} = false;")

    def _current_owners(self):
        """Las variables que en este punto son dueñas de su valor (en cualquier
        frame), con su origen (nombre -> origen; sirve también como conjunto)."""
        return {n: o for scope in self.owner_stack for n, o in scope.items()}

    def _resolve_alias_root(self, name: str) -> str:
        """Sigue la cadena de _alias_root hasta la raíz ('let b = a; let c = b':
        c -> a). Si `name` no es un alias, lo devuelve tal cual, así que se
        puede llamar sobre cualquier nombre. Protegida contra ciclos (no
        deberían formarse: cada entrada apunta a una variable anterior)."""
        seen = set()
        while name in self._alias_root and name not in seen:
            seen.add(name)
            name = self._alias_root[name]
        return name

    def _live_owners_at_return(self, exclude_names):
        """Las dueñas vivas en todos los frames de owner_stack ({nombre:
        origen}): las que un `return` libera. No modifica owner_stack: los
        caminos que no pasan por este return siguen viéndolas vivas.

        `exclude_names`: las que el return entrega (devueltas tal cual o
        puestas en un struct literal, _returned_owner_names). Se calcula antes
        de generar la expresión y tiene que coincidir con lo que después
        transfiere gen_expr: si queda corto, se libera algo ya entregado
        (use-after-free)."""
        live = {}
        for idx, scope in enumerate(self.owner_stack):
            for name, origin in scope.items():
                # Una dueña de un frame de afuera que un `let` interno sombrea con el
                # mismo nombre no es alcanzable por su nombre (en C ese nombre ya es la
                # variable nueva): se libera por la temporal que guardó su valor.
                alias = self._shadow_free_alias.get((idx, name))
                if alias is not None:
                    live[alias[0]] = origin
                else:
                    live[name] = origin
        if exclude_names:
            for name in exclude_names:
                live.pop(name, None)
        return live

    def _return_transfers(self, live, exclude, out, pad):
        """Generar la expresión de un return puede transferir dueñas (un argumento
        que la fn llamada se queda, un Some/Ok que se lleva su contenido), y
        `live` se calculó antes. Los flags y los take que esa transferencia deja
        pendientes se escriben acá, antes de liberar, y `live` pierde lo que ya
        no es de este scope."""
        for flag in dict.fromkeys(self._pending_flag_clears):
            out.append(f"{pad}{flag} = false;")
        self._pending_flag_clears = []
        for o in dict.fromkeys(self._pending_takes):
            self._emit_take(o, out, pad)
        self._pending_takes = []
        keeps = self._live_owners_at_return(exclude)
        return {n: origin for n, origin in live.items() if n in keeps}

    def _returned_owner_name(self, expr):
        """La dueña que un `return` devuelve tal cual, en las dos formas que no
        construyen nada (`return x`, `return Ok(x)` / `return Some(x)`: el
        envoltorio no copia x), o None. Con None, el resultado se captura en un
        temporal antes de liberar. Para saber qué excluir de `live` está
        _returned_owner_names."""
        if isinstance(expr, Ident):
            return expr.name
        return None

    def _returned_owner_names(self, expr, env=None) -> set:
        """Las dueñas que un `return` entrega a quien llama: la variable devuelta
        (y la raíz de su alias), lo que entrega un Ok/Some y cada campo de un
        struct literal. Tienen que ser exactamente las que gen_expr transfiere
        al generar la misma expresión: si no coinciden, use-after-free o
        pérdida. Cualquier otra forma no aporta nada."""
        if isinstance(expr, Ident):
            # si la variable es un alias de struct, su raíz también se entrega
            return {expr.name, self._resolve_alias_root(expr.name)}
        if isinstance(expr, StructLit):
            fields = self._concrete_fields(expr, env)
            names = set()
            for f_name, f_expr in expr.fields.items():
                f_ty = fields.get(f_name)
                if f_ty is not None and f_ty.name == "str" and not getattr(f_expr, "moves", True):
                    # el checker no la movió: el campo recibe una copia y la variable se
                    # libera como siempre
                    continue
                if (f_ty is not None and self._owned_compound_field(f_ty)
                        and not self._owned_compound_value(f_expr, f_ty, env)):
                    # un campo Option/Result/Chan se copia de lo prestado: la variable sigue
                    # siendo dueña de lo suyo
                    continue
                names |= self._returned_owner_names(f_expr, env)
            return names
        if is_enum_new(expr):
            # los datos de una variante, con la misma regla que los campos de arriba
            _, kinds = self._variant_types(self._concrete_enum(expr, env), expr.variant)
            names = set()
            for a, t in zip(expr.args, kinds):
                if t.name == "str" and not getattr(a, "moves", True):
                    continue
                if self._owned_compound_field(t) and not self._owned_compound_value(a, t, env):
                    continue
                names |= self._returned_owner_names(a, env)
            return names
        return set()

    def _concrete_fields(self, expr, env):
        """{campo: tipo concreto} del struct que arma el literal `expr` (su
        instancia si es genérico), como lo resuelve StructLit en gen_expr; {} si
        no se puede saber."""
        if expr.name in self.generic_structs:
            if env is None:
                return {}
            try:
                args = self._generic_struct_concrete_args(expr, env, self.cur_ret_ty)
                return self.structs.get(self._ensure_generic_struct_instance(expr.name, args), {})
            except CodegenError:
                return {}
        return self.structs.get(expr.name, {})

    def _is_vecmap_consumed_by_call(self, expr, var_name):
        """True si `expr` es una llamada directa a una fn/task
        que recibe `var_name` como argumento Vec/Map: la fn ya lo libera al
        cerrar su scope, así que quien llama no tiene que liberar nada
        (liberarlo sería double free). Solo el patrón exacto: un falso negativo
        deja una pérdida, un falso positivo la reabriría."""
        if not isinstance(expr, Call) or not isinstance(expr.callee, Ident):
            return False
        sig = self.fn_sigs.get(expr.callee.name) or self.task_sigs.get(expr.callee.name)
        if sig is None:
            return False
        param_types, _ret = sig
        for arg, pty in zip(expr.args, param_types):
            if isinstance(arg, Ident) and arg.name == var_name and pty.name in (VEC_MARK, MAP_MARK):
                return True
        return False

    def _emit_take(self, src, out, pad):
        """El contenido de la dueña `src` se movió (spawn, return). Un dato de
        enum ligado como vista
        (Enums._let_dato_de_enum) llega como ("dato", casilla, vacío): su
        casilla en la unión queda vacía, y el valor se suelta sin ese dato."""
        if isinstance(src, tuple):
            _, slot, empty = src
            out.append(f"{pad}{slot} = {empty};  // the value was moved")
            return
        out.append(f"{pad}{src}.tag = {TAG_NONE_ERR};  // the content was moved")
        if src in self._take_result:
            # a Result<Struct> without its Ok is left as an Err with no message
            out.append(f"{pad}{self._err_c(src)} = NULL;")

    def _emit_owner_frees(self, names, env, out, pad):
        """Frees each owner in `names` ({name: origin}) by its type (from `env`),
        in alphabetical order (they are independent allocations):
          - struct: {Name}_free, which frees the owned fields and decides from
            the header whether the block is from malloc or from the arena;
          - Vec/Map: scar_vec_free_<T> / scar_map_free_<K>_<V>;
          - str: scar_free;
          - Result: {c_name}_free (the message of an Err or the datum of an Ok);
          - Option: {c_name}_free (frees the content if it is a Some);
          - Chan: decref;
          - nested: whole, recursively.
        A "cond:<flag>" origin wraps the free in `if (flag)`."""
        for name in sorted(names):
            ty = env.get(name)
            if ty is None:
                continue
            if self._is_compound(ty.name) and not self._has_drop(ty):
                continue  # nada que soltar (_has_drop)
            origin_c = names[name]
            if origin_c == "anidado" or (self._is_nested(ty) and not origin_c.startswith("cond:")):
                # dueña de todo lo de adentro (_es_anidado): un valor anidado es siempre
                # entero propio, así que también un temporal fresco que llega con "plain"
                # se suelta entero
                out.extend(self._free_owner_lines(ty, name, pad))
                continue
            if (origin_c.startswith("cond:")
                    and not (self._is_compound(ty.name) or ty.name in (VEC_MARK, MAP_MARK, "str"))):
                # una variable de afuera de un loop que un `break` pudo dejar movida es
                # dueña solo si su flag lo dice: para los tipos que no liberan con flag
                # solos, su liberación normal va dentro de un if
                flag = origin_c[len("cond:"):]
                base = getattr(self, "_cond_base", {}).get(flag, "plain")
                internal = []
                self._emit_owner_frees({name: base}, env, internal, pad + "    ")
                if internal:
                    out.append(f"{pad}if ({flag}) {{")
                    out.extend(internal)
                    out.append(f"{pad}}}")
                continue
            if self._is_compound(ty.name):
                origin = names[name]
                if origin.startswith("cond:"):
                    # struct con flag (de loop o de parámetro consumido): solo el flag sabe
                    # en runtime si la variable ya tiene un valor propio
                    flag = origin[len("cond:"):]
                    out.append(f"{pad}if ({flag}) {{ {ty.name}_free({name}); }}")
                else:
                    # un único caso: {T}_free decide por el encabezado
                    out.append(f"{pad}{ty.name}_free({name});")
            elif ty.name in self.generic_structs:
                # struct genérico: 'ty.name' es el nombre crudo; se usa su instancia (ya
                # calculada por el pre-pase)
                origin = names[name]
                if origin.startswith("cond:"):
                    continue
                mangled = self._ensure_generic_struct_instance(ty.name, ty.args)
                out.append(f"{pad}{mangled}_free({name});")
            elif ty.name == VEC_MARK:
                inner = ty.args[0] if ty.args else T_I32
                origin = names[name]
                if origin.startswith("cond:"):
                    # Vec/Map con flag de loop: si el loop no corrió, la variable sigue con
                    # el valor original, que no es suyo
                    flag = origin[len("cond:"):]
                    out.append(f"{pad}if ({flag}) {{ scar_vec_free_{self._mangled_name(inner)}({name}); }}")
                else:
                    out.append(f"{pad}scar_vec_free_{self._mangled_name(inner)}({name});")
            elif ty.name == MAP_MARK:
                key_ty = ty.args[0] if ty.args else T_I32
                val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
                origin = names[name]
                if origin.startswith("cond:"):
                    flag = origin[len("cond:"):]
                    out.append(f"{pad}if ({flag}) {{ scar_map_free_{key_ty.name}_{self._mangled_name(val_ty)}({name}); }}")
                else:
                    out.append(f"{pad}scar_map_free_{key_ty.name}_{self._mangled_name(val_ty)}({name});")
            elif ty.name == "str":
                origin = names[name]
                if origin.startswith("cond:"):
                    # parámetro str de task: dueño solo si este spawn se lo pasó siéndolo
                    # (el flag oculto)
                    flag = origin[len("cond:"):]
                    out.append(f"{pad}if ({flag}) {{ scar_free((char*){name}); }}")
                else:
                    out.append(f"{pad}scar_free((char*){name});")
            elif ty.name == "Result":
                # An owned Result owns what it holds, like any enum: the message
                # of an Err or the data of an Ok (a str too: everything a
                # Result<str> hands over is owned). Its {T}_free frees it,
                # according to the tag.
                out.extend(self._free_owner_lines(ty, name, pad))
            elif ty.name == "Option":
                # Option con dueño: {c_name}_free (ver _generic_c_type), que libera el
                # content if it is a Some
                c_name = self._generic_c_type(ty)
                # el contenido de recv()/get()/pop() ya no necesita un origen aparte:
                # {c_name}_free lo libera y el encabezado decide el bloque
                out.append(f"{pad}{c_name}_free({name});")
            elif ty.name == CHAN_MARK:
                # Chan: siempre decref. El origen "chan" garantiza que esta variable
                # tiene una referencia contada (creada en su `let`, o el parámetro de una
                # task, contado en el spawn).
                inner = ty.args[0] if ty.args else T_I32
                out.append(f"{pad}scar_chan_decref_{self._mangled_name(inner)}({name});")
            elif ty.name in RC_MARKS:
                # Shared/GpuVec: lo mismo que un Chan (origen "comp": su let la trajo
                # nueva, o es el parámetro de una task, contado en el spawn)
                out.append(f"{pad}{RC_C[ty.name][1]}_decref({name});")

    def _alias_return_guards(self, expr, env) -> dict:
        """{raíz: variable} para cada variable que este `return` devuelve (tal
        cual, en Ok/Some o como campo de un struct literal) y que es alias de
        otra dueña comparable por identidad (_same_object_cond). Esas raíces
        se liberan solo si en runtime no son el objeto devuelto."""
        if isinstance(expr, Ident):
            root = self._resolve_alias_root(expr.name)
            ty = env.get(root)
            if root != expr.name and ty is not None and \
                    self._same_object_cond(ty, root, expr.name) is not None:
                return {root: expr.name}
            return {}
        if isinstance(expr, StructLit) or is_enum_new(expr):
            out = {}
            for f_expr in (expr.fields.values() if isinstance(expr, StructLit) else expr.args):
                out.update(self._alias_return_guards(f_expr, env))
            return out
        return {}

    def _emit_alias_return_guards(self, guarded, alias_guards, env, out, pad):
        for root, origin in guarded.items():
            same = self._same_object_cond(env[root], root, alias_guards[root])
            out.append(f"{pad}if (!({same})) {{")
            self._emit_owner_frees({root: origin}, env, out, pad + "    ")
            out.append(f"{pad}}}")

    def _same_object_cond(self, ty, a, b):
        """Condición de C verdadera si `a` y `b` (del tipo ownable `ty`) son el
        mismo objeto. Vec es por valor (se compara .data); Map es un puntero.
        Para otros tipos devuelve None: decide el llamador.

        Un struct o enum nunca: devolver un parámetro es consumirlo
        (fresh_owned, _ConsumeFinder), así que el valor que entrega una fn es
        siempre de quien llama, y lo que se reasigna encima de una dueña nunca es
        su valor viejo (si la derecha se lo llevó, la dueña ya lo soltó). Se sabe
        al compilar; por valor, además, dos valores no tienen identidad
        (la identidad era la del puntero)."""
        if ty.name == VEC_MARK:
            return f"(void*){a}.data == (void*){b}.data"
        if ty.name == MAP_MARK:
            return f"(void*){a} == (void*){b}"
        return None

    def _handoff_shadowed_owner(self, name, shadow_tmp):
        """La dueña sombreada `name` (si lo sigue siendo en un frame de afuera)
        pasa a registrarse como `shadow_tmp`, que guarda el mismo valor. Lo
        mismo los alias que apuntaban a ella (_alias_root), que si no
        apuntarían a la variable nueva."""
        for idx in range(len(self.owner_stack) - 2, -1, -1):
            frame = self.owner_stack[idx]
            if name in frame:
                frame[shadow_tmp] = frame.pop(name)
                self._decl_frame[shadow_tmp] = idx
                break
        for alias, root in list(self._alias_root.items()):
            if root == name and alias != name:
                self._alias_root[alias] = shadow_tmp
