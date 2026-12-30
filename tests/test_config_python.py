"""lib/config contra configparser y tomllib de Python.

    python3 tests/test_config_python.py            (SCAR_TEST_SEED=n para otra)

Python inventa archivos INI y TOML (bien armados, estropeados a mano y unos cuantos casos
difíciles escritos a mano) y líneas "clave valor", y los escribe en cases.json.
tests/config_python.scar los lee con lib/config y escribe lo que sacó, y acá se compara:

  - INI: el mismo error o el mismo árbol que RawConfigParser().read_string (secciones, claves
    en minúsculas, valores en varias líneas, [DEFAULT]); ini_texto, ini_tiene, ini_entero,
    ini_booleano, ini_decimal e ini_secciones contra get, has_option, int(), BOOLEAN_STATES
    y float(); y escribir_ini igual, letra por letra, a RawConfigParser.write.
  - TOML: el mismo error, o el mismo árbol (con el mismo orden de claves, enteros, flotantes
    y textos) que tomllib.loads. Lo único que se deja pasar es lo que lib/config no acepta
    y dice (fechas y horas, enteros de más de 63 bits en hexadecimal, \\u0000). Lo que escribe
    escribir_toml lo lee tomllib con el mismo resultado y lo lee lib/config con el mismo árbol.
  - líneas: leer_lineas, escribir_lineas, ultima, todas y campo contra su definición escrita en
    Python (esta parte no es de ningún módulo: es el formato de sismografo_vivo.conf).

Si Python no tiene tomllib (antes de 3.11) se omite.
"""

import configparser
import io
import json
import math
import os
import random
import re
import string
import subprocess
import sys
import tempfile

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# Textos al azar
# ---------------------------------------------------------------------------

EXTRA = ["ñ", "Ñ", "é", "É", "á", "ü", "€", "😀", "中", "ß", "\u00a0", "\u2003"]
BARE = string.ascii_letters + string.digits + "-_"


def word(rng, extras=True, n=None):
    pool = string.ascii_letters + string.digits + "-_" + ("" if not extras else "ñÑéÉ€")
    return "".join(rng.choice(pool) for _ in range(n or rng.randint(1, 7)))


def garbage(rng, n=None, extra=""):
    """Texto de una línea con signos, espacios y letras raras (sin saltos de línea)."""
    pool = list(string.ascii_letters + string.digits + " .,:;=#[]{}()-_+*/!?@%&'\"") + EXTRA + list(extra)
    return "".join(rng.choice(pool) for _ in range(n if n is not None else rng.randint(0, 14)))


def cps(s):
    return "_" if s == "" else ",".join(str(ord(c)) for c in s)


def from_cps(s):
    return "" if s == "_" else "".join(chr(int(x)) for x in s.split(","))


# ---------------------------------------------------------------------------
# TOML: documentos al azar
# ---------------------------------------------------------------------------

CTRL = [chr(i) for i in range(32) if i not in (9, 10)] + [chr(127)]


def basic_esc(s, rng, multi=False):
    r = []
    for c in s:
        o = ord(c)
        if c == '"':
            r.append('\\"')
        elif c == "\\":
            r.append("\\\\")
        elif c == "\n" and multi:
            r.append("\n")
        elif c == "\n":
            r.append("\\n")
        elif c == "\t" and rng.random() < 0.3:
            r.append("\\t")
        elif c == "\r":
            r.append("\\r")
        elif o < 32 or o == 127:
            r.append("\\u%04X" % o if rng.random() < 0.5 else {8: "\\b", 12: "\\f"}.get(o, "\\u%04x" % o))
        elif o > 127 and rng.random() < 0.15:
            r.append("\\u%04X" % o if o < 65536 else "\\U%08X" % o)
        else:
            r.append(c)
    return "".join(r)


def value_text(rng, multi=False):
    pool = list(string.ascii_letters + string.digits + " .,:;=#[]{}()-_+*/!?@%&'\"\\\t") + EXTRA
    if multi:
        pool += ["\n", "\n", "\n"]
    n = rng.choice([0, 1, 3, 8, 20])
    return "".join(rng.choice(pool) for _ in range(n))


def toml_string(rng):
    k = rng.random()
    s = value_text(rng, multi=k > 0.6)
    if k < 0.35:
        s = s.replace("\n", "")
        return '"' + basic_esc(s, rng) + '"'
    if k < 0.55:
        s = "".join(c for c in s if c not in "'\n" and (ord(c) >= 32 or c == "\t") and ord(c) != 127)
        return "'" + s + "'"
    if k < 0.8:
        body_ = basic_esc(s, rng, multi=True)
        body_ = body_.replace('"""', '""\\"')
        if body_.endswith('"'):
            body_ = body_[:-1] + '\\"'
        pre = "\n" if rng.random() < 0.4 else ""
        if rng.random() < 0.3:
            body_ = body_.replace(" ", " \\\n   ", 1)
        return '"""' + pre + body_ + '"""'
    s = "".join(c for c in s if (ord(c) >= 32 or c in "\t\n") and ord(c) != 127)
    s = s.replace("'''", "''")
    if s.endswith("'"):
        s = s + " "
    pre = "\n" if rng.random() < 0.4 else ""
    return "'''" + pre + s + "'''"


def digits_(rng, n, script=True):
    r = str(rng.randint(1, 9))
    for _ in range(n - 1):
        if script and rng.random() < 0.15:
            r += "_"
        r += str(rng.randint(0, 9))
    return r


