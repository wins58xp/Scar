"""Un módulo de SPIR-V armado por SCAR, sin GLSL ni glslangValidator.

SPIR-V es lo que lee Vulkan: palabras de 32 bits. Cada instrucción es (largo << 16 | código)
seguida de sus operandos; los resultados son números (ids). Este archivo sabe armar un módulo
válido para un shader de cálculo: las secciones en el orden que pide la especificación, los
tipos sin repetir, las constantes, las variables globales y las funciones con bloques de
control estructurado (los `if` y los lazos llevan su bloque de unión, como exige Vulkan).

Lo que define los bits está a la vista: cada FMul y FAdd que se arma con `fop` lleva
NoContraction (la tarjeta no puede juntarlas en un FMA ni reordenarlas), y el módulo declara
SignedZeroInfNanPreserve y, si se pide, DenormPreserve.

Uso: ver spirv/lib.py (el producto por lotes) y spirv/test_builder.py.
"""
import struct

# Códigos de las instrucciones que se usan (SPIR-V 1.5, sección 3.49)
OP = dict(
    Name=5, MemberName=6, ExtInstImport=11, ExtInst=12, MemoryModel=14, EntryPoint=15,
    ExecutionMode=16, Capability=17, TypeVoid=19, TypeBool=20, TypeInt=21, TypeFloat=22,
    TypeVector=23, TypeArray=28, TypeRuntimeArray=29, TypeStruct=30, TypePointer=32,
    TypeFunction=33, ConstantTrue=41, ConstantFalse=42, Constant=43, ConstantComposite=44,
    ConstantNull=46, SpecConstantTrue=48, Function=54,
    FunctionParameter=55, FunctionEnd=56, FunctionCall=57, Variable=59, Load=61, Store=62,
    AccessChain=65, Decorate=71, MemberDecorate=72, CompositeConstruct=80,
    CompositeExtract=81, ConvertFToU=109, ConvertFToS=110, ConvertSToF=111, ConvertUToF=112,
    FConvert=115, Bitcast=124, SNegate=126, FNegate=127, IAdd=128, FAdd=129, ISub=130, FSub=131, IMul=132,
    FMul=133, UDiv=134, SDiv=135, FDiv=136, UMod=137, SRem=138, SMod=139, FRem=140, FMod=141,
    UMulExtended=151, SMulExtended=152, LogicalEqual=164, LogicalNotEqual=165, LogicalOr=166, LogicalAnd=167, LogicalNot=168,
    Select=169, IEqual=170, INotEqual=171, UGreaterThan=172, SGreaterThan=173,
    UGreaterThanEqual=174, SGreaterThanEqual=175, ULessThan=176, SLessThan=177,
    ULessThanEqual=178, SLessThanEqual=179, FOrdEqual=180, FOrdNotEqual=182, FUnordNotEqual=183,
    FOrdLessThan=184, FOrdGreaterThan=186, FOrdLessThanEqual=188, FOrdGreaterThanEqual=190,
    ShiftRightLogical=194, ShiftRightArithmetic=195, ShiftLeftLogical=196, BitwiseOr=197,
    BitwiseXor=198, BitwiseAnd=199, Not=200, ControlBarrier=224, AtomicUMin=237, Phi=245, LoopMerge=246,
    SelectionMerge=247, Label=248, Branch=249, BranchConditional=250, Return=253,
    ReturnValue=254, Unreachable=255,
)

# Enumeraciones
CAP_SHADER = 1
CAP_FLOAT64 = 10
CAP_DENORM_PRESERVE = 4464
CAP_SIGNED_ZERO_INF_NAN_PRESERVE = 4466
CAP_ROUNDING_MODE_RTE = 4467
MODE_LOCAL_SIZE = 17
MODE_DENORM_PRESERVE = 4459
MODE_SIGNED_ZERO_INF_NAN_PRESERVE = 4461
MODE_ROUNDING_MODE_RTE = 4462
SC_INPUT, SC_WORKGROUP, SC_PRIVATE, SC_FUNCTION, SC_PUSH_CONSTANT, SC_STORAGE_BUFFER = 1, 4, 6, 7, 9, 12
DEC_SPEC_ID, DEC_BLOCK, DEC_ARRAY_STRIDE, DEC_BUILTIN, DEC_ALIASED, DEC_NON_WRITABLE = 1, 2, 6, 11, 20, 24
DEC_BINDING, DEC_DESCRIPTOR_SET, DEC_OFFSET, DEC_NO_CONTRACTION = 33, 34, 35, 42
BUILTIN_WORKGROUP_ID, BUILTIN_LOCAL_INVOCATION_ID, BUILTIN_GLOBAL_INVOCATION_ID = 26, 27, 28
SCOPE_DEVICE, SCOPE_WORKGROUP = 1, 2
SEM_ACQUIRE_RELEASE, SEM_WORKGROUP_MEMORY = 0x8, 0x100
GLSL_UMIN, GLSL_UMAX, GLSL_SMIN, GLSL_SMAX = 38, 41, 39, 42
GLSL_FIND_UMSB = 75
GLSL_FABS, GLSL_FLOOR, GLSL_SQRT, GLSL_FMIN, GLSL_FMAX = 4, 8, 31, 37, 40

