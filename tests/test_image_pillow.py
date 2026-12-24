"""lib/image (BMP) contra Pillow.

    python3 tests/test_image_pillow.py

1. Deja en una carpeta temporal BMP de 24 y 32 bits hechos con Pillow (con
   anchos que obligan a rellenar las filas) y otros armados a mano: uno de
   arriba hacia abajo (alto negativo), uno de 32 bits con máscaras en otro
   orden y alfa (BITMAPV4), uno BITMAPV5 con alfa, y los que tienen que dar
   Err: 16 bits, paleta, RLE, un archivo cortado y uno que no es BMP.
2. Compila tests/image_pillow.scar, que lee cada uno con image.load_bmp y
   escribe sus píxeles, y que dibuja una escena con lienzo (con alfa) y la
   guarda con guardar_bmp y guardar_bmp32.
3. Compara cada píxel leído con lo que Pillow (o el armado a mano) dice que
   hay, y abre con Pillow los dos BMP que guardó SCAR: el de 24 bits tiene que
   dar los colores de la escena y el de 32, también el alfa.

Sin Pillow se omite.
"""

import os
import random
import struct
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def argb(r, g, b, a=255):
    return (a << 24) | (r << 16) | (g << 8) | b


def bmp_by_hand(w, h, pixels, bpp, comp, masks=None, dib=40, from_top=False):
    """pixeles: lista de filas (de arriba hacia abajo) de (r, g, b, a)."""
    rows_ = []
    for row in pixels:
        data_ = bytearray()
        for r, g, b, a in row:
            if bpp == 24:
                data_ += bytes((b, g, r))
            else:
                p = 0
                for value_, m in zip((r, g, b, a), masks):
                    if m:
                        corr = (m & -m).bit_length() - 1
                        p |= (value_ << corr) & m
                data_ += struct.pack("<I", p)
        data_ += b"\0" * ((4 - len(data_) % 4) % 4)
        rows_.append(bytes(data_))
    if not from_top:
        rows_.reverse()
    data_ = b"".join(rows_)
    cab = struct.pack("<IiiHHIIiiII", dib, w, -h if from_top else h, 1, bpp, comp, len(data_), 2835, 2835, 0, 0)
    if dib > 40:
        extra = struct.pack("<IIII", *masks) + struct.pack("<I", 0x73524742) + b"\0" * 48
        if dib == 124:
            extra += struct.pack("<IIII", 4, 0, 0, 0)  # intent, perfil, tamaño, reservado
        cab += extra[:dib - 40]
    start_ = 14 + len(cab)
    return b"BM" + struct.pack("<IHHI", start_ + len(data_), 0, 0, start_) + cab + data_


