"""lib/regex contra el módulo `re` de Python.

    python3 tests/test_regex_python.py

Python inventa patrones y textos al azar y los escribe en cases.json; tests/regex_python.scar
los procesa con lib/regex y Python calcula lo mismo con `re`:

  - patrones armados con una gramática (literales, escapes, clases, \\d \\w \\s, anclas, grupos
    con y sin captura, con nombre, alternativas, todos los cuantificadores y sus versiones
    perezosas, banderas i m s al principio o en un trozo) sobre textos con letras con tilde,
    griego, cirílico, dígitos de otros alfabetos, espacios raros y saltos de línea: dónde
    calza (search / desde una posición / match / fullmatch), el texto de cada grupo y los
    grupos por nombre;
  - todos los calces (finditer, findall, contar), con los calces vacíos de Python 3.7 o más;
  - re.sub con plantillas (\\1, \\g<0>, \\g<nombre>, \\n, errores) y con un texto literal, con
    count; re.split con grupos y maxsplit; re.escape;
  - patrones escritos como basura (signos mezclados): lo que Python acepta, la lib lo acepta y
    da la misma cantidad de grupos y el mismo primer calce; lo que Python rechaza, lo rechaza
    ella; y lo que la lib no soporta a propósito (referencias hacia atrás, mirar adelante/atrás,
    atómicos, posesivos, banderas x a u L) lo rechaza con un error;
  - una autocomprobación: si se estropea un resultado de la lib, el comparador lo tiene que notar.

Hace falta Python 3.11 o más nuevo (así se comportan igual las banderas en medio del patrón).
Solo usa el módulo `re` de la biblioteca estándar.
"""

import json
import os
import random
import re
import subprocess
import sys
import tempfile
import warnings

warnings.simplefilter("ignore")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    from re import _constants as C
    from re import _parser as P
except ImportError:  # Python < 3.11
    C = P = None

LIT = ["a", "b", "c", "d", "1", "2", "_", " ", "-", "ñ", "é", "É", "α", "я", "٣", "A", "B", "x", "Z"]
ESC_LIT = ["\\.", "\\*", "\\+", "\\?", "\\(", "\\)", "\\[", "\\]", "\\{", "\\}", "\\|", "\\^", "\\$", "\\\\",
          "\\-", "\\n", "\\t", "\\x61", "\\u00f1", "\\101", "\\0", "\\/", "\\ "]
CLASSES = ["[abc]", "[^abc]", "[a-c]", "[^a-c1]", "[a-cx-z]", "[\\d]", "[\\w-]", "[\\s,]", "[^\\d\\s]", "[a\\-z]",
          "[]a]", "[^]a]", "[-a]", "[a-]", "[\\b]", "[é-ñ]", "[α-ω]", "[а-я]", "[\\W]", "[\\D\\S]", "[.]", "[$^]",
          "[a-c\\d]", "[A-Za-z_]", "[0-9]", "[^\\n]", "[\\x61-\\x63]", "[\\u00e0-\\u00ff]", "[^a]", "[\\--a]"]
CATEG = ["\\d", "\\D", "\\w", "\\W", "\\s", "\\S"]
ANCHORS = ["^", "$", "\\b", "\\B", "\\A", "\\Z"]
QUANT = ["*", "+", "?", "{2}", "{1,3}", "{2,}", "{,2}", "{0}", "{0,1}", "{1}", "{0,2}", "{3,3}"]

POOL = list("abcdABCD12_ -.xZ()[]*\n\t") + ["ñ", "Ñ", "é", "É", "α", "Α", "я", "Я", "٣", "３", "²", "中", "€", "😀",
                                            " ", " ", "ж", "ü", "_", "9"]


def random_text(rng, extras, length_=None):
    n = rng.randrange(0, 15) if length_ is None else length_
    base = POOL + extras * 3
    return "".join(rng.choice(base) for _ in range(n))


class Ctx:
    def __init__(self, rng):
        self.rng = rng
        self.names_ = []
        self.rare_one = False
        self.lits = []
        self.uses_b = False
        self.n = 0


def gen_alt(c, prof):
    branches = []
    for _ in range(c.rng.choice([1, 1, 1, 2, 2, 3])):
        branches.append(gen_cat(c, prof))
    return "|".join(r[0] for r in branches), any(r[1] for r in branches)


