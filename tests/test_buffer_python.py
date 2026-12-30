"""lib/buffer (el texto de un editor) contra un modelo de referencia escrito en Python.

    python3 tests/test_buffer_python.py            (SCAR_TEST_SEED=n para otra)

Python inventa un texto y una larga lista de pasos al azar (escribir, pegar, Enter con sangría,
Tab, Retroceso, Supr, movimientos con y sin Mayús, por palabras, por páginas, seleccionar, deshacer,
rehacer, buscar, reemplazar) y los escribe en cases.json; tests/buffer_python.scar los aplica con
lib/buffer y escribe el estado después de cada uno (texto, cursor, ancla, cuántos pasos hay para
deshacer y rehacer, si está modificado). El modelo de Python hace lo mismo con otra estructura (un
solo texto con posiciones corridas, en vez de una lista de líneas) y los estados tienen que ser
iguales, paso por paso. Además:

  - los colores (buffer.char_classes) de líneas de código de verdad (las de los .scar del repositorio) y
    de líneas armadas para los bordes (comillas sin cerrar, \\ al final, 1..10, 1e-5, nombres con
    tilde), contra otra implementación en Python;
  - una autocomprobación: si se estropea un estado, el comparador lo tiene que notar.
"""

import glob
import json
import os
import random
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

KEYS = set("fn task spawn let mut return if else while for in struct true false and or not Ok Err Result Chan Some None print eprint extern from type own accepts break enum match use export continue".split())
TYPE_NAMES = set("i32 i64 i16 u8 u32 u64 f32 f64 str bool Vec Option Map Result Chan String".split())


def cps(s):
    return ",".join(str(ord(c)) for c in s) if s else "_"


# ---------------------------------------------------------------------------------------------
# El modelo: un texto, y las posiciones como (fila, columna) que se pasan a corrimientos
# ---------------------------------------------------------------------------------------------

def split_at(t):
    return t.replace("\r", "").replace("\t", "    ").split("\n")


CLOSERS = {"(": ")", "[": "]", "{": "}", '"': '"'}


def char_class(ch):
    if ch is None or ch == " ":
        return 0
    o = ord(ch)
    if ch.isascii() and (ch.isalnum() or ch == "_") or o >= 128:
        return 1
    return 2