def toml_number(rng):
    k = rng.random()
    sg = rng.choice(["", "", "+", "-"])
    if k < 0.3:
        return sg + rng.choice(["0", digits_(rng, rng.randint(1, 9))])
    if k < 0.4:
        base = rng.choice(["0x", "0o", "0b"])
        ds = {"0x": "0123456789abcdefABCDEF", "0o": "01234567", "0b": "01"}[base]
        return base + "".join(rng.choice(ds) + ("_" if rng.random() < 0.1 else "") for _ in range(rng.randint(1, 8))).rstrip("_")
    if k < 0.75:
        ent = rng.choice(["0", digits_(rng, rng.randint(1, 6))])
        fr = "." + digits_(rng, rng.randint(1, 6)).lstrip("0").rjust(1, "0") if rng.random() < 0.8 else ""
        ex = rng.choice(["e", "E"]) + rng.choice(["", "+", "-"]) + digits_(rng, rng.randint(1, 3)) if (rng.random() < 0.4 or not fr) else ""
        return sg + ent + fr + ex
    return rng.choice(["inf", "+inf", "-inf", "nan", "+nan", "-nan"])


def toml_scalar(rng):
    k = rng.random()
    if k < 0.4:
        return toml_string(rng)
    if k < 0.85:
        return toml_number(rng)
    if k < 0.97:
        return rng.choice(["true", "false"])
    return rng.choice(["1979-05-27", "07:32:00", "1979-05-27T07:32:00Z", "1979-05-27 07:32:00.5-03:00"])


def esp(rng):
    return rng.choice(["", " ", "  ", "\t"])


def key_part(rng):
    k = rng.random()
    if k < 0.7:
        return word(rng, extras=False)
    s = "".join(rng.choice(string.ascii_letters + " .-_=[]#ñ€😀") for _ in range(rng.randint(0, 6)))
    if rng.random() < 0.5 or "'" in s:
        return '"' + basic_esc(s, rng) + '"'
    return "'" + s + "'"


def unique_name(rng, used):
    for _ in range(50):
        k = key_part(rng)
        # claves distintas por el significado, no por cómo se escriben
        try:
            sig = tomllib.loads(f"{k} = 1")
            name_ = next(iter(sig))
        except Exception:
            continue
        if name_ not in used:
            used.add(name_)
            return k
    return None


def toml_key(rng, parts):
    return (esp(rng) + "." + esp(rng)).join(parts) if len(parts) > 1 else parts[0]


def comment_(rng):
    if rng.random() < 0.2:
        return esp(rng) + "#" + garbage(rng, rng.randint(0, 10), extra="\t")
    return ""


def inline_toml(rng, prof):
    used = set()
    items = []
    for _ in range(rng.randint(0, 4)):
        k = unique_name(rng, used)
        if k is None:
            continue
        if rng.random() < 0.2:
            k2 = key_part(rng)
            k = k + esp(rng) + "." + esp(rng) + k2
        items.append(k + esp(rng) + "=" + esp(rng) + toml_value(rng, prof + 1))
    sep = esp(rng) + "," + esp(rng)
    return "{" + esp(rng) + sep.join(items) + esp(rng) + "}"


def toml_array(rng, prof):
    elems = [toml_value(rng, prof + 1) for _ in range(rng.randint(0, 4))]
    r = "["
    for i, e in enumerate(elems):
        r += rng.choice(["", " ", "\n  ", "\n# nota\n"]) + e
        if i < len(elems) - 1 or rng.random() < 0.3:
            r += esp(rng) + ","
    return r + rng.choice(["", " ", "\n"]) + "]"


def toml_value(rng, prof=0):
    k = rng.random()
    if prof < 3 and k < 0.12:
        return toml_array(rng, prof)
    if prof < 3 and k < 0.2:
        return inline_toml(rng, prof)
    return toml_scalar(rng)


def toml_table(rng, path_, output, prof):
    used = set()
    pending = []
    for _ in range(rng.randint(0, 5)):
        k = unique_name(rng, used)
        if k is None:
            continue
        t = rng.random()
        if prof < 3 and t < 0.12:
            pending.append(("table", k))
        elif prof < 3 and t < 0.2:
            pending.append(("list", k))
        elif t < 0.3:
            # clave con puntos
            parts = [k] + [key_part(rng) for _ in range(rng.randint(1, 2))]
            output.append(esp(rng) + toml_key(rng, parts) + esp(rng) + "=" + esp(rng) + toml_value(rng) + comment_(rng))
            # otra hermana con puntos, sin repetir el nombre completo
            if rng.random() < 0.5:
                sibling = key_part(rng)
                if sibling != parts[1]:
                    output.append(toml_key(rng, [k, sibling]) + " = " + toml_value(rng))
        else:
            output.append(esp(rng) + k + esp(rng) + "=" + esp(rng) + toml_value(rng) + comment_(rng))
        if rng.random() < 0.1:
            output.append("")
        if rng.random() < 0.1:
            output.append("# " + garbage(rng, 8))
    for type_, k in pending:
        sub = path_ + [k]
        if type_ == "table":
            output.append("[" + esp(rng) + toml_key(rng, sub) + esp(rng) + "]" + comment_(rng))
            toml_table(rng, sub, output, prof + 1)
        else:
            for _ in range(rng.randint(1, 3)):
                output.append("[[" + esp(rng) + toml_key(rng, sub) + esp(rng) + "]]" + comment_(rng))
                toml_table(rng, sub, output, prof + 1)