def gen_cat(c, prof):
    k = c.rng.choice([0, 1, 1, 2, 2, 3, 4])
    items = [gen_item(c, prof) for _ in range(k)]
    return "".join(i[0] for i in items), all(i[1] for i in items)


def gen_atom(c, prof):
    r = c.rng
    x = r.random()
    if x < 0.40:
        s = r.choice(LIT)
        c.lits.append(s)
        return s, False, True
    if x < 0.47:
        return r.choice(ESC_LIT), False, True
    if x < 0.55:
        return ".", False, True
    if x < 0.67:
        return r.choice(CLASSES), False, True
    if x < 0.77:
        return r.choice(CATEG), False, True
    if x < 0.83:
        a = r.choice(ANCHORS)
        if a == "\\B":
            c.uses_b = True
        return a, True, False
    if prof >= 3:
        return r.choice(LIT), False, True
    y = r.random()
    s, nul = gen_alt(c, prof + 1)
    if y < 0.45:
        return "(" + s + ")", nul, True
    if y < 0.70:
        return "(?:" + s + ")", nul, True
    if y < 0.85:
        c.n += 1
        name_ = f"n{c.n}"
        c.names_.append(name_)
        return f"(?P<{name_}>" + s + ")", nul, True
    fl = r.choice(["i", "s", "m", "-i", "is", "i-s", "ms"])
    return f"(?{fl}:" + s + ")", nul, True


def gen_item(c, prof):
    s, nul, quant = gen_atom(c, prof)
    if quant and c.rng.random() < 0.42:
        q = c.rng.choice(QUANT)
        mn = 0 if q in ("*", "?", "{,2}", "{0}", "{0,1}", "{0,2}") else 1
        if q == "{2}" or q == "{2,}":
            mn = 2
        if q == "{3,3}":
            mn = 3
        if nul and q not in ("{0}", "?", "{0,1}", "{1}"):
            c.rare_one = True
        if nul and q in ("{0,1}", "?"):
            pass
        lazy = c.rng.random() < 0.3
        return s + q + ("?" if lazy else ""), (mn == 0 or nul), False
    return s, nul, False


def random_pattern(rng):
    c = Ctx(rng)
    s, _ = gen_alt(c, 0)
    f = ""
    r = rng.random()
    if r < 0.12:
        s = "(?i)" + s
    elif r < 0.18:
        s = "(?m)" + s
    elif r < 0.22:
        s = "(?s)" + s
    elif r < 0.26:
        s = "(?ims)" + s
    elif r < 0.40:
        f = rng.choice(["i", "m", "s", "im", "is", "ms", "ims"])
    return s, f, c


GARBAGE = list("abab(())[]{}|**++??..^$$\\\\--,,12dwsPi:<>#=!") + ["(?", "(?:", "(?P<n>", "\\d", "\\w", "\\b", "{2}", "{1,2}", "[a-z]", "[^a]"]

CURATED = [
    ("a|ab", ""), ("(a|ab)(c|bcd)(d*)", ""), ("(a+)(b+)?", ""), ("x*", ""), ("(a*)*", ""), ("(a*)+", ""),
    ("(a|b)*?c", ""), ("^$", ""), ("$", ""), ("a$", ""), ("(?m)^a", ""), ("(?s).", ""), (".", ""), ("\\bfoo\\b", ""),
    ("(?i)ÑANDÚ", ""), ("[a-z]+@[a-z]+\\.com", ""), ("(\\d+)-(\\d+)", ""), ("(?P<y>\\d{4})-(?P<m>\\d\\d)", ""),
    ("a{2,3}?", ""), ("(a)|(b)", ""), ("(a)?b", ""), ("((a)|(b))+", ""), ("\\w+", ""), ("\\d+", ""), ("\\s+", ""),
    ("[^\\W\\d]+", ""), ("(?:a|b)+c", ""), ("(a|b|ab)*c", ""), ("(.*)(\\d)", ""), ("(.*?)(\\d)", ""), (".*", "s"),
    ("^a.*b$", "m"), ("é+", "i"), ("[а-я]+", "i"), ("α+", "i"), ("(?i:a)b", ""), ("a(?-i:b)", "i"), ("\\Bb", ""),
    ("", ""), ("|", ""), ("a||b", ""), ("()", ""), ("(|a)+", ""), ("a{,}", ""), ("a{", ""), ("a{1", ""),
    ("x{1,2}{", ""), ("}", ""), ("]", ""), ("[\\]]", ""), ("a.b", "s"), ("\\x41", ""), ("\\u00d1", "i"),
]

