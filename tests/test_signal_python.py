"""lib/signal contra numpy.fft y scipy.signal.

    python3 tests/test_signal_python.py

Python inventa señales y filtros al azar y los escribe en cases.json.
tests/signal_python.scar calcula con lib/signal y Python lo repite con numpy y scipy:

  - FFT, FFT real, inversas, magnitud, fase y frecuencias (numpy.fft), con tamaños
    potencia de dos y también primos y compuestos (algoritmo de Bluestein);
  - convolución directa y por FFT, y correlación cruzada (numpy.convolve/correlate);
  - ventanas hann, hamming, blackman, bartlett, boxcar y kaiser, simétricas y
    periódicas (scipy.signal.get_window);
  - filtros FIR por ventanas (scipy.signal.firwin) de los cuatro tipos;
  - filtros Butterworth pasabajo, pasaalto, pasabanda y rechazabanda (scipy.signal.butter):
    los coeficientes b y a, y con los coeficientes de la propia lib: lfilter, lfilter_zi,
    filtfilt y la respuesta en frecuencia (freqz);
  - el periodograma (scipy.signal.periodogram) con varias ventanas;
  - el remuestreo por Fourier (scipy.signal.resample) y el polifásico
    (scipy.signal.resample_poly).

Además se comprueba que el propio comparador detecta una diferencia chica (así un
resultado equivocado no pasa de largo por una tolerancia floja).
"""

import json
import math
import os
import random
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def random_cases(rng):
    def signal_(n, scale=1.0):
        return [rng.gauss(0, 1) * scale for _ in range(n)]

    c = {"fft": [], "conv": [], "windows": [], "fir": [], "butter": [], "spectrum": [], "resampling": [], "poly": []}
    for n in [1, 2, 3, 4, 5, 6, 7, 8, 9, 12, 15, 16, 17, 31, 32, 64, 97, 100, 127, 128, 210, 256, 257, 500, 1000]:
        c["fft"].append(dict(x=signal_(n)))
    c["fft"].append(dict(x=[rng.uniform(-1e6, 1e6) for _ in range(50)]))
    c["fft"].append(dict(x=[0.0] * 9))
    c["fft"].append(dict(x=[1.0] + [0.0] * 15))
    for _ in range(25):
        c["conv"].append(dict(a=signal_(rng.randint(1, 60)), b=signal_(rng.randint(1, 40))))
    for name_ in ["hann", "hamming", "blackman", "bartlett", "boxcar"]:
        for n in [1, 2, 3, 8, 9, 50, 51]:
            for sim in (True, False):
                c["windows"].append({"name": name_, "n": n, "sim": str(sim).lower(), "beta": rng.uniform(0.5, 12)})
    for _ in range(20):
        fs = rng.choice([1.0, 2.0, 8000.0, 44100.0])
        type_ = rng.choice(["lowpass", "highpass", "bandpass", "bandstop"])
        n = rng.randrange(5, 120, 2)  # impar
        if type_ in ("lowpass", "bandpass") and rng.random() < 0.4:
            n += 1
        if type_ in ("lowpass", "highpass"):
            cuts = [rng.uniform(0.05, 0.9) * fs / 2]
        else:
            a, b = sorted(rng.uniform(0.05, 0.9) for _ in range(2))
            if b - a < 0.05:
                b = min(0.95, a + 0.05)
            cuts = [a * fs / 2, b * fs / 2]
        c["fir"].append({"kind": type_, "numtaps": n, "fs": fs, "cutoffs": cuts})
    for _ in range(40):
        fs = rng.choice([1.0, 2.0, 100.0, 8000.0])
        type_ = rng.choice(["lowpass", "highpass", "bandpass", "bandstop"])
        if type_ in ("lowpass", "highpass"):
            order = rng.randint(1, 6)
            cuts = [rng.uniform(0.05, 0.85) * fs / 2]
        else:
            order = rng.randint(1, 3)
            a, b = sorted(rng.uniform(0.1, 0.85) for _ in range(2))
            if b - a < 0.1:
                b = min(0.95, a + 0.1)
            cuts = [a * fs / 2, b * fs / 2]
        n = rng.randint(80, 300)
        c["butter"].append({"kind": type_, "order": order, "fs": fs, "cutoffs": cuts, "x": signal_(n),
                                "hz": [rng.uniform(0, fs / 2) for _ in range(6)] + [0.0, fs / 2]})
    for _ in range(25):
        c["spectrum"].append({"x": signal_(rng.randint(8, 300)), "fs": rng.choice([1.0, 100.0, 1000.0]),
                                  "window": rng.choice(["boxcar", "hann", "hamming", "blackman", "bartlett"])})
    for _ in range(30):
        n = rng.randint(2, 200)
        c["resampling"].append(dict(x=signal_(n), num=rng.randint(1, 300)))
    for _ in range(25):
        c["poly"].append(dict(x=signal_(rng.randint(1, 150)), up=rng.randint(1, 6), down=rng.randint(1, 6)))
    return c