def doc_toml(rng):
    output = []
    toml_table(rng, [], output, 0)
    end = rng.choice(["\n", "\n", "\r\n", ""])
    sep = "\r\n" if end == "\r\n" else "\n"
    return sep.join(output) + end


MUT_CHARS = list("[]=\"'.,{}\n#\\ \t0_-+eExXob:TZ") + ["\r", "\x00" if False else "a", "é", "\x7f", "\x01", "😀", "\u2028"]


def mutate(rng, t):
    t = list(t)
    for _ in range(rng.choice([1, 1, 1, 2, 3])):
        if not t:
            t.append(rng.choice(MUT_CHARS))
            continue
        k = rng.random()
        i = rng.randrange(len(t))
        if k < 0.3:
            del t[i]
        elif k < 0.6:
            t.insert(i, rng.choice(MUT_CHARS))
        elif k < 0.8:
            t[i] = rng.choice(MUT_CHARS)
        elif k < 0.9:
            t = t[:i]
        else:
            j = rng.randrange(len(t))
            t[i], t[j] = t[j], t[i]
    return "".join(t)


def mutate_lines(rng, t):
    ls = t.split("\n")
    if len(ls) > 1:
        i, j = rng.randrange(len(ls)), rng.randrange(len(ls))
        k = rng.random()
        if k < 0.4:
            ls.insert(j, ls[i])
        elif k < 0.7:
            ls[i], ls[j] = ls[j], ls[i]
        else:
            del ls[i]
    return "\n".join(ls)


TOML_BY_HAND = [
    "", "\n\n", "# solo un comentario", "a = 1", "a=1\nb=2", "a = 1\na = 2", "a = 1\n[a]", "[a]\nb=1\n[a]",
    "[a.b]\n[a]", "[a]\n[a.b]\n[a]", "[a.b.c]\nx=1\n[a]\ny=2\n[a.b]\nz=3", "[a]\nb.c = 1\n[a.b]", "[a]\nb.c = 1\n[a.b.d]",
    "a.b = 1\n[a]", "a.b = 1\n[a.c]\nd=1", "[x]\na.b = 1\n[x.a]", "[x]\na.b.c = 1\n[x.a.b]", "[x]\na.b.c = 1\n[x.a.d]",
    "[[a]]\n[[a]]\nx=1\n[a.b]\n[[a]]\n[a.b]", "[[a]]\n[a]", "[a]\n[[a]]", "a = [1]\n[[a]]", "a = []\n[[a]]", "a = [{b=1}]\n[a.c]",
    "a = [{b=1}]\n[[a]]", "a = {b=1}\n[a.c]", "a = {b=1}\na.c = 2", "a = {b=1}\n[a]", "a = {b = 1, b = 2}", "a = {b.c = 1, b.d = 2}",
    "a = {b = {c = 1}, b.d = 2}", "a = {b = [1], b.d = 2}", "a = {b.c = 1, b = 2}", "a = {b = 1,}", "a = {,}", "a = {b = 1\n}",
    "a = {\n}", "a = {}", "a = []", "a = [,]", "a = [1,,2]", "a = [1,2,]", "a = [\n1,\n# c\n2,\n]", "a = [1 2]", "a = [[1],[2,[3]]]",
    "a = [1, 'x', true, {b=1}, [2.5]]", "a = [", "a = ]", "a = 1 2", "a = 1 # c", "a = 1\t# c\r\nb = 2", "a = 1\rb = 2",
    "a =", "= 1", "a", "a b = 1", "a. = 1", ".a = 1", "a..b = 1", "a . b = 1", " a = 1", "\ta = 1", "[ a ]", "[ a . b ]", "[]", "[a", "[a]]",
    "[[a]", "[[a]]]", "[[ a ]]", "[ [a]]", "[a]b=1", "[a] b=1", "[a] # c", "[a]\r\nb=1\r\n", "\"\" = 1", "'' = 1", "[\"\"]", "''.a = 1",
    "\"a.b\" = 1", "'a.b' = 1\n\"a\" = 2", "a = 0", "a = -0", "a = +0", "a = 00", "a = 01", "a = 0x", "a = 0x1", "a = 0x_1", "a = 0x1_", "a = 0xdead_beef",
    "a = 0XFF", "a = 0b102", "a = 0o78", "a = 1_000", "a = 1__000", "a = _1", "a = 1_", "a = +1_0", "a = 1.", "a = .1", "a = 1.0", "a = 1.e3", "a = 1e", "a = 1e+",
    "a = 1e+5", "a = 1E5", "a = 1.5E-3", "a = 1_0.0_1", "a = 1._0", "a = 1.0_", "a = -0.0", "a = inf", "a = +inf", "a = -inf", "a = nan", "a = -nan",
    "a = Inf", "a = infx", "a = 9223372036854775807", "a = 9223372036854775808", "a = 123456789012345678901234567890", "a = 0x7fffffffffffffff", "a = 0xffffffffffffffff",
    "a = true", "a = True", "a = truex", "a = false", "a = t", "a = 'x'", "a = ''", "a = \"\"", "a = \"x", "a = 'x", "a = \"a\\qb\"", "a = \"\\u00e9\"", "a = \"\\u00E9\"",
    "a = \"\\U0001F600\"", "a = \"\\ud800\"", "a = \"\\U00110000\"", "a = \"\\u12\"", "a = \"\\u12G4\"", "a = \"\\u0000\"", "a = \"tab\there\"", "a = \"nl\nx\"",
    "a = \"\"\"\nx\ny\"\"\"", "a = \"\"\"x\"\"\"\"", "a = \"\"\"x\"\"\"\"\"", "a = \"\"\"x\"\"\"\"\"\"", "a = \"\"\"x\\\n   y\"\"\"", "a = \"\"\"x\\  \n  y\"\"\"", "a = \"\"\"x\\ y\"\"\"",
    "a = \"\"\"x\\", "a = \"\"\"x", "a = '''x'''", "a = '''x''''", "a = '''x'''''", "a = '''x''''''", "a = '''\nx\n'''", "a = '''x\\n'''", "a = 'x\ny'", "a = \"\"\"\r\nx\r\ny\"\"\"",
    "a = \"x\x01\"", "a = 'x\x7f'", "a = 1 # \x01", "# \x7f", "# ok \t ok\na=1", "a = 1979-05-27", "a = 07:32:00", "a = 1979-13-27", "a = 1979-05-27T07:32:00", "a = 12:00",
    "a = 2024", "a = 2024-1", "a = 2024-01-01x", "[a]\nb = 1\n[c]\nb = 2", "[a]\n[b]\n[a.c]", "[a.b]\nx=1\n[a.b.c]\ny=2\n[a.d]\n", "[a]\nx = 1\n[a.x]", "[a]\n[b]\na.x = 1", "[t.a]\n[t]\na.x = 1", "[t.a]\nz=1\n[t]\na.x = 1", "[t]\na.x = 1\n[u]\na.y = 2", "[t]\na.x = 1\n[t.a]", "[[t]]\na.x = 1\n[t.a]", "[t]\na.x = 1\na.y = 2\n[t.b]\n[t.a.c]", "a.b.c = 1\n[a.b.d]", "a.b.c = 1\n[a.b]\n", "a.b.c = 1\n[a]", "[x]\ny.z = 1\n[x.y]\n", "[x.y]\n[x]\ny.z = 1", "a = 1\na.b = 2", "a = [1]\na.b = 2", "a = {b = 1}\na.b = 2",
    "[a]\nx = 1\n[a.x.y]", "a.b.c = 1\na.b.d = 2\na.e = 3", "a.b = 1\na = 2", "a = 1\na.b = 2", "a.b = 1\na.b.c = 2", "a.b.c = 1\na.b = 2",
    "[t]\na.b = 1\n[t2]\na.b = 2", "[[t]]\na.b = 1\n[[t]]\na.b = 2", "[[t]]\n[t.u]\nx=1\n[[t]]\n[t.u]\nx=2", "[[t.u]]\n[[t.u]]\n[t]\n", "[t]\n[[t.u]]\n[[t.u]]\n[t.u.v]",
    "[[a.b]]\nc=1\n[[a.b]]\nc=2\n[a]\nd=3", "[a]\n[[a.b]]\n[a.b.c]\n[a.b.d]\n[[a.b]]\n[a.b.c]", "[[a]]\nb=1\n[[a.c]]\nd=2\n[[a]]\n[[a.c]]\n[a.e]",
    "x = 1\n\n\n[y]\n\n\nz = 2\n\n", "\ufeffa = 1", "a = 1\n\x0b", "a = 1\u2028", "é = 1", "[é]", "\"é\" = 'ñ'", "a = [[[[[[[[[[1]]]]]]]]]]",
    "a = " + "[" * 100 + "]" * 100, "a = " + "{b=" * 5 + "1" + "}" * 5,
]
# Los límites de tomllib salen del límite de recursión de Python (1000 por omisión); los de
# lib/config son fijos (1000 partes en una clave, 470 niveles), así que solo se prueban con 1000.
def _reads_or_not(t):
    try:
        tomllib.loads(t)
        return True
    except Exception:
        return False


