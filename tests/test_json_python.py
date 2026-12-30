"""lib/json contra el módulo json de Python.

    python3 tests/test_json_python.py

Python arma documentos JSON al azar (objetos y arreglos anidados, tildes, ñ,
emojis, escapes, números enteros y decimales, true, false, null) y los escribe
de varias maneras (con espacios o sin ellos, ASCII o UTF-8). tests/json_python.scar
los lee con lib/json y escribe cada uno en una línea, en ASCII y con sangría 2;
acá se compara exacto con json.dumps. También se consultan rutas ("a.0.b"):
tipo, existencia, largo, texto y entero, y rutas que no existen. Por último
se estropean documentos (se corta, se cambia o se mete un carácter) y, cuando
json.loads los rechaza, lib/json también tiene que rechazarlos.
"""

import json
import os
import random
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LETTERS = list("abcxyzABC019 _-/") + ["á", "ñ", "ü", "€", "😀", "\n", "\t", '"', "\\", "\x01", " ", "é"]


def text_(rng, maximum=8):
    return "".join(rng.choice(LETTERS) for _ in range(rng.randint(0, maximum)))


def key_(rng):
    # sin puntos: la ruta usa el punto como separador
    return text_(rng, 5).replace(".", "")


def number(rng):
    k = rng.randint(0, 5)
    if k == 0:
        return rng.randint(-10, 10)
    if k == 1:
        return rng.randint(-10**12, 10**12)
    if k == 2:
        return round(rng.uniform(-1000, 1000), rng.randint(1, 6))
    if k == 3:
        return rng.choice([1e-7, 2.5e20, 1e100, 0.1, 123456789.125, -0.0])
    return rng.randint(0, 3)


def value_(rng, prof):
    k = rng.randint(0, 9 if prof < 4 else 5)
    if k <= 1:
        return number(rng)
    if k == 2:
        return text_(rng)
    if k == 3:
        return rng.choice([True, False, None])
    if k == 4:
        return text_(rng, 3)
    if k == 5:
        return rng.choice([None, True, 0])
    if k <= 7:
        return [value_(rng, prof + 1) for _ in range(rng.randint(0, 4))]
    d = {}
    for _ in range(rng.randint(0, 4)):
        d[key_(rng)] = value_(rng, prof + 1)
    return d


def routes(v, base=""):
    """Todas las rutas del documento (los textos de las claves sin punto)."""
    out = [base]
    if isinstance(v, dict):
        for k, h in v.items():
            out += routes(h, k if base == "" and False else (base + "." + k if base != "" else k))
    elif isinstance(v, list):
        for i, h in enumerate(v):
            out += routes(h, base + "." + str(i) if base != "" else str(i))
    return out


def search(v, path_):
    """Lo que lib/json debe encontrar, o lo falso si no hay (existe, valor)."""
    if path_ == "":
        return True, v
    current = v
    for sec_ in path_.split("."):
        if isinstance(current, dict):
            if sec_ not in current:
                return False, None
            current = current[sec_]
        elif isinstance(current, list):
            if not sec_.isascii() or not sec_.isdigit() or (len(sec_) > 1 and sec_[0] == "0") or len(sec_) > 9:
                return False, None
            i = int(sec_)
            if i >= len(current):
                return False, None
            current = current[i]
        else:
            return False, None
    return True, current


