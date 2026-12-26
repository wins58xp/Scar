from i18n import tr
import sys
from lexer import LexError
from parser import parse, ParseError
from interpreter import Interpreter, scar_str, ScarPanic, ScarRuntimeError, utf8_output
from type_checker import check
from source_context import source_context
from modules import load_program, ModuleError
import error_messages


def run_file(path, program_args=(), verbose=False):
    """Verifica los tipos de `path` y lo corre en el intérprete. Sin `verbose`
    solo se ve lo que imprime el programa (y los errores); con `verbose`,
    además los encabezados, las trazas del intérprete ([región], [tarea]...)
    y lo que devolvió main."""
    utf8_output()
    program = load_program(path)  # módulos: resuelve los `use`

    errors = check(program)
    if verbose:
        print(tr(f"===== type-checking: {path} =====", f"===== verificando tipos: {path} ====="))
    if errors:
        prefix = "  " if verbose else f"{path}: "
        for e in errors:
            print(f"{prefix}{error_messages.type_label()}: {e}")
            ctx = source_context(getattr(e, "source_file", None) or path,
                                 getattr(e, "line", None), getattr(e, "col", None))
            if ctx:
                print(ctx)
        print(tr(f"----- {len(errors)} type error(s) in {path}. Not running. -----\n",
            f"----- {len(errors)} error(es) de tipo en {path}. No se ejecuta. -----\n"))
        # Exit != 0, para que un CI o un script
        # que confía en el código de salida no deje pasar código inválido.
        sys.exit(1)
    if verbose:
        print(tr("  no type errors\n", "  sin errores de tipo\n"))

    interp = Interpreter(verbose=True, program_args=program_args, trazas=verbose)
    try:
        interp.load(program)
    except ScarRuntimeError as e:
        # Modo seguro FFI (SCAR_FFI_STRICT): la carga puede rechazarse acá
        # mismo si un worker aislado no arrancó, antes de
        # ejecutar nada -- mismo tratamiento que un error de tipo, no un
        # traceback de Python.
        print(tr(f"----- LOAD ERROR: {e} -----\n",
            f"----- ERROR AL CARGAR: {e} -----\n"))
        sys.exit(1)
    if verbose:
        print(tr(f"===== running {path} =====", f"===== ejecutando {path} ====="))
    try:
        result = interp.run_main()
    except ScarPanic as p:   # incluye ScarDeadlock
        # el mismo texto que el binario, en la salida de errores
        sys.stdout.flush()
        if len(p.task_chain) > 1:
            # nació en una tarea y subió hasta main
            print(tr(f"[PANIC] main died because its child '{p.task_chain[-2]}' panicked: "
                  f"{p.message}",
                f"[PANIC] main murió porque su hija '{p.task_chain[-2]}' panickeó: "
                  f"{p.message}"), file=sys.stderr)
        else:
            print(tr(f"[PANIC] main died: {p.message}",
                f"[PANIC] main murió: {p.message}"), file=sys.stderr)
        sys.exit(1)
    if verbose:
        print(tr(f"----- main() returned: {scar_str(result)} -----\n",
            f"----- main() devolvió: {scar_str(result)} -----\n"))
    # Un main -> i32 sale con ese código, igual que el binario
    # nativo (el checker solo deja devolver nada o un i32).
    if isinstance(result, int) and not isinstance(result, bool):
        sys.exit(result & 0xFF)


if __name__ == "__main__":
    # `python3 main.py f.scar -- 1000` (lo de después de `--` va a arg(i))
    argv = sys.argv[1:]
    program_args = []
    verbose = False
    if "--" in argv:
        cut = argv.index("--")
        argv, program_args = argv[:cut], argv[cut + 1:]
    if "-v" in argv or "--verbose" in argv:
        verbose = True
        argv = [a for a in argv if a not in ("-v", "--verbose")]
    def _run_all():
        for path in argv:
            _run_one(path)

    def _run_one(path):
        try:
            run_file(path, program_args, verbose)
        except (LexError, ParseError, ModuleError) as e:
            # Un error de sintaxis (un exponente mal formado, un
            # string sin cerrar) salía como un traceback de Python. Mismo
            # formato que el resto de los errores de este runner.
            if verbose:
                print(tr(f"===== type-checking: {path} =====", f"===== verificando tipos: {path} ====="))
            print(f"{'  ' if verbose else path + ': '}{error_messages.load_label(e)}: {e}")
            ctx = source_context(getattr(e, "source_file", None) or path,
                                 getattr(e, "line", None), getattr(e, "col", None))
            if ctx:
                print(ctx)
            if not getattr(e, "about_file", False):
                print(tr("----- syntax error. Not run. -----\n", "----- error de sintaxis. No se ejecuta. -----\n"))
            sys.exit(1)

    from big_stack import with_big_stack
    with_big_stack(_run_all)
