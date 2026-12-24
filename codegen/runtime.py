"""El runtime de C que el codegen pega en el programa generado (paso C3; en el
paquete desde C6, antes runtime_c.py: los mixins lo importan como runtime_c).

Cada archivo de native/runtime/ es un trozo de C tal cual sale en el .c
generado. Donde el texto depende de cómo se compila el programa (con tasks o
sin, el tipo de un Vec, ...) lleva una marca @@NOMBRE@@ que el codegen
reemplaza al pegarlo: template_text("archivo", NOMBRE=valor).

El archivo termina con un salto de línea que no es parte del C (así los
editores no lo cambian al guardar): template_text() lo saca. Cualquier otro cambio
en estos archivos cambia el C generado, y la foto del C (scripts/c_snapshot.py)
lo muestra.
"""
from i18n import tr
import os
import re

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "native", "runtime")
_MARK = re.compile(r"@@([A-Z0-9_]+)@@")
_cache = {}


def _template(name):
    t = _cache.get(name)
    if t is None:
        with open(os.path.join(DIR, name + ".c"), encoding="utf-8", newline="") as f:
            t = f.read()
        if t.endswith("\n"):
            t = t[:-1]
        _cache[name] = t
    return t


def template_text(name, **marks):
    """El C de native/runtime/<nombre>.c con cada @@MARCA@@ reemplazada.
    Falta una marca o sobra un valor: error (un trozo de C a medio armar no
    puede llegar al programa)."""
    t = _template(name)
    used = set(_MARK.findall(t))
    if used != set(marks):
        raise ValueError(tr(f"runtime_c.template_text({name!r}): marks in the file {sorted(used)}, "
                         f"values given {sorted(marks)}",
            f"runtime_c.template_text({name!r}): marcas del archivo {sorted(used)}, "
                         f"valores dados {sorted(marks)}"))
    return _MARK.sub(lambda m: marks[m.group(1)], t)


def lang_c():
    """El bloque del idioma del preámbulo (scar_lang_es() y SCAR_TR), con
    SCAR_LANG_DEFAULT_ES igual a i18n.DEFAULT. Para los arneses de C que pegan
    trozos del runtime sin el preámbulo entero (scripts/test_signed.py, ...)."""
    import i18n
    t = _template("preamble")
    # desde una línea de código, no desde un comentario (los comentarios se traducen)
    start = t.index("#ifndef SCAR_LANG_DEFAULT_ES")
    end = t.index("#define SCAR_TR(")
    end = t.index("\n", end) + 1
    return (f"#define SCAR_LANG_DEFAULT_ES {1 if i18n.DEFAULT == 'es' else 0}\n"
            + t[start:end])
