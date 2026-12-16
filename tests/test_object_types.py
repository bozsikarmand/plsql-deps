"""Object types: methods, inheritance and overriding, from hand-written PL/Scope rows.

type shape   (not final)  member procedure draw, member function area
type circle  under shape  overriding draw; area is inherited
type ring    under circle overriding draw and area
type canvas  attribute main of type shape; procedure render calls main.draw
package api  procedure show(c canvas) calls c.render
             procedure make creates a ring
"""

from __future__ import annotations

import pytest

from plsql_deps import analysis, render
from plsql_deps.graph import Graph, build
from plsql_deps.snapshot import DbObject, Dependency, Identifier, Snapshot


class Unit:
    """Collects the PL/Scope rows of one unit, numbering the usages."""

    def __init__(self, name: str, type_: str) -> None:
        self.name, self.type, self.rows = name, type_, list[Identifier]()

    def add(self, usage: str, type_: str, name: str, signature: str, context: int = 0) -> int:
        uid = len(self.rows) + 1
        self.rows.append(
            Identifier(self.name, self.type, uid, context, usage, type_, name, signature, line=uid)
        )
        return uid


def type_unit(name: str, supertype: str | None, methods: list[str]) -> list[Identifier]:
    spec = Unit(name, "TYPE")
    root = spec.add("DECLARATION", "OBJECT", name, f"T:{name}")
    if supertype:
        spec.add("REFERENCE", "OBJECT", supertype, f"T:{supertype}", root)
    for m in methods:
        spec.add("DECLARATION", "PROCEDURE", m, f"M:{name}.{m}", root)
    return spec.rows


@pytest.fixture
def graph() -> Graph:
    canvas = Unit("CANVAS", "TYPE")
    root = canvas.add("DECLARATION", "OBJECT", "CANVAS", "T:CANVAS")
    attr = canvas.add("DECLARATION", "OBJECT ATTRIBUTE", "MAIN", "A:MAIN", root)
    canvas.add("REFERENCE", "OBJECT", "SHAPE", "T:SHAPE", attr)
    canvas.add("DECLARATION", "PROCEDURE", "RENDER", "M:CANVAS.RENDER", root)
    body = Unit("CANVAS", "TYPE BODY")
    render_ = body.add("DEFINITION", "PROCEDURE", "RENDER", "M:CANVAS.RENDER")
    body.add("CALL", "PROCEDURE", "DRAW", "M:SHAPE.DRAW", render_)  # PL/Scope names the supertype's method

    api = Unit("API", "PACKAGE")
    show = api.add("DECLARATION", "PROCEDURE", "SHOW", "P:SHOW")
    param = api.add("DECLARATION", "FORMAL IN", "C", "F:C", show)
    api.add("REFERENCE", "OBJECT", "CANVAS", "T:CANVAS", param)
    api_body = Unit("API", "PACKAGE BODY")
    show = api_body.add("DEFINITION", "PROCEDURE", "SHOW", "P:SHOW")
    api_body.add("CALL", "PROCEDURE", "RENDER", "M:CANVAS.RENDER", show)
    make = api_body.add("DEFINITION", "PROCEDURE", "MAKE", "P:MAKE")
    api_body.add("CALL", "OBJECT", "RING", "T:RING", make)

    return build(
        Snapshot(
            schema="DEMO",
            objects=[DbObject(n, "TYPE") for n in ("SHAPE", "CIRCLE", "RING", "CANVAS")]
            + [DbObject("API", "PACKAGE")],
            dependencies=[
                Dependency("CIRCLE", "TYPE", "DEMO", "SHAPE", "TYPE"),
                Dependency("RING", "TYPE", "DEMO", "CIRCLE", "TYPE"),
                Dependency("CANVAS", "TYPE", "DEMO", "SHAPE", "TYPE"),
                Dependency("API", "PACKAGE", "DEMO", "CANVAS", "TYPE"),
                Dependency("API", "PACKAGE BODY", "DEMO", "RING", "TYPE"),
            ],
            identifiers=[
                *type_unit("SHAPE", None, ["DRAW", "AREA"]),
                *type_unit("CIRCLE", "SHAPE", ["DRAW"]),
                *type_unit("RING", "CIRCLE", ["DRAW", "AREA"]),
                *canvas.rows,
                *body.rows,
                *api.rows,
                *api_body.rows,
            ],
        )
    )


def edges(g: Graph, kind: str) -> set[tuple[str, str]]:
    return {(e.src, e.dst) for e in g.edges if e.kind == kind}


def test_methods_are_nodes_with_exact_callers(graph: Graph) -> None:
    assert graph.nodes["CANVAS.RENDER"].parent == "CANVAS"
    assert edges(graph, "calls") == {("CANVAS.RENDER", "SHAPE.DRAW"), ("API.SHOW", "CANVAS.RENDER")}


def test_inheritance_and_nearest_overridden_method(graph: Graph) -> None:
    assert edges(graph, "inherits") == {("CIRCLE", "SHAPE"), ("RING", "CIRCLE")}
    assert edges(graph, "override") == {
        ("SHAPE.DRAW", "CIRCLE.DRAW"),
        ("CIRCLE.DRAW", "RING.DRAW"),
        ("SHAPE.AREA", "RING.AREA"),  # CIRCLE does not declare it
    }


def test_type_references_belong_to_the_subprogram(graph: Graph) -> None:
    assert edges(graph, "uses") == {
        ("CANVAS", "SHAPE"),  # an attribute belongs to the type itself
        ("API.SHOW", "CANVAS"),  # a parameter in the specification
        ("API.MAKE", "RING"),  # the default constructor
    }


def test_impact_of_an_overriding_method_reaches_callers_of_the_supertype(graph: Graph) -> None:
    affected = {a.node for a in analysis.impact(graph, ["RING.DRAW"])}
    assert affected == {"CIRCLE.DRAW", "SHAPE.DRAW", "CANVAS.RENDER", "API.SHOW"}


def test_impact_of_a_supertype_method_leaves_the_overrides_out(graph: Graph) -> None:
    affected = {a.node for a in analysis.impact(graph, ["SHAPE.DRAW"])}
    assert affected == {"CANVAS.RENDER", "API.SHOW"}


def test_impact_of_a_type_follows_subtypes_and_attributes(graph: Graph) -> None:
    affected = {a.node for a in analysis.impact(graph, analysis.resolve(graph, "SHAPE"))}
    assert {"CIRCLE", "RING", "API.MAKE", "CANVAS", "API.SHOW"} <= affected


def test_unused_ignores_override_edges_between_types(graph: Graph) -> None:
    # Without API.MAKE nothing creates a RING; being a possible target of SHAPE.DRAW is not a use.
    graph.edges = {e for e in graph.edges if "API" not in e.src}
    names = {u.node for u in analysis.unused(graph)}
    assert "RING" in names
    assert "SHAPE" not in names and "CIRCLE" not in names


def test_render_styles_methods_as_types_and_overrides_dashed(graph: Graph) -> None:
    text = render.to_mermaid(graph)
    assert 'n_SHAPE_DRAW["SHAPE.DRAW"]:::type' in text
    assert "n_SHAPE_DRAW -.-> n_CIRCLE_DRAW" in text
    assert 'n_SHAPE_DRAW["SHAPE.DRAW"]:::type' in render.to_mermaid(graph.subgraph({"SHAPE.DRAW"}))
