"""Módulos de SCAR: `use "gui"`.

Un programa trae un módulo con `use "ruta"` al principio del archivo y usa lo
que el módulo declara con su nombre adelante: `gui.button(ui, "Sumar")`,
`gui.Ventana`, `gui.Rojo` en un `match`. El nombre del módulo es la última parte
de la ruta (`use "comun/json"` trae `json.`).

Dónde se busca `use "x"`: primero `x.scar` al lado del archivo que lo pide, y
si no está, en `lib/` de SCAR (la carpeta de este archivo): la librería que
viene con el lenguaje.

Reglas:
  - Todo lo que declara un módulo se ve desde afuera, salvo lo que empieza con
    `_` (`gui._medir` es un error; lo controla el parser).
  - Un módulo ve lo suyo y lo de los módulos que él mismo trae; nunca lo de
    quien lo usa (un nombre que no es del módulo ni un builtin se lee como del
    módulo, y el checker dice que no existe: "gui.dibujar").
  - Cada módulo se carga una sola vez aunque lo pidan varios; un ciclo (`a`
    trae a `b` y `b` a `a`) es un error que muestra el ciclo.
  - Dos módulos distintos no pueden llamarse igual en un mismo programa.
  - Una variable, un parámetro o una fn no pueden llamarse como un módulo que
    el archivo trae (`gui.x` sería ambiguo).

Cómo funciona: antes del checker, cada módulo se lee y sus nombres pasan a
llevar el prefijo (`button` -> `gui.button`), adentro de él también; después todo
se junta en UN programa. El checker, el intérprete y el codegen reciben un
programa como cualquier otro, así que la paridad entre los dos backends no
depende de nada nuevo. Cada nodo que viene de un módulo lleva `archivo`: los
errores dicen en qué archivo están. Las `extern fn` y los `extern type` no se
prefijan (son nombres de C); si dos archivos declaran la misma, tiene que ser
idéntica, y queda una sola.
"""
from i18n import tr
import os

from lexer import LexError
from parser import (
    Block, Call, ConstDecl, EnumDecl, ExternFnDecl, ExternLibDecl, ExternTypeDecl, FnDecl,
    ForStmt, Ident, LetStmt, MatchExpr, Node, ParseError, Pattern, Program,
    StructDecl, StructLit, WhileLetStmt, parse,
)
from types_ import ARRAY_MARK, FN_MARK, COMP_MARK, GPU_MARK, GPUVEC_MARK, PRIMITIVE_NAMES, TypeAnn

SCAR_ROOT = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(SCAR_ROOT, "lib")

# Tipos del lenguaje (no se prefijan en un módulo).
LANGUAGE_TYPES = frozenset(PRIMITIVE_NAMES) | {
    "Option", "Result", "Task", "Chan", "Vec", "Map", "Pipe", "File", "Socket",
    "Listener", FN_MARK, ARRAY_MARK,
    # sin esto, un `tt: Shared` dentro de un módulo pasaba a ser un tipo
    # del módulo (modu.Shared) y t.get() quedaba como i32 (ajedrez-scar)
    COMP_MARK,
    # la Gpu y sus GpuVec (lo mismo: el agente los usa desde ia/modelo/)
    GPU_MARK, GPUVEC_MARK,
}
# Las variantes de Option y Result: nombres del lenguaje (Paso 7b), que no se
# prefijan en un módulo, ni en un patrón ni en una expresión.
LANGUAGE_VARIANTS = frozenset({"Some", "None", "Ok", "Err"})
_LANGUAGE_PATTERNS = {"_"} | LANGUAGE_VARIANTS


class ModuleError(Exception):
    """Un `use` que no se puede resolver (no existe, ciclo, nombre repetido)
    o un nombre que choca con un módulo. Se muestra como un error de sintaxis,
    con el archivo y la línea donde está."""

    def __init__(self, msg, file=None, line=None, col=None):
        self.msg = msg
        self.source_file = file
        self.line = line
        self.col = col
        super().__init__(tr(f"{msg} (line {line})",
            f"{msg} (línea {line})") if line else msg)


