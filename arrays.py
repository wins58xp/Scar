"""Arreglos de largo fijo: `Array<f32, 6>`.

Un Array es un struct más: esta pasada corre justo después de las constantes (type_checker.check),
calcula cada largo y convierte cada tipo `Array<T, N>` distinto en un struct propio, sin campos, que
se llama como se escribe (`Array<f32, 6>`, un nombre que ningún programa puede declarar). El struct
lleva en `array` el tipo del elemento y el largo. Desde ahí se mueve, se presta, se copia y se guarda
con las reglas de cualquier struct: no hay ninguna regla de memoria nueva. Lo único propio de un
arreglo es lo que un struct no tiene: `v[i]`, `v[i] = x`, `v.len()`, `for`, y cómo se arma
(`[a, b, c]` o `array_new()`).

El tope de tamaño (MAX_VALUE_BYTES) sale de la pila: un Array vive entero en ella, y el código que
corre sin revisarla (el runtime, las copias que arma un Vec o un canal) tiene SCAR_STACK_MARGIN,
64 KB (native/runtime/stack.c). Con 16 KB por valor entran las copias que hace una de esas funciones.
"""
from i18n import tr
from parser import EnumDecl, Node, NumLit, StructDecl
from types_ import ARRAY_MARK, SCALAR_TYPES, TypeAnn, array_type_name

MAX_VALUE_BYTES = 16 * 1024
SCALAR_BYTES = {"i8": 1, "u8": 1, "bool": 1, "i16": 2, "i32": 4, "u32": 4, "f32": 4, "i64": 8, "u64": 8, "f64": 8}
_SKIP = ("line", "col", "source_file")


def _aligned(n, a):
    return (n + a - 1) // a * a


def value_layout(ty, fields_of, array_of, variants_of=lambda name: None, _open=()):
    """(bytes, alineación, si lleva un Array adentro) de un valor de tipo `ty` en C. Lo que vive en
    otro lado (un str, un Vec, un tipo recursivo) cuenta por su cabecera."""
    if ty.name in SCALAR_BYTES:
        return SCALAR_BYTES[ty.name], SCALAR_BYTES[ty.name], False
    if ty.name in _open:
        return 8, 8, False
    inside = _open + (ty.name,)
    arr = array_of(ty.name)
    if arr is not None:
        size, align, _ = value_layout(arr[0], fields_of, array_of, variants_of, inside)
        return size * arr[1], align, True

    def together(kinds):
        size, align, has = 0, 1, False
        for t in kinds:
            s, a, h = value_layout(t, fields_of, array_of, variants_of, inside)
            size, align, has = _aligned(size, a) + s, max(align, a), has or h
        return _aligned(size, align), align, has

    fields = fields_of(ty.name)
    if fields is not None:
        return together(fields)
    variants = variants_of(ty.name)
    if ty.name in ("Option", "Result") and variants is None:
        variants = [ty.args]
    if variants is not None:
        parts = [together(v) for v in variants] or [(0, 1, False)]
        align = max(4, *(p[1] for p in parts))
        return _aligned(align + max(p[0] for p in parts), align), align, any(p[2] for p in parts)
    return 16, 8, False


def too_big_text(name, size):
    return tr(f"'{name}' takes {size} bytes and an Array lives on the stack, where a value has at most "
              f"{MAX_VALUE_BYTES}: use a Vec",
              f"'{name}' ocupa {size} bytes y un Array vive en la pila, donde un valor tiene como máximo "
              f"{MAX_VALUE_BYTES}: usa un Vec")


def lower_arrays(program):
    """Convierte los `Array<T, N>` del programa en structs. Devuelve la lista de errores."""
    return _Lowering(program).run()


