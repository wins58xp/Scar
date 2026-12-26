"""`continue`: se baja a if antes del checker, así el checker, el intérprete y
el nativo nunca lo ven y sus reglas de propiedad (las de un if) valen tal cual.

Dentro del cuerpo de cada loop, para los `continue` de ESE loop (los de un
loop anidado son de él):

    if c { A  continue }  B          ->   if c { A } else { B }

Lo que sigue a un if cuya rama siempre termina en `continue` va a la otra
rama: es el mismo programa, sin variables nuevas. Si las dos ramas pueden o
no seguir (un `continue` dentro de otro if), hace falta recordar si se saltó:

    let mut seguir_N = false              (al principio de cada vuelta)
    if c { if d { A  seguir_N = true } else { B } }   if not seguir_N { C }

Lo que sigue a un `continue` en su mismo bloque nunca corre y se descarta. Un
`match` ya llegó bajado a if (enum_match, que reescribe el `continue` de un
brazo que corre dentro de un while let). Un `continue` fuera de un loop queda
como está y el checker da el error.
"""

from parser import (
    AssignStmt, Block, BoolLit, ContinueStmt, ForStmt, Ident, IfStmt, LendStmt, LetStmt, Node,
    UnaryOp, WhileStmt,
)

_POSITION = ("line", "col", "source_file")
_LOOPS = (WhileStmt, ForStmt)
NUNCA, A_VECES, SIEMPRE = 0, 1, 2


def _pos(node, src):
    for k in _POSITION:
        setattr(node, k, getattr(src, k, None))
    return node


def _names(program):
    """Todos los strings del programa, para que una bandera nunca choque."""
    used = set()
    stack = [program]
    while stack:
        n = stack.pop()
        if isinstance(n, Node):
            for k, v in vars(n).items():
                if k in _POSITION:
                    continue
                if isinstance(v, str):
                    used.add(v)
                else:
                    stack.append(v)
        elif isinstance(n, (list, tuple)):
            stack.extend(n)
        elif isinstance(n, dict):
            used.update(k for k in n if isinstance(k, str))
            stack.extend(n.values())
    return used


def _has_continue(stmts):
    """True si hay un `continue` de este loop: directo o dentro de un if."""
    for st in stmts:
        if isinstance(st, ContinueStmt):
            return True
        if isinstance(st, IfStmt):
            if _has_continue(st.then_block.stmts):
                return True
            if st.else_block is not None and _has_continue(st.else_block.stmts):
                return True
    return False


def _flag_state(stmts):
    """NUNCA, A_VECES o SIEMPRE: si esta lista salta a la vuelta siguiente."""
    for i, st in enumerate(stmts):
        if isinstance(st, ContinueStmt):
            return SIEMPRE
        if isinstance(st, IfStmt) and _has_continue([st]):
            rest = list(stmts[i + 1:])
            then_ = st.then_block.stmts
            else_ = st.else_block.stmts if st.else_block is not None else []
            e_then, e_else = _flag_state(then_), _flag_state(else_)
            if isinstance(st, LendStmt):   # siempre se entra
                return e_then
            if e_then == SIEMPRE and e_else == SIEMPRE:
                return SIEMPRE
            if e_then == SIEMPRE:
                return SIEMPRE if _flag_state(else_ + rest) == SIEMPRE else A_VECES
            if e_else == SIEMPRE:
                return SIEMPRE if _flag_state(then_ + rest) == SIEMPRE else A_VECES
            return A_VECES
    return NUNCA


def _needs_flag(stmts):
    """True si en algún punto lo que sigue a un if depende de si se saltó en
    alguna de sus dos ramas (ninguna salta siempre)."""
    for i, st in enumerate(stmts):
        if isinstance(st, ContinueStmt):
            return False
        if isinstance(st, IfStmt) and _has_continue([st]):
            rest = list(stmts[i + 1:])
            then_ = st.then_block.stmts
            else_ = st.else_block.stmts if st.else_block is not None else []
            e_then, e_else = _flag_state(then_), _flag_state(else_)
            if isinstance(st, LendStmt):
                return e_then != SIEMPRE or _needs_flag(then_)
            if e_then == SIEMPRE and e_else == SIEMPRE:
                return False
            if e_then == SIEMPRE:
                return _needs_flag(then_) or _needs_flag(else_ + rest)
            if e_else == SIEMPRE:
                return _needs_flag(then_ + rest) or _needs_flag(else_)
            return True
    return False


