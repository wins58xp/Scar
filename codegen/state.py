"""Mixin Estado de Codegen (paso C6): el constructor. _iniciar crea todo el
estado de self que los demás mixins leen y escriben, cada atributo con su
comentario de qué es.
"""

from i18n import tr
from parser import ConstDecl, FnDecl, ExternFnDecl, ExternTypeDecl, ExternLibDecl, StructDecl, EnumDecl
from types_ import T_I32, T_VOID, ffi_type_ok
import c_names
import lend

from .common import _CONTINUES, CodegenError, FFI_SUPPORTED_TYPES


class State:
    def __init__(self, program, library=False):
        # El codegen trabaja sobre una copia con los nombres del usuario
        # protegidos (c_names.py); un error los muestra como el
        # usuario los escribió.
        program, self.c_names_map = c_names.protect(program)
        self.is_library = library  # cli.py build --lib (una .so con las export fn)
        try:
            self._init_state(program)
        except CodegenError as e:
            raise CodegenError(self.c_names_map.unprotect(str(e))) from None

    def _init_state(self, program):
        self._init_types(program)
        self._init_emission()
        self._init_ownership()
        return self._init_analysis_and_registry(program)

    def _init_types(self, program):
        """El programa, los structs y enums, los genéricos (plantillas e
        instancias) y las fn como valor."""
        self.program = program
        self.has_lend = lend.mark(program.items)   # hay algún `lend`: lend.c
        self._reassignments = None   # ver _alcanza_lugar
        self.structs = {}       # nombre -> {campo: TypeAnn}, en orden de declaración
        self.struct_names = set()  # todos los struct no genéricos del programa (2.7)
        self.enum_names = set()    # todos los enums del programa (2.7)
        # 2.7: las funciones auxiliares de los tipos recursivos (recursive.py)
        self._pend_extra_protos = []
        self._pend_extra_defs = []
        self.enums = {}         # nombre de C del enum -> [(variante, [tipos de sus datos])]
        # the instances of the prelude enums ('Option_i32' -> 'Option'): they are
        # in self.enums like any enum; their functions come after the bodies
        self.prelude_instances = {}
        self._prelude_emitted = set()
        self.prelude_ctors = []
        # Struct genérico ('struct Caja<T>'): acá va la plantilla cruda, con T sin
        # sustituir. self.structs solo tiene structs concretos ('Caja_i32'): cada
        # instancia se monomorfiza al primer uso (_ensure_generic_struct_instance).
        self.tables = {}        # las tablas constantes: nombre -> ConstDecl
        self.arrays = {}        # de esos, los Array<T, N>: nombre -> (tipo del elemento, largo)
        self.generic_structs = {}  # nombre -> {"type_params": [str,...], "fields": {campo: TypeAnn}}
        # Enum genérico ('enum Arbol<T>', pieza 3 de la 2.7): la plantilla cruda;
        # cada instancia ('Arbol_i32') va a self.enums al primer uso
        # (_ensure_generic_enum_instance) y desde ahí es un enum como cualquiera.
        self.generic_enums = {}  # nombre -> {"type_params": [str,...], "variants": [(variante, [TypeAnn])]}
        # (nombre, tuple(args concretos)) -> nombre de C ya generado ('Caja_i32')
        self.generic_struct_instances = {}
        # Un struct genérico concreto es SIEMPRE su struct monomorfizado (Nodo<f64>
        # es Nodo_f64), así Vec, campos, firmas y Chan lo tratan como a cualquier
        # struct. _generic_origin dice de qué plantilla salió cada uno;
        # _tbind, los T de la instancia de fn genérica que se está generando.
        self._generic_origin = {}
        self._tbind = None
        self.generic_fn_bindings = {}
        # Fn genérica ('fn bar<T>'): la firma cruda más el FnDecl. No entra en
        # fn_sigs (que solo tiene tipos concretos): cada instancia se genera al
        # llamarla con tipos concretos (_ensure_generic_fn_instance).
        self.generic_fns = {}  # nombre -> {"type_params": [...], "params": [...], "ret": TypeAnn, "decl": FnDecl}
        # (nombre, tuple(args concretos)) -> nombre de C de la instancia
        self.generic_fn_instances = {}
        # nombre de C de la instancia -> FnDecl clon (mismo cuerpo, otro nombre);
        # generate() los compila como a cualquier fn
        self.generic_fn_decls = {}
        self.fn_sigs = {}       # nombre -> (param_types: list[TypeAnn], ret: TypeAnn)
        self.generic_types = {}  # (nombre, TypeAnn interno) -> nombre de tipo C (ej. "Result_i32")
        self.generic_defs = []   # funciones de Option/Result (constructores, free), en orden de primer uso
        # Las definiciones de tipos de C (Option/Result, Vec, Map, los structs y
        # enums, los fn con algo de esos en la firma): nombre de C -> (texto,
        # tipos de C que lleva adentro). Salen ordenadas por lo que cada una
        # necesita (_type_defs_in_order).
        self.type_defs = {}
        self.fmt_protos = []     # sus prototipos, antes de todas las definiciones
        # fn usadas como valor: nombre de C -> nombre a imprimir ("<fn x>")
        self._fns_as_value = {}
        self._printed_fns = False  # la tabla solo se emite si algo imprime una fn
        # envoltorios de las fn usadas como valor cuyo retorno con dueño puede no
        # ser nuevo: copian el resultado, para cumplir el contrato de retorno
        self._fn_wrappers = {}
        self.fmt_defs = []       # formateadores de print() para tipos genéricos
        self.fmt_registered = set()
        self.struct_fmt_registered = set()  # nombres de struct con scar_fmt_<Name> ya emitido
        self.needs_builtin_int = False
        self.needs_builtin_int64 = False
        self.needs_arg = False  # arg(i) -> scar_arg(), main(argc, argv)
        self.needs_option_str_free = False  # Option_str_free usa scar_free
        self.needs_rand = False  # rand(): scar_rand() y la siembra de main
        self.needs_math_f32 = False  # exp, ln, sin y cos de f32 (native/runtime/math_f32.c)
        self.needs_exp_ln = False  # exp/ln: scar_exp y scar_ln (native/runtime/exp_ln.c)
        self.needs_now = False   # now(): scar_now(), propio (no depende de si hay tasks)
        self.needs_cpu_count = False   # cpu_count(): scar_cpu_count (cpu_count.c)
        self.needs_core = False   # pin_core(k): scar_pin_core (core.c)
        self.needs_fmt_f64 = False   # %g de C no agrega ".0"; Python sí (str(5.0) == "5.0")
        self.needs_fmt_f32 = False   # scar_fmt_f32: un f32 con sus cifras (0.1, no 0.10000000149011612)
        self.needs_min_max_f32 = False  # scar_min_f32/scar_max_f32 (solo si el programa los usa)
        self.needs_repr_str = False  # repr() de Python: comillas simples o dobles según el texto
        self.tmp_counter = 0
        self.cur_ret_ty = None   # tipo de retorno de la fn que se está generando
        self._if_simple = None  # Ver IfStmt (else if plano)
        self.cur_fn_name = None  # nombre de la fn/task que se está generando (ver ReturnStmt, copia de StrLit fresca)
        self.task_sigs = {}     # como fn_sigs; una task solo se llama con spawn
        self.task_decls = {}    # nombre -> FnDecl, para emitir su wrapper de pthread
        self.gpu_fns = {}       # nombre -> FnDecl de cada `gpu fn` (gpu_launch.c)
        self._gpu_writes = None  # qué GpuVec escribe cada gpu fn (gpu_fn.written_params), al primer launch
        self._gpu_shaders = {}   # gpu fn que se lanza -> su Shader, o por qué no corre en la tarjeta
        self._lends = []        # los `lend` abiertos: el nombre en C de cada uno
        self._piece_starts = {}  # id de un pedazo de `lend mut` -> el temporal con su `a` (_gen_spawn_slices)
        self._lend_names = {}   # el serial de un `lend` -> su nombre en C (para sus pedazos)
        self._gpu_divs = 0      # cuántas / y % de i32 hay en las gpu fn (_gpu_div_c)
        self._gpu_bodies = {}   # gpu fn que se lanza -> su lazo en C (_gpu_body, gpu_launch.c)
        self._gpu_now = False   # se genera una gpu fn: cada sentencia anota su línea
        self._frame_now = False  # la fn tiene su ScarFrame (tls.c): cada sentencia deja su línea
        self._frame_lines = []   # (línea, si es un loop) de las sentencias que se generan, de afuera adentro

    def _init_emission(self):
        """Lo que el programa usa (tasks, canales, builtins: los needs_*) y lo que
        se va emitiendo (typedefs y funciones de Chan, Vec, Map, clones, vivas)."""
        # task -> {T interno del Chan<T> -> campo} de su struct InjectedSlots_<task>
        # (solo tasks con `accepts`). Lo llena _gen_injected_slots_struct y lo leen
        # inject_chan()/accept_chan().
        self.task_accept_slots = {}
        # has_tasks decide si se emiten TaskContext, arena y setjmp. Una librería
        # usa siempre el runtime con tareas: su estado es por hilo y se
        # puede llamar en paralelo desde varios hilos.
        self.has_tasks = self.is_library
        self.needs_sleep = False  # se llamó sleep(): emitir scar_sleep() aunque no haya tasks
        self.needs_idiv = False  # división i32/i32: necesita scar_idiv() con panic real
        self.needs_to_i32 = False  # to_i32(x): scar_to_i32 con chequeo de rango
        self.needs_chr_ord = False  # chr()/ord(): scar_chr/scar_ord
        self.needs_shift = False  # << / >> con corrimiento no constante: scar_shl/scar_shr
        self._uses_sar_k = False   # >> con corrimiento literal: scar_sar_k
        self.needs_file_f32 = False  # f.read_f32 / f.write_f32 (file_f32.c)
        self._read_bytes_used = set()  # read_bytes() usado en "file"/"socket"
        self.needs_imod = False  # módulo i32/i32: necesita scar_imod() con panic real
        self.needs_iarith = False  # +,-,* y negación de i32 con panic por overflow
        self.needs_i64 = False  # aritmética, bits y conversiones de i64 (_i64_helpers_c)
        self.unsigned_used = set()  # los sin signo con cuentas, bits o conversiones (_sin_signo_helpers_c)
        self.signed_used = set()  # i16 con cuentas, bits, abs o conversiones (_con_signo_helpers_c)
        self.min_max_signed = set()  # i16 en min/max (_abs_min_max_helpers_c)
        self.min_max_unsigned = set()  # los sin signo con abs/min/max (scar_abs_<T>, scar_min_<T>...)
        self.needs_abs_min_max = False  # abs/min/max (_abs_min_max_helpers_c)
        self.needs_str_concat = False  # str + str: necesita scar_str_concat() (malloc)
        self.needs_str_cmp = False  # str == str: necesita scar_str_cmp_own()
        self.needs_str_index = False  # s[i]: necesita scar_str_index() (malloc + panic en rango)
        self.needs_shared = False  # un Shared: el runtime de shared.c
        self.needs_gpu = False  # Gpu/GpuVec: el runtime de gpu.c (y scar_gpu.c con Vulkan)
        self._uses_shared = None  # ¿el programa nombra un Shared? (_programa_usa_compartida)
        self.needs_utf8_len = False  # len(s)/s.len(): caracteres, no bytes (scar_utf8_len)
        # Alguna task recibe un str: gen_fn emite un scar_free() condicional para
        # él, y hace falta el pool allocator aunque nada más lo use.
        self.needs_task_str_free = False
        # True mientras se genera el cuerpo de main en un programa con tasks: cada
        # `return` (a cualquier profundidad) emite antes el epílogo de la raíz, que
        # si no quedaría inalcanzable.
        self.in_main_root_scope = False
        self._live_drop_cache = {}  # (tipo, origen) -> scar_drop_N
        self._live_drop_defs = []
        self._live_drop_fwd = []
        self._live_out = None
        self._live_fn_on = False
        # tipos de los BinOp mientras se genera una expresión (ver infer y gen_expr)
        self._infer_cache = None
        self._live_pub = {}
        self._live_hist = {}
        self.pending_expr_temps = []  # temporales de la sentencia en curso (ver _flush_pending_expr_temps)
        self.chan_types = {}     # (Chan, T) -> nombre de tipo C (ej. "Chan_i32")
        self.chan_defs = []      # funciones de Chan<T> (primitivo/str), en orden de primer uso
        # Typedefs de Chan_<T> (solo el puntero), separados de sus funciones:
        # Option<Chan<T>> los necesita antes de los tipos ordenados, y las
        # funciones de Chan<T> van después, porque usan Option_<T>.
        self.chan_typedefs = []
        # Chan<Struct>: el nodo de la cola guarda el struct por valor, así que sus
        # funciones van después de los tipos (necesitan el struct completo).
        self.chan_struct_defs = []
        # Un typedef de puntero a función por cada firma 'fn(...) -> U' distinta
        # (ver _fn_c_type).
        self.fn_types = {}   # tuple(TypeAnn de params+retorno) -> nombre de tipo C
        self.fn_typedefs = []
        self.uses_chan = False   # con has_tasks: pthread y -lpthread (un canal usa mutex)
        self.uses_pipe = False       # ScarPipe, scar_pipe_new() y <unistd.h>
        self.needs_read_pipe = False  # scar_read_pipe() y <sys/select.h>
        self.needs_file_io = False   # ScarFile, scar_file_*() y <errno.h>
        self.needs_net_io = False    # ScarSocket, ScarListener, scar_tcp_*() y los #include de red
        self.vec_types = {}      # (Vec, T) -> nombre de tipo C (ej. "Vec_i32")
        self.vec_defs = []       # typedefs + funciones de Vec<T> (primitivo/str/Chan<U>), en orden de primer uso
        # Funciones de Vec<Struct>: el arreglo guarda los structs por valor, así
        # que van después de los tipos (sizeof y copia necesitan el struct
        # completo). El typedef de Vec_<Struct> es uno de los tipos ordenados.
        self.vec_struct_defs = []
        # Funciones de Vec que salen solo si el programa las usa, al final de los
        # tipos: scar_vec_chunk_<T> de los Vec que no son de números (los de números
        # lo traen con suma y punto), scar_vec_accumulate_<T> de los de enteros y
        # scar_vec_fill_<T>
        self.vec_chunk_defs = {}
        # Prototipos de scar_vec_free_<T>: {Struct}_free los llama para un
        # campo Vec<Struct>, y la definición recién viene en vec_struct_defs.
        self.vec_struct_free_fwd_decls = []
        # Lo mismo para Map<K,V>
        self.map_free_fwd_decls = []
        self.map_types = {}      # (Map, K, V) -> nombre de tipo C (ej. "Map_str_i32")
        self.map_defs = []       # typedefs + funciones de Map<K,V>, en orden de primer uso
        # Liberadores (void(*)(void*)) del valor que devuelve una task sin join
        # cuando ese valor tiene datos propios (Vec, Map, str), uno por tipo.
        # Van después de vec_struct_defs.
        self.retval_free_defs = []
        self._retval_free_names = {}
        # Clones profundos de Vec<T>/Map<K,V> que usa {T}_clone; van al
        # final, con sus prototipos.
        self.clone_defs = []
        self.clone_protos = []
        self._clone_names = {}
        self.needs_map_runtime = False  # scar_hash_*(), una vez para todos los Map

    def _init_ownership(self):
        """El estado de propiedad: dueñas por scope, alias, shadowing, loops
        abiertos."""
        # ---- Propiedad: quién libera cada valor ----
        # Un frame por función/task y por cada bloque anidado, con las variables
        # de ese bloque que son dueñas de un valor del heap (struct, Vec, Map, str
        # propio...), con su origen. Al cerrar el bloque se liberan.
        self.owner_stack = []

        # nombre -> índice del frame de owner_stack donde nació la dueña (ver
        # _mark_owner, _decl_frame_of). Se reinicia en cada gen_fn.
        self._decl_frame = {}
        self._str_mut_promoted = set()
        self._unmarked = set()   # ver _unmark_owner

        # Alias de structs: `let b = a` de un struct que no es dueño -> la raíz
        # real de la que b toma prestado. Solo se consulta en un
        # `return` que devuelve el alias (_returned_owner_names). Se reinicia en
        # cada gen_fn.
        self._alias_root = {}
        # Mientras se genera el lado derecho de un `let` que sombrea a una
        # variable del mismo bloque: nombre -> temporal de C con el valor viejo
        # (_gen_stmts_shadow_safe).
        self._shadow_rhs = {}
        # Shadowing entre bloques (un `let r` dentro de un if que tapa a una r de
        # afuera): (frame de la vieja, nombre) -> (temporal con su valor, frame que
        # la sombrea). Lo usa _live_owners_at_return; caduca al cerrar ese frame.
        self._shadow_free_alias = {}

        # Loops abiertos: {idx, pad, out, flags}. El cuerpo de un loop se genera
        # una vez y corre N veces: una variable de afuera que el cuerpo mueve lleva
        # un flag de C, declarado antes del loop. Se reinicia en gen_fn.
        self._loop_frames = []

    def _init_analysis_and_registry(self, program):
        """Los análisis previos (fresh_str, fresh_owned, consumidos), las
        temporales por sentencia, las extern fn, y el registro de cada
        declaración del programa con sus workers de FFI aislado."""
        # Análisis previos a generar (generate() los corre antes que cualquier fn,
        # porque una fn puede llamar a otra declarada más abajo). Ausencia =
        # "no se sabe" = no se libera.
        # fresh_str_fns: fn/task -> True si su str devuelto es siempre nuevo.
        self.fresh_str_fns = {}

        # fresh_owned_fns: lo mismo para struct/Vec/Map.
        self.fresh_owned_fns = {}
        self.fn_ownership = {}  # nombre -> fresh_owned.FnOwnership
        self.consumed_params = {}  # nombre -> índices de params struct consumidos
        # nombre -> índices de params Vec/Map que la fn recibe prestados
        # (fresh_owned.resolve_contenedores_prestados)
        self.borrowed_containers = {}
        self._borrowed_vecs_of = {}  # fn -> nombres de sus parámetros Vec prestados
        # lo que liga un `match o { Some(f) => ... }` / `while let Some(f) = o` cuando
        # es un Vec que sigue siendo de `o`: en C, un puntero al Vec de adentro de o
        self._bound_ptrs = set()
        self._unptr = set()  # nombres de lo prestado por puntero tapados por un `let`
        self._lend_late = {}  # id(Call) -> temporales de Vec/Map prestados sin sentencia que los suelte
        # True solo mientras se genera una sentencia que libera sus temporales al
        # terminar (let, asignación, return, expresión suelta). Nunca en la
        # condición de un if/while ni en los límites de un for: lo que se emite
        # ahí queda antes del `while (...)` y se evaluaría una sola vez.
        self._can_capture_arg_temps = False
        # Parámetro consumido -> flag de C "todavía es mío" (ver gen_fn), y flags
        # a apagar al terminar la sentencia que lo transfirió.
        self._consume_flags = {}
        self._pending_flag_clears = []
        # Lo que liga un brazo sobre o (un match, también un while let) cuando es
        # el contenido de o: moverlo lo saca de o (_emit_take).
        self._opt_payload_of = {}
        self._take_result = {}  # dueña Result<Struct> cuyo Ok(x) se puede mover -> el struct
        self._call_instance = {}  # id de una llamada a una fn genérica -> su instancia
        # Los datos de enum ligados como vista (Enums._let_dato_de_enum) en
        # _opt_payload_of, como pila: (nombre, profundidad de owner_stack, lo que
        # había antes con ese nombre o None). Al cerrar el scope se restaura.
        self._enum_views = []
        self.map_names = {}  # c_name de un Map -> (entrada, sufijo, K, V)
        self._pending_takes = []
        # vistas de enum ya vaciadas antes de soltar el valor viejo (2c)
        self._taken_early = set()
        # campos de una vista de enum (`actual = n.sig`) ya vaciados antes de
        # soltar el valor viejo (2c): id() de la expresión
        self._neutralized_early = set()
        # caminos (tuplas de _field_path) de los `X.f = ...` que se están generando
        self._field_reassign_targets = []

        # ---- FFI ----
        self.extern_sigs = {}   # nombre -> (param_types: list[TypeAnn], ret: TypeAnn)
        self.extern_libs = set()  # nombres de librería para -l<lib> al linkear (from "...")
        # extern fn -> su librería (None si no declara `from`, como la libc), para
        # mandar cada llamada al worker aislado que le toca.
        self.extern_fn_library = {}
        # Librería -> sus extern fn en orden de aparición. Ese orden es el índice
        # del protocolo de pipe: tiene que ser el mismo que usa el worker
        # (ffi_worker.py). Una función sin `from` no tiene worker.
        self.extern_fns_by_library = {}
        # Librerías que corren en un worker aislado: todas salvo las declaradas
        # `en_proceso`. Se llena al final de _iniciar (hace falta haber visto
        # todas las extern fn).
        self.pipe_isolated_libs = set()
        self.in_process_libs = set()  # declaradas con `extern lib "x" en_proceso`
        # Lo llena compile_file() antes de generate(): librería -> ruta del binario
        # del worker, que generate() pega en scar_ffi_worker_start_all().
        self.ffi_worker_paths = {}
        # extern fn con retorno Result<T> que el programa llama: solo esas
        # necesitan su scar_extern_wrap_<nombre>.
        self.extern_result_wrap_needed = set()
        self.extern_types = {}  # nombre -> ExternTypeDecl (typedef void* Nombre;)

        # Primero los `extern type`, después los struct (cada grupo en el orden
        # del fuente) y después lo demás: el C declara todos los struct antes que
        # las fns, así que una fn puede recibir un struct declarado más abajo.
        def _record_order(it):
            if isinstance(it, ExternTypeDecl):
                return 0
            if isinstance(it, (StructDecl, EnumDecl)):
                return 1
            return 2
        # Dos pasadas (2.7, pieza 1): todos los nombres de struct se conocen antes
        # de validar cualquier campo, así un struct puede tener un campo de un
        # struct declarado más abajo o de sí mismo (Option<Nodo>, Vec<Nodo>). El C
        # lo permite porque cada struct va por puntero y todo se declara por
        # adelantado. Van en un conjunto aparte y no en self.structs, para no
        # cambiar el orden en que se registran (y se emiten) los structs.
        self.struct_names = {
            item.name for item in program.items
            if isinstance(item, StructDecl) and not item.type_params}
        # lo mismo con los enums (2.7): un struct puede tener un campo enum y un
        # enum un dato struct, en cualquier orden
        self.enum_names = {item.name for item in program.items
                           if isinstance(item, EnumDecl) and not item.type_params}
        # las plantillas de los enums genéricos, antes que nada: cualquier tipo
        # que se canonice (un campo, una firma) puede nombrar una instancia. Y
        # el nombre de cada struct genérico (sus campos se llenan al
        # registrarlo): una plantilla puede nombrarse a sí misma (`hijos:
        # Vec<Nodo<T>>`, pieza 3) o a otra de más abajo.
        for item in program.items:
            if isinstance(item, StructDecl) and item.type_params:
                self.generic_structs[item.name] = {
                    "type_params": list(item.type_params), "fields": {}}
        for item in program.items:
            if isinstance(item, EnumDecl) and item.type_params:
                self.generic_enums[item.name] = {
                    "type_params": list(item.type_params),
                    "variants": [(v, list(ts)) for v, ts in item.enum_variants]}
        for item in sorted(program.items, key=_record_order):
            self._register_item(item)

        # Cada librería va al worker aislado salvo que se declare `extern lib
        # "x" en_proceso`. Si no se puede aislar (callback, struct por valor) y no
        # se declaró, el checker ya lo rechazó; esto es la red de seguridad.
        for lib, decls_ in self.extern_fns_by_library.items():
            if lib in self.in_process_libs:
                continue
            if not self._library_pipe_eligible(decls_):
                raise CodegenError(
                    tr(f"the library \"{lib}\" cannot run isolated (it receives a callback "
                    f"or a struct by value): declare it with extern lib \"{lib}\" in_process",
                        f"la librería \"{lib}\" no puede correr aislada (recibe un callback "
                    f"o un struct por valor): declárala con extern lib \"{lib}\" in_process"))
            self.pipe_isolated_libs.add(lib)
        # Índice de cada función dentro de su librería: el mismo que usa
        # ffi_worker.build_worker_source para el switch del worker.
        self.ffi_worker_index_of = {
            lib: {d.name: i for i, d in enumerate(decls_)}
            for lib, decls_ in self.extern_fns_by_library.items()
            if lib in self.pipe_isolated_libs
        }

    def _register_item(self, item):
        """Registra una declaración del programa: un struct (o su plantilla genérica),
        una librería o un tipo extern, una fn (o su plantilla genérica) o una
        extern fn."""
        _r = self._register_struct(item)
        if _r is not _CONTINUES:
            return _r
        _r = self._register_extern_lib_type(item)
        if _r is not _CONTINUES:
            return _r
        return self._register_fn(item)

    def _register_struct(self, item):
        """Un struct: su plantilla si es genérico, o sus campos (con el chequeo de
        tipos soportados) y, si viene de un enum, sus variantes."""
        if isinstance(item, ConstDecl):
            self.tables[item.name] = item
            return
        if isinstance(item, StructDecl):
            if item.type_params:
                # Un campo cuyo tipo es un T (o lleva un T adentro, como Vec<T>) se
                # valida con _type_supported_generic_field: T recién es un tipo real en
                # cada instancia.
                fields = {}
                for f_name, f_ty in item.fields:
                    if not self._type_supported_generic_field(f_ty, item.type_params):
                        raise CodegenError(
                            tr(f"generic struct '{item.name}': the field '{f_name}' "
                            f"has type {f_ty!r}, not supported yet by the "
                            "C backend for generic structs.",
                                f"struct genérico '{item.name}': el campo '{f_name}' "
                            f"tiene type_name {f_ty!r}, todavía no soportado por el "
                            "backend de C para structs genéricos.")
                        )
                    fields[f_name] = f_ty
                self.generic_structs[item.name] = {
                    "type_params": list(item.type_params),
                    "fields": fields,
                }
                return
            fields = {}
            for f_name, f_ty in item.fields:
                f_ty = self._canon(f_ty)  # Tape<f64> -> Tape_f64
                if not self._type_supported(f_ty):
                    raise CodegenError(
                        tr(f"struct '{item.name}': the field '{f_name}' has type "
                        f"{f_ty!r}, not supported yet by the C backend "
                        "(or it is a struct that has not been declared yet "
                        "higher up in the file — structs must be declared "
                        "in the order in which they are used as fields).",
                            f"struct '{item.name}': el campo '{f_name}' tiene tipo "
                        f"{f_ty!r}, todavía no soportado por el backend de C "
                        "(o es un struct que todavía no fue declarado más "
                        "arriba en el archivo — los struct deben declararse "
                        "en el orden en que se usan como campo).")
                    )
                fields[f_name] = f_ty
            self.structs[item.name] = fields
            if item.array is not None:
                self.arrays[item.name] = item.array
            return
        if isinstance(item, EnumDecl):
            if item.type_params:
                return  # la plantilla ya está en generic_enums; cada instancia, al usarla
            # Un enum (2.7, tipo propio): en C, una unión con tag (gen_enum)
            variants = []
            for var, kinds in item.enum_variants:
                canon = []
                for j, t in enumerate(kinds):
                    t = self._canon(t)
                    if not self._type_supported(t):
                        raise CodegenError(
                            tr(f"enum '{self.c_names_map.display(item.name)}': data {j + 1} of the "
                            f"variant '{var}' has type {t!r}, not supported yet by "
                            "the C backend.",
                                f"enum '{self.c_names_map.display(item.name)}': el dato {j + 1} de la "
                            f"variante '{var}' tiene tipo {t!r}, todavía no soportado por "
                            "el backend de C."))
                    canon.append(t)
                variants.append((var, canon))
            self.enums[item.name] = variants
            return
        return _CONTINUES

    def _register_extern_lib_type(self, item):
        """Una librería declarada con `extern lib` o un `extern type` (un handle
        opaco)."""
        if isinstance(item, ExternLibDecl):
            # `extern lib "x" en_proceso`: sin worker aislado
            self.in_process_libs.add(item.library)
            return
        if isinstance(item, ExternTypeDecl):
            # el checker ya validó los choques de nombre; el backend solo lo registra
            # para c_type() y el typedef
            self.extern_types[item.name] = item
            return
        return _CONTINUES

    def _register_fn(self, item):
        """Una fn (o su plantilla genérica) con su firma, o una extern fn con sus
        chequeos de frontera."""
        if isinstance(item, FnDecl):
            if item.is_gpu:
                self.gpu_fns[item.name] = item
            if item.type_params:
                # Fn genérica: los tipos con T se validan con
                # _type_supported_generic_field y la fn no entra en fn_sigs (cada
                # instancia sí, al generarse).
                raw_params = [p.type_ann or T_I32 for p in item.params]
                raw_ret = item.return_type or T_VOID
                for p_name, p_ty in zip((p.name for p in item.params), raw_params):
                    if not self._type_supported_generic_field(p_ty, item.type_params):
                        raise CodegenError(
                            tr(f"generic fn '{item.name}': the parameter '{p_name}' "
                            f"has type {p_ty!r}, not supported yet by the "
                            "C backend for generic functions.",
                                f"fn genérica '{item.name}': el parámetro '{p_name}' "
                            f"tiene type_name {p_ty!r}, todavía no soportado por el "
                            "backend de C para funciones genéricas.")
                        )
                if not self._type_supported_generic_field(raw_ret, item.type_params):
                    raise CodegenError(
                        tr(f"generic fn '{item.name}': the return type "
                        f"{raw_ret!r} not supported yet by the C backend "
                        "for generic functions.",
                            f"fn genérica '{item.name}': el tipo de retorno "
                        f"{raw_ret!r} todavía no soportado por el backend de C "
                        "para funciones genéricas.")
                    )
                if item.is_task:
                    # Task genérica: cada spawn con tipos concretos genera una instancia que
                    # es una task común.
                    self.has_tasks = True
                self.generic_fns[item.name] = {
                    "type_params": list(item.type_params),
                    "params": raw_params,
                    "ret": raw_ret,
                    "decl": item,
                    "is_task": bool(item.is_task),
                }
                return
            params = [self._canon(p.type_ann or T_I32) for p in item.params]
            ret = self._canon(item.return_type or T_VOID)
            for p_name, p_ty in zip((p.name for p in item.params), params):
                if not self._type_supported(p_ty):
                    raise CodegenError(
                        tr(f"'{item.name}': the parameter '{p_name}' has type "
                        f"{p_ty!r}, not supported yet by the C backend.",
                            f"'{item.name}': el parámetro '{p_name}' tiene type_name "
                        f"{p_ty!r}, todavía no soportado por el backend de C.")
                    )
            if not self._type_supported(ret):
                raise CodegenError(
                    tr(f"'{item.name}': the return type {ret!r} not supported yet "
                    "by the C backend.",
                        f"'{item.name}': el tipo de retorno {ret!r} todavía no "
                    "soportado por el backend de C.")
                )
            if item.is_task:
                self.task_sigs[item.name] = (params, ret)
                self.task_decls[item.name] = item
                self.has_tasks = True
            else:
                self.fn_sigs[item.name] = (params, ret)
        elif isinstance(item, ExternFnDecl):
            # El backend vuelve a validar la frontera FFI, que es más chica que lo
            # que soporta en general (FFI_SUPPORTED_TYPES, o un `extern type`).
            if item.abi != "C":
                raise CodegenError(
                    tr(f"extern '{item.name}': ABI {item.abi!r} not supported "
                    "by the C backend, only \"C\".",
                        f"extern '{item.name}': ABI {item.abi!r} no soportada "
                    "por el backend de C, solo \"C\".")
                )
            params = []
            for p in item.params:
                ffi_ok = p.type_ann is not None and (ffi_type_ok(p.type_ann, self.structs, self.extern_types)
                                                     or self._is_ffi_vec(p.type_ann))
                if not ffi_ok:
                    raise CodegenError(
                        tr(f"extern '{item.name}': the parameter '{p.name}' has "
                        f"type {p.type_ann!r}, not supported at the FFI boundary "
                        f"(supported: {sorted(FFI_SUPPORTED_TYPES)}, or a type "
                        f"declared with 'extern type').",
                            f"extern '{item.name}': el parámetro '{p.name}' tiene "
                        f"type_name {p.type_ann!r}, no soportado en la frontera FFI "
                        f"(soportados: {sorted(FFI_SUPPORTED_TYPES)}, o un tipo "
                        f"declarado con 'extern type').")
                    )
                params.append(p.type_ann)
            ret = item.return_type or T_VOID
            if ret.name == "Result":
                # Result<T> como retorno de una extern fn: un NULL de C se vuelve Err.
                # Solo vale si T es un puntero en C (str o un `extern type`): un
                # Result<i32> no tiene un valor que distinga el error de un 0 legítimo.
                inner = ret.args[0] if ret.args else None
                inner_ptr_ok = inner is not None and (
                    inner.name == "str"
                    or (inner.name in self.extern_types and not inner.args)
                )
                if not inner_ptr_ok:
                    raise CodegenError(
                        tr(f"extern '{item.name}': Result<{inner!r}> not supported "
                        f"by the C backend -- the automatic NULL check "
                        f"only applies to a T representable as a pointer "
                        f"('str' or a type declared with 'extern type').",
                            f"extern '{item.name}': Result<{inner!r}> no soportado "
                        f"por el backend de C -- el chequeo automático de NULL "
                        f"solo aplica a T representable como puntero "
                        f"('str' o un tipo declarado con 'extern type').")
                    )
            else:
                ret_ffi_ok = ret.name == "void" or ffi_type_ok(ret, self.structs, self.extern_types)
                if not ret_ffi_ok:
                    raise CodegenError(
                        tr(f"extern '{item.name}': the return type {ret!r} is not "
                        f"supported at the FFI boundary (supported: "
                        f"{sorted(FFI_SUPPORTED_TYPES)}, a type declared with "
                        f"'extern type', Result<T> of one of those types, or "
                        f"empty for 'void').",
                            f"extern '{item.name}': el tipo de retorno {ret!r} no "
                        f"soportado en la frontera FFI (soportados: "
                        f"{sorted(FFI_SUPPORTED_TYPES)}, un tipo declarado con "
                        f"'extern type', Result<T> de uno de esos tipos, o "
                        f"vacío para 'void').")
                    )
            self.extern_sigs[item.name] = (params, ret)
            self.extern_fn_library[item.name] = item.library
            if item.library:
                self.extern_libs.add(item.library)
                self.extern_fns_by_library.setdefault(item.library, []).append(item)