class _Lowering:
    def __init__(self, program):
        self.program = program
        self.structs = {it.name: it for it in program.items if isinstance(it, StructDecl)}
        self.enums = {it.name: it for it in program.items if isinstance(it, EnumDecl)}
        self.lengths = {d.name: d.value for d in getattr(program, "constants", None) or ()}
        self.made = {}
        self.errors = []
        self.said = set()

    def fail(self, en, es, node):
        from type_checker import TypeError_
        where = (getattr(node, "line", None), getattr(node, "col", None), getattr(node, "source_file", None))
        if (en, where) not in self.said:
            self.said.add((en, where))
            self.errors.append(TypeError_(tr(en, es), *where))

    def run(self):
        for it in list(self.program.items):
            if isinstance(it, (StructDecl, EnumDecl)) and it.name == ARRAY_MARK:
                self.fail("'Array' is a type of the language: a struct or an enum cannot have that name",
                          "'Array' es un tipo del lenguaje: un struct o un enum no puede llamarse así", it)
        if self.errors:
            return self.errors
        for it in self.program.items:
            self._walk(it, it, tuple(getattr(it, "type_params", None) or ()), set())
        if self.made:
            self.program.items = list(self.made.values()) + self.program.items
            self._check_sizes()
        return sorted(self.errors, key=lambda e: (e.source_file or "", e.line or 0))

    def _walk(self, root, node, params, seen):
        stack = [(root, node)]
        while stack:
            x, at = stack.pop()
            if isinstance(x, TypeAnn):
                if id(x) not in seen:
                    seen.add(id(x))
                    self._type(x, at, params)
                    stack.extend((a, at) for a in x.args)
            elif isinstance(x, Node):
                if id(x) in seen:
                    continue
                seen.add(id(x))
                here = x if x.line is not None else at
                stack.extend((v, here) for k, v in vars(x).items() if k not in _SKIP)
            elif isinstance(x, dict):
                stack.extend((v, at) for v in x.values())
            elif isinstance(x, (list, tuple)):
                stack.extend((v, at) for v in x)

    def _type(self, ty, at, params):
        if ty.name != ARRAY_MARK:
            for a in ty.args:
                if not isinstance(a.name, str):
                    self.fail(f"a type goes inside {ty.name}<...>, not the number {a.name}",
                              f"adentro de {ty.name}<...> va un tipo, no el número {a.name}", at)
                    a.name = "i32"
            return
        elem, n = (ty.args + [None, None])[:2]
        length = None
        if len(ty.args) != 2 or not isinstance(elem.name, str) or n.args:
            self.fail("an Array says what it holds and how many: Array<f32, 6>",
                      "un Array dice qué guarda y cuántos: Array<f32, 6>", at)
        else:
            length = self._length(n, at)
            if length is not None and not self._elem_ok(elem, at, params):
                length = None
        if length is None:
            # ya hay un error: el tipo queda en algo que las demás pasadas conocen
            ty.name, ty.args = "i32", []
            return
        name = array_type_name(elem, length)
        if name not in self.made:
            decl = StructDecl(name, [])
            decl.array = (TypeAnn(elem.name), length)
            self.made[name] = decl
            size = value_layout(TypeAnn(name), self._fields, self._array)[0]
            if size > MAX_VALUE_BYTES:
                from type_checker import TypeError_
                self.errors.append(TypeError_(too_big_text(name, size), at.line, at.col, at.source_file))
        ty.name, ty.args = name, []

    def _length(self, n, at):
        v = n.name
        if isinstance(v, str):
            lit = self.lengths.get(v)
            if not (isinstance(lit, NumLit) and isinstance(lit.value, int)):
                if v in self.lengths:
                    self.fail(f"the length of an Array is an integer greater than 0, and the constant '{v}' is not",
                              f"el largo de un Array es un entero mayor que 0, y la constante '{v}' no lo es", at)
                else:
                    self.fail(f"the length of an Array is a number or a constant, and '{v}' is neither",
                              f"el largo de un Array es un número o una constante, y '{v}' no es ninguno", at)
                return None
            v = lit.value
        if not isinstance(v, int) or v < 1:
            self.fail(f"the length of an Array is an integer greater than 0, not {v}",
                      f"el largo de un Array es un entero mayor que 0, no {v}", at)
            return None
        return v

    def _elem_ok(self, elem, at, params):
        if elem.name in SCALAR_TYPES and not elem.args:
            return True
        if elem.name in params:
            self.fail(f"an Array of '{elem.name}' inside something generic does not exist yet: write its type "
                      f"(Array<f32, 4>)",
                      f"un Array de '{elem.name}' adentro de algo genérico todavía no existe: escribe su tipo "
                      f"(Array<f32, 4>)", at)
            return False
        decl = self.structs.get(elem.name)
        if (decl is not None and not elem.args and not decl.type_params and decl.fields
                and all(t.name in SCALAR_TYPES for _, t in decl.fields)):
            return True
        if decl is None and elem.name not in self.enums and elem.name[:1].isupper() and not elem.args \
                and elem.name not in ("Vec", "Map", "Option", "Result", "Chan", "Shared", "File", "Socket", "Gpu"):
            self.fail(f"unknown type: '{elem.name}'", f"tipo desconocido: '{elem.name}'", at)
            return False
        self.fail(f"for now an Array holds numbers, bool or structs with only numbers and bool, not {elem!r}: use a Vec",
                  f"por ahora un Array guarda números, bool o structs con solo números y bool, no {elem!r}: usa un Vec",
                  at)
        return False

    # -- tamaño --
    def _fields(self, name):
        d = self.structs.get(name)
        return None if d is None else [t for _, t in d.fields]

    def _array(self, name):
        d = self.made.get(name)
        return None if d is None else d.array

    def _variants(self, name):
        d = self.enums.get(name)
        return None if d is None else [v.types for v in d.variants]

    def _check_sizes(self):
        """Un struct o un enum con arreglos adentro también vive entero en la pila."""
        for it in list(self.structs.values()) + list(self.enums.values()):
            if it.type_params:
                continue     # cada instancia, en el generador de C
            size, _, has = value_layout(TypeAnn(it.name), self._fields, self._array, self._variants)
            if has and size > MAX_VALUE_BYTES and not self.errors:
                self.fail(*_both(it.name, size), it)


def _both(name, size):
    return (f"'{name}' takes {size} bytes with the Arrays it holds, and a value has at most {MAX_VALUE_BYTES} "
            f"on the stack: use a Vec for the big ones",
            f"'{name}' ocupa {size} bytes con los Array que lleva, y un valor tiene como máximo {MAX_VALUE_BYTES} "
            f"en la pila: usa un Vec para los grandes")