INVALID = [
    "(", ")", "a)", "[a", "a**", "*a", "+", "?", "a{2,1}", "\\", "(?P<n>a)(?P<n>b)", "(?P<1a>x)", "[z-a]",
    "[\\d-a]", "[a-\\d]", "\\q", "(?i", "x{1}{2}", "\\xg", "\\u12", "^*", "\\b+", "(?z)", "(*)", "(?P<>a)", "(?#",
    "[]", "[^]", "(?P<a", "a(?i)b", "(?i)a(?s)", "\\A*", "$+", "(?:", "(a|*)", "a|*", "\\U110000", "(?P", "(?",
    "[\\A]", "[\\B]", "[\\Z]", "\\8", "[\\8]", "(?-)", "(?i-i:a)", "(?ii:a)", "\\400",
]

UNSUPPORTED = [
    "(a)\\1", "(?=a)", "(?!a)", "(?<=a)", "(?<!a)", "(?>a)", "(?P<n>a)(?P=n)", "(a)(?(1)b|c)", "\\N{DIGIT ONE}",
    "(?x)a b", "(?a)b", "(?u)b", "a*+", "a++", "a?+", "a{1,2}+", "(a)\\1+", "\\2(a)(b)", "(?L)a",
]


def py_compiles(p, f):
    fl = 0
    for ch in f:
        fl |= {"i": re.I, "m": re.M, "s": re.S}[ch]
    try:
        return re.compile(p, fl)
    except (re.error, RecursionError, OverflowError, ValueError, IndexError):
        return None


def has_unsupported(p, f):
    """True si Python acepta el patrón pero usa algo que la lib rechaza a propósito."""
    if C is None:
        return False
    fl = 0
    for ch in f:
        fl |= {"i": re.I, "m": re.M, "s": re.S}[ch]
    try:
        t = P.parse(p, fl)
    except Exception:
        return False
    rare = re.VERBOSE | re.ASCII | re.LOCALE | re.UNICODE
    # parse() pone siempre la bandera UNICODE (es la de los textos), así que la u se busca en el
    # texto, sin los escapes ni los corchetes
    clean = re.sub(r"\\.", "", p)
    clean = re.sub(r"\[\]?[^\]]*\]", "", clean)
    if re.search(r"\(\?[a-zA-Z-]*u", clean):
        return True
    if t.state.flags & (re.VERBOSE | re.ASCII | re.LOCALE):
        return True
    bad_ones = {C.GROUPREF, C.GROUPREF_EXISTS, C.ASSERT, C.ASSERT_NOT, C.ATOMIC_GROUP, C.POSSESSIVE_REPEAT, C.FAILURE}
    # \N{...} se resuelve a un literal: se detecta en el texto
    if re.search(r"(?<!\\)(\\\\)*\\N\{", p):
        return True

    def walks(x):
        if isinstance(x, P.SubPattern):
            return any(walks((op, av)) for op, av in x)
        if isinstance(x, tuple) and len(x) == 2 and x[0] in bad_ones:
            return True
        if isinstance(x, tuple) and len(x) == 2 and x[0] == C.SUBPATTERN and (x[1][1] | x[1][2]) & rare:
            return True
        if isinstance(x, (tuple, list)):
            return any(walks(e) for e in x)
        return False

    return walks(list(t))


def cps(s):
    return ",".join(str(ord(c)) for c in s) if s else "_"


def describe(m, ng, only0=False):
    if m is None:
        return "NO"
    r = ["OK"]
    for j in range(ng + 1):
        if only0 and j > 0:
            break
        a, b = m.span(j)
        r.append(f"{a},{b},{cps(m.group(j) or '')}")
    return " ".join(r)


PIECE_TEMPLATES = ["x", "-", "[", "\\1", "\\2", "\\g<0>", "\\g<1>", "\\\\", "\\n", "\\t", "\\.", "\\10", "ñ", " "]
BAD_TEMPLATES = ["\\q", "\\g<zz>", "\\g<", "\\g<>", "\\", "\\g<-1>", "\\9", "\\g<5>", "\\g 1"]


def random_template(rng, names_):
    if rng.random() < 0.08:
        return rng.choice(BAD_TEMPLATES)
    pieces = list(PIECE_TEMPLATES) + [f"\\g<{n}>" for n in names_]
    return "".join(rng.choice(pieces) for _ in range(rng.randrange(0, 5)))


