"""The prelude: the enums every SCAR program has without declaring them.

    enum Option<T> { None  Some(T) }
    enum Result<T> { Err(str)  Ok(T) }

They are written in SCAR (PRELUDE_SOURCE) and the parser reads them once. The
interpreter (Option and Result values are EnumValues of these enums) and the C
generator (gen_enum writes the `Option_T`/`Result_T` instances with these
variants) take the variants, their numbers and their data from here: one
definition, not a copy in each layer.

The variant order is the one the C always had: None and Err are tag 0, Some and
Ok tag 1. Option and Result are ordinary
enums: their variants are written and built like those of any enum (EnumNew),
and this file is the source of what they are."""
import copy

from lexer import tokenize
from parser import Parser
from types_ import TypeAnn

PRELUDE_SOURCE = """
enum Option<T> {
    None
    Some(T)
}

enum Result<T> {
    Err(str)
    Ok(T)
}

impl Option<T> {
    fn is_some(self) -> bool {
        return match self { Some(_) => true  None => false }
    }
    fn is_none(self) -> bool {
        return match self { Some(_) => false  None => true }
    }
    fn unwrap_or(self, d: T) -> T {
        return match self { Some(x) => x  None => d }
    }
}

impl Result<T> {
    fn is_ok(self) -> bool {
        return match self { Ok(_) => true  Err(_) => false }
    }
    fn is_err(self) -> bool {
        return match self { Ok(_) => false  Err(_) => true }
    }
    fn err(self) -> str {
        return match self { Ok(_) => ""  Err(m) => m }
    }
    fn unwrap_or(self, d: T) -> T {
        return match self { Ok(x) => x  Err(_) => d }
    }
}
"""

_ITEMS = Parser(tokenize(PRELUDE_SOURCE), prelude=True).parse_program().items
PRELUDE_ENUMS = {item.name: item for item in _ITEMS if item.__class__.__name__ == "EnumDecl"}
# The methods of Option and Result (Pieza 5, Paso 6c.4): ordinary fns of an
# `impl`, written in SCAR. Each program gets its own copy (add_methods).
PRELUDE_METHODS = [item for item in _ITEMS if item.__class__.__name__ == "FnDecl"]


def add_methods(program):
    """Puts a copy of the prelude methods (`Option.is_some`...) in `program`,
    once. They are generic fns: the C only has the ones a program uses, with
    its T."""
    if getattr(program, "prelude_methods_added", False):
        return
    program.prelude_methods_added = True
    for decl in PRELUDE_METHODS:
        fresh = copy.deepcopy(decl)
        fresh.from_prelude = True
        program.items.append(fresh)


def _substitute(ty, bindings):
    if not ty.args and ty.name in bindings:
        return bindings[ty.name]
    return TypeAnn(ty.name, [_substitute(a, bindings) for a in ty.args])


def variants(enum_name, type_args):
    """[(variant, [types of its data])] of the prelude enum `enum_name`, with
    its type parameters replaced by `type_args`."""
    decl = PRELUDE_ENUMS[enum_name]
    bindings = dict(zip(decl.type_params, type_args))
    return [(v.name, [_substitute(t, bindings) for t in v.types]) for v in decl.variants]


def tag(enum_name, variant):
    """The number of the variant `variant` of the prelude enum `enum_name`."""
    for i, v in enumerate(PRELUDE_ENUMS[enum_name].variants):
        if v.name == variant:
            return i
    raise KeyError(f"{enum_name}::{variant}")


# Some and Ok share a number (the variant holding the T), and None and Err the
# other one: the C generator relies on it to treat both enums alike wherever all
# that matters is whether the T is there (`tag == TAG_SOME_OK`,
# `u.v<TAG_SOME_OK>.d0`).
TAG_SOME_OK = tag("Option", "Some")
TAG_NONE_ERR = tag("Option", "None")
assert TAG_SOME_OK == tag("Result", "Ok") and TAG_NONE_ERR == tag("Result", "Err"), \
    "the prelude must give Some and Ok the same number, and None and Err too"