class _Lowering:
    def __init__(self, program):
        self.used = _names(program)
        self.n = 0

    def _new_flag(self):
        while True:
            self.n += 1
            name = f"seguir_{self.n}"
            if name not in self.used:
                self.used.add(name)
                return name

    def lower_blocks(self, node):
        """Recorre todo el programa y baja el cuerpo de cada loop."""
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, _LOOPS):
                self.loop(n)
            if isinstance(n, Node):
                stack.extend(v for k, v in vars(n).items() if k not in _POSITION)
            elif isinstance(n, (list, tuple)):
                stack.extend(n)
            elif isinstance(n, dict):
                stack.extend(n.values())

    def loop(self, loop):
        body = loop.body.stmts
        if not _has_continue(body):
            return
        self.bandera = self._new_flag() if _needs_flag(body) else None
        new = self.lower_list(body)
        if self.bandera is not None:
            decl = _pos(LetStmt(self.bandera, _pos(BoolLit(False), loop), True), loop)
            decl.hidden = True
            new = [decl] + new
        loop.body.stmts = new

    def _unless(self, st, rest):
        """`if not bandera { rest }`: lo que sigue a `st`, si adentro no se saltó a la vuelta siguiente."""
        cond = _pos(UnaryOp("not", _pos(Ident(self.bandera), st)), st)
        return _pos(IfStmt(cond, _pos(Block(self.lower_list(rest)), st), None), st)

    def lower_list(self, stmts):
        """Las mismas sentencias sin `continue` (cada una aparece una sola vez:
        lo que sigue a un if va a una sola rama, o detrás de la bandera)."""
        out = []
        for i, st in enumerate(stmts):
            if isinstance(st, ContinueStmt):
                if self.bandera is not None:
                    out.append(_pos(AssignStmt(_pos(Ident(self.bandera), st),
                                               _pos(BoolLit(True), st)), st))
                return out
            if not (isinstance(st, IfStmt) and _has_continue([st])):
                out.append(st)
                continue
            rest = list(stmts[i + 1:])
            then_orig = st.then_block.stmts
            else_orig = st.else_block.stmts if st.else_block is not None else []
            e_then, e_else = _flag_state(then_orig), _flag_state(else_orig)
            if isinstance(st, LendStmt):
                # lo que sigue no entra al bloque: lo prestado ya volvió a su dueño
                st.then_block.stmts = self.lower_list(then_orig)
                out.append(st)
                if e_then != SIEMPRE and rest:
                    out.append(self._unless(st, rest))
            elif e_then == SIEMPRE and e_else == SIEMPRE:
                out.append(self._if(st, self.lower_list(then_orig), self.lower_list(else_orig)))
            elif e_then == SIEMPRE:
                out.append(self._if(st, self.lower_list(then_orig), self.lower_list(else_orig + rest)))
            elif e_else == SIEMPRE:
                out.append(self._if(st, self.lower_list(then_orig + rest), self.lower_list(else_orig)))
            else:
                out.append(self._if(st, self.lower_list(then_orig), self.lower_list(else_orig)))
                if rest:
                    out.append(self._unless(st, rest))
            return out
        return out

    @staticmethod
    def _if(st, then_stmts, else_stmts):
        st.then_block = _pos(Block(then_stmts), st.then_block)
        if else_stmts or st.else_block is not None:
            src = st.else_block if st.else_block is not None else st
            st.else_block = _pos(Block(else_stmts), src)
        return st


def lower_continue(program):
    """Baja todos los `continue` de los loops de `program` (lo modifica)."""
    _Lowering(program).lower_blocks(program)