class Model:
    def __init__(self, t):
        self.L = split_at(t)
        self.f = self.c = self.af = self.ac = self.ideal = 0
        self.dirty = False
        self.type_ = 0
        self.U = []
        self.R = []
        self.pairs = False

    # posiciones <-> corrimientos
    def text_(self):
        return "\n".join(self.L)

    def off(self, f, c):
        return sum(len(x) + 1 for x in self.L[:f]) + c

    def pos(self, o):
        t = self.text_()
        return t.count("\n", 0, o), o - (t.rfind("\n", 0, o) + 1)

    def car(self, f, c):
        l = self.L[f]
        return l[c] if 0 <= c < len(l) else None

    def has_sel(self):
        return (self.af, self.ac) != (self.f, self.c)

    def sel(self):
        a, b = (self.af, self.ac), (self.f, self.c)
        return (a, b) if a <= b else (b, a)

    def sel_off(self):
        (f1, c1), (f2, c2) = self.sel()
        return self.off(f1, c1), self.off(f2, c2)

    # movimientos
    def ir(self, f, c, ext):
        f = max(0, min(f, len(self.L) - 1))
        c = max(0, min(c, len(self.L[f])))
        self.f, self.c = f, c
        if not ext:
            self.af, self.ac = f, c
        self.ideal = c
        self.type_ = 0

    def left(self, ext, pal):
        if self.has_sel() and not ext:
            (f1, c1), _ = self.sel()
            self.ir(f1, c1, False)
            return
        l = self.L[self.f]
        if self.c == 0:
            if self.f > 0:
                self.ir(self.f - 1, len(self.L[self.f - 1]), ext)
        else:
            c = self.c - 1
            if pal:
                while c > 0 and char_class(l[c]) == 0:
                    c -= 1
                k = char_class(l[c])
                while c > 0 and char_class(l[c - 1]) == k:
                    c -= 1
            self.ir(self.f, c, ext)

    def right_side(self, ext, pal):
        if self.has_sel() and not ext:
            _, (f2, c2) = self.sel()
            self.ir(f2, c2, False)
            return
        l = self.L[self.f]
        n = len(l)
        if self.c >= n:
            if self.f < len(self.L) - 1:
                self.ir(self.f + 1, 0, ext)
        else:
            c = self.c + 1
            if pal:
                c = self.c
                while c < n and char_class(l[c]) == 0:
                    c += 1
                if c < n:
                    k = char_class(l[c])
                    while c < n and char_class(l[c]) == k:
                        c += 1
            self.ir(self.f, c, ext)

    def arr(self, ext):
        ideal = self.ideal
        if self.f > 0:
            self.ir(self.f - 1, ideal, ext)
            self.ideal = ideal
        else:
            self.ir(0, 0, ext)

    def abj(self, ext):
        ideal = self.ideal
        if self.f < len(self.L) - 1:
            self.ir(self.f + 1, ideal, ext)
            self.ideal = ideal
        else:
            self.ir(self.f, len(self.L[self.f]), ext)

    def page(self, d, ext):
        ideal = self.ideal
        self.ir(self.f + d, ideal, ext)
        self.ideal = ideal

    def start(self, ext, doc):
        if doc:
            self.ir(0, 0, ext)
        else:
            l = self.L[self.f]
            k = len(l) - len(l.lstrip(" "))
            if self.c == k:
                k = 0
            self.ir(self.f, k, ext)

    def end(self, ext, doc):
        if doc:
            u = len(self.L) - 1
            self.ir(u, len(self.L[u]), ext)
        else:
            self.ir(self.f, len(self.L[self.f]), ext)

    def everything(self):
        u = len(self.L) - 1
        self.ir(0, 0, False)
        self.ir(u, len(self.L[u]), True)

    def word(self):
        l = self.L[self.f]
        n = len(l)
        a = z = self.c
        k = char_class(self.car(self.f, self.c))
        if k == 0 and self.c > 0:
            k = char_class(self.car(self.f, self.c - 1))
            a = z = self.c - 1
        if k != 0:
            while a > 0 and char_class(l[a - 1]) == k:
                a -= 1
            while z < n and char_class(l[z]) == k:
                z += 1
        self.ir(self.f, a, False)
        self.ir(self.f, z, True)

    # editar
    def edit(self, lo, hi, new, type_):
        t = self.text_()
        dele = t[lo:hi]
        if dele == "" and new == "":
            return
        joined = False
        if self.U and self.type_ == type_ and type_ != 0:
            rl, rd, ri = self.U[-1]
            if type_ == 1 and dele == "" and "\n" not in new and rl + len(ri) == lo:
                self.U[-1] = (rl, rd, ri + new)
                joined = True
            if type_ == 2 and ri == "" and "\n" not in rd and "\n" not in dele and rl == hi:
                self.U[-1] = (lo, dele + rd, "")
                joined = True
            if type_ == 3 and ri == "" and "\n" not in rd and "\n" not in dele and rl == lo:
                self.U[-1] = (rl, rd + dele, "")
                joined = True
        if not joined:
            self.U.append((lo, dele, new))
        self.R = []
        self.L = (t[:lo] + new + t[hi:]).split("\n")
        self.f, self.c = self.pos(lo + len(new))
        self.af, self.ac = self.f, self.c
        self.ideal = self.c
        self.type_ = type_
        self.dirty = True

    def insert(self, s):
        lo, hi = self.sel_off()
        self.edit(lo, hi, s, 1)

    def write_(self, s):
        if self.pairs and not self.has_sel() and len(s) == 1 and self.write_pair(s):
            return
        only = self.c >= 4 and not self.has_sel() and all(ch == " " for ch in self.L[self.f][:self.c])
        if s == "}" and only:
            self.edit(self.off(self.f, self.c - 4), self.off(self.f, self.c), "}", 1)
        else:
            self.insert(s)

    def paste(self, s):
        lo, hi = self.sel_off()
        self.edit(lo, hi, s.replace("\r", "").replace("\t", "    "), 0)

    def delete_sel(self):
        lo, hi = self.sel_off()
        self.edit(lo, hi, "", 0)

    def enter(self):
        (f1, c1), (f2, c2) = self.sel()
        lo, hi = self.sel_off()
        l = self.L[f1]
        ind = 0
        while ind < c1 and self.car(f1, ind) == " ":
            ind += 1
        k = c1 - 1
        while k >= 0 and self.car(f1, k) == " ":
            k -= 1
        opens = self.car(f1, k) == "{"
        closes = self.car(f2, c2) == "}"
        if opens and closes:
            self.edit(lo, hi, "\n" + " " * (ind + 4) + "\n" + " " * ind, 0)
            self.ir(f1 + 1, ind + 4, False)
        else:
            self.edit(lo, hi, "\n" + " " * (ind + (4 if opens else 0)), 0)

    def indent_text(self, backward):
        (f1, c1), (f2, c2) = self.sel()
        if c2 == 0 and f2 > f1:
            f2 -= 1
        new = []
        for k in range(f1, f2 + 1):
            l = self.L[k]
            if backward:
                q = 0
                while q < 4 and q < len(l) and l[q] == " ":
                    q += 1
                new.append(l[q:])
            else:
                new.append("    " + l if l else l)
        self.edit(self.off(f1, 0), self.off(f2, len(self.L[f2])), "\n".join(new), 0)
        self.af, self.ac = f1, 0
        self.f, self.c = f2, len(self.L[f2])

    def tab(self, backward):
        if self.has_sel() and self.af != self.f:
            self.indent_text(backward)
        elif backward:
            l = self.L[self.f]
            q = 0
            while q < 4 and q < len(l) and l[q] == " ":
                q += 1
            c = self.c
            self.edit(self.off(self.f, 0), self.off(self.f, q), "", 0)
            self.ir(self.f, max(0, c - q), False)
        else:
            c = self.sel()[0][1]
            self.insert(" " * (4 - c % 4))

    def bs(self, pal):
        if self.pairs and not self.has_sel() and not pal and self.c > 0:
            a, z = self.car(self.f, self.c - 1), self.car(self.f, self.c)
            if a in CLOSERS and z == CLOSERS[a]:
                self.edit(self.off(self.f, self.c - 1), self.off(self.f, self.c + 1), "", 2)
                return
        if self.has_sel():
            self.delete_sel()
        elif self.c > 0:
            if pal:
                f, c = self.f, self.c
                self.left(True, True)
                self.edit(self.off(f, self.c), self.off(f, c), "", 0)
            else:
                self.edit(self.off(self.f, self.c - 1), self.off(self.f, self.c), "", 2)
        elif self.f > 0:
            self.edit(self.off(self.f - 1, len(self.L[self.f - 1])), self.off(self.f, 0), "", 0)

    def dele(self, pal):
        if self.has_sel():
            self.delete_sel()
        else:
            n = len(self.L[self.f])
            if self.c < n:
                if pal:
                    f, c = self.f, self.c
                    self.right_side(True, True)
                    self.edit(self.off(f, c), self.off(f, self.c), "", 0)
                else:
                    self.edit(self.off(self.f, self.c), self.off(self.f, self.c + 1), "", 3)
            elif self.f < len(self.L) - 1:
                self.edit(self.off(self.f, n), self.off(self.f + 1, 0), "", 0)

    # ---- pares, comentar, duplicar, pareja, historial (otra escritura de las reglas de lib/buffer) ----
    def write_pair(self, s):
        sig, ant = self.car(self.f, self.c), self.car(self.f, self.c - 1)
        if s in ')]}"' and sig == s:
            self.ir(self.f, self.c + 1, False)
            return True
        leaves = sig is None or sig in " )]},"
        if s in "([{" and leaves:
            self.insert(s + CLOSERS[s])
            self.ir(self.f, self.c - 1, False)
            return True
        if s == '"' and leaves and char_class(ant) != 1 and ant != '"' and ant != "\\":
            self.insert('""')
            self.ir(self.f, self.c - 1, False)
            return True
        return False

    def sel_lines(self):
        (f1, c1), (f2, c2) = self.sel()
        if c2 == 0 and f2 > f1:
            f2 -= 1
        return f1, f2

    def comment(self):
        f1, f2 = self.sel_lines()
        several = self.has_sel() and self.af != self.f
        full = [l for l in self.L[f1:f2 + 1] if l.strip(" ")]
        if not full:
            return
        indent_ = lambda l: len(l) - len(l.lstrip(" "))
        all_ = all(l.lstrip(" ").startswith("#") for l in full)
        smallest = min(indent_(l) for l in full)
        row, col, old = self.f, self.c, len(self.L[self.f])
        new_list, place = [], 0
        for k in range(f1, f2 + 1):
            l = self.L[k]
            if l.strip(" "):
                i = indent_(l)
                if all_:
                    q = 2 if l[i + 1:i + 2] == " " else 1
                    l2 = l[:i] + l[i + q:]
                    if k == row:
                        place = i
                else:
                    l2 = l[:smallest] + "# " + l[smallest:]
                    if k == row:
                        place = smallest
            else:
                l2 = l
            new_list.append(l2)
        self.edit(self.off(f1, 0), self.off(f2, len(self.L[f2])), "\n".join(new_list), 0)
        if several:
            self.af, self.ac = f1, 0
            self.f, self.c = f2, len(self.L[f2])
            self.ideal = self.c
        else:
            d = len(self.L[row]) - old
            nc = col
            if d > 0 and col >= place:
                nc = col + d
            if d < 0:
                if col >= place - d:
                    nc = col + d
                elif col > place:
                    nc = place
            self.f, self.c, self.af, self.ac, self.ideal = row, nc, row, nc, nc

    def duplicate(self):
        f1, f2 = self.sel_lines()
        n = f2 - f1 + 1
        block = "".join("\n" + l for l in self.L[f1:f2 + 1])
        row, col, af, ac = self.f, self.c, self.af, self.ac
        end = self.off(f2, len(self.L[f2]))
        self.edit(end, end, block, 0)
        self.f, self.c, self.af, self.ac, self.ideal = row + n, col, af + n, ac, col

    def couple(self):
        """Recorre el texto como una lista de (fila, col, carácter) que son código."""
        def is_brace(ch):
            return ch is not None and ch in "()[]{}"
        cl = py_classes(self.L[self.f])
        c0 = None
        for c in (self.c, self.c - 1):
            ch = self.car(self.f, c)
            if is_brace(ch) and cl[c] not in (3, 5):
                c0 = c
                break
        if c0 is None:
            return "P-"
        ch = self.L[self.f][c0]
        forward = ch in "([{"
        pair = {"(": ")", "[": "]", "{": "}", ")": "(", "]": "[", "}": "{"}[ch]
        pos = [(f, c, x) for f, l in enumerate(self.L) for c, (x, k) in enumerate(zip(l, py_classes(l))) if k not in (3, 5)]
        i = pos.index((self.f, c0, ch))
        range_ = pos[i + 1:] if forward else reversed(pos[:i])
        prof = 0
        for f, c, x in range_:
            if x == ch:
                prof += 1
            elif x == pair:
                if prof == 0:
                    return "P%d,%d,%d,%d" % (self.f, c0, f, c)
                prof -= 1
        return "P-"

    def leave_return(self):
        # el texto se guarda, se pone otro, y vuelve con su historial: cursor al principio
        self.f = self.c = self.af = self.ac = self.ideal = 0
        self.dirty = False
        self.type_ = 0

    def apply(self, lo, up_to_len, new, caret_len):
        t = self.text_()
        self.L = (t[:lo] + new + t[lo + up_to_len:]).split("\n")
        self.f, self.c = self.pos(lo + caret_len)
        self.af, self.ac = self.f, self.c
        self.ideal = self.c
        self.type_ = 0
        self.dirty = True

    def undo(self):
        if not self.U:
            return False
        lo, d, i = self.U.pop()
        self.apply(lo, len(i), d, len(d))
        self.R.append((lo, d, i))
        return True

    def redo(self):
        if not self.R:
            return False
        lo, d, i = self.R.pop()
        self.apply(lo, len(d), i, len(i))
        self.U.append((lo, d, i))
        return True

    def search(self, a, forward, sensible):
        m = len(a)
        if m == 0:
            return False
        lower_continue = (lambda s: s) if sensible else (lambda s: s.lower())
        a = lower_continue(a)
        n = len(self.L)
        (f1, c1), (f2, c2) = self.sel()
        if forward:
            for step in range(n + 1):
                f = (f2 + step) % n
                l = lower_continue(self.L[f])
                k = l.find(a, c2 if step == 0 else 0)
                if k >= 0 and (step < n or k < c2):
                    self.af, self.ac, self.f, self.c = f, k, f, k + m
                    self.ideal = self.c
                    self.type_ = 0
                    return True
        else:
            for step in range(n + 1):
                f = (f1 - step + n * 2) % n
                l = lower_continue(self.L[f])
                if step == 0:
                    l = l[:c1]
                k = l.rfind(a)
                if k >= 0 and (step < n or k + m > c1):
                    self.af, self.ac, self.f, self.c = f, k, f, k + m
                    self.ideal = self.c
                    self.type_ = 0
                    return True
        return False

    def replace_(self, a, b):
        if not a:
            return 0
        n = len(self.L)
        how_many = sum(l.count(a) for l in self.L)
        if how_many:
            new = "\n".join(l.replace(a, b) for l in self.L)
            self.edit(0, len(self.text_()), new, 0)
            self.ir(0, 0, False)
        return how_many

    def adjust(self, cols):
        c = max(cols, 8)
        out = []
        for l in self.L:
            if len(l) <= c:
                out.append(l)
            else:
                out.append(l[:c])
                k = c
                while k < len(l):
                    out.append("… " + l[k:k + c - 2])
                    k += c - 2
        self.L = out
        self.f = self.c = self.af = self.ac = self.ideal = 0
        self.type_ = 0
        self.U = []
        self.R = []

    def state(self):
        return " ".join(str(x) for x in (cps(self.text_()), self.f, self.c, self.af, self.ac,
                                         len(self.U), len(self.R), 1 if self.dirty else 0))


