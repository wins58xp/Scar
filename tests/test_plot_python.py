"""lib/plot contra una referencia en Python (numpy y Pillow).

    python3 tests/test_plot_python.py

Python inventa gráficos al azar (líneas con huecos, puntos, barras agrupadas
con valores negativos, histogramas) y los escribe en cases.json.
tests/plot_python.scar los arma con lib/plot, escribe el diseño de cada
uno y guarda su PNG. Acá se comprueba, por cuenta de Python:

  - las marcas de los ejes (pasos de 1, 2 o 5 por una potencia de 10, que cubren
    los datos) y sus etiquetas, contra una referencia propia;
  - las cuentas y los bordes del histograma, contra numpy.histogram y linspace;
  - el rectángulo del gráfico y los rangos de los ejes, calculados otra vez de
    los datos;
  - en cada PNG, leído con Pillow: el tamaño, el fondo blanco, los ejes y sus
    marcas en negro, y que cada línea, punto, barra y caja del histograma estén
    en el píxel que le toca y con su color (con 1 píxel de margen por el
    redondeo), que una línea no cruce un NaN, y que la leyenda y el título estén.
"""

import json
import math
import os
import random
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)


# ---------- la referencia ----------

def pot10(e):
    r = 1.0
    if e >= 0:
        for _ in range(e):
            r *= 10.0
        return r
    for _ in range(-e):
        r *= 10.0
    return 1.0 / r


def ref_ticks(minimum, maximum, target=6):
    lo, hi = minimum, maximum
    if hi - lo <= 0.0:
        d = abs(lo) * 0.5
        if d == 0.0:
            d = 1.0
        lo -= d
        hi += d
    step0 = (hi - lo) / max(target, 1)
    e = 0
    while pot10(e + 1) <= step0:
        e += 1
    while pot10(e) > step0:
        e -= 1
    frac = step0 / pot10(e)
    pretty = 1.0 if frac <= 1 else 2.0 if frac <= 2 else 5.0 if frac <= 5 else 10.0
    step = pretty * pot10(e) if e >= 0 else pretty / pot10(-e)
    k0 = math.floor(lo / step)
    k1 = -math.floor(-(hi / step))
    out = []
    k = float(k0)
    while k <= k1:
        out.append((k * pretty) * pot10(e) if e >= 0 else (k * pretty) / pot10(-e))
        k += 1.0
    return out


def ref_labels(m):
    step = (m[1] - m[0]) if len(m) >= 2 else 1.0
    d = 0
    while d < 12 and pot10(-d) > step * 0.999999:
        d += 1
    out = []
    for v in m:
        if abs(v) < pot10(-d - 3):
            v = 0.0
        out.append(f"{v:.{d}f}")
    return out


def within(m, lo, hi):
    eps = (hi - lo) * 1e-9
    return [t for t in m if lo - eps <= t <= hi + eps]


def ref_borders(data_, boxes):
    lo, hi = min(data_), max(data_)
    if lo == hi:
        lo -= 0.5
        hi += 0.5
    return list(np.linspace(lo, hi, boxes + 1))


def ref_counts(data_, boxes):
    lo, hi = min(data_), max(data_)
    if lo == hi:
        lo -= 0.5
        hi += 0.5
    return [int(c) for c in np.histogram(data_, bins=boxes, range=(lo, hi))[0]]


def round_(v):
    return math.floor(v + 0.5)


