"""Find SQL injection risks in dynamic SQL.

For every place that runs a SQL or PL/SQL string (EXECUTE IMMEDIATE, OPEN ...
FOR, DBMS_SQL.PARSE, APEX_EXEC, APEX "function body returning SQL") the
string expression is traced back to where its parts come from:

  parameter       a value passed in by the caller                     high
  APEX item       session state (:P1_X, V('P1_X'), &P1_X.)            high
  database value  read with SELECT/FETCH INTO or a cursor loop         medium
                  (second-order injection)
  dictionary      an object name read from USER_/ALL_/DBA_ views      low
                  (quoted identifiers can still carry odd text)
  date value      implicit conversion uses the session NLS format      low
                  (lateral SQL injection)
  untraced        a package constant or function result elsewhere      low

Values passed through DBMS_ASSERT (ENQUOTE_LITERAL, ENQUOTE_NAME,
SIMPLE_SQL_NAME, QUALIFIED_SQL_NAME, SQL_OBJECT_NAME, SCHEMA_NAME) or
APEX_ESCAPE.ENQUOTE_LITERAL/ENQUOTE_NAME, numbers, and bind variables in a
USING clause are safe. DBMS_ASSERT.NOOP is not a sanitiser.

A parameter of a private or nested subprogram is followed to its call sites in
the same unit: when every caller passes a constant the finding drops to low.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, i18n
from .plsql_lex import Scope, Tok, Unit, is_id, is_op, match_paren, read_unit, split_top, tokenize

SEVERITY = {"high": 3, "medium": 2, "low": 1}

_NUMERIC = re.compile(
    r"^(NUMBER|INTEGER|INT|PLS_INTEGER|BINARY_INTEGER|SIMPLE_INTEGER|NATURALN?|POSITIVEN?|SIGNTYPE"
    r"|BINARY_FLOAT|BINARY_DOUBLE|FLOAT|DECIMAL|DEC|NUMERIC|SMALLINT|REAL|BOOLEAN)\b"
)
_DATE = re.compile(r"^(DATE|TIMESTAMP|INTERVAL)\b")
# A ref cursor is an already-compiled statement, not a SQL string.
_REFCURSOR = re.compile(r"\b(SYS_REFCURSOR|REF\s+CURSOR)\b")
_SANITISERS = {
    "DBMS_ASSERT.ENQUOTE_LITERAL",
    "DBMS_ASSERT.ENQUOTE_NAME",
    "DBMS_ASSERT.SIMPLE_SQL_NAME",
    "DBMS_ASSERT.QUALIFIED_SQL_NAME",
    "DBMS_ASSERT.SQL_OBJECT_NAME",
    "DBMS_ASSERT.SCHEMA_NAME",
    "APEX_ESCAPE.ENQUOTE_LITERAL",
    "APEX_ESCAPE.ENQUOTE_NAME",
}
_SAFE_FUNCS = {"TO_NUMBER", "LENGTH", "LENGTHB", "INSTR", "COUNT", "SYSDATE", "ABS", "ROUND", "TRUNC", "MOD"}
_APEX_ITEM_FUNCS = {"V", "NV", "APEX_UTIL.GET_SESSION_STATE", "APEX_UTIL.GET_NUMERIC_SESSION_STATE"}
# Built-in substitution strings that are numeric or set by APEX itself.
_SAFE_SUBST = {
    "APP_ID",
    "APP_PAGE_ID",
    "APP_SESSION",
    "SESSION",
    "APP_ALIAS",
    "DEBUG",
    "APP_IMAGES",
    "WORKSPACE_ID",
}
_SUBST = re.compile(r"(?<![&\w])&([A-Za-z][\w$#]*)\.")

# (function, position of the SQL text argument (0-based), named parameter)
_SINK_CALLS = {
    "DBMS_SQL.PARSE": (1, "STATEMENT"),
    "APEX_EXEC.OPEN_QUERY_CONTEXT": (None, "P_SQL_QUERY"),
    "APEX_EXEC.EXECUTE_PLSQL": (0, "P_PLSQL_CODE"),
    "APEX_EXEC.EXECUTE_DML": (None, "P_SQL"),
    "APEX_COLLECTION.CREATE_COLLECTION_FROM_QUERY": (1, "P_QUERY"),
    "APEX_COLLECTION.CREATE_COLLECTION_FROM_QUERY_B": (1, "P_QUERY"),
    "DBMS_XMLGEN.GETXML": (0, "SQLQUERY"),
    "DBMS_XMLGEN.NEWCONTEXT": (0, "QUERYSTRING"),
}


@dataclass(frozen=True)
class Taint:
    kind: str  # parameter | apex-item | database | date | untraced
    detail: str
    severity: str


@dataclass
class Finding:
    unit: str
    subprogram: str
    file: str
    line: int
    sink: str
    expression: str
    severity: str
    reasons: list[str] = field(default_factory=list)
    reachable_from: list[str] = field(default_factory=list)

    def key(self) -> tuple[int, str, str, int]:
        return (-SEVERITY[self.severity], self.unit, self.file, self.line)


@dataclass
class Source:
    """A piece of code to check."""

    name: str  # unit name (package, procedure) or APEX component
    text: str
    file: str = ""
    first_line: int = 1
    apex: bool = False  # APEX code: bind variables are session state


# --- classification ---------------------------------------------------------------


class _Ctx:
    def __init__(self, unit: Unit, src: Source) -> None:
        self.unit, self.src = unit, src
        self.active: set[tuple[str, str]] = set()  # (scope, variable) being resolved

    def classify(self, toks: list[Tok], scope: Scope) -> set[Taint]:
        if self._enquoted(toks):
            return set()
        parts = split_top(toks, "||")
        out: set[Taint] = set()
        for part in parts:
            out |= self._operand(part, scope)
        return out

    @staticmethod
    def _strip_parens(toks: list[Tok]) -> list[Tok]:
        toks = [t for t in toks]
        while len(toks) >= 2 and is_op(toks[0], "(") and match_paren(toks, 0) == len(toks) - 1:
            toks = toks[1:-1]
        return toks

    def _enquoted(self, toks: list[Tok]) -> bool:
        """True for the manual equivalent of DBMS_ASSERT.ENQUOTE_LITERAL: a value wrapped
        in single quotes with its inner single quotes doubled, e.g.
        ``'''' || replace(x, '''', '''''') || ''''``. Such a value is a safe SQL literal."""
        parts = [self._strip_parens(p) for p in split_top(toks, "||")]
        if len(parts) < 2:
            return False
        # The first literal must open the wrapped literal (end with a single quote) and
        # the last must close it (start with one); the middle supplies the escaped value.
        opens = len(parts[0]) == 1 and parts[0][0].kind == "str" and parts[0][0].val.endswith("'")
        closes = len(parts[-1]) == 1 and parts[-1][0].kind == "str" and parts[-1][0].val.startswith("'")
        if not (opens and closes):
            return False
        for p in parts[1:-1]:
            if len(p) == 1 and p[0].kind in ("str", "num"):
                continue
            if self._is_quote_doubling(p):
                continue
            return False
        return True

    def _is_quote_doubling(self, toks: list[Tok]) -> bool:
        """``replace(x, '''', '''''')`` -- every single quote in x doubled."""
        name, i = self._name(toks, 0)
        if name != "REPLACE" or i >= len(toks) or not is_op(toks[i], "("):
            return False
        close = match_paren(toks, i)
        if close != len(toks) - 1:
            return False
        args = split_top(toks[i + 1 : close], ",")
        return (
            len(args) == 3
            and len(args[1]) == 1
            and args[1][0].kind == "str"
            and args[1][0].val == "'"
            and len(args[2]) == 1
            and args[2][0].kind == "str"
            and args[2][0].val == "''"
        )

    def _operand(self, toks: list[Tok], scope: Scope) -> set[Taint]:
        toks = [t for t in toks]
        while len(toks) >= 2 and is_op(toks[0], "(") and match_paren(toks, 0) == len(toks) - 1:
            toks = toks[1:-1]
        if not toks:
            return set()
        if len(toks) == 1 and toks[0].kind in ("str", "num"):
            return set()
        if is_id(toks[0], "CASE"):
            return self._case(toks, scope)
        if any(is_op(t, "+", "-", "*", "/") for t in toks) and not any(t.kind == "str" for t in toks):
            return set()  # arithmetic yields a number
        head, i = self._name(toks, 0)
        if head and i < len(toks) and is_op(toks[i], "("):
            close = match_paren(toks, i)
            args = split_top(toks[i + 1 : close], ",")
            rest = toks[close + 1 :]
            res = self._call(head, args, scope)
            if rest and head.split(".")[0] in self._all_vars(scope):
                res = self._var(head.split(".")[0], scope)  # collection element: l_tab(i).col
            return res
        if toks[0].kind == "bind":
            return self._bind(toks[0])
        if head:
            base = head.split(".")[0]
            if "." in head and base in self._db_records(scope):
                if base in self._dict_records(scope):
                    return {
                        Taint("dictionary", f"object name {head.lower()} from the data dictionary", "low")
                    }
                return {Taint("database", f"column {head.lower()} read from the database", "medium")}
            if "." in head and base not in self._all_vars(scope):
                return {Taint("untraced", f"{head.lower()} (defined elsewhere)", "low")}
            return self._var(base, scope)
        # anything else: collect what it refers to
        out: set[Taint] = set()
        for t in toks:
            if t.kind == "bind":
                out |= self._bind(t)
            elif t.kind == "id" and t.val in self._all_vars(scope):
                out |= self._var(t.val, scope)
        return out

    def _name(self, toks: list[Tok], i: int) -> tuple[str, int]:
        parts: list[str] = []
        while i < len(toks) and toks[i].kind in ("id", "qid"):
            parts.append(toks[i].val.upper())
            i += 1
            if i < len(toks) - 1 and is_op(toks[i], "."):
                i += 1
            else:
                break
        name = ".".join(parts)
        if name.startswith("SYS."):
            name = name[4:]
        return name, i

    def _case(self, toks: list[Tok], scope: Scope) -> set[Taint]:
        out: set[Taint] = set()
        seg: list[Tok] | None = None
        depth = 0
        for t in toks[1:]:
            if is_op(t, "("):
                depth += 1
            elif is_op(t, ")"):
                depth -= 1
            if depth == 0 and is_id(t, "THEN", "ELSE"):
                if seg is not None:
                    out |= self.classify(seg, scope)
                seg = []
            elif depth == 0 and is_id(t, "WHEN", "END"):
                if seg is not None:
                    out |= self.classify(seg, scope)
                seg = None
            elif seg is not None:
                seg.append(t)
        return out

    def _bind(self, t: Tok) -> set[Taint]:
        if t.val in ("NEW", "OLD"):
            return {Taint("database", f":{t.val.lower()} row value", "medium")}
        if self.src.apex:
            return {Taint("apex-item", f"APEX item {t.val}", "high")}
        return {Taint("untraced", f"bind :{t.val.lower()}", "low")}

    def _call(self, name: str, args: list[list[Tok]], scope: Scope) -> set[Taint]:
        if name in _SANITISERS:
            return set()
        if name == "DBMS_ASSERT.NOOP":
            inner = self.classify(args[0], scope) if args else set()
            return {
                Taint(t.kind, t.detail + " (DBMS_ASSERT.NOOP does not sanitise)", t.severity) for t in inner
            }
        if name in _APEX_ITEM_FUNCS:
            item = args[0][0].val if args and args[0] and args[0][0].kind == "str" else "?"
            return {Taint("apex-item", f"APEX item {item.upper()}", "high")}
        if name in _SAFE_FUNCS:
            return set()
        if name in ("TO_CHAR", "TO_NCHAR") and args:
            inner = self.classify(args[0], scope)
            if len(args) >= 2:  # explicit format: no NLS dependence
                inner = {t for t in inner if t.kind != "date"}
            return inner
        if name in self._all_vars(scope):
            return self._var(name, scope)  # collection element l_tab(i)
        constructor = any(name in s.types for s in [*scope.chain(), self.unit.top])
        # A local function whose RETURN value carries no taint in its own scope cannot
        # launder taint from its arguments: the result is independent of what is passed
        # (e.g. a query built from literal templates with the arguments bound via USING).
        if not _is_builtin(name) and not constructor and self._local_function(name):
            return set()
        out: set[Taint] = set()
        for a in args:
            # named notation p => value
            if len(a) > 2 and is_op(a[1], "=>"):
                a = a[2:]
            out |= self.classify(a, scope)
        if not out and not _is_builtin(name) and not constructor:
            out.add(Taint("untraced", f"result of {name.lower()}()", "low"))
        return out

    def _local_function(self, name: str) -> bool:
        """A function of the same unit whose RETURN expressions carry no taint
        (all constant/literal, or built only from bound or sanitised parts)."""
        for s in self.unit.scopes:
            if s.short == name and s.kind == "subprogram":
                rets = _returns(self.unit, s)
                return bool(rets) and all(not self.classify(r, s) for r in rets)
        return False

    def _all_vars(self, scope: Scope) -> set[str]:
        out: set[str] = set()
        for s in [*scope.chain(), self.unit.top]:
            out |= set(s.decls) | set(s.params) | s.db_vars | s.numeric_vars | set(s.assigns)
        return out

    def _db_records(self, scope: Scope) -> set[str]:
        out: set[str] = set()
        for s in [*scope.chain(), self.unit.top]:
            out |= s.db_vars
        return out

    def _dict_records(self, scope: Scope) -> set[str]:
        out: set[str] = set()
        for s in [*scope.chain(), self.unit.top]:
            out |= s.dict_vars
        return out

    def _var(self, var: str, scope: Scope) -> set[Taint]:
        for s in [*scope.chain(), self.unit.top]:
            if var in s.numeric_vars:
                return set()
            if var in s.params:
                p = s.params[var]
                if _NUMERIC.match(p.type) or _REFCURSOR.search(p.type):
                    return set()
                if _DATE.match(p.type):
                    return {Taint("date", f"date parameter {var.lower()} (NLS format)", "low")}
                return {Taint("parameter", f"{s.name}:{var}", "high")}
            if var in s.decls or var in s.db_vars or var in s.assigns:
                typ = s.decls.get(var, "")
                if _NUMERIC.match(typ) or _REFCURSOR.search(typ):
                    return set()
                key = (s.name + str(s.start), var)
                if key in self.active:
                    return set()
                self.active.add(key)
                try:
                    out: set[Taint] = set()
                    if var in s.dict_vars:
                        out.add(Taint("dictionary", f"{var.lower()} from the data dictionary", "low"))
                    elif var in s.db_vars:
                        out.add(Taint("database", f"{var.lower()} read from the database", "medium"))
                    for expr in s.assigns.get(var, []):
                        out |= self.classify(expr, self.unit.scope_at(_index(self.unit, expr)))
                    if _DATE.match(typ) and not out:
                        out.add(Taint("date", f"date variable {var.lower()} (NLS format)", "low"))
                    return out
                finally:
                    self.active.discard(key)
        if self.src.apex and re.fullmatch(r"P\d+_[\w$#]+|G_[\w$#]+", var):
            return {Taint("apex-item", f"APEX item {var}", "high")}
        return {Taint("untraced", f"{var.lower()} (not declared here)", "low")}