if tomllib is not None and sys.getrecursionlimit() == 1000:
    # (tomllib de Python 3.11 no limita las partes de una clave; solo se prueba si lo hace)
    TOML_BY_HAND += ["a = " + "[" * 450 + "]" * 450, "a" + ".b" * 250 + " = 1"]
    if not _reads_or_not("a" + ".b" * 1005 + " = 1"):
        TOML_BY_HAND.append("a" + ".b" * 1005 + " = 1")

# ---------------------------------------------------------------------------
# INI: archivos al azar
# ---------------------------------------------------------------------------

SECTIONS = ["servidor", "ui", "DEFAULT", "a b", "x]y", "Ñandú", "uno.dos", "[raro", "s", "números", "[x]", " espacio "]
KEYS = ["host", "puerto", "Oscuro", "NOMBRE", "a b", "x-y", "café", "Ñu", "k.1", "clave_larga", "http://x", "a=b", "q:r", "x y z", "ÉL"]
VALUES = ["42", "-7", "+3", "5", "1_000", "0x10", "3.14", "1e3", "-0.5", ".5", "5.", "yes", "No", "TRUE", "off", "1", "0", "ON", "maybe", "",
           "9999999999999999999", "9223372036854775807", "12abc", "inf", "nan", "localhost", "a=b", "x: y", "# no es comentario", "; tampoco",
           "con ñ y é", "http://ejemplo.cl:80/x", "1 2", "  ", "\u00a0 7 \u2003", "1e400", "00012", "-0", "True ", "f"]


