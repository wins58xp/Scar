"""El build nativo: SCAR -> C -> gcc -> binario (paso C6).

compile_file() junta los módulos (`use`), corre el checker, genera el C con
Codegen.generate() y lo compila. Acá vive todo lo que llama a un compilador
de C: las flags del build (_cc_command, flags_semantica_f64, que también usan
la CI y el fuzzer) y los workers de FFI aislado. La foto del C no pasa por
acá (no compila): esto lo cubre la etapa build de scripts/ci.py.
"""

from i18n import tr
import os
import shutil
import subprocess
import sys

from type_checker import check as type_check
import error_messages
import ffi_worker
import native_libs
from . import Codegen
from .common import CodegenError

IS_WINDOWS = os.name == "nt"


def _read_join_timeout_env():
    """SCAR_JOIN_TIMEOUT, con la misma regla que
    interpreter._read_join_timeout_env (duplicada: codegen no importa el
    intérprete). cli.py fija la misma variable para los dos."""
    raw = os.environ.get("SCAR_JOIN_TIMEOUT")
    if raw is None:
        return 8.0
    try:
        value = float(raw)
    except ValueError:
        return 8.0
    if value <= 0:
        return 8.0
    return value


def f64_semantics_flags(c_compiler):
    """Las opciones que fijan la semántica de f64 del C generado, las
    mismas en todo lugar que lo compila (este build, la CI, el fuzzer):
    cada operación se redondea por separado según IEEE-754, como el
    intérprete.

    -ffp-contract=off: sin FMA.
    -frounding-math (solo gcc): gcc reescribía `0.0 - x` como
    `-x` (`0.0 - i` con i = 0 daba -0.0) y plegaba cuentas
    que IEEE no deja plegar. En clang activa el modo estricto (más lento)
    y no hace falta: no se le pasa."""
    fp = ["-ffp-contract=off"]
    if "clang" not in os.path.basename(c_compiler or ""):
        fp.append("-frounding-math")
    return fp


def _cc_command(out_binary, c_path):
    """El compilador y las flags del backend de C. Si hay clang en el PATH,
    `clang -std=c11 -O3 -march=native -flto` (bench 51: ~4.6x sobre
    `cc -O2`, a la par de Rust); si no, y hay gcc, `gcc -std=c11 -O3
    -march=native` (sin -march, gcc no usa AVX2 y los bucles de acumular y
    punto_crelu no salen con SIMD: 384_); si no, `cc -std=c11 -O2`.
    SCAR_CC_NATIVE=0 quita -march=native (que ata el binario a la CPU);
    SCAR_CC fuerza un compilador (con -O2)."""
    forced = os.environ.get("SCAR_CC")
    compiler = forced or shutil.which("clang") or shutil.which("gcc") or "cc"

    # f64: cada operación se redondea por separado, como IEEE-754 y el
    # intérprete; sin esto clang fusiona a*b+c en una FMA y el último
    # decimal cambia (110_, 113_). Cuesta 3-5 % en el bench 51.
    fp = f64_semantics_flags(compiler)
    if os.path.basename(compiler) in ("clang", "gcc") and not forced:
        cmd = [compiler, "-std=c11", "-O3", *(["-flto"] if os.path.basename(compiler) == "clang" else []), *fp]
        if os.environ.get("SCAR_CC_NATIVE", "1") != "0":
            cmd.append("-march=native")
    else:
        cmd = [compiler, "-std=c11", "-O2", *fp]

    if "clang" in os.path.basename(compiler):
        # clang corta en 256 paréntesis o llaves anidados (una suma de 500
        # términos o 300 else-if); gcc no tiene ese límite.
        cmd.append("-fbracket-depth=100000")
    harden = os.environ.get("SCAR_CC_HARDEN", "1")
    if harden != "0":
        # Las defensas de siempre de un compilador de C (canario, FORTIFY,
        # PIE, RELRO), K02. -fstack-protector (no -strong, que costaba ~15 % en
        # fib(36)); SCAR_CC_HARDEN=max usa el strong, =0 apaga todo.
        protector = "-fstack-protector-strong" if harden == "max" else "-fstack-protector"
        if IS_WINDOWS:
            # En Windows (MinGW) las defensas ELF no aplican: sin -pie ni
            # relro/now, y sin _FORTIFY_SOURCE (no está en la libc de MinGW).
            cmd += [protector, "-Wformat", "-Wformat-security"]
        else:
            cmd += [protector, "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=2",
                    "-Wformat", "-Wformat-security", "-fPIE", "-pie", "-Wl,-z,relro", "-Wl,-z,now"]

    if os.environ.get("SCAR_FAST") == "1":
        # scar build --fast: sin revisar desbordes de i32 e i64 (dan la vuelta, como
        # en C con -fwrapv) ni índices fuera de rango. Solo para programas ya
        # probados con las revisiones puestas (un motor de ajedrez, un cálculo
        # largo): un error ahí deja de ser un panic con mensaje.
        cmd += ["-DSCAR_FAST", "-fwrapv"]
    elif os.environ.get("SCAR_FAST") == "wrap":
        # scar build --wrap: solo sin revisar desbordes de enteros (dan la vuelta); los
        # índices fuera de rango siguen siendo un panic que dice archivo y línea.
        cmd += ["-DSCAR_NO_INT_CHECK", "-fwrapv"]
    cmd += ["-o", out_binary, c_path, "-lm"]
    return cmd


