"""lib/game (reloj, entrada, hojas, animación, mapa, choques, cámara) contra una referencia en Python.

    python3 tests/test_game_python.py            (SCAR_TEST_SEED=n para otra)

Python inventa los casos y los escribe en cases.json; tests/game_python.scar los corre con lib/game y
escribe un resultado por línea (lib/game usa lib/gui, que enlaza con SDL2: sin SDL2 instalado la prueba
se omite). La referencia de Python calcula lo mismo de otra manera:

  - reloj: la cuenta paso a paso, más una ley (sin tope, los pasos dados son floor(ms * hz / 1000));
  - animación: la lista de cuadros de una pasada (ida y vuelta incluida) indexada con k % largo;
  - choques: se mueve de a UN píxel, y en cada píxel se prueba la caja contra TODAS las baldosas
    sólidas (lib/game, en cambio, salta de baldosa en baldosa y se pega a la pared);
  - mapa en texto, cámara y entrada: otra escritura de las mismas reglas;
  - hojas y dibujo del mapa: píxel por píxel con la mezcla por alfa de lib/canvas, mirando TODAS las
    baldosas (lib/game solo mira las que se ven), y la hoja leída también por un PNG guardado y vuelto a leer;
  - una autocomprobación: si se estropea un resultado, el comparador lo tiene que notar.
"""