def _is_builtin(name: str) -> bool:
    return name in {
        "UPPER",
        "LOWER",
        "TRIM",
        "LTRIM",
        "RTRIM",
        "SUBSTR",
        "REPLACE",
        "INITCAP",
        "NVL",
        "NVL2",
        "COALESCE",
        "CONCAT",
        "LPAD",
        "RPAD",
        "TRANSLATE",
        "REGEXP_REPLACE",
        "REGEXP_SUBSTR",
        "DECODE",
        "CHR",
        "UNISTR",
        "RAWTOHEX",
        "TO_CLOB",
        "DBMS_LOB.SUBSTR",
    }


def _index(unit: Unit, expr: list[Tok]) -> int:
    if not expr:
        return 0
    first = expr[0]
    for i, t in enumerate(unit.toks):
        if t is first:
            return i
    return 0


def _returns(unit: Unit, s: Scope) -> list[list[Tok]]:
    out: list[list[Tok]] = []
    toks = unit.toks
    i = s.start + 1
    while i < s.end:
        if (
            is_id(toks[i], "RETURN")
            and i + 1 < s.end
            and not is_op(toks[i + 1], ";")
            and unit.scope_at(i) is s
        ):
            j = i + 1
            # skip the RETURN type of the header
            if i < s.start + 3 or (i > 0 and is_op(toks[i - 1], ")")):
                i += 1
                continue
            expr: list[Tok] = []
            while j < s.end and not is_op(toks[j], ";"):
                expr.append(toks[j])
                j += 1
            out.append(expr)
            i = j
        i += 1
    return out