class FileError(ModuleError):
    """Un archivo que no se puede leer o escribir (no existe, es una carpeta, sin permiso).
    No es un error de sintaxis: se muestra como ERROR, sin línea (error_messages.load_label)."""
    about_file = True


def file_error(path, e, file=None):
    """El FileError de un OSError `e` al abrir `path`, con la ruta completa: quien corre `scar`
    en otra carpeta ve en cuál buscó."""
    full = os.path.abspath(path)
    if isinstance(e, FileNotFoundError):
        msg = tr(f"the file does not exist: {full}", f"no existe el archivo: {full}")
        if not path.endswith(".scar") and os.path.isfile(path + ".scar"):
            name = os.path.basename(path)
            msg += tr(f" (there is a {name}.scar)", f" (hay un {name}.scar)")
    elif isinstance(e, IsADirectoryError) or os.path.isdir(path):
        msg = tr(f"it is a folder, not a file: {full}", f"es una carpeta, no un archivo: {full}")
    elif isinstance(e, PermissionError):
        msg = tr(f"no permission to open it: {full}", f"sin permiso para abrirlo: {full}")
    else:
        msg = tr(f"cannot open it ({e.strerror}): {full}", f"no se puede abrir ({e.strerror}): {full}")
    return FileError(msg, file)


