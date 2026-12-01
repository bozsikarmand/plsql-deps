"""Find references to schema objects in free-standing SQL or PL/SQL text.

Used for code that the database does not track as a dependency: SQL and
PL/SQL embedded in an APEX application, and scheduler job actions.
"""

from __future__ import annotations

import re

_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_Q_QUOTE = re.compile(r"q'(.).*?(?:\]|\}|\)|>|\1)'", re.S | re.I)
_STRING = re.compile(r"'(?:[^']|'')*'")
# owner.object.member, object.member or object; ':' excludes bind variables
_NAME = re.compile(
    r'(?<![:\w$#."])"?([A-Za-z][\w$#]*)"?(?:\s*\.\s*"?([A-Za-z][\w$#]*)"?)?(?:\s*\.\s*"?([A-Za-z][\w$#]*)"?)?'
)


def strip_code(text: str) -> str:
    """Remove comments and string literals, keeping line breaks."""

    def blank(m: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    for rx in (_BLOCK_COMMENT, _Q_QUOTE, _STRING, _LINE_COMMENT):
        text = rx.sub(blank, text)
    return text


def find_refs(
    text: str,
    schema: str,
    objects: set[str],
    members: dict[str, set[str]],
) -> list[tuple[str, str | None, int]]:
    """Return (object, member or None, line) for every reference to a known object.

    `objects` holds upper-case object names of the schema, `members` the known
    subprograms per package. A schema prefix (`KFG.KFG_PARSE.RUN`) is accepted.
    """
    out: list[tuple[str, str | None, int]] = []
    clean = strip_code(text)
    for m in _NAME.finditer(clean):
        parts = [p.upper() for p in m.groups() if p]
        if parts and parts[0] == schema and len(parts) > 1:
            parts = parts[1:]
        if not parts or parts[0] not in objects:
            continue
        obj = parts[0]
        member = parts[1] if len(parts) > 1 and parts[1] in members.get(obj, set()) else None
        line = clean.count("\n", 0, m.start()) + 1
        out.append((obj, member, line))
    return out
