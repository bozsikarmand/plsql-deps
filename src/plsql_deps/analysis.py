"""Questions asked of the graph: what is affected by a change, what is never used."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from . import i18n
from .graph import Graph, edge_key

# Types that are entry points by nature: nothing in the schema has to reference them.
ENTRY_KINDS = {"apex", "job"}
ENTRY_TYPES = {"TRIGGER"}


@dataclass(frozen=True)
class Affected:
    node: str
    distance: int
    via: str  # the node it was reached from
    kind: str  # edge kind of that step


def resolve(g: Graph, name: str) -> list[str]:
    """Accept OBJECT, OBJECT.SUBPROGRAM, SCHEMA.OBJECT, case-insensitively."""
    key = name.strip().upper()
    if key.startswith(g.schema + ".") and key not in g.nodes:
        key = key[len(g.schema) + 1 :]
    if key in g.nodes:
        # an object stands for itself and all of its subprograms
        return [key] + sorted(n.id for n in g.nodes.values() if n.parent == key)
    matches = [n for n in g.nodes if n.upper() == key or n.upper().endswith("." + key)]
    return sorted(matches)


def impact(g: Graph, targets: list[str], max_depth: int = 50, conservative: bool = False) -> list[Affected]:
    """Everything that (transitively) uses one of the targets, nearest first.

    Precise mode (default): a package or object type with PL/Scope data is listed
    when a database dependency reaches it (it gets recompiled), but the change
    spreads further only through the subprograms that really call or use the target.
    Conservative mode follows the full object-level invalidation chain.
    """
    inc = g.incoming()
    children: dict[str, list[str]] = {}
    for n in g.nodes.values():
        if n.parent:
            children.setdefault(n.parent, []).append(n.id)
    reported = set(targets)  # nodes already in the result (or a target)
    expanded: set[str] = set()  # nodes whose users have been followed
    out: list[Affected] = []
    queue: deque[tuple[str, int, bool]] = deque((t, 0, True) for t in targets)
    while queue:
        node, dist, follow = queue.popleft()
        if node in expanded or dist >= max_depth or not follow:
            continue
        expanded.add(node)
        # A target package (or, conservatively, any affected package) stands for
        # all of its subprograms: follow their users as well.
        if node in targets or conservative:
            for child in children.get(node, []):
                queue.appendleft((child, dist, True))
        for e in sorted(inc.get(node, []), key=lambda e: (e.src, e.kind, *edge_key(e)[3:])):
            precise_pkg = not conservative and e.kind == "depends" and bool(children.get(e.src))
            if e.src not in reported:
                reported.add(e.src)
                out.append(Affected(e.src, dist + 1, node, e.kind))
            queue.append((e.src, dist + 1, not precise_pkg))
    return out


@dataclass(frozen=True)
class Unused:
    node: str
    type: str
    reason: str


def unused(g: Graph) -> list[Unused]:
    """Objects nothing references, and subprograms nothing calls.

    These are candidates, not verdicts: code outside the schema (other schemas,
    external applications, dynamic SQL) is not visible to the analysis.
    """
    obj = g.object_level()
    inc_obj = obj.incoming()
    result: list[Unused] = []
    for n in sorted(obj.nodes.values(), key=lambda n: (n.type, n.id)):
        if n.kind != "object" or n.type in ENTRY_TYPES:
            continue
        # A supertype does not need its subtypes: an override edge is not a reference.
        if not any(e.src != n.id and e.kind != "override" for e in inc_obj.get(n.id, [])):
            result.append(Unused(n.id, n.type, i18n.t("unused.object")))

    inc = g.incoming()
    for n in sorted(g.nodes.values(), key=lambda n: n.id):
        if n.kind != "subprogram":
            continue
        callers = [e for e in inc.get(n.id, []) if e.src != n.id]
        if not callers:
            result.append(Unused(n.id, n.type, i18n.t("unused.subprogram")))
    return result