def read_source(path, file=None):
    """El texto de un .scar. Un archivo que no se puede leer o un byte que no es
    UTF-8 daban un traceback de Python; son un error que dice qué pasa (y la línea)."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise file_error(path, e, file) from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as e:
        line = raw.count(b"\n", 0, e.start) + 1
        col = e.start - (raw.rfind(b"\n", 0, e.start) + 1) + 1
        raise ModuleError(
            tr(f"the file is not valid UTF-8: byte 0x{raw[e.start]:02x} on line {line} "
            f"(save it as UTF-8)",
                f"el archivo no es UTF-8 válido: byte 0x{raw[e.start]:02x} en la línea {line} "
            f"(guárdalo como UTF-8)"), file, line, col)


def load_program(path, text=None):
    """El programa de `ruta` con todos sus módulos resueltos y juntos. `texto`
    reemplaza el contenido del archivo (el editor manda lo que no se guardó).
    Puede lanzar LexError / ParseError (con `archivo` si el error está en un
    módulo) o ErrorDeModulo."""
    path = os.path.abspath(path)
    if text is None:
        text = read_source(path)
    main = parse(text)
    if main.uses:
        main = _Loader(path).load_program(main)
    main.main_file = path    # el archivo de un panic, si la sentencia no es de un módulo
    return main


class _Loader:
    def __init__(self, path_main):
        self.main_file = path_main
        self.loaded = {}       # ruta absoluta -> items ya prefijados
        self.name_of = {}      # nombre del módulo -> ruta absoluta
        self.in_progress = []       # pila de rutas (para ver ciclos)
        self.items = []          # items de los módulos, en orden de carga

    def load_program(self, main):
        self.in_progress.append(self.main_file)
        self._fetch_uses(main.uses, self.main_file, None)
        self.in_progress.pop()
        _check_module_names(main, {u.name_str for u in main.uses}, None)
        items = _dedupe(self.items + main.items)
        prog = Program(items)
        prog.line, prog.col = main.line, main.col
        return prog

    def _resolve(self, on_use, start_from, file_use):
        base = os.path.dirname(start_from)
        candidates = [os.path.join(base, on_use.route + ".scar"), os.path.join(LIB_DIR, on_use.route + ".scar")]
        for c in candidates:
            if os.path.isfile(c):
                return os.path.abspath(c)
        where = tr(f"{base} and in {LIB_DIR}", f"{base} y en {LIB_DIR}")
        import old_names
        raise ModuleError(
            tr(f"module '{on_use.route}' not found: looked for {on_use.route}.scar in {where}",
                f"no encontré el módulo '{on_use.route}': busqué {on_use.route}.scar en {where}")
            + old_names.library_hint(on_use.route),
            file_use, on_use.line, on_use.col)

    def _fetch_uses(self, uses, start_from, file_use):
        for on_use in uses:
            path = self._resolve(on_use, start_from, file_use)
            other = self.name_of.get(on_use.name_str)
            if other is not None and other != path:
                raise ModuleError(
                    tr(f"two different modules are named '{on_use.name_str}' in this program "
                    f"({_visible(other)} and {_visible(path)})",
                        f"dos módulos distintos se llaman '{on_use.name_str}' en este programa "
                    f"({_visible(other)} y {_visible(path)})"),
                    file_use, on_use.line, on_use.col)
            self.name_of[on_use.name_str] = path
            if path == self.main_file and start_from == self.main_file:
                # el programa se pide a sí mismo directo; antes que el ciclo: "fecha -> fecha" no explica nada. El
                # caso típico es un programa que se llama como un módulo de
                # lib/ (fecha.scar con use "fecha"): se encuentra a sí mismo
                # primero, porque lo de al lado del archivo va antes que lib/.
                from_lib = os.path.join(LIB_DIR, on_use.route + ".scar")
                if os.path.isfile(from_lib):
                    msg = (tr(f"the program brings itself with use \"{on_use.route}\": it has the same "
                           f"name as the module {on_use.route} in lib/, and what is next to "
                           f"the program is looked up first. Rename the file",
                        f"el programa se trae a sí mismo con use \"{on_use.route}\": se llama "
                           f"igual que el módulo {on_use.route} de lib/, y lo que está al lado "
                           f"del programa se busca primero. Cambia el nombre del archivo"))
                else:
                    msg = tr(f"the program brings itself with use \"{on_use.route}\"",
                        f"el programa se trae a sí mismo con use \"{on_use.route}\"")
                raise ModuleError(msg, file_use, on_use.line, on_use.col)
            if path in self.in_progress:
                cycle = self.in_progress[self.in_progress.index(path):] + [path]
                raise ModuleError(
                    tr("module cycle: ",
                        "ciclo de módulos: ") + " -> ".join(_short_name(r) for r in cycle),
                    file_use, on_use.line, on_use.col)
            if path in self.loaded:
                continue
            self._load_module(path, on_use.name_str)

    def _load_module(self, path, name):
        visible = _visible(path)
        text = read_source(path, visible)
        try:
            prog = parse(text)
        except (LexError, ParseError) as e:
            e.source_file = visible
            raise
        _mark_file(prog, visible)
        self.in_progress.append(path)
        self._fetch_uses(prog.uses, path, visible)
        self.in_progress.pop()
        for it in prog.items:
            if isinstance(it, FnDecl) and it.name == "main":
                raise ModuleError(
                    tr(f"the module '{name}' has an fn main: a module is not a program",
                        f"el módulo '{name}' tiene una fn main: un módulo no es un programa"),
                    visible, it.line, it.col)
        _check_module_names(prog, {u.name_str for u in prog.uses}, visible)
        _Prefixer(name, prog).apply_prefix()
        self.loaded[path] = prog.items
        self.items.extend(prog.items)


def _visible(path):
    """La ruta como la muestran los errores: relativa a donde se corre si
    queda adentro, si no completa."""
    rel = os.path.relpath(path)
    return path if rel.startswith("..") else rel


def _short_name(path):
    return os.path.splitext(os.path.basename(path))[0]


def _mark_file(node, file):
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, Node):
            n.source_file = file
            stack.extend(v for k, v in vars(n).items() if k not in ("line", "col", "source_file"))
        elif isinstance(n, (list, tuple)):
            stack.extend(n)
        elif isinstance(n, dict):
            stack.extend(n.values())


def _dedupe(items):
    """Las `extern lib`, `extern type` y `extern fn` que dos archivos declaran
    igual quedan una vez; si difieren, es un error."""
    seen = {}
    output = []
    for it in items:
        if isinstance(it, ExternLibDecl):
            key = ("lib", it.library)
            signature = it.link_mode
        elif isinstance(it, ExternTypeDecl):
            key = ("type", it.name)
            signature = None
        elif isinstance(it, ExternFnDecl):
            key = ("fn", it.name)
            signature = (it.abi, it.library, repr(it.return_type),
                     tuple((repr(p.type_ann), getattr(p, "consumes", False)) for p in it.params))
        else:
            output.append(it)
            continue
        if key in seen:
            if seen[key] != signature:
                what = {"lib": "extern lib", "type": "extern type", "fn": "extern fn"}[key[0]]
                raise ModuleError(
                    tr(f"'{what} {key[1]}' is declared differently in two files of the program",
                        f"'{what} {key[1]}' está declarada distinta en dos archivos del programa"),
                    getattr(it, "source_file", None), it.line, it.col)
            continue
        seen[key] = signature
        output.append(it)
    return output


def _check_module_names(prog, modules, file):
    """Nada declarado en el archivo puede llamarse como un módulo que trae."""
    if not modules:
        return

    def clashes(name, node):
        if name in modules:
            raise ModuleError(
                tr(f"'{name}' is the name of a module this file brings with use: "
                f"choose another name",
                    f"'{name}' es el nombre de un módulo que este archivo trae con use: "
                f"elige otro nombre"), file, getattr(node, "line", None), getattr(node, "col", None))

    stack = list(prog.items)
    while stack:
        n = stack.pop()
        if isinstance(n, (FnDecl, StructDecl, EnumDecl, ExternFnDecl, ExternTypeDecl, ConstDecl)):
            clashes(n.name, n)
        if isinstance(n, FnDecl):
            for p in n.params:
                clashes(p.name, p)
        elif isinstance(n, LetStmt):
            clashes(n.name, n)
        elif isinstance(n, ForStmt):
            clashes(n.var, n)
        elif isinstance(n, WhileLetStmt) and isinstance(n.pattern, str):
            clashes(n.pattern, n)
        elif isinstance(n, Pattern) and n.binds:
            for b in n.binds:
                clashes(b.name, b)
        if isinstance(n, Node):
            stack.extend(v for k, v in vars(n).items() if k not in ("line", "col", "source_file"))
        elif isinstance(n, (list, tuple)):
            stack.extend(n)
        elif isinstance(n, dict):
            stack.extend(n.values())


class _Prefixer:
    """Pone el prefijo del módulo (`gui.`) a todo lo que el módulo declara y a
    cada referencia a eso adentro del módulo. Una referencia que no es una
    variable local, un builtin, una extern fn ni algo de otro módulo
    (`otro.x`) es del módulo: si no existe, el checker lo dice con el nombre
    completo."""

    def __init__(self, name, prog):
        from type_checker import BUILTIN_NAMES
        self.p = name + "."
        self.builtins = BUILTIN_NAMES
        self.prog = prog
        self.externs = {it.name for it in prog.items if isinstance(it, ExternFnDecl)}
        self.external_types = {it.name for it in prog.items if isinstance(it, ExternTypeDecl)}
        self.scopes = []
        self.param_types_list = set()
        self.seen_set = set()      # id() de los TypeAnn ya prefijados (pueden estar compartidos)

    def _prefix(self, name):
        return self.p + name

    def apply_prefix(self):
        for it in self.prog.items:
            self.param_types_list = set(getattr(it, "type_params", None) or [])
            if isinstance(it, StructDecl):
                it.name = self._prefix(it.name)
                for _, t in it.fields:
                    self.rename_type(t)
            elif isinstance(it, EnumDecl):
                it.name = self._prefix(it.name)
                for v in it.variants:
                    v.name = self._prefix(v.name)
                    for t in v.types:
                        self.rename_type(t)
            elif isinstance(it, ConstDecl):
                it.name = self._prefix(it.name)
                self.rename_type(it.declared_type)     # `Array<i32, LADO>`
                self.rename_node(it.expr)
            elif isinstance(it, FnDecl):
                it.name = self._prefix(it.name)
                if getattr(it, "method_of", None) is not None:
                    # a method of an impl (Paso 6c.3): `Punto.largo` is now
                    # `geo.Punto.largo`, the method `largo` of the type `geo.Punto`
                    it.method_of = self._prefix(it.method_of)
                self.rename_type(it.return_type)
                for t in it.accepts:
                    self.rename_type(t)
                self.scopes = [set()]
                for p in it.params:
                    self.rename_type(p.type_ann)
                    self.scopes[-1].add(p.name)
                self.rename_block(it.body, fresh=False)
                self.scopes = []
            elif isinstance(it, ExternFnDecl):
                for p in it.params:
                    self.rename_type(p.type_ann)
                self.rename_type(it.return_type)
            self.param_types_list = set()

    # -- nombres --
    def _is_local(self, name):
        return any(name in s for s in self.scopes)

    def _of_module(self, name, of_value=True):
        """¿`nombre` (una referencia) se lee como algo de este módulo?"""
        if "." in name:
            return False                       # de otro módulo, ya calificado
        if of_value and self._is_local(name):
            return False
        return name not in self.builtins and name not in self.externs and name not in LANGUAGE_VARIANTS

    def rename_type(self, t):
        if not isinstance(t, TypeAnn) or id(t) in self.seen_set:
            return
        self.seen_set.add(id(t))
        n = t.name
        if not isinstance(n, str):
            return      # el largo de un Array<T, 6>
        if ("." not in n and n not in LANGUAGE_TYPES and n not in self.external_types
                and n not in self.param_types_list):
            t.name = self._prefix(n)
        for a in t.args:
            self.rename_type(a)

    # -- recorrido --
    def rename_block(self, b, fresh=True):
        if fresh:
            self.scopes.append(set())
        for st in b.stmts:
            self.rename_node(st)
        if fresh:
            self.scopes.pop()

    def rename_node(self, n):
        if isinstance(n, Block):
            self.rename_block(n)
        elif isinstance(n, LetStmt):
            self.rename_node(n.expr)               # `let x = x + 1` lee la x de afuera
            self.rename_type(n.declared_type)
            self.scopes[-1].add(n.name)
        elif isinstance(n, ForStmt):
            self.rename_node(n.start)
            self.rename_node(n.end)
            self.scopes.append({n.var})
            self.rename_block(n.body)
            self.scopes.pop()
        elif isinstance(n, WhileLetStmt):
            self.rename_node(n.expr)
            self.scopes.append({n.pattern} if isinstance(n.pattern, str) else set())
            if not isinstance(n.pattern, str):
                self.rename_node(n.pattern)
            self.rename_block(n.body)
            self.scopes.pop()
        elif isinstance(n, MatchExpr):
            self.rename_node(n.scrutinee)
            for arm in n.arms:
                pat = arm.pattern
                if pat.name not in _LANGUAGE_PATTERNS and "." not in pat.name:
                    pat.name = self._prefix(pat.name)
                self.scopes.append({b.name for b in (pat.binds or [])})
                self.rename_node(arm.body)
                self.scopes.pop()
        elif isinstance(n, Ident):
            if self._of_module(n.name):
                n.name = self._prefix(n.name)
        elif isinstance(n, Call):
            if isinstance(n.callee, Ident):
                if self._of_module(n.callee.name):
                    n.callee.name = self._prefix(n.callee.name)
            else:
                self.rename_node(n.callee)
            for a in n.args:
                self.rename_node(a)
        elif isinstance(n, StructLit):
            if "." not in n.name:
                n.name = self._prefix(n.name)
            for v in n.fields.values():
                self.rename_node(v)
        elif isinstance(n, Node):
            for k, v in vars(n).items():
                if k in ("line", "col", "source_file"):
                    continue
                self._value(v)

    def _value(self, v):
        if isinstance(v, TypeAnn):
            self.rename_type(v)
        elif isinstance(v, Node):
            self.rename_node(v)
        elif isinstance(v, (list, tuple)):
            for x in v:
                self._value(x)
        elif isinstance(v, dict):
            for x in v.values():
                self._value(x)
