"""lib/neuronalgames contra una referencia en Python.

    python3 tests/test_neuronalgames_python.py

tests/neuronalgames_python.scar arma 16 redes al azar (1 a 3 capas de 1 a 5 neuronas, las cuatro activaciones,
con y sin momento, con y sin mezclar los ejemplos), las calcula, las entrena, las copia, las muta, las cruza
y las guarda y relee. Acá se rehace todo aparte:
  - el generador xorshift32 de lib/math y los pesos iniciales de Glorot;
  - el cálculo hacia adelante con math.tanh y la sigmoide de libro (no las fórmulas de la librería);
  - el entrenamiento con matrices por capa y retropropagación escrita de nuevo, y además el gradiente de
    esta referencia se compara con derivadas numéricas (diferencias centradas) para saber que ella
    misma está bien;
  - el error, los aciertos, la mutación y el cruce con el mismo generador;
  - guardar y leer: el texto releído tiene que ser idéntico y la red releída calcular lo mismo bit a bit;
  - y que la red aprenda XOR, y que los textos mal formados den error.
Los pesos tienen que coincidir con diferencia relativa de a lo sumo 1e-8 (tanh y exp de distintas
bibliotecas pueden variar en el último bit). Autocomprobación: si se estropea una línea, se nota.
"""

import math
import os
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOL = 1e-8


def s32(x):
    x &= 0xFFFFFFFF
    return x - (1 << 32) if x >= (1 << 31) else x


class Rng:
    def __init__(self, seed_):
        self.x = -1831433054 if seed_ == 0 else seed_

    def sig(self):
        x = self.x
        x = s32(x ^ (x << 13))
        x = s32(x ^ ((x >> 17) & 32767))
        x = s32(x ^ (x << 5))
        self.x = x
        return x

    def uniform(self):
        u = float(self.sig())
        if u < 0:
            u += 4294967296.0
        return u / 4294967296.0

    def between(self, lo, hi):
        return lo + (hi - lo) * self.uniform()

    def int_(self, lo, hi):
        k = math.floor(self.uniform() * float(hi - lo + 1))
        return lo + min(k, hi - lo)


def act(f, z):
    if f == 1:
        return max(z, 0.0)
    if f == 2:
        return 1.0 / (1.0 + math.exp(-z)) if z >= 0 else math.exp(z) / (1.0 + math.exp(z))
    if f == 3:
        return math.tanh(z)
    return z


def dact(f, z, a):
    if f == 1:
        return 1.0 if z > 0 else 0.0
    if f == 2:
        return a * (1 - a)
    if f == 3:
        return 1 - a * a
    return 1.0


