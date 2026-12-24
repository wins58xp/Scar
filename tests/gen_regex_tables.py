"""Genera las tablas de Unicode de lib/regex.scar a partir de Python.

    python3 tests/gen_regex_tables.py

Reescribe lo que hay entre las dos marcas "# ---- TABLAS" y "# ---- FIN DE LAS TABLAS"
de lib/regex.scar:
  - _txt_alnum: los rangos de caracteres para los que str.isalnum() es verdadero
    (es lo que usa `re` para \\w, junto con el guion bajo);
  - _txt_decimal: los rangos de str.isdecimal() (lo que usa `re` para \\d).
Cada tabla es una lista de pares (desde, hasta) escrita como diferencias en hexadecimal
separadas por espacios; la lib la decodifica al compilar un patrón que la necesita.
La lib compilada no necesita Python.
"""

import os
import unicodedata

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(ROOT_DIR, "lib", "regex.scar")
INI = "# ---- TABLAS (generadas por tests/gen_regex_tables.py: no se editan a mano) ----"
END = "# ---- FIN DE LAS TABLAS ----"


def ranges(f):
    r = []
    ini = None
    for c in range(0x110000):
        if f(chr(c)):
            if ini is None:
                ini = c
        elif ini is not None:
            r.append((ini, c - 1))
            ini = None
    if ini is not None:
        r.append((ini, 0x10FFFF))
    return r


def text_(rs):
    nums = []
    ant = 0
    for lo, hi in rs:
        nums.append(lo - ant)
        nums.append(hi - lo)
        ant = hi
    # la primera diferencia es contra 0; las demás contra el hi anterior: coincide con
    # el acumulado que hace _decodificar (suma corrida de todos los números)
    # (lo - ant) se cuenta desde hi; (hi - lo) desde lo: es la suma corrida
    return " ".join(format(n, "x") for n in nums)


def function(name_, rs):
    t = text_(rs)
    chunks_ = [t[i:i + 100] for i in range(0, len(t), 100)]
    lines_ = [f"fn {name_}() -> str {{", '    let mut s = ""']
    for tr in chunks_:
        lines_.append(f'    s = s + "{tr}"')
    lines_.append("    return s")
    lines_.append("}")
    return "\n".join(lines_)


def main():
    body_ = [INI, f"# Unicode {unicodedata.unidata_version} ({len(ranges(str.isalnum))} rangos de \\w, "
                   f"{len(ranges(str.isdecimal))} de \\d)", ""]
    body_.append(function("_txt_alnum", ranges(str.isalnum)))
    body_.append("")
    body_.append(function("_txt_decimal", ranges(str.isdecimal)))
    body_.append(END)
    s = open(FILE, encoding="utf-8").read()
    a = s.index(INI)
    b = s.index(END) + len(END)
    s = s[:a] + "\n".join(body_) + s[b:]
    open(FILE, "w", encoding="utf-8").write(s)
    print("tablas escritas en", FILE)


main()
