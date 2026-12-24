"""lib/zlib contra el zlib de Python (que es el zlib de C).

    python3 tests/test_zlib_python.py

Los dos sentidos:
- lo que comprime lib/zlib (con LZ77 y Huffman fijo, y sin comprimir) lo
  descomprime zlib.decompress y da los datos originales;
- lo que comprime zlib, con los niveles 0, 1, 6 y 9 y las estrategias
  Z_FIXED, Z_HUFFMAN_ONLY, Z_RLE y Z_FILTERED (bloques guardados, de Huffman
  fijo y de Huffman dinámico), lo descomprime lib/zlib igual;
- crc32 y adler32 dan lo mismo que zlib.crc32 y zlib.adler32;
- un flujo dañado (sin el final, con el Adler-32 cambiado, con el encabezado
  roto, con diccionario, con un bloque de tipo 3) da Err, no basura.

Datos: vacío, un byte, 100 KB de ceros, 70 KB al azar (más de un bloque
guardado), texto que se repite, filas de una imagen, todos los bytes en ciclo.
"""

import os
import random
import subprocess
import sys
import tempfile
import zlib

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def signed_(n):
    return n - (1 << 32) if n >= 1 << 31 else n


def main():
    rand = random.Random(1950)
    text_ = ("En un lugar de la Mancha, de cuyo nombre no quiero acordarme, no ha mucho tiempo que "
             "vivía un hidalgo de los de lanza en astillero, adarga antigua, rocín flaco y galgo "
             "corredor. Año, ñandú, pingüino. ").encode("utf-8")
    data_ = {
        "vacio": b"",
        "uno": b"\x07",
        "ceros": bytes(100000),
        "azar": bytes(rand.randrange(256) for _ in range(70000)),
        "texto": text_ * 120,
        "filas": b"".join(bytes([0] + [(x * 3 + y) % 256 for x in range(300)]) for y in range(60)),
        "ciclo": bytes(range(256)) * 40,
        "poco_azar": bytes(rand.choice(b"abcab") for _ in range(20000)),
    }
    variants = {"n0": dict(level=0), "n1": dict(level=1), "n6": dict(level=6), "n9": dict(level=9),
                 "fijo": dict(level=6, strategy=zlib.Z_FIXED),
                 "huffman": dict(level=6, strategy=zlib.Z_HUFFMAN_ONLY),
                 "rle": dict(level=6, strategy=zlib.Z_RLE),
                 "filtrado": dict(level=9, strategy=zlib.Z_FILTERED)}

    bad_list = []
    n = 0
    with tempfile.TemporaryDirectory() as dir:
        names_ = []

        def write_(name_, content):
            with open(os.path.join(dir, name_), "wb") as f:
                f.write(content)
            names_.append(name_)

        for key_, d in data_.items():
            write_(f"orig_{key_}.bin", d)
            for var, options in variants.items():
                c = zlib.compressobj(**options)
                write_(f"z_{key_}_{var}.z", c.compress(d) + c.flush())
        base = zlib.compress(data_["texto"], 9)
        bad_ones = {
            "malo_sin_final.z": base[:-4],
            "malo_cortado.z": base[:len(base) // 2],
            "malo_adler.z": base[:-1] + bytes([base[-1] ^ 1]),
            "malo_encabezado.z": bytes([0x78, 0x9D]) + base[2:],
            "malo_no_deflate.z": bytes([0x79, 0x9C - 0x1F]) + base[2:],
            "malo_diccionario.z": bytes([0x78, 0xBB, 0, 0, 0, 1]) + base[2:],
            "malo_tipo3.z": bytes([0x78, 0x9C, 0x07, 0, 0, 0, 0, 1]),
            "malo_vacio.z": b"",
        }
        for name_, content in bad_ones.items():
            write_(name_, content)
        with open(os.path.join(dir, "indice.txt"), "w") as f:
            f.write("\n".join(names_) + "\n")

        binary = os.path.join(dir, "z")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/zlib_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_zlib_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary, dir], cwd=ROOT_DIR, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("test_zlib_python: FALLA, el programa terminó con", r.returncode)
            return 1

        seen_set = set()
        scar_size = zlib_size = 0
        for line_ in r.stdout.splitlines():
            p = line_.split(" ")
            if p[0] == "SUMAS":
                d = data_[p[1][5:-4]]
                n += 2
                if int(p[2]) != signed_(zlib.crc32(d)):
                    bad_list.append(f"crc32 de {p[1]}: SCAR {p[2]}, zlib {signed_(zlib.crc32(d))}")
                if int(p[3]) != signed_(zlib.adler32(d)):
                    bad_list.append(f"adler32 de {p[1]}: SCAR {p[3]}, zlib {signed_(zlib.adler32(d))}")
            elif p[0] == "COMPRIME":
                key_ = p[1][5:-4]
                seen_set.add(p[1])
                for pref in ("scar_", "scarg_"):
                    n += 1
                    try:
                        with open(os.path.join(dir, f"{pref}{key_}.z"), "rb") as f:
                            compressed = f.read()
                        if zlib.decompress(compressed) != data_[key_]:
                            bad_list.append(f"{pref}{key_}.z: zlib lo descomprime distinto")
                    except (OSError, zlib.error) as e:
                        bad_list.append(f"{pref}{key_}.z: zlib no lo puede descomprimir: {e}")
                scar_size += int(p[3])
                zlib_size += len(zlib.compress(data_[key_], 6))
            elif p[0] == "DESC":
                name_ = p[1]
                seen_set.add(name_)
                n += 1
                if name_.startswith("malo_"):
                    bad_list.append(f"{name_}: tenía que dar Err")
                    continue
                key_ = name_[2:].rsplit("_", 1)[0]
                with open(os.path.join(dir, f"des_{name_}.bin"), "rb") as f:
                    if f.read() != data_[key_]:
                        bad_list.append(f"{name_}: SCAR lo descomprime distinto")
            elif p[0] == "ERR":
                seen_set.add(p[1])
                n += 1
                if not p[1].startswith("malo_"):
                    bad_list.append("inesperado: " + line_)
        missing = set(names_) - seen_set
        if missing:
            bad_list.append(f"no se probaron: {sorted(missing)[:5]}")

    if bad_list:
        for m in bad_list[:15]:
            print("  ", m)
        print(f"test_zlib_python: FALLA, {len(bad_list)} diferencias en {n} comparaciones")
        return 1
    print(f"OK: zlib igual al de C en {n} comparaciones (lo de SCAR lo abre zlib, lo de zlib en 8 niveles y "
          f"estrategias lo abre SCAR, crc32/adler32, 8 flujos dañados dan Err); comprimido: "
          f"{scar_size} bytes contra {zlib_size} de zlib -6")
    return 0


if __name__ == "__main__":
    sys.exit(main())