VERSION_1_5 = 0x00010500


def _string_words(s):
    data = s.encode("utf-8") + b"\0"
    data += b"\0" * (-len(data) % 4)
    return list(struct.unpack(f"<{len(data) // 4}I", data))


class Module:
    """Un módulo de SPIR-V. Las secciones van en el orden de la especificación (2.4)."""

    def __init__(self):
        self.bound = 1
        self.capabilities = []
        self.ext_imports = []
        self.memory_model = []
        self.entry_points = []
        self.exec_modes = []
        self.names = []
        self.annotations = []
        self.globals = []        # tipos, constantes y variables globales, en orden de uso
        self.functions = []
        self._types = {}
        self._consts = {}
        self._glsl = None
        self.interface = []      # variables globales (SPIR-V 1.4+: todas van en OpEntryPoint)

    # --- ids e instrucciones ---
    def new_id(self):
        i = self.bound
        self.bound += 1
        return i

    @staticmethod
    def inst(op, *operands):
        words = []
        for x in operands:
            if isinstance(x, str):
                words += _string_words(x)
            elif isinstance(x, (list, tuple)):
                words += list(x)
            else:
                words.append(x)
        return [(len(words) + 1) << 16 | OP[op]] + words

    def capability(self, cap):
        w = self.inst("Capability", cap)
        if w not in self.capabilities:
            self.capabilities.append(w)

    def glsl(self):
        if self._glsl is None:
            self._glsl = self.new_id()
            self.ext_imports.append(self.inst("ExtInstImport", self._glsl, "GLSL.std.450"))
        return self._glsl

    def name(self, target, text):
        self.names.append(self.inst("Name", target, text))

    def decorate(self, target, dec, *args):
        self.annotations.append(self.inst("Decorate", target, dec, *args))

    def member_decorate(self, target, member, dec, *args):
        self.annotations.append(self.inst("MemberDecorate", target, member, dec, *args))

    # --- tipos (uno por forma; los struct se piden con `struct` y no se juntan) ---
    def _type(self, key, op, *operands):
        if key not in self._types:
            tid = self.new_id()
            self.globals.append(self.inst(op, tid, *operands))
            self._types[key] = tid
        return self._types[key]

    def t_void(self):
        return self._type(("void",), "TypeVoid")

    def t_bool(self):
        return self._type(("bool",), "TypeBool")

    def t_uint(self):
        return self._type(("int", 32, 0), "TypeInt", 32, 0)

    def t_int(self):
        return self._type(("int", 32, 1), "TypeInt", 32, 1)

    def t_float(self):
        return self._type(("float", 32), "TypeFloat", 32)

    def t_double(self):
        return self._type(("float", 64), "TypeFloat", 64)

    def t_vec(self, elem, n):
        return self._type(("vec", elem, n), "TypeVector", elem, n)

    def t_array(self, elem, n):
        return self._type(("array", elem, n), "TypeArray", elem, self.c_uint(n))

    def t_runtime_array(self, elem, stride):
        key = ("rtarray", elem, stride)
        if key not in self._types:
            tid = self._type(key, "TypeRuntimeArray", elem)
            self.decorate(tid, DEC_ARRAY_STRIDE, stride)
        return self._types[key]

    def t_ptr(self, storage, pointee):
        return self._type(("ptr", storage, pointee), "TypePointer", storage, pointee)

    def t_fn(self, ret, *params):
        return self._type(("fn", ret) + params, "TypeFunction", ret, *params)

    def struct(self, members, name=None):
        """Un struct nuevo (dos con los mismos miembros son tipos distintos: sus decoraciones
        pueden diferir, como NonWritable)."""
        tid = self.new_id()
        self.globals.append(self.inst("TypeStruct", tid, *members))
        if name:
            self.name(tid, name)
        return tid

    # --- constantes ---
    def _const(self, ty, bits):
        key = (ty, bits)
        if key not in self._consts:
            cid = self.new_id()
            self.globals.append(self.inst("Constant", ty, cid, bits))
            self._consts[key] = cid
        return self._consts[key]

    def c_uint(self, v):
        return self._const(self.t_uint(), v & 0xFFFFFFFF)

    def c_int(self, v):
        return self._const(self.t_int(), v & 0xFFFFFFFF)

    def c_float(self, v):
        return self._const(self.t_float(), struct.unpack("<I", struct.pack("<f", v))[0])

    def c_double(self, v):
        ty, bits = self.t_double(), struct.unpack("<II", struct.pack("<d", v))
        if (ty, bits) not in self._consts:
            cid = self.new_id()
            self.globals.append(self.inst("Constant", ty, cid, *bits))
            self._consts[(ty, bits)] = cid
        return self._consts[(ty, bits)]

    def c_bool(self, v):
        key = ("bool", bool(v))
        if key not in self._consts:
            cid = self.new_id()
            self.globals.append(self.inst("ConstantTrue" if v else "ConstantFalse", self.t_bool(), cid))
            self._consts[key] = cid
        return self._consts[key]

    def c_null(self, ty):
        """El valor de `ty` con todo en cero."""
        key = ("null", ty)
        if key not in self._consts:
            cid = self.new_id()
            self.globals.append(self.inst("ConstantNull", ty, cid))
            self._consts[key] = cid
        return self._consts[key]

    def c_composite(self, ty, parts):
        key = ("composite", ty) + tuple(parts)
        if key not in self._consts:
            cid = self.new_id()
            self.globals.append(self.inst("ConstantComposite", ty, cid, *parts))
            self._consts[key] = cid
        return self._consts[key]

    def spec_bool(self, spec_id, name):
        """Un bool que se decide al armar el programa en la tarjeta (verdadero si nadie lo cambia): el
        compilador de la tarjeta borra lo que no corre."""
        cid = self.new_id()
        self.globals.append(self.inst("SpecConstantTrue", self.t_bool(), cid))
        self.decorate(cid, DEC_SPEC_ID, spec_id)
        self.name(cid, name)
        return cid

    # --- variables globales ---
    def global_var(self, storage, pointee, name=None, initial=None):
        vid = self.new_id()
        self.globals.append(self.inst("Variable", self.t_ptr(storage, pointee), vid, storage,
                                      *([] if initial is None else [initial])))
        if name:
            self.name(vid, name)
        self.interface.append(vid)
        return vid

    def storage_buffer(self, elem, stride, binding, readonly, name):
        """Un buffer `{ elem x[]; }` en set 0, binding dado. Devuelve la variable."""
        arr = self.t_runtime_array(elem, stride)
        st = self.struct([arr], name)
        self.decorate(st, DEC_BLOCK)
        self.member_decorate(st, 0, DEC_OFFSET, 0)
        if readonly:
            self.member_decorate(st, 0, DEC_NON_WRITABLE)
        var = self.global_var(SC_STORAGE_BUFFER, st, name.lower())
        self.decorate(var, DEC_DESCRIPTOR_SET, 0)
        self.decorate(var, DEC_BINDING, binding)
        return var

    def push_constants(self, count, name="Constantes"):
        """`count` uint seguidos (offsets 0, 4, 8...)."""
        uint = self.t_uint()
        st = self.struct([uint] * count, name)
        self.decorate(st, DEC_BLOCK)
        for i in range(count):
            self.member_decorate(st, i, DEC_OFFSET, 4 * i)
        return self.global_var(SC_PUSH_CONSTANT, st, "t")

    def builtin_input(self, builtin, ty, name):
        var = self.global_var(SC_INPUT, ty, name)
        self.decorate(var, DEC_BUILTIN, builtin)
        return var

    # --- punto de entrada y armado ---
    def compute_entry(self, fn, local_size, denorm_preserve, name="main"):
        self.capability(CAP_SHADER)
        self.capability(CAP_SIGNED_ZERO_INF_NAN_PRESERVE)
        if denorm_preserve:
            self.capability(CAP_DENORM_PRESERVE)
        self.memory_model = self.inst("MemoryModel", 0, 1)   # Logical, GLSL450
        self.entry_points.append(self.inst("EntryPoint", 5, fn.id, name, *self.interface))
        self.exec_modes.append(self.inst("ExecutionMode", fn.id, MODE_LOCAL_SIZE, *local_size))
        self.exec_modes.append(self.inst("ExecutionMode", fn.id, MODE_SIGNED_ZERO_INF_NAN_PRESERVE, 32))
        if denorm_preserve:
            self.exec_modes.append(self.inst("ExecutionMode", fn.id, MODE_DENORM_PRESERVE, 32))
        self.name(fn.id, name)

    def words(self):
        body = []
        for sec in (self.capabilities, self.ext_imports, [self.memory_model], self.entry_points,
                    self.exec_modes, self.names, self.annotations, self.globals):
            for w in sec:
                body += w
        for f in self.functions:
            body += f.words()
        return [0x07230203, VERSION_1_5, 0, self.bound, 0] + body

    def to_bytes(self):
        w = self.words()
        return struct.pack(f"<{len(w)}I", *w)


