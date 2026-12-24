"""lib/text contra Python.

    python3 tests/test_text_python.py

Compila y corre tests/text_python.scar, que arma textos al azar (con
tildes, ñ, ß, letras del latín extendido, emojis, chino y los espacios raros
de Unicode) y escribe cada entrada y cada resultado como códigos de carácter.
Acá se calcula lo mismo con los str de Python y se compara todo, exacto:
upper/lower, strip, split, find, rfind, count, replace, rjust/ljust/center,
splitlines (con "\\n" y "\\r\\n"), join, f"{x:.nf}" y f"{x:,.nf}" con números
al azar y casos borde (empates, -0.0, 5e-324, 1e300), f"{n:,}" y las clases
de carácter (isalpha/isdecimal en U+0000-U+017F, isspace en U+0001-U+32C7).
"""

import math
import os
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def txt(c):
    """'=97.98' -> 'ab'"""
    assert c.startswith("="), c
    c = c[1:]
    return "".join(chr(int(x)) for x in c.split(".")) if c else ""


def list_(fields):
    n = int(fields[0])
    return [txt(c) for c in fields[1:1 + n]]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        binary = os.path.join(tmp, "t")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/text_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_text_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=ROOT_DIR, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("test_text_python: FALLA, el programa terminó con", r.returncode)
            return 1

    bad_list = []
    n = 0
    texts = {}

    def equal(etq, obtained, expected_):
        nonlocal n
        n += 1
        if obtained != expected_:
            bad_list.append(f"{etq}: SCAR {obtained!r}, Python {expected_!r}")

    for line_ in r.stdout.splitlines():
        p = line_.split(" ")
        etq, k = p[0], int(p[1])
        if etq == "T":
            texts[k] = txt(p[2])
            continue
        s = texts.get(k)
        e = f"{etq} {k}"
        if etq == "MAY":
            equal(e, txt(p[2]), s.upper())
        elif etq == "MIN":
            equal(e, txt(p[2]), s.lower())
        elif etq == "STRIP":
            equal(e, txt(p[2]), s.strip())
        elif etq == "LSTRIP":
            equal(e, txt(p[2]), s.lstrip())
        elif etq == "RSTRIP":
            equal(e, txt(p[2]), s.rstrip())
        elif etq == "INV":
            equal(e, txt(p[2]), s[::-1])
        elif etq == "SPLITWS":
            equal(e, list_(p[2:]), s.split())
        elif etq == "SUB":
            a, b = int(p[2]), int(p[3])
            equal(e, txt(p[4]), s[a:b])
        elif etq == "FIND":
            equal(e, int(p[3]), s.find(txt(p[2])))
        elif etq == "FINDFROM":
            equal(e, int(p[4]), s.find(txt(p[2]), int(p[3])))
        elif etq == "RFIND":
            equal(e, int(p[3]), s.rfind(txt(p[2])))
        elif etq == "COUNT":
            equal(e, int(p[3]), s.count(txt(p[2])))
        elif etq == "REPL":
            equal(e, txt(p[3]), s.replace(txt(p[2]), "<ñ>"))
        elif etq == "SPLIT":
            equal(e, list_(p[3:]), s.split(txt(p[2])))
        elif etq in ("RJUST", "LJUST", "CENTER"):
            w, c = int(p[2]), txt(p[3])
            f = {"RJUST": s.rjust, "LJUST": s.ljust, "CENTER": s.center}[etq]
            equal(e, txt(p[4]), f(w, c))
        elif etq == "REP":
            equal(e, txt(p[3]), s * int(p[2]))
        elif etq == "JOIN":
            equal(e, txt(p[2]), "--".join(s.split()))
        elif etq == "LIN":
            main_source = txt(p[2])
            equal(e, list_(p[3:]), main_source.splitlines())
        elif etq == "DEC":
            x, nd = float(p[2]), int(p[3])
            equal(f"{e} ({p[2]}, {nd})", p[4], f"{x:.{nd}f}")
        elif etq == "DECM":
            x, nd = float(p[2]), int(p[3])
            equal(f"{e} ({p[2]}, {nd})", p[4], f"{x:,.{nd}f}")
        elif etq == "MILES":
            equal(e, p[3], f"{int(p[2]):,}")
        elif etq == "AF64":
            main_source = txt(p[2])
            try:
                expected_ = float(main_source.replace("_", "#"))   # Python acepta 1_000; SCAR no
            except ValueError:
                expected_ = None
            if p[3] == "ERR" or expected_ is None:
                equal(f"{e} a_f64({main_source!r})", p[3] == "ERR", expected_ is None)
            else:
                obtained = float(p[3])
                if math.isnan(expected_):
                    equal(f"{e} a_f64({main_source!r})", math.isnan(obtained), True)
                else:
                    # el camino exacto: entero de hasta 15 cifras por 10^k, con |k| <= 22
                    mant = main_source.strip().lower().split("e")[0].lstrip("+-")
                    exp = int(main_source.lower().split("e")[1]) if "e" in main_source.lower() else 0
                    integer_, _, frac = mant.partition(".")
                    digits_txt = (integer_ + frac).lstrip("0")
                    k = exp - len(frac) + (len(digits_txt) - len(digits_txt.rstrip("0")))
                    digits_n = len(digits_txt.rstrip("0"))
                    if digits_n <= 15 and abs(k) <= 22 and abs(expected_) > 1e-300:
                        equal(f"{e} a_f64({main_source!r}) exacto", (obtained, math.copysign(1, obtained)),
                              (expected_, math.copysign(1, expected_)))
                    else:
                        n += 1
                        if not (obtained == expected_ or abs(obtained - expected_) <= 4.5e-16 * abs(expected_)):
                            bad_list.append(f"{e} a_f64({main_source!r}): SCAR {obtained!r}, Python {expected_!r}")
        elif etq == "CLS":
            ch = chr(k)
            letter, digit, space = int(p[2]), int(p[3]), int(p[4])
            if k < 384:
                equal(f"{e} isalpha", letter, int(ch.isalpha()))
                equal(f"{e} isdecimal", digit, int(ch.isdecimal()))
            equal(f"{e} isspace", space, int(ch.isspace()))
        else:
            bad_list.append(f"etiqueta desconocida: {line_[:80]}")

    # isspace: también que no falte ninguno (CLS solo trae los espacios de 400 en adelante)
    seen_set = {int(l.split(" ")[1]) for l in r.stdout.splitlines()
              if l.startswith("CLS ") and l.split(" ")[4] == "1"}
    expected_list = {c for c in range(1, 13000) if chr(c).isspace()}
    equal("isspace (todos)", sorted(seen_set), sorted(expected_list))

    if bad_list or n < 5000:
        for m in bad_list[:20]:
            print("  ", m)
        print(f"test_text_python: FALLA, {len(bad_list)} diferencias en {n} comparaciones")
        return 1
    print(f"OK: texto igual a Python en {n} comparaciones (upper/lower, strip, split, find, replace, "
          f"justificar, splitlines, join, f\"{{x:.nf}}\" exacto con empates y bordes, miles, a_f64 contra float(), "
          f"clases de carácter)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
