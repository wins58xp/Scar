"""Cómo `cli.py check` anuncia que rechazó un programa.

`cli.py` imprime estos encabezados y sale con 1 cuando el programa tiene un
error de sintaxis o de tipo. Pero también sale con 1 si se cae él mismo (en
Windows revienta al importar), y eso no es un rechazo: quien lea la salida
(la CI) usa es_rechazo() para distinguirlos.

Un solo lugar para el texto que se imprime y para la regla que lo reconoce,
así no pueden divergir. Todos los que imprimen estos errores usan las
constantes de acá: cli.py (check y build), main.py (run) y
codegen/compiler.py (compile_file). Este módulo no importa nada del compilador a
propósito (i18n.py tampoco): tiene que poder cargarse aunque el compilador no arranque.
"""

from i18n import tr

# los dos idiomas (i18n.py): el encabezado sale en el elegido, y is_rejection()
# reconoce cualquiera de los dos
SYNTAX_EN, SYNTAX_ES = "SYNTAX ERROR", "ERROR DE SINTAXIS"
TYPE_EN, TYPE_ES = "TYPE ERROR", "ERROR DE TIPO"
COMPILE_EN, COMPILE_ES = "COMPILE ERROR", "ERROR DE COMPILACIÓN"


def syntax_label():
    return tr(SYNTAX_EN, SYNTAX_ES)


def load_label(e):
    """El encabezado de un error al cargar el programa: el de sintaxis, salvo que no se haya
    podido leer el archivo (modules.FileError), que no dice nada del programa."""
    return "ERROR" if getattr(e, "about_file", False) else syntax_label()


def type_label():
    return tr(TYPE_EN, TYPE_ES)


def compile_label():
    return tr(COMPILE_EN, COMPILE_ES)


def is_rejection(output: str) -> bool:
    """La salida de `cli.py check` dice que el checker rechazó el programa."""
    return any(x in output for x in (SYNTAX_EN, SYNTAX_ES, TYPE_EN, TYPE_ES))


def warning_label():
    return tr("WARNING", "AVISO")


def print_warnings(path, program):
    """Los avisos del checker (type_checker.unused_variables) por stderr, en `scar check` y
    `scar build`: no cambian si compila. `scar run` no los dice: lo que imprime es del programa."""
    import sys
    from source_context import source_context
    for w in getattr(program, "warnings", None) or ():
        print(f"{path}: {warning_label()}: {w}", file=sys.stderr)
        ctx = source_context(getattr(w, "source_file", None) or path,
                             getattr(w, "line", None), getattr(w, "col", None))
        if ctx:
            print(ctx, file=sys.stderr)