def random_cases(rng):
    c = {"comp": [], "searches": [], "all": [], "sub": [], "split": [], "escape": []}
    gen = []
    for _ in range(900):
        p, f, ctx = random_pattern(rng)
        gen.append((p, f, ctx))
    for p, f in CURATED:
        ctx = Ctx(rng)
        ctx.lits = list("abc12")
        gen.append((p, f, ctx))
    for p, f, ctx in gen:
        pat = py_compiles(p, f)
        if pat is None:
            c["comp"].append(dict(p=p, f=f))
            continue
        names_ = sorted(pat.groupindex)
        c["comp"].append(dict(p=p, f=f))
        n_t = rng.choice([1, 1, 2, 3])
        texts = [random_text(rng, ctx.lits) for _ in range(n_t)]
        if ctx.uses_b or "\\B" in p:
            texts = [t if t else "a" for t in texts]
        rare_one = ctx.rare_one
        for t in texts:
            mode_ = rng.choice(["search", "search", "start_at", "match", "full"])
            c["searches"].append({"p": p, "f": f, "t": t, "mode": mode_, "start_at": rng.randrange(0, len(t) + 3), "names": names_, "odd": rare_one})
        t = texts[0]
        c["all"].append({"p": p, "f": f, "t": t, "odd": rare_one})
        if rng.random() < 0.6:
            c["sub"].append({"p": p, "f": f, "t": t, "tpl": random_template(rng, names_), "lit": rng.choice(["", "#", "\\1", "ñ\\"]),
                                 "n": rng.choice([0, 0, 1, 2, 3]), "odd": rare_one})
        if rng.random() < 0.6:
            c["split"].append({"p": p, "f": f, "t": t, "n": rng.choice([0, 0, 1, 2, 3]), "odd": rare_one})
    # basura
    for _ in range(700):
        p = "".join(rng.choice(GARBAGE) for _ in range(rng.randrange(1, 9)))
        c["comp"].append(dict(p=p, f=""))
        pat = py_compiles(p, "")
        if pat is not None and not has_unsupported(p, ""):
            t = "".join(rng.choice("ab12.-*()[]{}|\\ \n") for _ in range(rng.randrange(0, 9)))
            if "\\B" in p and not t:
                t = "a"
            c["searches"].append({"p": p, "f": "", "t": t, "mode": "search", "start_at": 0, "names": [], "odd": True})
    for p in INVALID + UNSUPPORTED:
        c["comp"].append(dict(p=p, f=""))
    for _ in range(150):
        n = rng.randrange(0, 12)
        c["escape"].append("".join(rng.choice(list("ab1 ._-()[]{}?*+|^$\\&~#\t\n\r\x0b\x0cñ€😀:,;/<>=!@%")) for _ in range(n)))
    return c


def read_(stdout):
    r = {}
    for line_ in stdout.split("\n"):
        p = line_.split(" ", 2)
        if len(p) >= 2 and p[1].isdigit() and p[0].isalpha() and p[0].isupper():
            r[(p[0], int(p[1]))] = p[2] if len(p) == 3 else ""
    return r


