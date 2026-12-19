"""A small PL/SQL tokenizer and block-structure reader.

Not a full parser: it knows enough of the language to find subprograms,
their parameters and local declarations, assignments and the extent of each
scope. That is what the dynamic SQL checks need, and it keeps the tool
dependency-free.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# --- Tokens -------------------------------------------------------------------


@dataclass(frozen=True)
class Tok:
    kind: str  # id | qid | str | num | bind | op
    val: str  # identifiers upper-case; string literals without quotes
    line: int


_SIMPLE = re.compile(
    r"""
    (?P<ws>\s+)
    |(?P<lc>--[^\n]*)
    |(?P<bc>/\*.*?(?:\*/|\Z))
    |(?P<str>[nN]?'(?:[^']|'')*'?)
    |(?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
    |(?P<bind>:[A-Za-z][\w$#]*)
    |(?P<qid>"[^"]*"?)
    |(?P<id>\$*[A-Za-z][\w$#]*)
    |(?P<op>\|\||:=|=>|<=|>=|<>|!=|\.\.|\S)
    """,
    re.S | re.X,
)
_Q_START = re.compile(r"[nN]?[qQ]'(.)")
_Q_CLOSE = {"[": "]", "{": "}", "(": ")", "<": ">"}


def tokenize(text: str, first_line: int = 1) -> list[Tok]:
    out: list[Tok] = []
    pos, line, n = 0, first_line, len(text)
    while pos < n:
        q = _Q_START.match(text, pos)
        if q:
            close = _Q_CLOSE.get(q.group(1), q.group(1)) + "'"
            end = text.find(close, q.end())
            end = n if end < 0 else end
            out.append(Tok("str", text[q.end() : end], line))
            stop = min(n, end + 2)
            line += text.count("\n", pos, stop)
            pos = stop
            continue
        m = _SIMPLE.match(text, pos)
        if not m:  # pragma: no cover - the op branch matches any non-space
            break
        kind = m.lastgroup or "op"
        raw = m.group(0)
        if kind == "str":
            body = raw[1:] if raw[0] in "nN" else raw
            out.append(Tok("str", body[1:-1].replace("''", "'"), line))
        elif kind == "id":
            out.append(Tok("id", raw.upper(), line))
        elif kind == "qid":
            out.append(Tok("qid", raw.strip('"'), line))
        elif kind == "bind":
            out.append(Tok("bind", raw[1:].upper(), line))
        elif kind in ("num", "op"):
            out.append(Tok(kind, raw, line))
        line += raw.count("\n")
        pos = m.end()
    return out


def is_id(t: Tok, *names: str) -> bool:
    return t.kind == "id" and (not names or t.val in names)


def is_op(t: Tok, *ops: str) -> bool:
    return t.kind == "op" and t.val in ops


def match_paren(toks: list[Tok], i: int) -> int:
    """Index of the ')' that closes the '(' at i (or len(toks))."""
    depth = 0
    for j in range(i, len(toks)):
        if is_op(toks[j], "("):
            depth += 1
        elif is_op(toks[j], ")"):
            depth -= 1
            if depth == 0:
                return j
    return len(toks)


def split_top(toks: list[Tok], sep: str) -> list[list[Tok]]:
    """Split on an operator at parenthesis depth 0."""
    parts: list[list[Tok]] = [[]]
    depth = 0
    for t in toks:
        if is_op(t, "("):
            depth += 1
        elif is_op(t, ")"):
            depth -= 1
        if depth == 0 and is_op(t, sep):
            parts.append([])
        else:
            parts[-1].append(t)
    return parts


# --- Scopes ---------------------------------------------------------------------


@dataclass
class Param:
    name: str
    mode: str  # IN | OUT | IN OUT
    type: str
    position: int


@dataclass
class Scope:
    """A package, subprogram or anonymous block, with what it declares."""

    name: str  # "PKG.PROC.INNER", "PKG", or the unit name for an anonymous block
    kind: str  # package | subprogram | block
    start: int  # token index of the header
    end: int = -1  # token index of the closing END
    parent: Scope | None = None
    params: dict[str, Param] = field(default_factory=dict)
    decls: dict[str, str] = field(default_factory=dict)  # variable -> declared type
    constants: set[str] = field(default_factory=set)
    cursors: set[str] = field(default_factory=set)
    types: set[str] = field(default_factory=set)  # local TYPE / SUBTYPE names
    db_vars: set[str] = field(default_factory=set)  # filled from SELECT/FETCH INTO, cursor loops
    dict_vars: set[str] = field(default_factory=set)  # ... read from the data dictionary
    numeric_vars: set[str] = field(default_factory=set)  # numeric FOR loop indexes
    assigns: dict[str, list[list[Tok]]] = field(default_factory=dict)

    @property
    def short(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def depth(self) -> int:
        d, s = 0, self.parent
        while s is not None:
            d, s = d + 1, s.parent
        return d

    def chain(self) -> list[Scope]:
        out: list[Scope] = []
        s: Scope | None = self
        while s is not None:
            out.append(s)
            s = s.parent
        return out


_DECL_STOP = {
    "PROCEDURE",
    "FUNCTION",
    "CURSOR",
    "TYPE",
    "SUBTYPE",
    "PRAGMA",
    "END",
    "BEGIN",
    "PACKAGE",
}
_STMT_KEYWORDS = {
    "IF",
    "ELSIF",
    "ELSE",
    "LOOP",
    "WHILE",
    "FOR",
    "FORALL",
    "RETURN",
    "RAISE",
    "NULL",
    "COMMIT",
    "ROLLBACK",
    "EXIT",
    "CONTINUE",
    "OPEN",
    "CLOSE",
    "FETCH",
    "EXECUTE",
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "MERGE",
    "WITH",
    "WHEN",
    "THEN",
    "EXCEPTION",
    "GOTO",
    "PIPE",
    "SAVEPOINT",
    "LOCK",
    "SET",
}


def _parse_params(toks: list[Tok]) -> dict[str, Param]:
    params: dict[str, Param] = {}
    for pos, part in enumerate(split_top(toks, ",")):
        words = [t for t in part]
        if not words or words[0].kind not in ("id", "qid"):
            continue
        name = words[0].val.upper()
        k, mode = 1, "IN"
        if k < len(words) and is_id(words[k], "IN"):
            k += 1
            if k < len(words) and is_id(words[k], "OUT"):
                mode, k = "IN OUT", k + 1
        elif k < len(words) and is_id(words[k], "OUT"):
            mode, k = "OUT", k + 1
        if k < len(words) and is_id(words[k], "NOCOPY"):
            k += 1
        type_toks = []
        for t in words[k:]:
            if is_id(t, "DEFAULT") or is_op(t, ":="):
                break
            type_toks.append(t.val)
        params[name] = Param(name, mode, " ".join(type_toks).upper(), pos)
    return params


@dataclass
class _Frame:
    kind: str  # scope | block | case
    scope: Scope | None
    awaiting_begin: bool


@dataclass
class Unit:
    """One source unit (package body, procedure, APEX code block ...) read into scopes."""

    name: str
    toks: list[Tok]
    scopes: list[Scope]
    top: Scope  # pseudo scope covering the whole unit

    def scope_at(self, i: int) -> Scope:
        """The innermost scope containing token i."""
        best = self.top
        for s in self.scopes:
            if s.start <= i <= s.end and s.start >= best.start:
                best = s
        return best


def read_unit(name: str, toks: list[Tok]) -> Unit:
    """Find scopes, declarations and assignments."""
    top = Scope(name, "block", 0, len(toks))
    scopes: list[Scope] = []
    frames: list[_Frame] = []
    in_decl = False  # inside the declaration section of the current scope
    stmt_start = True
    i, n = 0, len(toks)

    def current() -> Scope:
        for f in reversed(frames):
            if f.scope is not None:
                return f.scope
        return top

    def open_scope(kind: str, sname: str, start: int, params: dict[str, Param]) -> Scope:
        parent = current()
        full = sname if parent is top else f"{parent.name}.{sname}"
        s = Scope(full, kind, start, parent=None if parent is top else parent, params=params)
        scopes.append(s)
        frames.append(_Frame("scope", s, True))
        return s

    while i < n:
        t = toks[i]
        # Conditional-compilation and inquiry directives ($if/$then/$else/$elsif/
        # $end/$error, $$name) are not block structure or declarations: skip them so
        # they neither pop frames nor get mistaken for a variable declaration.
        if t.kind == "id" and t.val.startswith("$"):
            i += 1
            stmt_start = False
            continue
        # -- headers -------------------------------------------------------
        if is_id(t, "PACKAGE", "TYPE") and i + 1 < n and (t.val == "PACKAGE" or is_id(toks[i + 1], "BODY")):
            j = i + 1
            if is_id(toks[j], "BODY"):
                j += 1
            # name, possibly SCHEMA.NAME, then anything up to IS/AS
            pname = ""
            while j < n and not is_id(toks[j], "IS", "AS") and not is_op(toks[j], ";"):
                if (
                    toks[j].kind in ("id", "qid")
                    and not pname
                    or (j > 0 and is_op(toks[j - 1], ".") and toks[j].kind in ("id", "qid"))
                ):
                    pname = toks[j].val.upper()
                j += 1
            if (
                j < n
                and is_id(toks[j], "IS", "AS")
                and pname
                and not (j + 1 < n and is_id(toks[j + 1], "OBJECT", "TABLE", "VARRAY", "REF", "RECORD"))
            ):
                open_scope("package", pname, i, {})
                in_decl, stmt_start = True, True
                i = j + 1
                continue
            i += 1
            stmt_start = False
            continue
        if is_id(t, "PROCEDURE", "FUNCTION") and not (i > 0 and is_id(toks[i - 1], "END", "DROP")):
            j = i + 1
            sname = ""
            while j < n and toks[j].kind in ("id", "qid"):
                sname = toks[j].val.upper()
                if j + 1 < n and is_op(toks[j + 1], "."):
                    j += 2
                    continue
                j += 1
                break
            params: dict[str, Param] = {}
            if j < n and is_op(toks[j], "("):
                close = match_paren(toks, j)
                params = _parse_params(toks[j + 1 : close])
                j = close + 1
            depth = 0
            while j < n:
                tj = toks[j]
                if is_op(tj, "("):
                    depth += 1
                elif is_op(tj, ")"):
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and (is_id(tj, "IS", "AS") or is_op(tj, ";", ",")):
                    break
                j += 1
            if (
                j < n
                and is_id(toks[j], "IS", "AS")
                and sname
                and not (j + 1 < n and is_id(toks[j + 1], "LANGUAGE", "EXTERNAL"))
            ):
                open_scope("subprogram", sname, i, params)
                in_decl, stmt_start = True, True
                i = j + 1
                continue
            i = j + 1 if j < n else n
            stmt_start = True
            continue
        if is_id(t, "TRIGGER") and i + 1 < n and toks[i + 1].kind in ("id", "qid"):
            # the trigger body is the next DECLARE/BEGIN block; name it after the trigger
            j = i + 1
            tname = toks[j].val.upper()
            while j + 2 < n and is_op(toks[j + 1], "."):
                j += 2
                tname = toks[j].val.upper()
            while j < n and not is_id(toks[j], "DECLARE", "BEGIN", "COMPOUND"):
                j += 1
            if j < n and is_id(toks[j], "DECLARE", "BEGIN"):
                s = open_scope("subprogram", tname, i, {})
                frames[-1].awaiting_begin = is_id(toks[j], "DECLARE")
                in_decl = is_id(toks[j], "DECLARE")
                i = j + 1
                stmt_start = True
                continue
            i = j
            continue
        if is_id(t, "DECLARE"):
            parent = current()
            s = Scope(parent.name, "block", i, parent=None if parent is top else parent)
            scopes.append(s)
            frames.append(_Frame("scope", s, True))
            in_decl, stmt_start = True, True
            i += 1
            continue
        if is_id(t, "BEGIN"):
            if frames and frames[-1].kind == "scope" and frames[-1].awaiting_begin:
                frames[-1].awaiting_begin = False
            else:
                frames.append(_Frame("block", None, False))
            in_decl, stmt_start = False, True
            i += 1
            continue
        if is_id(t, "CASE"):
            frames.append(_Frame("case", None, False))
            i += 1
            stmt_start = False
            continue
        if is_id(t, "END"):
            nxt = toks[i + 1] if i + 1 < n else None
            if nxt is not None and is_id(nxt, "IF", "LOOP"):
                i += 2
                continue
            if frames:
                f = frames.pop()
                if f.scope is not None:
                    f.scope.end = i
            in_decl = bool(frames and frames[-1].kind == "scope" and frames[-1].awaiting_begin)
            i += 1
            if nxt is not None and is_id(nxt, "CASE"):
                i += 1
            stmt_start = False
            continue
        if is_op(t, ";"):
            stmt_start = True
            i += 1
            continue

        scope = current()
        # -- declarations ------------------------------------------------------
        if in_decl and stmt_start and t.kind in ("id", "qid") and t.val.upper() not in _DECL_STOP:
            j = i + 1
            if j < n and toks[j].kind in ("id", "qid"):
                vname = t.val.upper()
                constant = is_id(toks[j], "CONSTANT")
                if constant:
                    j += 1
                type_toks: list[str] = []
                while j < n and not is_op(toks[j], ";", ":=") and not is_id(toks[j], "DEFAULT"):
                    type_toks.append(toks[j].val)
                    j += 1
                scope.decls[vname] = " ".join(type_toks).upper()
                if constant:
                    scope.constants.add(vname)
                if j < n and (is_op(toks[j], ":=") or is_id(toks[j], "DEFAULT")):
                    k = j + 1
                    expr: list[Tok] = []
                    while k < n and not is_op(toks[k], ";"):
                        expr.append(toks[k])
                        k += 1
                    scope.assigns.setdefault(vname, []).append(expr)
                    j = k
                i = j
                stmt_start = False
                continue
        if in_decl and stmt_start and is_id(t, "CURSOR") and i + 1 < n:
            scope.cursors.add(toks[i + 1].val.upper())
        if in_decl and stmt_start and is_id(t, "TYPE", "SUBTYPE") and i + 1 < n:
            scope.types.add(toks[i + 1].val.upper())
        # -- assignments ---------------------------------------------------------
        if not in_decl and stmt_start and t.kind in ("id", "qid") and t.val.upper() not in _STMT_KEYWORDS:
            j = i + 1
            # target: name, name(i), name.field, name(i).field
            while j < n and (is_op(toks[j], ".") or is_op(toks[j], "(")):
                if is_op(toks[j], "("):
                    j = match_paren(toks, j) + 1
                else:
                    j += 2
            if j < n and is_op(toks[j], ":="):
                k = j + 1
                expr = []
                while k < n and not is_op(toks[k], ";"):
                    expr.append(toks[k])
                    k += 1
                _owner(scope, t.val.upper()).assigns.setdefault(t.val.upper(), []).append(expr)
                i = k
                continue
        # -- values read from the database -------------------------------------
        if is_id(t, "INTO"):
            j = i + 1
            from_dict = _reads_dictionary(toks, i, n)
            while j < n and toks[j].kind in ("id", "qid"):
                vname = toks[j].val.upper()
                _owner(scope, vname).db_vars.add(vname)
                if from_dict:
                    _owner(scope, vname).dict_vars.add(vname)
                j += 1
                while j < n and (is_op(toks[j], ".") or is_op(toks[j], "(")):
                    j = match_paren(toks, j) + 1 if is_op(toks[j], "(") else j + 2
                if j < n and is_op(toks[j], ","):
                    j += 1
                else:
                    break
        if is_id(t, "FOR") and i + 2 < n and toks[i + 1].kind == "id" and is_id(toks[i + 2], "IN"):
            var = toks[i + 1].val
            j = i + 3
            if j < n and is_id(toks[j], "REVERSE"):
                j += 1
            nxt = toks[j] if j < n else None
            if nxt is not None and (
                (is_op(nxt, "(") and j + 1 < n and is_id(toks[j + 1], "SELECT", "WITH"))
                or (nxt.kind == "id" and not (j + 1 < n and is_op(toks[j + 1], "..")))
            ):
                scope.db_vars.add(var)
                if is_op(nxt, "(") and _reads_dictionary(toks, j + 1, match_paren(toks, j)):
                    scope.dict_vars.add(var)
            else:
                scope.numeric_vars.add(var)
        stmt_start = is_id(t, "THEN", "ELSE", "LOOP")
        i += 1

    for s in scopes:
        if s.end < 0:
            s.end = n
    return Unit(name, toks, scopes, top)


_DICTIONARY = re.compile(r"^(USER|ALL|DBA|CDB)_\w+$|^V\$\w+$|^GV\$\w+$")


def _reads_dictionary(toks: list[Tok], i: int, stop: int) -> bool:
    """Does the query between i and stop select FROM a data dictionary view?"""
    depth = 0
    for j in range(i, min(stop, len(toks))):
        t = toks[j]
        if is_op(t, "("):
            depth += 1
        elif is_op(t, ")"):
            depth -= 1
        elif depth == 0 and is_id(t, "FROM") and j + 1 < len(toks):
            k = j + 1
            if k + 2 < len(toks) and is_op(toks[k + 1], "."):
                k += 2  # SYS.DBA_TABLES
            return toks[k].kind == "id" and bool(_DICTIONARY.match(toks[k].val))
        elif is_op(t, ";"):
            break
    return False


def _owner(scope: Scope, var: str) -> Scope:
    """The scope that declares var (or the innermost one if none does)."""
    for s in scope.chain():
        if var in s.decls or var in s.params:
            return s
    return scope
