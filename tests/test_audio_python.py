"""lib/audio contra Python (el módulo wave y las fórmulas con math).

    python3 tests/test_audio_python.py

1. Compila y corre tests/audio_python.scar, que genera 30 sonidos al azar
   (seno, cuadrada, sierra, triángulo y ruido con el xorshift32 de mate, con y
   sin envolvente ADSR, solos, mezclados con un seno o en estéreo, con
   amplitudes que pasan de 1 para que se recorten, a 8, 11, 22 y 44 kHz) y
   los guarda como WAV. Acá cada uno se calcula de nuevo con math y se lee el
   WAV con wave: la cabecera (canales, 16 bits, tasa, cuadros) y cada muestra
   tienen que ser iguales.
2. Python deja WAV hechos con wave (mono y estéreo, varias tasas, uno con un
   chunk LIST de largo impar antes de los datos) y otros que tienen que dar
   Err (8 y 24 bits, cortado, sin fmt, no es WAV): SCAR lee los primeros con
   las mismas muestras.
"""

import math
import os
import random
import struct
import subprocess
import sys
import tempfile
import wave

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PI = 3.141592653589793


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


def clip(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def silence(rate, dur):
    return [0.0] * int(math.floor(dur * float(rate) + 0.5))


def phase(f, i, rate):
    x = f * float(i) / float(rate)
    return x - math.floor(x)


def wave_(type_, f, a, dur, rate):
    s = silence(rate, dur)
    for i in range(len(s)):
        if type_ == 0:
            s[i] = a * math.sin(2.0 * PI * f * float(i) / float(rate))
        elif type_ == 1:
            s[i] = a if phase(f, i, rate) < 0.5 else 0.0 - a
        elif type_ == 2:
            s[i] = a * (2.0 * phase(f, i, rate) - 1.0)
        else:
            s[i] = a * (1.0 - 4.0 * abs(phase(f, i, rate) - 0.5))
    return s


def noise(a, dur, rate, seed_):
    s = silence(rate, dur)
    g = Xorshift32(seed_)
    return [g.between(0.0 - a, a) for _ in s]


def ads(t, at, de, so):
    if t < at:
        return t / at
    if t < at + de:
        return 1.0 - (1.0 - so) * (t - at) / de
    return so


def hull(t, dur, at, de, so, li):
    release = dur - li
    if li > 0.0 and t >= release:
        return ads(max(release, 0.0), at, de, so) * max(0.0, (dur - t) / li)
    return ads(t, at, de, so)


def a_16(x):
    v = int(math.floor(clip(x, -1.0, 1.0) * 32767.0 + 0.5))
    return max(-32767, min(32767, v))


def expected_(type_, mode_, rate, f, a, dur, at, de, so, li, seed_):
    s = noise(a, dur, rate, seed_) if type_ == 4 else wave_(type_, f, a, dur, rate)
    if at > 0.001 and de > 0.001:
        d = float(len(s)) / float(rate)
        s = [v * hull(float(i) / float(rate), d, at, de, so, li) for i, v in enumerate(s)]
    if mode_ == 0:
        return 1, s
    if mode_ == 1:
        b = wave_(0, f * 1.5, 0.3, dur, rate)
        n = max(len(s), len(b))
        return 1, [clip((s[i] if i < len(s) else 0.0) + (b[i] if i < len(b) else 0.0), -1.0, 1.0)
                   for i in range(n)]
    b = wave_(2, f / 2.0, 0.4, dur * 0.5, rate)
    n = max(len(s), len(b))
    out = []
    for i in range(n):
        out += [s[i] if i < len(s) else 0.0, b[i] if i < len(b) else 0.0]
    return 2, out


def main():
    rand = random.Random(16)
    bad_list, n = [], 0
    with tempfile.TemporaryDirectory() as dir:
        names_, readable = [], {}

        def write_wave(name_, channels, rate, samples):
            with wave.open(os.path.join(dir, name_), "wb") as w:
                w.setnchannels(channels)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
            names_.append(name_)
            readable[name_] = (channels, rate, samples)

        for k, (channels, rate) in enumerate(((1, 8000), (2, 22050), (1, 44100), (2, 11025))):
            frames = rand.randrange(1, 300)
            write_wave(f"py_{k}.wav", channels, rate,
                          [rand.randrange(-32767, 32768) for _ in range(frames * channels)])
        # un chunk LIST de largo impar (con su byte de relleno) antes de los datos
        samples = [rand.randrange(-32767, 32768) for _ in range(50)]
        data_ = struct.pack("<50h", *samples)
        fmt = struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
        list_ = b"LIST" + struct.pack("<I", 5) + b"INFOx" + b"\0"
        body_ = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + list_ + b"data" + struct.pack("<I", 100) + data_
        with open(os.path.join(dir, "con_list.wav"), "wb") as f:
            f.write(b"RIFF" + struct.pack("<I", len(body_)) + body_)
        names_.append("con_list.wav")
        readable["con_list.wav"] = (1, 16000, samples)

        def bad(name_, content):
            with open(os.path.join(dir, name_), "wb") as f:
                f.write(content)
            names_.append(name_)

        for bits in (8, 24):
            path_ = os.path.join(dir, f"bits{bits}.wav")
            with wave.open(path_, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(bits // 8)
                w.setframerate(8000)
                w.writeframes(bytes(bits // 8 * 10))
            names_.append(f"bits{bits}.wav")
        with open(os.path.join(dir, "py_0.wav"), "rb") as f:
            int_ = f.read()
        bad("truncated.wav", int_[:len(int_) - 7])
        bad("sin_fmt.wav", b"RIFF" + struct.pack("<I", 12) + b"WAVE" + b"data" + struct.pack("<I", 0))
        bad("texto.wav", b"esto no es un wav\n")
        with open(os.path.join(dir, "indice.txt"), "w") as f:
            f.write("\n".join(names_) + "\n")

        binary = os.path.join(dir, "a")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/audio_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_audio_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary, dir], cwd=ROOT_DIR, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("test_audio_python: FALLA, el programa terminó con", r.returncode)
            return 1

        generated, seen_set, clipped = 0, set(), 0
        for line_ in r.stdout.splitlines():
            p = line_.split(" ")
            if p[0] == "GEN":
                k, type_, mode_, rate = (int(x) for x in p[1:5])
                f, a, dur, at, de, so, li = (float(x) for x in p[5:12])
                seed_ = int(p[12])
                channels, want = expected_(type_, mode_, rate, f, a, dur, at, de, so, li, seed_)
                want16 = [a_16(v) for v in want]
                clipped += sum(1 for v in want if abs(v) > 1.0)
                with wave.open(os.path.join(dir, f"scar_{k}.wav"), "rb") as w:
                    cab = (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())
                    read_val = list(struct.unpack(f"<{w.getnframes() * w.getnchannels()}h",
                                               w.readframes(w.getnframes())))
                n += 2
                generated += 1
                if cab != (channels, 2, rate, len(want) // channels):
                    bad_list.append(f"scar_{k}.wav: cabecera {cab}, se esperaba {(channels, 2, rate, len(want) // channels)}")
                elif read_val != want16:
                    dist = [i for i, (x, y) in enumerate(zip(read_val, want16)) if x != y]
                    bad_list.append(f"scar_{k}.wav (tipo {type_}, modo {mode_}): {len(dist)} muestras distintas; "
                                 f"la primera, {dist[0]}: SCAR {read_val[dist[0]]}, Python {want16[dist[0]]}")
            elif p[0] == "READ":
                name_, channels, rate, frames = p[1], int(p[2]), int(p[3]), int(p[4])
                samples = [int(x) for x in p[5].split(",")] if len(p) > 5 and p[5] else []
                seen_set.add(name_)
                n += 1
                if name_ not in readable:
                    bad_list.append(f"{name_}: tenía que dar Err y se leyó")
                elif (channels, rate, samples) != readable[name_]:
                    bad_list.append(f"{name_}: SCAR {channels} canales, {rate} Hz, {len(samples)} muestras: distinto")
            elif p[0] == "ERR":
                seen_set.add(p[1])
                n += 1
                if p[1] in readable or p[1] == "gen":
                    bad_list.append("inesperado: " + line_)
        missing = set(names_) - seen_set
        if missing:
            bad_list.append(f"no se probaron: {sorted(missing)}")
    if bad_list or generated < 30 or clipped == 0:
        for m in bad_list[:15]:
            print("  ", m)
        print(f"test_audio_python: FALLA, {len(bad_list)} diferencias ({generated} generados, {clipped} recortadas)")
        return 1
    print(f"OK: audio igual a Python en {n} comparaciones (30 WAV generados por SCAR, muestra por muestra, "
          f"{clipped} recortadas; WAV de wave leídos igual; 8 y 24 bits, cortado, sin fmt y no-WAV dan Err)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
