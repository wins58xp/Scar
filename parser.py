"""Parser recursivo descendente para SCAR. Produce un AST de dicts/nodos simples."""

from i18n import tr
import copy

from lexer import tokenize, Token
from types_ import TypeAnn, FN_MARK, CHAN_MARK, VEC_MARK, MAP_MARK, T_I32


class ParseError(Exception):
    def __init__(self, msg, line=None, col=None):
        super().__init__(msg)
        self.line = line
        self.col = col


# ---- Nodos AST (clases simples, sin librerías externas) ----

class Node:
    # Ubicación de origen de este nodo en el source
    # .scar. `line`/`col` son 1-based, igual que Token (ver lexer.py), y
    # valen None si el nodo nunca pasó por `.at()` (nodos construidos a mano
    # en tests, por ejemplo). Atributos de clase como default para no tener
    # que tocar los ~30 `__init__` de las subclases de abajo -- `.at()` los
    # pisa por instancia después de construir el nodo.
    line = None
    col = None
    # Módulos: el archivo de donde viene el nodo, si no es el
    # programa principal (lo pone modulos.cargar; los errores lo muestran).
    source_file = None
    # El checker lo pone en True en una expresión i32 usada donde
    # se espera f64 (ver TypeChecker._compatible); el intérprete la convierte.
    promote_f64 = False
    # Lo mismo para un i32 usado donde se espera i64; el intérprete lo
    # marca como i64 (para que una cuenta posterior desborde en 64 bits).
    promote_i64 = False
    # Una ampliación que no pierde nada y no tiene marca propia (u8 -> i32, i64,
    # f32, f64): el nombre del tipo al que se amplía, o None (type_checker._compatible)
    promote_to = None
    # El checker anota el tipo entero ("i32"/"i64") de un literal y de
    # cada cuenta entera (BinOp, '-' unario), y el valor de un `-N` plegado.
    int_type = None
    math_f32 = False   # Call de sqrt, sin, ... con f32: da un f32 (types_.MATH_F32)
    # El intérprete guarda acá, la primera vez que evalúa el nodo, la función
    # que lo evalúa (o lo ejecuta, si es una sentencia) con su ampliación de tipo
    # ya resuelta (Interpreter._resolver_eval). Las marcas de arriba las pone el
    # checker antes de correr y no cambian, así que se resuelve una sola vez.
    _ev = None
    folded_literal = None
    # El tipo de una constante (constants.py), en el literal que la reemplaza: es el suyo y no se
    # adapta al que tiene al lado, a diferencia de un número escrito.
    const_ty = None
    # Un literal usado como f32 (`let x: f32 = 0.5`, `x * 2.0` con x: f32):
    # el checker guarda acá su valor ya redondeado a f32 (types_.literal_f32).
    # En un '-' unario, que su literal es f32.
    lit_f32 = None
    # En un loop, las variables de afuera que su cuerpo mueve (una
    # lista de nodos Ident; ver TypeChecker._check_vuelta_siguiente).
    moves_from_outside = ()

    def at(self, tok):
        """Marca este nodo con la posición de `tok` (un Token, ver lexer.py).
        Se llama en el sitio de construcción, no en __init__, para no tener
        que agregar line/col como parámetro a cada constructor. Devuelve
        self para poder encadenar: `return FnDecl(...).at(start_tok)`."""
        self.line = tok.line
        self.col = tok.col
        return self

    def __repr__(self):
        fields = ", ".join(f"{k}={v!r}" for k, v in self.__dict__.items())
        return f"{type(self).__name__}({fields})"


class Program(Node):
    def __init__(self, items, uses=None):
        self.items = items
        # Módulos: los `use "ruta"` del principio del archivo, que
        # resuelve modulos.cargar (antes del checker). Un Program armado con
        # parse() suelto los trae sin resolver.
        self.uses = uses or []


class UseDecl(Node):
    """`use "gui"` / `use "comun/json"`: trae el módulo; sus nombres se usan
    con el prefijo `gui.` (la última parte de la ruta)."""
    def __init__(self, path, name): self.route = path; self.name_str = name

class ConstDecl(Node):
    """`const LADO: i32 = 8`: un valor con nombre que se conoce al compilar. constants.py lo
    calcula y cambia sus usos por el valor; nunca llega al checker ni a los backends."""
    def __init__(self, name, expr, declared_type=None):
        self.name = name; self.expr = expr; self.declared_type = declared_type

    is_table = False   # una tabla ya calculada (constants.py): se queda en program.items

class StructDecl(Node):
    def __init__(self, name, fields, type_params=None, type_bounds=None):
        # fields: lista de (nombre, TypeAnn)
        # type_params: lista de str, ej. ["T"] para struct Foo<T> { ... }
        self.name = name; self.fields = fields
        self.type_params = type_params or []
        # Dict nombre -> nombre del bound, ej.
        # {"T": "Numeric"} para struct Foo<T: Numeric> { ... }. Vacío para
        # 'struct Foo<T>' sin bound. El checker lo usa para saber qué
        # operaciones admite T (ver _type_param_bound_ops).
        self.type_bounds = type_bounds or {}

    # (tipo del elemento, largo) si es un `Array<T, N>` (arrays.py); None en un struct del programa
    array = None

class FnDecl(Node):
    is_gpu = False   # `gpu fn`
    lent_params = frozenset()   # de una task: los que en algún spawn llegan prestados (lend.mark)
    mut_params = frozenset()    # de ellos, los que en algún spawn son un pedazo para escribir
    def __init__(self, name, params, body, is_task=False, return_type=None, accepts=None, type_params=None, type_bounds=None):
        self.name = name; self.params = params; self.body = body
        self.is_task = is_task; self.return_type = return_type
        # Lista de str, ej. ["T"] para fn bar<T>(...).
        # Igual que StructDecl.type_params -- [] para toda
        # fn/task que no use la cláusula.
        self.type_params = type_params or []
        # Gemelo de StructDecl.type_bounds (ver ahí),
        # ej. {"T": "Numeric"} para 'fn sumar<T: Numeric>(...)'. Vacío por
        # defecto.
        self.type_bounds = type_bounds or {}
        # Lista de TypeAnn (siempre
        # Chan<T>, validado en type_checker._check_fn) que esta 'task'
        # declara aceptar por inyección en runtime -- ver 'accepts' en
        # lexer.py y parse_fn de más abajo. [] para toda 'fn'/'task' que
        # no use la cláusula (el 100% del código existente): opt-in,
        # ninguna garantía estática de hoy cambia si esto queda vacío.
        self.accepts = accepts or []

class Param(Node):
    def __init__(self, name, type_ann=None, consumes=False):
        self.name = name; self.type_ann = type_ann
        # `consumes` (FFI): True solo si el parámetro se declaró
        # como `own T` en una firma `extern fn` -- ver ExternTypeDecl y
        # parse_extern_fn. Para Param normal (fn/task) siempre False, no
        # se parsea 'own' ahí. Marca que esta llamada TOMA POSESIÓN del
        # handle FFI (lo mueve, ver _move_if_needed en type_checker.py) en
        # vez de solo pedirlo prestado por la duración de la llamada.
        self.consumes = consumes

class ExternFnDecl(Node):
    """Declaración FFI: `extern "C" fn nombre(params) -> T from "lib"`.
    Sin cuerpo -- nunca se parsea un Block para esto, es solo una firma.
    `abi` es el string literal después de 'extern' (hoy solo se acepta "C",
    validado en el type checker; el parser solo guarda el string tal cual
    llegó). `library` es opcional (`from "m"` -> -lm al
    linkear); None significa "ya linkeado por defecto" (ej. libc)."""
    def __init__(self, name, params, return_type=None, abi="C", library=None):
        self.name = name; self.params = params; self.return_type = return_type
        self.abi = abi; self.library = library

class ExternLibDecl(Node):
    """`extern lib "nombre" in_process`: las extern fn de esa
    librería corren dentro del proceso de SCAR, con la guardia de señales
    (un crash en C se vuelve panic), en vez de en el proceso worker aislado
    que se usa por defecto. Hace falta para una librería que
    recibe un callback o un struct por valor (el pipe del worker no los
    puede llevar), o para una que se llama miles de veces por segundo (una
    GUI: cada llamada por el pipe cuesta decenas de microsegundos). `modo`
    es hoy siempre "in_process"."""
    def __init__(self, library, mode="in_process"):
        self.library = library; self.link_mode = mode

class ExternTypeDecl(Node):
    """FFI, ownership en la frontera: `extern type Nombre`.

    Declara un tipo opaco respaldado por un `void*` de C -- un handle que
    viene de una librería C (un stream de compresión, un handle de driver,
    etc.), NUNCA un struct de SCAR. A diferencia de struct/Vec/Map, este
    tipo:
      - no se registra como dueño de ninguna Region,
      - nunca participa del _free()/_emit_owner_frees sintetizado,
      - se mueve como cualquier tipo no-Copy (TypeAnn.is_copy() ya da
        False para nombres no primitivos, sin cambios ahí), y
      - solo se mueve EXPLÍCITAMENTE al pasarlo a un parámetro `own T` de
        una `extern fn` (ver Param.consumes) -- pasarlo a un parámetro sin
        `own` es un préstamo por la duración de la llamada, la variable
        sigue viva después.
    Sin cuerpo, sin campos, sin biblioteca propia (la biblioteca se declara
    por cada `extern fn` que opera sobre este tipo, con `from "lib"`)."""
    def __init__(self, name):
        self.name = name