def ini_doc(rng):
    ls = []
    sep = "\n"
    n_sec = rng.randint(0, 4)
    used_list = set()
    if rng.random() < 0.05:
        ls.append(rng.choice(["# solo comentario", "; otro", "", "   "]))
    for _ in range(n_sec):
        s = rng.choice(SECTIONS)
        if s in used_list and s != "DEFAULT":
            continue
        used_list.add(s)
        if rng.random() < 0.05:
            ls.append("")
        ls.append(rng.choice(["", "", " ", "\t"]) * 0 + "[" + s + "]" + rng.choice(["", "", " ", " # x", "xyz"]))
        keys_ = set()
        for _ in range(rng.randint(0, 5)):
            k = rng.choice(KEYS + [word(rng)])
            kl = k.lower()
            if kl in keys_ or "=" in k or ":" in k:
                continue
            keys_.add(kl)
            d = rng.choice(["=", "=", " = ", ": ", " :", "=\t", "  =  "])
            if rng.random() < 0.7:
                v = rng.choice(VALUES)
            else:
                v = garbage(rng, rng.randint(0, 12))
            ls.append(rng.choice(["", "", "", "  "]) * 0 + k + d + v)
            for _ in range(rng.choice([0, 0, 0, 1, 2])):
                ls.append(rng.choice(["  ", "\t", " ", "    ", ""]) + rng.choice(VALUES + [garbage(rng, 6), "", "# ", "; c"]))
            if rng.random() < 0.15:
                ls.append(rng.choice(["# c", "; c", "   # c", "", "  "]))
    end = rng.choice(["\n", "\n", "", "\r\n"])
    if end == "\r\n":
        sep = "\r\n"
    return sep.join(ls) + end


INI_BY_HAND = [
    "", "\n", "# c", "; c\n\n", "[a]", "[a]\n", "[a]\nk=v", "[a]\nk = v\n", "[a]\nK = V\n", "[a]\nk: v", "[a]\nk : v", "[a]\nk=v=w", "[a]\nk:v:w", "[a]\nk=v:w", "[a]\nk:v=w",
    "k=v", "k=v\n[a]", "[a]\nk", "[a]\nk\n", "[a]\n=v", "[a]\n: v", "[a]\n k=v", "[a]\nk=v\n  w", "[a]\nk=v\n  w\n    x", "[a]\nk=v\n  w\n x", "[a]\nk=v\n\n  w", "[a]\nk=v\n\nw=1",
    "[a]\nk=v\n  # c\n  w", "[a]\nk=v\n# c\n  w", "[a]\nk=\n  w\n  x", "[a]\nk=v\n\n\n", "[a]\nk=v\n  \n  w\n  \n", "[a]\nk=v\n[b]\n  w", "[a]\nk=v\n  [b]", "[a]\n  k=v", "  [a]\nk=v",
    "[a]\nk=v\n  k2=w", "[a]\n[a]", "[a]\nk=1\n[b]\n[a]", "[a]\nk=1\nk=2", "[a]\nk=1\nK=2", "[a]\nk=1\n[b]\nk=1", "[DEFAULT]\nk=1\n[a]\nj=2", "[DEFAULT]\nk=1\n[DEFAULT]\nj=2", "[DEFAULT]\nk=1\n[DEFAULT]\nk=2",
    "[DEFAULT]\nk=1\n[a]\n[DEFAULT]\nj=2", "[a]\nk=1\n[DEFAULT]\nk=2", "[a]b]", "[a]]", "[a] x", "[a]x]y", "[]]", "[]", "[ ]", "[ a ]", "[[a]]", "[a\nk=1", "a]\n", "[a]\n[b]\nk=v\n[c]",
    "[a]\r\nk=v\r\n  w\r\n", "[a]\rk=v", "[a]\nk=v\r", "[a] # no\nk=v # tampoco", "[a]\nk = v ; no\n", "[a]\n; c\nk=v\n# d", "[a]\nk=\"v\"", "[a]\nk='v'",
    "[a]\n\tk=v\n\t\tw", "[a]\nk=v\n\t\n\tw", "[a]\n\u00a0k=v", "[a]\nÑ=1\nñ=2", "[a]\nÉL=1", "[ñ]\nk=1", "\u2003[a]\nk=1", "[a]\nk=v\u2003", "[a]\nk\u2003=\u2003v\u2003",
    "[a]\nx=1\n[b]\nx=2\n[c]\nx=3", "[a]\nk=v\n\t# c\n\tw", "[a]\nk = 1 2  3 \n", "[a]\n k=1", "[a]\nk=1\n\n[b]\n\nk=2",
]


def py_write_ini(p):
    """RawConfigParser.write, con los saltos de línea como en Python 3.13 (\r\n y \r también
    pasan a salto y tab; las versiones anteriores solo hacían eso con \n)."""
    def sec(name_, items):
        r = "[" + name_ + "]\n"
        for k, v in items:
            r += k + " = " + v.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\n\t") + "\n"
        return r + "\n"
    r = sec("DEFAULT", p._defaults.items()) if p._defaults else ""
    for s in p.sections():
        r += sec(s, p._sections[s].items())
    if "\r" not in "".join(v for s in p.sections() for v in p._sections[s].values()) + "".join(p._defaults.values()):
        fp = io.StringIO()
        p.write(fp)
        assert fp.getvalue() == r, "py_escribir_ini no coincide con configparser.write"
    return r


def py_ini(t):
    p = configparser.RawConfigParser()
    try:
        p.read_string(t)
    except configparser.Error:
        return None
    return p


# ---------------------------------------------------------------------------
# Líneas
# ---------------------------------------------------------------------------

