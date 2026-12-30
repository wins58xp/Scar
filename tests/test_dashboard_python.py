"""Las funciones puras de lib/dashboard contra Python.

    python3 tests/test_dashboard_python.py            (SCAR_TEST_SEED=n para otra)

Python inventa números y colores al azar y los escribe en cases.json; tests/dashboard_python.scar
los procesa con lib/dashboard y Python calcula lo mismo con math:

  - fraccion (dónde cae un valor entre un mínimo y un máximo, recortado a 0..1);
  - estado (verde / ámbar / rojo, con el sentido "más es peor" o "menos es peor");
  - compacto (1234 -> "1.2k", 3400000 -> "3.4M", 2.0 -> "2", negativos, bordes);
  - arco_x / arco_y (los puntos de la media luna de un medidor);
  - mezclar (mezcla de dos colores) y sobre (texto claro u oscuro sobre un fondo);
  - una autocomprobación: si se estropea un resultado, el comparador lo tiene que notar.

Dibujar (tarjetas, medidores, botones) no se prueba acá: lo mira a ojo tests/lib_dashboard.scar,
y su guion de clics (tests/gui/302_dashboard.script) prueba que los botones responden.
lib/dashboard usa lib/gui, que enlaza con SDL2: sin SDL2 instalado la prueba se omite.
"""

import json
import math
import os
import random
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def py_fraction(v, lo, hi):
    if hi <= lo:
        return 0.0
    return max(0.0, min(1.0, (v - lo) / (hi - lo)))


def py_state(v, warning, critical):
    if warning == critical:
        return -1
    if critical > warning:
        return 2 if v >= critical else 1 if v >= warning else 0
    return 2 if v <= critical else 1 if v <= warning else 0


