"""Mixin Programa de Codegen (paso C6): el programa entero. generate() y
_generar arman el .c (runtime, tipos, structs, fns, main), más los structs de
usuario, la detección de recursión y lo que necesita main.
"""

from i18n import tr
import i18n
import os

from parser import FnDecl, Ident, Call, Node, child_nodes
from types_ import TypeAnn, T_I32, T_STR, UNSIGNED_TYPES, SMALL_SIGNED_TYPES
from prelude import TAG_SOME_OK

from . import runtime as runtime_c

from .common import (
    panic_c,
    _abs_min_max_helpers_c, _C_RESERVED_EXPORT, _chr_ord_helpers_c, CodegenError,
    literal_c, FN_MARK, _i64_helpers_c, _unsigned_helpers_c, _signed_helpers_c, MAP_MARK, _strc_marks, _PANIC_MAIN_C, _rand_runtime_c,
    _RE_USES_POOL, _shift_helpers_c, _STRC_C, _TEXT_UNCAPPED_C, _tls_runtime_c, _to_i32_helper_c,
    VEC_MARK, _live_runtime_c,
)
from .common import GPU_MARK, GPUVEC_MARK, RC_MARKS


# La etiqueta de ensamblador del símbolo real de una extern fn. gcc y clang
# definen __USER_LABEL_PREFIX__ ("" en Linux, "_" en macOS).
_C_SYMBOL = ("#define SCAR_SYMBOL_TXT2(x) #x\n"
              "#define SCAR_SYMBOL_TXT(x) SCAR_SYMBOL_TXT2(x)\n"
              "#define SCAR_SYMBOL(n) __asm__(SCAR_SYMBOL_TXT(__USER_LABEL_PREFIX__) n)")


def c_symbol(name):
    """El nombre de C con el que se declara y se llama una extern fn."""
    return f"scar_ext_{name}"