# --- sinks ------------------------------------------------------------------------


def _sinks(unit: Unit, src: Source) -> list[tuple[int, str, list[Tok]]]:
    """(token index, sink description, SQL expression tokens)."""
    toks, n = unit.toks, len(unit.toks)
    out: list[tuple[int, str, list[Tok]]] = []
    for i, t in enumerate(toks):
        if is_id(t, "EXECUTE") and i + 1 < n and is_id(toks[i + 1], "IMMEDIATE"):
            expr = _until(toks, i + 2, {"INTO", "USING", "RETURNING", "RETURN", "BULK"})
            out.append((i, "EXECUTE IMMEDIATE", expr))
        elif is_id(t, "OPEN") and i + 2 < n and is_id(toks[i + 2], "FOR"):
            expr = _until(toks, i + 3, {"USING"})
            if expr and not is_id(expr[0], "SELECT", "WITH") and not is_op(expr[0], "("):
                out.append((i, "OPEN ... FOR", expr))
        elif t.kind == "id" and i + 3 < n and is_op(toks[i + 1], "."):
            name = f"{t.val}.{toks[i + 2].val}" if toks[i + 2].kind == "id" else ""
            if name in _SINK_CALLS and is_op(toks[i + 3], "("):
                pos, named = _SINK_CALLS[name]
                close = match_paren(toks, i + 3)
                args = split_top(toks[i + 4 : close], ",")
                arg = None
                for a in args:
                    if len(a) > 2 and is_id(a[0], named) and is_op(a[1], "=>"):
                        arg = a[2:]
                if (
                    arg is None
                    and pos is not None
                    and pos < len(args)
                    and not (len(args[pos]) > 1 and is_op(args[pos][1], "=>"))
                ):
                    arg = args[pos]
                if arg:
                    out.append((i, name, arg))
        elif src.apex and is_id(t, "RETURN") and unit.scope_at(i) is unit.top:
            expr = _until(toks, i + 1, set())
            if any(x.kind == "str" and re.search(r"\b(select|with)\b", x.val, re.I) for x in expr):
                out.append((i, "function body returning SQL", expr))
    return out