def ref_layout(case):
    series = case["series"]
    categorical = any(s["kind"] == "bars" for s in series)
    xlo = xhi = None
    ylo = yhi = None
    hist_only = True
    with_zero = False
    for s in series:
        if s["kind"] == "hist":
            with_zero = True
            c = ref_counts(s["data"], s["bins"])
            for v in c:
                ylo = v if ylo is None else min(ylo, v)
                yhi = v if yhi is None else max(yhi, v)
            b = ref_borders(s["data"], s["bins"])
            a, z = b[0], b[-1]
            xlo = a if xlo is None else min(xlo, a)
            xhi = z if xhi is None else max(xhi, z)
        else:
            if s["kind"] == "bars":
                with_zero = True
            else:
                hist_only = False
            for i, y in enumerate(s["ys"]):
                if y is not None:
                    ylo = y if ylo is None else min(ylo, y)
                    yhi = y if yhi is None else max(yhi, y)
                if s["kind"] != "bars":
                    x = s["xs"][i]
                    xlo = x if xlo is None else min(xlo, x)
                    xhi = x if xhi is None else max(xhi, x)
    if ylo is None:
        ylo, yhi = 0.0, 1.0
    if xlo is None:
        xlo, xhi = 0.0, 1.0
    if with_zero:
        ylo, yhi = min(ylo, 0.0), max(yhi, 0.0)
    yt = ref_ticks(float(ylo), float(yhi))
    ymin, ymax = yt[0], yt[-1]
    if categorical:
        ncat = max([len(case["cats"])] + [len(s["ys"]) for s in series if s["kind"] == "bars"])
        xt, xmin, xmax = [], 0.0, float(max(ncat, 1))
    elif hist_only:
        xmin, xmax = float(xlo), float(xhi)
        xt = within(ref_ticks(xmin, xmax), xmin, xmax)
    else:
        xt = ref_ticks(float(xlo), float(xhi))
        xmin, xmax = xt[0], xt[-1]
    ye = ref_labels(yt)
    x0 = 8 * max([len(e) for e in ye] + [0]) + 14
    sup = 8 + (24 if case["title"] else 0) + (12 if case["ey"] else 0)
    inf = 24 + (14 if case["ex"] else 0)
    return dict(x0=x0, y0=sup, x1=case["w"] - 15, y1=case["h"] - 1 - inf, xmin=xmin, xmax=xmax,
                ymin=ymin, ymax=ymax, xt=xt, yt=yt, cat=categorical, xl=ref_labels(xt) if xt else [], yl=ye)


# ---------- casos al azar ----------

LETTERS = "abcdefghijklmnñoprstuvxyz"


def text_(rng, n=8):
    return "".join(rng.choice(LETTERS) for _ in range(rng.randint(1, n)))


def color(rng):
    while True:
        c = [rng.randint(20, 235) for _ in range(3)]
        if max(c) - min(c) >= 70:
            return c


def decimal(rng, lo, hi, d=1):
    return round(rng.uniform(lo, hi), d)


def random_case(rng):
    w, h = rng.randint(260, 700), rng.randint(200, 460)
    base = {"w": w, "h": h, "title": text_(rng, 14) if rng.random() < 0.8 else "",
                "ex": text_(rng) if rng.random() < 0.6 else "", "ey": text_(rng) if rng.random() < 0.6 else "", "cats": []}
    type_ = rng.choice(["lines", "lines", "bars", "bars", "hist", "hist", "mixed"])
    series = []
    if type_ in ("lines", "mixed"):
        for _ in range(rng.randint(1, 3)):
            n = rng.randint(2, 14)
            xs = sorted(decimal(rng, -50, 200, 2) for _ in range(n))
            ys = [decimal(rng, -30, 80, 2) if rng.random() > 0.12 else None for _ in range(n)]
            series.append({"kind": rng.choice(["line", "points"]), "name": text_(rng) if rng.random() < 0.85 else "",
                               "xs": xs, "ys": ys, "color": color(rng)})
        if type_ == "mixed":
            series.append({"kind": "hist", "name": text_(rng), "data": [decimal(rng, 0, 100) for _ in range(40)],
                               "bins": rng.randint(2, 9), "color": color(rng)})
    elif type_ == "bars":
        ncat = rng.randint(1, 6)
        base["cats"] = [text_(rng, 6) for _ in range(ncat)]
        sign = rng.random() < 0.4
        for _ in range(rng.randint(1, 3)):
            series.append({"kind": "bars", "name": text_(rng) if rng.random() < 0.85 else "",
                               "ys": [decimal(rng, -20 if sign else 1, 90, 1) for _ in range(ncat)], "color": color(rng)})
    else:
        for _ in range(rng.randint(1, 2)):
            n = rng.randint(5, 120)
            if rng.random() < 0.1:
                data_ = [decimal(rng, 5, 5)] * n
            else:
                data_ = [decimal(rng, -10, 400, rng.choice([0, 1, 2])) for _ in range(n)]
            series.append({"kind": "hist", "name": text_(rng) if rng.random() < 0.85 else "", "data": data_,
                               "bins": rng.randint(1, 15), "color": color(rng)})
    base["series"] = series
    return base


