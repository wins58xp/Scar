"""lib/physics (rayos, cuerpo_en, contactos_de, impulso) contra una referencia en Python.

    python3 tests/test_physics_queries_python.py

tests/physics_queries_python.scar arma 10 mundos al azar (círculos y cajas), tira 60 rayos por mundo
(sueltos, paralelos a un eje, apuntados a un centro, y con el origen adentro de un cuerpo), pregunta por 40
puntos (más 4 pegados al borde de cada cuerpo, adentro y afuera) y por los contactos de cada cuerpo, y da un impulso. Acá se calcula todo de otra manera:
  - rayo contra círculo: por la proyección del centro sobre el rayo (distancia mínima y cuerda);
  - rayo contra caja: contra cada uno de los 4 lados por separado, quedándose con el más cercano;
  - contactos: círculo-círculo por distancia, caja-caja por solape de intervalos, círculo-caja por el
    punto de la caja más cercano al centro;
  - además cada rayo se comprueba marchando por él de a 0,005: nunca puede haber un cuerpo adentro antes
    del t que dio la librería, y si no dio en nada no puede haber ninguno en todo el recorrido.
Autocomprobación: si se estropea una línea de la salida, el comparador lo tiene que notar.
"""

import math
import os
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOL = 1e-9


class Body:
    def __init__(self, shape, x, y, s1, s2, mass):
        self.f, self.x, self.y, self.mass = shape, x, y, mass
        if shape == 0:
            self.r = s1
        else:
            self.a, self.b = s1 / 2, s2 / 2

    def inside_pts(self, px, py, strict=True):
        dx, dy = px - self.x, py - self.y
        if self.f == 0:
            return dx * dx + dy * dy < self.r * self.r if strict else dx * dx + dy * dy <= self.r * self.r
        if strict:
            return abs(dx) < self.a and abs(dy) < self.b
        return abs(dx) <= self.a and abs(dy) <= self.b


def ray_body(c, ox, oy, dx, dy, maximum):
    """(t, nx, ny) o None."""
    if c.inside_pts(ox, oy, strict=False):
        return (0.0, -dx, -dy)
    if c.f == 0:
        vx, vy = c.x - ox, c.y - oy
        tca = vx * dx + vy * dy
        d2 = vx * vx + vy * vy - tca * tca
        if tca < 0 or d2 > c.r * c.r:
            return None
        t = tca - math.sqrt(c.r * c.r - d2)
        if t > maximum:
            return None
        return (t, (ox + dx * t - c.x) / c.r, (oy + dy * t - c.y) / c.r)
    best = None
    for side in range(4):
        if side < 2:
            sg = 1 if side == 0 else -1
            xe = c.x + sg * c.a
            if dx == 0:
                continue
            t = (xe - ox) / dx
            y = oy + dy * t
            ok = t >= 0 and abs(y - c.y) <= c.b
            nor = (sg, 0.0)
        else:
            sg = 1 if side == 2 else -1
            ye = c.y + sg * c.b
            if dy == 0:
                continue
            t = (ye - oy) / dy
            x = ox + dx * t
            ok = t >= 0 and abs(x - c.x) <= c.a
            nor = (0.0, sg)
        if ok and (best is None or t < best[0]):
            best = (t, nor[0], nor[1])
    if best is None or best[0] > maximum:
        return None
    return best


def touch(i, j):
    if i.f == 0 and j.f == 0:
        return math.hypot(j.x - i.x, j.y - i.y) < i.r + j.r
    if i.f == 1 and j.f == 1:
        return abs(j.x - i.x) < i.a + j.a and abs(j.y - i.y) < i.b + j.b
    c, k = (i, j) if i.f == 0 else (j, i)
    qx = min(k.x + k.a, max(k.x - k.a, c.x))
    qy = min(k.y + k.b, max(k.y - k.b, c.y))
    return (c.x - qx) ** 2 + (c.y - qy) ** 2 < c.r * c.r


def near(a, b):
    return abs(a - b) <= TOL * max(1.0, abs(a), abs(b))


