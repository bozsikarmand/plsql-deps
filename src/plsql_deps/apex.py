"""Scan an exported APEX application for references to schema objects.

Two export layouts are supported:

* the readable `.apx` format (APEX 24.2+), where components open with
  `type id (` and embedded code sits in fenced blocks (```sql / ```plsql);
* the classic split SQL export (`apex export -split`), where each page or
  shared component is one `.sql` file of wwv_flow_imp calls.

Every embedded code block is attributed to the innermost component around it,
for example "page 2 / region headway-report".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .textrefs import find_refs

_OPEN = re.compile(r"^(\s*)([a-zA-Z]+) ([A-Za-z0-9_.-]+) \($")
_CLOSE = re.compile(r"^(\s*)\)\s*$")
_FENCE_OPEN = re.compile(r"^\s*```(sql|plsql)\s*$")
_FENCE_CLOSE = re.compile(r"^\s*```\s*$")
_NAME = re.compile(r"^\s*name:\s*(.+?)\s*$")
# Component kinds worth naming in a report; others (layout, column, ...) are folded into their parent.
_KINDS = {
    "page",
    "region",
    "pageItem",
    "process",
    "dynamicAction",
    "action",
    "computation",
    "validation",
    "series",
    "list",
    "lov",
    "tool",
    "authorization",
    "authentication",
    "applicationProcess",
    "applicationItem",
    "shortcut",
    "webSource",
    "automation",
    "task",
    "aiAgent",
    "chart",
}


@dataclass(frozen=True)
class ApexRef:
    component: str  # e.g. "page 2 / region headway-report"
    label: str  # human name, e.g. "Követési idő"
    file: str
    line: int
    object: str
    member: str | None


def _component(stack: list[tuple[int, str, str, str]]) -> tuple[str, str]:
    named = [(k, i, n) for _, k, i, n in stack if k in _KINDS]
    if not named:
        return "application", ""
    path = " / ".join(f"{k} {i}" for k, i, _ in named)
    return path, named[-1][2]


@dataclass(frozen=True)
class CodeBlock:
    component: str
    label: str
    file: str
    line: int  # line of the first code line
    lang: str  # sql | plsql
    code: str


def apx_blocks(path: Path, root: Path) -> list[CodeBlock]:
    """Embedded code blocks of an .apx file, with the component they belong to."""
    out: list[CodeBlock] = []
    stack: list[tuple[int, str, str, str]] = []  # indent, kind, id, name
    code: list[str] | None = None
    code_start, lang = 0, "sql"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    rel = str(path.relative_to(root))
    for n, line in enumerate(lines, 1):
        if code is not None:
            if _FENCE_CLOSE.match(line):
                comp, label = _component(stack)
                out.append(CodeBlock(comp, label, rel, code_start + 1, lang, "\n".join(code)))
                code = None
            else:
                code.append(line)
            continue
        if m := _FENCE_OPEN.match(line):
            code, code_start, lang = [], n, m.group(1)
            continue
        if m := _OPEN.match(line):
            stack.append((len(m.group(1)), m.group(2), m.group(3), ""))
        elif (m := _CLOSE.match(line)) and stack and len(m.group(1)) == stack[-1][0]:
            stack.pop()
        elif (m := _NAME.match(line)) and stack and not stack[-1][3]:
            indent, kind, ident, _ = stack[-1]
            stack[-1] = (indent, kind, ident, m.group(1).strip('"'))
    return out


def split_blocks(path: Path, root: Path) -> list[CodeBlock]:
    """Code of each create_* call in a classic split export."""
    text = path.read_text(encoding="utf-8", errors="replace")
    rel = str(path.relative_to(root))
    page = re.search(r"p_id=>(\d+)", text)
    prefix = f"page {page.group(1)}" if "/pages/" in rel.replace("\\", "/") and page else rel
    calls = [(m.start(), m.group(1)) for m in _SPLIT_COMPONENT.finditer(text)]
    out: list[CodeBlock] = []
    for i, (start, kind) in enumerate(calls):
        end = calls[i + 1][0] if i + 1 < len(calls) else len(text)
        chunk = text[start:end]
        name = _SPLIT_ATTR_NAME.search(chunk)
        body = "\n".join(re.findall(r"'((?:[^']|'')*)'", chunk)).replace("''", "'")
        out.append(
            CodeBlock(
                f"{prefix} / {kind}",
                name.group(1) if name else "",
                rel,
                text.count("\n", 0, start) + 1,
                "plsql",
                body,
            )
        )
    return out


def code_blocks(export_dir: Path) -> list[CodeBlock]:
    """All embedded code of an export (.apx preferred over .sql, as in scan())."""
    files = sorted(export_dir.rglob("*"))
    has_apx = any(p.suffix == ".apx" for p in files)
    out: list[CodeBlock] = []
    for path in files:
        if path.suffix == ".apx":
            out += apx_blocks(path, export_dir)
        elif path.suffix == ".sql" and not has_apx:
            out += split_blocks(path, export_dir)
    return out


def scan_apx(
    path: Path, root: Path, schema: str, objects: set[str], members: dict[str, set[str]]
) -> list[ApexRef]:
    refs: list[ApexRef] = []
    stack: list[tuple[int, str, str, str]] = []  # indent, kind, id, name
    code: list[str] | None = None
    code_start = 0
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    rel = str(path.relative_to(root))
    for n, line in enumerate(lines, 1):
        if code is not None:
            if _FENCE_CLOSE.match(line):
                comp, label = _component(stack)
                for obj, member, off in find_refs("\n".join(code), schema, objects, members):
                    refs.append(ApexRef(comp, label, rel, code_start + off, obj, member))
                code = None
            else:
                code.append(line)
            continue
        if _FENCE_OPEN.match(line):
            code, code_start = [], n
            continue
        if m := _OPEN.match(line):
            stack.append((len(m.group(1)), m.group(2), m.group(3), ""))
        elif (m := _CLOSE.match(line)) and stack and len(m.group(1)) == stack[-1][0]:
            stack.pop()
        elif (m := _NAME.match(line)) and stack and not stack[-1][3]:
            indent, kind, ident, _ = stack[-1]
            stack[-1] = (indent, kind, ident, m.group(1).strip('"'))
    return refs


_SPLIT_COMPONENT = re.compile(r"(?:wwv_flow_imp_page|wwv_flow_imp_shared)\.create_(\w+)\(")
_SPLIT_ATTR_NAME = re.compile(r",p_(?:plug_name|name|process_name|item_name|da_event_name)=>'([^']*)'")


def scan_split_sql(
    path: Path, root: Path, schema: str, objects: set[str], members: dict[str, set[str]]
) -> list[ApexRef]:
    """Classic split export: attribute each reference to the create_* call it is in."""
    text = path.read_text(encoding="utf-8", errors="replace")
    rel = str(path.relative_to(root))
    page = re.search(r"p_id=>(\d+)", text)
    prefix = f"page {page.group(1)}" if "/pages/" in rel.replace("\\", "/") and page else rel
    calls = [(m.start(), m.group(1)) for m in _SPLIT_COMPONENT.finditer(text)]
    refs: list[ApexRef] = []
    for i, (start, kind) in enumerate(calls):
        end = calls[i + 1][0] if i + 1 < len(calls) else len(text)
        chunk = text[start:end]
        name = _SPLIT_ATTR_NAME.search(chunk)
        label = name.group(1) if name else ""
        # code in split exports is in q'[...]' or '...' literals; unwrap them before scanning
        body = "\n".join(re.findall(r"'((?:[^']|'')*)'", chunk)).replace("''", "'")
        line0 = text.count("\n", 0, start) + 1
        for obj, member, off in find_refs(body, schema, objects, members):
            refs.append(ApexRef(f"{prefix} / {kind}", label, rel, line0 + off - 1, obj, member))
    return refs


def scan(export_dir: Path, schema: str, objects: set[str], members: dict[str, set[str]]) -> list[ApexRef]:
    """Scan an export directory. When .apx files are present, .sql files are ignored:
    an .apx export often sits next to a full single-file export of the same app."""
    files = sorted(export_dir.rglob("*"))
    has_apx = any(p.suffix == ".apx" for p in files)
    refs: list[ApexRef] = []
    for path in files:
        if path.suffix == ".apx":
            refs += scan_apx(path, export_dir, schema, objects, members)
        elif path.suffix == ".sql" and not has_apx:
            refs += scan_split_sql(path, export_dir, schema, objects, members)
    return refs