class Red:
    def __init__(self, n_in, layers, seed_):
        """capas: [(n, f), ...]. W[l][j][i], b[l][j]."""
        self.n_in, self.layers = n_in, layers
        self.rand = Rng(seed_)
        self.W, self.b = [], []
        ant = n_in
        for n, f in layers:
            lim = math.sqrt(6.0 / (ant + n))
            self.W.append([[self.rand.between(-lim, lim) for _ in range(ant)] for _ in range(n)])
            self.b.append([0.0] * n)
            ant = n
        self.vW = [[[0.0] * len(row) for row in W] for W in self.W]
        self.vb = [[0.0] * len(b) for b in self.b]

    def plain(self):
        return [w for W in self.W for row in W for w in row], [x for b in self.b for x in b]

    def forward(self, x):
        zs, as_ = [], [list(x)]
        for (n, f), W, b in zip(self.layers, self.W, self.b):
            z = [b[j] + sum(W[j][i] * as_[-1][i] for i in range(len(as_[-1]))) for j in range(n)]
            zs.append(z)
            as_.append([act(f, v) for v in z])
        return zs, as_

    def gradient(self, x, y):
        zs, as_ = self.forward(x)
        L = len(self.layers)
        deltas = [None] * L
        f = self.layers[-1][1]
        deltas[-1] = [(as_[-1][j] - y[j]) * dact(f, zs[-1][j], as_[-1][j]) for j in range(len(y))]
        for l in range(L - 2, -1, -1):
            f = self.layers[l][1]
            Wn = self.W[l + 1]
            deltas[l] = [sum(Wn[j][i] * deltas[l + 1][j] for j in range(len(Wn))) * dact(f, zs[l][i], as_[l + 1][i])
                         for i in range(self.layers[l][0])]
        gW = [[[deltas[l][j] * as_[l][i] for i in range(len(as_[l]))] for j in range(len(deltas[l]))]
              for l in range(L)]
        gb = [list(deltas[l]) for l in range(L)]
        return gW, gb

    def step(self, x, y, rate, mom):
        gW, gb = self.gradient(x, y)
        for l in range(len(self.layers)):
            for j in range(len(self.W[l])):
                for i in range(len(self.W[l][j])):
                    v = mom * self.vW[l][j][i] - rate * gW[l][j][i]
                    self.vW[l][j][i] = v
                    self.W[l][j][i] += v
                v = mom * self.vb[l][j] - rate * gb[l][j]
                self.vb[l][j] = v
                self.b[l][j] += v

    def loss(self, x, y):
        a = self.forward(x)[1][-1]
        return 0.5 * sum((a[j] - y[j]) ** 2 for j in range(len(y)))

    def error(self, ej):
        s = 0.0
        for x, y in ej:
            a = self.forward(x)[1][-1]
            s += sum((a[j] - y[j]) ** 2 for j in range(len(y)))
        return s / (len(ej) * len(ej[0][1]))

    def hits_count(self, ej):
        good = 0
        for x, y in ej:
            a = self.forward(x)[1][-1]
            if len(y) == 1:
                good += (a[0] >= 0.5) == (y[0] >= 0.5)
            else:
                ka = max(range(len(a)), key=lambda j: (a[j], -j))
                ky = max(range(len(y)), key=lambda j: (y[j], -j))
                good += ka == ky
        return good / len(ej)


def numeric_check(network, x, y):
    """El gradiente de la referencia contra diferencias centradas (para saber que la referencia está bien)."""
    gW, gb = network.gradient(x, y)
    eps = 1e-6
    worst = 0.0
    for l in range(len(network.W)):
        for j in range(len(network.W[l])):
            for i in range(len(network.W[l][j])):
                w0 = network.W[l][j][i]
                network.W[l][j][i] = w0 + eps
                plus_ = network.loss(x, y)
                network.W[l][j][i] = w0 - eps
                minus_ = network.loss(x, y)
                network.W[l][j][i] = w0
                num = (plus_ - minus_) / (2 * eps)
                worst = max(worst, abs(num - gW[l][j][i]) / max(1e-6, abs(num) + abs(gW[l][j][i])))
    return worst


def near_list(a, b):
    return len(a) == len(b) and all(abs(x - y) <= TOL * max(1.0, abs(x), abs(y)) for x, y in zip(a, b))


def weights_of(text_):
    a, b = text_.split("|")
    return [float(v) for v in a.split()], [float(v) for v in b.split()]


