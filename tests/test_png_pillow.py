"""lib/image (PNG, con el DEFLATE de lib/zlib) contra Pillow.

    python3 tests/test_png_pillow.py

1. Deja en una carpeta temporal PNG hechos con Pillow: RGB de varios
   tamaños con compress_level 0 (bloques guardados), 1, 6 y 9 y con
   optimize (Huffman dinámico y otros filtros), RGBA, gris, gris con alfa,
   paleta, paleta con transparencia (tRNS), RGB y gris con un color
   transparente; y los que tienen que dar Err: 1 bit, 16 bits, entrelazado
   (Adam7), un CRC roto, un archivo cortado, datos que no inflan y algo que
   no es PNG.
2. Compila tests/png_pillow.scar, que lee cada uno con image.load_png y
   escribe sus píxeles, y guarda dos escenas (una opaca, otra con alfa) con
   image.save_png.
3. Compara cada píxel leído con Image.open(...).convert("RGBA"), y abre con
   Pillow lo que guardó SCAR: la escena opaca tiene que salir RGB y la otra
   RGBA, con todos los píxeles iguales.

Sin Pillow se omite.
"""

import os
import random
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def argb(px):
    r, g, b, a = px
    return (a << 24) | (r << 16) | (g << 8) | b


def chunks(data_):
    pos, out = 8, []
    while pos < len(data_):
        length_ = struct.unpack(">I", data_[pos:pos + 4])[0]
        out.append([data_[pos + 4:pos + 8], bytearray(data_[pos + 8:pos + 8 + length_])])
        pos += 12 + length_
    return out


def build(cs):
    out = bytearray(b"\x89PNG\r\n\x1a\n")
    for type_, dat in cs:
        out += struct.pack(">I", len(dat)) + type_ + bytes(dat)
        out += struct.pack(">I", zlib.crc32(type_ + bytes(dat)))
    return bytes(out)