class EnumDecl(Node):
    """`enum Forma { Circulo(f64)  Rect(f64, f64)  Nada }`.
    `variants` es una lista de EnumVariant. Es un tipo propio en todas las
    capas (2.7, opción B): enum_match.bajar_enums lo valida, le agrega una fn
    constructora por variante (que arma el valor con EnumNuevo) y baja cada
    match a probar la variante (EnumTag) y leer sus datos (EnumDato)."""
    def __init__(self, name, variants, type_params=None, type_bounds=None):
        self.name = name
        self.variants = variants
        # pieza 3 de la 2.7: `enum Arbol<T> { ... }`, como StructDecl.type_params
        self.type_params = type_params or []
        self.type_bounds = type_bounds or {}

class EnumVariant(Node):
    def __init__(self, name, types): self.name = name; self.types = types

class NoValue(Node):
    """El valor de una variable que nace sin valor: el temporal de un if o un match que da algo
    que no tiene un valor cualquiera que escribir (una Gpu, un File, una Task...). Solo lo
    arman if_expr y enum_match; cada rama le da uno o se va de la fn, así que nunca se lee."""
    def __init__(self, type_ann): self.type_ann = type_ann


class EnumNew(Node):
    """Un valor del enum `enum`, de la variante número `indice` (`variante`), con
    los datos `args`. Solo lo arma enum_match, en el cuerpo de la fn
    constructora de cada variante (`Rect(w, h)` es una llamada a esa fn)."""
    def __init__(self, enum, variant, index, args):
        self.enum = enum; self.variant = variant; self.index_pos = index; self.args = args

    @property
    def expr(self):
        """El dato de una variante con uno solo (`Some(x)`: x), como el `.expr`
        de los nodos viejos (Paso 7a)."""
        return self.args[0] if len(self.args) == 1 else None

    @expr.setter
    def expr(self, v):
        self.args[0] = v

def variant_name(e):
    """"Some", "None", "Ok" o "Err" si `e` arma esa variante del preludio; si no,
    None."""
    if type(e) is EnumNew and e.enum in ("Option", "Result"):
        return e.variant
    return None


def is_variant(e, *names) -> bool:
    return variant_name(e) in names


def is_enum_new(e) -> bool:
    return type(e) is EnumNew


class EnumTag(Node):
    """El número de la variante de `valor` (un lugar, de tipo `enum`). Solo lo
    arma enum_match, en la condición de un brazo de match."""
    def __init__(self, value, enum): self.value_ref = value; self.enum = enum

class EnumPayload(Node):
    """El dato número `j` de `valor` (un lugar, de tipo `enum`), que es de la
    variante `variante` (número `indice`). Solo lo arma enum_match, en las
    ligaduras de un brazo, donde ya se sabe que `valor` es de esa variante."""
    def __init__(self, value, enum, variant, index, j):
        self.value_ref = value; self.enum = enum; self.variant = variant
        self.index_pos = index; self.j = j

class MatchExpr(Node):
    """`match x { Circulo(r) => ...  Nada => ...  _ => ... }`.
    `es_sentencia` es True cuando el match es una sentencia (sus brazos pueden
    ser bloques); si no, da un valor. enum_match.bajar_enums lo baja a una
    cadena de if/else; nunca llega al checker ni a los backends."""
    def __init__(self, scrutinee, arms, is_statement=False):
        self.scrutinee = scrutinee; self.arms = arms; self.is_statement = is_statement

class MatchArm(Node):
    """Un brazo: `pattern => body`. body es un Block o una expresión."""
    def __init__(self, pattern, body): self.pattern = pattern; self.body = body

class Pattern(Node):
    """`_` (name='_', binds=None), `Nada` (binds=None) o `Rect(w, _)` (binds:
    lista de Ident; un '_' no liga nada)."""
    def __init__(self, name, binds): self.name = name; self.binds = binds

class Block(Node):
    def __init__(self, stmts): self.stmts = stmts

# Statements
class LetStmt(Node):
    def __init__(self, name, expr, mutable=False, declared_type=None):
        self.name = name; self.expr = expr; self.mutable = mutable
        self.declared_type = declared_type

class ReturnStmt(Node):
    def __init__(self, expr): self.expr = expr

class BreakStmt(Node):
    """`break`: sale del loop más interno (while, while let o for).
    El checker rechaza un break fuera de un loop."""
    def __init__(self): pass

class ContinueStmt(Node):
    """`continue`: salta a la vuelta siguiente del loop más interno. No llega
    al checker ni a los backends: continuar.bajar lo reescribe con if (ver
    ahí). Fuera de un loop, el checker lo rechaza."""
    def __init__(self): pass

class ExprStmt(Node):
    def __init__(self, expr): self.expr = expr

class IfStmt(Node):
    def __init__(self, cond, then_block, else_block): self.cond = cond; self.then_block = then_block; self.else_block = else_block

class LendStmt(IfStmt):
    """`lend a, mut b.px { ... }` (lend.py): adentro, a y b son de solo lectura y los `spawn` los prestan; `mut b.px`
    se presta para escribir, de a pedazos que no se pisan. Al salir se
    espera a las tareas del bloque. Es un `if true` con algo más: lo que mira sentencias (qué se mueve,
    qué está vivo, qué se suelta) lo trata como a un bloque cualquiera."""
    serial = 0   # cuál es: lo que dice un spawn de sus pedazos (lend.mark)
    def __init__(self, lent_vars, mut_places, body):
        super().__init__(BoolLit(True), body, None)
        self.lent_vars = lent_vars     # [Ident], también la variable de cada `mut`: el resto de ella se lee
        self.mut_places = mut_places   # [Ident, FieldAccess o IndexExpr]

class WhileStmt(Node):
    def __init__(self, cond, body): self.cond = cond; self.body = body

class WhileLetStmt(Node):
    def __init__(self, pattern, expr, body): self.pattern = pattern; self.expr = expr; self.body = body

class ForStmt(Node):
    def __init__(self, var, start, end, body): self.var = var; self.start = start; self.end = end; self.body = body

class AssignStmt(Node):
    def __init__(self, target, expr): self.target = target; self.expr = expr

# Expressions
class NumLit(Node):
    written = None   # cómo se escribió, si no es el decimal de su valor (0xFF)

    def __init__(self, value): self.value = value

class StrLit(Node):
    def __init__(self, value): self.value = value

class BoolLit(Node):
    def __init__(self, value): self.value = value

class Ident(Node):
    def __init__(self, name): self.name = name

class ConstTable(Ident):
    """El nombre de una tabla constante (`const V: Array<i32, 4> = [...]`) donde solo se la lee: `V[i]`,
    `V.len()`, `for x in V`. Lo pone constants.py; en cualquier otro lugar la tabla ya es su `[...]`."""

class BinOp(Node):
    def __init__(self, op, left, right): self.op = op; self.left = left; self.right = right

class UnaryOp(Node):
    def __init__(self, op, expr): self.op = op; self.expr = expr

class Call(Node):
    def __init__(self, callee, args): self.callee = callee; self.args = args

class MethodCall(Node):
    def __init__(self, obj, method, args): self.obj = obj; self.method = method; self.args = args

class FieldAccess(Node):
    def __init__(self, obj, field): self.obj = obj; self.field = field

class IndexExpr(Node):
    """s[i] o v[i]: indexado por posición, sobre un str (el carácter i, como
    otro str) o un Vec de números o bool (el elemento i). Fuera de rango es panic en runtime (intérprete/backend C),
    no un tipo Option/Result -- misma familia que un acceso a campo
    inexistente, no un caso "esperable" que el programa deba manejar.
    `v[i] = x` no llega acá: el parser lo baja a `v.set(i, x)`."""
    def __init__(self, obj, index): self.obj = obj; self.index = index

class SliceExpr(Node):
    """v[a..b]: el pedazo de un Vec de números que va de a (incluido) a b (sin
    incluir), sin copiarlo. Por ahora solo
    se usa con .sum(), .dot() y .accumulate(): `w[a..b].dot(x)`,
    `x.dot(w[a..b])`, `w[a..b].accumulate(x, k)`. Fuera
    de rango (o a > b) es panic, como v[i]."""
    def __init__(self, obj, start_from, until): self.obj = obj; self.from_pos = start_from; self.to_pos = until

class StructLit(Node):
    def __init__(self, name, fields): self.name = name; self.fields = fields

class ArrayLit(Node):
    """[a, b, c]: un Vec nuevo con esos elementos, en ese orden. Es azúcar: equivale a `vec_new()` + un
    `push` por elemento. El checker deja en `tipo_elem` el tipo de los
    elementos (el de la anotación si la hay, si no el del primero)."""
    def __init__(self, elems): self.elems = elems

class IfExpr(Node):
    """`if c { ... a } else { ... b }` en posición de expresión: da el valor de la última expresión de la rama
    que corre. El `else` es obligatorio; `else if` deja en else_block un
    Block con un solo ExprStmt(IfExpr). El checker deja en `tipo_if` el tipo
    del valor, y if_expr.bajar lo baja a una variable temporal + un IfStmt
    (como enum_match con el match): los backends nunca lo ven."""
    def __init__(self, cond, then_block, else_block):
        self.cond = cond; self.then_block = then_block; self.else_block = else_block

class SpawnExpr(Node):
    lent = frozenset()   # los argumentos que se prestan (lend.mark)
    pieces = {}          # de ellos, los pedazos de algo prestado con `mut`: índice -> el serial de su lend
    in_lend = False      # adentro de un `lend`, que la espera al terminar
    alone = False        # `spawn f()` como sentencia: nadie se queda con su manija
    def __init__(self, call): self.call = call

