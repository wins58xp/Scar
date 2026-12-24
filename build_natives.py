#!/usr/bin/env python3
"""Compila las librerías nativas de SCAR (native/*.c) en native/lib/ para la
plataforma actual. Alternativa multiplataforma a instalar.sh (que es solo bash):
sirve en Windows con MinGW además de Linux/Unix.

Uso:
    python build_natives.py            # todas las que se puedan
    python build_natives.py scarsdl    # solo esa(s)

En Windows hace falta MinGW-w64 (gcc) y SDL2 en el PATH. Con MSYS2:
    pacman -S mingw-w64-x86_64-gcc mingw-w64-x86_64-SDL2
    y agregar C:\\msys64\\mingw64\\bin al PATH (trae gcc, headers de SDL2 y SDL2.dll).

Produce scarsdl.dll (+ libscarsdl.dll.a para enlazar) en Windows, o libscarsdl.so
en Linux. El build del juego (scar build) ya busca el archivo correcto por plataforma.
"""
from i18n import tr
import i18n
import os
import shutil
import subprocess
import sys

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(ROOT_DIR, "native", "lib")
IS_WINDOWS = os.name == "nt"

# nombre en `from "..."` -> fuente en native/
SOURCES = {
    "scarproc": "native/scarproc.c",   # lanzar procesos (sin dependencias)
    "scarsyzygy": "native/scarsyzygy.c",  # tablas de finales Syzygy (Fathom)
    "scarsdl": "native/scarsdl.c",     # ventanas/dibujo/sonido (SDL2)
    "scarhttp": "native/scarhttp.c",   # HTTPS (libcurl)
}


def c_compiler():
    return (os.environ.get("SCAR_CC") or shutil.which("gcc")
            or shutil.which("clang") or shutil.which("cc"))


def _sdl2_flags():
    """Flags para enlazar SDL2. Usa sdl2-config si está (Linux/MSYS2 shell);
    si no (PowerShell con MinGW en el PATH), el toolchain ya trae include/SDL2
    y libSDL2, así que alcanza con -lSDL2."""
    cfg = shutil.which("sdl2-config")
    if cfg and not IS_WINDOWS:
        out = subprocess.run([cfg, "--cflags", "--libs"],
                             capture_output=True, text=True)
        if out.returncode == 0:
            return out.stdout.split()
    return ["-lSDL2"]


def _flags_extra(lib):
    if lib == "scarsdl":
        return _sdl2_flags()
    if lib == "scarhttp":
        return ["-lcurl"]
    return []


def build_all(lib, main_source):
    cc = c_compiler()
    if not cc:
        print(tr("there is no C compiler (gcc/clang/cc) in the PATH",
            "no hay compilador de C (gcc/clang/cc) en el PATH"))
        return False
    os.makedirs(FOLDER, exist_ok=True)
    output = os.path.join(FOLDER, (f"{lib}.dll" if IS_WINDOWS else f"lib{lib}.so"))
    # idioma por defecto de los mensajes de la librería: el de i18n.py
    cmd = [cc, "-shared", "-O2", f"-DSCAR_LANG_DEFAULT_ES={1 if i18n.DEFAULT == 'es' else 0}"]
    if not IS_WINDOWS:
        cmd.append("-fPIC")
    cmd += [os.path.join(ROOT_DIR, main_source), "-o", output]
    if IS_WINDOWS:
        # import lib (libX.dll.a) para poder enlazar con -lX desde scar build
        cmd.append("-Wl,--out-implib," + os.path.join(FOLDER, f"lib{lib}.dll.a"))
    cmd += _flags_extra(lib)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode == 0:
        print(f"  OK    {output}")
        return True
    print(f"  FALLO {lib}:\n{(r.stderr.strip() or r.stdout.strip())}")
    return False


def main():
    requested = sys.argv[1:] or list(SOURCES)
    ok = True
    for lib in requested:
        if lib not in SOURCES:
            print(tr(f"unknown library: {lib} (known: {', '.join(SOURCES)})",
                f"librería desconocida: {lib} (conocidas: {', '.join(SOURCES)})"))
            ok = False
            continue
        print(f"compilando {lib} ...")
        if not build_all(lib, SOURCES[lib]):
            ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