def doc_lines(rng):
    ls = []
    for _ in range(rng.randint(0, 8)):
        k = rng.random()
        if k < 0.1:
            ls.append("")
        elif k < 0.2:
            ls.append("# " + garbage(rng, 8))
        elif k < 0.25:
            ls.append(rng.choice(["  ", "\t", "\u2003"]) + "#x")
        else:
            key_ = rng.choice(["servidor", "estacion", "usgs", "hora", "ñu", "k", "coincidencia", "x#y"])
            parts = [rng.choice(["geofon.gfz", "18000", "PB06", "CX", "BHZ", "chile", "é", "😀", "a=b", "#"]) for _ in range(rng.randint(0, 4))]
            ls.append(rng.choice(["", "", " ", "\t"]) + key_ + "".join(rng.choice([" ", "  ", "\t", " \u00a0 "]) + p for p in parts) + rng.choice(["", " ", "\r"]))
    return rng.choice(["\n", "\r\n"]).join(ls) + rng.choice(["", "\n"])


def py_lines(t):
    od = {}
    for l in t.split("\n"):
        l = l.strip()
        if l and not l.startswith("#"):
            i = 0
            while i < len(l) and not l[i].isspace():
                i += 1
            od.setdefault(l[:i], []).append(l[i:].strip())
    return od


# ---------------------------------------------------------------------------
# Casos y comparación
# ---------------------------------------------------------------------------

def random_cases(rng):
    c = {"ini": [], "iniget": [], "toml": [], "lines": []}
    # TOML
    c["toml"].extend(TOML_BY_HAND)
    valid = []
    for _ in range(520):
        t = doc_toml(rng)
        valid.append(t)
        c["toml"].append(t)
    for _ in range(620):
        t = rng.choice(valid)
        t = mutate_lines(rng, t) if rng.random() < 0.25 else mutate(rng, t)
        c["toml"].append(t)
    for t in TOML_BY_HAND:
        if rng.random() < 0.6:
            c["toml"].append(mutate(rng, t))
    # INI
    c["ini"].extend(INI_BY_HAND)
    ok_ini = []
    for _ in range(420):
        t = ini_doc(rng)
        c["ini"].append(t)
        ok_ini.append(t)
    for _ in range(420):
        t = rng.choice(ok_ini + INI_BY_HAND)
        t = mutate_lines(rng, t) if rng.random() < 0.3 else mutate(rng, t)
        c["ini"].append(t)
    # consultas de INI
    fonts = [t for t in c["ini"] if py_ini(t) is not None]
    for _ in range(700):
        t = rng.choice(fonts)
        p = py_ini(t)
        secs = p.sections() + ["DEFAULT", "inexistente"]
        s = rng.choice(secs)
        pos = list(p._defaults) + [k for sec in p.sections() for k in p._sections[sec]]
        if pos and rng.random() < 0.8:
            k = rng.choice(pos)
            k = rng.choice([k, k.upper(), k.capitalize(), k])
        else:
            k = rng.choice(KEYS + ["nada"])
        if rng.random() < 0.6 and p.sections():
            s = rng.choice(p.sections())
        c["iniget"].append({"t": t, "s": s, "c": k})
    # líneas
    for _ in range(300):
        t = doc_lines(rng)
        ps = py_lines(t)
        key_ = rng.choice(list(ps) + ["nada"]) if ps else "nada"
        r = rng.choice(ps[key_]) if key_ in ps else rng.choice(["a b c", "  x\ty  z ", "", "uno"])
        c["lines"].append({"t": t, "c": key_, "r": r})
    return c


def read_(stdout):
    r = {}
    for line_ in stdout.split("\n"):
        p = line_.split(" ", 2)
        if len(p) >= 2 and p[1].isdigit() and p[0].isalpha() and p[0].isupper():
            r[(p[0], int(p[1]))] = p[2] if len(p) == 3 else ""
    return r


class Dump:
    """Lee el árbol que escribe config_python.scar."""

    def __init__(self, s):
        self.s = s
        self.i = 0

    def read_until(self, end):
        j = self.i
        while self.s[self.i] not in end:
            self.i += 1
        return self.s[j:self.i]

    def node(self):
        c = self.s[self.i]
        if c in "OA":
            self.i += 2
            items = []
            while self.s[self.i] != ")":
                if c == "O":
                    name_ = from_cps(self.read_until(":"))
                    self.i += 1
                    items.append((name_, self.node()))
                else:
                    items.append(self.node())
                if self.s[self.i] == ";":
                    self.i += 1
            self.i += 1
            return (c, items)
        if c == "S":
            self.i += 1
            return ("S", from_cps(self.read_until(";)")))
        if c == "N":
            self.i += 1
            return ("N", self.read_until(";)"))
        if c == "B":
            self.i += 2
            return ("B", self.s[self.i - 1] == "1")
        raise ValueError("volcado raro: " + self.s[self.i:self.i + 20])


def dumped(s):
    v = Dump(s)
    n = v.node()
    if v.i != len(s):
        raise ValueError("volcado con basura al final")
    return n


INTEGER = re.compile(r"^-?[0-9]+$")