def model_step(m, op):
    n = op[0]
    extra = ""
    if n == "ins": m.insert(op[1])
    elif n == "esc": m.write_(op[1])
    elif n == "paste": m.paste(op[1])
    elif n == "enter": m.enter()
    elif n == "tab": m.tab(bool(op[1]))
    elif n == "bs": m.bs(bool(op[1]))
    elif n == "del": m.dele(bool(op[1]))
    elif n == "left": m.left(bool(op[1]), bool(op[2]))
    elif n == "right": m.right_side(bool(op[1]), bool(op[2]))
    elif n == "arr": m.arr(bool(op[1]))
    elif n == "abj": m.abj(bool(op[1]))
    elif n == "ini": m.start(bool(op[1]), bool(op[2]))
    elif n == "end": m.end(bool(op[1]), bool(op[2]))
    elif n == "pag": m.page(op[1], bool(op[2]))
    elif n == "ir": m.ir(op[1], op[2], bool(op[3]))
    elif n == "all": m.everything()
    elif n == "pal": m.word()
    elif n == "aj": m.adjust(op[1])
    elif n == "undo": extra = " U1" if m.undo() else " U0"
    elif n == "redo": extra = " U1" if m.redo() else " U0"
    elif n == "find": extra = " B1" if m.search(op[1], bool(op[2]), bool(op[3])) else " B0"
    elif n == "replace": extra = " R%d" % m.replace_(op[1], op[2])
    elif n == "pairs": m.pairs = bool(op[1])
    elif n == "com":
        m.ir(op[1], op[2], False)
        m.comment()
    elif n == "ctx":
        m.pairs = True
        m.insert(op[1])
        m.ir(m.f, m.c - op[2], False)
        m.write_(op[3])
    elif n == "deshist":
        # deshacer, cambiar de pestaña y volver, rehacer: lo de rehacer tiene que sobrevivir al cambio
        m.undo()
        m.leave_return()
        extra = " U1" if m.redo() else " U0"
    elif n == "dup": m.duplicate()
    elif n == "par":
        m.ir(op[1], op[2], False)
        extra = " " + m.couple()
    elif n == "hist": m.leave_return()
    elif n == "sel":
        (f1, c1), (f2, c2) = m.sel()
        lo, hi = m.sel_off()
        extra = " S" + cps(m.text_()[lo:hi])
    return m.state() + extra


