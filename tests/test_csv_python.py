"""lib/csv contra el módulo csv de Python.

    python3 tests/test_csv_python.py

Python arma tablas al azar (campos con el separador, comillas, saltos de línea
\\n y \\r, tildes, emojis, campos vacíos, filas sin celdas y de distinto largo) y
las escribe con csv.writer (con coma, punto y coma, tabulador y barra). Además
inventa textos sucios con comillas sueltas, comillas que se cierran antes de
tiempo, saltos de línea de los tres tipos y finales sin terminar. Todo eso lo
lee tests/csv_python.scar con lib/csv, que escribe las filas que leyó y el CSV
que sale de escribir la tabla; acá se compara exacto con csv.reader y con
csv.writer.
"""

import csv
import io
import os
import random
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LETTER = {",": "C", ";": "S", "\t": "T", "|": "P"}
ALPHABET = list("abcxyz019 _-/") + ["á", "ñ", "ü", "€", "😀", '"', "\n", "\r", "\r\n", ",", ";", "\t", "|", "é"]


def field_c(rng, maximum=7):
    return "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, maximum)))


def hexa(s):
    return s.encode("utf-8").hex()


def read_(text_, d):
    return list(csv.reader(io.StringIO(text_, newline=""), delimiter=d))


def write_(rows_, d):
    o = io.StringIO(newline="")
    csv.writer(o, delimiter=d).writerows(rows_)
    return o.getvalue()


def expected_(text_, d):
    rows_ = read_(text_, d)
    out = [f"N {len(rows_)}"]
    for f in rows_:
        out.append("R" + "".join(" " + hexa(c) for c in f))
    out.append("W " + hexa(write_(rows_, d)))
    return out


def main():
    rng = random.Random(16)
    cases = []
    for _ in range(300):
        d = rng.choice(list(LETTER))
        rows_ = [[field_c(rng) for _ in range(rng.choice([0, 1, 1, 2, 3, 5]))] for _ in range(rng.randint(0, 6))]
        cases.append((d, write_(rows_, d)))
    for _ in range(500):
        d = rng.choice(list(LETTER))
        cases.append((d, "".join(rng.choice(['"', '"', d, "\n", "\r", "\r\n", "a", "b", " ", "ñ"]) for _ in range(rng.randint(0, 14)))))
    for text_ in ['', '\n', '\r\n', 'a', 'a,b', 'a,b\n', 'a,b\r\n1,2', '"a,b",c', '"a""b"', '"abc"def,x', 'a"b,c', '"sin cerrar',
                  '"sin cerrar\nmas', ',,', ',', '\n\n', 'a\n\nb', 'a\rb\rc', '"x"\r\n"y"\r\n', ' "a"', '"a" ,b', '""', '"",""', 'é,😀\n']:
        cases.append((",", text_))

    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "casos.txt"), "w", encoding="utf-8", newline="\n") as f:
            for d, t in cases:
                f.write(LETTER[d] + " " + hexa(t) + "\n")
        binary = os.path.join(tmp, "c")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/csv_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_csv_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout[-2000:] + r.stderr)
            print("test_csv_python: FALLA, el programa terminó con", r.returncode)
            return 1

    esp = []
    for d, t in cases:
        esp += expected_(t, d)
    output = r.stdout.splitlines()
    bad_list = []
    if len(output) != len(esp):
        bad_list.append(f"se esperaban {len(esp)} líneas y salieron {len(output)}")
    for k, (a, e) in enumerate(zip(output, esp)):
        if a.rstrip() != e.rstrip():
            bad_list.append(f"línea {k}: salió {a[:140]!r}, esperado {e[:140]!r}")
            if len(bad_list) > 10:
                break
    if bad_list:
        print("\n".join(bad_list))
        print(f"test_csv_python: FALLA ({len(bad_list)}+ diferencias)")
        return 1
    print(f"test_csv_python: OK ({len(cases)} textos, {sum(1 for l in esp if l.startswith('R'))} filas, "
          "lectura y escritura iguales a csv.reader y csv.writer)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