def equal_value(py, n, path_=""):
    """None si el valor de Python y el nodo coinciden; si no, por qué no."""
    type_, v = n
    if isinstance(py, dict):
        if type_ != "O":
            return f"{path_}: Python tiene una tabla y la librería {type_}"
        if [k for k, _ in v] != list(py):
            return f"{path_}: claves {[k for k, _ in v]!r} y Python {list(py)!r}"
        for (k, x) in v:
            e = equal_value(py[k], x, path_ + "." + k)
            if e:
                return e
        return None
    if isinstance(py, list):
        if type_ != "A" or len(v) != len(py):
            return f"{path_}: arreglo distinto"
        for i, (a, b) in enumerate(zip(py, v)):
            e = equal_value(a, b, f"{path_}[{i}]")
            if e:
                return e
        return None
    if isinstance(py, bool):
        return None if (type_ == "B" and v == py) else f"{path_}: booleano {py} y la librería {n}"
    if isinstance(py, int):
        if type_ == "N" and INTEGER.match(v) and int(v) == py:
            return None
        return f"{path_}: entero {py} y la librería {n}"
    if isinstance(py, float):
        if type_ == "N" and not INTEGER.match(v):
            f = float(v)
            if f == py or (math.isnan(f) and math.isnan(py)):
                return None
        return f"{path_}: flotante {py!r} y la librería {n}"
    if isinstance(py, str):
        return None if (type_ == "S" and v == py) else f"{path_}: texto {py!r} y la librería {n}"
    return f"{path_}: Python tiene {type(py).__name__} (fechas) y la librería {n}"


def norm(x):
    if isinstance(x, dict):
        return ("d", sorted((k, norm(v)) for k, v in x.items()))
    if isinstance(x, list):
        return ("l", [norm(v) for v in x])
    if isinstance(x, float) and math.isnan(x):
        return ("nan",)
    return (type(x).__name__, x)


def has_date(t):
    return re.search(r"[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}:[0-9]{2}:[0-9]{2}", t) is not None


def ini_bool(v, default):
    t = v.lower()
    if t in ("1", "yes", "true", "on"):
        return True
    if t in ("0", "no", "false", "off"):
        return False
    return default


def py_int(v, default):
    try:
        n = int(v)
    except ValueError:
        return default
    return n if abs(n) <= 9223372036854775807 else default


def compare(cases, got):
    errors_ = []
    n = 0
    skipped = 0

    def bad_one(msg):
        errors_.append(msg)

    # ---- TOML ----
    for k, t in enumerate(cases["toml"]):
        n += 1
        r = got.get(("T", k))
        if r is None:
            bad_one(f"TOML {k}: la librería no escribió nada; texto {t!r}")
            continue
        try:
            py = tomllib.loads(t)
            py_ok = True
        except Exception:
            py_ok = False
        if not py_ok:
            if not r.startswith("ERR"):
                bad_one(f"TOML {k}: tomllib da error y la librería lo acepta; texto {t!r}")
            continue
        if r.startswith("ERR"):
            klass = r[4:5]
            ok = (klass == "F" and has_date(t)) or (klass == "G" and re.search(r"0[xob]", t)) or (klass == "N" and "u0000" in t.lower().replace("\\u0000", "u0000") or "\\U00000000" in t)
            if ok:
                skipped += 1
            else:
                bad_one(f"TOML {k}: tomllib lo lee y la librería da error ({r}); texto {t!r}")
            continue
        try:
            node = dumped(r[3:])
        except Exception as e:
            bad_one(f"TOML {k}: volcado ilegible ({e}); {r[:100]!r}")
            continue
        e = equal_value(py, node)
        if e:
            bad_one(f"TOML {k}: {e}; texto {t!r}")
            continue
        # escribir
        w = got.get(("TW", k), "")
        n += 1
        if not w or w.startswith("ERR"):
            bad_one(f"TOML {k}: escribir_toml falló; texto {t!r}")
            continue
        mark, _, cod = w.partition(" ")
        if mark != "S":
            bad_one(f"TOML {k}: lo escrito no se lee igual ({mark}); texto {t!r}")
            continue
        try:
            written = from_cps(cod)
            py2 = tomllib.loads(written)
        except Exception as ex:
            bad_one(f"TOML {k}: tomllib no lee lo que escribió la librería ({ex}); escrito {written!r}")
            continue
        if norm(py2) != norm(py):
            bad_one(f"TOML {k}: tomllib lee otra cosa de lo escrito; texto {t!r}; escrito {written!r}")

    # ---- INI ----
    for k, t in enumerate(cases["ini"]):
        n += 1
        r = got.get(("I", k))
        p = py_ini(t)
        if r is None:
            bad_one(f"INI {k}: la librería no escribió nada; texto {t!r}")
            continue
        if p is None:
            if not r.startswith("ERR"):
                bad_one(f"INI {k}: configparser da error y la librería lo acepta; texto {t!r}")
            continue
        if r.startswith("ERR"):
            bad_one(f"INI {k}: configparser lo lee y la librería da error; texto {t!r}")
            continue
        try:
            type_, items = dumped(r[3:])
        except Exception as e:
            bad_one(f"INI {k}: volcado ilegible ({e})")
            continue
        names_ = [a for a, _ in items if a != "DEFAULT"]
        if names_ != p.sections():
            bad_one(f"INI {k}: secciones {names_!r} y configparser {p.sections()!r}; texto {t!r}")
            continue
        good = True
        for name_, node in items:
            expected_ = p._defaults if name_ == "DEFAULT" else p._sections[name_]
            lo = [(a, b[1]) for a, b in node[1]]
            if lo != list(expected_.items()):
                bad_one(f"INI {k}: sección {name_!r}: {lo!r} y configparser {list(expected_.items())!r}; texto {t!r}")
                good = False
        if good and p._defaults and "DEFAULT" not in [a for a, _ in items]:
            bad_one(f"INI {k}: falta DEFAULT; texto {t!r}")
        # escribir
        n += 1
        w = got.get(("IW", k), "")
        mark, _, cod = w.partition(" ")
        if good:
            expected_ = py_write_ini(p)
            if mark != "S" or from_cps(cod) != expected_:
                bad_one(f"INI {k}: escribir_ini {from_cps(cod) if cod else w!r} y configparser {expected_!r} ({mark}); texto {t!r}")

    for k, c in enumerate(cases["iniget"]):
        p = py_ini(c["t"])
        s, key_ = c["s"], c["c"]
        v = p.get(s, key_, fallback=None)
        n += 5

        def checks(et, expected_):
            g = got.get((et, k))
            if g != expected_:
                bad_one(f"INI get {k} {et}: {g!r} y lo esperado {expected_!r}; sección {s!r} clave {key_!r} texto {c['t']!r}")
        checks("GT", cps("pordefecto" if v is None else v))
        checks("GH", "1" if v is not None else "0")
        checks("GI", str(7777 if v is None else py_int(v, 7777)))
        checks("GB", "1" if (True if v is None else ini_bool(v, True)) else "0")
        checks("GN", "1" if (False if v is None else ini_bool(v, False)) else "0")
        checks("GS", "".join(cps(x) + ";" for x in p.sections()))
        # decimales: a_f64 no hace guiones bajos
        if v is None or "_" not in v:
            try:
                expected_ = float(v) if v is not None else 1234.5
            except ValueError:
                expected_ = 1234.5
            g = got.get(("GF", k))
            try:
                gf = float(g)
            except (TypeError, ValueError):
                gf = None
            if gf is None or not (gf == expected_ or (math.isnan(gf) and math.isnan(expected_)) or abs(gf - expected_) <= 1e-12 * abs(expected_)):
                bad_one(f"INI get {k} GF: {g!r} y lo esperado {expected_!r}; valor {v!r}")

    # ---- líneas ----
    for k, c in enumerate(cases["lines"]):
        ps = py_lines(c["t"])
        n += 6
        esp_v = "O(" + ";".join(cps(a) + ":A(" + ";".join("S" + cps(x) for x in b) + ")" for a, b in ps.items()) + ")"
        if got.get(("L", k)) != esp_v:
            bad_one(f"líneas {k} L: {got.get(('L', k))!r} y lo esperado {esp_v!r}; texto {c['t']!r}")
        w = "".join(a + " " + x + "\n" for a, b in ps.items() for x in b)
        if got.get(("LW", k)) != cps(w):
            bad_one(f"líneas {k} LW: {got.get(('LW', k))!r} y lo esperado {cps(w)!r}")
        last_ = ps[c["c"]][-1] if c["c"] in ps else "pordefecto"
        if got.get(("LU", k)) != cps(last_):
            bad_one(f"líneas {k} LU: {got.get(('LU', k))!r} y lo esperado {cps(last_)!r}")
        tod = "".join(cps(x) + ";" for x in ps.get(c["c"], []))
        if got.get(("LT", k)) != tod:
            bad_one(f"líneas {k} LT: {got.get(('LT', k))!r} y lo esperado {tod!r}")
        pal = c["r"].split()
        fields = "".join(cps(pal[j] if j < len(pal) else "") + ";" for j in range(4))
        if got.get(("LC", k)) != fields:
            bad_one(f"líneas {k} LC: {got.get(('LC', k))!r} y lo esperado {fields!r}; resto {c['r']!r}")
    return errors_, n, skipped