def _build_ffi_worker_binaries(codegen, out_binary):
    """Compila un binario worker por cada librería de pipe_isolated_libs
    (ffi_worker.build_worker_source, el mismo generador que usa el
    intérprete). Va después de construir el Codegen y antes de generate(),
    que embebe ffi_worker_paths en scar_ffi_worker_start_all() (Fase
    10-C).

    Con SCAR_FFI_STRICT, si un worker no compila, el build falla. Sin él,
    la librería sale de pipe_isolated_libs (cae al guard de sigsetjmp) y
    se avisa por stderr."""
    strict = ffi_worker._ffi_strict_mode()
    for lib in sorted(codegen.pipe_isolated_libs):
        try:
            ffi_worker.validate_lib_name(lib)
        except ValueError as e:
            raise CodegenError(str(e))
        decls = codegen.extern_fns_by_library[lib]
        source = ffi_worker.build_worker_source(lib, decls, codegen.extern_types)
        worker_c_path = f"{out_binary}.ffi_worker_{lib}.c"
        worker_bin_path = f"{out_binary}.ffi_worker_{lib}"
        with open(worker_c_path, "w", encoding="utf-8") as f:
            f.write(source)

        cc_cmd = ["cc", "-O2", "-o", worker_bin_path, worker_c_path,
                  *native_libs.link_flags([lib]), f"-l{lib}"]
        try:
            result = subprocess.run(cc_cmd, capture_output=True, text=True)
        except FileNotFoundError:
            raise CodegenError(
                tr(f"there is no C compiler ('cc' is not in the PATH): "
                f"{native_libs.install_cc()}",
                    f"no hay compilador de C ('cc' no está en el PATH): "
                f"{native_libs.install_cc()}")
            ) from None
        if result.returncode == 0:
            codegen.ffi_worker_paths[lib] = os.path.abspath(worker_bin_path)
            continue

        detail = result.stderr.strip() or result.stdout.strip() or tr("no details", "sin detalle")
        missing = native_libs.explain_link_failure(detail)
        if missing is not None:
            # sin la librería el programa tampoco enlaza sin aislamiento: se
            # corta acá con la línea que dice qué instalar
            raise CodegenError(missing)
        if strict:
            raise CodegenError(
                tr(f"SCAR_FFI_STRICT: could not compile the isolated FFI worker "
                f"for the library '{lib}':\n{detail}",
                    f"SCAR_FFI_STRICT: no se pudo compilar el worker FFI aislado "
                f"para la librería '{lib}':\n{detail}")
            )
        print(
            tr(f"[scar] warning: could not compile the isolated FFI worker for "
               f"'{lib}' ({detail}) -- this library is compiled WITHOUT process "
               f"isolation in this binary (the usual guard). Run with "
               f"SCAR_FFI_STRICT=1 to reject this up front.",
               f"[scar] aviso: no se pudo compilar el worker FFI aislado para "
               f"'{lib}' ({detail}) -- esta librería se compila SIN aislamiento "
               f"de proceso en este binario (guard de siempre). Corre con "
               f"SCAR_FFI_STRICT=1 para rechazar esto de entrada."),
            file=sys.stderr,
        )
        codegen.pipe_isolated_libs.discard(lib)