def py_decimals(x, n):
    scale = 10.0 ** n
    v, sign = x, ""
    if v < 0:
        sign, v = "-", -v
    ent = int(math.floor(v * scale + 0.5))
    if ent == 0:
        sign = ""
    if n <= 0:
        return sign + str(ent)
    pot = int(scale)
    return sign + str(ent // pot) + "." + str(ent % pot).rjust(n, "0")


def without_zero(s):
    return s[:-2] if len(s) > 2 and s.endswith(".0") else s


def py_compact(v):
    a = abs(v)
    for lim, suf in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if a >= lim:
            return without_zero(py_decimals(v / lim, 1)) + suf
    return without_zero(py_decimals(v, 1))


def trunc_div(a, b):  # la división de enteros de C trunca hacia cero
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def py_shuffle(a, b, t):
    out = 0
    for sh in (16, 8, 0):
        x, y = (a >> sh) & 255, (b >> sh) & 255
        out |= (x + trunc_div((y - x) * t, 100)) << sh
    return out


def py_over(c):
    r, g, b = (c >> 16) & 255, (c >> 8) & 255, c & 255
    return 1315860 if r * 299 + g * 587 + b * 114 > 150000 else 16777215


def py_arc(cx, r, f):
    x = cx + math.floor(r * math.cos(math.pi * (1.0 - f)) + 0.5)
    y = cx - math.floor(r * math.sin(math.pi * (1.0 - f)) + 0.5)
    return f"{x} {y}"


def random_cases(rng):
    def q(lo, hi):  # múltiplos de 1/8: el JSON los lleva exactos
        return rng.randint(int(lo * 8), int(hi * 8)) / 8

    fr = [[0, 0, 100], [100, 0, 100], [50, 0, 100], [-5, 0, 100], [130, 0, 100], [5, 5, 5], [3, 5, 1]]
    fr += [[q(-50, 150), q(-20, 20), q(-20, 120)] for _ in range(120)]
    es = [[1, 1, 1], [70, 70, 90], [90, 70, 90], [69.875, 70, 90], [20, 40, 20], [40, 40, 20], [41, 40, 20]]
    es += [[q(0, 120), q(0, 100), q(0, 100)] for _ in range(150)]
    co = [0, 1, -1, 999, 1000, 999.95, 999999, 1e6, 1234, 3.4e6, 2.0, 3.14159, -1234.5, 1e9, 2.5e9, -0.04, 0.05, 12345678901]
    co += [rng.choice([1, 10, 100, 1000, 1e6, 1e9]) * q(-1000, 1000) / 7 for _ in range(150)]
    ar = [[100, 50.0, f / 8] for f in range(9)]
    ar += [[rng.randint(0, 500), float(rng.randint(5, 150)), rng.randint(0, 64) / 64] for _ in range(150)]
    mz = [[0, 0xFFFFFF, 0], [0, 0xFFFFFF, 100], [0xFF0000, 0x0000FF, 50]]
    mz += [[rng.randrange(1 << 24), rng.randrange(1 << 24), rng.randint(0, 100)] for _ in range(150)]
    exact_fit = [(r << 16) | (g << 8) | b for r in range(0, 256, 5) for g in range(0, 256, 5) for b in range(256)
              if r * 299 + g * 587 + b * 114 in (149999, 150000, 150001)]  # el borde claro/oscuro
    so = exact_fit[:40] + [0, 0xFFFFFF, 0x808080, 0xFFFF00, 0x0000FF] + [rng.randrange(1 << 24) for _ in range(150)]
    return {"fr": fr, "es": es, "co": co, "ar": ar, "mz": mz, "so": so}


def expected_(cases):
    e = {}
    for k, (v, lo, hi) in enumerate(cases["fr"]):
        e[("FR", k)] = repr(py_fraction(v, lo, hi))
    for k, (v, a, c) in enumerate(cases["es"]):
        e[("ES", k)] = str(py_state(v, a, c))
    for k, v in enumerate(cases["co"]):
        e[("CO", k)] = py_compact(v)
    for k, (cx, r, f) in enumerate(cases["ar"]):
        e[("AR", k)] = py_arc(cx, r, f)
    for k, (a, b, t) in enumerate(cases["mz"]):
        e[("MZ", k)] = str(py_shuffle(a, b, t))
    for k, c in enumerate(cases["so"]):
        e[("SO", k)] = str(py_over(c))
    return e


def read_(output):
    got = {}
    for line_ in output.splitlines():
        p = line_.split(" ", 2)
        if len(p) == 3 and p[1].isdigit():
            got[(p[0], int(p[1]))] = p[2]
    return got


def equal(et, a, b):
    if et == "FR":  # a_texto de SCAR y repr de Python pueden escribir distinto el mismo f64
        try:
            return float(a) == float(b)
        except ValueError:
            return False
    return a == b


def compare(esp, got):
    errors_ = []
    for key_, v in esp.items():
        if key_ not in got:
            errors_.append(f"{key_}: falta")
        elif not equal(key_[0], got[key_], v):
            errors_.append(f"{key_}: lib={got[key_]!r} python={v!r}")
    return errors_


def main():
    rng = random.Random(int(os.environ.get("SCAR_TEST_SEED", "20")))
    cases = random_cases(rng)
    esp = expected_(cases)
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.json"), "w") as f:
            json.dump(cases, f)
        binary = os.path.join(tmp, "t")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/dashboard_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            if "scarsdl" in (b.stdout + b.stderr):
                print("OK: lib/dashboard se omite (no hay SDL2 para enlazar lib/gui)")
                return 0
            print(b.stdout + b.stderr)
            print("test_dashboard_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or "ERROR" in r.stdout:
        print(r.stdout[-2000:] + r.stderr)
        print("test_dashboard_python: FALLA, el programa terminó con", r.returncode)
        return 1
    got = read_(r.stdout)
    errors_ = compare(esp, got)
    if errors_:
        print("\n".join(errors_[:25]))
        print(f"test_dashboard_python: FALLA ({len(errors_)} diferencias)")
        return 1
    for et in ("FR", "ES", "CO", "AR", "MZ", "SO"):
        bad_one = dict(got)
        key_ = next(k for k in bad_one if k[0] == et)
        bad_one[key_] = bad_one[key_] + "9"
        if not compare(esp, bad_one):
            print(f"test_dashboard_python: FALLA, la autocomprobación no notó un resultado estropeado ({et})")
            return 1
    print(f"OK: lib/dashboard contra Python: {len(esp)} casos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
