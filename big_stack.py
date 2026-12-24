"""Corre el CLI con una pila grande (lo usan cli.py y main.py)."""
from i18n import tr
import os
import sys


# El lexer/parser/checker/codegen son
# recursivos, y un programa muy anidado (20.000 paréntesis, 50.000 sumandos,
# 3.000 else-if) agotaba el límite de recursión de Python: traceback. Se corre
# todo en un hilo con una pila grande y un límite alto; si aun así no alcanza,
# es un error limpio, no un traceback.
RECURSION_LIMIT = 400_000
THREAD_STACK = 1 << 30   # 1 GiB de memoria virtual (solo se usa lo que se toca)


def with_big_stack(fn):
    import threading
    result = {}

    def run_pass():
        try:
            fn()
        except SystemExit as e:
            result["exit"] = e.code
        except RecursionError:
            print(tr("----- ERROR: the program is nested too deeply to process it "
                  "(parentheses, expressions or if/else chained too much): split it into "
                  "smaller pieces -----",
                "----- ERROR: el programa está anidado demasiado profundo para procesarlo "
                  "(paréntesis, expresiones o if/else muy encadenados): pártelo en partes "
                  "más chicas -----"))
            result["exit"] = 1
        except BaseException as e:  # noqa: B902 -- se relanza en el hilo principal
            result["error"] = e

    old_limit = sys.getrecursionlimit()
    try:
        threading.stack_size(THREAD_STACK)
        sys.setrecursionlimit(RECURSION_LIMIT)
    except (ValueError, RuntimeError):
        # la plataforma no deja una pila así: se corre directo, como antes
        run_pass()
    else:
        thread = threading.Thread(target=run_pass, name="scar-cli")
        try:
            thread.start()
        finally:
            # solo ESTE hilo lleva la pila grande: las tasks del intérprete
            # (un hilo cada una) vuelven al tamaño normal
            threading.stack_size(0)
        try:
            thread.join()
        except KeyboardInterrupt:
            os._exit(130)
        finally:
            sys.setrecursionlimit(old_limit)
    sys.stdout.flush()
    if "error" in result:
        raise result["error"]
    if "exit" in result:
        sys.exit(result["exit"])