def check_value(output):
    errors_ = []
    world = -1
    bodies = []
    nrayos = 0
    seen_set = {"RAYO": 0, "PUNTO": 0, "CONTACTOS": 0, "IMPULSO": 0}
    hits = 0
    for line_ in output:
        p = line_.split()
        if not p:
            continue
        if p[0] == "MUNDO":
            world = int(p[1])
            bodies = []
        elif p[0] == "CUERPO":
            bodies.append(Body(int(p[1]), *map(float, p[2:7])))
        elif p[0] == "RAYO0":
            if p[1] != "-1":
                errors_.append("rayo sin dirección dio en algo")
        elif p[0] == "RAYO":
            ox, oy, dx0, dy0, maximum = map(float, p[1:6])
            body_ = int(p[6])
            t, x, y, nx, ny = map(float, p[7:12])
            seen_set["RAYO"] += 1
            length_ = math.hypot(dx0, dy0)
            dx, dy = dx0 / length_, dy0 / length_
            best = None
            for i, c in enumerate(bodies):
                h = ray_body(c, ox, oy, dx, dy, maximum)
                if h is not None and (best is None or h[0] < best[1][0]):
                    best = (i, h)
            if best is None:
                if body_ != -1:
                    errors_.append("mundo %d: rayo dio en %d y no debía dar en nada" % (world, body_))
                # marcha: no puede haber ningún cuerpo en todo el recorrido
                s = 0.0
                while s <= maximum:
                    if any(c.inside_pts(ox + dx * s, oy + dy * s) for c in bodies):
                        errors_.append("mundo %d: no dio en nada pero hay un cuerpo a t=%.3f" % (world, s))
                        break
                    s += 0.005
            else:
                hits += 1
                i, (te, nex, ney) = best
                if body_ != i or not (near(t, te) and near(nx, nex) and near(ny, ney)
                                       and near(x, ox + dx * te) and near(y, oy + dy * te)):
                    errors_.append("mundo %d: rayo esperaba cuerpo %d t=%r n=(%r,%r) y dio %d t=%r n=(%r,%r)"
                                   % (world, i, te, nex, ney, body_, t, nx, ny))
                s = 0.0
                while s < te - 0.02:
                    if any(c.inside_pts(ox + dx * s, oy + dy * s) for c in bodies):
                        errors_.append("mundo %d: hay un cuerpo antes (t=%.3f) del que dio la librería" % (world, s))
                        break
                    s += 0.005
        elif p[0] == "PUNTO":
            px, py = float(p[1]), float(p[2])
            seen_set["PUNTO"] += 1
            esp = next((i for i, c in enumerate(bodies) if c.inside_pts(px, py)), -1)
            if int(p[3]) != esp:
                errors_.append("mundo %d: punto (%r, %r) esperaba %d y dio %s" % (world, px, py, esp, p[3]))
        elif p[0] == "CONTACTOS":
            c = int(p[1])
            seen_set["CONTACTOS"] += 1
            esp = [j for j in range(len(bodies)) if j != c and touch(bodies[c], bodies[j])]
            got_ = [int(v) for v in p[3:]]
            if got_ != esp or int(p[2]) != len(esp):
                errors_.append("mundo %d: contactos de %d esperaba %s y dio %s" % (world, c, esp, got_))
        elif p[0] == "IMPULSO":
            jx, jy, vx, vy = map(float, p[1:5])
            seen_set["IMPULSO"] += 1
            im = 1.0 / bodies[0].mass
            if not (near(vx, 1.0 + jx * im) and near(vy, 2.0 + jy * im)):
                errors_.append("mundo %d: impulso da (%r, %r)" % (world, vx, vy))
    expected_list = {"RAYO": 600, "PUNTO": None, "CONTACTOS": None, "IMPULSO": 10}
    for k, v in expected_list.items():
        if v is not None and seen_set[k] != v:
            errors_.append("se esperaban %d líneas %s y hay %d" % (v, k, seen_set[k]))
    if seen_set["PUNTO"] < 400:
        errors_.append("faltan puntos: %d" % seen_set["PUNTO"])
    return errors_, hits, seen_set


def main():
    with tempfile.TemporaryDirectory() as tmp:
        binary = os.path.join(tmp, "fc")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/physics_queries_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print("test_physics_queries_python: FALLA al compilar\n" + b.stdout[-800:] + b.stderr[-800:])
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        print("test_physics_queries_python: FALLA, el programa terminó con", r.returncode)
        return 1
    output = r.stdout.strip().splitlines()
    errors_, hits, seen_set = check_value(output)
    if errors_:
        print("test_physics_queries_python: FALLA\n  " + "\n  ".join(errors_[:10]))
        return 1
    if hits < 150:
        print("test_physics_queries_python: FALLA, solo %d rayos dieron en algo (poca cobertura)" % hits)
        return 1
    # autocomprobación: se estropea un rayo que dio en algo, un punto y un contacto
    for pref, change in (("RAYO ", lambda p: p[:7] + [str(float(p[7]) + 0.001)] + p[8:]),
                         ("PUNTO ", lambda p: p[:3] + [str(int(p[3]) + 1)]),
                         ("IMPULSO ", lambda p: p[:3] + [str(float(p[3]) + 0.5)] + p[4:])):
        bad_one = list(output)
        for i, l in enumerate(bad_one):
            p = l.split()
            if l.startswith(pref) and (pref != "RAYO " or p[6] != "-1"):
                bad_one[i] = " ".join(change(p))
                break
        if not check_value(bad_one)[0]:
            print("test_physics_queries_python: FALLA, la autocomprobación no notó un cambio en", pref)
            return 1
    print("test_physics_queries_python: OK (%d rayos, %d dieron en algo, %d puntos, %d impulsos)"
          % (seen_set["RAYO"], hits, seen_set["PUNTO"], seen_set["IMPULSO"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