# ---------------------------------------------------------------------------------------------
# Colores: otra implementación
# ---------------------------------------------------------------------------------------------

def letter(ch):
    return ch.isascii() and (ch.isalpha() or ch == "_") or ord(ch) >= 128


def py_classes(s):
    r = [0] * len(s)
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "#":
            for j in range(i, n):
                r[j] = 5
            break
        if ch == '"':
            j = i + 1
            while j < n:
                if s[j] == "\\" and j + 1 < n:
                    j += 2
                elif s[j] == '"':
                    j += 1
                    break
                else:
                    j += 1
            for k in range(i, min(j, n)):
                r[k] = 3
            i = j
        elif letter(ch):
            j = i
            while j < n and (letter(s[j]) or s[j] in "0123456789"):
                j += 1
            w = s[i:j]
            if w in KEYS:
                cl = 1
            elif w in TYPE_NAMES or ("A" <= ch <= "Z"):
                cl = 2
            else:
                k = j
                while k < n and s[k] == " ":
                    k += 1
                cl = 6 if k < n and s[k] == "(" else 0
            for k in range(i, j):
                r[k] = cl
            i = j
        elif ch == "0" and i + 1 < n and s[i + 1] in "xX":
            # un hexadecimal (0xFF)
            j = i + 2
            while j < n and s[j] in "0123456789abcdefABCDEF":
                j += 1
            for k in range(i, j):
                r[k] = 4
            i = j
        elif ch in "0123456789":
            j = i
            while j < n and s[j] in "0123456789":
                j += 1
            if j + 1 < n and s[j] == "." and s[j + 1] in "0123456789":
                j += 1
                while j < n and s[j] in "0123456789":
                    j += 1
            if j < n and s[j] in "eE":
                k = j + 1
                if k < n and s[k] in "+-":
                    k += 1
                if k < n and s[k] in "0123456789":
                    j = k
                    while j < n and s[j] in "0123456789":
                        j += 1
            for k in range(i, j):
                r[k] = 4
            i = j
        else:
            i += 1
    return r


