"""lib/math contra numpy y scipy.

    python3 tests/test_math_numpy.py

Compila tests/math_numpy.scar, que genera matrices, ejes y ángulos con el
xorshift32 de mate, y los mismos datos se regeneran acá con un xorshift32 en
Python (así también se prueba el generador). Se compara con numpy (producto,
determinante, inversa), scipy.spatial.transform.Rotation (rotación por eje,
producto de cuaterniones, slerp), una vista de cámara armada aparte, math
(atan2, asin, acos) y los 1000 primeros números del generador, que tienen que
ser idénticos. Tolerancia: 1e-12 (los f64 se imprimen con todos sus dígitos).

Sin numpy o scipy se omite.
"""

import math
import os
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOL = 1e-12


class Xorshift32:
    def __init__(self, seed_):
        self.x = (seed_ if seed_ != 0 else 2463534242) & 0xFFFFFFFF

    def next_(self):
        x = self.x
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= x >> 17
        x ^= (x << 5) & 0xFFFFFFFF
        self.x = x
        return x - (1 << 32) if x >= 1 << 31 else x

    def uniform(self):
        u = self.next_()
        return (u + 4294967296.0 if u < 0 else float(u)) / 4294967296.0

    def between(self, lo, hi):
        return lo + (hi - lo) * self.uniform()


def main():
    try:
        import numpy as np
        from scipy.spatial.transform import Rotation, Slerp
    except ImportError:
        print("OK: test_math_numpy se omite (sin numpy/scipy en esta máquina)")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        binary = os.path.join(tmp, "m")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/math_numpy.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_math_numpy: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=ROOT_DIR, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("test_math_numpy: FALLA, el programa terminó con", r.returncode)
            return 1

    scar = {}
    for line_ in r.stdout.splitlines():
        p = line_.split()
        scar[(p[0], int(p[1]))] = p[2:]

    bad_list, n, worst = [], 0, 0.0

    def compare(etq, k, expected_):
        nonlocal n, worst
        obtained = np.array([float(v) for v in scar[(etq, k)]])
        expected_ = np.asarray(expected_, dtype=float).ravel()
        d = float(np.max(np.abs(obtained - expected_) / np.maximum(1.0, np.abs(expected_))))
        n += 1
        worst = max(worst, d)
        if not d <= TOL:
            bad_list.append(f"  {etq} {k}: diferencia relativa {d:.3e}")

    def axis_angle(axis, ang):
        e = np.array(axis) / np.linalg.norm(axis)
        return Rotation.from_rotvec(e * ang)

    g = Xorshift32(20261026)
    for k in range(20):
        a = np.array([[g.between(-1, 1) for _ in range(4)] for _ in range(4)])
        b = np.array([[g.between(-1, 1) for _ in range(4)] for _ in range(4)])
        compare("PROD", k, a @ b)
        compare("DET", k, [np.linalg.det(a)])
        compare("INV", k, np.linalg.inv(a))
    for k in range(20):
        axis = [g.between(-1, 1) for _ in range(3)]
        ang = g.between(-3, 3)
        m = np.eye(4)
        r1 = axis_angle(axis, ang)
        m[:3, :3] = r1.as_matrix()
        compare("ROT", k, m)
        axis2 = [g.between(-1, 1) for _ in range(3)]
        ang2 = g.between(-3, 3)
        r2 = axis_angle(axis2, ang2)
        m = np.eye(4)
        m[:3, :3] = (r1 * r2).as_matrix()
        compare("CPROD", k, m)
        tt = g.uniform()
        m = np.eye(4)
        m[:3, :3] = Slerp([0, 1], Rotation.concatenate([r1, r2]))([tt]).as_matrix()[0]
        compare("SLERP", k, m)
        eye_ = np.array([g.between(-1, 1) for _ in range(3)]) * 10.0
        center = np.array([g.between(-1, 1) for _ in range(3)])
        f = (center - eye_) / np.linalg.norm(center - eye_)
        s = np.cross(f, [0, 1, 0]); s /= np.linalg.norm(s)
        u = np.cross(s, f)
        rot = np.eye(4); rot[0, :3], rot[1, :3], rot[2, :3] = s, u, -f
        after = np.eye(4); after[:3, 3] = -eye_
        compare("MIRAR", k, rot @ after)
    for k in range(10):
        y, x, u = g.between(-5, 5), g.between(-5, 5), g.between(-1, 1)
        compare("TRIG", k, [math.atan2(y, x), math.asin(u), math.acos(u)])
    h = Xorshift32(42)
    distinct = [k for k in range(1000) if int(scar[("RANDOM", k)][0]) != h.next_()]
    if distinct:
        bad_list.append(f"  xorshift32: {len(distinct)} de 1000 números distintos (el primero, el {distinct[0]})")

    if bad_list:
        print("\n".join(bad_list))
        print("test_math_numpy: FALLA")
        return 1
    print(f"OK: mate igual a numpy/scipy en {n} comparaciones (diferencia relativa máxima {worst:.1e}) "
          f"y xorshift32 idéntico en 1000 números")
    return 0


if __name__ == "__main__":
    sys.exit(main())