def _until(toks: list[Tok], i: int, stop: set[str]) -> list[Tok]:
    out: list[Tok] = []
    depth = 0
    while i < len(toks):
        t = toks[i]
        if is_op(t, "("):
            depth += 1
        elif is_op(t, ")"):
            depth -= 1
        if depth <= 0 and (is_op(t, ";") or (t.kind == "id" and t.val in stop)):
            break
        out.append(t)
        i += 1
    return out


def _text(toks: list[Tok]) -> str:
    parts: list[str] = []
    for t in toks:
        if t.kind == "str":
            parts.append("'" + t.val.replace("'", "''") + "'")
        elif t.kind == "bind":
            parts.append(":" + t.val.lower())
        elif t.kind == "id":
            parts.append(t.val.lower())
        else:
            parts.append(t.val)
    s = " ".join(parts)
    s = re.sub(r"(\w)\s+\(", r"\1(", s)
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+([),])", r"\1", s)
    s = re.sub(r"\s*\.\s*", ".", s)
    return s if len(s) <= 160 else s[:157] + "..."


# --- call sites --------------------------------------------------------------------


def _call_site_taints(ctx: _Ctx, scope: Scope, param: str) -> tuple[int, set[Taint]] | None:
    """Taints of the arguments passed for `param` at every call of `scope` in the unit."""
    p = scope.params.get(param)
    if p is None:
        return None
    toks = ctx.unit.toks
    calls, out = 0, set()
    for i, t in enumerate(toks):
        if not is_id(t, scope.short) or i == 0 or scope.start <= i <= scope.start + 2:
            continue
        if is_id(toks[i - 1], "PROCEDURE", "FUNCTION", "END"):
            continue
        if i + 1 >= len(toks) or not is_op(toks[i + 1], "("):
            continue
        close = match_paren(toks, i + 1)
        args = split_top(toks[i + 2 : close], ",")
        arg = None
        for a in args:
            if len(a) > 2 and is_id(a[0], param) and is_op(a[1], "=>"):
                arg = a[2:]
        if (
            arg is None
            and p.position < len(args)
            and not (len(args[p.position]) > 1 and is_op(args[p.position][1], "=>"))
        ):
            arg = args[p.position]
        if arg is None:
            continue
        calls += 1
        caller = ctx.unit.scope_at(i)
        out |= {
            x if x.kind == "parameter" else Taint(x.kind, f"{x.detail} in {caller.name.lower()}", x.severity)
            for x in ctx.classify(arg, caller)
        }
    return (calls, out) if calls else None