def main():
    try:
        from PIL import Image
    except ImportError:
        print("OK: test_png_pillow se omite (sin Pillow en esta máquina)")
        return 0

    rand = random.Random(2026)
    expected_ = {}
    bad_list = []
    n = 0
    with tempfile.TemporaryDirectory() as dir:
        names_ = []

        def save_(name_, im, **opc):
            path_ = os.path.join(dir, name_)
            im.save(path_, **opc)
            names_.append(name_)
            read_back = Image.open(path_).convert("RGBA")
            w, h = read_back.size
            expected_[name_] = (w, h, [argb(read_back.getpixel((x, y))) for y in range(h) for x in range(w)])

        def at_random(mode_, w, h, values_=256):
            im = Image.new(mode_, (w, h))
            channels = len(im.getbands())
            im.putdata([tuple(rand.randrange(values_) for _ in range(channels)) if channels > 1
                        else rand.randrange(values_) for _ in range(w * h)])
            return im

        def smooth(w, h):
            im = Image.new("RGB", (w, h))
            im.putdata([((x * 7) % 256, (y * 11) % 256, ((x + y) * 3) % 256) for y in range(h) for x in range(w)])
            return im

        save_("rgb_1x1.png", at_random("RGB", 1, 1))
        save_("rgb_5x3_n0.png", at_random("RGB", 5, 3), compress_level=0)
        save_("rgb_33x17_n1.png", at_random("RGB", 33, 17), compress_level=1)
        save_("rgb_33x17_n9.png", at_random("RGB", 33, 17), compress_level=9)
        save_("suave_64x40_n6.png", smooth(64, 40), compress_level=6)
        save_("suave_64x40_opt.png", smooth(64, 40), optimize=True)
        save_("rgba_20x9.png", at_random("RGBA", 20, 9))
        save_("gris_17x5.png", at_random("L", 17, 5))
        save_("gris_alfa_9x9.png", at_random("LA", 9, 9))
        p = at_random("P", 12, 7, values_=200)
        p.putpalette([rand.randrange(256) for _ in range(768)])
        save_("paleta_12x7.png", p)
        save_("paleta_trns_12x7.png", p, transparency=bytes(rand.randrange(256) for _ in range(200)))
        rgb_t = at_random("RGB", 8, 8, values_=3)
        save_("rgb_trns_8x8.png", rgb_t, transparency=(1, 2, 0))
        save_("gris_trns_8x8.png", at_random("L", 8, 8, values_=4), transparency=2)

        def bad(name_, content):
            with open(os.path.join(dir, name_), "wb") as f:
                f.write(content)
            names_.append(name_)
            expected_[name_] = "ERR"

        def with_pillow_bytes(im, **opc):
            path_ = os.path.join(dir, "_tmp.png")
            im.save(path_, **opc)
            with open(path_, "rb") as f:
                return f.read()

        bad("bits1_8x8.png", with_pillow_bytes(at_random("1", 8, 8, values_=2)))
        bad("bits16_4x4.png", with_pillow_bytes(at_random("I;16", 4, 4)))
        base = with_pillow_bytes(at_random("RGB", 6, 6))
        cs = chunks(base)
        cs[0][1][12] = 1                    # IHDR: entrelazado
        bad("entrelazado.png", build(cs))
        broken = bytearray(base)
        broken[-20] ^= 0xFF                   # un byte del IDAT, sin arreglar el CRC
        bad("crc_roto.png", bytes(broken))
        bad("truncated.png", base[:len(base) - 30])
        cs = chunks(base)
        cs[1][1] = bytearray(b"\x78\x9c\xff\xff\xff\xff")
        bad("no_infla.png", build([c for c in cs if c[0] != b"IDAT"][:1] + [cs[1]] + cs[2:]))
        bad("texto.png", b"esto no es un png, aunque se llame asi\n")

        with open(os.path.join(dir, "indice.txt"), "w") as f:
            f.write("\n".join(names_) + "\n")

        binary = os.path.join(dir, "png")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/png_pillow.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_png_pillow: FALLA, no compila")
            return 1
        r = subprocess.run([binary, dir], cwd=ROOT_DIR, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("test_png_pillow: FALLA, el programa terminó con", r.returncode)
            return 1

        seen_set = set()
        for line_ in r.stdout.splitlines():
            p = line_.split(" ")
            if p[0] == "READ":
                name_, w, h, buf = p[1], int(p[2]), int(p[3]), p[4]
                seen_set.add(name_)
                n += 1
                obtained = [int(buf[i:i + 8], 16) for i in range(0, len(buf), 8)]
                if expected_.get(name_) == "ERR":
                    bad_list.append(f"{name_}: tenía que dar Err y se leyó")
                elif (w, h, obtained) != expected_[name_]:
                    ew, eh, ep = expected_[name_]
                    distinct = [i for i, (a, b) in enumerate(zip(obtained, ep)) if a != b]
                    detail_ = (f"; el primero ({distinct[0] % w}, {distinct[0] // w}): SCAR {obtained[distinct[0]]:08x}, "
                               f"Pillow {ep[distinct[0]]:08x}") if distinct else ""
                    bad_list.append(f"{name_}: SCAR {w}x{h}, Pillow {ew}x{eh}, {len(distinct)} distintos{detail_}")
            elif p[0] == "ERR":
                seen_set.add(p[1])
                n += 1
                if expected_.get(p[1]) != "ERR":
                    bad_list.append(f"{p[1]}: dio Err ({' '.join(p[2:])}) y tenía que leerse")
            elif p[0] == "ERRG":
                bad_list.append("no se pudo guardar: " + line_)
            elif p[0] == "SCENE":
                name_, w, h, buf = p[1], int(p[2]), int(p[3]), p[4]
                px = [int(buf[i:i + 8], 16) for i in range(0, len(buf), 8)]
                n += 1
                mode_ = "RGB" if all((v >> 24) & 255 == 255 for v in px) else "RGBA"
                try:
                    im = Image.open(os.path.join(dir, name_))
                    im.load()
                except OSError as e:
                    bad_list.append(f"{name_}: Pillow no lo puede abrir: {e}")
                    continue
                if im.size != (w, h) or im.mode != mode_:
                    bad_list.append(f"{name_}: Pillow lo abre como {im.mode} {im.size}, se esperaba {mode_} {(w, h)}")
                    continue
                for i, v in enumerate(px):
                    want = ((v >> 16) & 255, (v >> 8) & 255, v & 255) + ((((v >> 24) & 255),) if mode_ == "RGBA" else ())
                    if im.getpixel((i % w, i // w)) != want:
                        bad_list.append(f"{name_}: píxel ({i % w}, {i // w}): Pillow {im.getpixel((i % w, i // w))}, "
                                     f"SCAR {want}")
                        break
        missing = set(names_) - seen_set
        if missing:
            bad_list.append(f"no se probaron: {sorted(missing)}")

    if bad_list:
        for m in bad_list[:15]:
            print("  ", m)
        print(f"test_png_pillow: FALLA, {len(bad_list)} diferencias")
        return 1
    print(f"OK: PNG igual a Pillow en {n} archivos (RGB, RGBA, gris, gris con alfa, paleta, tRNS; "
          f"compress_level 0/1/6/9 y optimize; 1 y 16 bits, Adam7, CRC roto, cortado, no-PNG dan Err; "
          f"lo que guarda SCAR, opaco y con alfa, lo abre Pillow igual)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