def main():
    try:
        from PIL import Image
    except ImportError:
        print("OK: test_image_pillow se omite (sin Pillow en esta máquina)")
        return 0

    rand = random.Random(20261026)
    expected_ = {}       # nombre -> (w, h, [argb...]) o "ERR"
    bad_list = []
    n = 0

    with tempfile.TemporaryDirectory() as dir:
        def with_pillow(name_, mode_, w, h):
            im = Image.new(mode_, (w, h))
            px = [tuple(rand.randrange(256) for _ in mode_) for _ in range(w * h)]
            im.putdata(px)
            im.save(os.path.join(dir, name_))
            read_back = Image.open(os.path.join(dir, name_)).convert("RGBA")
            expected_[name_] = (w, h, [argb(*read_back.getpixel((x, y))) for y in range(h) for x in range(w)])

        with_pillow("rgb_1x1.bmp", "RGB", 1, 1)
        with_pillow("rgb_3x2.bmp", "RGB", 3, 2)
        with_pillow("rgb_5x7.bmp", "RGB", 5, 7)
        with_pillow("rgb_17x9.bmp", "RGB", 17, 9)
        with_pillow("rgba_6x4.bmp", "RGBA", 6, 4)   # Pillow lo guarda en 32 bits BI_RGB: se lee opaco

        def by_hand(name_, w, h, bpp, comp, masks=None, dib=40, from_top=False, alpha=True):
            px = [[(rand.randrange(256), rand.randrange(256), rand.randrange(256),
                    rand.randrange(256) if alpha else 255) for _ in range(w)] for _ in range(h)]
            with open(os.path.join(dir, name_), "wb") as f:
                f.write(bmp_by_hand(w, h, px, bpp, comp, masks, dib, from_top))
            expected_[name_] = (w, h, [argb(r, g, b, a) for row in px for (r, g, b, a) in row])

        by_hand("abajo_arriba_7x3.bmp", 7, 3, 24, 0, from_top=True, alpha=False)
        # máscaras en el orden RGBA (no el BGRA de siempre), con alfa
        by_hand("mascaras_alfa_5x5.bmp", 5, 5, 32, 3,
               masks=(0x000000FF, 0x0000FF00, 0x00FF0000, 0xFF000000), dib=108)
        by_hand("v5_alfa_3x3.bmp", 3, 3, 32, 3,
               masks=(0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000), dib=124)

        # los que tienen que dar Err
        with open(os.path.join(dir, "mascaras_565_4x4.bmp"), "wb") as f:
            cab = struct.pack("<IiiHHIIiiII", 40, 4, 4, 1, 16, 3, 32, 2835, 2835, 0, 0)
            cab += struct.pack("<III", 0xF800, 0x07E0, 0x001F)
            f.write(b"BM" + struct.pack("<IHHI", 14 + len(cab) + 32, 0, 0, 14 + len(cab)) + cab + b"\0" * 32)
        expected_["mascaras_565_4x4.bmp"] = "ERR"
        Image.new("P", (4, 4)).save(os.path.join(dir, "paleta_4x4.bmp"))
        expected_["paleta_4x4.bmp"] = "ERR"
        with open(os.path.join(dir, "rgb_17x9.bmp"), "rb") as f:
            int_ = f.read()
        with open(os.path.join(dir, "cortado.bmp"), "wb") as f:
            f.write(int_[:len(int_) - 40])
        expected_["cortado.bmp"] = "ERR"
        with open(os.path.join(dir, "texto.bmp"), "w") as f:
            f.write("hola, esto no es una imagen\n")
        expected_["texto.bmp"] = "ERR"
        with open(os.path.join(dir, "rle_4x4.bmp"), "wb") as f:
            cab = struct.pack("<IiiHHIIiiII", 40, 4, 4, 1, 24, 1, 0, 2835, 2835, 0, 0)
            f.write(b"BM" + struct.pack("<IHHI", 14 + len(cab), 0, 0, 14 + len(cab)) + cab)
        expected_["rle_4x4.bmp"] = "ERR"

        binary = os.path.join(dir, "img")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/image_pillow.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_image_pillow: FALLA, no compila")
            return 1
        r = subprocess.run([binary, dir], cwd=ROOT_DIR, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("test_image_pillow: FALLA, el programa terminó con", r.returncode)
            return 1

        seen_set = set()
        scene = None
        for line_ in r.stdout.splitlines():
            p = line_.split(" ")
            if p[0] == "LEE":
                name_, w, h, buf = p[1], int(p[2]), int(p[3]), p[4]
                seen_set.add(name_)
                obtained = [int(buf[i:i + 8], 16) for i in range(0, len(buf), 8)]
                n += 1
                if expected_.get(name_) == "ERR":
                    bad_list.append(f"{name_}: tenía que dar Err y se leyó")
                elif (w, h, obtained) != expected_[name_]:
                    ew, eh, ep = expected_[name_]
                    distinct = sum(1 for a, b in zip(obtained, ep) if a != b)
                    bad_list.append(f"{name_}: SCAR {w}x{h}, esperado {ew}x{eh}, {distinct} píxeles distintos")
            elif p[0] == "ERR" and p[1].startswith("scar"):
                bad_list.append("no se pudo guardar: " + line_)
            elif p[0] == "ERR":
                seen_set.add(p[1])
                n += 1
                if expected_.get(p[1]) != "ERR":
                    bad_list.append(f"{p[1]}: dio Err ({' '.join(p[2:])}) y tenía que leerse")
            elif p[0] == "ESCENA":
                w, h, buf = int(p[1]), int(p[2]), p[3]
                scene = (w, h, [int(buf[i:i + 8], 16) for i in range(0, len(buf), 8)])
        missing = set(expected_) - seen_set
        if missing:
            bad_list.append(f"no se probaron: {sorted(missing)}")
        if scene is None:
            bad_list.append("no se dibujó la escena")
        else:
            w, h, px = scene
            for name_, mode_ in (("scar24.bmp", "RGB"), ("scar32.bmp", "RGBA")):
                n += 1
                try:
                    im = Image.open(os.path.join(dir, name_))
                    if im.size != (w, h) or im.mode != mode_:
                        bad_list.append(f"{name_}: Pillow lo abre como {im.mode} {im.size}, "
                                     f"se esperaba {mode_} {(w, h)}")
                        continue
                    data_ = [im.getpixel((x, y)) for y in range(h) for x in range(w)]
                except OSError as e:
                    bad_list.append(f"{name_}: Pillow no lo puede abrir: {e}")
                    continue
                for i, p in enumerate(px):
                    a, rr, g, bb = (p >> 24) & 255, (p >> 16) & 255, (p >> 8) & 255, p & 255
                    want = (rr, g, bb) if mode_ == "RGB" else (rr, g, bb, a)
                    if data_[i] != want:
                        bad_list.append(f"{name_}: píxel ({i % w}, {i // w}): Pillow {data_[i]}, SCAR {want}")
                        break

    if bad_list:
        for m in bad_list[:15]:
            print("  ", m)
        print(f"test_image_pillow: FALLA, {len(bad_list)} diferencias")
        return 1
    print(f"OK: imagen igual a Pillow: {n} archivos (BMP de 24 y 32 bits de Pillow y armados a mano, "
          f"de arriba hacia abajo, con máscaras y alfa; 16 bits, paleta, RLE, cortado y no-BMP dan Err; "
          f"los de SCAR los abre Pillow igual)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