def check_value(lines_):
    errors_ = []
    count_ = {"networks": 0, "checks": 0, "worst_numeric": 0.0}
    network = None
    ej = []
    i = 0
    while i < len(lines_):
        ln = lines_[i]
        p = ln.split()
        i += 1
        if not p:
            continue
        cab = p[0]
        if cab == "RED":
            case, seed_, mom, mix_ = int(p[1]), int(p[2]), float(p[3]), p[4] == "true"
            shape = ln.split("|")[1].split()
            n_in = int(shape[0])
            layers = [tuple(int(v) for v in c.split(":")) for c in shape[1:]]
            network = Red(n_in, layers, seed_)
            ej = []
            count_["networks"] += 1
        elif cab == "START":
            w, b = weights_of(ln[len("START"):])
            if not near_list(w, network.plain()[0]) or not near_list(b, network.plain()[1]):
                errors_.append("red %d: pesos iniciales distintos" % case)
        elif cab == "CALC":
            parts = ln[len("CALC"):].split("|")
            x = [float(v) for v in parts[0].split()]
            out_ = [float(v) for v in parts[1].split()]
            esp = network.forward(x)[1][-1]
            if not near_list(out_, esp):
                errors_.append("red %d: calcular %s da %s y no %s" % (case, x, out_, esp))
            km = max(range(len(esp)), key=lambda j: (esp[j], -j))
            if int(parts[2]) != km and abs(esp[km] - esp[int(parts[2])]) > 1e-12:
                errors_.append("red %d: mayor_salida %s y no %d" % (case, parts[2].strip(), km))
        elif cab == "EXAMPLE":
            a, b = ln[len("EXAMPLE"):].split("|")
            ej.append(([float(v) for v in a.split()], [float(v) for v in b.split()]))
        elif cab == "ENTRENO":
            rounds, rate, e0, e, acc = int(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])
            if not near_list([e0], [network.error(ej)]):
                errors_.append("red %d: error antes de entrenar %r y no %r" % (case, e0, network.error(ej)))
            count_["worst_numeric"] = max(count_["worst_numeric"], numeric_check(network, *ej[0]))
            count_["checks"] += 1
            order = list(range(len(ej)))
            for _ in range(rounds):
                if mix_:
                    for k in range(len(order) - 1, 0, -1):
                        j = network.rand.int_(0, k)
                        order[k], order[j] = order[j], order[k]
                for k in order:
                    network.step(ej[k][0], ej[k][1], rate, mom)
            if not near_list([e], [network.error(ej)]):
                errors_.append("red %d: error después de entrenar %r y no %r" % (case, e, network.error(ej)))
            if abs(acc - network.hits_count(ej)) > 1e-12:
                errors_.append("red %d: aciertos %r y no %r" % (case, acc, network.hits_count(ej)))
        elif cab == "FINAL":
            w, b = weights_of(ln[len("FINAL"):])
            if not near_list(w, network.plain()[0]) or not near_list(b, network.plain()[1]):
                errors_.append("red %d: pesos después de entrenar distintos" % case)
        elif cab == "TWIN":
            if p[1] != "true":
                errors_.append("red %d: dos copias entrenadas igual quedaron distintas" % case)
        elif cab == "CONTINUES":
            # la copia, una vuelta más de entrenamiento (sin mezclar: la copia usa la semilla 1), tiene que
            # seguir con el momento de la original
            copy_ = Red(network.n_in, network.layers, 1)
            copy_.W = [[list(f) for f in W] for W in network.W]
            copy_.b = [list(b) for b in network.b]
            copy_.vW = [[list(f) for f in W] for W in network.vW]
            copy_.vb = [list(b) for b in network.vb]
            copy_.rand = Rng(1)
            order = list(range(len(ej)))
            if mix_:
                for k in range(len(order) - 1, 0, -1):
                    j = copy_.rand.int_(0, k)
                    order[k], order[j] = order[j], order[k]
            for k in order:
                copy_.step(ej[k][0], ej[k][1], rate, mom)
            w, b = weights_of(ln[len("CONTINUES"):])
            if not near_list(w, copy_.plain()[0]) or not near_list(b, copy_.plain()[1]):
                errors_.append("red %d: la copia no siguió entrenando como la original" % case)
        elif cab == "HUGE":
            if p[1:] != ["true", "true", "true"]:
                errors_.append("pesos enormes o diminutos no vuelven exactos: " + ln)
        elif cab == "COPY":
            if p[1] != "true":
                errors_.append("red %d: la copia no es igual" % case)
        elif cab == "MUTADA":
            prob, fz = float(p[1]), float(p[2])
            w, b = network.plain()
            az = Rng(seed_ + 1)
            for list_ in (w, b):
                for k in range(len(list_)):
                    if az.uniform() < prob:
                        list_[k] += az.between(-fz, fz)
            mw, mb = weights_of(ln.split("|", 1)[1])
            if not near_list(mw, w) or not near_list(mb, b):
                errors_.append("red %d: mutación distinta" % case)
            mutated = (w, b)
        elif cab == "ORIGINAL_INTACT":
            w, b = weights_of(ln[len("ORIGINAL_INTACT"):])
            if not near_list(w, network.plain()[0]) or not near_list(b, network.plain()[1]):
                errors_.append("red %d: mutar la copia cambió la original" % case)
        elif cab == "CHILD":
            w, b = network.plain()
            az = Rng(seed_ + 2)
            for list_, another in ((w, mutated[0]), (b, mutated[1])):
                for k in range(len(list_)):
                    if az.uniform() < 0.5:
                        list_[k] = another[k]
            hw, hb = weights_of(ln[len("CHILD"):])
            if not near_list(hw, w) or not near_list(hb, b):
                errors_.append("red %d: cruce distinto" % case)
        elif cab in ("REREAD", "REREAD_COMPUTES_SAME"):
            if p[1] != "true":
                errors_.append("red %d: %s" % (case, ln))
        elif cab == "XOR":
            if float(p[1]) > 0.01 or float(p[2]) != 1.0:
                errors_.append("no aprendió XOR: " + ln)
        elif cab == "READ_BAD":
            esp = "OK" if p[1] == "ok" else "ERR"
            if p[2] != esp:
                errors_.append("leer el texto '%s' dio %s" % (p[1], p[2]))
    if count_["worst_numeric"] > 1e-5:
        errors_.append("la referencia no pasa el chequeo numérico del gradiente (%.2e)" % count_["worst_numeric"])
    return errors_, count_


