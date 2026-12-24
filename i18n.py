"""Idioma de los mensajes de SCAR (errores, avisos, panics).

`tr(en, es)` devuelve el texto en el idioma elegido. El idioma sale de
`SCAR_LANG` ("en" o "es"); `scar --lang es ...` la pone para el compilador y
para lo que lance (el intérprete, el worker de FFI, los binarios con `scar run`).
Un binario compilado la lee también al ejecutarse, así que el intérprete y el
nativo siempre imprimen en el mismo idioma.

El idioma por defecto es el inglés;
`SCAR_LANG=es` o `scar --lang es` dan los mensajes en español.
"""
import os

DEFAULT = "en"
LANGS = ("en", "es")


def lang():
    v = (os.environ.get("SCAR_LANG") or DEFAULT).strip().lower()[:2]
    return v if v in LANGS else DEFAULT


def tr(en, es):
    """El mensaje en el idioma elegido: `tr(f"expected {t}", f"se esperaba {t}")`."""
    return es if lang() == "es" else en


def set_lang(v):
    """Lo usa `scar --lang`: queda en el entorno, para los procesos hijos también."""
    if v:
        os.environ["SCAR_LANG"] = v
