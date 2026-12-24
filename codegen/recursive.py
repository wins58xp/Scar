"""Tipos recursivos (2.7, pieza 1): soltar, copiar y sacar de la arena sin
recursión.

Un struct es recursivo si, siguiendo los tipos de sus campos (también adentro
de Option, Result, Vec y Map), se llega de vuelta a él: `struct Nodo { sig:
Option<Nodo> }`, `struct Arbol { hijos: Vec<Arbol> }`, o `A` -> `B` -> `A`. Un
valor de un tipo así puede ser tan profundo como el programa quiera (una lista
de un millón de nodos), así que {T}_free, {T}_clone y {T}_detach_fields no se
pueden llamar a sí mismos: agotarían la pila y el programa caería sin mensaje
(por eso es iterativo, sin techo de profundidad).

En vez de llamarse, usan una lista de pendientes (ScarPend, una pila en el heap
que crece sola): cada paso suelta o copia lo que no es recursivo en el momento y
anota lo recursivo para después. Lo que contiene a lo anotado (el buffer de un
Vec, la tabla de un Map) se anota antes, así se suelta después de su contenido.

Un enum es recursivo igual (2.7, pieza 2, paso 2c): `enum Expr { Num(i32)
Suma(Expr, Expr) }`, o un enum y un struct que se nombran entre sí. Sus
funciones son las mismas, con un switch por variante en vez de recorrer
campos: solo se tocan los datos de la variante activa.

Solo los structs y enums recursivos usan esto. Para los demás el C no cambia.
"""

from types_ import T_I32, T_STR as T_STR_
from prelude import TAG_SOME_OK, TAG_NONE_ERR
from types_ import VEC_MARK, MAP_MARK