class ProgramGen:
    def _runtime_stack(self):
        panic = panic_c(self.has_tasks)
        text = runtime_c.template_text(
            "stack",
            PANIC=panic,
        )
        return text + "\n" + runtime_c.template_text("stack_arrays") if self.arrays else text

    def gen_struct(self, name, fields):
        field_lines = "\n".join(f"    {self.c_type(fty)} {fname};" for fname, fty in fields.items())
        # El typedef lo pone struct_fwd_decls antes (generate()): acá se
        # completa el tag con sus campos, así el nombre sirve como puntero desde
        # Option<Struct>/Map<K,Struct> sin importar el orden.
        typedef = f"struct {name} {{\n{field_lines}\n}};"
        if name in self.arrays:
            return self._gen_array_struct(name)
        ctor_params = ", ".join(f"{self.c_type(fty)} {fname}" for fname, fty in fields.items())
        ctor_sets = ("\n".join(f"    {self._field_at_c('self', fname)} = {fname};" for fname in fields)
                     + "\n")
        # Cada instancia es un bloque de heap que su dueña libera, con o sin
        # tasks (en la arena de la tarea, una tarea que crea
        # structs en un loop retenía todo hasta terminar).
        ctor = self._ctor_def_c(name, f"{name}_new", ctor_params, ctor_sets)
        # `deepcopy` es {name}_moveout + {name}_detach_fields (ver
        # gen_struct_deepcopy).
        deepcopy = self.gen_struct_deepcopy(name, fields)
        deepcopy_into = self.gen_struct_deepcopy_into(name, fields)
        # {name}_free: libera los campos que el struct posee (struct anidado,
        # str, Vec, Map; Option/Result/Chan abajo) y después el bloque con
        # scar_blk_release, que decide malloc o arena por el encabezado.
        # Todo campo str es dueño de su valor: la construcción y la asignación
        # copian lo que no es propio.
        nested_frees = [
            f"    {fty.name}_free(self->{fname});"
            for fname, fty in fields.items()
            if self._is_compound(fty.name)
        ] + [
            f"    scar_free((char*)self->{fname});"
            for fname, fty in fields.items()
            if fty.name == "str"
        ] + [
            # Nombre mangleado: con T/V=Chan<U>, .name es "Chan" a secas y no
            # coincidiría con la definición de scar_vec_free_*/scar_map_free_*.
            f"    scar_vec_free_{self._mangled_name(fty.args[0] if fty.args else T_I32)}(self->{fname});"
            for fname, fty in fields.items()
            if fty.name == VEC_MARK
        ] + [
            f"    scar_map_free_{(fty.args[0].name if fty.args else T_I32.name)}_"
            f"{self._mangled_name(fty.args[1] if len(fty.args) > 1 else T_I32)}(self->{fname});"
            for fname, fty in fields.items()
            if fty.name == MAP_MARK
        ]
        # Campos Option/Result/Chan que el struct posee: las mismas líneas que
        # liberan una variable dueña de ese tipo.
        for fname, fty in fields.items():
            if self._owned_compound_field(fty):
                nested_frees += self._free_owner_lines(fty, f"self->{fname}")
        # {name}_free(NULL) es un no-op: así un campo struct se puede vaciar
        # con NULL (_try_neutralize_extracted_field).
        free_fn = self._free_def_c(name, "\n".join(nested_frees) + "\n" if nested_frees else "")
        # {name}_free_fields: libera los campos pero no el bloque, para un
        # struct embebido por valor en otra memoria (un slot de un Vec). Sin
        # guard de NULL: siempre recibe la dirección de un slot.
        # {name}_free_heap_fields era la variante con tasks; desde B12
        # es igual y se conserva el nombre.
        heap_frees = nested_frees
        free_fields_fn = (
            f"static void {name}_free_fields({name}* self) {{\n"
            + ("\n".join(nested_frees) + "\n" if nested_frees else "")
            + f"}}\n"
            f"static void {name}_free_heap_fields({name}* self) {{\n"
            + ("\n".join(heap_frees) + "\n" if heap_frees else "")
            + f"}}"
        )
        return typedef, ctor, deepcopy, deepcopy_into, free_fn, free_fields_fn

    def _gpu_cards_c(self):
        """Lo que la tarjeta necesita de cada gpu fn que se lanza (gpu_launch.c, ScarGpulCard): su SPIR-V y,
        por cada comprobación, la llamada de C que da su panic."""
        out = []
        for name, shader in self._gpu_shaders.items():
            shown = literal_c(self.c_names_map.unprotect(name))
            if isinstance(shader, str):
                out.append(f"// it runs in the CPU: {shader}\nstatic __attribute__((unused)) ScarGpulCard scar_card_{name} = {{ .name = {shown} }};")
                continue
            rows = [", ".join(f"0x{w:x}" for w in shader.words[i:i + 12]) for i in range(0, len(shader.words), 12)]
            cases = "".join(
                f"        case {k}: scar_gpul.line = {line}; scar_gpul.file = {literal_c(file) if file else 'NULL'}; "
                f"(void){call}; return;\n" for k, (line, file, call) in enumerate(shader.sites))
            out.append(
                f"#if SCAR_GPU_VULKAN\n"
                f"static const uint32_t scar_spirv_{name}[] = {{\n    " + ",\n    ".join(rows) + "\n};\n"
                f"static void scar_blame_{name}(uint32_t site, uint32_t A, uint32_t B) {{\n"
                f"    (void)A; (void)B;\n    switch (site) {{\n{cases}        default: return;\n    }}\n}}\n"
                f"#endif\n"
                f"static __attribute__((unused)) ScarGpulCard scar_card_{name} = {{\n    .name = {shown},\n"
                f"#if SCAR_GPU_VULKAN\n"
                f"    .spirv = scar_spirv_{name}, .bytes = sizeof scar_spirv_{name}, .n_vecs = {shader.n_vecs}, "
                f".blame = scar_blame_{name},\n#endif\n}};")
        return "\n".join(out)

    def _const_tables_c(self):
        """Las tablas constantes (`const V: Array<i32, 4> = [...]`): un `static const` cada una."""
        out = []
        for name, d in self.tables.items():
            values = [self.gen_expr(e, {}, [], "") for e in d.expr.elems]
            rows = [", ".join(values[i:i + 16]) for i in range(0, len(values), 16)]
            out.append(f"__attribute__((unused)) static const {d.declared_type.name} {name} = {{ {{\n    "
                       + ",\n    ".join(rows) + "\n} };")
        return "\n".join(out)

    def _gen_array_struct(self, name):
        """Un Array<T, N> (arrays.py): un struct por valor con el arreglo adentro. No tiene nada que
        soltar ni que sacar de la arena (guarda números), así que su familia de funciones es la de un
        struct sin campos; en vez del constructor, {A}_at: el lugar v[i], con el rango revisado (menos
        en `--fast`, como el de un Vec)."""
        elem, n = self.arrays[name]
        c_elem = self.c_type(elem)
        at = (f"__attribute__((unused)) static inline {c_elem}* {name}_at({name}* self, int32_t index) {{\n"
              f"#ifndef SCAR_NO_INDEX_CHECK\n"
              f"    if (__builtin_expect(index < 0 || index >= {n}, 0)) {{\n"
              f'        {panic_c(self.has_tasks)}(SCAR_TR("index out of range: %d (length %d)", '
              f'"índice fuera de rango: %d (longitud %d)"), index, {n});\n'
              f"    }}\n"
              f"#endif\n"
              f"    return &self->data[index];\n"
              f"}}")
        nothing = (f"static void {name}_free_fields({name}* self) {{\n    (void)self;\n}}\n"
                   f"static void {name}_free_heap_fields({name}* self) {{\n    (void)self;\n}}")
        return (f"struct {name} {{\n    {c_elem} data[{n}];\n}};", at, self.gen_struct_deepcopy(name, {}), None,
                self._free_def_c(name, ""), nothing)

    def gen_struct_deepcopy(self, name, fields):
        """{name}_moveout y {name}_detach_fields (el nombre de la función quedó
        de cuando generaba {name}_deepcopy, que ya no existe).

        {name}_moveout saca de la arena lo que sale de una task (su valor de
        retorno). Es un movimiento: el original no se vuelve a usar (la arena
        se libera enseguida). Se decide bloque por bloque por el encabezado
        (B12): uno de malloc se queda donde está, uno de la arena se pasa a
        malloc. str, Vec y Map nunca están en la arena y cambian de dueño tal
        cual. {name}_detach_fields hace lo mismo con lo que cuelga del struct
        (anidados, y los structs dentro de un Vec<S> o Map<K,S> campo).
        Quien copia usa {name}_clone (_struct_clone_def).

        Un struct por valor no tiene bloque que sacar de la arena: solo
        {name}_detach_fields (lo que cuelga de él)."""
        moveout_fn = (
            f"static {name}* {name}_moveout({name}* src) {{\n"
            f"    {name}* dst = src;\n"
            f"    if (!scar_blk_is_heap(src)) {{\n"
            f"        dst = {self._new_block_c(name)};\n"
            f"        *dst = *src;\n"
            f"    }}\n"
            f"    {name}_detach_fields(dst);\n"
            f"    return dst;\n"
            f"}}"
        )
        det = []
        for fname, fty in fields.items():
            det += self._detach_lines(fty, f"s->{fname}", "    ")
        detach_fn = (f"static void {name}_detach_fields({name}* s) {{\n"
                     + ("\n".join(det) + "\n" if det else "    (void)s;\n") + "}")
        if self._compound_by_value(name):
            return detach_fn
        return moveout_fn + "\n\n" + detach_fn

    def _detach_lines(self, ty, lv, pad):
        """Líneas de C que sacan de la arena todo bloque de struct alcanzable
        desde `lv` de tipo `ty` (ver {T}_moveout). Vacío si `ty` no puede
        contener structs."""
        sname = None
        if self._is_compound(ty.name):
            sname = ty.name
        elif ty.name in self.generic_structs:
            sname = self._ensure_generic_struct_instance(ty.name, ty.args)
        if sname is not None:
            if self._compound_by_value(sname):
                # no hay bloque que sacar de la arena: solo lo que cuelga de él
                return [f"{pad}{sname}_detach_fields(&({lv}));"]
            return [f"{pad}if ({self._compound_present_c(lv)}) {lv} = {sname}_moveout({lv});"]
        if ty.name == VEC_MARK and ty.args:
            inner = ty.args[0]
            if self._is_compound(inner.name):
                i = self._new_tmp()
                return [f"{pad}for (int32_t {i} = 0; {i} < ({lv}).len; {i}++) "
                        f"{inner.name}_detach_fields(&({lv}).data[{i}]);"]
            return []
        if ty.name == MAP_MARK and len(ty.args) > 1:
            val = ty.args[1]
            if self._is_compound(val.name):
                i = self._new_tmp()
                e = f"({lv})->entries[{i}]"
                if self._compound_by_value(val.name):
                    # el valor está entero en la entrada: no hay bloque que sacar de
                    # la arena, solo lo que cuelga de él
                    return [f"{pad}if ({lv}) for (int32_t {i} = 0; {i} < ({lv})->cap; {i}++) "
                            f"if ({e}.state == 1) {val.name}_detach_fields(&{e}.value);"]
                return [f"{pad}if ({lv}) for (int32_t {i} = 0; {i} < ({lv})->cap; {i}++) "
                        f"if ({e}.state == 1 && {e}.value) {e}.value = {val.name}_moveout({e}.value);"]
            return []
        if ty.name in ("Option", "Result") and ty.args:
            sub = self._detach_lines(ty.args[0], self._payload_c(f"({lv})"), pad + "    ")
            if sub:
                return [f"{pad}if (({lv}).tag == {TAG_SOME_OK}) {{"] + sub + [f"{pad}}}"]
        return []

    def gen_struct_deepcopy_into(self, name, fields):
        """Retirada: scar_chan_send_<T> mueve el struct al nodo, no lo
        copia."""
        return None

    def _program_uses_builtin(self, name):
        """True si algún cuerpo llama al builtin `nombre` (una llamada que no es
        a una fn del usuario). Recorre el AST entero, sin depender del orden
        de generación."""
        # Pila explícita, no recursión: Python 3.12+ corta la recursión a través
        # de C a unos miles de niveles (50.000 sumandos, 3.000 else-if).
        seen = set()
        stack = [self.program.items]
        while stack:
            n = stack.pop()
            if isinstance(n, Node):
                if id(n) in seen:
                    continue
                seen.add(id(n))
                if (isinstance(n, Call) and isinstance(n.callee, Ident)
                        and n.callee.name == name and name not in self.fn_sigs):
                    return True
            elif not isinstance(n, (list, tuple, dict)):
                continue
            stack.extend(child_nodes(n))  # también dicts
        return False

    # ---------- SCAR como librería ----------
    def _validate_library(self, fns):
        exported = [d for d in fns if getattr(d, "exported", False)]
        if not exported:
            raise CodegenError(tr("a library needs at least one `export fn` (what can "
                               "be called from another language)",
                "una librería necesita al menos una `export fn` (lo que se "
                               "puede llamar desde otro lenguaje)"))
        if self._program_uses_builtin("arg"):
            raise CodegenError(tr("arg() makes no sense in a library: there is no command "
                               "line; whatever is needed goes as a parameter of the export fn",
                "arg() no tiene sentido en una librería: no hay línea de "
                               "comandos; lo que haga falta va como parámetro de la export fn"))
        seen = set()
        for d in exported:
            name = self.c_names_map.originals.get(d.name, d.name)
            if (name in _C_RESERVED_EXPORT or name.startswith("scar_")
                    or name.startswith("_")):
                raise CodegenError(tr(f"'{name}' cannot be exported with that name: it belongs to C, "
                                   f"to libc or to the SCAR runtime (scar_*); use another one",
                    f"'{name}' no se puede exportar con ese nombre: es de C, "
                                   f"de la libc o del runtime de SCAR (scar_*); usa otro"))
            seen.add(name)

    def _main_sig(self):
        """`int main(void)` salvo que el programa use arg()."""
        return "int main(int argc, char** argv)" if self.uses_arg else "int main(void)"

    def _main_arg_init(self):
        """Primera línea de main() si el programa usa arg(): argv sin el nombre
        del programa (arg(0) es el primer argumento, como en el intérprete)."""
        if not self.uses_arg:
            return ""
        return "    scar_argc_prog = argc - 1; scar_argv_prog = argv + 1;\n"

    def _arg_helper_c(self):
        """arg(i). Los punteros de argv viven hasta el final y nadie
        los escribe: las tasks los leen sin lock ni copia. Validación UTF-8
        estricta, la del decode('utf-8') del intérprete; un argumento
        inválido es un panic."""
        panic = panic_c(self.has_tasks)
        opt = self.c_type(TypeAnn("Option", [T_STR]))
        return runtime_c.template_text(
            "arg",
            OPT=str(opt),
            PANIC=str(panic),
        )

    def generate(self):
        try:
            return self._generate_all()
        except CodegenError as e:
            raise CodegenError(self.c_names_map.unprotect(str(e))) from None

    def _generate_all(self):
        """El archivo de C del programa, pasada por pasada: primero lo
        que decide qué hay que generar, después cada trozo de C, y al final el
        armado en el orden en que C los necesita."""
        fns, tasks = self._analysis_pass()
        (struct_ctors, struct_deepcopies, struct_deepcopy_intos,
         struct_frees, struct_fwd_decls, struct_free_fwd_decls, struct_deepcopy_fwd_decls,
         struct_deepcopy_into_fwd_decls, struct_free_fields_fwd_decls, struct_free_fields,
         struct_clones) = self._structs_pass()
        decls, extern_guarded_wrappers = self._declarations_pass(fns, tasks)
        (task_args_typedefs, task_thread_defs, injected_slots_typedefs, bodies,
         extern_result_wrappers) = self._bodies_pass(fns, tasks, decls)
        (fmt_f64_helper, repr_str_helper, map_hash_helpers, parse_int_core,
         builtin_int_helper, builtin_int64_helper) = self._runtime_format()
        (pipe_struct_typedef, pipe_typedef, file_typedef, extern_type_typedefs,
         file_io_helpers, read_pipe_helper, net_io_typedefs,
         net_io_helpers) = self._runtime_is()
        (sleep_helper, arena_support, task_context_struct, task_context_helpers,
         idiv_helper, imod_helper, str_index_helper, extern_guard_helpers,
         ffi_worker_runtime) = self._runtime_tasks()
        prelude = self._prelude_enums_pass()
        struct_fwd_decls = prelude["fwd"] + struct_fwd_decls
        struct_free_fwd_decls = prelude["free_fwd"] + struct_free_fwd_decls
        struct_deepcopy_fwd_decls = prelude["deepcopy_fwd"] + struct_deepcopy_fwd_decls
        struct_free_fields_fwd_decls = prelude["free_fields_fwd"] + struct_free_fields_fwd_decls
        self.prelude_ctors = prelude["ctors"]
        struct_deepcopies = prelude["deepcopies"] + struct_deepcopies
        struct_frees = prelude["frees"] + struct_frees
        struct_free_fields = prelude["free_fields"] + struct_free_fields
        struct_clones = prelude["clones"] + struct_clones
        (str_concat_helper, blk_runtime, preamble, needs_scar_malloc,
         scar_pool_allocator) = self._runtime_preamble()
        parts, place_pool = self._assemble_runtime(
            sleep_helper, arena_support, task_context_struct, task_context_helpers,
            idiv_helper, imod_helper, str_index_helper, extern_guard_helpers,
            ffi_worker_runtime, str_concat_helper, blk_runtime, preamble,
            needs_scar_malloc, scar_pool_allocator)
        self._assemble_types(
            struct_ctors, struct_deepcopies, struct_deepcopy_intos,
            struct_frees, struct_fwd_decls, struct_free_fwd_decls,
            struct_deepcopy_fwd_decls, struct_deepcopy_into_fwd_decls,
            struct_free_fields_fwd_decls, struct_free_fields, struct_clones,
            map_hash_helpers, pipe_struct_typedef, file_typedef, extern_type_typedefs,
            net_io_typedefs, parts)
        return self._assemble_functions(
            fns, decls, extern_guarded_wrappers, task_args_typedefs, task_thread_defs,
            injected_slots_typedefs, bodies, extern_result_wrappers, fmt_f64_helper,
            repr_str_helper, parse_int_core, builtin_int_helper, builtin_int64_helper,
            pipe_typedef, file_io_helpers, read_pipe_helper, net_io_helpers,
            needs_scar_malloc, scar_pool_allocator, parts, place_pool)

    def _analysis_pass(self):
        """Resuelve los genéricos, corre los análisis de funciones y arma la
        lista de fns y tasks a compilar (y cuáles pueden recursar)."""
        # Las instancias de structs y fn genéricas se resuelven primero, para
        # que los análisis de propiedad (fresh_str/fresh_owned/consumed) vean
        # también sus cuerpos.
        self._resolve_generic_struct_instances()
        self._resolve_generic_fn_instances()
        # La firma de main() depende de si el programa usa arg().
        self.uses_arg = self._program_uses_builtin("arg")
        # Los análisis de funciones corren antes de cualquier gen_fn(): una fn
        # puede llamar a otra declarada más abajo.
        self._resolve_fresh_str_fns()
        # Los parámetros consumidos antes que lo fresco: devolver un parámetro
        # que la fn posee entrega un valor propio (resolve_fn_ownership).
        self._resolve_consumed_params()
        self._resolve_fresh_owned_fns()

        # La plantilla de una fn genérica no se compila (no tiene fn_sigs);
        # sus instancias se suman aparte, como fns comunes.
        fns = [
            item for item in self.program.items
            if isinstance(item, FnDecl) and not item.is_task and not item.type_params
        ]
        fns += [d for d in self.generic_fn_decls.values() if not d.is_task]
        tasks = [item for item in self.program.items
                 if isinstance(item, FnDecl) and item.is_task and not item.type_params]
        # las instancias de las tasks genéricas, como tasks comunes
        tasks += [d for d in self.generic_fn_decls.values() if d.is_task]
        if self.is_library:
            self._validate_library(fns)
            fns = [d for d in fns if d.name != "main"]  # una librería no tiene main
        # Cada fn revisa la pila al entrar (stack.c, SCAR_STACK_CHECK;
        # ver stacks.c); en una librería también: cada export fn cambia
        # a una pila de SCAR al entrar (scar_lib_on_stack, stacks.c).
        # SCAR_CHECK_STACK=no al compilar la saca (solo para medir lo que cuesta).
        self._check_stack = os.environ.get("SCAR_CHECK_STACK", "") != "no"
        return fns, tasks

    def _user_enums(self):
        """The program's enums (also the instances of its generic ones), without
        the Option and Result instances: _prelude_enums_pass builds those, after
        the bodies."""
        return [n for n in self.enums if n not in self.prelude_instances]

    def _prelude_enums_pass(self):
        """The functions of the Option and Result instances (`Option_i32`,
        `Result_str`...), with the same generator as any enum (gen_enum). It goes
        after the bodies and the runtime, which are what keep asking for
        instances, and before the preamble (what these functions use, like
        scar_str_concat, has already been asked for). Writing one can ask for
        another (an Option<Option<T>>), so it goes on until none is left."""
        out = {k: [] for k in ("fwd", "free_fwd", "deepcopy_fwd", "free_fields_fwd",
                               "ctors", "deepcopies", "frees", "free_fields", "clones")}
        while True:
            pending = [n for n in self.prelude_instances if n not in self._prelude_emitted]
            if not pending:
                return out
            for name in pending:
                self._prelude_emitted.add(name)
                _, ctor, deepcopy, free_fn, free_fields_fn, clone = self.gen_enum(name, self.enums[name])
                out["fwd"].append(f"typedef struct {name} {name};")
                out["free_fwd"].append(f"{self._free_proto_c(name)};")
                out["deepcopy_fwd"].append(f"static void {name}_detach_fields({name}* s);\n"
                                           f"{self._clone_proto_c(name)};")
                out["free_fields_fwd"].append(
                    f"static void {name}_free_fields({name}* self);\n"
                    f"static void {name}_free_heap_fields({name}* self);")
                out["ctors"].append(ctor)
                out["deepcopies"].append(deepcopy)
                out["frees"].append(free_fn)
                out["free_fields"].append(free_fields_fn)
                out["clones"].append(clone)

    def _structs_pass(self):
        """Los trozos de C de cada struct: typedefs, prototipos, constructores,
        frees y clones."""
        struct_ctors = []
        struct_deepcopies = []
        struct_deepcopy_intos = []
        struct_frees = []
        # `typedef struct Nombre Nombre;` (tipo incompleto) de todos los
        # structs, antes que nada: alcanza para apuntarles (`Contador* value`
        # en Option<Contador>) desde cualquier tipo, sin importar el orden. La
        # definición completa es uno de los tipos ordenados (_type_def).
        # Los enums (2.7) tienen la misma familia de funciones que un struct.
        compound = self._user_enums() + list(self.structs)
        struct_fwd_decls = [f"typedef struct {name} {name};" for name in compound]
        # Prototipos de {Name}_free: el cluster de arriba (Map con V struct
        # ...) ya los llama antes de la definición. Para todos los structs:
        # un prototipo de más no cuesta nada.
        struct_free_fwd_decls = [f"{self._free_proto_c(name)};" for name in compound]
        # Prototipos de {Name}_moveout/_detach_fields/_clone, por el mismo
        # motivo (los usan las funciones de Vec/Chan/Map de structs).
        struct_deepcopy_fwd_decls = [
            ("" if self._compound_by_value(name) else f"static {name}* {name}_moveout({name}* src);\n")
            + f"static void {name}_detach_fields({name}* s);"
            for name in compound
        ] + [
            # {T}_clone (copia profunda): la definición va al final
            # (clone_defs).
            f"{self._clone_proto_c(name)};" for name in compound
        ]
        # vacía: {Name}_deepcopy_into se retiró
        struct_deepcopy_into_fwd_decls = []  # deepcopy_into retirada
        # Prototipos de {Name}_free_fields/_free_heap_fields: scar_vec_pop_<T>
        # los llama antes de la definición.
        struct_free_fields_fwd_decls = [
            f"static void {name}_free_fields({name}* self);" for name in compound
        ] + [
            f"static void {name}_free_heap_fields({name}* self);" for name in compound
        ]
        struct_free_fields = []
        struct_clones = []
        for name in self._user_enums():
            variants = self.enums[name]
            # un enum: la unión con tag y su familia de funciones (enums.py)
            typedef, ctor, deepcopy, free_fn, free_fields_fn, clone = self.gen_enum(name, variants)
            if self._is_recursive(name):
                # 2c: un enum recursivo, como un struct recursivo: sin
                # recursión, con la lista de pendientes (codegen/recursive.py)
                free_fn, free_fields_fn = self._gen_struct_free_recursive(name, variants)
                deepcopy = self._struct_detach_recursive(name, variants)
                clone = self._struct_clone_recursive(name, variants)
            self._type_def(name, typedef,
                           [self.c_type(t) for _, kinds in variants for t in kinds])
            struct_ctors.append(ctor)
            struct_deepcopies.append(deepcopy)
            struct_frees.append(free_fn)
            struct_free_fields.append(free_fields_fn)
            struct_clones.append(clone)
        for name, fields in self.structs.items():
            typedef, ctor, deepcopy, deepcopy_into, free_fn, free_fields_fn = self.gen_struct(name, fields)
            if self._is_recursive(name):
                # 2.7: un struct recursivo suelta, copia y saca de la arena con
                # una lista de pendientes, sin recursión (codegen/recursive.py)
                free_fn, free_fields_fn = self._gen_struct_free_recursive(name, fields)
                deepcopy = self._struct_detach_recursive(name, fields)
                clone = self._struct_clone_recursive(name, fields)
            else:
                clone = self._struct_clone_def(name, fields)
            self._type_def(name, typedef, [self.c_type(t) for t in fields.values()]
                           + ([self.c_type(self.arrays[name][0])] if name in self.arrays else []))
            struct_ctors.append(ctor)
            if deepcopy is not None:
                struct_deepcopies.append(deepcopy)
            if deepcopy_into is not None:
                struct_deepcopy_intos.append(deepcopy_into)
            if free_fn is not None:
                struct_frees.append(free_fn)
            if free_fields_fn is not None:
                struct_free_fields.append(free_fields_fn)
            struct_clones.append(clone)
        if self._recursive_structs():
            # La lista de pendientes y los prototipos, antes de las funciones de
            # los structs; las funciones auxiliares de cada tipo de lugar, después.
            struct_deepcopies.insert(
                0, self._pend_runtime() + "\n" + "\n".join(self._pend_extra_protos))
            struct_clones.extend(self._pend_extra_defs)
        return (struct_ctors, struct_deepcopies, struct_deepcopy_intos,
                struct_frees, struct_fwd_decls, struct_free_fwd_decls,
                struct_deepcopy_fwd_decls, struct_deepcopy_into_fwd_decls,
                struct_free_fields_fwd_decls, struct_free_fields, struct_clones)

    def _declarations_pass(self, fns, tasks):
        """Prototipos de fns y tasks, y el prototipo y el wrapper vigilado de
        cada extern fn."""
        # forward declarations, por si `main` no está al final
        decls = []
        for decl in fns:
            if decl.name == "main":
                decls.append(f"{self._main_sig()};")
                continue
            params, ret = self.fn_sigs[decl.name]
            param_list = ", ".join(self._param_c_type(decl.name, j, t)
                                   for j, t in enumerate(params)) or "void"
            # `static` también acá: el prototipo y la definición tienen que
            # coincidir en linkage.
            decls.append(f"static {self.c_type(ret)} {decl.name}({param_list});")
            if decl.is_gpu:
                decls.append(self._gpu_free(decls[-1]))
        # Un prototipo `extern` por cada `extern fn`, haya o no header (si un
        # header ya lo declara con firma compatible, redeclarar es válido en
        # C11). Un retorno str se declara `char*` (sin const): es lo que
        # declara la libc (getenv, strerror) y "conflicting types" es error;
        # asignarlo a un const char* es seguro. Límite conocido: una librería
        # que declare `const char*` de retorno choca.
        #
        # Además, cada extern fn tiene un wrapper vigilado
        # (scar_extern_guarded_<nombre>) con la misma firma cruda: es el único
        # lugar que llama al símbolo; gen_expr y scar_extern_wrap_<nombre>
        # llaman al wrapper.
        extern_guarded_wrappers = []
        for name, (params, ret) in self.extern_sigs.items():
            param_list = ", ".join(
                f"{self._VEC_FFI_ELEM[t.args[0].name][0]}*, int64_t" if self._is_ffi_vec(t)
                else self._ffi_c_type(t, param=True) for t in params) or "void"
            # Con retorno Result<T>, el símbolo de C sigue devolviendo T crudo: lo
            # envuelve scar_extern_wrap_<nombre>.
            ret_for_decl = ret.args[0] if ret.name == "Result" else ret
            ret_c_type = self._ffi_c_type(ret_for_decl)

            library = self.extern_fn_library.get(name)
            isolated = library is not None and library in self.pipe_isolated_libs

            # Una librería aislada vive solo en el binario worker: su símbolo no
            # existe en este y no se declara.
            if not isolated:
                # El símbolo se declara con un nombre de C propio y la etiqueta del
                # real (SCAR_SYMBOL, ver _SIMBOLO_C): una extern fn con el nombre
                # de una función que el runtime ya declara por sus #include
                # (`extern "C" fn strlen(s: str) -> i64` contra el `size_t
                # strlen(const char*)` de string.h) chocaba con "conflicting
                # types". Así cada extern tiene su propia firma en C.
                if not decls or decls[0] != _C_SYMBOL:
                    decls.insert(0, _C_SYMBOL)
                decls.append(f"extern {ret_c_type} {c_symbol(name)}({param_list}) SCAR_SYMBOL(\"{name}\");")

            guard_param_list = ", ".join(
                f"{self._ffi_c_type(t, param=True)} __scar_gp{i}" for i, t in enumerate(params)
            ) or "void"
            guard_args_fwd = ", ".join(
                f"__scar_gp{i}.data, (int64_t)__scar_gp{i}.len" if self._is_ffi_vec(t) else f"__scar_gp{i}"
                for i, t in enumerate(params))

            if isolated:
                extern_guarded_wrappers.append(
                    self._gen_ffi_pipe_wrapper(
                        name, library, params, ret_for_decl, ret_c_type, guard_param_list
                    )
                )
                continue

            # La llamada a C corre en una pila de C (scar_on_stack_c, stack_c.c;
            # ver stacks.c): los argumentos y el resultado van en un
            # struct, y un trampolín llama al símbolo desde la otra pila.
            fields = [f"{self._ffi_c_type(t, param=True)} a{i};" for i, t in enumerate(params)]
            if ret_c_type != "void":
                fields.append(f"{ret_c_type} r;")
            args_in_struct = guard_args_fwd.replace("__scar_gp", "a->a")
            extern_guarded_wrappers.append(
                f"typedef struct {{ {' '.join(fields) or 'char empty;'} }} ScarExtA_{name};\n"
                f"static void scar_ext_t_{name}(void *p) {{\n"
                f"    ScarExtA_{name} *a = p;\n"
                f"    (void)a;\n"
                f"    {'a->r = ' if ret_c_type != 'void' else ''}{c_symbol(name)}({args_in_struct});\n"
                f"}}")
            init = ", ".join(f".a{i} = __scar_gp{i}" for i in range(len(params)))
            call = (f"    ScarExtA_{name} __scar_ea = {{ {init or '0'} }};\n"
                      f"    scar_lock_enter(); scar_on_stack_c(scar_ext_t_{name}, &__scar_ea); scar_lock_exit();\n")
            if ret_c_type == "void":
                call_line = call
                crash_ret = ""
                normal_ret = ""
            else:
                if ret_for_decl.name == "str":
                    # C sigue siendo dueño de lo que devolvió: el programa se queda con
                    # una copia (ver scar_ffi_str_own)
                    call_line = call + f"    {ret_c_type} __scar_gr = scar_ffi_str_own(__scar_ea.r);\n"
                else:
                    call_line = call + f"    {ret_c_type} __scar_gr = __scar_ea.r;\n"
                # Este return no se ejecuta (scar_extern_report_crash() termina o
                # salta), pero sin él gcc avisa "control reaches end". `(Tipo){0}`
                # sirve para escalares y para un struct por valor.
                crash_ret = f"        return ({ret_c_type}){{0}};\n"
                normal_ret = "    return __scar_gr;\n"
            extern_guarded_wrappers.append(
                f"static {ret_c_type} scar_extern_guarded_{name}({guard_param_list}) {{\n"
                # una tarea en el trabajador 0 se muda antes de la llamada, que
                # puede bloquear el hilo: el 0 es el de main (scheduler.c). Va
                # antes del guardia, que es por hilo
                f"    scar_move_off_zero();\n"
                f"    scar_extern_guard_fnname = \"{name}\";\n"
                f"    scar_extern_guard_active = 1;\n"
                f"    if (SCAR_SIGSETJMP(scar_extern_guard_env) != 0) {{\n"
                f"        scar_stack_c_after_crash();\n"
                f"        scar_extern_report_crash(\"{name}\", scar_extern_guard_signum);\n"
                f"{crash_ret}"
                f"    }}\n"
                f"{call_line}"
                f"    scar_extern_guard_active = 0;\n"
                f"{normal_ret}"
                f"}}"
            )

        # Un wrapper por cada extern fn con retorno Result<T> que el programa
        # llama: llama al símbolo (que devuelve T) y traduce NULL -> Err, valor
        # -> Ok. El checker de extern ya garantizó que T es str o un `extern
        # type`. Se arma después de `bodies`: extern_result_wrap_needed se
        # llena al generar los cuerpos.

        for decl in tasks:
            params, ret = self.task_sigs[decl.name]
            param_list = self._task_c_param_list(decl, params)
            # `static` como las fn: solo la llama su wrapper de pthread.
            decls.append(f"static {self.c_type(ret)} {decl.name}({param_list});")
        return decls, extern_guarded_wrappers

    def _bodies_pass(self, fns, tasks, decls):
        """El soporte de cada task, el cuerpo de cada fn y task (gen_fn) y los
        wrappers Result de las extern fn que el programa llama."""
        task_args_typedefs = []
        task_thread_defs = []
        # InjectedSlots_<task> tiene que existir antes de que _gen_spawn lo
        # reserve y de que inject_chan()/accept_chan() lo usen; va con
        # task_args_typedefs.
        injected_slots_typedefs = []
        for decl in tasks:
            slots_struct = self._gen_injected_slots_struct(decl)
            if slots_struct is not None:
                injected_slots_typedefs.append(slots_struct)
        for decl in tasks:
            fwd, typedef_args, def_wrapper = self._gen_task_support(decl)
            decls.append(fwd)
            task_args_typedefs.append(typedef_args)
            task_thread_defs.append(def_wrapper)

        if self._check_stack and (fns or tasks):
            decls.insert(0, self._runtime_stack())
        bodies = [self.gen_fn(decl) for decl in fns] + [self.gen_fn(decl) for decl in tasks]

        # Recién acá extern_result_wrap_needed está completo.
        extern_result_wrappers = []
        for name in sorted(self.extern_result_wrap_needed):
            params, ret = self.extern_sigs[name]
            inner = ret.args[0]
            result_c_name = self.c_type(ret)
            raw_ret_c_type = self._ffi_c_type(inner)
            param_list_typed = ", ".join(
                f"{self._ffi_c_type(t, param=True)} __scar_p{i}" for i, t in enumerate(params)
            ) or "void"
            args_fwd = ", ".join(f"__scar_p{i}" for i in range(len(params)))
            extern_result_wrappers.append(
                f"static {result_c_name} scar_extern_wrap_{name}({param_list_typed}) {{\n"
                # pasa por el wrapper vigilado, no por el símbolo crudo
                f"    {raw_ret_c_type} __scar_r = scar_extern_guarded_{name}({args_fwd});\n"
                f"    if (__scar_r == NULL) {{\n"
                f'        char* __scar_err = scar_aprintf(SCAR_TR("%s returned NULL", "%s devolvió NULL"), "{name}");\n'
                f"        return {result_c_name}_Err(__scar_err);\n"
                f"    }}\n"
                f"    return {result_c_name}_Ok(__scar_r);\n"
                f"}}"
            )
        return (task_args_typedefs, task_thread_defs, injected_slots_typedefs, bodies,
                extern_result_wrappers)

    def _runtime_format(self):
        """Los helpers de formato y conversión: f64 como repr() de Python, repr
        de str, hash de Map, int() e int64()."""
        # f64 se formatea igual que repr() de Python: (1) los
        # dígitos son la representación decimal más corta que vuelve exacta al
        # mismo double, que calcula Ryu (native/ryu, amalgamado por
        # scripts/amalgamate_ryu.py; verificado contra repr() sobre 5 millones
        # de valores); (2) notación fija si -4 < decpt <= 16 (con ".0"
        # si es entero), científica si no ("1e+16", "1e-05"); nan/inf/-inf/-0.0
        # como Python.
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "native", "ryu", "scar_ryu_d2d.h"), encoding="utf-8") as _ryu:
            ryu_d2d = _ryu.read()
        fmt_f64_helper = runtime_c.template_text(
            "fmt_f64",
            RYU_D2D=ryu_d2d,
        )
        # scar_repr_str(): el str dentro de Ok(...)/Err(...) en print(), como
        # un literal de SCAR: entre comillas dobles, re-escapa \n, \t, \r, la
        # comilla y '\' (el mismo conjunto que el lexer y los literales de gen_expr).
        repr_str_helper = runtime_c.template_text("repr_str")

        # scar_hash_{i32,f64,str,bool}, compartidas por todos los Map<K,V>.
        # i32: finalizer de murmur3 de 32 bits; f64: bits por memcpy + finalizer
        # de 64 bits; str: FNV-1a.
        map_hash_helpers = runtime_c.template_text("map_hash")

        # int(s) / int64(s): la regla de _parse_int del intérprete: espacios
        # ASCII opcionales a los lados, signo opcional y dígitos ASCII. Fuera de
        # rango es Err.
        parse_int_core = runtime_c.template_text("parse_int")
        builtin_int_helper = (
            "static Result_i32 scar_builtin_int(const char* s) {\n"
            "    int64_t v;\n"
            "    int rc = scar_parse_int(s, INT32_MIN, INT32_MAX, &v);\n"
            "    if (rc != 0) return Result_i32_Err(scar_parse_int_err(s, rc, \"i32\"));\n"
            "    return Result_i32_Ok((int32_t)v);\n"
            "}"
        )
        builtin_int64_helper = (
            "static Result_i64 scar_builtin_int64(const char* s) {\n"
            "    int64_t v;\n"
            "    int rc = scar_parse_int(s, INT64_MIN, INT64_MAX, &v);\n"
            "    if (rc != 0) return Result_i64_Err(scar_parse_int_err(s, rc, \"i64\"));\n"
            "    return Result_i64_Ok(v);\n"
            "}"
        )
        return (fmt_f64_helper, repr_str_helper, map_hash_helpers, parse_int_core,
                builtin_int_helper, builtin_int64_helper)

    def _runtime_is(self):
        """E/S: Pipe, File, read_pipe y red (Socket/Listener)."""
        # (C8) se asignan solo en algunas ramas y la pasada las devuelve siempre
        read_pipe_helper = None
        net_io_typedefs = None
        net_io_helpers = None
        # Pipe: struct por valor con sus dos fd (como ScarPipe del intérprete).
        # El typedef va antes de generic_defs (Option<Pipe>); la función, donde
        # estaba.
        pipe_struct_typedef = (
            "typedef struct {\n"
            "    int32_t read_fd;\n"
            "    int32_t write_fd;\n"
            "} ScarPipe;"
        )
        pipe_typedef = runtime_c.template_text("pipe_type")

        # File: un handle (slot de la tabla + generación, handles_rt), no el
        # FILE* crudo: cerrar dos veces no hace nada y usar uno cerrado da Err,
        # también desde una copia. El typedef va antes de
        # generic_defs: Result<File> lo necesita.
        file_typedef = "typedef int64_t ScarFile;"

        # `extern type`: un typedef void* por handle opaco, antes de
        # generic_defs como file_typedef.
        extern_type_typedefs = "\n".join(
            f"typedef void* {name};" for name in self.extern_types
        )

        # scar_file_open() valida el modo antes de tocar el sistema de
        # archivos, con el mismo mensaje que el intérprete. Todo fallo de la
        # libc se reporta con strerror(errno). write() compara lo escrito
        # contra strlen(s) para detectar una escritura parcial.
        file_io_helpers = runtime_c.template_text("file_io")

        # read_pipe(fd): sondea con select() en pasos de 20 ms en vez de
        # bloquearse en read(), con timeout SCAR_IO_TIMEOUT_SECONDS (7.5 s,
        # menor que el de join() para que el panic de E/S llegue primero). Con
        # tasks revisa la cancelación y el timeout es scar_panic(); sin tasks
        # termina el proceso.
        #
        # Un fd que no está abierto es un panic al instante (con FD_SET, un fd
        # negativo o >= FD_SETSIZE escribiría fuera del fd_set). EBADF dentro
        # del loop es otra task que cerró el fd; EINTR, seguir.
        def fd_invalid(panic):
            return (
                f'        {panic}(SCAR_TR("read_pipe: fd=%d is not open (it was not inherited at "\n'
                '            "startup and does not come from pipe_new())", "read_pipe: el fd=%d no está abierto (no se heredó al "\n'
                '            "arrancar ni viene de pipe_new())"), fd);\n'
            )

        def check_fd(panic):
            return (
                "    if (fd < 0 || fd >= FD_SETSIZE || fcntl(fd, F_GETFD) == -1) {\n"
                + fd_invalid(panic) +
                "    }\n"
            )

        def check_select(panic):
            return (
                "        if (__scar_rc < 0 && errno == EBADF) {\n"
                "    " + fd_invalid(panic).replace("\n            ", "\n                ") +
                "        }\n"
            )

        if self.has_tasks:
            read_pipe_helper = runtime_c.template_text(
                "read_pipe_tasks",
                CHECK_FD=check_fd('scar_panic'),
                CHECK_SELECT=check_select('scar_panic'),
            )
        else:
            read_pipe_helper = runtime_c.template_text(
                "read_pipe_main",
                CHECK_FD=check_fd('scar_panic_main'),
                CHECK_SELECT=check_select('scar_panic_main'),
            )

        # E/S de red: Socket/Listener son typedefs de un fd. tcp_connect() es
        # un connect() bloqueante sin timeout propio (el intérprete sí lo
        # acota; diferencia aceptada). .read()/.accept() usan el mismo
        # select() en pasos que read_pipe(). Si read_pipe ya definió
        # __scar_io_monotonic_now, se reusa; el macro del timeout se repite
        # (redefinir un macro idéntico es válido).
        if self.needs_net_io:
            net_io_typedefs = (
                "typedef int64_t ScarSocket;\n"
                "typedef int64_t ScarListener;"
            )

            net_io_connect_listen = runtime_c.template_text("net_connect_listen")

            # .read()/.accept(): el mismo sondeo que scar_read_pipe(), con las
            # dos variantes.
            if self.has_tasks:
                net_io_reads = runtime_c.template_text("net_reads_tasks")
            else:
                clock_block = (
                    "" if self.needs_read_pipe else
                    "#define SCAR_IO_TIMEOUT_SECONDS 7.5\n"
                    "\n"
                    "static double __scar_io_monotonic_now(void) {\n"
                    "    struct timespec ts;\n"
                    "    clock_gettime(CLOCK_MONOTONIC, &ts);\n"
                    "    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;\n"
                    "}\n"
                    "\n"
                )
                net_io_reads = runtime_c.template_text(
                    "net_reads_main",
                    CLOCK_BLOCK=clock_block,
                    IO_TIMEOUT='#define SCAR_IO_TIMEOUT_SECONDS 7.5\n\n' if self.needs_read_pipe else '',
                )

            net_io_helpers = net_io_connect_listen + "\n\n" + net_io_reads
        return (pipe_struct_typedef, pipe_typedef, file_typedef, extern_type_typedefs,
                file_io_helpers, read_pipe_helper, net_io_typedefs, net_io_helpers)

    def _runtime_tasks(self):
        """El runtime de tasks, el guard de las extern fn y el worker de FFI
        aislado."""
        # (C8) se asignan solo en algunas ramas y la pasada las devuelve siempre
        sleep_helper = None
        arena_support = None
        task_context_struct = None
        task_context_helpers = None
        idiv_helper = None
        imod_helper = None
        str_index_helper = None
        if self.has_tasks:
            # sleep() es un punto de cancelación: duerme en pasos cortos
            # revisando la bandera, como _interruptible_sleep() del intérprete.
            sleep_helper = runtime_c.template_text("sleep")
            arena_support = runtime_c.template_text("arena")
            task_context_struct = runtime_c.template_text("task_context_struct")
            task_context_helpers = runtime_c.template_text(
                "task_context",
                LIVE_RUNTIME_C=_live_runtime_c(),
            )
            idiv_helper = runtime_c.template_text(
                "idiv",
                PANIC='scar_panic',
            )
            imod_helper = runtime_c.template_text(
                "imod",
                PANIC='scar_panic',
            )
            # s[i] es el i-ésimo carácter UTF-8, como en el intérprete.
            str_index_helper = runtime_c.template_text(
                "str_index",
                PANIC='scar_panic',
            )
        else:
            sleep_helper = (
                "static void scar_sleep(double seconds) {\n"
                "    struct timespec ts;\n"
                "    ts.tv_sec = (time_t)seconds;\n"
                "    ts.tv_nsec = (long)((seconds - (double)ts.tv_sec) * 1e9);\n"
                "    nanosleep(&ts, NULL);\n"
                "}"
            )
            # Sin tasks no hay cascada: un panic termina el proceso.
            idiv_helper = runtime_c.template_text(
                "idiv",
                PANIC='scar_panic_main',
            )
            imod_helper = runtime_c.template_text(
                "imod",
                PANIC='scar_panic_main',
            )
            # s[i] es el i-ésimo carácter UTF-8, como en el intérprete.
            str_index_helper = runtime_c.template_text(
                "str_index",
                PANIC='scar_panic_main',
            )

        # Un crash dentro de una `extern fn` es un panic con mensaje, no un
        # segfault mudo. Cada llamada pasa por
        # scar_extern_guarded_<nombre>, que arma un sigsetjmp antes del
        # símbolo. El manejador (scar_extern_install_guard(), al arrancar main)
        # atrapa SIGSEGV/SIGBUS/SIGILL/SIGFPE/SIGABRT solo mientras
        # scar_extern_guard_active, y salta de vuelta. Una señal fuera de una
        # llamada vigilada restaura el comportamiento por defecto y se
        # re-lanza.
        #
        # No repara la memoria si el C externo ya escribió fuera de sus límites:
        # solo garantiza un final reconocible (exit(1) o la cascada de panic).
        # Para seguir corriendo después del crash está el worker aislado
        # (abajo).
        # (las variables del guardián viven en ScarThread, tls.c)
        # El str que devuelve una extern fn es siempre una copia propia, como
        # por el worker aislado (si no, se liberaba un buffer estático o el
        # entorno de getenv).
        extern_guard_helpers = runtime_c.template_text(
            "extern_guard",
            FFI_STR_OWNED=runtime_c.template_text("ffi_str_owned") if self._extern_str_in_process() else '',
        )
        extern_guard_helpers += runtime_c.template_text("stack_c")
        if self.has_tasks:
            extern_guard_helpers += runtime_c.template_text("extern_crash_tasks")
        else:
            extern_guard_helpers += runtime_c.template_text("extern_crash_main")

        # Aislamiento de proceso para las librerías elegibles
        # (pipe_isolated_libs): un worker persistente por librería, compilado
        # en build time (ffi_worker.build_worker_source) y lanzado con
        # fork()+exec() al arrancar main(), antes de cualquier otro código
        # (el mismo diseño de ffi_worker.py).
        ffi_worker_runtime = ""
        if self.pipe_isolated_libs:
            mutex_field = "    pthread_mutex_t mu;\n" if self.has_tasks else ""
            ffi_worker_runtime += runtime_c.template_text(
                "ffi_worker",
                MUTEX_FIELD=str(mutex_field),
            )
            if self.has_tasks:
                ffi_worker_runtime += runtime_c.template_text("ffi_worker_crash_tasks")
            else:
                ffi_worker_runtime += runtime_c.template_text("ffi_worker_crash_main")
            for library in sorted(self.pipe_isolated_libs):
                lib_ident = self._ffi_lib_ident(library)
                mutex_init = ", PTHREAD_MUTEX_INITIALIZER" if self.has_tasks else ""
                ffi_worker_runtime += (
                    f"static ScarFfiWorkerHandle scar_ffi_worker_{lib_ident} = "
                    f"{{ -1, -1, -1, 0, \"\"{mutex_init} }};\n"
                )
            ffi_worker_runtime += (
                "\n"
                "static void scar_ffi_worker_start_all(void) {\n"
                "    int __scar_strict = scar_ffi_strict_mode();\n"
            )
            for library in sorted(self.pipe_isolated_libs):
                lib_ident = self._ffi_lib_ident(library)
                path = self.ffi_worker_paths[library]
                ffi_worker_runtime += (
                    f"    scar_ffi_worker_start_one(&scar_ffi_worker_{lib_ident}, "
                    f'"{library}", "{path}", __scar_strict);\n'
                )
            ffi_worker_runtime += "}\n"
        return (sleep_helper, arena_support, task_context_struct, task_context_helpers,
                idiv_helper, imod_helper, str_index_helper, extern_guard_helpers,
                ffi_worker_runtime)

    def _runtime_preamble(self):
        """str_concat, los #define e #include del preámbulo, el bloque de struct
        (B12) y el pool de scar_malloc."""
        # scar_str_concat(): una sola versión, con o sin tasks.
        str_concat_helper = runtime_c.template_text("str_concat")

        # pthread/time hacen falta para las tasks y para Chan<T> (mutex), que
        # un programa puede usar sin tasks.
        needs_pthread = self.has_tasks or self.uses_chan
        # _GNU_SOURCE, antes de todo #include: nanosleep, sigsetjmp,
        # clock_gettime (POSIX, que glibc no declara sin ella) y
        # pthread_tryjoin_np (GNU, scar_join_wait). La necesitan también
        # read_pipe/red y sleep sin tasks.
        needs_gnu_source = (
            needs_pthread or self.is_library or self.needs_read_pipe or self.needs_net_io
            or self.needs_now or self.needs_sleep or self.needs_core or self.needs_cpu_count
            or bool(self.extern_sigs)
            or not self.is_library   # stacks.c: madvise, pthread_attr_setstack
        )
        # Cada bloque de struct lleva un encabezado de 8 bytes antes del
        # puntero que dice de dónde salió (malloc o la arena de una task); 8 y
        # no 16 porque ningún tipo de SCAR pide alineación mayor (con 16, un
        # struct chico en la arena ocupaba el doble). scar_blk_release() libera
        # solo si es de malloc. Los structs embebidos (slots de Vec<Struct>) no
        # son bloques: solo se les llama {T}_free_fields.
        # Hoy todo bloque es del heap (nadie escribe SCAR_BLK_ARENA); el
        # encabezado sigue, y su segunda mitad guarda la clase del bloque en el
        # reciclador por hilo (pool_allocator.c), de donde salen los bloques.
        blk_runtime = runtime_c.template_text("blk")
        preamble = ""
        if needs_gnu_source:
            preamble += "#define _GNU_SOURCE\n"
        # mallopt() -- ver el mallopt() al arranque de main()
        # gcc convierte printf("%s\\n", x) en puts(x), y ASan no revisa el
        # argumento de puts ni de printf: bajo ASan cada str de print() se lee
        # antes con strlen(), que ASan sí revisa.
        # idioma por defecto de los mensajes del binario: el de i18n.py
        preamble += f"#define SCAR_LANG_DEFAULT_ES {1 if i18n.DEFAULT == 'es' else 0}\n"
        preamble += runtime_c.template_text("preamble")
        if needs_pthread:
            preamble += (
                "#include <pthread.h>\n"
                "#include <time.h>\n"
            )
        elif self.needs_read_pipe or self.needs_net_io or self.needs_rand or self.needs_now or self.needs_sleep:
            # sin needs_pthread, <time.h> todavía no entró: lo necesitan
            # read_pipe/red (clock_gettime), rand() (srand(time(NULL))) y now()
            preamble += "#include <time.h>\n"
        if self.has_tasks or self.extern_sigs:
            # el wrapper vigilado de una `extern fn` usa sigsetjmp, haya o no
            # tasks
            preamble += "#include <setjmp.h>\n"
        if self.has_tasks:
            preamble += "#include <errno.h>\n"  # ETIMEDOUT de pthread_cond_timedwait en join()
            preamble += "#include <unistd.h>\n"  # sysconf: los núcleos, para el giro de los canales
        if self.extern_sigs:
            preamble += "#include <signal.h>\n"
        if self.has_tasks or self.uses_chan:
            # el refcount de Chan es _Atomic, también sin tasks
            preamble += "#include <stdatomic.h>\n"
        if self.uses_pipe or self.needs_read_pipe or self.pipe_isolated_libs:
            preamble += "#include <unistd.h>\n"  # pipe/read/fork/dup2/close/execl
        if self.needs_read_pipe:
            preamble += "#include <sys/select.h>\n"  # select()/fd_set/FD_*/struct timeval
            preamble += "#include <fcntl.h>\n"       # fcntl(F_GETFD): ¿el fd está abierto?
            preamble += "#include <errno.h>\n"       # EBADF de select()
        if self.pipe_isolated_libs:
            preamble += "#include <sys/wait.h>\n"  # waitpid y WIF*: scar_ffi_worker_crash_reason
        if self.needs_file_io:
            preamble += "#include <errno.h>\n"  # strerror(errno) en los 3 caminos de error
        if self.needs_net_io:
            preamble += (
                "#include <sys/types.h>\n"
                "#include <sys/socket.h>\n"
                "#include <netinet/in.h>\n"
                "#include <netdb.h>\n"
                "#include <errno.h>\n"
                "#include <unistd.h>\n"       # close() (repetir un include es inofensivo)
                "#include <sys/select.h>\n"   # select()/fd_set/FD_*/struct timeval
            )
        # scar_malloc()/scar_free(): pool thread-local para objetos chicos y
        # de vida corta. Se emite si algún sitio del C lo llama (concat/index de
        # str, formateo para print(), int(), los Err de E/S...); fmt_defs cubre
        # struct/Result/Option.
        needs_scar_malloc = (
            self.needs_str_index
            or self.needs_str_concat
            or self.needs_fmt_f64
            or self.needs_fmt_f32
            or self.needs_repr_str
            or bool(self.fmt_defs)
            or self.needs_builtin_int
            or self.needs_builtin_int64
            or self.needs_option_str_free
            or self.needs_file_io
            or self.needs_net_io
            or self.needs_read_pipe
            or self.needs_task_str_free
            or self._extern_str_in_process()  # scar_ffi_str_own() copia con scar_malloc()
            or bool(self.pipe_isolated_libs)  # scar_ffi_read_str() usa scar_malloc()
            or bool(self.structs) or bool(self._user_enums())  # blk.c: the struct and enum blocks come from the pool
        )
        # Con tasks, el freelist _Thread_local de un hilo que termina quedaba
        # huérfano (un programa que lanza muchas tareas lo acumula sin límite).
        # pthread no corre destructores de _Thread_local: se usa una key
        # centinela (pthread_key_create con destructor, creada con
        # pthread_once) que cada hilo marca al tocar el pool; su destructor
        # vacía el freelist de ese hilo. Sin pthread solo existe main.
        scar_pool_cleanup = (
            runtime_c.template_text("pool_cleanup")
            if needs_pthread else ""
        )
        scar_pool_touch = "    scar_pool_touch_thread();\n" if needs_pthread else ""
        # Con varios hilos, lo que pasa del tope va en lotes a un depósito común
        # (pool_allocator.c) en vez de a free().
        scar_pool_store = "#define SCAR_POOL_DEPOT 1" if needs_pthread else ""
        scar_pool_allocator = runtime_c.template_text(
            "pool_allocator",
            SCAR_POOL_CLEANUP=str(scar_pool_cleanup),
            SCAR_POOL_TOUCH=str(scar_pool_touch),
            SCAR_POOL_DEPOT=scar_pool_store,
            TEXT_UNCAPPED_C=_TEXT_UNCAPPED_C,
        )
        return (str_concat_helper, blk_runtime, preamble, needs_scar_malloc,
                scar_pool_allocator)

    def _assemble_runtime(self, sleep_helper, arena_support, task_context_struct,
                       task_context_helpers, idiv_helper, imod_helper, str_index_helper,
                       extern_guard_helpers, ffi_worker_runtime, str_concat_helper,
                       blk_runtime, preamble, needs_scar_malloc, scar_pool_allocator):
        """El comienzo del archivo: el preámbulo y el runtime que el programa
        usa, en orden."""
        parts = [preamble, _tls_runtime_c(self.has_tasks or self.uses_chan, self.is_library, bool(self.extern_sigs))]
        rand_rt = _rand_runtime_c(self.needs_rand, self.has_tasks)
        if rand_rt:
            parts.append(rand_rt)  # antes de scar_ctx_new, que lo usa
        if self.needs_exp_ln:
            parts.append(runtime_c.template_text("exp_ln_tables"))
            parts.append(runtime_c.template_text("exp_ln"))
        if self.needs_math_f32:
            parts.append(runtime_c.template_text("math_f32_tables"))
            parts.append(runtime_c.template_text("math_f32"))
        # Si ningún flag lo pidió, el lugar queda reservado y al final se
        # decide por lo que el C de verdad llama (ver el return).
        place_pool = len(parts)
        parts.append(scar_pool_allocator if needs_scar_malloc else None)
        if self.structs or self._user_enums():
            parts.append(blk_runtime)  # después del pool, que usa
        if self.has_tasks:
            parts.append(arena_support)
            # el planificador de tareas livianas y la condvar que lo conoce
            # (ScarCond), antes del contexto, que las usa
            parts.append(runtime_c.template_text("stacks"))
            parts.append(runtime_c.template_text("scheduler"))
            parts.append(runtime_c.template_text("cond"))
            parts.append(task_context_struct)
            parts.append(task_context_helpers)
            if self.has_lend:
                parts.append(runtime_c.template_text("lend"))
        else:
            # Sin tasks, el mismo registro de dueñas vivas (global: un solo hilo)
            # y un único punto de panic que lo suelta antes de exit(1), gemelo de
            # scar_panic().
            parts.append(_live_runtime_c() + _PANIC_MAIN_C)
            # scar_main_on_stack; en una librería, scar_lib_on_stack
            parts.append(runtime_c.template_text("stacks"))
            if self.uses_chan:
                # un Chan sin tareas: ScarCond es la pthread_cond_t a secas
                parts.append(runtime_c.template_text("cond"))
        if self.needs_sleep:
            # sleep_helper ya está definido en la rama con o sin tasks: acá solo
            # se decide si el programa lo usa.
            parts.append(sleep_helper)
        if self.needs_core:
            # después del planificador, que tiene scar_pin_fiber
            parts.append(runtime_c.template_text("core"))
        if self.needs_cpu_count:
            # después de stacks.c, que lee los núcleos (scar_cores_read)
            parts.append(runtime_c.template_text("cpu_count"))
        if self.needs_iarith:
            parts.append(self._iarith_helper())
        if self.needs_idiv:
            parts.append(idiv_helper)
        if self.needs_to_i32:
            parts.append(_to_i32_helper_c(self.has_tasks))
        if self.needs_chr_ord:
            parts.append(_chr_ord_helpers_c(self.has_tasks))
        if self.needs_shift or self._uses_sar_k:
            parts.append(_shift_helpers_c(self.needs_shift, self.has_tasks))
        if self.needs_i64:
            parts.append(_i64_helpers_c(self.has_tasks))
        for t in UNSIGNED_TYPES:   # en el orden de la familia, así el C no depende del set
            if t in self.unsigned_used:
                parts.append(_unsigned_helpers_c(t, self.has_tasks))
        for t in SMALL_SIGNED_TYPES:
            if t in self.signed_used:
                parts.append(_signed_helpers_c(t, self.has_tasks))
        if self.needs_abs_min_max:
            parts.append(_abs_min_max_helpers_c(self.has_tasks, self.needs_min_max_f32, self.min_max_unsigned,
                                                self.min_max_signed))
        if self.needs_imod:
            parts.append(imod_helper)
        if self.needs_now:
            # now() tiene su propio reloj: no depende de scar_monotonic_now()
            # (solo con tasks) ni de __scar_io_monotonic_now() (solo con E/S sin
            # tasks), ni del orden de los flags.
            parts.append(
                "static inline double scar_now(void) {\n"
                "    struct timespec ts;\n"
                "    clock_gettime(CLOCK_MONOTONIC, &ts);\n"
                "    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;\n"
                "}"
            )
        if self.needs_str_index or self.needs_utf8_len:
            parts.append(
                runtime_c.template_text("strc")
            )
        if self.needs_str_index:
            parts.append(str_index_helper)
        if self.needs_shared:
            parts.append(runtime_c.template_text(
                "shared", PANIC="scar_panic" if self.has_tasks else "scar_panic_main"))
        if self.needs_str_concat:
            parts.append(str_concat_helper)
        if self.needs_str_cmp:
            # Comparación de str por contenido; fa/fb dicen si el operando es un
            # buffer fresco, que se libera después de comparar.
            parts.append(
                "static inline int scar_str_cmp_own(const char* a, const char* b, int fa, int fb) {\n"
                "    int r = strcmp(a, b);\n"
                "    if (fa) scar_free((char*)a);\n"
                "    if (fb) scar_free((char*)b);\n"
                "    return r;\n"
                "}"
            )
        if self.extern_sigs:
            # Después de task_context_helpers: con tasks,
            # scar_extern_report_crash() llama a scar_panic().
            parts.append(extern_guard_helpers)
        if self.pipe_isolated_libs:
            # Después de extern_guard_helpers, por lo mismo.
            parts.append(ffi_worker_runtime)
        return parts, place_pool

    def _assemble_types(self, struct_ctors, struct_deepcopies,
                     struct_deepcopy_intos, struct_frees, struct_fwd_decls,
                     struct_free_fwd_decls, struct_deepcopy_fwd_decls,
                     struct_deepcopy_into_fwd_decls, struct_free_fields_fwd_decls,
                     struct_free_fields, struct_clones, map_hash_helpers,
                     pipe_struct_typedef, file_typedef, extern_type_typedefs,
                     net_io_typedefs, parts):
        """Los tipos: typedefs y prototipos, Pipe/File/red, canales, las
        definiciones de tipos en el orden que piden (_type_defs_in_order), y
        después las funciones de Option/Result, Vec, Map y los structs."""
        if self.fn_typedefs:
            # Typedefs de puntero a función (Fn_i32_i32, ver _fn_c_type), antes
            # de todo: sus firmas solo nombran tipos (un struct como puntero
            # incompleto).
            parts.append("\n".join(self.fn_typedefs))
        if struct_fwd_decls:
            # Primero los tipos incompletos de los structs (ver struct_fwd_decls).
            parts.append("\n".join(struct_fwd_decls))
        if struct_free_fwd_decls:
            parts.append("\n".join(struct_free_fwd_decls))
        if struct_deepcopy_fwd_decls:
            parts.append("\n".join(struct_deepcopy_fwd_decls))
        if struct_deepcopy_into_fwd_decls:
            parts.append("\n".join(struct_deepcopy_into_fwd_decls))
        if struct_free_fields_fwd_decls:
            parts.append("\n".join(struct_free_fields_fwd_decls))
        if self.needs_file_io:
            # Antes de generic_defs: Result<File> necesita ScarFile.
            parts.append(file_typedef)
        if self.needs_net_io:
            # Lo mismo: Result<Socket>/Result<Listener>.
            parts.append(net_io_typedefs)
        if self.uses_pipe:
            parts.append(pipe_struct_typedef)
        if self.needs_file_io or self.needs_net_io:
            parts.append(self._handles_rt_c())
        if self.needs_gpu:
            # Antes de generic_defs: Result<Gpu> necesita ScarGpu, y un struct con un campo
            # GpuVec, ScarGpuVec.
            parts.append(_gpu_vulkan_c())
            parts.append(runtime_c.template_text("gpu_types"))
        if self.extern_types:
            parts.append(extern_type_typedefs)
        if self.chan_typedefs:
            # Antes de generic_defs: el typedef puntero Chan_<T> tiene que existir
            # cuando se arma Option_Chan_<T>. Las funciones de Chan<T> van después.
            parts.append("\n\n".join(self.chan_typedefs))
        type_defs = self._type_defs_in_order()
        if type_defs:
            # Option/Result, Vec, Map, structs y enums: cada uno después de lo que
            # lleva adentro. Después de chan_typedefs y de los File/red, que no
            # dependen de ellos; antes de toda función.
            parts.append("\n\n".join(type_defs))
        if self.vec_struct_free_fwd_decls:
            parts.append("\n".join(self.vec_struct_free_fwd_decls))
        if self.map_free_fwd_decls:
            parts.append("\n".join(self.map_free_fwd_decls))
        if self.prelude_ctors:
            # The constructors of Option_T/Result_T, before everything that
            # calls them (generic_defs, Vec, Map, Chan, the I/O runtime).
            parts.append("\n\n".join(self.prelude_ctors))
        if self.generic_defs:
            parts.append("\n\n".join(self.generic_defs))
        if self.clone_protos:
            # Antes de las funciones de Vec, que las usan con Vec<Vec<T>> (get()
            # clona el Vec de adentro).
            parts.append("\n".join(self.clone_protos))
        if self.chan_defs:
            # Después de generic_defs: scar_chan_recv_*() usa
            # Option_<T>_Some()/_None().
            parts.append("\n\n".join(self.chan_defs))
        if self.vec_defs:
            # Lo mismo: get()/pop() de Vec usan Option_<T>.
            parts.append("\n\n".join(self.vec_defs))
        if self.needs_gpu:
            # Después de generic_defs (Result_Gpu) y de las funciones de Vec (download arma un
            # Vec<f32>); antes de los free de los structs, que llaman a scar_gpuvec_decref.
            parts.append(runtime_c.template_text("gpu", PANIC=panic_c(self.has_tasks)))
            if self.gpu_fns:
                # gpu fn y g.launch: los choques, v[i] y dónde fue un panic
                parts.append(runtime_c.template_text("gpu_threads"))
                parts.append(runtime_c.template_text("gpu_launch", PANIC=panic_c(self.has_tasks)))
        if self.needs_map_runtime:
            # Las funciones de hash, una sola vez para todos los Map.
            parts.append(map_hash_helpers)
        if self.map_defs:
            # Después de generic_defs (get()/remove() usan Option_<V>) y de
            # map_hash_helpers (find/grow llaman a scar_hash_*()).
            parts.append("\n\n".join(self.map_defs))
        if self.tables:
            parts.append(self._const_tables_c())
        if struct_ctors:
            parts.append("\n\n".join(struct_ctors))
        if struct_deepcopies:
            parts.append("\n\n".join(struct_deepcopies))
        if struct_deepcopy_intos:
            parts.append("\n\n".join(struct_deepcopy_intos))
        if struct_frees:
            parts.append("\n\n".join(struct_frees))
        if struct_free_fields:
            parts.append("\n\n".join(struct_free_fields))
        if self.chan_struct_defs:
            # Chan<Struct> recién acá: el nodo embebe el struct por valor y
            # necesita su definición completa (las definiciones de tipos).
            parts.append("\n\n".join(self.chan_struct_defs))
        if self.vec_struct_defs:
            # Vec<Struct> recién acá, por lo mismo (sizeof del struct).
            parts.append("\n\n".join(self.vec_struct_defs))
        if self.retval_free_defs:
            parts.append("\n\n".join(self.retval_free_defs))
        if struct_clones:
            parts.append("\n\n".join(struct_clones))
        if self.clone_defs:
            parts.append("\n\n".join(self.clone_defs))
        if self.vec_chunk_defs:
            parts.append("".join(self.vec_chunk_defs.values()).rstrip("\n"))

    def _assemble_functions(self, fns, decls, extern_guarded_wrappers, task_args_typedefs,
                         task_thread_defs, injected_slots_typedefs, bodies,
                         extern_result_wrappers, fmt_f64_helper, repr_str_helper,
                         parse_int_core, builtin_int_helper, builtin_int64_helper,
                         pipe_typedef, file_io_helpers, read_pipe_helper, net_io_helpers,
                         needs_scar_malloc, scar_pool_allocator, parts, place_pool):
        """Las funciones: helpers de E/S y de formato, prototipos, cuerpos,
        threads de task; y el archivo final."""
        if self.uses_pipe:
            parts.append(pipe_typedef)
        if self.needs_read_pipe:
            # Después de generic_defs: scar_read_pipe() usa Result_str.
            parts.append(read_pipe_helper)
        if self.needs_file_io:
            # Después de generic_defs: usa Result_File, Result_str y Result_i32.
            parts.append(file_io_helpers)
        if self.needs_net_io:
            # Después de generic_defs: usa Result_Socket, Result_Listener,
            # Result_str y Result_i32.
            parts.append(net_io_helpers)
        if self._read_bytes_used:
            parts.append(self._read_bytes_helpers_c())
        if self.needs_file_f32:
            parts.append(self._file_f32_c())
        if self.needs_fmt_f64:
            parts.append(fmt_f64_helper)
        if self.needs_fmt_f32:
            parts.append(runtime_c.template_text("fmt_f32"))
        if self.needs_repr_str:
            parts.append(repr_str_helper)
        if self._printed_fns:
            # el nombre de una fn usada como valor (print de una fn o de un
            # Vec/Map de fns); la tabla va después de las decls
            parts.append("typedef void (*ScarAnyFn)(void);\n"
                         "static const char* scar_fn_name(ScarAnyFn f);")
        if self.fmt_defs:
            # prototipos primero (un struct con un Vec de sí mismo: se formatean
            # uno al otro)
            parts.append("\n".join(self.fmt_protos))
            parts.append("\n\n".join(self.fmt_defs))
        if self.needs_builtin_int or self.needs_builtin_int64:
            parts.append(parse_int_core)
        if self.needs_builtin_int:
            parts.append(builtin_int_helper)
        if self.needs_builtin_int64:
            parts.append(builtin_int64_helper)
        if self.needs_arg:
            # después de generic_defs/fmt_defs: usa Option_str_Some/_None
            parts.append(self._arg_helper_c())
        if injected_slots_typedefs:
            # InjectedSlots_<task> necesita Chan_<T> (chan_typedefs, ya emitido).
            parts.append("\n\n".join(injected_slots_typedefs))
        if task_args_typedefs:
            parts.append("\n\n".join(task_args_typedefs))
        parts.append("\n".join(decls))
        if self._fn_wrappers:
            parts.append("\n\n".join(c for _, c, _ in self._fn_wrappers.values()))
        if self._printed_fns:
            parts.append(
                "static const char* scar_fn_name(ScarAnyFn f) {\n"
                + "".join(f"    if (f == (ScarAnyFn){c}) return \"{n}\";\n"
                          for c, n in sorted(self._fns_as_value.items()))
                + "    return \"?\";\n}")
        if extern_guarded_wrappers:
            # Después de decls (llama al símbolo extern) y de extern_guard_helpers;
            # antes de extern_result_wrappers y bodies, que lo llaman.
            parts.append("\n\n".join(extern_guarded_wrappers))
        if extern_result_wrappers:
            # Después de decls: llama al wrapper vigilado.
            parts.append("\n\n".join(extern_result_wrappers))
        if self._live_drop_fwd:
            parts.append("\n".join(self._live_drop_fwd))
        if self._gpu_shaders:
            # después de los helpers de las cuentas, que dan el panic de cada comprobación
            parts.append(self._gpu_cards_c())
            parts.append("\n".join(self._gpu_bodies.values()))
        if self._gpu_divs:
            parts.append(f"static _Thread_local ScarGpulInv scar_gpul_inv[{self._gpu_divs}];")
        parts.append("\n\n".join(bodies))
        if self.is_library:
            parts.append(self._exported_c(fns))
        if task_thread_defs:
            parts.append("\n\n".join(task_thread_defs))
        if self._live_drop_defs:
            parts.append("\n\n".join(self._live_drop_defs))
        if self.has_tasks:
            # al final: lo por tarea que el planificador guarda y repone
            parts.append(runtime_c.template_text("scheduler_tls"))
        late = [n for n in self.prelude_instances if n not in self._prelude_emitted]
        if late:
            # an instance asked for after _prelude_enums_pass would have no functions
            raise CodegenError(f"internal: Option/Result asked for too late: {', '.join(late)}")
        if not needs_scar_malloc and _RE_USES_POOL.search("\n".join(p for p in parts if p is not None)):
            # Lo que decide si hace falta scar_malloc es lo que el C generado usa
            # (una lista de flags se quedaba corta).
            parts[place_pool] = scar_pool_allocator
        if any(p is not None and ("scar_i128" in p or "scar_u64_add_mul" in p) for p in parts):
            # las cuentas exactas de 128 bits, antes de todo lo que las usa
            parts.insert(place_pool, runtime_c.template_text("int128"))
        if self.needs_str_index or self.needs_utf8_len:
            parts.insert(2, _STRC_C)
        if self.is_library:
            # el panic no escribe en stderr (lo da scar_error())
            parts.insert(1, "#define SCAR_LIBRARY 1")
        return _strc_marks("\n\n".join(p for p in parts if p is not None) + "\n",
                            self.needs_str_index or self.needs_utf8_len)