class TryExpr(Node):
    def __init__(self, expr): self.expr = expr

class PrintExpr(Node):
    # `print(...)` writes to the normal output; `eprint(...)` (to_stderr) to
    # standard error, with the same format. It is the same node: one path.
    def __init__(self, args, to_stderr=False):
        self.args = args
        self.to_stderr = to_stderr


# Un archivo que termina antes de cerrar algo (típico mientras se
# escribe) decía "expresión inesperada eof:None".
def _early_eof(line):
    return tr(f"the file ends too early, on line {line}: something is left "
              f"unclosed (a '}}', a ')') or the last line is unfinished",
              f"el archivo termina antes de tiempo, en línea {line}: falta "
              f"cerrar algo (una '}}', un ')') o terminar la última línea")



def _token_text(kind, value):
    """Una pieza del programa como la lee una persona, para un error de sintaxis."""
    if kind == "id":
        return tr(f"the name '{value}'", f"el nombre '{value}'") if value else tr("a name", "un nombre")
    if kind == "num":
        return tr(f"the number {value}", f"el número {value}") if value is not None else tr("a number", "un número")
    if kind == "str":
        return tr("a text in quotes", "un texto entre comillas")
    return f"'{value}'" if value is not None else kind

class Parser:
    def __init__(self, tokens, prelude=False):
        self.toks = tokens
        self.pos = 0
        # Only when reading the prelude (prelude.py): `Option`, `Result`, `Some`,
        # `None`, `Ok` and `Err` are still keywords of the language, and there
        # they are read as the names of the enum and of its variants.
        self.prelude = prelude
        # Ver GRAMMAR.md §6.2: cuando es True, PrimaryExpr no intenta leer un
        # identificador en mayúscula seguido de '{' como literal de struct.
        # Se activa solo mientras se parsea la condición de if/while/for (donde
        # el '{' que sigue casi siempre es el del cuerpo del bloque, no el de
        # un struct), y se desactiva apenas se entra a paréntesis o argumentos
        # de una llamada, donde un struct literal vuelve a ser inequívoco.
        self.no_struct_literal = False
        self.modules_list = set()  # nombres de los módulos traídos con `use`

    def parse_cond_expr(self):
        prev = self.no_struct_literal
        self.no_struct_literal = True
        try:
            return self.parse_expr()
        finally:
            self.no_struct_literal = prev

    def peek(self, offset=0):
        # Mirar más allá del final devuelve el eof (el último token).
        # `_corrimiento_adelante` mira dos tokens: con un archivo cortado
        # justo después de una expresión (`print(1)` y nada más, típico
        # mientras se escribe), peek(1) se pasaba de la lista y el parser
        # reventaba con un IndexError de Python en vez de un error de SCAR
        # (y el LSP se quedaba sin diagnóstico).
        i = self.pos + offset
        if i >= len(self.toks):
            return self.toks[-1]
        return self.toks[i]

    def advance(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def check(self, kind, value=None):
        t = self.peek()
        if t.kind != kind:
            return False
        if value is not None and t.value != value:
            return False
        return True

    def match(self, kind, value=None):
        if self.check(kind, value):
            return self.advance()
        return None

    def expect(self, kind, value=None):
        if self.check(kind, value):
            return self.advance()
        t = self.peek()
        if t.kind == "eof":
            raise ParseError(_early_eof(t.line), t.line, t.col)
        if kind == "id" and t.kind == "kw":
            raise ParseError(
                tr(f"'{t.value}' is a word of the language and cannot be a name: choose another "
                   f"(for example '{t.value}_') on line {t.line}",
                   f"'{t.value}' es una palabra del lenguaje y no puede ser un nombre: elige otro "
                   f"(por ejemplo '{t.value}_') en línea {t.line}"),
                t.line, t.col,
            )
        raise ParseError(
            tr(f"expected {_token_text(kind, value)} but found {_token_text(t.kind, t.value)} on line {t.line}",
                f"esperaba {_token_text(kind, value)} pero encontré {_token_text(t.kind, t.value)} en línea {t.line}"),
            t.line, t.col,
        )

    # ---- Programa ----
    def parse_program(self):
        start_tok = self.peek()
        uses = []
        while self.check("kw", "use"):
            uses.append(self.parse_use())
        items = []
        while not self.check("eof"):
            if self.check("kw", "use"):
                t = self.peek()
                raise ParseError(
                    tr(f"'use' goes at the top of the file, before any declaration, "
                    f"on line {t.line}",
                        f"'use' va al principio del archivo, antes de cualquier declaración, "
                    f"en línea {t.line}"), t.line, t.col)
            if self.check("kw", "impl"):
                items.extend(self.parse_impl())
                continue
            items.append(self.parse_item())
        return Program(items, uses).at(start_tok)

    def parse_impl(self):
        """`impl Tipo<T> { fn m(self, ...) -> R { ... } ... }` (Pieza 5, Paso
        6c.3): the methods of a struct or an enum. Each one is an ordinary fn
        named `Tipo.m` whose first parameter is `self: Tipo<T>`, with the T of the
        impl (and its own, if it has any). `x.m(a)` is the call `Tipo.m(x, a)`:
        the checker turns it into that call once it knows the type of x, so the
        interpreter and the C only see fns."""
        start_tok = self.expect("kw", "impl")
        type_tok = self.peek()
        type_name = self._expect_enum_name().value
        type_params = []
        type_bounds = {}
        if self.match("sym", "<"):
            self._parse_type_param(type_params, type_bounds)
            while self.match("sym", ","):
                self._parse_type_param(type_params, type_bounds)
            self.expect("sym", ">")
        self_type = TypeAnn(type_name, [TypeAnn(t) for t in type_params])
        self.expect("sym", "{")
        methods = []
        while not self.check("sym", "}"):
            t = self.peek()
            if not self.check("kw", "fn"):
                raise ParseError(
                    tr(f"inside 'impl {type_name}' go only its methods (fn name(self, ...)), "
                    f"not {t.kind}:{t.value!r}, on line {t.line}",
                        f"dentro de 'impl {type_name}' van solo sus métodos (fn nombre(self, ...)), "
                    f"no {t.kind}:{t.value!r}, en línea {t.line}"), t.line, t.col)
            decl = self.parse_fn(is_task=False)
            if not decl.params or decl.params[0].name != "self" or decl.params[0].type_ann is not None:
                raise ParseError(
                    tr(f"the method '{decl.name}' of '{type_name}' starts with 'self' (without a type: "
                    f"it is the {type_name} the method is called on), on line {t.line}",
                        f"el método '{decl.name}' de '{type_name}' empieza con 'self' (sin tipo: "
                    f"es el {type_name} sobre el que se llama), en línea {t.line}"), t.line, t.col)
            clash = [p for p in decl.type_params if p in type_params]
            if clash:
                raise ParseError(
                    tr(f"the method '{decl.name}' repeats the type parameter '{clash[0]}' of "
                    f"'impl {type_name}', on line {t.line}",
                        f"el método '{decl.name}' repite el parámetro de tipo '{clash[0]}' de "
                    f"'impl {type_name}', en línea {t.line}"), t.line, t.col)
            decl.params[0].type_ann = copy.deepcopy(self_type).at(type_tok) \
                if hasattr(self_type, "at") else copy.deepcopy(self_type)
            decl.method_of = type_name
            decl.method_name = decl.name
            decl.name = f"{type_name}.{decl.name}"
            decl.type_params = list(type_params) + list(decl.type_params)
            decl.type_bounds = {**type_bounds, **decl.type_bounds}
            methods.append(decl)
        self.expect("sym", "}")
        if not methods:
            raise ParseError(
                tr(f"'impl {type_name}' has no methods, on line {start_tok.line}",
                    f"'impl {type_name}' no tiene métodos, en línea {start_tok.line}"),
                start_tok.line, start_tok.col)
        return methods

    def parse_use(self):
        """Módulos: `use "gui"`. El nombre del módulo es la última parte de la
        ruta, y tiene que poder escribirse como nombre (`gui.button`)."""
        start_tok = self.expect("kw", "use")
        t = self.peek()
        if t.kind != "str":
            raise ParseError(
                tr(f"after 'use' comes the module path in quotes (use \"gui\"), "
                f"on line {t.line}",
                    f"después de 'use' va la ruta del módulo entre comillas (use \"gui\"), "
                f"en línea {t.line}"), t.line, t.col)
        self.advance()
        path = t.value
        name = path.rstrip("/").split("/")[-1]
        if name.endswith(".scar"):
            raise ParseError(
                tr(f"the 'use' path goes without '.scar' (use \"{path[:-5]}\"), on line {t.line}",
                    f"la ruta de 'use' va sin '.scar' (use \"{path[:-5]}\"), en línea {t.line}"),
                t.line, t.col)
        if not name or not (name[0].isalpha() or name[0] == "_") \
                or not all(c.isalnum() or c == "_" for c in name):
            raise ParseError(
                tr(f"the module '{path}' does not work as a name: the last part of the path is "
                f"written in front of what it brings (gui.button), so it can only have "
                f"letters, digits and '_', on line {t.line}",
                    f"el módulo '{path}' no sirve como nombre: la última parte de la ruta se "
                f"escribe delante de lo que trae (gui.button), así que solo puede tener "
                f"letras, dígitos y '_', en línea {t.line}"), t.line, t.col)
        if name in self.modules_list:
            raise ParseError(
                tr(f"two 'use' bring a module named '{name}', on line {t.line}",
                    f"dos 'use' traen un módulo llamado '{name}', en línea {t.line}"), t.line, t.col)
        self.modules_list.add(name)
        return UseDecl(path, name).at(start_tok)

    def _module_name(self, first, tok):
        """`gui.button`: si `primero` es un módulo traído con `use` y sigue
        `.nombre`, consume el resto y devuelve "gui.button". Lo privado (con `_`
        adelante) no se puede usar desde afuera."""
        if first not in self.modules_list or not self.check("sym", "."):
            return None
        self.advance()
        t = self.peek()
        if t.kind != "id":
            raise ParseError(
                tr(f"after '{first}.' comes a name from the module, on line {t.line}",
                    f"después de '{first}.' va un nombre del módulo, en línea {t.line}"), t.line, t.col)
        self.advance()
        if t.value.startswith("_"):
            raise ParseError(
                tr(f"'{first}.{t.value}' is private to the module '{first}' (it starts with '_'), "
                f"on line {t.line}",
                    f"'{first}.{t.value}' es privado del módulo '{first}' (empieza con '_'), "
                f"en línea {t.line}"), t.line, t.col)
        return f"{first}.{t.value}"

    def parse_const(self):
        start_tok = self.expect("kw", "const")
        name = self.expect("id").value
        declared_type = self.parse_type() if self.match("sym", ":") else None
        self.expect("sym", "=")
        return ConstDecl(name, self.parse_expr(), declared_type).at(start_tok)

    def parse_item(self):
        if self.check("kw", "const"):
            return self.parse_const()
        if self.check("kw", "struct"):
            return self.parse_struct()
        if self.check("kw", "enum"):
            return self.parse_enum()
        if self.check("kw", "fn"):
            return self.parse_fn(is_task=False)
        if self.check("kw", "task"):
            return self.parse_fn(is_task=True)
        if self.check("id", "gpu") and self.peek(1).kind == "kw" and self.peek(1).value == "fn":
            # `gpu fn nombre(i: i32, ...)`: corre en la tarjeta (gpu_fn.py). `gpu` sigue siendo un nombre
            # como cualquier otro en todos los demás lugares
            self.advance()
            decl = self.parse_fn(is_task=False)
            decl.is_gpu = True
            return decl
        if self.check("kw", "export"):
            # `export fn nombre(...)`: se puede llamar desde otro
            # lenguaje cuando el programa se compila como librería
            t = self.advance()
            if not self.check("kw", "fn"):
                n = self.peek()
                raise ParseError(
                    tr(f"after 'export' comes an fn (`export fn name(...)`), not "
                    f"{n.kind}:{n.value!r}, on line {n.line}",
                        f"después de 'export' va una fn (`export fn nombre(...)`), no "
                    f"{n.kind}:{n.value!r}, en línea {n.line}"), n.line, n.col)
            decl = self.parse_fn(is_task=False)
            decl.exported = True
            return decl
        if self.check("kw", "extern"):
            # 'extern type Nombre' vs 'extern "C" fn ...': se distinguen mirando el token que sigue a 'extern'
            # sin consumirlo -- 'type' es palabra clave, el ABI de una
            # extern fn siempre es un string literal, nunca colisionan.
            nxt = self.peek(1)
            if nxt.kind == "kw" and nxt.value == "type":
                return self.parse_extern_type()
            if nxt.kind == "id" and nxt.value == "lib":
                return self.parse_extern_lib()
            return self.parse_extern_fn()
        t = self.peek()
        if t.kind == "kw" and t.value == "let":
            raise ParseError(
                tr(f"outside a function there are no variables, only constants: "
                f"const NAME = value, on line {t.line}",
                    f"fuera de una función no hay variables, solo constantes: "
                f"const NOMBRE = valor, en línea {t.line}"), t.line, t.col)
        if (t.kind == "id" and t.value in ("usar", "importar", "import", "incluir", "include", "require")
                and self.peek(1).kind == "str"):
            raise ParseError(
                tr(f"to bring a module, SCAR uses use \"{self.peek(1).value}\" "
                f"(not '{t.value}'), on line {t.line}",
                    f"para traer un módulo, en SCAR se escribe use \"{self.peek(1).value}\" "
                f"(no '{t.value}'), en línea {t.line}"), t.line, t.col)
        raise ParseError(
            tr(f"unexpected declaration {t.kind}:{t.value!r} on line {t.line}",
                f"declaración inesperada {t.kind}:{t.value!r} en línea {t.line}"), t.line, t.col
        )

    def parse_struct(self):
        start_tok = self.peek()
        self.expect("kw", "struct")
        name = self.expect("id").value
        type_params = []
        type_bounds = {}
        if self.match("sym", "<"):
            self._parse_type_param(type_params, type_bounds)
            while self.match("sym", ","):
                self._parse_type_param(type_params, type_bounds)
            self.expect("sym", ">")
        self.expect("sym", "{")
        fields = []
        while not self.check("sym", "}"):
            fname = self.expect("id").value
            self.expect("sym", ":")
            ftype = self.parse_type()
            fields.append((fname, ftype))
        self.expect("sym", "}")
        return StructDecl(name, fields, type_params, type_bounds).at(start_tok)

    def parse_enum(self):
        """`enum Nombre { A(T1, T2)  B  C(T3) }`. Las variantes van
        separadas por un salto de línea o una coma."""
        start_tok = self.peek()
        self.expect("kw", "enum")
        name = self._expect_enum_name().value
        type_params = []
        type_bounds = {}
        if self.match("sym", "<"):
            self._parse_type_param(type_params, type_bounds)
            while self.match("sym", ","):
                self._parse_type_param(type_params, type_bounds)
            self.expect("sym", ">")
        self.expect("sym", "{")
        variants = []
        while not self.check("sym", "}"):
            vtok = self._expect_enum_name()
            types = []
            if self.match("sym", "("):
                if self.check("sym", ")"):
                    t = self.peek()
                    raise ParseError(
                        tr(f"the variant '{vtok.value}' has empty parentheses: a variant "
                        f"without data is written without parentheses, on line {t.line}",
                            f"la variante '{vtok.value}' tiene paréntesis vacíos: una variante "
                        f"sin datos se escribe sin paréntesis, en línea {t.line}"), t.line, t.col)
                types.append(self.parse_type())
                while self.match("sym", ","):
                    types.append(self.parse_type())
                self.expect("sym", ")")
            variants.append(EnumVariant(vtok.value, types).at(vtok))
            self.match("sym", ",")
        self.expect("sym", "}")
        return EnumDecl(name, variants, type_params, type_bounds).at(start_tok)

    def _expect_enum_name(self):
        """The name of an enum or of a variant: an identifier, or in the
        prelude one of its words (see __init__)."""
        if self.prelude and self.peek().kind == "kw" and self.peek().value in PRELUDE_WORDS:
            return self.advance()
        return self.expect("id")

    def parse_match(self, is_statement):
        """`match expr { Patrón => cuerpo ... }`. El cuerpo de un brazo
        es un bloque o una expresión; los brazos van separados por un salto
        de línea o una coma."""
        start_tok = self.expect("kw", "match")
        scrutinee = self.parse_cond_expr()
        self.expect("sym", "{")
        arms = []
        while not self.check("sym", "}"):
            pattern = self.parse_pattern()
            self.expect("sym", "=>")
            if self.check("sym", "{"):
                body = self.parse_block()
            else:
                body = self.parse_expr()
            arms.append(MatchArm(pattern, body).at(pattern))
            self.match("sym", ",")
        self.expect("sym", "}")
        return MatchExpr(scrutinee, arms, is_statement).at(start_tok)

    def parse_pattern(self):
        t = self.peek()
        name = t.value
        if t.kind == "id":
            self.advance()
            if t.kind == "id":
                name = self._module_name(t.value, t) or t.value  # gui.Rojo
        elif t.kind == "eof":
            raise ParseError(_early_eof(t.line), t.line, t.col)
        else:
            raise ParseError(
                tr(f"expected a pattern (a variant, like Rect(w, h) or Empty, or '_') "
                f"and found {t.kind}:{t.value!r} on line {t.line}",
                    f"se esperaba un patrón (una variante, como Rect(w, h) o Nada, o '_') "
                f"y se encontró {t.kind}:{t.value!r} en línea {t.line}"), t.line, t.col)
        binds = None
        if self.match("sym", "("):
            binds = []
            while True:
                b = self.expect("id")
                binds.append(Ident(b.value).at(b))
                if not self.match("sym", ","):
                    break
            self.expect("sym", ")")
        return Pattern(name, binds).at(t)

    def _parse_type_param(self, type_params, type_bounds):
        """Un parámetro de tipo dentro de '<...>',
        opcionalmente con un bound ('T' o 'T: Numeric'). Compartido por
        parse_struct y parse_fn -- mismo mecanismo, un solo lugar que lo
        parsea, para que 5b (cuando el checker empiece a usar el bound)
        no tenga que sincronizar dos copias. Solo llena `type_params`
        (lista de nombres, forma que ya consume el resto del compilador)
        y `type_bounds` (dict nombre -> nombre del bound, ausente si no
        se escribió ':'); el checker de hoy sigue sin leer `type_bounds`."""
        pname = self.expect("id").value
        type_params.append(pname)
        if self.match("sym", ":"):
            bound = self.expect("id").value
            type_bounds[pname] = bound

    def parse_fn(self, is_task):
        start_tok = self.peek()
        self.advance()  # 'fn' o 'task'
        name = self.expect("id").value
        # '<T>' opcional después del nombre, mismo
        # mecanismo ya usado para 'struct Foo<T>' -- reusado,
        # no reinventado.
        type_params = []
        type_bounds = {}
        if self.match("sym", "<"):
            self._parse_type_param(type_params, type_bounds)
            while self.match("sym", ","):
                self._parse_type_param(type_params, type_bounds)
            self.expect("sym", ">")
        self.expect("sym", "(")
        params = []
        while not self.check("sym", ")"):
            ptok = self.peek()
            pname = self.expect("id").value
            ptype = None
            if self.match("sym", ":"):
                ptype = self.parse_type()
            params.append(Param(pname, ptype).at(ptok))
            if not self.check("sym", ")"):
                self.expect("sym", ",")
        self.expect("sym", ")")
        # 'accepts Chan<T>, Chan<U>' es opcional y, si aparece, va
        # DESPUÉS de los parámetros y ANTES de '->' -- mismo lugar donde
        # una firma humana leería "qué recibe" antes de "qué devuelve".
        # Se parsea para 'fn' y 'task' por igual (gramática no distingue),
        # el type_checker es quien rechaza 'accepts' sobre una 'fn' (no
        # tiene sentido: solo una 'task' corriendo puede recibir una
        # inyección en runtime).
        accepts = []
        if self.match("kw", "accepts"):
            accepts.append(self.parse_type())
            while self.match("sym", ","):
                accepts.append(self.parse_type())
        return_type = None
        if self.match("sym", "->"):
            return_type = self.parse_type()
        body = self.parse_block()
        return FnDecl(
            name, params, body, is_task=is_task, return_type=return_type, accepts=accepts,
            type_params=type_params, type_bounds=type_bounds,
        ).at(start_tok)

    def parse_extern_fn(self):
        # extern "C" fn nombre(params) -> T from "lib"
        # Sin cuerpo -- la declaración se autodelimita por su propia gramática
        # fija (a diferencia de fn/task, que se delimitan por las llaves del
        # bloque), así que no hace falta terminador.
        start_tok = self.peek()
        self.expect("kw", "extern")
        abi_tok = self.expect("str")
        abi = abi_tok.value
        self.expect("kw", "fn")
        name = self.expect("id").value
        self.expect("sym", "(")
        params = []
        while not self.check("sym", ")"):
            ptok = self.peek()
            pname = self.expect("id").value
            self.expect("sym", ":")
            # FFI: 'own T' antes del tipo marca que esta función
            # TOMA POSESIÓN del handle (lo mueve, ver Param.consumes /
            # _move_if_needed en type_checker.py) -- sin 'own', el
            # parámetro es un préstamo por la duración de la llamada. El
            # type checker valida que 'own' solo aparezca sobre un tipo
            # declarado con 'extern type' (no tiene sentido sobre i32/str).
            consumes = bool(self.match("kw", "own"))
            ptype = self.parse_type()
            params.append(Param(pname, ptype, consumes=consumes).at(ptok))
            if not self.check("sym", ")"):
                self.expect("sym", ",")
        self.expect("sym", ")")
        return_type = None
        if self.match("sym", "->"):
            return_type = self.parse_type()
        library = None
        if self.match("kw", "from"):
            library = self.expect("str").value
        return ExternFnDecl(name, params, return_type, abi=abi, library=library).at(start_tok)

    def parse_extern_lib(self):
        # extern lib "nombre" in_process -- ver ExternLibDecl.
        start_tok = self.peek()
        self.expect("kw", "extern")
        self.expect("id", "lib")
        library = self.expect("str").value
        mode_tok = self.peek()
        if not (mode_tok.kind == "id" and mode_tok.value == "in_process"):
            import old_names
            old = mode_tok.value if mode_tok.value in old_names.KEYWORD_NAMES else None
            raise ParseError(
                tr(f"after 'extern lib \"{library}\"' expected 'in_process', "
                f"found {mode_tok.kind}:{mode_tok.value!r} on line {mode_tok.line}",
                    f"después de 'extern lib \"{library}\"' se esperaba 'in_process', "
                f"se encontró {mode_tok.kind}:{mode_tok.value!r} en línea {mode_tok.line}")
                + (old_names.say(old, old_names.KEYWORD_NAMES[old]) if old else ""),
                mode_tok.line, mode_tok.col,
            )
        self.advance()
        return ExternLibDecl(library).at(start_tok)

    def parse_extern_type(self):
        # extern type Nombre -- ver ExternTypeDecl para la semántica completa.
        start_tok = self.peek()
        self.expect("kw", "extern")
        self.expect("kw", "type")
        name = self.expect("id").value
        return ExternTypeDecl(name).at(start_tok)

    def parse_type(self) -> TypeAnn:
        # Valor función sin captura: 'fn(T1, T2) -> U'
        # en posición de tipo. Se distingue del resto (nombre + '<args>' de
        # abajo) por arrancar con la keyword 'fn' -- no colisiona con 'fn'
        # en posición de declaración (parse_item la consume antes de llegar
        # acá) ni con ningún nombre de tipo existente ('fn' no es un 'id',
        # nunca puede ser el nombre de un struct/genérico de usuario). El
        # tipo de retorno va SIEMPRE, al final de .args, junto a los tipos
        # de parámetro -- ver el comentario de FN_MARK en types_.py.
        if self.check("kw", "fn"):
            self.advance()
            self.expect("sym", "(")
            param_types = []
            if not self.check("sym", ")"):
                param_types.append(self.parse_type())
                while self.match("sym", ","):
                    param_types.append(self.parse_type())
            self.expect("sym", ")")
            self.expect("sym", "->")
            ret_type = self.parse_type()
            return TypeAnn(FN_MARK, param_types + [ret_type])
        # Tipos simples y genéricos tipo Result<i32>, Chan<i32>.
        # El nombre puede venir como 'id' (i32, str, Point) o como palabra
        # reservada (Result, Chan) que en SCAR también actúa como constructor de tipo.
        tok = self.advance()
        name = tok.value
        if tok.kind == "id":
            name = self._module_name(name, tok) or name  # módulos: gui.Ventana
        args = []
        if self.match("sym", "<"):
            args.append(self.parse_type())
            while self.match("sym", ","):
                args.append(self.parse_type())
            self.expect("sym", ">")
        return TypeAnn(name, args)

    def parse_block(self):
        start_tok = self.peek()
        self.expect("sym", "{")
        stmts = []
        while not self.check("sym", "}"):
            st = self.parse_stmt()
            if isinstance(st, list):
                stmts.extend(st)  # `for x in v`: el pedazo de v y el for (ver _for_en_vec)
            else:
                stmts.append(st)
        self.expect("sym", "}")
        return Block(stmts).at(start_tok)

    # ---- Statements ----
    def parse_stmt(self):
        if self.check("kw", "let"):
            return self.parse_let()
        if self.check("kw", "return"):
            start_tok = self.advance()
            expr = None
            if not self.check("sym", "}"):
                expr = self.parse_expr()
            return ReturnStmt(expr).at(start_tok)
        if self.check("kw", "break"):
            return BreakStmt().at(self.advance())
        if self.check("kw", "continue"):
            return ContinueStmt().at(self.advance())
        if self.check("kw", "if"):
            return self.parse_if()
        if self.check("kw", "lend"):
            return self.parse_lend()
        if self.check("kw", "while"):
            return self.parse_while()
        if self.check("kw", "for"):
            return self.parse_for()
        if self.check("kw", "match"):
            # Un match al principio de una sentencia es una sentencia
            # (sus brazos pueden ser bloques), y termina en su '}': lo que sigue
            # en la línea de abajo no se pega como `match {...} - 1`.
            start_tok = self.peek()
            return ExprStmt(self.parse_match(is_statement=True)).at(start_tok)
        # asignación o expr-statement
        start_tok = self.peek()
        expr = self.parse_expr()
        if self.check("sym", "="):
            self.advance()
            if isinstance(expr, IndexExpr) and self._is_place(expr.obj):
                # `v[i] = x` es `v.set(i, x)`: misma regla en los dos backends (panic fuera de rango, libera
                # lo que había). La marca deja al checker decir el error con la
                # forma que escribió el programa (sobre un str, por ejemplo).
                value = self.parse_expr()
                call = MethodCall(expr.obj, "set", [expr.index, value]).at(start_tok)
                call.from_index = True
                return ExprStmt(call).at(start_tok)
            if not self._is_place(expr):
                t = self.peek(-1)
                raise ParseError(
                    tr("the left side of '=' must be a variable, a "
                    f"field access or an element of a Vec (e.g. 'x', 'x.field' or "
                    f"'v[i]'), not a call or another expression, on line {t.line}",
                        "el lado izquierdo de '=' debe ser una variable, un "
                    f"acceso a campo o un elemento de un Vec (ej. 'x', 'x.campo' o "
                    f"'v[i]'), no una llamada u otra expresión, en línea {t.line}"),
                    t.line, t.col,
                )
            value = self.parse_expr()
            return AssignStmt(expr, value).at(start_tok)
        return ExprStmt(expr).at(start_tok)

    @staticmethod
    def _is_place(expr):
        # (también v[i] sobre un lugar: `m[i][j] = x`, `red[i].peso = x`)
        """Ver GRAMMAR.md §5.1: solo Ident y cadenas de FieldAccess sobre un
        Ident son targets válidos de asignación. Antes esto era 'cualquier
        Expr' a nivel de gramática y solo fallaba en runtime, con un error
        genérico; ahora se rechaza en parse-time con un mensaje claro."""
        if isinstance(expr, Ident):
            return True
        if isinstance(expr, FieldAccess):
            return Parser._is_place(expr.obj)
        if isinstance(expr, IndexExpr):
            return Parser._is_place(expr.obj)
        return False

    def parse_let(self):
        start_tok = self.peek()
        self.expect("kw", "let")
        mutable = bool(self.match("kw", "mut"))
        # soporte simple para `while let Some(v) = expr` se maneja aparte
        name = self.expect("id").value
        # anotación de tipo opcional (`let ch: Chan<str> = ...`) -- hoy el
        # único uso real es desambiguar el T de chan_new() (ver type_checker.py,
        # que no puede inferirlo del sitio de la llamada porque no toma
        # argumentos), pero queda disponible para cualquier `let`.
        declared_type = None
        if self.match("sym", ":"):
            declared_type = self.parse_type()
        self.expect("sym", "=")
        expr = self.parse_expr()
        return LetStmt(name, expr, mutable, declared_type).at(start_tok)

    def parse_if(self):
        start_tok = self.peek()
        self.expect("kw", "if")
        cond = self.parse_cond_expr()
        then_block = self.parse_block()
        else_block = None
        if self.match("kw", "else"):
            if self.check("kw", "if"):
                else_if_tok = self.peek()
                else_block = Block([self.parse_if()]).at(else_if_tok)
            else:
                else_block = self.parse_block()
        return IfStmt(cond, then_block, else_block).at(start_tok)

    def parse_if_expr(self):
        """`if` en posición de expresión (ver IfExpr). Adentro de las ramas un
        struct literal nunca es ambiguo, aunque el if venga de una condición."""
        start_tok = self.peek()
        self.expect("kw", "if")
        cond = self.parse_cond_expr()
        prev = self.no_struct_literal
        self.no_struct_literal = False
        try:
            then_block = self.parse_block()
            if not self.check("kw", "else"):
                t = self.peek()
                raise ParseError(
                    tr(f"an if that gives a value needs its 'else' (otherwise, what is it worth when "
                    f"the condition is false?), on line {t.line}",
                        f"un if que da un valor necesita su 'else' (si no, ¿qué vale cuando "
                    f"la condición es falsa?), en línea {t.line}"), t.line, t.col)
            self.advance()
            if self.check("kw", "if"):
                else_tok = self.peek()
                internal = self.parse_if_expr()
                else_block = Block([ExprStmt(internal).at(else_tok)]).at(else_tok)
            else:
                else_block = self.parse_block()
        finally:
            self.no_struct_literal = prev
        for blk in (then_block, else_block):
            # `if c { if d { 1 } else { 2 } } else { 3 }`: el if del final de una
            # rama empieza una línea, así que salió como sentencia; es el valor.
            if blk.stmts and isinstance(blk.stmts[-1], IfStmt) and blk.stmts[-1].else_block is not None:
                blk.stmts[-1] = ExprStmt(_if_as_expr(blk.stmts[-1])).at(blk.stmts[-1])
        return IfExpr(cond, then_block, else_block).at(start_tok)

    def parse_lend(self):
        start_tok = self.peek()
        self.expect("kw", "lend")
        lent, mut_places = [], []
        while True:
            mut = self.match("kw", "mut")
            t = self.expect("id")
            place = Ident(t.value).at(t)
            if mut:
                while self.check("sym", ".") or self.check("sym", "["):
                    if self.match("sym", "."):
                        place = FieldAccess(place, self.expect("id").value).at(t)
                    else:
                        self.expect("sym", "[")
                        place = IndexExpr(place, self.parse_expr()).at(t)
                        self.expect("sym", "]")
                mut_places.append(place)
            else:
                lent.append(place)
            if not self.match("sym", ","):
                break
        body = self.parse_block()
        for place in mut_places:
            root = place
            while not isinstance(root, Ident):
                root = root.obj
            if all(v.name != root.name for v in lent):
                lent.append(Ident(root.name).at(place))
        stmt = LendStmt(lent, mut_places, body).at(start_tok)
        stmt.cond.at(start_tok)
        return stmt

    def parse_while(self):
        start_tok = self.peek()
        self.expect("kw", "while")
        if self.match("kw", "let"):
            some = self.expect("id")
            if some.value != "Some":
                raise ParseError(tr(f"'while let' takes Some(name) and found {some.value!r} on line {some.line}",
                                    f"'while let' lleva Some(nombre) y se encontró {some.value!r} en línea {some.line}"),
                                 some.line, some.col)
            self.expect("sym", "(")
            pattern = self.expect("id").value
            self.expect("sym", ")")
            self.expect("sym", "=")
            expr = self.parse_cond_expr()
            body = self.parse_block()
            return WhileLetStmt(pattern, expr, body).at(start_tok)
        cond = self.parse_cond_expr()
        body = self.parse_block()
        return WhileStmt(cond, body).at(start_tok)

    def parse_for(self):
        start_tok = self.peek()
        self.expect("kw", "for")
        var = self.expect("id").value
        self.expect("kw", "in")
        start = self.parse_cond_expr()
        if self.check("sym", "{"):
            return self._for_in_vec(start_tok, var, start, self.parse_block())
        self.expect("sym", "..")
        end = self.parse_cond_expr()
        body = self.parse_block()
        return ForStmt(var, start, end, body).at(start_tok)

    def _for_in_vec(self, tok, var, main_source, body):
        """`for x in v { ... }`: `x` es
        `v[i]`. Se baja a lo que el lenguaje ya tiene, con sus reglas:

            let _forK_v = v[0..v.len()]        # un pedazo guardado de v entero
            for _forK_i in 0..len(_forK_v) {
                ...                            # cada `x` es `_forK_v[_forK_i]`
            }

        Mientras el pedazo se usa (el for entero), v no cambia de largo ni se va
        (slices.py); `x` es un lugar para un elemento con dueño, como `v[i]`.
        Para números y bool, el checker cambia cada `x` por una copia tomada al
        comenzar la vuelta (TypeChecker, ForStmt con `x_for`). Si `v` no es un
        lugar (`for x in leer()`), primero se guarda en una variable; un índice
        que no es un nombre ni un número (`m[f()]`) se calcula una sola vez."""
        self._n_for = getattr(self, "_n_for", 0) + 1
        k = self._n_for
        nv, ni = f"_for{k}_v", f"_for{k}_i"
        text = _source_text(main_source)
        previous = []

        def save(expr, suffix):
            name = f"_for{k}_{suffix}"
            let = LetStmt(name, expr).at(tok)
            let.from_for = (var, text)
            let.hidden = True  # no la escribió el usuario (scope_resolver no la ofrece)
            previous.append(let)
            return Ident(name).at(tok)

        if isinstance(main_source, SliceExpr):
            piece = main_source
        else:
            if self._is_place(main_source):
                # un índice con cuentas o llamadas se calcula una vez, antes
                n = 0
                node = main_source
                while not isinstance(node, Ident):
                    if isinstance(node, IndexExpr) and not isinstance(node.index, (Ident, NumLit)):
                        n += 1
                        node.index = save(node.index, f"n{n}")
                    node = node.obj
            else:
                main_source = save(main_source, "d")  # el for se queda con el Vec temporal
            long = MethodCall(copy.deepcopy(main_source), "len", []).at(tok)
            piece = SliceExpr(main_source, NumLit(0).at(tok), long).at(tok)
        piece._from_for = (var, text)
        let = LetStmt(nv, piece).at(tok)
        let.from_for = (var, text)
        let.hidden = True

        def element(ident):
            e = IndexExpr(Ident(nv).at(ident), Ident(ni).at(ident)).at(ident)
            e._for_x = var
            e._for_text = text
            return e

        _substitute(body, var, element)
        loop = ForStmt(ni, NumLit(0).at(tok), MethodCall(Ident(nv).at(tok), "len", []).at(tok), body).at(tok)
        loop.for_x = var
        loop.for_v = nv
        loop.for_text = text
        loop.for_slice = piece  # (no es un hijo: ya cuelga del let)
        return previous + [let, loop]

    # ---- Expressions (precedencia ascendente) ----
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        start_tok = self.peek()
        left = self.parse_and()
        while self.check("kw", "or"):
            self.advance()
            right = self.parse_and()
            left = BinOp("or", left, right).at(start_tok)
        return left

    def parse_and(self):
        start_tok = self.peek()
        left = self.parse_equality()
        while self.check("kw", "and"):
            self.advance()
            right = self.parse_equality()
            left = BinOp("and", left, right).at(start_tok)
        return left

    def parse_equality(self):
        start_tok = self.peek()
        left = self.parse_comparison()
        while self.check("sym", "==") or self.check("sym", "!="):
            op = self.advance().value
            right = self.parse_comparison()
            left = BinOp(op, left, right).at(start_tok)
        return left

    def parse_comparison(self):
        start_tok = self.peek()
        left = self.parse_bitor()
        while self.peek().kind == "sym" and self.peek().value in ("<", ">", "<=", ">="):
            op = self.advance().value
            right = self.parse_bitor()
            left = BinOp(op, left, right).at(start_tok)
        return left

    # ---- Operadores de bits ----
    # Precedencia de Rust, no la de C: los de bits ligan más fuerte que las
    # comparaciones, así `a & b == c` es `(a & b) == c` (en C sería
    # `a & (b == c)`, una trampa clásica). De menor a mayor: | ^ & << >>.
    def _parse_left_binary(self, ops, next_item):
        start_tok = self.peek()
        left = next_item()
        while self.peek().kind == "sym" and self.peek().value in ops:
            op = self.advance().value
            right = next_item()
            left = BinOp(op, left, right).at(start_tok)
        return left

    def parse_bitor(self):
        return self._parse_left_binary(("|",), self.parse_bitxor)

    def parse_bitxor(self):
        return self._parse_left_binary(("^",), self.parse_bitand)

    def parse_bitand(self):
        return self._parse_left_binary(("&",), self.parse_shift)

    def _lookahead_shift(self):
        """'<<' o '>>' si los dos tokens siguientes son ese par de símbolos
        PEGADOS (misma línea, columnas consecutivas); None si no. Separados
        (`a > > b`) no son un corrimiento."""
        a, b = self.peek(), self.peek(1)
        if (a.kind == b.kind == "sym" and a.value == b.value and a.value in ("<", ">")
                and a.line == b.line and a.col is not None and b.col == a.col + 1):
            return a.value * 2
        return None

    def parse_shift(self):
        start_tok = self.peek()
        left = self.parse_additive()
        while True:
            op = self._lookahead_shift()
            if op is None:
                return left
            self.advance()
            self.advance()
            right = self.parse_additive()
            left = BinOp(op, left, right).at(start_tok)

    def parse_additive(self):
        start_tok = self.peek()
        left = self.parse_multiplicative()
        while self.peek().kind == "sym" and self.peek().value in ("+", "-"):
            op = self.advance().value
            right = self.parse_multiplicative()
            left = BinOp(op, left, right).at(start_tok)
        return left

    def parse_multiplicative(self):
        start_tok = self.peek()
        left = self.parse_unary()
        while self.peek().kind == "sym" and self.peek().value in ("*", "/", "%"):
            op = self.advance().value
            right = self.parse_unary()
            left = BinOp(op, left, right).at(start_tok)
        return left

    def parse_unary(self):
        if self.check("sym", "-"):
            start_tok = self.advance()
            return UnaryOp("-", self.parse_unary()).at(start_tok)
        if self.check("kw", "not"):
            start_tok = self.advance()
            return UnaryOp("not", self.parse_unary()).at(start_tok)
        return self.parse_postfix()

    def parse_postfix(self):
        start_tok = self.peek()
        expr = self.parse_primary()
        while True:
            if self.check("sym", "."):
                self.advance()
                name = self.expect("id").value
                if self.check("sym", "("):
                    args = self.parse_args()
                    expr = MethodCall(expr, name, args).at(start_tok)
                else:
                    expr = FieldAccess(expr, name).at(start_tok)
            elif self.check("sym", "("):
                args = self.parse_args()
                expr = Call(expr, args).at(start_tok)
            elif self.check("sym", "["):
                self.advance()
                # Igual que "(...)": dentro de "[...]" un struct literal nunca
                # es ambiguo con un bloque, aunque la restricción venga de una
                # condición (`if "xy"[Caja { v: 1 }.v] == "y" {`). Antes daba
                # "esperaba ] pero encontré {" (lo encontró el fuzzer).
                prev = self.no_struct_literal
                self.no_struct_literal = False
                try:
                    idx = self.parse_expr()
                    until = None
                    if self.check("sym", ".."):
                        # v[a..b]: un pedazo
                        self.advance()
                        until = self.parse_expr()
                finally:
                    self.no_struct_literal = prev
                self.expect("sym", "]")
                if until is not None:
                    expr = SliceExpr(expr, idx, until).at(start_tok)
                else:
                    expr = IndexExpr(expr, idx).at(start_tok)
            elif self.match("sym", "?"):
                # se pega a lo que tiene a la izquierda, como una llamada: `1 + f()?` es `1 + (f()?)`
                expr = TryExpr(expr).at(start_tok)
            else:
                break
        return expr

    def parse_parenthesized_expr(self):
        # Igual que en parse_primary: dentro de "(" ... ")" un struct literal
        # nunca es ambiguo, aunque la restricción venga heredada de una
        # condición (ver GRAMMAR.md §6.2).
        self.expect("sym", "(")
        prev = self.no_struct_literal
        self.no_struct_literal = False
        try:
            e = self.parse_expr()
        finally:
            self.no_struct_literal = prev
        self.expect("sym", ")")
        return e

    def parse_args(self):
        self.expect("sym", "(")
        # Dentro de "(...)" un struct literal nunca es ambiguo con un bloque,
        # así que se levanta la restricción aunque venga heredada de una
        # condición de if/while/for (ver GRAMMAR.md §6.2).
        prev = self.no_struct_literal
        self.no_struct_literal = False
        try:
            args = []
            while not self.check("sym", ")"):
                args.append(self.parse_expr())
                if not self.check("sym", ")"):
                    self.expect("sym", ",")
            self.expect("sym", ")")
            return args
        finally:
            self.no_struct_literal = prev

    def parse_primary(self):
        t = self.peek()

        if t.kind == "num":
            self.advance()
            lit = NumLit(t.value).at(t)
            lit.written = t.written   # 0xFF: los mensajes lo citan como se escribió
            return lit
        if t.kind == "str":
            self.advance()
            return StrLit(t.value).at(t)
        if self.check("kw", "true"):
            self.advance()
            return BoolLit(True).at(t)
        if self.check("kw", "false"):
            self.advance()
            return BoolLit(False).at(t)
        if self.check("kw", "spawn"):
            self.advance()
            call = self.parse_postfix()
            return SpawnExpr(call).at(t)
        # Some(x), None, Ok(x) y Err(e) se leen como cualquier variante (una
        # llamada o un nombre); la bajada arma el EnumNew (Paso 7b)
        if self.check("kw", "print") or self.check("kw", "eprint"):
            to_stderr = self.advance().value == "eprint"
            args = self.parse_args()
            return PrintExpr(args, to_stderr).at(t)
        if self.check("kw", "match"):
            return self.parse_match(is_statement=False)
        if self.check("sym", "("):
            return self.parse_parenthesized_expr()
        if self.check("kw", "if"):
            return self.parse_if_expr()
        if self.check("sym", "["):
            # [a, b, c]: dentro de los corchetes un struct literal nunca es
            # ambiguo con un bloque (como en parse_args).
            self.advance()
            prev = self.no_struct_literal
            self.no_struct_literal = False
            try:
                elems = []
                while not self.check("sym", "]"):
                    elems.append(self.parse_expr())
                    if not self.check("sym", "]"):
                        self.expect("sym", ",")
                self.expect("sym", "]")
            finally:
                self.no_struct_literal = prev
            return ArrayLit(elems).at(t)
        if t.kind == "id":
            # posible struct literal: Ident { campo: expr, ... }
            name = self.advance().value
            qualified = self._module_name(name, t)  # módulos: gui.button, gui.Ventana { .. }
            if qualified is None and name in self.modules_list:
                raise ParseError(
                    tr(f"'{name}' is a module: what it brings is used with its name in front "
                    f"({name}.something), on line {t.line}",
                        f"'{name}' es un módulo: lo que trae se usa con su nombre adelante "
                    f"({name}.algo), en línea {t.line}"), t.line, t.col)
            short = name
            if qualified is not None:
                name, short = qualified, qualified.split(".", 1)[1]
            # Un nombre privado de módulo (`_Monticulo`) también es un tipo: cuenta la primera
            # letra después de los `_` (antes `struct _X` se podía declarar pero no construir)
            if self.check("sym", "{") and short.lstrip("_")[:1].isupper() and not self.no_struct_literal:
                self.advance()
                fields = {}
                while not self.check("sym", "}"):
                    fname = self.expect("id").value
                    self.expect("sym", ":")
                    fields[fname] = self.parse_expr()
                    if not self.check("sym", "}"):
                        self.expect("sym", ",")
                self.expect("sym", "}")
                return StructLit(name, fields).at(t)
            return Ident(name).at(t)

        if t.kind == "eof":
            raise ParseError(_early_eof(t.line), t.line, t.col)
        if t.kind == "kw" and t.value == "const":
            raise ParseError(
                tr(f"a constant goes outside the functions, next to them; in here, 'let' already gives a "
                f"variable that does not change, on line {t.line}",
                    f"una constante va fuera de las funciones, al lado de ellas; aquí adentro, 'let' ya da una "
                f"variable que no cambia, en línea {t.line}"), t.line, t.col)
        raise ParseError(
            tr(f"unexpected expression {t.kind}:{t.value!r} on line {t.line}",
                f"expresión inesperada {t.kind}:{t.value!r} en línea {t.line}"), t.line, t.col
        )


def _if_as_expr(st):
    """Un IfStmt con else (y su cadena de else if) como IfExpr."""
    else_b = st.else_block
    if (len(else_b.stmts) == 1 and isinstance(else_b.stmts[0], IfStmt)
            and else_b.stmts[0].else_block is not None):
        internal = else_b.stmts[0]
        else_b = Block([ExprStmt(_if_as_expr(internal)).at(internal)]).at(else_b)
    for blk in (st.then_block, else_b):
        if blk.stmts and isinstance(blk.stmts[-1], IfStmt) and blk.stmts[-1].else_block is not None:
            blk.stmts[-1] = ExprStmt(_if_as_expr(blk.stmts[-1])).at(blk.stmts[-1])
    return IfExpr(st.cond, st.then_block, else_b).at(st)


# Los hijos de un nodo, en UN solo lugar. Los análisis
# que recorren el AST de forma genérica (sombreado, movimientos, frescura,
# qué builtins usa el programa) antes miraban solo listas y atributos de
# objeto, y `StructLit.fields` es un dict: nada de lo que va adentro de un
# struct literal (`D { a: d.a + 5 }`, `A { o: arg(0) }`) se veía. Todo
# recorrido genérico usa esta función; si un nodo nuevo guarda sus hijos de
# otra forma, se agrega acá y lo ven todos.
_NON_CHILD_ATTRS = ("line", "col", "promote_f64", "promote_i64", "promote_to", "int_type",
                       "folded_literal", "origin_type", "var_type", "source_file", "place_type",
                       "returns_str", "elem_type", "if_type", "seen_type", "replace_type",
                       "lit_f32", "written", "lent", "in_lend", "alone", "lent_params", "mut_params", "pieces", "_pieces", "serial", "_ev", "_for_x", "_for_text", "_from_for", "for_x", "for_v", "for_text", "from_for", "for_slice", "lends_to_call", "temp_obj")


def child_nodes(node):
    """Los valores que cuelgan de `node`: los elementos de una lista o tupla,
    los valores de un dict (los campos de un struct literal) o los atributos
    de un nodo (salvo su posición en el fuente). [] para una hoja (str,
    número, None)."""
    if isinstance(node, (list, tuple)):
        return list(node)
    if isinstance(node, dict):
        return list(node.values())
    attrs = getattr(node, "__dict__", None)
    if attrs is None:
        return []
    return [v for k, v in attrs.items() if k not in _NON_CHILD_ATTRS]


def _source_text(expr):
    """Cómo se escribió lo que recorre un `for x in ...`, para los mensajes:
    `v`, `c.pesos`, `m[i]`, `v[a..b]`, `leer()`."""
    if isinstance(expr, Ident):
        return expr.name
    if isinstance(expr, NumLit):
        return str(expr.value)
    if isinstance(expr, FieldAccess):
        return f"{_source_text(expr.obj)}.{expr.field}"
    if isinstance(expr, IndexExpr):
        return f"{_source_text(expr.obj)}[{_index_text(expr.index)}]"
    if isinstance(expr, SliceExpr):
        return f"{_source_text(expr.obj)}[{_index_text(expr.from_pos)}..{_index_text(expr.to_pos)}]"
    if isinstance(expr, Call) and isinstance(expr.callee, Ident):
        return f"{expr.callee.name}(...)" if expr.args else f"{expr.callee.name}()"
    if isinstance(expr, MethodCall):
        return f"{_source_text(expr.obj)}.{expr.method}(...)" if expr.args else f"{_source_text(expr.obj)}.{expr.method}()"
    return "..."


def _index_text(expr):
    return _source_text(expr) if isinstance(expr, (Ident, NumLit, FieldAccess)) else "..."


def _substitute(node, var, make):
    """Cambia cada `var` del cuerpo de un `for var in v` por `hacer(ident)`,
    respetando lo que la tapa: un `let var` (desde ahí, en su bloque), un
    `for var in ...`, un `while let Some(var)` o un brazo de match que liga
    `var`. Asignarle a `var` es un error: es cada elemento, no una variable."""
    def block(stmts):
        for i, st in enumerate(stmts):
            stmts[i] = one(st)
            if isinstance(st, LetStmt) and st.name == var:
                return

    def one(n):
        if isinstance(n, Ident):
            return make(n) if n.name == var else n
        if isinstance(n, list):
            for i, h in enumerate(n):
                n[i] = one(h)
            return n
        if isinstance(n, tuple):
            return tuple(one(h) for h in n)
        if isinstance(n, dict):
            for k in list(n):
                n[k] = one(n[k])
            return n
        if not isinstance(n, Node) or isinstance(n, Pattern):
            return n
        if isinstance(n, Block):
            block(n.stmts)
            return n
        if isinstance(n, AssignStmt) and isinstance(n.target, Ident) and n.target.name == var:
            raise ParseError(
                tr(f"'{var}' is each element the 'for' walks over and it is not reassigned (line {n.line}). "
                f"To change the elements, walk the indices: 'for i in 0..v.len() {{ v[i] = ... }}'",
                    f"'{var}' es cada elemento que recorre el 'for' y no se reasigna (línea {n.line}). "
                f"Para cambiar los elementos, recorre los índices: 'for i in 0..v.len() {{ v[i] = ... }}'"),
                n.line, n.col)
        if isinstance(n, ForStmt):
            n.start = one(n.start)
            n.end = one(n.end)
            if n.var != var:
                one(n.body)
            return n
        if isinstance(n, WhileLetStmt):
            n.expr = one(n.expr)
            if n.pattern != var:
                one(n.body)
            return n
        if isinstance(n, MatchArm):
            binds = n.pattern.binds and any(isinstance(b, Ident) and b.name == var for b in n.pattern.binds)
            if not binds:
                n.body = one(n.body)
            return n
        for k, v in list(n.__dict__.items()):
            if k in _NON_CHILD_ATTRS:
                continue
            setattr(n, k, one(v))
        return n

    one(node)


def is_panic_stmt(stmt):
    """`panic("...")` como statement."""
    return (isinstance(stmt, ExprStmt) and isinstance(stmt.expr, Call)
            and isinstance(stmt.expr.callee, Ident) and stmt.expr.callee.name == "panic")


def block_always_returns(block):
    """True si TODA ejecución que entra a `block` sale por
    un `return`, sin llegar nunca a su llave de cierre. Análisis sintáctico:
      - un `return` en este nivel (lo que siga es código muerto);
      - un if/else completo cuyas dos ramas, recursivamente, siempre retornan;
      - un `panic("...")` como statement: termina la tarea, nunca sigue
        (`panic` es un nombre reservado: no puede ser una fn del usuario);
      - un `while true` (la condición es el literal true) sin un `break`
        propio: de ese loop solo se sale con un `return` (o un
        panic de runtime).
    Un `break` en este nivel sale del loop que lo contiene sin retornar: lo
    que siga es código muerto, y el bloque NO siempre retorna. Un `if` sin
    `else`, un `while` con otra condición, un `while let` o un `for` pueden
    terminar sin haber retornado. Única definición: la usan el checker (una
    fn con retorno que puede llegar al final es un error) y el codegen."""
    return _block_exits(block, count_break=False)


def block_never_falls_through(block):
    """True si ninguna ejecución que entra a `block` llega a su llave
    de cierre: sale siempre por un `return`, un panic o un `break` (del loop
    que contiene al bloque). Es la pregunta que importa para el código que
    sigue dentro del mismo loop: una rama que sale con `break` no llega ni al
    resto del cuerpo ni a la vuelta siguiente (pero sí a lo que sigue al
    loop, ver el checker)."""
    return _block_exits(block, count_break=True)


def _block_exits(block, count_break):
    for stmt in block.stmts:
        if isinstance(stmt, ReturnStmt) or is_panic_stmt(stmt):
            return True
        if isinstance(stmt, BreakStmt):
            return count_break
        if isinstance(stmt, LendStmt) and _block_exits(stmt.then_block, count_break):
            return True
        if isinstance(stmt, IfStmt) and stmt.else_block is not None:
            if _block_exits(stmt.then_block, count_break) and _block_exits(stmt.else_block, count_break):
                return True
        if (isinstance(stmt, WhileStmt) and isinstance(stmt.cond, BoolLit)
                and stmt.cond.value is True and not has_own_break(stmt.body)):
            return True
    return False


def has_own_break(block):
    """True si `block` (el cuerpo de un loop) tiene un `break` que
    sale de ESE loop: directo o dentro de un if, no dentro de otro loop
    anidado (ese break es del loop de adentro)."""
    for stmt in block.stmts:
        if isinstance(stmt, BreakStmt):
            return True
        if isinstance(stmt, IfStmt):
            if has_own_break(stmt.then_block):
                return True
            if stmt.else_block is not None and has_own_break(stmt.else_block):
                return True
    return False


# The keywords of the language that the prelude uses as names (prelude.py).
PRELUDE_WORDS = ("Option", "Result", "Some", "None", "Ok", "Err")


def parse(src: str) -> Program:
    """Un archivo suelto. Si trae `use`, los módulos los resuelve
    modulos.cargar (que es lo que usan cli.py, main.py y el codegen)."""
    tokens = tokenize(src)
    return Parser(tokens).parse_program()


def mark_generic_new(expr):
    """Si `expr` es chan_new() o vec_new() (sin argumentos o con la capacidad) o
    map_new() sin argumentos, su marca (CHAN_MARK, VEC_MARK, MAP_MARK): su T no
    sale de los argumentos sino de la anotación del `let`. Si no, None. map_new()
    no tiene capacidad: con un argumento vuelve None y el checker lo rechaza por
    aridad. La usan el checker y el backend (paso C9)."""
    if not (isinstance(expr, Call) and isinstance(expr.callee, Ident)):
        return None
    name = expr.callee.name
    if name == "chan_new":
        return CHAN_MARK if len(expr.args) in (0, 1) else None
    if name == "vec_new":
        return VEC_MARK if len(expr.args) in (0, 1) else None
    if name == "map_new" and not expr.args:
        return MAP_MARK
    return None


def pop_element(expr, infer):
    """Si `expr` es `v.pop()` sobre un Vec, el tipo de su elemento (i32 si el Vec
    no lo dice); si no, None. `infer` da el tipo de una expresión (cada lado pasa
    el suyo). pop() baja el largo antes de envolver el valor, así que el Vec deja
    de ser su dueño: si el elemento tiene dueño, el Some(...) no tiene otra dueña
    que quien lo recibe. Qué elementos tienen dueño lo decide cada lado: el
    checker solo lo usa con str (lo marca dueño de su buffer), el backend con
    todo lo que libera (paso C9)."""
    if not (isinstance(expr, MethodCall) and expr.method == "pop"):
        return None
    obj_ty = infer(expr.obj)
    if obj_ty.name != VEC_MARK:
        return None
    return obj_ty.args[0] if obj_ty.args else T_I32