class Recursive:

    # ---------- cuáles son recursivos ----------
    def _structs_in(self, ty, out):
        """Los structs y enums que nombra `ty`, también adentro de Option,
        Result, Vec y Map. Chan y Shared no: son referencias compartidas, no una
        dueña."""
        if ty is None:
            return
        if ty.name in self.structs or ty.name in self.enums:
            out.add(ty.name)
            return
        if ty.name in ("Option", "Result", VEC_MARK, MAP_MARK):
            for a in ty.args:
                self._structs_in(a, out)

    def _recursive_structs(self):
        """Los structs que están en un ciclo de tipos (componentes fuertemente
        conexas del grafo struct -> structs de sus campos, con un nodo que se
        apunta a sí mismo incluido). Se calcula una vez, con todos los structs
        ya registrados."""
        key = (len(self.structs), len(self.enums))
        cache = getattr(self, "_rec_cache", None)
        if cache is not None and cache[0] == key:
            return cache[1]
        neighbors = {}
        for name, fields in self.structs.items():
            s = set()
            for fty in fields.values():
                self._structs_in(fty, s)
            neighbors[name] = sorted(s)
        for name, variants in self.enums.items():
            # un enum: los tipos de los datos de todas sus variantes (2c)
            s = set()
            for _, kinds in variants:
                for t in kinds:
                    self._structs_in(t, s)
            neighbors[name] = sorted(s)
        # Tarjan, iterativo (un programa puede tener muchos structs)
        index, under, in_stack, stack, rec = {}, {}, set(), [], set()
        counter = [0]
        for root in list(self.structs) + list(self.enums):
            if root in index:
                continue
            work = [(root, 0)]
            while work:
                v, i = work.pop()
                if i == 0:
                    index[v] = under[v] = counter[0]
                    counter[0] += 1
                    stack.append(v)
                    in_stack.add(v)
                child_nodes = neighbors.get(v, [])
                if i < len(child_nodes):
                    work.append((v, i + 1))
                    w = child_nodes[i]
                    if w not in index:
                        work.append((w, 0))
                    elif w in in_stack:
                        under[v] = min(under[v], index[w])
                    continue
                for w in child_nodes:
                    if w in in_stack and index[w] > index[v]:
                        under[v] = min(under[v], under[w])
                if under[v] == index[v]:
                    comp = []
                    while True:
                        w = stack.pop()
                        in_stack.discard(w)
                        comp.append(w)
                        if w == v:
                            break
                    if len(comp) > 1 or v in neighbors.get(v, []):
                        rec.update(comp)
                if work:
                    parent = work[-1][0]
                    under[parent] = min(under[parent], under[v])
        self._rec_cache = (key, rec)
        return rec

    def _is_recursive(self, name):
        return name in self._recursive_structs()

    def _reaches_recursive(self, ty):
        """True si un valor de `ty` puede contener un struct recursivo."""
        s = set()
        self._structs_in(ty, s)
        return bool(s & self._recursive_structs())

    def _rec_members(self, name, members, var, lines_of):
        """Las líneas que tocan lo que posee `var` (un {name}*): los campos de
        un struct, o, en un enum (2c), un switch con los datos de la variante
        activa (_switch_by_variant). `lines_of(tipo, lugar, pad)`."""
        if name in self.enums:
            return self._switch_by_variant(name, members, var, lines_of)
        lines = []
        for fname, fty in members.items():
            lines += lines_of(fty, self._field_at_c(var, fname), "    ")
        return "\n".join(lines) + "\n" if lines else ""

    # ---------- el runtime: la lista de pendientes ----------
    def _pend_runtime(self):
        """La lista de pendientes y los prototipos de las funciones de cada
        struct recursivo. Va antes de las funciones de los structs."""
        rec = [n for n in list(self.structs) + list(self.enums) if self._is_recursive(n)]
        protos = []
        for n in rec:
            protos += [
                f"static void {n}_nodo_pend(void* p, ScarPend* s);",
                f"static void {n}_campos_pend({n}* self, ScarPend* s);",
                f"static void {n}_campos_pend_v(void* p, ScarPend* s);",
                f"static void {n}_clone_nodo_pc(void* d, void* p, ScarPendC* s);",
                f"static void {n}_clone_campos_pc({n}* copy, {n}* src, ScarPendC* s);",
                f"static void {n}_clone_campos_pc_v(void* d, void* p, ScarPendC* s);",
                f"static void {n}_detach_nodo_pd(void* d, ScarPendD* s);",
                f"static void {n}_detach_campos_pd({n}* self, ScarPendD* s);",
                f"static void {n}_detach_campos_pd_v(void* d, ScarPendD* s);",
            ]
        return (
            "/* Recursive types (2.7): release, copy and take out of the arena with a list\n"
            "   of pending items instead of recursive calls, so the depth of a\n"
            "   value (a list of a million nodes) has no ceiling. */\n"
            "#define SCAR_PEND_LOCAL 64\n"
            "static void scar_pend_out_of_memory(void) {\n"
            '    fputs(SCAR_TR("[PANIC] out of memory to release or copy a recursive value\\n", "[PANIC] sin memoria para soltar o copiar un valor recursivo\\n"), stderr);\n'
            "    exit(1);\n"
            "}\n"
            "static void* scar_pend_grow(void* v, void* local, size_t* cap, size_t n, size_t size) {\n"
            "    size_t nc = *cap * 2;\n"
            "    void* nv = malloc(nc * size);\n"
            "    if (!nv) scar_pend_out_of_memory();\n"
            "    memcpy(nv, v, n * size);\n"
            "    if (v != local) free(v);\n"
            "    *cap = nc;\n"
            "    return nv;\n"
            "}\n"
            "typedef struct ScarPend ScarPend;\n"
            "typedef void (*ScarPendFn)(void*, ScarPend*);\n"
            "typedef struct { void* p; ScarPendFn f; } ScarPendItem;\n"
            "struct ScarPend { ScarPendItem* v; size_t n, cap; ScarPendItem local[SCAR_PEND_LOCAL]; };\n"
            "#define SCAR_PEND_INIT(s) ScarPend s; s.v = s.local; s.n = 0; s.cap = SCAR_PEND_LOCAL\n"
            "static inline void scar_pend_push(ScarPend* s, void* p, ScarPendFn f) {\n"
            "    if (s->n == s->cap) s->v = scar_pend_grow(s->v, s->local, &s->cap, s->n, sizeof(ScarPendItem));\n"
            "    s->v[s->n].p = p;\n"
            "    s->v[s->n].f = f;\n"
            "    s->n++;\n"
            "}\n"
            "static void scar_pend_run(ScarPend* s) {\n"
            "    while (s->n) {\n"
            "        ScarPendItem it = s->v[--s->n];\n"
            "        it.f(it.p, s);\n"
            "    }\n"
            "    if (s->v != s->local) free(s->v);\n"
            "}\n"
            "static __attribute__((unused)) void scar_pend_vbuf(void* p, ScarPend* s) { (void)s; scar_vbuf_release(p); }\n"
            "static __attribute__((unused)) void scar_pend_free(void* p, ScarPend* s) { (void)s; free(p); }\n"
            "typedef struct ScarPendC ScarPendC;\n"
            "typedef void (*ScarPendCFn)(void*, void*, ScarPendC*);\n"
            "typedef struct { void* d; void* p; ScarPendCFn f; } ScarPendCItem;\n"
            "struct ScarPendC { ScarPendCItem* v; size_t n, cap; ScarPendCItem local[SCAR_PEND_LOCAL]; };\n"
            "#define SCAR_PENDC_INIT(s) ScarPendC s; s.v = s.local; s.n = 0; s.cap = SCAR_PEND_LOCAL\n"
            "static inline void scar_pendc_push(ScarPendC* s, void* d, void* p, ScarPendCFn f) {\n"
            "    if (s->n == s->cap) s->v = scar_pend_grow(s->v, s->local, &s->cap, s->n, sizeof(ScarPendCItem));\n"
            "    s->v[s->n].d = d;\n"
            "    s->v[s->n].p = p;\n"
            "    s->v[s->n].f = f;\n"
            "    s->n++;\n"
            "}\n"
            "static void scar_pendc_run(ScarPendC* s) {\n"
            "    while (s->n) {\n"
            "        ScarPendCItem it = s->v[--s->n];\n"
            "        it.f(it.d, it.p, s);\n"
            "    }\n"
            "    if (s->v != s->local) free(s->v);\n"
            "}\n"
            "typedef struct ScarPendD ScarPendD;\n"
            "typedef void (*ScarPendDFn)(void*, ScarPendD*);\n"
            "typedef struct { void* d; ScarPendDFn f; } ScarPendDItem;\n"
            "struct ScarPendD { ScarPendDItem* v; size_t n, cap; ScarPendDItem local[SCAR_PEND_LOCAL]; };\n"
            "#define SCAR_PENDD_INIT(s) ScarPendD s; s.v = s.local; s.n = 0; s.cap = SCAR_PEND_LOCAL\n"
            "static inline void scar_pendd_push(ScarPendD* s, void* d, ScarPendDFn f) {\n"
            "    if (s->n == s->cap) s->v = scar_pend_grow(s->v, s->local, &s->cap, s->n, sizeof(ScarPendDItem));\n"
            "    s->v[s->n].d = d;\n"
            "    s->v[s->n].f = f;\n"
            "    s->n++;\n"
            "}\n"
            "static void scar_pendd_run(ScarPendD* s) {\n"
            "    while (s->n) {\n"
            "        ScarPendDItem it = s->v[--s->n];\n"
            "        it.f(it.d, s);\n"
            "    }\n"
            "    if (s->v != s->local) free(s->v);\n"
            "}\n"
            "typedef struct ScarPendF ScarPendF;\n"
            "typedef void (*ScarPendFFn)(void*, ScarPendF*);\n"
            "/* k: 0 fixed text, 1 owned text (released after appending it), 2 value */\n"
            "typedef struct { int k; const char* t; void* p; ScarPendFFn f; } ScarPendFItem;\n"
            "struct ScarPendF { ScarPendFItem* v; size_t n, cap; ScarPendFItem local[SCAR_PEND_LOCAL]; };\n"
            "#define SCAR_PENDF_INIT(s) ScarPendF s; s.v = s.local; s.n = 0; s.cap = SCAR_PEND_LOCAL\n"
            "static inline void scar_pendf_push(ScarPendF* s, int k, const char* t, void* p, ScarPendFFn f) {\n"
            "    if (s->n == s->cap) s->v = scar_pend_grow(s->v, s->local, &s->cap, s->n, sizeof(ScarPendFItem));\n"
            "    s->v[s->n].k = k;\n"
            "    s->v[s->n].t = t;\n"
            "    s->v[s->n].p = p;\n"
            "    s->v[s->n].f = f;\n"
            "    s->n++;\n"
            "}\n"
            "#define SCAR_PENDF_TXT(s, t) scar_pendf_push((s), 0, (t), NULL, NULL)\n"
            "#define SCAR_PENDF_OWN(s, t) scar_pendf_push((s), 1, (t), NULL, NULL)\n"
            "#define SCAR_PENDF_VAL(s, p, f) scar_pendf_push((s), 2, NULL, (p), (f))\n"
            "static char* scar_pendf_run(ScarPendF* s) {\n"
            "    ScarSb sb = {0};\n"
            "    while (s->n) {\n"
            "        ScarPendFItem it = s->v[--s->n];\n"
            "        if (it.k == 2) {\n"
            "            it.f(it.p, s);\n"
            "        } else {\n"
            "            scar_sb_add(&sb, it.t);\n"
            "            if (it.k == 1) scar_free((char*)it.t);\n"
            "        }\n"
            "    }\n"
            "    if (s->v != s->local) free(s->v);\n"
            "    return scar_sb_end(&sb);\n"
            "}\n"
            + "\n".join(protos)
        )

    def _elem_c(self, ty):
        """El tipo de C de un elemento guardado por valor (en un Vec): un struct
        va entero, no su puntero."""
        return ty.name if self._is_compound(ty.name) else self.c_type(ty)

    # ---------- soltar ----------
    def _pend_slot_fn(self, ty):
        """Una función `void f(void* p, ScarPend* s)` que suelta (anotando lo
        recursivo) el valor de tipo `ty` guardado por valor en *p. Para un
        struct recursivo, su {T}_campos_pend_v."""
        if self._is_compound(ty.name) and self._is_recursive(ty.name):
            return f"{ty.name}_campos_pend_v"
        table = self.__dict__.setdefault("_pend_slot_fns", {})
        c_t = self._elem_c(ty)
        key = ("free", c_t)
        if key in table:
            return table[key]
        name = f"scar_pend_slot_{len(table)}"
        table[key] = name
        body = self._pend_lines(ty, f"(*({c_t}*)p)", "    ")
        self._pend_extra_protos.append(f"static void {name}(void* p, ScarPend* s);")
        self._pend_extra_defs.append(
            f"static void {name}(void* p, ScarPend* s) {{\n"
            + ("\n".join(body) + "\n" if body else "    (void)p; (void)s;\n") + "}")
        return name

    def _pend_lines(self, ty, lv, pad):
        """Líneas que sueltan el valor `lv` de tipo `ty` (propio de quien lo
        guarda): lo no recursivo en el momento, lo recursivo anotado en `s`."""
        if not self._reaches_recursive(ty):
            return self._free_owner_lines(ty, lv, pad)
        if self._is_compound(ty.name):
            return [f"{pad}if ({self._compound_present_c(lv)}) scar_pend_push(s, {lv}, {ty.name}_nodo_pend);"]
        if ty.name in ("Option", "Result"):
            inner = ty.args[0] if ty.args else T_I32
            sub = self._pend_lines(inner, self._payload_c(f"({lv})"), pad + "    ")
            lines = [f"{pad}if (({lv}).tag == {TAG_SOME_OK}) {{"] + sub + [f"{pad}}}"]
            if ty.name == "Result":
                # the message of an Err (by the tag, like in an enum)
                lines[-1:] = [f"{pad}}} else {{",
                              f"{pad}    scar_free((char*){self._err_c(f'({lv})')});", f"{pad}}}"]
            return lines
        if ty.name == VEC_MARK:
            inner = ty.args[0] if ty.args else T_I32
            i = self._new_tmp()
            slot = self._pend_slot_fn(inner)
            # cap == 0: sin buffer, o un pedazo de un buffer ajeno (como scar_vec_free)
            return [
                f"{pad}if (({lv}).cap != 0) {{",
                f"{pad}    scar_pend_push(s, ({lv}).data, scar_pend_vbuf);",
                f"{pad}    for (int32_t {i} = ({lv}).len - 1; {i} >= 0; {i}--) "
                f"scar_pend_push(s, &({lv}).data[{i}], {slot});",
                f"{pad}}}",
            ]
        if ty.name == MAP_MARK:
            key_ty = ty.args[0] if ty.args else T_I32
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            i = self._new_tmp()
            e = f"({lv})->entries[{i}]"
            lines = [
                f"{pad}if ({lv}) {{",
                f"{pad}    scar_pend_push(s, {lv}, scar_pend_free);",
                f"{pad}    scar_pend_push(s, ({lv})->entries, scar_pend_free);",
                f"{pad}    for (int32_t {i} = 0; {i} < ({lv})->cap; {i}++) {{",
                f"{pad}        if ({e}.state != 1) continue;",
            ]
            if key_ty.name == "str":
                lines.append(f"{pad}        scar_free((char*){e}.key);")
            if self._is_compound(val_ty.name):
                lines.append(f"{pad}        if ({e}.value) scar_pend_push(s, {e}.value, {val_ty.name}_nodo_pend);")
            else:
                lines.append(f"{pad}        scar_pend_push(s, &{e}.value, {self._pend_slot_fn(val_ty)});")
            lines += [f"{pad}    }}", f"{pad}}}"]
            return lines
        return self._free_owner_lines(ty, lv, pad)

    def _gen_struct_free_recursive(self, name, fields):
        """{T}_free, {T}_free_fields y {T}_free_heap_fields de un struct
        recursivo, con la lista de pendientes."""
        body = self._rec_members(name, fields, "self", self._pend_lines)
        free_fn = (
            f"static void {name}_campos_pend({name}* self, ScarPend* s) {{\n"
            + body
            + "    (void)self; (void)s;\n"
            f"}}\n"
            f"static void {name}_campos_pend_v(void* p, ScarPend* s) {{\n"
            f"    {name}_campos_pend(({name}*)p, s);\n"
            f"}}\n"
            # el bloque se anota primero: se suelta después de lo que cuelga de él
            f"static void {name}_nodo_pend(void* p, ScarPend* s) {{\n"
            f"    {name}* self = ({name}*)p;\n"
            f"    {name}_campos_pend(self, s);\n"
            f"    scar_blk_release(self);\n"
            f"}}\n"
            f"static void {name}_free({name}* self) {{\n"
            f"    if ({self._compound_is_empty_c('self')}) return;\n"
            f"    SCAR_PEND_INIT(s);\n"
            f"    {name}_nodo_pend(self, &s);\n"
            f"    scar_pend_run(&s);\n"
            f"}}\n"
            f"static void {name}_free_erased(void* self) {{\n"
            f"    {name}_free(({name}*)self);\n"
            f"}}"
        )
        free_fields_fn = (
            f"static void {name}_free_fields({name}* self) {{\n"
            f"    SCAR_PEND_INIT(s);\n"
            f"    {name}_campos_pend(self, &s);\n"
            f"    scar_pend_run(&s);\n"
            f"}}\n"
            f"static void {name}_free_heap_fields({name}* self) {{\n"
            f"    {name}_free_fields(self);\n"
            f"}}"
        )
        return free_fn, free_fields_fn

    # ---------- copiar ----------
    def _pc_slot_fn(self, ty):
        """`void f(void* d, void* p, ScarPendC* s)`: *d ya tiene una copia cruda
        de *p (memcpy); esto le da copias propias de lo que posee."""
        if self._is_compound(ty.name) and self._is_recursive(ty.name):
            return f"{ty.name}_clone_campos_pc_v"
        table = self.__dict__.setdefault("_pend_slot_fns", {})
        c_t = self._elem_c(ty)
        key = ("clone", c_t)
        if key in table:
            return table[key]
        name = f"scar_pendc_slot_{len(table)}"
        table[key] = name
        body = self._pc_lines(ty, f"(*({c_t}*)d)", f"(*({c_t}*)p)", "    ")
        self._pend_extra_protos.append(f"static void {name}(void* d, void* p, ScarPendC* s);")
        self._pend_extra_defs.append(
            f"static void {name}(void* d, void* p, ScarPendC* s) {{\n"
            + ("\n".join(body) + "\n" if body else "    (void)d; (void)p; (void)s;\n") + "}")
        return name

    def _pc_lines(self, ty, dl, sl, pad):
        """Líneas que dejan en `dl` (que ya tiene los bits de `sl`) una copia
        propia del valor `sl` de tipo `ty`: lo no recursivo en el momento, lo
        recursivo anotado."""
        if not self._reaches_recursive(ty):
            if ty.name == "str":
                self.needs_str_concat = True
                return [f'{pad}{dl} = scar_str_concat({sl}, "");']
            if self._needs_clone(ty) or ty.name in (VEC_MARK, MAP_MARK):
                return [f"{pad}{dl} = {self._clone_value_expr(ty, sl)};"]
            return []
        if self._is_compound(ty.name):
            return [f"{pad}if ({self._compound_present_c(sl)}) "
                    f"scar_pendc_push(s, &{dl}, {sl}, {ty.name}_clone_nodo_pc);"]
        if ty.name in ("Option", "Result"):
            inner = ty.args[0] if ty.args else T_I32
            sub = self._pc_lines(inner, self._payload_c(f"({dl})"), self._payload_c(f"({sl})"), pad + "    ")
            lines = [f"{pad}if (({sl}).tag == {TAG_SOME_OK}) {{"] + sub + [f"{pad}}}"]
            if ty.name == "Result":
                self.needs_str_concat = True
                lines[-1:] = [f"{pad}}} else if ({self._err_c(f'({sl})')}) {{",
                               f'{pad}    {self._err_c(f"({dl})")} = scar_str_concat({self._err_c(f"({sl})")}, "");',
                               f"{pad}}}"]
            return lines
        if ty.name == VEC_MARK:
            inner = ty.args[0] if ty.args else T_I32
            ec = self._elem_c(inner)
            i = self._new_tmp()
            u = self._new_tmp()
            slot = self._pc_slot_fn(inner)
            return [
                f"{pad}({dl}).cap = 0;",
                f"{pad}({dl}).data = NULL;",
                f"{pad}if (({sl}).len) {{",
                f"{pad}    size_t {u};",
                f"{pad}    ({dl}).data = scar_vbuf_get(sizeof({ec}) * (size_t)({sl}).len, &{u});",
                f"{pad}    ({dl}).cap = (int32_t)({u} / sizeof({ec}));",
                f"{pad}    memcpy(({dl}).data, ({sl}).data, sizeof({ec}) * (size_t)({sl}).len);",
                f"{pad}    for (int32_t {i} = 0; {i} < ({sl}).len; {i}++) "
                f"scar_pendc_push(s, &({dl}).data[{i}], &({sl}).data[{i}], {slot});",
                f"{pad}}}",
            ]
        if ty.name == MAP_MARK:
            key_ty = ty.args[0] if ty.args else T_I32
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            i = self._new_tmp()
            e = f"({dl})->entries[{i}]"
            se = f"({sl})->entries[{i}]"
            # La tabla se copia tal cual (misma capacidad y mismos lugares, así
            # el orden es el mismo que el del original); después cada entrada
            # ocupada recibe copias propias de su clave y su valor.
            lines = [
                f"{pad}if ({sl}) {{",
                f"{pad}    {dl} = malloc(sizeof(*({sl})));",
                f"{pad}    if (!{dl}) scar_pend_out_of_memory();",
                f"{pad}    *({dl}) = *({sl});",
                f"{pad}    ({dl})->entries = malloc(sizeof(*({sl})->entries) * (size_t)({sl})->cap);",
                f"{pad}    if (!({dl})->entries) scar_pend_out_of_memory();",
                f"{pad}    memcpy(({dl})->entries, ({sl})->entries, sizeof(*({sl})->entries) * (size_t)({sl})->cap);",
                f"{pad}    for (int32_t {i} = 0; {i} < ({sl})->cap; {i}++) {{",
                f"{pad}        if ({se}.state != 1) continue;",
            ]
            if key_ty.name == "str":
                self.needs_str_concat = True
                lines.append(f'{pad}        {e}.key = scar_str_concat({se}.key, "");')
            lines += self._pc_lines(val_ty, f"{e}.value", f"{se}.value", pad + "        ")
            lines += [f"{pad}    }}", f"{pad}}}"]
            return lines
        return [f"{pad}{dl} = {self._clone_value_expr(ty, sl)};"]

    def _struct_clone_recursive(self, name, fields):
        # `copy` empezó como *src: el tag de la copia es el del original
        body = self._rec_members(
            name, fields, "copy",
            lambda t, lv, pad: self._pc_lines(t, lv, "src" + lv[len("copy"):], pad))
        return (
            f"static void {name}_clone_campos_pc({name}* copy, {name}* src, ScarPendC* s) {{\n"
            + body
            + "    (void)copy; (void)src; (void)s;\n"
            f"}}\n"
            f"static void {name}_clone_campos_pc_v(void* d, void* p, ScarPendC* s) {{\n"
            f"    {name}_clone_campos_pc(({name}*)d, ({name}*)p, s);\n"
            f"}}\n"
            f"static void {name}_clone_nodo_pc(void* d, void* p, ScarPendC* s) {{\n"
            f"    {name}* src = ({name}*)p;\n"
            f"    {name}* copy = {self._new_block_c(name)};\n"
            f"    *copy = *src;\n"
            f"    *({name}**)d = copy;\n"
            f"    {name}_clone_campos_pc(copy, src, s);\n"
            f"}}\n"
            f"static {name}* {name}_clone({name}* src) {{\n"
            f"    {name}* out = NULL;\n"
            f"    SCAR_PENDC_INIT(s);\n"
            f"    {name}_clone_nodo_pc(&out, src, &s);\n"
            f"    scar_pendc_run(&s);\n"
            f"    return out;\n"
            f"}}"
        )

    # ---------- sacar de la arena ----------
    def _pd_slot_fn(self, ty):
        if self._is_compound(ty.name) and self._is_recursive(ty.name):
            return f"{ty.name}_detach_campos_pd_v"
        table = self.__dict__.setdefault("_pend_slot_fns", {})
        c_t = self._elem_c(ty)
        key = ("detach", c_t)
        if key in table:
            return table[key]
        name = f"scar_pendd_slot_{len(table)}"
        table[key] = name
        body = self._pd_lines(ty, f"(*({c_t}*)d)", "    ")
        self._pend_extra_protos.append(f"static void {name}(void* d, ScarPendD* s);")
        self._pend_extra_defs.append(
            f"static void {name}(void* d, ScarPendD* s) {{\n"
            + ("\n".join(body) + "\n" if body else "    (void)d; (void)s;\n") + "}")
        return name

    def _pd_lines(self, ty, lv, pad):
        """Como _detach_lines, pero lo recursivo se anota en vez de seguirlo."""
        if not self._reaches_recursive(ty):
            return self._detach_lines(ty, lv, pad)
        if self._is_compound(ty.name):
            return [f"{pad}if ({self._compound_present_c(lv)}) "
                    f"scar_pendd_push(s, &{lv}, {ty.name}_detach_nodo_pd);"]
        if ty.name in ("Option", "Result"):
            inner = ty.args[0] if ty.args else T_I32
            sub = self._pd_lines(inner, self._payload_c(f"({lv})"), pad + "    ")
            return [f"{pad}if (({lv}).tag == {TAG_SOME_OK}) {{"] + sub + [f"{pad}}}"] if sub else []
        if ty.name == VEC_MARK:
            inner = ty.args[0] if ty.args else T_I32
            i = self._new_tmp()
            return [f"{pad}for (int32_t {i} = 0; {i} < ({lv}).len; {i}++) "
                    f"scar_pendd_push(s, &({lv}).data[{i}], {self._pd_slot_fn(inner)});"]
        if ty.name == MAP_MARK:
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            i = self._new_tmp()
            e = f"({lv})->entries[{i}]"
            return [f"{pad}if ({lv}) for (int32_t {i} = 0; {i} < ({lv})->cap; {i}++) "
                    f"if ({e}.state == 1) scar_pendd_push(s, &{e}.value, {self._pd_slot_fn(val_ty)});"]
        return self._detach_lines(ty, lv, pad)

    def _struct_detach_recursive(self, name, fields):
        """{T}_moveout y {T}_detach_fields de un struct recursivo: lo mismo que
        gen_struct_deepcopy, con la lista de pendientes."""
        body = self._rec_members(name, fields, "self", self._pd_lines)
        return (
            f"static void {name}_detach_campos_pd({name}* self, ScarPendD* s) {{\n"
            + body
            + "    (void)self; (void)s;\n"
            f"}}\n"
            f"static void {name}_detach_campos_pd_v(void* d, ScarPendD* s) {{\n"
            f"    {name}_detach_campos_pd(({name}*)d, s);\n"
            f"}}\n"
            # d es el lugar donde está el puntero: si el bloque es de la arena, se
            # pasa al heap y el lugar apunta a la copia
            f"static void {name}_detach_nodo_pd(void* d, ScarPendD* s) {{\n"
            f"    {name}* src = *({name}**)d;\n"
            f"    {name}* dst = src;\n"
            f"    if (!scar_blk_is_heap(src)) {{\n"
            f"        dst = {self._new_block_c(name)};\n"
            f"        *dst = *src;\n"
            f"        *({name}**)d = dst;\n"
            f"    }}\n"
            f"    {name}_detach_campos_pd(dst, s);\n"
            f"}}\n"
            f"static {name}* {name}_moveout({name}* src) {{\n"
            f"    {name}* out = src;\n"
            f"    SCAR_PENDD_INIT(s);\n"
            f"    {name}_detach_nodo_pd(&out, &s);\n"
            f"    scar_pendd_run(&s);\n"
            f"    return out;\n"
            f"}}\n"
            f"\n"
            f"static void {name}_detach_fields({name}* s) {{\n"
            f"    SCAR_PENDD_INIT(pd);\n"
            f"    {name}_detach_campos_pd(s, &pd);\n"
            f"    scar_pendd_run(&pd);\n"
            f"}}"
        )

    # ---------- imprimir ----------
    def _fmt_pend_lines(self, ty, lv, pad, is_pointer=False):
        """Líneas que anotan en `s` los pedazos del texto del valor `lv` de tipo
        `ty`, en orden inverso (es una pila). Lo no recursivo se formatea en el
        momento con _value_fmt (el mismo texto de siempre); lo recursivo se
        anota como valor. `es_puntero`: lv ya es la dirección de un struct
        guardado por valor (un elemento de Vec)."""
        if not self._reaches_recursive(ty):
            pre, post = [], []
            fmt, expr = self._value_fmt(ty, lv, pre, post)
            t = self._new_tmp()
            return ([f"{pad}{l}" for l in pre]
                    + [f'{pad}char* {t} = scar_aprintf("{fmt}", {expr});']
                    + [f"{pad}{l}" for l in post]
                    + [f"{pad}SCAR_PENDF_OWN(s, {t});"])
        if self._is_compound(ty.name):
            self._ensure_struct_fmt_helper(ty)  # el otro tipo del ciclo (A -> B -> A)
            return [f"{pad}SCAR_PENDF_VAL(s, {lv}, {ty.name}_fmt_pend);"]
        if ty.name in ("Option", "Result"):
            inner = ty.args[0] if ty.args else T_I32
            name = "Some" if ty.name == "Option" else "Ok"
            lines = [f"{pad}if (({lv}).tag == {TAG_SOME_OK}) {{",
                      f'{pad}    SCAR_PENDF_TXT(s, ")");']
            lines += self._fmt_pend_lines(inner, self._payload_c(f"({lv})"), pad + "    ")
            lines += [f'{pad}    SCAR_PENDF_TXT(s, "{name}(");', f"{pad}}} else {{"]
            if ty.name == "Option":
                lines.append(f'{pad}    SCAR_PENDF_TXT(s, "None");')
            else:
                pre, post = [], []
                fmt, expr = self._value_fmt(T_STR_, self._err_c(f"({lv})"), pre, post)
                t = self._new_tmp()
                lines += [f"{pad}    {l}" for l in pre]
                lines.append(f'{pad}    char* {t} = scar_aprintf("Err({fmt})", {expr});')
                lines += [f"{pad}    {l}" for l in post]
                lines.append(f"{pad}    SCAR_PENDF_OWN(s, {t});")
            lines.append(f"{pad}}}")
            return lines
        if ty.name == VEC_MARK:
            inner = ty.args[0] if ty.args else T_I32
            i = self._new_tmp()
            elem = (self._slot_value_c(inner.name, f"({lv}).data[{i}]") if self._is_compound(inner.name)
                    else f"({lv}).data[{i}]")
            lines = [f'{pad}SCAR_PENDF_TXT(s, "]");',
                      f"{pad}for (int32_t {i} = ({lv}).len - 1; {i} >= 0; {i}--) {{"]
            lines += self._fmt_pend_lines(inner, elem, pad + "    ")
            lines += [f'{pad}    if ({i} > 0) SCAR_PENDF_TXT(s, ", ");',
                       f"{pad}}}",
                       f'{pad}SCAR_PENDF_TXT(s, "[");']
            return lines
        if ty.name == MAP_MARK:
            key_ty = ty.args[0] if ty.args else T_I32
            val_ty = ty.args[1] if len(ty.args) > 1 else T_I32
            # el mismo orden que scar_fmt de un Map: el de inserción (campo orden)
            self._ensure_fmt_helper(ty)
            suffix = f"{key_ty.name}_{self._mangled_name(val_ty)}"
            o, n, i = self._new_tmp(), self._new_tmp(), self._new_tmp()
            e = f"{o}[{i}]"
            lines = [
                f"{pad}{{",
                f"{pad}    const __typeof__(*({lv})->entries)** {o} = malloc(sizeof(*{o}) * (size_t)(({lv})->count > 0 ? ({lv})->count : 1));",
                f"{pad}    if (!{o}) scar_pend_out_of_memory();",
                f"{pad}    int32_t {n} = 0;",
                f"{pad}    for (int32_t {i} = 0; {i} < ({lv})->cap; {i}++) {{",
                f"{pad}        if (({lv})->entries[{i}].state == 1) {o}[{n}++] = &({lv})->entries[{i}];",
                f"{pad}    }}",
                f"{pad}    qsort({o}, (size_t){n}, sizeof(*{o}), scar_map_cmp_{suffix});",
                f'{pad}    SCAR_PENDF_TXT(s, "}}");',
                f"{pad}    for (int32_t {i} = {n} - 1; {i} >= 0; {i}--) {{",
            ]
            lines += self._fmt_pend_lines(val_ty, f"{e}->value", pad + "        ")
            pre, post = [], []
            kfmt, kexpr = self._value_fmt(key_ty, f"{e}->key", pre, post)
            t = self._new_tmp()
            lines += [f"{pad}        {l}" for l in pre]
            lines.append(f'{pad}        char* {t} = scar_aprintf("{kfmt}: ", {kexpr});')
            lines += [f"{pad}        {l}" for l in post]
            lines += [f"{pad}        SCAR_PENDF_OWN(s, {t});",
                       f'{pad}        if ({i} > 0) SCAR_PENDF_TXT(s, ", ");',
                       f"{pad}    }}",
                       f'{pad}    SCAR_PENDF_TXT(s, "{{");',
                       f"{pad}    free({o});",
                       f"{pad}}}"]
            return lines
        pre, post = [], []
        fmt, expr = self._value_fmt(ty, lv, pre, post)
        t = self._new_tmp()
        return ([f"{pad}{l}" for l in pre]
                + [f'{pad}char* {t} = scar_aprintf("{fmt}", {expr});']
                + [f"{pad}{l}" for l in post]
                + [f"{pad}SCAR_PENDF_OWN(s, {t});"])

    def _fmt_struct_recursive(self, name):
        """scar_fmt_<T> de un struct recursivo: el mismo texto que el de
        siempre, `T(campo=valor, ...)`, armado con una pila de pedazos."""
        fields = self.structs[name]
        pieces_list = []  # en orden normal; se emiten al revés
        for j, (fname, fty) in enumerate(fields.items()):
            prefix = (", " if j else "") + f"{self.c_names_map.display(fname)}="
            pieces_list.append(("txt", prefix))
            pieces_list.append(("val", fname, fty))
        lines = [f'    SCAR_PENDF_TXT(s, ")");']
        for p in reversed(pieces_list):
            if p[0] == "txt":
                lines.append(f'    SCAR_PENDF_TXT(s, "{p[1]}");')
            else:
                lines += self._fmt_pend_lines(p[2], f"self->{p[1]}", "    ")
        lines.append(f'    SCAR_PENDF_TXT(s, "{self.c_names_map.display(name)}(");')
        self.fmt_protos.append(f"static void {name}_fmt_pend(void* p, ScarPendF* s);")
        self.fmt_protos.append(f"static char* scar_fmt_{name}({name}* v);")
        self.fmt_defs.append(
            f"static void {name}_fmt_pend(void* p, ScarPendF* s) {{\n"
            f"    {name}* self = ({name}*)p;\n"
            + "\n".join(lines) + "\n"
            f"}}\n"
            f"static char* scar_fmt_{name}({name}* v) {{\n"
            f"    SCAR_PENDF_INIT(s);\n"
            f"    SCAR_PENDF_VAL(&s, v, {name}_fmt_pend);\n"
            f"    return scar_pendf_run(&s);\n"
            f"}}")
        return name

    def _fmt_enum_recursive(self, name):
        """scar_fmt_<E> de un enum recursivo (2c): el mismo texto que
        _enum_fmt_helper, `Variante` o `Variante(d1, d2)`, armado con la pila
        de pedazos. Los pedazos se anotan al revés."""
        cases = []
        for idx, (var, kinds) in enumerate(self.enums[name]):
            pad = "        "
            if not kinds:
                lines = [f'{pad}SCAR_PENDF_TXT(s, "{var}");']
            else:
                lines = [f'{pad}SCAR_PENDF_TXT(s, ")");']
                for j in reversed(range(len(kinds))):
                    lines += self._fmt_pend_lines(kinds[j], f"self->u.v{idx}.d{j}", pad)
                    if j:
                        lines.append(f'{pad}SCAR_PENDF_TXT(s, ", ");')
                lines.append(f'{pad}SCAR_PENDF_TXT(s, "{var}(");')
            cases.append(f"    case {idx}: {{\n" + "\n".join(lines) + "\n        break;\n    }")
        self.fmt_protos.append(f"static void {name}_fmt_pend(void* p, ScarPendF* s);")
        self.fmt_protos.append(f"static char* scar_fmt_{name}({name}* v);")
        self.fmt_defs.append(
            f"static void {name}_fmt_pend(void* p, ScarPendF* s) {{\n"
            f"    {name}* self = ({name}*)p;\n"
            f"    switch (self->tag) {{\n"
            + "\n".join(cases) + "\n"
            f"    default:\n"
            f'        SCAR_PENDF_TXT(s, "?");\n'
            f"        break;\n"
            f"    }}\n"
            f"}}\n"
            f"static char* scar_fmt_{name}({name}* v) {{\n"
            f"    SCAR_PENDF_INIT(s);\n"
            f"    SCAR_PENDF_VAL(&s, v, {name}_fmt_pend);\n"
            f"    return scar_pendf_run(&s);\n"
            f"}}")
        return name
