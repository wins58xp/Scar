"""Enums en C (2.7, pieza 2: el enum como tipo propio).

Un enum es un puntero a una unión con tag, en un bloque del heap como un
struct:

    enum Msg { Texto(str)  Par(str, i32)  Fin }

    struct E3_Msg {
        int32_t tag;
        union {
            struct { const char* d0; } v0;              // Texto
            struct { const char* d0; int32_t d1; } v1;  // Par
            char nada;                                  // Fin (y por si ninguna lleva datos)
        } u;
    };

Solo existen los datos de la variante activa: un `Fin` no reserva nada para
un `Par`. Cada variante tiene su constructor ({E}_new_<k>, que usa la fn
constructora de la variante, EnumNuevo), y el enum tiene la misma familia de
funciones que un struct ({E}_free, {E}_free_erased, {E}_free_fields,
{E}_free_heap_fields, {E}_moveout, {E}_detach_fields, {E}_clone y
scar_fmt_{E}), que miran el tag y tocan solo los datos de esa variante. Con
eso el resto del generador trata a un enum como a cualquier valor con dueño
(_es_compuesto): moverlo, prestarlo, guardarlo en un Vec, un Map, un Option o
un canal, mandarlo a una tarea, soltarlo y copiarlo.

Un dato de una variante sigue las mismas reglas que el campo de un struct
(_dato_a_guardar): un str guardado es siempre propio; lo prestado se copia.
"""

import prelude
from parser import FieldAccess, Ident
from types_ import TypeAnn, T_I32, VEC_MARK, MAP_MARK

from .common import CodegenError