class Function:
    """Una función con bloques. Las variables de función van al comienzo del primer bloque.

    Control estructurado (lo exige Vulkan): `if_(cond)` y `loop()` devuelven los bloques y
    marcan la unión; el que arma el cuerpo pasa de bloque en bloque con `begin(label)`.
    """

    def __init__(self, module, ret, params=(), name=None):
        self.m = module
        self.ret = ret
        self.fn_type = module.t_fn(ret, *params)
        self.id = module.new_id()
        self.params = [module.new_id() for _ in params]
        self.param_types = list(params)
        self.vars = []
        self.blocks = []          # (label, [instrucciones])
        self.cur = None
        module.functions.append(self)
        if name:
            module.name(self.id, name)
        self.begin(module.new_id())

    # --- bloques ---
    def begin(self, label):
        self.cur = (label, [])
        self.blocks.append(self.cur)
        return label

    def emit(self, op, *operands):
        self.cur[1].append(Module.inst(op, *operands))

    def value(self, op, ty, *operands):
        rid = self.m.new_id()
        self.emit(op, ty, rid, *operands)
        return rid

    def label(self):
        return self.m.new_id()

    # --- variables, cargas y guardados ---
    def local(self, ty, name=None, init=None):
        vid = self.m.new_id()
        self.vars.append(Module.inst("Variable", self.m.t_ptr(SC_FUNCTION, ty), vid, SC_FUNCTION))
        if name:
            self.m.name(vid, name)
        if init is not None:
            self.store(vid, init)
        return vid

    def load(self, ty, ptr):
        return self.value("Load", ty, ptr)

    def store(self, ptr, val):
        self.emit("Store", ptr, val)

    def chain(self, storage, ty, base, *indices):
        return self.value("AccessChain", self.m.t_ptr(storage, ty), base, *indices)

    # --- cuentas ---
    def op(self, name, ty, *args):
        return self.value(name, ty, *args)

    def fop(self, name, a, b, ty=None):
        """FMul/FAdd/FSub/FDiv con NoContraction: el resultado se redondea en el lugar (a f32, o a `ty`)."""
        r = self.value(name, ty or self.m.t_float(), a, b)
        self.m.decorate(r, DEC_NO_CONTRACTION)
        return r

    def ext(self, ty, inst, *args):
        return self.value("ExtInst", ty, self.m.glsl(), inst, *args)

    def barrier(self):
        """barrier() de GLSL en un shader de cálculo: todos los hilos del grupo esperan y la
        memoria compartida queda a la vista."""
        u = self.m.c_uint
        self.emit("ControlBarrier", u(SCOPE_WORKGROUP), u(SCOPE_WORKGROUP),
                  u(SEM_ACQUIRE_RELEASE | SEM_WORKGROUP_MEMORY))

    # --- control estructurado ---
    def if_(self, cond):
        """if cond { ... }: devuelve (bloque_then, bloque_union). Quien llama arma el then
        con begin(then) y termina con branch(union); después begin(union)."""
        then, merge = self.label(), self.label()
        self.emit("SelectionMerge", merge, 0)
        self.emit("BranchConditional", cond, then, merge)
        return then, merge

    def if_else(self, cond):
        then, other, merge = self.label(), self.label(), self.label()
        self.emit("SelectionMerge", merge, 0)
        self.emit("BranchConditional", cond, then, other)
        return then, other, merge

    def branch(self, target):
        self.emit("Branch", target)

    def loop(self):
        """Un lazo: devuelve (cabecera, condicion, cuerpo, continuar, union). La cabecera
        declara la unión y el bloque de continuar; arma:
            begin(cabecera) [loop_header(...)]; begin(condicion) ... branch_cond(c, cuerpo, union)
            begin(cuerpo) ... branch(continuar); begin(continuar) ... branch(cabecera)
            begin(union)"""
        ids = [self.label() for _ in range(5)]
        self.branch(ids[0])
        return tuple(ids)

    def loop_header(self, header, cond_block, merge, cont):
        self.begin(header)
        self.emit("LoopMerge", merge, cont, 0)
        self.branch(cond_block)

    def branch_cond(self, cond, a, b):
        self.emit("BranchConditional", cond, a, b)

    def ret_void(self):
        self.emit("Return")

    # --- armado ---
    def words(self):
        out = Module.inst("Function", self.ret, self.id, 0, self.fn_type)
        for pid, pty in zip(self.params, self.param_types):
            out += Module.inst("FunctionParameter", pty, pid)
        for i, (label, insts) in enumerate(self.blocks):
            out += Module.inst("Label", label)
            if i == 0:
                for v in self.vars:
                    out += v
            for w in insts:
                out += w
        out += Module.inst("FunctionEnd")
        return out