def main():
    if tomllib is None:
        print("OK: lib/config se omite (hace falta Python 3.11 o más nuevo, por tomllib)")
        return 0
    rng = random.Random(int(os.environ.get("SCAR_TEST_SEED", "20")))
    cases = random_cases(rng)
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.json"), "w", encoding="utf-8") as f:
            json.dump(cases, f, ensure_ascii=False)
        binary = os.path.join(tmp, "c")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/config_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_config_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=900)
        if r.returncode != 0 or "ERROR" in r.stdout:
            print(r.stdout[-2000:] + r.stderr)
            print("test_config_python: FALLA, el programa terminó con", r.returncode)
            return 1
    got = read_(r.stdout)
    errors_, comparisons, skipped = compare(cases, got)
    if errors_:
        print("\n".join(errors_[:25]))
        print(f"test_config_python: FALLA ({len(errors_)} diferencias)")
        return 1
    # autocomprobación: el comparador tiene que notar un resultado estropeado
    for et, change in (("T", lambda v: v.replace("S", "S9", 1) if "S" in v else v + "x"),
                       ("I", lambda v: v.replace("S", "S9", 1) if "S" in v else v + "x"),
                       ("GI", lambda v: v + "1"), ("L", lambda v: v + "x"), ("TW", lambda v: v[2:])):
        bad_one = dict(got)
        for key_ in [k for k in bad_one if k[0] == et and not bad_one[k].startswith("ERR")][:3]:
            bad_one[key_] = change(bad_one[key_])
        if not compare(cases, bad_one)[0]:
            print(f"test_config_python: FALLA, la autocomprobación no notó un resultado estropeado ({et})")
            return 1
    bad_one = dict(got)
    for key_ in [k for k in bad_one if k[0] == "T" and bad_one[k].startswith("ERR")][:1]:
        bad_one[key_] = "OK O()"
    if not compare(cases, bad_one)[0]:
        print("test_config_python: FALLA, la autocomprobación no notó un error que pasó a éxito")
        return 1
    total = sum(len(cases[k]) for k in cases)
    print(f"OK: lib/config contra configparser y tomllib: {total} casos, {comparisons} comparaciones ({skipped} TOML con fechas o enteros enormes omitidos)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