# ---------------------------------------------------------------------------------------------
# Casos al azar
# ---------------------------------------------------------------------------------------------

KEYWORD_NAMES = ["fn", "main", "let", "x", "yy", "foo_bar", "return", "{", "}", "(", ")", "=", "+", "1", "42", "\"hola\"",
            "#nota", "if", "else", "ñandú", "é", "α", "Vec", "i32", "->", "..", ";", ",", "  ", " ", "Á",
            "0xFF", "0x", "0Xab", "0x1g", "u32", "u64", "i16", "f32", "0", "x"]
CARES = list("abcxyz ABCÁñé12_{}()=+-#\"") + ["α", "😀", " ", " "]


def random_text(rng, lines_=None):
    n = rng.randint(1, 8) if lines_ is None else lines_
    out = []
    for _ in range(n):
        ind = " " * rng.choice([0, 0, 2, 4, 4, 8])
        out.append(ind + " ".join(rng.choice(KEYWORD_NAMES) for _ in range(rng.randint(0, 6))))
    return "\n".join(out)


def random_step(rng, m):
    """Un paso, mirando el estado del modelo para que haya posiciones y búsquedas que calcen."""
    r = rng.random()
    b = lambda p=0.3: 1 if rng.random() < p else 0
    if r < 0.14:
        # lo nuevo: pares, comentar, duplicar, la llave pareja, el historial por pestaña
        q = rng.random()
        if q < 0.08:
            return ["pairs", b(0.7)]
        if q < 0.45:
            return ["esc", rng.choice(list('([{)]}"') + ["x", " "])]
        if q < 0.52:
            # un contexto armado a propósito alrededor del cursor, y una tecla de par
            ctx = rng.choice(['",', '""', "a", '"', ",", ")", "\\", 'x"', " ", "(", "", "]"])
            return ["ctx", ctx, rng.randint(0, len(ctx)), rng.choice(list('([{)]}"'))]
        if q < 0.60:
            # el cursor en una línea al azar, cerca de su sangría (los bordes de "# ")
            f = rng.randrange(len(m.L))
            l = m.L[f]
            ind = len(l) - len(l.lstrip(" "))
            return ["com", f, max(0, ind + rng.choice([-1, 0, 1, 2, 3, 4]))]
        if q < 0.72:
            return ["dup"]
        if q < 0.92:
            # el cursor sobre (o justo después de) una llave al azar del texto, también de las que están
            # dentro de textos o comentarios
            braces = [(f, c) for f, l in enumerate(m.L) for c, ch in enumerate(l) if ch in "()[]{}"]
            if braces and rng.random() < 0.9:
                f, c = rng.choice(braces)
                return ["par", f, c + rng.choice([0, 0, 1])]
            return ["par", m.f, m.c]
        if rng.random() < 0.5:
            return ["hist"]
        return ["deshist"]
    r = rng.random()
    if r < 0.20:
        if rng.random() < 0.4:
            return ["esc", rng.choice(["}", "}", "}", "a", "{"])]
        return ["ins", "".join(rng.choice(CARES) for _ in range(rng.randint(1, 4)))]
    if r < 0.24:
        return ["paste", "\n".join(" " * rng.choice([0, 1, 4]) + rng.choice(KEYWORD_NAMES) + rng.choice(["", "\t", "\r"])
                                  for _ in range(rng.randint(1, 4)))]
    if r < 0.30:
        return ["enter"]
    if r < 0.34:
        return ["tab", b()]
    if r < 0.40:
        return ["bs", b(0.15)]
    if r < 0.44:
        return ["del", b(0.15)]
    if r < 0.50:
        return ["left", b(), b()]
    if r < 0.56:
        return ["right", b(), b()]
    if r < 0.60:
        return ["arr", b()]
    if r < 0.64:
        return ["abj", b()]
    if r < 0.67:
        return ["ini", b(), b(0.2)]
    if r < 0.70:
        return ["end", b(), b(0.2)]
    if r < 0.72:
        return ["pag", rng.choice([-5, -3, 3, 5, 40, -40]), b()]
    if r < 0.77:
        return ["ir", rng.randint(-1, len(m.L) + 1), rng.randint(-1, 20), b(0.5)]
    if r < 0.78:
        return ["all"]
    if r < 0.79:
        return ["pal"]
    if r < 0.80:
        return ["aj", rng.choice([0, 5, 8, 9, 12, 30])]
    if r < 0.86:
        return ["undo"]
    if r < 0.90:
        return ["redo"]
    if r < 0.96:
        t = m.text_()
        if t and rng.random() < 0.7:
            i = rng.randrange(len(t))
            frag = t[i:i + rng.randint(1, 3)].replace("\n", "")
        else:
            frag = rng.choice(["a", "x", "É", "é", "fn", "{", "zz"])
        if not frag:
            frag = "a"
        return ["find", frag, b(0.7), b(0.5)]
    if r < 0.98:
        return ["replace", rng.choice(["a", "x", "é", "fn", " "]), rng.choice(["", "AA", "ñé", "  "])]
    return ["sel"]