_GPU_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "native", "gpu")


def _gpu_vulkan_c():
    """scar_gpu (Vulkan por dlopen) y el SPIR-V de la librería, pegados en el programa entre
    `#if SCAR_GPU_VULKAN`: con las cabeceras de Vulkan el binario usa la tarjeta; sin ellas (o
    en Windows, sin dlopen) el mismo C se arma con el respaldo en C solo (gpu.c)."""
    def read(name):
        with open(os.path.join(_GPU_DIR, name), encoding="utf-8") as f:
            return f.read()
    body = read("scar_gpu.c").replace("#define _GNU_SOURCE\n", "", 1).replace('#include "scar_gpu.h"\n', "", 1)
    return ("#if !defined(_WIN32) && defined(__has_include)\n"
            "#if __has_include(<vulkan/vulkan.h>) && __has_include(<dlfcn.h>)\n"
            "#define SCAR_GPU_VULKAN 1\n"
            "#endif\n"
            "#endif\n"
            "#ifndef SCAR_GPU_VULKAN\n"
            "#define SCAR_GPU_VULKAN 0\n"
            "#endif\n"
            "#if SCAR_GPU_VULKAN\n"
            + read("scar_gpu.h") + "\n" + body + "\n" + read("spirv_lib.c")
            + "#endif")