def main():
    with tempfile.TemporaryDirectory() as tmp:
        binary = os.path.join(tmp, "nn")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/neuronalgames_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print("test_neuronalgames_python: FALLA al compilar\n" + b.stdout[-800:] + b.stderr[-800:])
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        print("test_neuronalgames_python: FALLA, el programa terminó con", r.returncode, r.stderr[-300:])
        return 1
    lines_ = r.stdout.strip().splitlines()
    errors_, count_ = check_value(lines_)
    if errors_:
        print("test_neuronalgames_python: FALLA\n  " + "\n  ".join(errors_[:12]))
        return 1
    if count_["networks"] != 16:
        print("test_neuronalgames_python: FALLA, se esperaban 16 redes y hay", count_["networks"])
        return 1
    for pref in ("START", "CALC", "FINAL", "MUTADA", "CHILD", "ENTRENO"):
        bad_one = list(lines_)
        for k, l in enumerate(bad_one):
            if l.startswith(pref + " "):
                q = l.split()
                if pref == "CALC":
                    j = len(q) - 1 - q[::-1].index("|")
                    q[j - 1] = repr(float(q[j - 1]) * 1.001)
                    bad_one[k] = " ".join(q)
                    break
                for idx in range(len(q) - 1, 0, -1):
                    try:
                        v = float(q[idx])
                    except ValueError:
                        continue
                    if v != 0.0 and pref != "ENTRENO":
                        q[idx] = repr(v * 1.001)
                        break
                    if pref == "ENTRENO" and idx == 4:
                        q[idx] = repr(v * 1.001 + 1e-3)
                        break
                bad_one[k] = " ".join(q)
                break
        if not check_value(bad_one)[0]:
            print("test_neuronalgames_python: FALLA, la autocomprobación no notó un cambio en", pref)
            return 1
    print("test_neuronalgames_python: OK (16 redes: inicio, cálculo, entrenamiento, mutación, cruce y guardado; "
          "gradiente de la referencia contra derivadas numéricas: %.1e; XOR aprendido)" % count_["worst_numeric"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