def code_lines(rng):
    all_ = []
    for f in sorted(glob.glob(os.path.join(ROOT_DIR, "examples", "*.scar")))[:400] + sorted(glob.glob(os.path.join(ROOT_DIR, "lib", "*.scar"))):
        try:
            all_ += open(f, encoding="utf-8").read().split("\n")
        except (OSError, UnicodeDecodeError):
            pass
    sel = [l for l in rng.sample(all_, min(500, len(all_))) if len(l) < 200]
    sel += ['"sin cerrar', 'x = "a\\', 'x = "a\\"b" # c', "for i in 0..10 {", "let y = 1e-5 + 2.5E+3 + 1e", "let z = 1.x + 3.",
            "fn ñandú(a: i32) -> Vec<str> {", "   foo (1) + bar(2) + Baz(3)", "#", "", "\"", "\\", "1..2", "0x1F", "é1 é(", "a#b\"c\"",
            "let mut s = \"é\\\"#\" # fin", "Ok(1) Err(\"x\") Some(None)"]
    return sel


def random_cases(rng):
    ini = random_text(rng)
    m = Model(ini)
    ops = []
    for _ in range(3000):
        op = random_step(rng, m)
        ops.append(op)
        model_step(m, op)
    # los textos van como puntos de código
    codif = []
    for op in ops:
        o = list(op)
        if o[0] == "ctx":
            o[1], o[3] = cps(o[1]), cps(o[3])
        if o[0] in ("ins", "paste", "esc"):
            o[1] = cps(o[1])
        if o[0] == "find":
            o[1] = cps(o[1])
        if o[0] == "replace":
            o[1], o[2] = cps(o[1]), cps(o[2])
        codif.append(o)
    # la llave pareja sobre código de verdad: un archivo del repo y cada una de sus llaves
    code = open(os.path.join(ROOT_DIR, "lib", "buffer.scar"), encoding="utf-8").read()
    mc = Model(code)
    braces = [[f, c] for f, l in enumerate(mc.L) for c, ch in enumerate(l) if ch in "()[]{}"]
    braces = rng.sample(braces, min(600, len(braces)))
    return {"ini": cps(ini), "ops": codif, "classes": [cps(l) for l in code_lines(rng)],
            "code": cps(code), "brackets": braces}, ini, ops, code_lines


