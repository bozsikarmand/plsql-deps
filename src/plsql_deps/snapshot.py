"""Schema metadata snapshot: everything the analysis needs, as plain JSON.

A snapshot is taken once from the database (`snapshot.from_db`) and every
command can then run offline against the JSON file. This keeps the analysis
reproducible and testable without a database.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Object types that take part in the graph. Indexes, LOB segments and
# partitions are storage details, not code dependencies.
GRAPH_TYPES = {
    "TABLE",
    "VIEW",
    "MATERIALIZED VIEW",
    "SEQUENCE",
    "SYNONYM",
    "TYPE",
    "PACKAGE",
    "PROCEDURE",
    "FUNCTION",
    "TRIGGER",
}
# Bodies are folded into their specification: one node per package or type.
BODY_OF = {"PACKAGE BODY": "PACKAGE", "TYPE BODY": "TYPE"}


@dataclass(frozen=True)
class DbObject:
    name: str
    type: str
    status: str = "VALID"


@dataclass(frozen=True)
class Dependency:
    name: str
    type: str
    ref_owner: str
    ref_name: str
    ref_type: str


@dataclass(frozen=True)
class Identifier:
    """One row of DBA_IDENTIFIERS (PL/Scope)."""

    object: str
    object_type: str
    usage_id: int
    context_id: int
    usage: str
    type: str
    name: str
    signature: str
    line: int


@dataclass(frozen=True)
class Job:
    name: str
    type: str
    action: str


@dataclass(frozen=True)
class SourceText:
    """Source code of one unit (DBA_SOURCE), for the dynamic SQL checks."""

    name: str
    type: str
    text: str


@dataclass
class Snapshot:
    schema: str
    objects: list[DbObject] = field(default_factory=list)
    dependencies: list[Dependency] = field(default_factory=list)
    identifiers: list[Identifier] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)
    sources: list[SourceText] = field(default_factory=list)
    taken_at: str = ""
    source: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1)

    def save(self, path: Path) -> None:
        path.write_text(self.to_json() + "\n", encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Snapshot:
        return cls(
            schema=d["schema"],
            objects=[DbObject(**o) for o in d.get("objects", [])],
            dependencies=[Dependency(**x) for x in d.get("dependencies", [])],
            identifiers=[Identifier(**x) for x in d.get("identifiers", [])],
            jobs=[Job(**j) for j in d.get("jobs", [])],
            sources=[SourceText(**x) for x in d.get("sources", [])],
            taken_at=d.get("taken_at", ""),
            source=d.get("source", ""),
        )

    @classmethod
    def load(cls, path: Path) -> Snapshot:
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


# --- Reading from the database ---------------------------------------------

_OBJECTS = """
SELECT object_name, object_type, status FROM {v}_objects
WHERE owner = :o AND object_type IN ({types}) AND object_name NOT LIKE 'BIN$%'
ORDER BY object_type, object_name"""

_DEPS = """
SELECT name, type, referenced_owner, referenced_name, referenced_type
FROM {v}_dependencies WHERE owner = :o
ORDER BY name, type, referenced_owner, referenced_name"""

_IDENTIFIERS = """
SELECT object_name, object_type, usage_id, usage_context_id, usage, type, name, signature, line
FROM {v}_identifiers WHERE owner = :o
ORDER BY object_name, object_type, usage_id"""

# With STATEMENTS:ALL the identifiers inside a SQL statement have the statement
# (DBA_STATEMENTS) as their context, so the statements are needed to walk from a
# table reference up to the subprogram that contains it.
_STATEMENTS = """
SELECT object_name, object_type, usage_id, usage_context_id, type, line
FROM {v}_statements WHERE owner = :o
ORDER BY object_name, object_type, usage_id"""

_JOBS = """
SELECT j.job_name, j.job_type, COALESCE(j.job_action, p.program_action, j.program_name)
FROM {v}_scheduler_jobs j
LEFT JOIN {v}_scheduler_programs p ON p.owner = j.program_owner AND p.program_name = j.program_name
WHERE j.owner = :o ORDER BY j.job_name"""


_SOURCE = """
SELECT name, type, text FROM {v}_source
WHERE owner = :o AND type IN ('PACKAGE', 'PACKAGE BODY', 'PROCEDURE', 'FUNCTION', 'TRIGGER', 'TYPE BODY')
  AND name NOT LIKE 'BIN$%'
ORDER BY name, type, line"""


def _rows(cur: Any, sql: str, schema: str) -> list[tuple[Any, ...]]:
    cur.execute(sql, o=schema)
    return list(cur.fetchall())


def from_db(conn: Any, schema: str) -> Snapshot:
    """Read the metadata of one schema. Uses DBA_* views, or ALL_* without access to them."""
    import oracledb

    schema = schema.upper()
    types = ", ".join(f"'{t}'" for t in sorted(GRAPH_TYPES | set(BODY_OF)))
    cur = conn.cursor()
    view = "dba"
    try:
        objects = _rows(cur, _OBJECTS.format(v=view, types=types), schema)
    except oracledb.DatabaseError:
        view = "all"
        objects = _rows(cur, _OBJECTS.format(v=view, types=types), schema)

    deps = _rows(cur, _DEPS.format(v=view), schema)
    idents = _rows(cur, _IDENTIFIERS.format(v=view), schema)
    try:
        stmts = _rows(cur, _STATEMENTS.format(v=view), schema)
    except oracledb.DatabaseError:  # before 12.2, or no access
        stmts = []
    try:
        jobs = _rows(cur, _JOBS.format(v=view), schema)
    except oracledb.DatabaseError:
        jobs = []
    texts: dict[tuple[str, str], list[str]] = {}
    for name, typ, text in _rows(cur, _SOURCE.format(v=view), schema):
        texts.setdefault((name, typ), []).append(text or "")

    return Snapshot(
        schema=schema,
        objects=[DbObject(n, t, s) for n, t, s in objects],
        dependencies=[Dependency(*r) for r in deps],
        identifiers=[
            Identifier(o, ot, int(uid), int(ctx or 0), u, t, n, sig or "", int(line or 0))
            for o, ot, uid, ctx, u, t, n, sig, line in idents
        ]
        + [
            Identifier(o, ot, int(uid), int(ctx or 0), "STATEMENT", t or "", "", "", int(line or 0))
            for o, ot, uid, ctx, t, line in stmts
        ],
        jobs=[Job(n, t or "", a or "") for n, t, a in jobs],
        sources=[SourceText(n, t, "".join(lines)) for (n, t), lines in texts.items()],
        taken_at=datetime.now(UTC).isoformat(timespec="seconds"),
        source=f"{view}_* views",
    )
