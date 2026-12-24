"""lib/collections contra Python.

    python3 tests/test_collections_python.py

Compila y corre tests/collections_python.scar, que hace miles de operaciones
al azar sobre Pila, Cola, Mapa, MapaEnt, Conjunto y ConjuntoEnt, y ordena
listas al azar (i32, i64, f64, str, y structs con ordenar_por). Acá se repite
cada operación con list, collections.deque, dict (que también guarda el orden
de inserción) y sorted, y se compara todo, exacto: lo que devuelve cada
operación, el contenido completo de los mapas en orden, las uniones,
intersecciones y diferencias en orden, y que ordenar_por sea estable.
"""

import collections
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


def opt_txt(c):
    return None if c == "N" else txt(c)


def opt_int(c):
    return None if c == "N" else int(c)


def boolean(c):
    assert c in ("true", "false"), c
    return c == "true"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        binary = os.path.join(tmp, "c")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/collections_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_collections_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=ROOT_DIR, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            print(r.stdout[-2000:] + r.stderr)
            print("test_collections_python: FALLA, el programa terminó con", r.returncode)
            return 1

    bad_list = []
    n = 0
    count_ = collections.Counter()

    def equal(etq, obtained, expected_):
        nonlocal n
        n += 1
        if obtained != expected_:
            bad_list.append(f"{etq}: SCAR {obtained!r}, Python {expected_!r}")

    stack = []
    queue_ = collections.deque()
    grid_map = {}
    int_map = {}
    float_map = {}
    conj = {"A": {}, "B": {}}
    conj_e = {"A": {}, "B": {}}
    input_ = {}
    end = False

    for num, line_ in enumerate(r.stdout.splitlines(), 1):
        p = line_.split()
        etq = p[0]
        count_[etq] += 1
        e = f"línea {num} {etq}"
        if etq == "PUSH":
            stack.append(int(p[1]))
        elif etq == "POP":
            equal(e, opt_int(p[1]), stack.pop() if stack else None)
        elif etq == "TOP":
            equal(e, (opt_int(p[1]), int(p[2]), boolean(p[3])),
                  (stack[-1] if stack else None, len(stack), not stack))
        elif etq == "ENQ":
            queue_.append(txt(p[1]))
        elif etq == "DEQ":
            equal(e, opt_txt(p[1]), queue_.popleft() if queue_ else None)
        elif etq == "FRONT":
            equal(e, (opt_txt(p[1]), int(p[2]), boolean(p[3])),
                  (queue_[0] if queue_ else None, len(queue_), not queue_))
        elif etq == "MPUT":
            grid_map[txt(p[1])] = int(p[2])
        elif etq == "MADD":
            k = txt(p[1])
            grid_map[k] = grid_map.get(k, 0) + int(p[2])
        elif etq == "MDEL":
            k = txt(p[1])
            equal(e, boolean(p[2]), k in grid_map)
            grid_map.pop(k, None)
        elif etq == "MGET":
            k = txt(p[1])
            equal(e, (opt_int(p[2]), boolean(p[3])), (grid_map.get(k), k in grid_map))
        elif etq == "MDUMP":
            items = [x.rsplit(":", 1) for x in p[2:]]
            equal(e, (int(p[1]), [(txt(k), int(v)) for k, v in items]), (len(grid_map), list(grid_map.items())))
        elif etq == "MKEYS":
            equal(e, (int(p[1]), [txt(k) for k in p[2:]]), (len(grid_map), list(grid_map)))
        elif etq == "EPUT":
            int_map[int(p[1])] = txt(p[2])
        elif etq == "EDEL":
            k = int(p[1])
            equal(e, boolean(p[2]), k in int_map)
            int_map.pop(k, None)
        elif etq == "EGET":
            k = int(p[1])
            equal(e, (opt_txt(p[2]), boolean(p[3])), (int_map.get(k), k in int_map))
        elif etq == "EDUMP":
            items = [x.split(":", 1) for x in p[2:]]
            equal(e, (int(p[1]), [(int(k), txt(v)) for k, v in items]), (len(int_map), list(int_map.items())))
        elif etq == "FADD":
            k = int(p[1])
            float_map[k] = float_map.get(k, 0.0) + float(p[2])
        elif etq == "FDUMP":
            items = [x.split(":", 1) for x in p[2:]]
            equal(e, (int(p[1]), [(int(k), float(v)) for k, v in items]), (len(float_map), list(float_map.items())))
        elif etq == "SADD":
            conj[p[1]][txt(p[2])] = True
        elif etq == "SADDE":
            conj_e[p[1]][int(p[2])] = True
        elif etq == "SDEL":
            k = txt(p[2])
            equal(e, boolean(p[3]), k in conj[p[1]])
            conj[p[1]].pop(k, None)
            equal(e, boolean(p[4]), False)
        elif etq == "SDELE":
            k = int(p[2])
            equal(e, boolean(p[3]), k in conj_e[p[1]])
            conj_e[p[1]].pop(k, None)
            equal(e, boolean(p[4]), False)
        elif etq in ("SUNION", "SINTER", "SDIFF", "SUNIONE", "SINTERE", "SDIFFE"):
            a, b = (conj_e["A"], conj_e["B"]) if etq.endswith("E") else (conj["A"], conj["B"])
            if etq.startswith("SUNION"):
                esp = list(dict.fromkeys(list(a) + list(b)))
            elif etq.startswith("SINTER"):
                esp = [x for x in a if x in b]
            else:
                esp = [x for x in a if x not in b]
            conv = int if etq.endswith("E") else txt
            equal(e, (int(p[1]), [conv(x) for x in p[2:]]), (len(esp), esp))
        elif etq == "SFIN":
            conj = {"A": {}, "B": {}}
            conj_e = {"A": {}, "B": {}}
        elif etq == "ORD_IN":
            v = [int(x) for x in p[2:]]
            equal(e, (int(p[1]), v), (len(v), sorted(v)))
        elif etq in ("ORD", "DESC", "ORDF", "ORDL", "TXT", "EST"):
            input_[etq] = p[2:] if int(p[1]) > 0 else []
        elif etq == "ORDR":
            v = [int(x) for x in input_["ORD"]]
            equal(e, [int(x) for x in p[2:]], sorted(v))
        elif etq == "DESCR":
            v = [int(x) for x in input_["DESC"]]
            equal(e, [int(x) for x in p[2:]], sorted(v, reverse=True))
        elif etq == "ORDFR":
            out_ = p[2:] if int(p[1]) > 0 else []
            equal(e, out_, sorted(input_["ORDF"], key=float))
        elif etq == "ORDLR":
            out_ = p[2:] if int(p[1]) > 0 else []
            equal(e, [int(x) for x in out_], sorted(int(x) for x in input_["ORDL"]))
        elif etq == "TXTR":
            out_ = p[2:] if int(p[1]) > 0 else []
            equal(e, [opt_txt(x) for x in out_], sorted(txt(x) for x in input_["TXT"]))
        elif etq == "TXTL":
            out_ = p[2:] if int(p[1]) > 0 else []
            equal(e, [opt_txt(x) for x in out_], sorted((txt(x) for x in input_["TXT"]), key=len))
        elif etq == "ESTR":
            keys_ = [int(x) for x in input_["EST"]]
            esp = sorted(((k, i) for i, k in enumerate(keys_)), key=lambda t: t[0])
            out_ = p[2:] if int(p[1]) > 0 else []
            equal(e, [tuple(int(y) for y in x.split(":")) for x in out_], esp)
        elif etq == "FIN":
            end = True
        else:
            bad_list.append(f"etiqueta desconocida: {line_[:80]}")

    if not end:
        bad_list.append("la salida no llegó a FIN")
    if bad_list or n < 10000:
        for m in bad_list[:20]:
            print("  ", m)
        print(f"test_collections_python: FALLA, {len(bad_list)} diferencias en {n} comparaciones")
        return 1
    print(f"OK: colecciones igual a Python en {n} comparaciones ({count_['PUSH'] + count_['POP'] + count_['TOP']} "
          f"de pila contra list, {count_['ENQ'] + count_['DEQ'] + count_['FRONT']} de cola contra deque, "
          f"{sum(count_[k] for k in count_ if k[0] in 'MEF')} de mapas contra dict con su orden, "
          f"{count_['SFIN']} rondas de conjuntos, "
          f"{sum(count_[k] for k in ('ORD_IN', 'ORDR', 'DESCR', 'ORDFR', 'ORDLR', 'TXTR', 'TXTL', 'ESTR'))} "
          f"listas ordenadas contra sorted, estable)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