def compile_file(path, out_binary, library=False):
    from modules import load_program, file_error
    program = load_program(path)  # módulos: resuelve los `use`

    errors = type_check(program)
    error_messages.print_warnings(path, program)
    if errors:
        for e in errors:
            print(f"  {error_messages.type_label()}: {e}")
        raise CodegenError(tr(f"{len(errors)} type error(s), no code is generated",
            f"{len(errors)} error(es) de tipo, no se genera código"))

    codegen = Codegen(program, library=library)
    if codegen.pipe_isolated_libs:
        _build_ffi_worker_binaries(codegen, out_binary)
    c_src = codegen.generate()
    c_path = out_binary + ".c"
    try:
        with open(c_path, "w", encoding="utf-8") as f:
            f.write(c_src)
    except OSError as e:
        folder = os.path.dirname(os.path.abspath(c_path))
        if not os.path.isdir(folder):
            raise CodegenError(tr(f"the output folder does not exist: {folder}",
                                  f"no existe la carpeta de salida: {folder}")) from None
        raise CodegenError(str(file_error(c_path, e))) from None

    # En Windows el ejecutable lleva .exe (el .c conserva el nombre base).
    binary = out_binary
    if IS_WINDOWS and not library and not binary.lower().endswith(".exe"):
        binary = binary + ".exe"

    cc_cmd = _cc_command(binary, c_path)
    if library:
        # una .so que otro proceso carga (ctypes, dlopen)
        cc_cmd = [f for f in cc_cmd if f not in ("-fPIE", "-pie")]
        cc_cmd[1:1] = ["-fPIC", "-shared"]
    # sin tareas también: main corre en un hilo con una pila de SCAR (stacks.c)
    if codegen.has_tasks or codegen.uses_chan or library or not IS_WINDOWS:
        cc_cmd.append("-lpthread")
    if codegen.needs_gpu and not IS_WINDOWS:
        # la Gpu abre libvulkan con dlopen (en una glibc vieja, dlopen está en libdl)
        cc_cmd.append("-ldl")
    if codegen.has_tasks:
        # El mismo SCAR_JOIN_TIMEOUT que lee el intérprete pisa el valor por
        # defecto del .c.
        cc_cmd.append(f"-DSCAR_JOIN_TIMEOUT_SECONDS={_read_join_timeout_env()}")
    # -l<lib> por cada `from "lib"` de un `extern fn` (salvo m, ya
    # presente). Una librería aislada no se linkea: vive solo en su worker.
    for lib in sorted(codegen.extern_libs - codegen.pipe_isolated_libs):
        try:
            ffi_worker.validate_lib_name(lib)
        except ValueError as e:
            raise CodegenError(str(e))
        flag = f"-l{lib}"
        if flag not in cc_cmd:
            cc_cmd.append(flag)
    # las librerías de SCAR que compiló install.sh (native/lib/)
    cc_cmd += native_libs.link_flags(codegen.extern_libs - codegen.pipe_isolated_libs)
    try:
        result = subprocess.run(cc_cmd, capture_output=True, text=True)
    except FileNotFoundError:
        # sin compilador de C (Windows sin MinGW, por ejemplo): un error con
        # mensaje, no un traceback
        raise CodegenError(
            tr(f"there is no C compiler ('{cc_cmd[0]}' is not in the PATH): "
            f"{native_libs.install_cc()}. The generated C was left in {c_path}",
                f"no hay compilador de C ('{cc_cmd[0]}' no está en el PATH): "
            f"{native_libs.install_cc()}. El C generado quedó en {c_path}")
        ) from None
    if result.returncode != 0:
        # una librería que no está: una línea que dice cuál y cómo
        # conseguirla, no el error crudo del linker
        missing = native_libs.explain_link_failure(result.stderr + result.stdout)
        if missing is not None:
            raise CodegenError(missing)
        raise CodegenError(tr(f"gcc/cc failed:\n{result.stdout}\n{result.stderr}",
            f"gcc/cc falló:\n{result.stdout}\n{result.stderr}"))

    # Windows no tiene rpath: el .dll de cada librería nativa se copia junto al
    # .exe para que el sistema lo encuentre al correr. (SDL2.dll se toma del
    # PATH de MinGW.)
    if IS_WINDOWS and not library:
        target_dir = os.path.dirname(os.path.abspath(binary))
        for lib in codegen.extern_libs - codegen.pipe_isolated_libs:
            dll = native_libs.local_path(lib)
            if dll is None:
                continue
            target = os.path.join(target_dir, os.path.basename(dll))
            if os.path.abspath(dll) != target:
                try:
                    shutil.copy2(dll, target)
                except OSError:
                    pass
    return c_path, binary


def main():
    if len(sys.argv) != 3:
        print(tr("usage: python3 -m codegen file.scar output_binary",
                 "uso: python3 -m codegen archivo.scar binario_de_salida"))
        sys.exit(1)
    src_path, out_path = sys.argv[1], sys.argv[2]
    try:
        c_path, binary = compile_file(src_path, out_path)
    except CodegenError as e:
        print(f"----- {error_messages.compile_label()}: {e} -----")
        sys.exit(1)
    print(tr(f"generated C: {c_path}", f"C generado: {c_path}"))
    print(tr(f"native binary: {binary}", f"binario nativo: {binary}"))