def hollow_case(rng):
    return {"w": 420, "h": 300, "title": "Gap", "ex": "x", "ey": "y", "cats": [],
                "series": [{"kind": "line", "name": "", "xs": [1, 2, 3, 4, 5], "ys": [1, 2, None, 4, 5], "color": [200, 30, 30]}]}


# ---------- píxeles ----------

def num_list(txt, mark):
    parts = txt.split()
    assert parts[0] == mark, txt
    return [float(x) for x in parts[1:]]


def labels_of(txt, mark):
    assert txt.startswith(mark), txt
    return [t[1:-1] for t in txt[len(mark):].split()] if txt[len(mark):].strip() else []


def check_case(k, case, block, png, errors_):
    def bad(msg):
        errors_.append(f"caso {k}: {msg}")

    d = ref_layout(case)
    lines_ = dict()
    for l in block:
        lines_[l.split()[0].split("[")[0]] = l
    p = lines_["D"].split()
    x0, y0, x1, y1 = (int(v) for v in p[1:5])
    if (x0, y0, x1, y1) != (d["x0"], d["y0"], d["x1"], d["y1"]):
        bad(f"rectángulo {(x0, y0, x1, y1)} y se esperaba {(d['x0'], d['y0'], d['x1'], d['y1'])}")
        return
    for name_, i in (("xmin", 5), ("xmax", 6), ("ymin", 7), ("ymax", 8)):
        if abs(float(p[i]) - d[name_]) > 1e-9 * max(1.0, abs(d[name_])):
            bad(f"{name_} {p[i]} y se esperaba {d[name_]}")
    if (p[9] == "true") != d["cat"]:
        bad("categórico")
    for mark, key_ in (("XT", "xt"), ("YT", "yt")):
        got = num_list(lines_[mark], mark)
        if len(got) != len(d[key_]) or any(abs(a - b) > 1e-9 * max(1.0, abs(b)) for a, b in zip(got, d[key_])):
            bad(f"{mark}: {got} y se esperaba {d[key_]}")
    for mark, key_ in (("XL", "xl"), ("YL", "yl")):
        got = labels_of(lines_[mark], mark)
        if got != d[key_]:
            bad(f"{mark}: {got} y se esperaba {d[key_]}")
    # marcas de los ejes: invariantes (cubren los datos; paso de 1, 2 o 5 por 10^k)
    if not d["cat"] and len(d["xt"]) >= 2 and not (all(s["kind"] == "hist" for s in case["series"])):
        pass
    yt = d["yt"]
    if len(yt) >= 2:
        step = yt[1] - yt[0]
        mant = step / 10 ** math.floor(math.log10(step))
        if not any(abs(mant - m) < 1e-9 for m in (1, 2, 5, 10)):
            bad(f"el paso {step} no es 1, 2 o 5 por una potencia de 10")
        if any(abs((yt[i + 1] - yt[i]) - step) > 1e-9 * max(1, abs(step)) for i in range(len(yt) - 1)):
            bad("las marcas de y no están a igual distancia")
        if len(yt) > 12:
            bad("demasiadas marcas")
    # histogramas
    hist = [s for s in case["series"] if s["kind"] == "hist"]
    hc = lines_["HC"].split()
    got_h, got_b, mode_ = [], [], None
    for tkn in hc[1:] if hc[0] == "HC" else []:
        pass
    blocks = []
    for tkn in hc[1:]:
        if tkn == "H":
            blocks.append(("H", []))
        elif tkn == "B":
            blocks.append(("B", []))
        else:
            blocks[-1][1].append(tkn)
    cu_got = [b[1] for b in blocks if b[0] == "H"]
    bo_got = [b[1] for b in blocks if b[0] == "B"]
    for s, cg, bg in zip(hist, cu_got, bo_got):
        esp = ref_counts(s["data"], s["bins"])
        if [int(v) for v in cg] != esp:
            bad(f"cuentas {cg} y numpy da {esp}")
        if sum(esp) != len(s["data"]):
            bad("las cuentas no suman los datos")
        eb = ref_borders(s["data"], s["bins"])
        if len(bg) != len(eb) or any(abs(float(a) - b) > 1e-9 * max(1.0, abs(b)) for a, b in zip(bg, eb)):
            bad(f"bordes {bg} y se esperaba {eb}")

    # ---- el PNG ----
    im = Image.open(png).convert("RGB")
    W, H = im.size
    if (W, H) != (case["w"], case["h"]):
        bad(f"tamaño {(W, H)} y se esperaba {(case['w'], case['h'])}")
        return
    pix = im.load()

    def at(x, y):
        return pix[x, y] if 0 <= x < W and 0 <= y < H else None

    if at(0, 0) != WHITE or at(W - 1, H - 1) != WHITE:
        bad("el fondo no es blanco")
    if at(x0, (y0 + y1) // 2) != BLACK:
        bad("falta el eje y")
    if at((x0 + x1) // 2, y1) != BLACK:
        bad("falta el eje x")

    def pxm(x):
        return x0 + round_((x - d["xmin"]) / (d["xmax"] - d["xmin"]) * (x1 - x0))

    def pym(y):
        return y1 - round_((y - d["ymin"]) / (d["ymax"] - d["ymin"]) * (y1 - y0))

    for t in d["yt"]:
        if not any(at(x0 - 2, pym(t) + dy) == BLACK for dy in (-1, 0, 1)):
            bad(f"falta la marca de y en {t}")
    if d["cat"]:
        ncat = max([len(case["cats"])] + [len(s["ys"]) for s in case["series"] if s["kind"] == "bars"])
        slot = (x1 - x0) / max(ncat, 1)
        for i in range(len(case["cats"])):
            cx = x0 + round_((i + 0.5) * slot)
            if at(cx, y1 + 2) != BLACK:
                bad(f"falta la marca de la categoría {i}")
    else:
        for t in d["xt"]:
            if not any(at(pxm(t) + dx, y1 + 2) == BLACK for dx in (-1, 0, 1)):
                bad(f"falta la marca de x en {t}")

    # leyenda
    named = [s for s in case["series"] if s["name"]]
    legend = None
    if named:
        w = 8 * max(len(s["name"]) for s in named) + 28
        h = 14 * len(named) + 4
        lx, ly = x1 - w - 6, y0 + 6
        legend = (lx, ly, w, h)
        for i, s in enumerate(named):
            if at(lx + 11, ly + 9 + 14 * i) != tuple(s["color"]):
                bad(f"falta el cuadrito de la leyenda de {s['name']}")

    def in_legend(x, y):
        return legend is not None and legend[0] - 1 <= x <= legend[0] + legend[2] and legend[1] - 1 <= y <= legend[1] + legend[3]

    if case["title"]:
        if not any(at(x, y) != WHITE for y in range(8, 24) for x in range(0, W, 1)):
            bad("falta el título")

    colors = [tuple(s["color"]) for s in case["series"]]

    def there_is(x, y, allowed, radio=1):
        for dx in range(-radio, radio + 1):
            for dy in range(-radio, radio + 1):
                if at(x + dx, y + dy) in allowed:
                    return True
        return False

    nbar = sum(1 for s in case["series"] if s["kind"] == "bars")
    kbar = 0
    for si, s in enumerate(case["series"]):
        c = tuple(s["color"])
        later = set(colors[si:])
        if s["kind"] == "line":
            n = len(s["xs"])
            for i in range(n - 1):
                if s["ys"][i] is None or s["ys"][i + 1] is None:
                    continue
                for t in (0.0, 0.25, 0.5, 0.75, 1.0):
                    x = s["xs"][i] + t * (s["xs"][i + 1] - s["xs"][i])
                    y = s["ys"][i] + t * (s["ys"][i + 1] - s["ys"][i])
                    X, Y = pxm(x), pym(y)
                    if in_legend(X, Y):
                        continue
                    if not there_is(X, Y, later):
                        bad(f"la línea de {s['name']!r} no pasa por ({X}, {Y}) en el tramo {i}")
                        break
        elif s["kind"] == "points":
            for x, y in zip(s["xs"], s["ys"]):
                if y is None:
                    continue
                X, Y = pxm(x), pym(y)
                if in_legend(X, Y):
                    continue
                if not there_is(X, Y, later):
                    bad(f"falta el punto ({X}, {Y}) de {s['name']!r}")
        elif s["kind"] == "bars":
            ncat = max([len(case["cats"])] + [len(q["ys"]) for q in case["series"] if q["kind"] == "bars"])
            slot = (x1 - x0) / max(ncat, 1)
            width_b = slot * 0.8 / max(nbar, 1)
            base = pym(0.0)
            for i, v in enumerate(s["ys"]):
                left = x0 + i * slot + slot * 0.1 + kbar * width_b
                xl, xr = round_(left), round_(left + width_b)
                top = pym(v)
                lo_, hi_ = min(top, base), max(top, base)
                if hi_ - lo_ < 4 or xr - xl < 3:
                    continue
                cx, cy = (xl + xr) // 2, (lo_ + hi_) // 2
                if not in_legend(cx, cy) and not there_is(cx, cy, later, 0):
                    bad(f"la barra {i} de {s['name']!r} no tiene su color en ({cx}, {cy})")
                if not in_legend(cx, lo_ - 3) and at(cx, lo_ - 3) == c:
                    bad(f"la barra {i} de {s['name']!r} sobrepasa su altura")
            kbar += 1
        elif s["kind"] == "hist":
            b = ref_borders(s["data"], s["bins"])
            cu = ref_counts(s["data"], s["bins"])
            base = pym(0.0)
            for j, cnt in enumerate(cu):
                xl, xr = pxm(b[j]), pxm(b[j + 1])
                top = pym(cnt)
                if base - top < 4 or xr - xl < 3:
                    continue
                cx, cy = (xl + xr) // 2, (top + base) // 2
                allowed = later | ({(40, 40, 40)} if len(hist) > 1 else set())
                if not in_legend(cx, cy) and not there_is(cx, cy, allowed, 0):
                    bad(f"la caja {j} del histograma no tiene su color en ({cx}, {cy})")
                if not in_legend(cx, top - 3) and at(cx, top - 3) == c:
                    bad(f"la caja {j} sobrepasa su altura")

    if case["title"] == "Gap":
        c = (200, 30, 30)
        X = pxm(3)
        if any(at(X, y) == c for y in range(y0 + 1, y1)):
            bad("la línea cruza el NaN")


def main():
    global np, Image
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        print("OK: test_plot_python se omite (sin numpy o Pillow en esta máquina)")
        return 0
    rng = random.Random(17)
    cases = [random_case(rng) for _ in range(120)] + [hollow_case(rng)]
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.json"), "w", encoding="utf-8") as f:
            json.dump({"cases": cases}, f)
        binary = os.path.join(tmp, "c")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/plot_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_plot_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or "ERROR" in r.stdout:
            print(r.stdout[-2000:] + r.stderr)
            print("test_plot_python: FALLA, el programa terminó con", r.returncode)
            return 1
        blocks, current = [], None
        for line_ in r.stdout.splitlines():
            if line_.startswith("CASE"):
                current = []
                blocks.append(current)
            elif current is not None:
                current.append(line_)
        errors_ = []
        if len(blocks) != len(cases):
            errors_.append(f"se esperaban {len(cases)} gráficos y salieron {len(blocks)}")
        else:
            for k, (case, block) in enumerate(zip(cases, blocks)):
                try:
                    check_case(k, case, block, os.path.join(tmp, f"c{k}.png"), errors_)
                except Exception as e:
                    errors_.append(f"caso {k}: excepción {type(e).__name__}: {e}")
    if errors_:
        print("\n".join(errors_[:12]))
        print(f"test_plot_python: FALLA ({len(errors_)} problemas)")
        return 1
    print(f"test_plot_python: OK ({len(cases)} gráficos: marcas y etiquetas contra la referencia, "
          "histogramas contra numpy, y los píxeles de cada PNG contra Pillow)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