def _scope_by_name(unit: Unit, name: str) -> Scope | None:
    for s in unit.scopes:
        if s.name == name:
            return s
    return None


# --- entry point -------------------------------------------------------------------


def _refine(
    ctx: _Ctx,
    specs: dict[str, set[str]],
    taints: set[Taint],
    depth: int = 0,
    seen: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[set[Taint], list[str]]:
    """Follow parameters of private subprograms to their call sites, recursively."""
    unit = ctx.unit
    out: set[Taint] = set()
    notes: list[str] = []
    for t in taints:
        if t.kind != "parameter" or ":" not in t.detail:
            out.add(t)
            continue
        sname, pname = t.detail.split(":", 1)
        pname, _, extra = pname.partition(" ")
        label = f"parameter {pname.lower()} of {sname.lower()}" + (f" {extra}" if extra else "")
        if (sname, pname) in seen or depth > 6:
            out.add(Taint("parameter", f"{label} (recursive call)", "medium"))
            continue
        owner = _scope_by_name(unit, sname)
        if owner is None:
            out.add(Taint("parameter", label, "high"))
            continue
        pkg = owner.name.split(".")[0]
        private = (
            owner.depth > 1
            or (owner.parent is not None and owner.parent.kind != "package")
            or (owner.depth == 1 and pkg in specs and owner.short not in specs[pkg])
        )
        sites = _call_site_taints(ctx, owner, pname)
        if private and sites is not None:
            calls, raw = sites
            if raw:
                sub, _ = _refine(ctx, specs, raw, depth + 1, seen | {(sname, pname)})
                out |= {Taint(x.kind, f"{label} <- {x.detail}", x.severity) for x in sub}
            else:
                out.add(
                    Taint(
                        "parameter",
                        f"{label}; "
                        + ("the only call site passes" if calls == 1 else f"all {calls} call sites pass")
                        + " constants",
                        "low",
                    )
                )
        elif private:
            out.add(Taint("parameter", f"{label} (private, no call sites found)", "medium"))
        else:
            out.add(Taint("parameter", f"{label} (public: any caller)", "high"))
            if sites is not None and sites[1]:
                sub, _ = _refine(ctx, specs, sites[1], depth + 1, seen | {(sname, pname)})
                notes += sorted(f"also called with {x.kind}: {x.detail}" for x in sub)
    return out, notes


def check(src: Source, specs: dict[str, set[str]] | None = None) -> list[Finding]:
    """Check one source. `specs` maps package names to the subprograms their
    specification declares; a subprogram missing from its spec is private."""
    specs = specs or {}
    toks = tokenize(src.text, src.first_line)
    unit = read_unit(src.name, toks)
    ctx = _Ctx(unit, src)
    findings: list[Finding] = []
    for i, sink, expr in _sinks(unit, src):
        scope = unit.scope_at(i)
        taints = ctx.classify(expr, scope)
        refined, notes = _refine(ctx, specs, taints)
        if not refined:
            continue
        sev = max(refined, key=lambda x: SEVERITY[x.severity]).severity
        sub = scope.name if scope is not unit.top else src.name
        findings.append(
            Finding(
                unit=src.name,
                subprogram=sub,
                file=src.file,
                line=toks[i].line,
                sink=sink,
                expression=_text(expr),
                severity=sev,
                reasons=sorted({f"{x.kind}: {x.detail}" for x in refined}) + notes,
            )
        )
    if src.apex:
        findings += _substitutions(src)
    return sorted(findings, key=Finding.key)


def _substitutions(src: Source) -> list[Finding]:
    """&ITEM. substitution strings inside code are replaced before the code is parsed."""
    out: list[Finding] = []
    clean = re.sub(r"--[^\n]*|/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), src.text, flags=re.S)
    for m in _SUBST.finditer(clean):
        item = m.group(1).upper()
        if item in _SAFE_SUBST:
            continue
        line = src.first_line + clean.count("\n", 0, m.start())
        snippet = src.text.splitlines()[line - src.first_line].strip()
        out.append(
            Finding(
                unit=src.name,
                subprogram=src.name,
                file=src.file,
                line=line,
                sink="substitution string in code",
                expression=snippet if len(snippet) <= 160 else snippet[:157] + "...",
                severity="high",
                reasons=[f"apex-item: &{item}. is pasted into the code text; use the bind variable :{item}"],
            )
        )
    return out


# --- collecting sources ---------------------------------------------------------------

_CREATE = re.compile(
    r"^\s*create\s+(?:or\s+replace\s+)?(?:(?:non)?editionable\s+)?"
    r"(package\s+body|package|procedure|function|trigger|type\s+body)\s+"
    r"(?:\"?[\w$#]+\"?\s*\.\s*)?\"?([\w$#]+)",
    re.I | re.M,
)
_SPEC = re.compile(
    r"(?:create\s+(?:or\s+replace\s+)?(?:(?:non)?editionable\s+)?)?package\s+(?!body\b)"
    r"(?:\"?[\w$#]+\"?\s*\.\s*)?\"?([\w$#]+)\"?[^;]*?\b(?:is|as)\b(.*?)\bend\b(?:\s+\"?\1\"?)?\s*;",
    re.I | re.S,
)
_SPEC_MEMBER = re.compile(r"\b(?:procedure|function)\s+\"?([\w$#]+)", re.I)
SOURCE_SUFFIXES = {".sql", ".pks", ".pkb", ".pkg", ".plb", ".prc", ".fnc", ".trg", ".tps", ".tpb"}


def specs_of(texts: list[str]) -> dict[str, set[str]]:
    """Subprograms declared in each package specification found in the texts."""
    out: dict[str, set[str]] = {}
    for text in texts:
        clean = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
        for m in _SPEC.finditer(clean):
            out.setdefault(m.group(1).upper(), set()).update(
                x.upper() for x in _SPEC_MEMBER.findall(m.group(2))
            )
    return out


def unit_name(text: str, fallback: str) -> str:
    """PKG for a package body, NAME for a standalone unit, else the fallback (file name)."""
    found = {m.group(2).upper() for m in _CREATE.finditer(text)}
    return found.pop() if len(found) == 1 else fallback


def collect(
    snapshot_sources: list[tuple[str, str, str]],
    source_dirs: list[Path],
    blocks: list[tuple[str, str, int, str]],
) -> tuple[list[Source], dict[str, set[str]]]:
    """Build the list of sources and the specification map.

    snapshot_sources: (name, type, text) from DBA_SOURCE
    source_dirs:      directories (or files) of .sql/.pks/.pkb ... scripts
    blocks:           APEX code blocks as (component, file, first line, code)
    """
    sources: list[Source] = []
    texts: list[str] = []
    for name, typ, text in snapshot_sources:
        texts.append(text)
        if typ == "PACKAGE":
            continue
        sources.append(Source(name, text, file=f"{name}.{typ.lower().replace(' ', '_')}"))
    for d in source_dirs:
        files = [d] if d.is_file() else sorted(p for p in d.rglob("*") if p.suffix.lower() in SOURCE_SUFFIXES)
        for path in files:
            text = path.read_text(encoding="utf-8", errors="replace")
            texts.append(text)
            rel = str(path.relative_to(d.parent if d.is_file() else d))
            sources.append(Source(unit_name(text, rel), text, file=str(path)))
    for comp, file, line, code in blocks:
        sources.append(Source(comp, code, file=file, first_line=line, apex=True))
    return sources, specs_of(texts)


def run(sources: list[Source], specs: dict[str, set[str]]) -> list[Finding]:
    out: list[Finding] = []
    for src in sources:
        out += check(src, specs)
    return sorted(out, key=Finding.key)


# --- output ---------------------------------------------------------------------------


def to_text(findings: list[Finding]) -> str:
    if not findings:
        return i18n.t("sqli.none") + "\n"
    counts = {s: sum(f.severity == s for f in findings) for s in SEVERITY}
    lines = [
        i18n.t("sqli.summary", n=len(findings))
        + ", ".join(f"{counts[s]} {s}" for s in ("high", "medium", "low") if counts[s]),
        "",
    ]
    for f in findings:
        where = f"{f.file}:{f.line}" if f.file else i18n.t("sqli.line", line=f.line)
        lines.append(f"[{f.severity.upper()}] {f.subprogram} ({where})")
        lines.append(f"  {f.sink}: {f.expression}")
        for r in f.reasons:
            lines.append(f"  - {r}")
        if f.reachable_from:
            lines.append("  " + i18n.t("sqli.reachable") + "; ".join(f.reachable_from))
        lines.append("")
    return "\n".join(lines)


def to_json(findings: list[Finding]) -> str:
    import json
    from dataclasses import asdict

    return json.dumps([asdict(f) for f in findings], ensure_ascii=False, indent=1) + "\n"


def to_sarif(findings: list[Finding], version: str = __version__) -> str:
    """SARIF 2.1.0, for GitHub code scanning and similar tools."""
    import json

    level = {"high": "error", "medium": "warning", "low": "note"}
    rules = [
        {
            "id": "plsql-deps/dynamic-sql-injection",
            "name": "DynamicSqlInjection",
            "shortDescription": {"text": "Untrusted value concatenated into dynamic SQL"},
            "fullDescription": {
                "text": "A value from a parameter, APEX session state or the database is concatenated "
                "into a SQL or PL/SQL string that is then executed. Use bind variables (USING) or "
                "DBMS_ASSERT for identifiers."
            },
            "helpUri": "https://docs.oracle.com/en/database/oracle/oracle-database/26/lnpls/dynamic-sql.html",
        }
    ]
    results = []
    for f in findings:
        results.append(
            {
                "ruleId": rules[0]["id"],
                "level": level[f.severity],
                "message": {"text": f"{f.sink} in {f.subprogram}: " + "; ".join(f.reasons)},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": f.file or f"{f.unit}.sql"},
                            "region": {"startLine": max(1, f.line)},
                        },
                        "logicalLocations": [{"fullyQualifiedName": f.subprogram}],
                    }
                ],
                "properties": {"severity": f.severity, "expression": f.expression},
            }
        )
    doc = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "plsql-deps",
                        "version": version,
                        "informationUri": "https://github.com/bozsikarmand/plsql-deps",
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
