from __future__ import annotations

import os
import subprocess
import sys

from plsql_deps.graph import Graph, Node, edge_key


def _graph(edge_order: list[tuple[str, str, str, str]]) -> Graph:
    g = Graph("APP")
    g.add_node(Node("PKG", "object", "PACKAGE", "PKG"))
    g.add_node(Node("PKG.A", "subprogram", "PROCEDURE", "PKG.A", parent="PKG"))
    g.add_node(Node("PKG.B", "subprogram", "PROCEDURE", "PKG.B", parent="PKG"))
    g.add_node(Node("T", "object", "TABLE", "T"))
    for e in edge_order:
        g.add_edge(*e)
    return g


EDGES = [
    ("PKG.B", "T", "uses", "line 140"),
    ("PKG.A", "T", "uses", "line 10"),
    ("PKG.A", "T", "uses", "line 9"),
    ("PKG", "T", "depends", "body"),
    ("PKG", "T", "depends", ""),
]


SCRIPT = """
from tests.test_order import EDGES, _graph
from plsql_deps import render
g = _graph(EDGES)
print(render.to_json(g.object_level()))
print(render.to_json(g))
"""


def test_output_does_not_depend_on_the_hash_seed() -> None:
    """Edges live in a set, whose iteration order changes with PYTHONHASHSEED."""
    outputs = set()
    for seed in range(8):
        env = {**os.environ, "PYTHONHASHSEED": str(seed)}
        cmd = [sys.executable, "-c", SCRIPT]
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
        outputs.add(run.stdout)
    assert len(outputs) == 1


def test_object_level_keeps_the_first_line_of_the_first_subprogram() -> None:
    obj = _graph(EDGES).object_level()
    details = {(e.kind, e.detail) for e in obj.edges}
    assert details == {("uses", "line 9"), ("depends", "")}


def test_line_details_sort_by_number() -> None:
    g = _graph(EDGES)
    lines = [e.detail for e in sorted(g.edges, key=edge_key) if e.src == "PKG.A"]
    assert lines == ["line 9", "line 10"]