class EnumsGen:

    # ---------- nombres en C ----------
    def _enum_ctor(self, name, idx):
        """The constructor of the variant `idx`: `{E}_new_<k>`. In an instance of
        a prelude enum (Option, Result) it carries the variant's name
        (`Option_i32_Some`, `Result_str_Err`): that is how the C runtime and the
        Vec, Map and Chan templates call it."""
        base = self.prelude_instances.get(name)
        if base is not None:
            return f"{name}_{self.enums[name][idx][0]}"
        return f"{name}_new_{idx}"

    def _datum_c(self, ty):
        """The C type of a variant's datum. A `()` (the Ok of a Result<()>) has
        no value, but C does not allow a `void` field: it is a bool nobody
        reads."""
        return "bool" if ty.name == "void" else self.c_type(ty)

    def _enum_typedef(self, name, variants):
        """The tagged union of the enum `name` (its name is already declared
        with `typedef struct {name} {name};`)."""
        members = []
        for idx, (_, kinds) in enumerate(variants):
            if kinds:
                data = " ".join(f"{self._datum_c(t)} d{j};" for j, t in enumerate(kinds))
                members.append(f"        struct {{ {data} }} v{idx};")
        members.append("        char nothing;")
        return (f"struct {name} {{\n    int32_t tag;\n    union {{\n"
                + "\n".join(members) + "\n    } u;\n};")

    def _enum_payload_c(self, enum, value_code, idx, j):
        return self._field_c(enum, f"({value_code})", f"u.v{idx}.d{j}")

    # ---------- la unión y sus funciones ----------
    def gen_enum(self, name, variants):
        """Los trozos de C de un enum, en el mismo orden que gen_struct:
        (typedef, constructores, moveout + detach_fields, free + free_erased,
        free_fields + free_heap_fields, clone)."""
        typedef = self._enum_typedef(name, variants)

        ctors = []
        for idx, (_, kinds) in enumerate(variants):
            params = ", ".join(f"{self._datum_c(t)} d{j}" for j, t in enumerate(kinds)) or "void"
            sets = f"    {self._field_at_c('self', 'tag')} = {idx};\n"
            sets += "".join(f"    {self._field_at_c('self', f'u.v{idx}.d{j}')} = d{j};\n"
                            for j in range(len(kinds)))
            # it starts at zero: what is not part of the variant stays zero, not garbage
            ctors.append(self._ctor_def_c(name, self._enum_ctor(name, idx), params, sets, zero=True))
        ctor = "\n".join(ctors)

        release = self._switch_by_variant(
            name, variants, "self",
            lambda t, lv, pad: self._payload_free_lines(t, lv, pad))
        free_fn = self._free_def_c(name, f"    {name}_free_fields(self);\n")
        free_fields_fn = (
            f"static void {name}_free_fields({name}* self) {{\n" + release + "}\n"
            f"static void {name}_free_heap_fields({name}* self) {{\n"
            f"    {name}_free_fields(self);\n"
            f"}}"
        )

        remove = self._switch_by_variant(
            name, variants, "s", lambda t, lv, pad: self._detach_lines(t, lv, pad))
        deepcopy = (
            # un enum por valor no tiene bloque que sacar de la arena: solo lo que
            # cuelga de él ({name}_detach_fields)
            ("" if self._compound_by_value(name) else
             f"static {name}* {name}_moveout({name}* src) {{\n"
             f"    {name}* dst = src;\n"
             f"    if (!scar_blk_is_heap(src)) {{\n"
             f"        dst = {self._new_block_c(name)};\n"
             f"        *dst = *src;\n"
             f"    }}\n"
             f"    {name}_detach_fields(dst);\n"
             f"    return dst;\n"
             f"}}\n\n")
            + f"static void {name}_detach_fields({name}* s) {{\n" + remove + "}"
        )

        copy = self._switch_by_variant(
            name, variants, "copy", lambda t, lv, pad: self._payload_copy_lines(t, lv, pad))
        clone = self._clone_def_c(name, copy)
        return typedef, ctor, deepcopy, free_fn, free_fields_fn, clone

    def _switch_by_variant(self, name, variants, var, lines_of):
        """Un `switch (var->tag)` (var es la dirección del enum) con las líneas de cada dato de cada variante
        (lineas_de(tipo, lugar, pad)); las variantes sin nada que hacer no
        aparecen. Sin ninguna, `(void)var;`."""
        cases = []
        for idx, (_, kinds) in enumerate(variants):
            lines = []
            for j, t in enumerate(kinds):
                lines += lines_of(t, self._field_at_c(var, f"u.v{idx}.d{j}"), "        ")
            if lines:
                cases.append(f"    case {idx}:\n" + "\n".join(lines) + "\n        break;")
        if not cases:
            return f"    (void){var};\n"
        return (f"    switch ({self._field_at_c(var, 'tag')}) {{\n" + "\n".join(cases)
                + "\n    default:\n        break;\n    }\n")

    def _payload_free_lines(self, ty, lv, pad):
        """Las líneas que sueltan un dato que el enum posee: las mismas que
        suelta {S}_free para un campo de ese tipo (gen_struct)."""
        if self._is_compound(ty.name):
            return [f"{pad}{ty.name}_free({lv});"]
        if ty.name == "str":
            return [f"{pad}scar_free((char*){lv});"]
        if ty.name == VEC_MARK:
            return [f"{pad}scar_vec_free_{self._mangled_name(ty.args[0] if ty.args else T_I32)}({lv});"]
        if ty.name == MAP_MARK:
            k = ty.args[0].name if ty.args else T_I32.name
            v = self._mangled_name(ty.args[1] if len(ty.args) > 1 else T_I32)
            return [f"{pad}scar_map_free_{k}_{v}({lv});"]
        if self._owned_compound_field(ty):
            return self._free_owner_lines(ty, lv, pad)
        return []

    def _enum_drops(self, name):
        """Does any variant of the enum `name` have a datum to free? (If not, its
        {E}_free does nothing and there is no need to call it.)"""
        return any(self._payload_free_lines(t, "x", "")
                   for _, kinds in self.enums[name] for t in kinds)

    def _payload_copy_lines(self, ty, lv, pad):
        """`lv` (en la copia) pasa a ser una copia propia del dato, con las
        mismas reglas que {S}_clone para un campo (_struct_clone_def). La
        copia empezó como `*copy = *src`, así que `lv` todavía apunta a lo del
        original."""
        if self._is_compound(ty.name):
            return [pad + self._if_present_c(ty.name, lv, f"{lv} = {ty.name}_clone({lv});")]
        if ty.name == "str":
            # NULL: a str already taken away (the .err of a taken Result)
            self.needs_str_concat = True
            return [f'{pad}if ({lv}) {lv} = scar_str_concat({lv}, "");']
        if ty.name in (VEC_MARK, MAP_MARK):
            return [f"{pad}{lv} = {self._clone_fn(ty)}({lv});"]
        if self._owned_compound_field(ty):
            return [f"{pad}{lv} = {self._clone_value_expr(ty, lv)};"]
        return []

    # ---------- un dato ligado en un brazo (paso 2b) ----------
    def _owned_payload(self, ty):
        """Un dato que el enum posee y que no es un str (el str ligado es una
        vista sin dueña, o una copia con dato_copia: lo hace _gen_let_stmt):
        struct, enum, Vec, Map, y Option/Result con algo propio adentro."""
        return (self._is_compound(ty.name) or ty.name in (VEC_MARK, MAP_MARK)
                or self._owned_compound_field(ty))

    def _payload_copy(self, ty, code):
        if self._is_compound(ty.name):
            return f"{ty.name}_clone({code})"
        if ty.name in (VEC_MARK, MAP_MARK):
            return f"{self._clone_fn(ty)}({code})"
        return self._clone_value_expr(ty, code)

    def _payload_empty(self, ty):
        """Lo que queda en la casilla de un dato que se movió: {E}_free lo
        suelta sin hacer nada (NULL para un struct o enum, {0} para lo demás:
        un Vec sin buffer, un Option en None)."""
        if self._is_compound(ty.name):
            return self._empty_compound_c(self._compound_name(ty))
        return f"({self.c_type(ty)}){{0}}"

    def _let_enum_payload(self, stmt, env, out, pad, ty, code, rest=None):
        """`let q = EnumDato(c, V, j)`, lo que liga un brazo de match
        (enum_match._ligaduras) cuando el dato tiene dueño:
          - con `dato_copia` (el brazo nombra a c): q es una copia propia;
          - si no, q es una vista de la casilla de adentro de c, sin copiar. Si
            c (o la raíz de c.campo) es de alguien vivo, q va a _opt_payload_of
            con su casilla: si el brazo se lleva q (push, return, una fn que se
            queda con él...), al final de la sentencia la casilla queda vacía
            (_emit_take) y c se suelta sin ese dato. El checker dejó movida a c."""
        c_ty = self.c_type(ty)
        if getattr(stmt.expr, "payload_copy", False):
            out.append(f"{pad}{c_ty} {stmt.name} = {self._payload_copy(ty, code)};")
            self._flush_pending_expr_temps(out, pad)
            self._mark_owner(stmt.name, "plain")
        else:
            # Un Vec es un struct por valor: la vista es un puntero a la casilla
            # (como el Vec que liga un while let, _ligadas_ptr), así un `v.push(x)`
            # que agranda el buffer lo agranda adentro del enum. Also when the rest
            # of the arm declares another variable with that name: that
            # one goes in a C block of its own, where it hides the pointer
            # (_shadow_enum_view). Before, the view was a copy of the header there,
            # and a push that grew the buffer left the enum pointing to freed memory.
            by_pointer = self._binds_to_slot(ty) and not self._is_current_borrowed_vec(stmt.name)
            if by_pointer:
                out.append(f"{pad}{c_ty}* {stmt.name} = &({code});")
            else:
                out.append(f"{pad}{c_ty} {stmt.name} = {code};")
            self._flush_pending_expr_temps(out, pad)
            if by_pointer:
                self._enum_view_ptr(stmt.name)
            root = stmt.expr.value_ref
            while isinstance(root, FieldAccess):
                root = root.obj
            if isinstance(root, Ident) and self._root_with_owned_fields(root.name):
                self._enum_view(stmt.name, ("payload", code, self._payload_empty(ty)))
        if self.owner_stack:
            self._decl_frame[stmt.name] = len(self.owner_stack) - 1

    def _enum_view(self, name, value):
        self._enum_views.append((name, len(self.owner_stack), self._opt_payload_of.get(name)))
        self._opt_payload_of[name] = value

    def _enum_view_ptr(self, name):
        """`nombre` es un puntero a la casilla (un Vec) hasta que se cierre su scope."""
        self._bound_ptrs.add(name)
        self._enum_views.append((name, len(self.owner_stack), "ptr"))

    def _shadow_enum_view(self, name):
        """Un `let` nuevo con el nombre de una vista activa la tapa hasta que se
        cierre su scope (ahí _cerrar_vistas_enum la devuelve). Lo mismo con un
        nombre que se lee por puntero (un parámetro prestado, una vista atada a su
        casilla): la variable nueva es un valor propio y se lee tal cual."""
        if isinstance(self._opt_payload_of.get(name), tuple):
            self._enum_views.append((name, len(self.owner_stack), self._opt_payload_of.pop(name)))
        if self._is_current_borrowed_vec(name) and name not in self._unptr:
            self._unptr.add(name)
            self._enum_views.append((name, len(self.owner_stack), "unptr"))

    def _close_enum_views(self, depth):
        """Se cerró el scope de profundidad `prof` + 1: lo anotado ahí deja de
        valer y vuelve lo que había antes (en orden inverso)."""
        while self._enum_views and self._enum_views[-1][1] > depth:
            name, _, before = self._enum_views.pop()
            if before == "ptr":
                self._bound_ptrs.discard(name)
            elif before == "unptr":
                self._unptr.discard(name)
            elif before is None:
                self._opt_payload_of.pop(name, None)
            else:
                self._opt_payload_of[name] = before

    # ---------- print ----------
    def _enum_fmt_helper(self, name):
        """scar_fmt_<E>: `Variante` o `Variante(d1, d2)` según el tag, cada dato
        con repr(), como el intérprete (EnumValue en scar_repr)."""
        param = f"{self._compound_c_type(name)} v"
        self.fmt_protos.append(f"static char* scar_fmt_{name}({param});")
        body = [f"static char* scar_fmt_{name}({param}) {{", "    char* buf;",
                f"    switch ({self._field_c(name, 'v', 'tag')}) {{"]
        for idx, (var, kinds) in enumerate(self.enums[name]):
            body.append(f"    case {idx}: {{")
            if not kinds:
                body.append(f'        buf = scar_aprintf("{var}");')
            else:
                pre, post, fmts, exprs = [], [], [], []
                for j, t in enumerate(kinds):
                    fmt, expr = self._value_fmt(t, self._field_c(name, "v", f"u.v{idx}.d{j}"), pre, post)
                    fmts.append(fmt)
                    exprs.append(expr)
                body += [f"        {line}" for line in pre]
                body.append(f'        buf = scar_aprintf("{var}({", ".join(fmts)})", {", ".join(exprs)});')
                body += [f"        {line}" for line in post]
            body.append("        break;")
            body.append("    }")
        body += ["    default:", '        buf = scar_aprintf("?");', "        break;", "    }",
                 "    return buf;", "}"]
        self.fmt_defs.append("\n".join(body))
        return name

    # ---------- los tres nodos ----------
    def _variant_types(self, enum, variant):
        for idx, (var, kinds) in enumerate(self.enums[enum]):
            if var == variant:
                return idx, kinds
        raise CodegenError(f"variante desconocida: {variant}")

    def _infer_enum_new(self, expr, env, expected_ty):
        if expr.enum in prelude.PRELUDE_ENUMS:
            # una variante de Option/Result (Paso 7c.2): su tipo es Option<T> /
            # Result<T>, la forma en que todo el generador los reconoce (no el
            # nombre de su instancia en C, `Option_Vec_i32`)
            return self._canon(expr.enum_ty)
        return TypeAnn(self._concrete_enum(expr, env))

    def _infer_enum_tag(self, expr, env, expected_ty):
        return T_I32

    def _infer_enum_payload(self, expr, env, expected_ty):
        return self._variant_types(self._concrete_enum(expr, env), expr.variant)[1][expr.j]

    def _gen_enum_new(self, expr, env, out, pad, expected_ty):
        """El cuerpo de la fn constructora de una variante: cada dato entra al
        valor nuevo con la regla de un campo de struct literal, evaluados en
        orden."""
        enum = self._concrete_enum(expr, env)
        idx, kinds = self._variant_types(enum, expr.variant)
        bufs = [[] for _ in expr.args]
        done = [self._payload_to_store(a, t, env, b, pad, built=expr)
                for a, t, b in zip(expr.args, kinds, bufs)]
        codes = self._sequence(list(expr.args), [h[0] for h in done], env, out, pad,
                                   tys=list(kinds), bufs=bufs)
        self._deliver_payloads(list(expr.args), list(kinds), done)
        return f"{self._enum_ctor(enum, idx)}({', '.join(codes)})"

    def _gen_enum_tag(self, expr, env, out, pad, expected_ty):
        code = self.gen_expr(expr.value_ref, env, out, pad)
        return self._field_c(self._concrete_enum(expr, env), f"({code})", "tag")

    def _gen_enum_payload(self, expr, env, out, pad, expected_ty):
        enum = self._concrete_enum(expr, env)
        idx, _ = self._variant_types(enum, expr.variant)
        return self._enum_payload_c(enum, self.gen_expr(expr.value_ref, env, out, pad), idx, expr.j)

