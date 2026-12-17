"""Dependency graph built from a snapshot and (optionally) APEX references.

Nodes
  object      a table, view, package, type, ... of the schema ("KFG_PARSE")
  subprogram  a procedure or function inside a package or an object type ("KFG_PARSE.RUN")
  apex        an APEX component ("apex:page 2 / region headway-report")
  job         a scheduler job ("job:KFG_FETCH_RT")

Edges point from the user to what it uses: A -> B means "A breaks if B changes".
Kinds: depends (database dependency), calls (PL/Scope call), uses (PL/Scope
reference to a table, view, sequence or type), inherits (subtype -> supertype),
override (supertype method -> the subtype method that may run in its place),
apex (embedded APEX code), job (scheduler job action).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from .apex import ApexRef
from .snapshot import BODY_OF, GRAPH_TYPES, Identifier, Snapshot
from .textrefs import find_refs

SUBPROGRAM_TYPES = {"PROCEDURE", "FUNCTION"}
# Objects the database generates itself (identity column sequences, system names).
_GENERATED_PREFIXES = ("ISEQ$$_", "SYS_", "BIN$")


def is_generated(name: str) -> bool:
    return name.startswith(_GENERATED_PREFIXES)


# Units that can hold subprograms.
CONTAINER_TYPES = {"PACKAGE", "PACKAGE BODY", "TYPE", "TYPE BODY"}
SQL_OBJECT_TYPES = {"TABLE", "VIEW", "SEQUENCE", "SYNONYM", "MATERIALIZED VIEW"}


@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # object | subprogram | apex | job
    type: str  # TABLE, PACKAGE, PROCEDURE, region, JOB, ...
    label: str
    parent: str | None = None


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: str
    detail: str = ""


def edge_key(e: Edge) -> tuple[str, str, str, int, str]:
    """Total order of edges, so that outputs do not depend on set iteration order.

    Line details sort by number ("line 9" before "line 10").
    """
    m = re.fullmatch(r"line (\d+)", e.detail)
    return (e.src, e.dst, e.kind, int(m.group(1)) if m else -1, e.detail)


@dataclass
class Graph:
    schema: str
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: set[Edge] = field(default_factory=set)
    external: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    type_names: set[str] = field(default_factory=set)  # object types, also when not in `nodes`

    def add_node(self, node: Node) -> None:
        if node.kind == "object" and node.type == "TYPE":
            self.type_names.add(node.id)
        self.nodes.setdefault(node.id, node)

    def add_edge(self, src: str, dst: str, kind: str, detail: str = "") -> None:
        if src != dst and src in self.nodes and dst in self.nodes:
            self.edges.add(Edge(src, dst, kind, detail))

    def owner_of(self, node_id: str) -> str:
        """Object-level node of a node (a subprogram's package, otherwise itself)."""
        n = self.nodes[node_id]
        return n.parent or node_id

    def object_level(self) -> Graph:
        """Collapse subprograms into their package."""
        g = Graph(self.schema, external=self.external)
        for n in self.nodes.values():
            if n.kind != "subprogram":
                g.add_node(n)
        seen: set[tuple[str, str, str]] = set()
        for e in sorted(self.edges, key=edge_key):
            s, d = self.owner_of(e.src), self.owner_of(e.dst)
            if s != d and (s, d, e.kind) not in seen:
                seen.add((s, d, e.kind))
                g.add_edge(s, d, e.kind, e.detail)
        return g

    def subgraph(self, keep: set[str]) -> Graph:
        g = Graph(self.schema, external=self.external, type_names=set(self.type_names))
        for nid in keep:
            if nid in self.nodes:
                g.add_node(self.nodes[nid])
        for e in self.edges:
            if e.src in keep and e.dst in keep:
                g.edges.add(e)
        return g

    def in_type(self, node_id: str) -> bool:
        """Whether a node is a method of an object type (not a packaged subprogram)."""
        return (self.nodes[node_id].parent or "") in self.type_names

    def incoming(self) -> dict[str, list[Edge]]:
        inc: dict[str, list[Edge]] = defaultdict(list)
        for e in self.edges:
            inc[e.dst].append(e)
        return inc


def _enclosing_subprograms(
    idents: list[Identifier], usages: tuple[str, ...] = ("DEFINITION",)
) -> dict[tuple[str, str, int], str]:
    """Map each usage to the subprogram it occurs in (via usage_context_id).

    With "DECLARATION" in `usages`, the parameters in a specification belong to
    their subprogram as well.
    """
    by_unit: dict[tuple[str, str], dict[int, Identifier]] = defaultdict(dict)
    for i in idents:
        by_unit[(i.object, i.object_type)][i.usage_id] = i
    result: dict[tuple[str, str, int], str] = {}
    for (obj, otype), rows in by_unit.items():
        for uid in rows:
            cur, hops = rows.get(uid), 0
            while cur and hops < 200:
                if cur.usage in usages and cur.type in SUBPROGRAM_TYPES:
                    result[(obj, otype, uid)] = cur.name
                    break
                cur, hops = rows.get(cur.context_id), hops + 1
    return result


def _supertypes(snap: Snapshot, type_sigs: dict[str, str]) -> dict[str, str]:
    """Subtype -> supertype, for object types created with UNDER.

    PL/Scope records the supertype as a reference directly under the declaration
    of the object type; attributes and method parameters are nested deeper.
    """
    decl = {
        (i.object, i.usage_id)
        for i in snap.identifiers
        if i.object_type == "TYPE" and i.usage == "DECLARATION" and i.type == "OBJECT" and i.name == i.object
    }
    return {
        i.object: type_sigs[i.signature]
        for i in snap.identifiers
        if i.object_type == "TYPE"
        and i.usage == "REFERENCE"
        and i.type == "OBJECT"
        and (i.object, i.context_id) in decl
        and i.signature in type_sigs
    }


def build(snap: Snapshot, apex_refs: list[ApexRef] | None = None) -> Graph:
    g = Graph(snap.schema)
    schema = snap.schema

    for o in snap.objects:
        typ = BODY_OF.get(o.type, o.type)
        if typ in GRAPH_TYPES and not is_generated(o.name):
            g.add_node(Node(o.name, "object", typ, o.name))

    # Public and private subprograms of packages and object types
    # (DEFINITION in the body, DECLARATION in the spec).
    members: dict[str, set[str]] = defaultdict(set)
    for i in snap.identifiers:
        if (
            i.type in SUBPROGRAM_TYPES
            and i.usage in ("DECLARATION", "DEFINITION")
            and i.object_type in CONTAINER_TYPES
            and i.object in g.nodes
        ):
            sid = f"{i.object}.{i.name}"
            members[i.object].add(i.name)
            g.add_node(Node(sid, "subprogram", i.type, sid, parent=i.object))

    # 1) Database dependencies (object level, bodies folded into their spec).
    for d in snap.dependencies:
        src = d.name
        if d.ref_owner != schema:
            g.external[src].add(f"{d.ref_owner}.{d.ref_name}")
            continue
        kind_detail = "body" if d.type in BODY_OF else ""
        g.add_edge(src, d.ref_name, "depends", kind_detail)

    # 2) PL/Scope: subprogram -> subprogram calls and subprogram -> table/view usage.
    sig_owner: dict[str, str] = {}
    for i in snap.identifiers:
        if i.usage == "DECLARATION" and i.type in SUBPROGRAM_TYPES and i.object in members:
            sig_owner[i.signature] = f"{i.object}.{i.name}"
        if i.usage == "DEFINITION" and i.type in SUBPROGRAM_TYPES and i.object in members:
            sig_owner.setdefault(i.signature, f"{i.object}.{i.name}")
    enclosing = _enclosing_subprograms(snap.identifiers)
    for i in snap.identifiers:
        sub = enclosing.get((i.object, i.object_type, i.usage_id))
        caller = f"{i.object}.{sub}" if sub and f"{i.object}.{sub}" in g.nodes else i.object
        if i.usage == "CALL" and i.type in SUBPROGRAM_TYPES and i.signature in sig_owner:
            g.add_edge(caller, sig_owner[i.signature], "calls", f"line {i.line}")
        elif i.usage == "REFERENCE" and i.type in SQL_OBJECT_TYPES and i.name in g.nodes:
            g.add_edge(caller, i.name, "uses", f"line {i.line}")

    # 3) Object types: who uses them, who inherits from them, which methods are overridden.
    type_sigs = {
        i.signature: i.object
        for i in snap.identifiers
        if i.object_type == "TYPE" and i.usage == "DECLARATION" and i.name == i.object and i.object in g.nodes
        if i.type not in SUBPROGRAM_TYPES  # a constructor has the name of its type
    }
    supertypes = _supertypes(snap, type_sigs)
    declaring = _enclosing_subprograms(snap.identifiers, ("DEFINITION", "DECLARATION")) if type_sigs else {}
    for i in snap.identifiers:
        used = type_sigs.get(i.signature)
        if used is None or i.usage not in ("REFERENCE", "CALL") or used == i.object:
            continue
        sub = declaring.get((i.object, i.object_type, i.usage_id))
        caller = f"{i.object}.{sub}" if sub and f"{i.object}.{sub}" in g.nodes else i.object
        if caller != i.object or used != supertypes.get(i.object):
            g.add_edge(caller, used, "uses", f"line {i.line}")
    for subtype, supertype in supertypes.items():
        g.add_edge(subtype, supertype, "inherits")
        for name in members.get(subtype, ()):
            ancestor: str | None = supertype
            while ancestor and name not in members.get(ancestor, ()):
                ancestor = supertypes.get(ancestor)
            if ancestor:
                g.add_edge(f"{ancestor}.{name}", f"{subtype}.{name}", "override")

    objects = {n.id for n in g.nodes.values() if n.kind == "object"}

    # 4) Scheduler jobs.
    for j in snap.jobs:
        jid = f"job:{j.name}"
        g.add_node(Node(jid, "job", "JOB", j.name))
        for obj, member, _ in find_refs(j.action, schema, objects, members):
            g.add_edge(jid, f"{obj}.{member}" if member else obj, "job", j.type)

    # 5) APEX components.
    for r in apex_refs or []:
        aid = f"apex:{r.component}"
        g.add_node(Node(aid, "apex", r.component.split(" / ")[-1].split(" ")[0], r.label or r.component))
        target = f"{r.object}.{r.member}" if r.member else r.object
        g.add_edge(aid, target, "apex", f"{r.file}:{r.line}")

    return g


def known_names(snap: Snapshot) -> tuple[set[str], dict[str, set[str]]]:
    """Object names and package members, for scanning text outside the database."""
    g = build(snap)
    objects = {n.id for n in g.nodes.values() if n.kind == "object"}
    members: dict[str, set[str]] = defaultdict(set)
    for n in g.nodes.values():
        if n.kind == "subprogram" and n.parent:
            members[n.parent].add(n.id.split(".", 1)[1])
    return objects, members