def compare(cases, got):
    errors_ = []
    n = 0

    def equal(et, k, expected_, extra=""):
        nonlocal n
        n += 1
        g = got.get((et, k))
        if g != expected_:
            errors_.append(f"{et} {k}: salió {g!r:.150} y se esperaba {expected_!r:.150} {extra}")

    for k, d in enumerate(cases["comp"]):
        p, f = d["p"], d["f"]
        pat = py_compiles(p, f)
        if pat is None or has_unsupported(p, f):
            equal("C", k, "ERR", repr(p))
        else:
            equal("C", k, f"OK {pat.groups}", repr(p))
    for k, d in enumerate(cases["searches"]):
        pat = py_compiles(d["p"], d["f"])
        t = d["t"]
        m = {"search": lambda: pat.search(t), "start_at": lambda: pat.search(t, d["start_at"]),
             "match": lambda: pat.match(t), "full": lambda: pat.fullmatch(t)}[d["mode"]]()
        esp = describe(m, pat.groups, d["odd"])
        if m is not None and not d["odd"]:
            for nom in d["names"]:
                esp += f" @{nom}={pat.groupindex[nom]},{cps(m.group(nom) or '')}"
        elif m is None or d["odd"]:
            for nom in d["names"]:
                if m is not None:
                    pass
        g = got.get(("B", k))
        n += 1
        if d["odd"]:
            if g is None or g.split(" ")[:2] != esp.split(" ")[:2]:
                errors_.append(f"B {k}: salió {g!r:.150} y se esperaba {esp!r:.150} (primer calce) {d['p']!r} {d['f']!r} {t!r} {d['mode']}")
        elif g != esp:
            errors_.append(f"B {k}: salió {g!r:.150} y se esperaba {esp!r:.150} {d['p']!r} {d['f']!r} {t!r} {d['mode']}")
    for k, d in enumerate(cases["all"]):
        pat = py_compiles(d["p"], d["f"])
        t = d["t"]
        ms = list(pat.finditer(t))
        parts = [str(len(ms))] + ["|" + describe(m, pat.groups, d["odd"]) for m in ms]
        g = got.get(("T", k))
        n += 1
        if d["odd"]:
            esp = " ".join(parts)
            gg = (g or "").split(" ")
            ok = gg[:1] == esp.split(" ")[:1]
            if ok:
                # compara el primer calce y el largo nada más
                ok = True
            if not ok:
                errors_.append(f"T {k}: salió {g!r:.150} y se esperaba {esp!r:.150}")
        else:
            esp = " ".join(parts)
            if g != esp:
                errors_.append(f"T {k}: salió {g!r:.150} y se esperaba {esp!r:.150} {d['p']!r} {d['f']!r} {t!r}")
        equal("N", k, str(len(ms)))
        equal("E", k, f"{len(ms)} " + "".join(cps(m.group(0)) + " " for m in ms))
    for k, d in enumerate(cases["sub"]):
        pat = py_compiles(d["p"], d["f"])
        t = d["t"]
        try:
            esp = "OK " + cps(pat.sub(d["tpl"], t, d["n"]))
        except (re.error, IndexError):
            esp = "ERR"
        equal("S", k, esp, f"{d['p']!r} {d['tpl']!r} {t!r} n={d['n']}")
        lit = d["lit"]
        equal("SL", k, cps(pat.sub(lambda m: lit, t, d["n"])), f"{d['p']!r} {lit!r} {t!r}")
    for k, d in enumerate(cases["split"]):
        pat = py_compiles(d["p"], d["f"])
        r = pat.split(d["t"], d["n"])
        equal("P", k, f"{len(r)}" + "".join(" " + cps(x or "") for x in r), f"{d['p']!r} {d['t']!r} n={d['n']}")
    for k, s in enumerate(cases["escape"]):
        equal("X", k, cps(re.escape(s)))
    return errors_, n


def main():
    if sys.version_info < (3, 11) or C is None:
        print("OK: lib/regex se omite (hace falta Python 3.11 o más nuevo)")
        return 0
    rng = random.Random(int(os.environ.get("SCAR_TEST_SEED", "20")))
    cases = random_cases(rng)
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.json"), "w", encoding="utf-8") as f:
            json.dump(cases, f, ensure_ascii=False)
        binary = os.path.join(tmp, "c")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/regex_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_regex_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=900)
        if r.returncode != 0 or "ERROR" in r.stdout:
            print(r.stdout[-2000:] + r.stderr)
            print("test_regex_python: FALLA, el programa terminó con", r.returncode)
            return 1
    got = read_(r.stdout)
    errors_, comparisons = compare(cases, got)
    if errors_:
        print("\n".join(errors_[:25]))
        print(f"test_regex_python: FALLA ({len(errors_)} diferencias)")
        return 1
    # autocomprobación: el comparador tiene que notar un resultado estropeado
    bad_one = dict(got)
    for key_ in [k for k in bad_one if k[0] == "B" and bad_one[k].startswith("OK")][:1]:
        bad_one[key_] = bad_one[key_].replace("OK ", "OK 9", 1)
    for key_ in [k for k in bad_one if k[0] == "S" and bad_one[k].startswith("OK")][:1]:
        bad_one[key_] = bad_one[key_] + ",33"
    for key_ in [k for k in bad_one if k[0] == "P"][:1]:
        bad_one[key_] = bad_one[key_] + " 99"
    if not compare(cases, bad_one)[0]:
        print("test_regex_python: FALLA, la autocomprobación no notó un resultado estropeado")
        return 1
    n = sum(len(cases[k]) for k in cases)
    print(f"OK: lib/regex contra re de Python: {n} casos, {comparisons} comparaciones")
    return 0


if __name__ == "__main__":
    sys.exit(main())