def read_(stdout):
    r = {}
    for line_ in stdout.splitlines():
        p = line_.split()
        if len(p) >= 2 and p[0].isupper() and p[1].isdigit():
            r[(p[0], int(p[1]))] = [float(v) for v in p[2:]]
    return r


class Comparer:
    def __init__(self):
        self.errors_ = []
        self.comparisons = 0

    def vec(self, tag_, k, got, esp, tol):
        """|got - esp| <= tol en cada punto (tol absoluta ya escalada)."""
        self.comparisons += 1
        if got is None:
            self.errors_.append(f"{tag_} {k}: no salió")
            return
        if len(got) != len(esp):
            self.errors_.append(f"{tag_} {k}: {len(got)} valores y se esperaban {len(esp)}")
            return
        worst = 0.0
        for a, b in zip(got, esp):
            if math.isnan(a) or math.isnan(b):
                if not (math.isnan(a) and math.isnan(b)):
                    worst = float("inf")
                continue
            worst = max(worst, abs(a - b))
        if worst > tol:
            self.errors_.append(f"{tag_} {k}: diferencia máxima {worst:.3g} (tolerancia {tol:.3g})")


def main():
    try:
        import numpy as np
        import scipy.signal as sg
    except ImportError:
        print("OK: test_signal_python se omite (sin numpy y scipy en esta máquina)")
        return 0
    rng = random.Random(19)
    cases = random_cases(rng)
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.json"), "w", encoding="utf-8") as f:
            json.dump(cases, f)
        binary = os.path.join(tmp, "c")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/signal_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_signal_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=900)
        if r.returncode != 0 or "ERROR" in r.stdout:
            print(r.stdout[-2000:] + r.stderr)
            print("test_signal_python: FALLA, el programa terminó con", r.returncode)
            return 1
    got = read_(r.stdout)
    cmp = Comparer()
    V = cmp.vec

    for k, c in enumerate(cases["fft"]):
        x = np.array(c["x"])
        n = len(x)
        esc = max(1.0, float(np.sum(np.abs(x)))) * 1e-12 * max(1.0, math.log2(n + 1))
        F = np.fft.fft(x)
        V("FFTRE", k, got.get(("FFTRE", k)), F.real, esc)
        V("FFTIM", k, got.get(("FFTIM", k)), F.imag, esc)
        R = np.fft.rfft(x)
        V("RFFTRE", k, got.get(("RFFTRE", k)), R.real, esc)
        V("RFFTIM", k, got.get(("RFFTIM", k)), R.imag, esc)
        tx = 1e-12 * max(1.0, float(np.max(np.abs(x)))) * math.log2(n + 1)
        V("IFFT", k, got.get(("IFFT", k)), x, tx)
        V("IRFFT", k, got.get(("IRFFT", k)), x, tx)
        V("MAG", k, got.get(("MAG", k)), np.abs(F), esc)
        mag = got.get(("MAG", k)) or []
        phase = got.get(("PHASE", k))
        if phase is not None and len(phase) == n:
            # la fase solo importa donde hay magnitud (con ruido de 1e-15 es cualquiera)
            large = np.abs(F) > 1e-9 * max(1.0, float(np.max(np.abs(F))))
            d = np.angle(F)
            diff_ = np.abs(np.array(phase) - d)
            diff_ = np.minimum(diff_, 2 * math.pi - diff_)
            if np.any(diff_[large] > 1e-9):
                cmp.errors_.append(f"PHASE {k}: diferencia {float(np.max(diff_[large])):.3g}")
        else:
            cmp.errors_.append(f"PHASE {k}: tamaño equivocado")
        V("FREQ", k, got.get(("FREQ", k)), np.fft.fftfreq(n, 0.25), 1e-12)
        V("FREQR", k, got.get(("FREQR", k)), np.fft.rfftfreq(n, 0.25), 1e-12)

    for k, c in enumerate(cases["conv"]):
        a, b = np.array(c["a"]), np.array(c["b"])
        esc = 1e-12 * max(1.0, float(np.sum(np.abs(a)) * np.max(np.abs(b))))
        V("CONV", k, got.get(("CONV", k)), np.convolve(a, b), esc)
        V("CONVFFT", k, got.get(("CONVFFT", k)), np.convolve(a, b), esc * 10)
        V("CORR", k, got.get(("CORR", k)), np.correlate(a, b, "full"), esc)

    for k, c in enumerate(cases["windows"]):
        sim = c["sim"] == "true"
        V("WIN", k, got.get(("WIN", k)), sg.get_window(c["name"], c["n"], fftbins=not sim), 1e-13)
        V("KAISER", k, got.get(("KAISER", k)), sg.get_window(("kaiser", c["beta"]), c["n"], fftbins=not sim), 1e-12)

    types_ = {"lowpass": "lowpass", "highpass": "highpass", "bandpass": "bandpass", "bandstop": "bandstop"}
    for k, c in enumerate(cases["fir"]):
        cuts = c["cutoffs"] if len(c["cutoffs"]) > 1 else c["cutoffs"][0]
        pass_zero = {"lowpass": True, "highpass": False, "bandpass": False, "bandstop": True}[c["kind"]]
        esp = sg.firwin(c["numtaps"], cuts, pass_zero=pass_zero, window="hamming", fs=c["fs"])
        V("FIR", k, got.get(("FIR", k)), esp, 1e-12)

    for k, c in enumerate(cases["butter"]):
        wn = c["cutoffs"] if len(c["cutoffs"]) > 1 else c["cutoffs"][0]
        b, a = sg.butter(c["order"], wn, btype=types_[c["kind"]], fs=c["fs"])
        gb, ga = got.get(("B", k)), got.get(("A", k))
        V("B", k, gb, b, 1e-9 * max(1.0, float(np.max(np.abs(b)))))
        V("A", k, ga, a, 1e-9 * max(1.0, float(np.max(np.abs(a)))))
        if gb is None or ga is None or len(gb) != len(b) or len(ga) != len(a):
            continue
        # con los coeficientes de la lib, el resto se compara en seco
        gb, ga = np.array(gb), np.array(ga)
        x = np.array(c["x"])
        esc = 1e-11 * max(1.0, float(np.max(np.abs(x))))
        V("LFILTER", k, got.get(("LFILTER", k)), sg.lfilter(gb, ga, x), esc)
        V("ZI", k, got.get(("ZI", k)), sg.lfilter_zi(gb, ga), 1e-9)
        V("FILTFILT", k, got.get(("FILTFILT", k)), sg.filtfilt(gb, ga, x), esc * 10)
        _, h = sg.freqz(gb, ga, worN=c["hz"], fs=c["fs"])
        V("GAIN", k, got.get(("GAIN", k)), np.abs(h), 1e-9)
        # y que sean de verdad un filtro del tipo pedido: ganancia ≈ 1 en la banda que pasa
        g = got.get(("GAIN", k))
        if g is not None and c["kind"] == "lowpass" and len(g) == 8:
            if abs(g[6] - 1.0) > 1e-9:
                cmp.errors_.append(f"butter {k}: ganancia en 0 Hz es {g[6]!r}")
        if g is not None and c["kind"] == "highpass" and len(g) == 8:
            if abs(g[7] - 1.0) > 1e-6:
                cmp.errors_.append(f"butter {k}: ganancia en Nyquist es {g[7]!r}")

    for k, c in enumerate(cases["spectrum"]):
        x = np.array(c["x"])
        f, p = sg.periodogram(x, c["fs"], window=c["window"], detrend="constant", scaling="density")
        V("PERF", k, got.get(("PERF", k)), f, 1e-9 * c["fs"])
        V("PERP", k, got.get(("PERP", k)), p, 1e-11 * max(float(np.max(p)), 1e-300))

    for k, c in enumerate(cases["resampling"]):
        x = np.array(c["x"])
        esp = sg.resample(x, c["num"])
        V("RES", k, got.get(("RES", k)), esp, 1e-10 * max(1.0, float(np.max(np.abs(x)))))

    for k, c in enumerate(cases["poly"]):
        x = np.array(c["x"])
        esp = sg.resample_poly(x, c["up"], c["down"])
        V("POLY", k, got.get(("POLY", k)), esp, 1e-11 * max(1.0, float(np.max(np.abs(x)))))

    # el comparador tiene que notar un error chico
    test_case = Comparer()
    test_case.vec("MUT", 0, [1.0, 2.0, 3.0 + 1e-6], [1.0, 2.0, 3.0], 1e-9)
    test_case.vec("MUT", 1, [1.0, 2.0], [1.0, 2.0, 3.0], 1e-9)
    if len(test_case.errors_) != 2:
        print("test_signal_python: FALLA, el comparador no detecta diferencias chicas")
        return 1

    if cmp.errors_:
        print("\n".join(cmp.errors_[:15]))
        print(f"test_signal_python: FALLA ({len(cmp.errors_)} diferencias)")
        return 1
    n = sum(len(cases[k]) for k in cases)
    print(f"OK: lib/signal contra numpy y scipy: {n} casos, {cmp.comparisons} comparaciones")
    return 0


if __name__ == "__main__":
    sys.exit(main())
