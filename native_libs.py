"""Las librerías de C que trae SCAR (ventanas y sonido, HTTPS, lanzar
procesos) y los mensajes cuando falta una librería o el compilador.

`instalar.sh` compila las de SCAR en native/lib/ de esta carpeta, sin sudo.
El compilador las busca ahí (-L y -rpath, así el binario las encuentra al
correr) y el intérprete también, antes que en el sistema. Una librería
instalada a mano en el sistema (/usr/local/lib) sigue funcionando igual.
"""

from i18n import tr
import os
import re

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(ROOT_DIR, "native", "lib")

IS_WINDOWS = os.name == "nt"


def lib_file_name(lib):
    """El archivo de la librería nativa en esta plataforma: scarsdl.dll en
    Windows, libscarsdl.so en Linux/Unix."""
    return f"{lib}.dll" if IS_WINDOWS else f"lib{lib}.so"

# nombre en `from "..."` -> (fuente, para qué sirve (en, es), qué instalar antes)
OWN_LIBS = {
    "scarsdl": ("native/scarsdl.c", ("windows, drawing and sound", "ventanas, dibujo y sonido"),
                "SDL2 (sudo apt install libsdl2-dev)"),
    "scarhttp": ("native/scarhttp.c", ("HTTPS", "HTTPS"),
                 "libcurl (sudo apt install libcurl4-openssl-dev)"),
    "scarproc": ("native/scarproc.c", ("launching other programs", "lanzar otros programas"), None),
    "scarsyzygy": ("native/scarsyzygy.c", ("Syzygy endgame tables", "tablas de finales Syzygy"), None),
}

# El mismo texto en todos los mensajes de falta, en los dos idiomas: la CI lo
# reconoce (is_missing) como un fallo del entorno y no del compilador.
MISSING_EN, MISSING_ES = "missing library", "falta la librería"


def is_missing(output):
    """La salida dice que falta una librería (en cualquiera de los dos idiomas)."""
    low = output.lower()
    return MISSING_EN in low or MISSING_ES in low


def install_cc():
    return tr("install gcc (sudo apt install gcc) or clang",
              "instala gcc (sudo apt install gcc) o clang")


def local_path(lib):
    """La librería de SCAR compilada en native/lib/ (.so en Linux, .dll en
    Windows), o None."""
    if lib not in OWN_LIBS:
        return None
    path = os.path.join(FOLDER, lib_file_name(lib))
    return path if os.path.exists(path) else None


def link_flags(libs):
    """Flags para enlazar contra native/lib/ si alguna de `libs` está ahí.
    En Linux agrega -rpath para que el binario encuentre la .so al correr; en
    Windows no hay rpath: el .dll se copia junto al .exe (ver codegen)."""
    if any(local_path(lib) for lib in libs):
        if IS_WINDOWS:
            return ["-L" + FOLDER]
        return ["-L" + FOLDER, "-Wl,-rpath," + FOLDER]
    return []


def explain_missing(lib):
    """Una línea: qué librería falta y cómo conseguirla."""
    if lib in OWN_LIBS:
        _, (para_en, para_es), before = OWN_LIBS[lib]
        steps_en = f"install {before} and " if before else ""
        steps_es = f"instala {before} y " if before else ""
        return (tr(f"{MISSING_EN} lib{lib}, the SCAR one for {para_en}: {steps_en}run "
                f"./instalar.sh in the SCAR folder, which builds it",
            f"{MISSING_ES} lib{lib}, la de SCAR para {para_es}: {steps_es}corre "
                f"./instalar.sh en la carpeta de SCAR, que la compila"))
    return (tr(f"{MISSING_EN} lib{lib} (the one `from \"{lib}\"` asks for): install it, or put "
            f"the folder where it is in LIBRARY_PATH and LD_LIBRARY_PATH",
        f"{MISSING_ES} lib{lib} (la que pide `from \"{lib}\"`): instálala, o pon "
            f"la carpeta donde está en LIBRARY_PATH y LD_LIBRARY_PATH"))


_NOT_FOUND = re.compile(r"(?:cannot find|no se puede encontrar) -l([\w.+-]+)")


def explain_link_failure(output):
    """Si el linker no encontró una -l<lib>, la línea que lo explica; si no, None."""
    missing = sorted(set(_NOT_FOUND.findall(output)))
    if not missing:
        return None
    return "\n".join(explain_missing(lib) for lib in missing)