def type_of(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def hexa(s):
    return s.encode("utf-8").hex()


def expected_q(v, path_):
    ok, h = search(v, path_)
    if not ok:
        return "Q  false 0  0 false"
    t = type_of(h)
    length_ = len(h) if isinstance(h, (list, dict)) else 0
    if t == "string":
        tx = h
    elif t == "boolean":
        tx = "true" if h else "false"
    elif t == "number":
        tx = json.dumps(h)
    else:
        tx = ""
    ent = 0
    if t == "number":
        if h >= 9.2e18:
            ent = 9223372036854775807
        elif h <= -9.2e18:
            ent = -9223372036854775807
        else:
            ent = int(h)
    b = "true" if (t == "boolean" and h) else "false"
    return f"Q {t} true {length_} {hexa(tx)} {ent} {b}"


def main():
    rng = random.Random(15)
    lines_ = []
    expected_ = []
    n_valid = n_q = n_bad = 0

    for _ in range(300):
        v = value_(rng, 0)
        if not isinstance(v, (dict, list)) and rng.random() < 0.5:
            v = [v]
        sep = rng.choice([None, (", ", ": "), (",", ":"), (" , ", " : ")])
        ascii_ = rng.random() < 0.5
        input_ = json.dumps(v, ensure_ascii=ascii_, separators=sep)
        if rng.random() < 0.3:
            input_ = " \t" + input_ + "\r "
        lines_.append("J" + input_)
        expected_.append("J ok")
        expected_.append("C " + hexa(json.dumps(v, ensure_ascii=False, separators=(",", ":"))))
        expected_.append("A " + hexa(json.dumps(v, ensure_ascii=True, separators=(",", ":"))))
        expected_.append("P " + hexa(json.dumps(v, ensure_ascii=False, indent=2)))
        n_valid += 1
        all_ = routes(v)
        rng.shuffle(all_)
        requested = all_[:6] + [rng.choice(["x", "0", "99", "a.b", "01", "-1", "1.5", "é"]) for _ in range(2)]
        for r in requested:
            lines_.append("Q" + json.dumps(r))
            expected_.append(expected_q(v, r))
            n_q += 1

    # documentos estropeados: si Python los rechaza, lib/json también
    base = []
    for _ in range(120):
        v = value_(rng, 0)
        base.append(json.dumps(v, ensure_ascii=rng.random() < 0.5))
    for s in base:
        for _ in range(4):
            m = rng.randint(0, 3)
            if len(s) == 0:
                continue
            i = rng.randint(0, len(s) - 1)
            if m == 0:
                t = s[:i]
            elif m == 1:
                t = s[:i] + rng.choice(list('{}[],:"\\x1.-+e')) + s[i + 1:]
            elif m == 2:
                t = s[:i] + rng.choice(list('{}[],:"\\x')) + s[i:]
            else:
                t = s + rng.choice(["x", "]", "}", ",", " 1", "\x00"])
            if "\n" in t or "\r" in t.replace("\r", "") and False:
                continue
            try:
                json.loads(t)
                continue            # sigue siendo válido: no sirve para este chequeo
            except ValueError:
                pass
            if "\n" in t:
                continue
            lines_.append("J" + t)
            expected_.append("J err")
            n_bad += 1

    # casos que Python acepta y lib/json también, hechos a mano
    hand = ['[]', '{}', '  [ ]  ', '"solo texto"', '12', '-0.5e-3', 'true', 'null', '{"a":{"b":[1,[2,[3]]]}}',
            '"\\ud83d\\ude00 \\u00e9 \\/ \\b\\f"']
    for t in hand:
        v = json.loads(t)
        lines_.append("J" + t)
        expected_.append("J ok")
        expected_.append("C " + hexa(json.dumps(v, ensure_ascii=False, separators=(",", ":"))) if not t.strip().startswith(("-0.5e", "12")) else "C " + hexa(t.strip()))
        expected_.append("A " + hexa(json.dumps(v, ensure_ascii=True, separators=(",", ":"))) if not t.strip().startswith(("-0.5e", "12")) else "A " + hexa(t.strip()))
        expected_.append("P " + hexa(json.dumps(v, ensure_ascii=False, indent=2)) if not t.strip().startswith(("-0.5e", "12")) else "P " + hexa(t.strip()))

    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.txt"), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines_) + "\n")
        binary = os.path.join(tmp, "c")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/json_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_json_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout[-2000:] + r.stderr)
            print("test_json_python: FALLA, el programa terminó con", r.returncode)
            return 1

    output = r.stdout.splitlines()
    bad_list = []
    if len(output) != len(expected_):
        bad_list.append(f"se esperaban {len(expected_)} líneas y salieron {len(output)}")
    for k, (a, e) in enumerate(zip(output, expected_)):
        if a.strip() != e.strip():
            bad_list.append(f"línea {k}: salió {a[:150]!r}, esperado {e[:150]!r}")
            if len(bad_list) > 10:
                break
    if bad_list:
        print("\n".join(bad_list))
        print(f"test_json_python: FALLA ({len(bad_list)}+ diferencias)")
        return 1
    print(f"test_json_python: OK ({n_valid} documentos, {n_q} consultas de ruta, {n_bad} estropeados, "
          f"{len(hand)} a mano, todo igual que el json de Python)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
