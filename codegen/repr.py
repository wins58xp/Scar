"""Mixin Repr de Codegen: cómo es en C un valor compuesto (un struct o un enum
del usuario): por valor, o detrás de un puntero.

Hoy todo compuesto es un puntero a un bloque (scar_blk_heap). Este módulo es
el único lugar que lo dice: el tipo de C, el acceso a un campo y el bloque
nuevo, y el valor vacío (lo que queda donde había un compuesto que se movió,
y lo que {T}_free suelta sin hacer nada), y cómo se arma, se suelta y se copia.
El resto del generador pregunta acá en vez de escribir `{T}*`, `->` o
`scar_blk_heap` a mano, así que cambiar la representación (V2: enums no
recursivos por valor; V3: structs) es cambiar estas funciones y los lugares
que las llaman, no buscar el patrón en todo el backend.

V1 no cambia el C: la foto (ci/c_snapshot.json) queda idéntica byte a byte.
"""

from types_ import VEC_MARK
from prelude import TAG_SOME_OK, TAG_NONE_ERR

from .common import C_TYPE



class Repr:

    def _compound_by_value(self, name):
        """¿El struct o enum `name` va por valor en C? Desde V2 (enums) y V3
        (structs), todo compuesto no recursivo. Un tipo recursivo (o en un ciclo
        con uno, `_is_recursive`) sigue con puntero a su bloque.

        Lo prestado de un compuesto por valor sigue el patrón de un Vec (que es
        por valor): el parámetro que la fn no se queda llega como puntero al
        valor del que llama y se lee como `(*p)` (_borrowed_vec,
        _is_current_borrowed_vec)."""
        # V2 (enums) y V3 (structs): todo compuesto no recursivo, también las
        # instancias de uno genérico (con su nombre monomorfizado)
        return not self._is_recursive(name)

    def _compound_c_type(self, name):
        """El tipo de C de un valor del struct o enum `name` (ya monomorfizado:
        `Caja_i32`, `Arbol_str`): el struct mismo si va por valor, si no (un
        recursivo) un puntero a su bloque."""
        if self._compound_by_value(name):
            return name
        return f"{name}*"

    def _compound_name(self, ty):
        """El nombre en C del struct o enum de tipo `ty`: el de su instancia
        si es un struct genérico (`Caja<i32>` -> `Caja_i32`)."""
        if ty.name in self.generic_structs:
            return self._ensure_generic_struct_instance(ty.name, ty.args)
        return ty.name

    def _field_c(self, name, obj_code, field):
        """El campo `field` del valor `obj_code`, de tipo `name`: `obj.campo`
        si va por valor, `obj->campo` si es un puntero. `field` puede ser un
        camino interno (`u.v1.d0`, el dato de una variante)."""
        return f"{obj_code}{'.' if self._compound_by_value(name) else '->'}{field}"

    @staticmethod
    def _field_at_c(addr, field):
        """El campo `field` del compuesto que está en la dirección `addr` (el
        `self` de {T}_free_fields, la casilla de un Vec): siempre `->`, en las
        dos representaciones."""
        return f"{addr}->{field}"

    def _field_path_c(self, ty, code, path):
        """`code.a.b.c` desde un valor de tipo `ty`: cada paso con la
        representación del compuesto que atraviesa."""
        for field in path:
            name = self._compound_name(ty)
            code = self._field_c(name, code, field)
            ty = self.structs[name][field]
        return code

    def _slot_value_c(self, name, place):
        """El valor de un compuesto guardado entero en el lugar `place` (la
        casilla de un Vec), como lo piden {T}_clone y scar_fmt_{T}: el lugar
        mismo si va por valor, si no su dirección."""
        return place if self._compound_by_value(name) else f"&{place}"

    @staticmethod
    def _new_block_c(name):
        """Un bloque nuevo, sin inicializar, para un valor de `name` (del
        heap; quien lo suelta sabe si salió de la arena o de malloc)."""
        return f"scar_blk_heap(sizeof({name}))"

    def _empty_compound_c(self, name):
        """El valor vacío de un compuesto: lo que queda en una variable, un
        campo o la casilla de un dato cuando el compuesto se movió, y lo que
        {T}_free suelta sin hacer nada. Con puntero, NULL. Por valor, el valor
        en cero (`(T){0}`): sus campos con dueño quedan vacíos (str NULL, Vec sin
        buffer, un compuesto adentro también en cero), así que soltarlo no hace
        nada, y nadie pregunta si está vacío (_if_present_c). `name` es el
        struct o enum ya monomorfizado."""
        if self._compound_by_value(name):
            return f"({name}){{0}}"
        return "NULL"

    @staticmethod
    def _compound_is_empty_c(code):
        """La condición de C "el compuesto `code` está vacío" (ver
        _empty_compound_c)."""
        return f"{code} == NULL"

    @staticmethod
    def _compound_present_c(code):
        """La condición de C "el compuesto `code` no está vacío" (la inversa de
        _compound_is_empty_c). Hoy el puntero mismo, como `if (p)`."""
        return code

    def _compound_is_own_block(self, name):
        """¿Un valor de `name` es él mismo un bloque (un puntero)? Entonces
        viaja como `void*` tal cual (el resultado de una task) y tiene su
        `{T}_free_erased`. Por valor no: viaja en una caja, como cualquier otro
        valor (un Vec, un Option)."""
        return not self._compound_by_value(name)

    def _lives_in_place(self, ty):
        """¿Un valor de tipo `ty` vive entero en su lugar (la variable, el campo,
        la casilla)? Un Vec (su cabecera), y un struct o enum por valor. Un
        compuesto con puntero no: su lugar guarda la dirección de su bloque.

        Lo que vive en su lugar se presta por puntero a ese lugar, en las dos
        formas de prestar: un parámetro que la fn no se queda (`T*`, leído como
        `(*p)`, también en el tipo de un valor fn) y lo que liga un patrón
        (_binds_to_slot). Así, lo que la fn o el brazo le hace (un `push` que
        agranda el buffer, cambiar un campo, llevarse un dato) le pasa al lugar
        mismo y no a una copia."""
        if ty.name == VEC_MARK:
            return True
        if ty.name in ("Option", "Result") and ty.args:
            # un Option/Result lleva su contenido adentro: si el contenido vive en
            # su lugar (un Vec, un compuesto por valor, otro Option así), el Option
            # entero vive en su lugar (con puntero, lleva la dirección del bloque y
            # la copia ya es el mismo). Before, an Option<Vec> did not: bound by an
            # arm, a push grew a copy of the header and the enum kept the old
            # buffer.
            return self._lives_in_place(ty.args[0])
        return self._is_compound(ty.name) and self._compound_by_value(self._compound_name(ty))

    @staticmethod
    def _payload_c(code):
        """The datum of a `Some(x)` or an `Ok(x)` in the C value `code` (an
        Option or a Result). They have the shape of a by-value enum (piece 5,
        step 5b): `Some`/`Ok` is the variant TAG_SOME_OK of the prelude, its
        datum `u.v<TAG_SOME_OK>.d0`."""
        return f"{code}.u.v{TAG_SOME_OK}.d0"

    @staticmethod
    def _err_c(code):
        """The message of an `Err(msg)` in the C Result `code` (NULL in an Ok).
        It is the variant TAG_NONE_ERR of Result (see _payload_c)."""
        return f"{code}.u.v{TAG_NONE_ERR}.d0"

    def _has_drop(self, ty):
        """¿Un valor de tipo `ty` tiene algo que soltar? Un número o un bool no;
        un str, un Vec, un Map, un Chan, un Result (su .err) sí. Un Option, si
        su contenido lo tiene. Un compuesto con puntero, siempre (su bloque). Un
        compuesto por valor, solo si alguno de sus campos (o datos de variante)
        lo tiene: `Quizas<i32>` o `Punto { x: f64, y: f64 }` por valor son, al
        correr, como un número. El lenguaje los sigue moviendo igual (el
        checker); el generador solo deja de seguirles la propiedad al correr: ni
        el registro de vivas ni `{T}_free` (_live_drop_fn, _emit_owner_frees)."""
        if ty.name in C_TYPE and ty.name != "str":
            return False
        if ty.name == "Option" and ty.args:
            return self._has_drop(ty.args[0])
        if not self._is_compound(ty.name):
            return True
        cname = self._compound_name(ty)
        if not self._compound_by_value(cname):
            return True
        memo = self.__dict__.setdefault("_has_drop_memo", {})
        if cname not in memo:
            memo[cname] = True  # por si acaso (un compuesto por valor no es recursivo)
            if cname in self.structs:
                kinds = list(self.structs[cname].values())
            else:
                kinds = [t for _, ts in self.enums.get(cname, []) for t in ts]
            memo[cname] = any(self._has_drop(t) for t in kinds)
        return memo[cname]

    def _lent_compound(self, ty):
        """Un struct o enum por valor, o un Option/Result de uno: lo que, además de
        un Vec, se presta por puntero a su lugar (_lives_in_place)."""
        return ty.name != VEC_MARK and self._lives_in_place(ty)

    def _binds_to_slot(self, ty):
        """¿Lo que liga un patrón (`Some(x)`, el dato de una variante) de tipo
        `ty` es una vista atada por puntero a su casilla? Sí si vive entero en
        ella (_lives_in_place): llevarse algo de la vista (`match m { Lote(xs) =>
        ... }`) vacía la casilla misma. Un compuesto con puntero no lo necesita:
        la copia del puntero ya es el mismo bloque."""
        return self._lives_in_place(ty)

    def _if_present_c(self, name, code, stmt):
        """`stmt` solo si el compuesto `code` no está vacío. Por valor no hace
        falta preguntar: soltar o copiar un valor vacío ya no hace nada."""
        if self._compound_by_value(name):
            return stmt
        return f"if ({self._compound_present_c(code)}) {stmt}"

    # ---------- un compuesto dentro de un contenedor ----------
    # Un Vec guarda sus compuestos enteros en el buffer, en las dos
    # representaciones. Con puntero, meter uno es copiar el contenido de su
    # bloque a la casilla y soltar el bloque vacío, y sacarlo es pasarlo a un
    # bloque nuevo; por valor, las dos cosas son una asignación.

    def _place_value_c(self, name, addr):
        """El valor del compuesto que está en la dirección `addr` (lo que da
        scar_vec_place_<T>): la dirección misma si es un puntero, si no lo que
        hay en ella."""
        return f"(*{addr})" if self._compound_by_value(name) else addr

    def _compound_contents_c(self, name, code):
        """El contenido (el struct de C entero) del compuesto `code`, para
        guardarlo en una casilla."""
        return code if self._compound_by_value(name) else f"*{code}"

    def _release_shell_lines(self, name, code, pad):
        """Después de guardar el contenido de `code` en una casilla: con
        puntero, el bloque quedó vacío y se suelta sin tocar sus campos (que
        ahora son de la casilla); por valor no hay bloque."""
        if self._compound_by_value(name):
            return []
        return [f"{pad}scar_blk_release({code});"]

    def _slot_take_lines(self, name, var, slot, pad):
        """Declara `var` con el compuesto que sale de la casilla `slot` (el
        dueño pasa a ser `var`; la casilla ya no cuenta)."""
        if self._compound_by_value(name):
            return [f"{pad}{name} {var} = {slot};"]
        return [f"{pad}{name}* {var} = {self._new_block_c(name)};", f"{pad}*{var} = {slot};"]

    # ---------- la familia de funciones: armar, soltar y copiar ----------
    # {T}_new, {T}_free y {T}_clone reciben y devuelven un valor (lo que diga
    # _compound_c_type), así que quien las llama con un valor no cambia entre
    # una representación y la otra. Las que trabajan sobre un lugar
    # ({T}_free_fields, {T}_detach_fields) reciben siempre su dirección. El
    # cuerpo de las tres es el mismo en los dos casos: usa `self` o `copy`, la
    # dirección del valor, que acá es un bloque o una variable local.

    def _ctor_def_c(self, name, fn, params, sets, zero=False):
        """The function `fn(params)` that builds a value of `name`; `sets` are
        the lines that fill `self`. With `zero`, the by-value value starts at
        zero (an enum: the bytes of the other variants)."""
        if self._compound_by_value(name):
            init = " = {0}" if zero else ""
            start, result = f"    {name} value{init};\n    {name}* self = &value;\n", "value"
        else:
            start, result = f"    {name}* self = ({name}*){self._new_block_c(name)};\n", "self"
        return (f"static {self._compound_c_type(name)} {fn}({params}) {{\n"
                + start + sets + f"    return {result};\n}}")

    def _free_proto_c(self, name):
        arg = "value" if self._compound_by_value(name) else "self"
        return f"static void {name}_free({self._compound_c_type(name)} {arg})"

    def _free_def_c(self, name, body):
        """{T}_free y {T}_free_erased (la firma void(*)(void*) que pide
        TaskContext.free_retval, sin castear punteros a función, que es UB).
        `body` suelta lo que cuelga de `self`; el bloque, si hay, va al final."""
        if self._compound_by_value(name):
            # vacío: los campos en cero o un tag sin variante, nada que soltar
            start, end = f"    {name}* self = &value;\n    (void)self;\n", ""
            erased = f"*({name}*)self"
        else:
            start = f"    if ({self._compound_is_empty_c('self')}) return;\n"
            end = "    scar_blk_release(self);\n"
            erased = f"({name}*)self"
        return (f"{self._free_proto_c(name)} {{\n" + start + body + end + "}\n"
                f"static void {name}_free_erased(void* self) {{\n"
                f"    {name}_free({erased});\n"
                f"}}")

    def _clone_proto_c(self, name):
        c_ty = self._compound_c_type(name)
        return f"static {c_ty} {name}_clone({c_ty} src)"

    def _clone_def_c(self, name, body):
        """{T}_clone: la copia empieza como los mismos bits que `src`, y `body`
        le da a `copy` (su dirección) lo suyo propio."""
        if self._compound_by_value(name):
            start = f"    {name} value = src;\n    {name}* copy = &value;\n    (void)copy;\n"
            result = "value"
        else:
            start = f"    {name}* copy = {self._new_block_c(name)};\n    *copy = *src;\n"
            result = "copy"
        return f"{self._clone_proto_c(name)} {{\n" + start + body + f"    return {result};\n}}"

    def _clone_into_slot_lines(self, name, dst, src, pad):
        """Las líneas que dejan en la casilla `dst` una copia propia del
        compuesto de la casilla `src`. Con puntero, {T}_clone devuelve un
        bloque: se pasa a la casilla y el bloque vacío se suelta."""
        copy = f"{name}_clone({self._slot_value_c(name, src)})"
        if self._compound_by_value(name):
            return [f"{pad}{dst} = {copy};"]
        return [f"{pad}{name}* __c = {copy};",
                f"{pad}{dst} = *__c;",
                f"{pad}scar_blk_release(__c);"]