import json
import math
import os
import random
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def c_div(a, b):
    """División entera hacia el cero (la de C y de SCAR)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


def c_mod(a, b):
    return a - b * c_div(a, b)


def signed32(u):
    return u - (1 << 32) if u >= (1 << 31) else u


# ---------------------------------------------------------------------------------------------
# Referencias
# ---------------------------------------------------------------------------------------------

def ref_clock(hz, maximum, dts):
    acc = 0
    steps = []
    for dt in dts:
        dt = min(1000, max(0, dt))
        acc += dt * hz
        n = acc // 1000
        if n > maximum:
            n = maximum
            acc %= 1000
        else:
            acc -= n * 1000
        steps.append(n)
    return ",".join(map(str, steps)) + " " + str(acc)


def ref_hours(hz, ts):
    acc = 0
    out = []
    last = None
    for t in ts:
        if last is None:
            out.append(0)
        else:
            dt = t - last
            if dt < 0:
                dt += 1 << 31
            dt = min(1000, max(0, dt))
            acc += dt * hz
            n = acc // 1000
            if n > 5:
                n = 5
                acc %= 1000
            else:
                acc -= n * 1000
            out.append(n)
        last = t
    return ",".join(map(str, out))


def ref_anim(first, amount, ms, mode_, ts):
    if mode_ == 2 and amount > 1:
        seq = list(range(amount)) + list(range(amount - 2, 0, -1))
    else:
        seq = list(range(amount))
    frames, term = [], []
    for t in ts:
        if t <= 0 or amount == 1:
            f = 0
        else:
            k = t // ms
            f = min(k, amount - 1) if mode_ == 0 else seq[k % len(seq)]
        frames.append(first + f)
        term.append(1 if (mode_ == 0 and t >= amount * ms) else 0)
    dur = 2 * (amount - 1) * ms if (mode_ == 2 and amount > 1) else amount * ms
    return ",".join(map(str, frames)) + " " + ",".join(map(str, term)) + " " + str(dur)


def ref_text(size, s):
    lines_ = s.replace("\r", "").split("\n")
    if lines_ and lines_[-1] == "":
        lines_.pop()
    rows_ = max(1, len(lines_))
    cols = max([1] + [len(x) for x in lines_])
    cells = [0] * (cols * rows_)
    for f, x in enumerate(lines_):
        for c, ch in enumerate(x):
            if ch == "#":
                v = 1
            elif ch in "123456789":
                v = int(ch)
            elif ch in "abcdefghi":
                v = -1 - "abcdefghi".index(ch)
            else:
                v = 0
            cells[f * cols + c] = v
    return f"{cols} {rows_} " + ",".join(map(str, cells))


class Grid:
    def __init__(self, cols, rows_, size, cells, outside):
        self.cols, self.rows_, self.size, self.cells, self.outside = cols, rows_, size, cells, outside

    def overwrites(self, x, y, w, h):
        t = self.size
        if self.outside > 0 and (x < 0 or y < 0 or x + w > self.cols * t or y + h > self.rows_ * t):
            return True
        for f in range(self.rows_):
            for c in range(self.cols):
                if self.cells[f * self.cols + c] > 0:
                    if x < (c + 1) * t and c * t < x + w and y < (f + 1) * t and f * t < y + h:
                        return True
        return False


def ref_body(m, x, y, w, h, movs):
    rx = ry = 0.0
    out = []
    for dx8, dy8 in movs:
        vx = vy = 1.0
        floor_ = ceiling = False
        wall = 0
        rx += dx8 / 8.0
        n = math.floor(rx + 0.5)
        rx -= n
        step = 1 if n > 0 else -1
        for _ in range(abs(n)):
            if m.overwrites(x + step, y, w, h):
                rx = 0.0
                vx = 0.0
                wall = step
                break
            x += step
        ry += dy8 / 8.0
        n = math.floor(ry + 0.5)
        ry -= n
        step = 1 if n > 0 else -1
        for _ in range(abs(n)):
            if m.overwrites(x, y + step, w, h):
                ry = 0.0
                vy = 0.0
                if step > 0:
                    floor_ = True
                else:
                    ceiling = True
                break
            y += step
        out.append(f"{x} {y} {math.floor(rx * 8.0 + 0.5)} {math.floor(ry * 8.0 + 0.5)} "
                   f"{int(floor_)}{int(ceiling)} {wall} {int(vx == 0.0)}{int(vy == 0.0)} "
                   f"{int(m.overwrites(x, y, w, h))}{int(m.overwrites(x, y + 1, w, h))}")
    return out


def within(v, view_, world):
    if world <= view_:
        return -((view_ - world) // 2)
    return max(0, min(v, world - view_))


def toward(current, goal, num, den):
    d = goal - current
    if d == 0:
        return current
    step = c_div(d * num, den)
    if step == 0:
        step = 1 if d > 0 else -1
    if (d > 0 and step > d) or (d < 0 and step < d):
        step = d
    return current + step


def ref_camera(width, height, mw, mh, ops):
    x = y = 0
    out = []
    for op in ops:
        type_, a, b = op[0], op[1], op[2]
        if type_ == "look":
            x, y = within(a, width, mw), within(b, height, mh)
        elif type_ == "center":
            x, y = within(a - width // 2, width, mw), within(b - height // 2, height, mh)
        else:
            num, den = op[3], op[4]
            x = toward(x, within(a - width // 2, width, mw), num, den)
            y = toward(y, within(b - height // 2, height, mh), num, den)
        bw = 1 + c_mod(a + b, 37) + 37
        bh = 1 + c_mod(a * 3 + b, 29) + 29
        vis = a < x + width and x < a + bw and b < y + height and y < b + bh
        out.append(f"{x} {y} {a - x} {b - y} {a + x} {b + y} {int(vis)}")
    return out


def ref_input(codes, steps, query_):
    now = {c: False for c in codes}
    before = dict(now)
    out = []
    for p in steps:
        before = dict(now)
        for cod, v in p:
            if cod in now:
                now[cod] = bool(v)
        s = ""
        for cod in query_:
            a = now.get(cod, False)
            b = before.get(cod, False)
            s += f"{int(a)}{int(a and not b)}{int(b and not a)} "
        minus_, plus_ = query_[0], query_[1]
        s += str(int(now.get(plus_, False)) - int(now.get(minus_, False)))
        out.append(s)
    return out


def shuffle(background, c):
    """El "over" de lib/canvas.blend, con enteros de 32 bits sin signo."""
    background &= 0xFFFFFFFF
    c &= 0xFFFFFFFF
    sa = c >> 24
    if sa == 255:
        return c
    if sa == 0:
        return background
    da = background >> 24
    rest = da * (255 - sa)
    oa = sa * 255 + rest

    def channel(s):
        return ((c >> s & 255) * sa * 255 + (background >> s & 255) * rest + oa // 2) // oa

    return ((oa + 127) // 255 << 24) | (channel(16) << 16) | (channel(8) << 8) | channel(0)


def sum_(px):
    h = 0
    for p in px:
        h = (h * 31 + (p & 0xFFFFFFFF)) % 2147483647
    return h


def ref_sheet(img, iw, ih, cw, ch, dest, dw, dh, ops):
    cols, rows_ = iw // cw, ih // ch
    d = [p & 0xFFFFFFFF for p in dest]
    for mirror_, i, x, y in ops:
        if i < 0 or i >= cols * rows_:
            continue
        fx, fy = (i % cols) * cw, (i // cols) * ch
        for oy in range(ch):
            for ox in range(cw):
                sx = fx + cw - 1 - ox if mirror_ else fx + ox
                px, py = x + ox, y + oy
                if 0 <= px < dw and 0 <= py < dh:
                    d[py * dw + px] = shuffle(d[py * dw + px], img[(fy + oy) * iw + sx])
    return f"{cols * rows_} {sum_(d)} {sum_(d)}"


def ref_drawing(m, img, iw, ih, cw, ch, vw, vh, cx, cy):
    camx = within(cx, vw, m.cols * m.size)
    camy = within(cy, vh, m.rows_ * m.size)
    d = [0xFF0A141E] * (vw * vh)
    cols, rows_ = iw // cw, ih // ch
    for f in range(m.rows_):
        for c in range(m.cols):
            v = m.cells[f * m.cols + c]
            if v == 0:
                continue
            k = v - 1 if v > 0 else -v - 1
            if k < 0 or k >= cols * rows_:
                continue
            fx, fy = (k % cols) * cw, (k // cols) * ch
            for oy in range(ch):
                for ox in range(cw):
                    px, py = c * m.size - camx + ox, f * m.size - camy + oy
                    if 0 <= px < vw and 0 <= py < vh:
                        d[py * vw + px] = shuffle(d[py * vw + px], img[(fy + oy) * iw + fx + ox])
    return f"{camx} {camy} {sum_(d)}"


# ---------------------------------------------------------------------------------------------
# Casos al azar
# ---------------------------------------------------------------------------------------------

def random_color(rng):
    a = rng.choice([0, 255, 255, 255, rng.randrange(256)])
    return signed32((a << 24) | (rng.randrange(256) << 16) | (rng.randrange(256) << 8) | rng.randrange(256))


def random_image(rng, w, h):
    return [random_color(rng) for _ in range(w * h)]


def random_map(rng):
    size = rng.choice([1, 2, 4, 8, 16])
    cols, rows_ = rng.randrange(2, 15), rng.randrange(2, 11)
    cells = [rng.choice([0, 0, 0, 0, 0, 1, 1, 2, 3, -1, -2]) for _ in range(cols * rows_)]
    return {"size": size, "cols": cols, "rows": rows_, "cells": cells, "outside": rng.choice([0, 1, 1])}


def random_cases(rng):
    cases = {"clocks": [], "hours": [], "anims": [], "texts": [], "maps": [], "cameras": [], "inputs": [],
             "sheets": [], "drawings": []}
    esp = {}

    for k in range(40):
        hz = rng.choice([1, 10, 30, 60, 60, 120, 144, 1000])
        maximum = rng.choice([1, 3, 5, 5, 8])
        dts = [rng.choice([0, 1, 8, 16, 17, 33, 100, 500, 1000, 5000, -5, rng.randrange(0, 70)]) for _ in range(rng.randrange(1, 40))]
        cases["clocks"].append({"hz": hz, "maximum": maximum, "dts": dts})
        esp[("R", k)] = ref_clock(hz, maximum, dts)
    # ley: sin tope, los pasos dados son floor(ms * hz / 1000) (con ms y hz que no llegan al tope)
    for k in range(40, 60):
        hz = rng.choice([30, 60, 75, 144])
        dts = [rng.randrange(0, 1000 // hz * 5 + 1) for _ in range(rng.randrange(5, 60))]
        cases["clocks"].append({"hz": hz, "maximum": 1000, "dts": dts})
        esp[("R", k)] = ref_clock(hz, 1000, dts)
        given = sum(int(x) for x in esp[("R", k)].split(" ")[0].split(","))
        assert given == sum(dts) * hz // 1000, "la ley del reloj no la cumple ni la referencia"
    for k in range(25):
        hz = rng.choice([30, 60, 120])
        t = rng.choice([0, 1000, 2147483647 - 40, 2147483647 - 3])
        ts = []
        for _ in range(rng.randrange(2, 30)):
            ts.append(t)
            t = (t + rng.choice([0, 5, 16, 17, 40, 300, 2000])) % (1 << 31)
        cases["hours"].append({"hz": hz, "t": ts})
        esp[("P", k)] = ref_hours(hz, ts)

    for k in range(60):
        amount = rng.choice([1, 2, 3, 4, 6, 8])
        first, ms, mode_ = rng.randrange(0, 20), rng.choice([1, 16, 100, 125]), rng.randrange(3)
        ts = [rng.choice([-5, 0, 1, ms - 1, ms, ms * amount - 1, ms * amount, ms * 3 * amount + 7, rng.randrange(0, 5000)])
              for _ in range(30)]
        cases["anims"].append({"first": first, "count": amount, "ms": ms, "mode": mode_, "ts": ts})
        esp[("A", k)] = ref_anim(first, amount, ms, mode_, ts)

    letters = "...........#####123456789abcdefghi  xz"
    fixed = ["", "\n", "#", "#\n", "#.\n#", "\n\n#", "##\n#\n###\n", "#\r\n..\r\n", "a1\n\nb", ".\n.\n."]
    for k in range(40):
        if k < len(fixed):
            s = fixed[k]
        else:
            s = "\n".join("".join(rng.choice(letters) for _ in range(rng.randrange(0, 12))) for _ in range(rng.randrange(1, 8)))
            if rng.random() < 0.5:
                s += "\n"
        size = rng.choice([4, 8, 16])
        cases["texts"].append({"size": size, "s": s})
        esp[("T", k)] = ref_text(size, s)

    for k in range(40):
        mp = random_map(rng)
        m = Grid(mp["cols"], mp["rows"], mp["size"], mp["cells"], mp["outside"])
        W, H = m.cols * m.size, m.rows_ * m.size
        bodies = []
        q = 0
        while len(bodies) < 3:
            w, h = rng.randrange(1, m.size * 2 + 2), rng.randrange(1, m.size * 2 + 2)
            if m.outside:
                x, y = rng.randrange(0, W), rng.randrange(0, H)
            else:
                x, y = rng.randrange(-2 * m.size, W + 2 * m.size), rng.randrange(-2 * m.size, H + 2 * m.size)
            if m.overwrites(x, y, w, h):
                q += 1
                if q > 200:
                    break
                continue
            big = rng.random() < 0.3
            cap = 400 if big else 20
            movs = [[rng.choice([0, rng.randrange(-cap, cap + 1), rng.randrange(-4, 5)]),
                     rng.choice([0, rng.randrange(-cap, cap + 1), rng.randrange(-4, 5)])] for _ in range(30)]
            bodies.append({"x": x, "y": y, "w": w, "h": h, "movs": movs})
        mp["bodies"] = bodies
        cases["maps"].append(mp)
        for qi, cu in enumerate(bodies):
            for j, line_ in enumerate(ref_body(m, cu["x"], cu["y"], cu["w"], cu["h"], cu["movs"])):
                esp[("M", k, qi, j)] = line_

    for k in range(40):
        width, height = rng.randrange(8, 200), rng.randrange(8, 120)
        mw, mh = rng.choice([width, width + rng.randrange(1, 400), max(1, width - rng.randrange(0, 6))]), \
            rng.choice([height, height + rng.randrange(1, 300), max(1, height - rng.randrange(0, 6))])
        ops = []
        for _ in range(40):
            t = rng.choice(["look", "center", "smooth", "smooth"])
            a, b = rng.randrange(-100, mw + 100), rng.randrange(-100, mh + 100)
            if t == "smooth":
                den = rng.choice([1, 2, 4, 8, 16])
                ops.append([t, a, b, rng.randrange(0, 2 * den + 1), den])
            else:
                ops.append([t, a, b])
        cases["cameras"].append({"width": width, "height": height, "mw": mw, "mh": mh, "ops": ops})
        for j, line_ in enumerate(ref_camera(width, height, mw, mh, ops)):
            esp[("C", k, j)] = line_

    for k in range(30):
        codes = rng.sample([4, 7, 22, 26, 40, 41, 44, 79, 80, 81, 82], rng.randrange(2, 7))
        query_ = [rng.choice(codes), rng.choice(codes)] + [rng.choice(codes + [3, 99]) for _ in range(3)]
        steps = [[[rng.choice(codes + [5, 100]), rng.randrange(2)] for _ in range(rng.randrange(0, 4))] for _ in range(40)]
        cases["inputs"].append({"codes": codes, "query": query_, "steps": steps})
        for j, line_ in enumerate(ref_input(codes, steps, query_)):
            esp[("E", k, j)] = line_

    for k in range(25):
        cw, ch = rng.randrange(1, 9), rng.randrange(1, 9)
        cols, rows_ = rng.randrange(1, 5), rng.randrange(1, 4)
        iw, ih = cw * cols + rng.randrange(0, 3), ch * rows_ + rng.randrange(0, 3)
        img = random_image(rng, iw, ih)
        dw, dh = rng.randrange(4, 40), rng.randrange(4, 40)
        dest = random_image(rng, dw, dh)
        ops = [[rng.randrange(2), rng.randrange(-2, cols * rows_ + 2), rng.randrange(-8, dw + 8), rng.randrange(-8, dh + 8)]
               for _ in range(12)]
        cases["sheets"].append({"cw": cw, "ch": ch, "img": {"w": iw, "h": ih, "px": img},
                               "dest": {"w": dw, "h": dh, "px": dest}, "ops": ops})
        esp[("H", k)] = ref_sheet(img, iw, ih, cw, ch, dest, dw, dh, ops)

    for k in range(25):
        mp = random_map(rng)
        size = mp["size"]
        cw = ch = rng.choice([size, size, max(1, size - 1)])
        cols, rows_ = rng.randrange(1, 4), rng.randrange(1, 4)
        img = random_image(rng, cw * cols, ch * rows_)
        vw, vh = rng.randrange(4, 60), rng.randrange(4, 50)
        cx = rng.randrange(-20, mp["cols"] * size + 20)
        cy = rng.randrange(-20, mp["rows"] * size + 20)
        mp.update({"cw": cw, "ch": ch, "img": {"w": cw * cols, "h": ch * rows_, "px": img}, "vw": vw, "vh": vh, "cx": cx, "cy": cy})
        cases["drawings"].append(mp)
        m = Grid(mp["cols"], mp["rows"], size, mp["cells"], mp["outside"])
        esp[("D", k)] = ref_drawing(m, img, cw * cols, ch * rows_, cw, ch, vw, vh, cx, cy)
    return cases, esp


def read_(output):
    got = {}
    for line_ in output.splitlines():
        p = line_.split(" ")
        if p[0] in ("R", "P", "A", "T", "H", "D"):
            got[(p[0], int(p[1]))] = " ".join(p[2:])
        elif p[0] == "M":
            got[("M", int(p[1]), int(p[2]), int(p[3]))] = " ".join(p[4:])
        elif p[0] in ("C", "E"):
            got[(p[0], int(p[1]), int(p[2]))] = " ".join(p[3:])
    return got


def compare(esp, got):
    errors_ = []
    for k in sorted(set(esp) | set(got)):
        if esp.get(k) != got.get(k):
            errors_.append(f"{k}: lib={got.get(k)!r} python={esp.get(k)!r}")
    return errors_


def main():
    rng = random.Random(int(os.environ.get("SCAR_TEST_SEED", "24")))
    cases, esp = random_cases(rng)
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.json"), "w") as f:
            json.dump(cases, f)
        binary = os.path.join(tmp, "b")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/game_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            if "scarsdl" in (b.stdout + b.stderr):
                print("OK: lib/game se omite (no hay SDL2 para enlazar lib/gui)")
                return 0
            print(b.stdout + b.stderr)
            print("test_game_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=900)
    if r.returncode != 0 or "ERROR" in r.stdout:
        print(r.stdout[-2000:] + r.stderr[-2000:])
        print("test_game_python: FALLA, el programa terminó con", r.returncode)
        return 1
    got = read_(r.stdout)
    errors_ = compare(esp, got)
    if errors_:
        print("\n".join(errors_[:12]))
        print(f"test_game_python: FALLA ({len(errors_)} diferencias de {len(esp)})")
        return 1
    for tag_ in "RPATMCEHD":
        bad_one = dict(got)
        key_ = next(k for k in bad_one if k[0] == tag_)
        bad_one[key_] = bad_one[key_] + "9"
        if not compare(esp, bad_one):
            print(f"test_game_python: FALLA, la autocomprobación no notó un resultado estropeado ({tag_})")
            return 1
    print(f"OK: lib/game contra la referencia de Python: {len(esp)} resultados "
          f"({len(cases['maps'])} mapas con choques, {len(cases['cameras'])} cámaras, {len(cases['clocks'])} relojes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