def expected_(ini, ops):
    m = Model(ini)
    return [model_step(m, op) for op in ops]


def read_(output):
    got = {}
    for line_ in output.splitlines():
        p = line_.split(" ", 2)
        if len(p) == 3 and p[0] in ("E", "C", "P") and p[1].isdigit():
            got[(p[0], int(p[1]))] = p[2]
    return got


def compare(esp_e, esp_c, got, esp_p=()):
    errors_ = []
    for k, v in enumerate(esp_p):
        g = got.get(("P", k))
        if g != v:
            errors_.append(f"pareja {k}: lib={g!r} python={v!r}")
    for k, v in enumerate(esp_e):
        g = got.get(("E", k))
        if g != v:
            errors_.append(f"paso {k}: lib={g!r}\n          python={v!r}")
    for k, v in enumerate(esp_c):
        g = got.get(("C", k))
        if g != v:
            errors_.append(f"classes {k}: lib={g!r} python={v!r}")
    return errors_


def main():
    rng = random.Random(int(os.environ.get("SCAR_TEST_SEED", "20")))
    cases, ini, ops, _ = random_cases(rng)
    esp_e = expected_(ini, ops)
    mc = Model("".join(chr(int(x)) for x in cases["code"].split(",")))
    esp_p = []
    for f, c in cases["brackets"]:
        mc.ir(f, c, False)
        esp_p.append(mc.couple())
    if sum(1 for x in esp_p if x != "P-") < len(esp_p) * 0.75:
        print("test_buffer_python: FALLA, en el código de verdad casi ninguna llave tiene pareja (¿el modelo?)")
        return 1
    esp_c = []
    for c in cases["classes"]:
        line_ = "".join(chr(int(x)) for x in c.split(",")) if c != "_" else ""
        esp_c.append(",".join(str(x) for x in py_classes(line_)))
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "cases.json"), "w") as f:
            json.dump(cases, f)
        binary = os.path.join(tmp, "b")
        b = subprocess.run([sys.executable, "cli.py", "build", "tests/buffer_python.scar", "-o", binary],
                           cwd=ROOT_DIR, capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr)
            print("test_buffer_python: FALLA, no compila")
            return 1
        r = subprocess.run([binary], cwd=tmp, capture_output=True, text=True, timeout=900)
    if r.returncode != 0 or "ERROR" in r.stdout:
        print(r.stdout[-2000:] + r.stderr)
        print("test_buffer_python: FALLA, el programa terminó con", r.returncode)
        return 1
    got = read_(r.stdout)
    errors_ = compare(esp_e, esp_c, got, esp_p)
    if errors_:
        print("\n".join(errors_[:12]))
        print(f"test_buffer_python: FALLA ({len(errors_)} diferencias)")
        return 1
    for et in ("E", "C", "P"):
        bad_one = dict(got)
        key_ = next(k for k in bad_one if k[0] == et)
        bad_one[key_] = bad_one[key_] + "9"
        if not compare(esp_e, esp_c, bad_one, esp_p):
            print(f"test_buffer_python: FALLA, la autocomprobación no notó un resultado estropeado ({et})")
            return 1
    print(f"OK: lib/buffer contra el modelo de Python: {len(ops)} pasos, {len(esp_c)} líneas coloreadas, "
          f"{len(esp_p)} llaves con su pareja en código de verdad")
    return 0


if __name__ == "__main__":
    sys.exit(main())
