from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from plsql_deps import analysis, apex, render
from plsql_deps.cli import main
from plsql_deps.graph import build, known_names
from plsql_deps.snapshot import Snapshot
from plsql_deps.textrefs import find_refs, strip_code

FX = Path(__file__).parent / "fixtures"


@pytest.fixture
def snap() -> Snapshot:
    return Snapshot.load(FX / "shop.json")


@pytest.fixture
def graph(snap: Snapshot):  # type: ignore[no-untyped-def]
    objects, members = known_names(snap)
    return build(snap, apex.scan(FX / "apex_apx", snap.schema, objects, members))


# --- text references --------------------------------------------------------


def test_strip_code_removes_comments_and_strings() -> None:
    text = "select 1 -- orders\nfrom dual /* customers */ where x = 'ORDERS'"
    clean = strip_code(text)
    assert "orders" not in clean.lower() and "customers" not in clean.lower()
    assert clean.count("\n") == text.count("\n")


def test_find_refs_members_schema_prefix_and_binds() -> None:
    refs = find_refs(
        "x := shop.order_api.place_order; y := :ORDERS; select * from orders;",
        "SHOP",
        {"ORDERS", "ORDER_API"},
        {"ORDER_API": {"PLACE_ORDER"}},
    )
    assert ("ORDER_API", "PLACE_ORDER", 1) in refs
    assert [r for r in refs if r[0] == "ORDERS"] == [
        ("ORDERS", None, 1)
    ]  # the bind :ORDERS is not a reference


# --- APEX scanning -----------------------------------------------------------


def test_apx_refs_are_attributed_to_components(snap: Snapshot) -> None:
    objects, members = known_names(snap)
    refs = apex.scan(FX / "apex_apx", "SHOP", objects, members)
    by_comp = {(r.component, r.object, r.member) for r in refs}
    assert ("page 2 / region open-orders", "V_OPEN_ORDERS", None) in by_comp
    assert ("page 2 / region open-orders", "CUSTOMERS", None) in by_comp
    assert ("page 2 / process place", "ORDER_API", "PLACE_ORDER") in by_comp
    assert all(r.object != "ORDERS" for r in refs)  # only in a comment, a string and a bind
    region = next(r for r in refs if r.object == "V_OPEN_ORDERS")
    assert region.label == "Open orders" and region.line == 11


def test_split_sql_export(snap: Snapshot) -> None:
    objects, members = known_names(snap)
    refs = apex.scan(FX / "apex_split", "SHOP", objects, members)
    found = {(r.component, r.label, r.object, r.member) for r in refs}
    assert ("page 3 / page_plug", "Customer list", "CUSTOMERS", None) in found
    assert ("page 3 / page_process", "Count", "ORDER_API", "OPEN_COUNT") in found


# --- graph -------------------------------------------------------------------


def test_graph_edges(graph) -> None:  # type: ignore[no-untyped-def]
    edges = {(e.src, e.dst, e.kind) for e in graph.edges}
    assert ("V_OPEN_ORDERS", "ORDERS", "depends") in edges
    assert ("ORDER_API", "ORDERS", "depends") in edges  # body folded into the package
    assert ("ORDER_API.PLACE_ORDER", "ORDERS", "uses") in edges  # via the INSERT statement context
    assert ("ORDER_API.PLACE_ORDER", "ORDER_API.OPEN_COUNT", "calls") in edges
    assert ("ORDER_API.OPEN_COUNT", "V_OPEN_ORDERS", "uses") in edges
    assert ("job:NIGHTLY_ORDERS", "ORDER_API.PLACE_ORDER", "job") in edges
    assert ("apex:page 2 / process place", "ORDER_API.PLACE_ORDER", "apex") in edges
    assert "ISEQ$$_1001" not in graph.nodes
    assert graph.external["ORDER_API"] == {"SYS.DBMS_OUTPUT"}


def test_object_level_collapses_subprograms(graph) -> None:  # type: ignore[no-untyped-def]
    obj = graph.object_level()
    assert all(n.kind != "subprogram" for n in obj.nodes.values())
    assert any(e.src == "job:NIGHTLY_ORDERS" and e.dst == "ORDER_API" for e in obj.edges)
    assert not any(e.src == e.dst for e in obj.edges)


# --- analysis ----------------------------------------------------------------


def test_resolve_names(graph) -> None:  # type: ignore[no-untyped-def]
    assert analysis.resolve(graph, "shop.order_api")[0] == "ORDER_API"
    assert "ORDER_API.OPEN_COUNT" in analysis.resolve(graph, "ORDER_API")
    assert analysis.resolve(graph, "open_count") == ["ORDER_API.OPEN_COUNT"]
    assert analysis.resolve(graph, "nope") == []


def test_impact_of_a_table(graph) -> None:  # type: ignore[no-untyped-def]
    affected = {a.node: a for a in analysis.impact(graph, analysis.resolve(graph, "ORDERS"))}
    for node in (
        "V_OPEN_ORDERS",
        "ORDER_API",
        "ORDER_API.PLACE_ORDER",
        "ORDER_API.OPEN_COUNT",
        "ORDERS_BIU",
        "job:NIGHTLY_ORDERS",
        "apex:page 2 / region open-orders",
        "apex:page 2 / process place",
    ):
        assert node in affected, node
    assert affected["V_OPEN_ORDERS"].distance == 1
    assert "CUSTOMERS" not in affected


def test_impact_of_a_subprogram_is_narrow(graph) -> None:  # type: ignore[no-untyped-def]
    affected = {a.node for a in analysis.impact(graph, ["ORDER_API.OPEN_COUNT"])}
    assert "ORDER_API.PLACE_ORDER" in affected
    assert "apex:page 2 / region open-orders" not in affected  # it reads the view, not the function


def test_conservative_impact_follows_package_invalidation(graph) -> None:  # type: ignore[no-untyped-def]
    # AUDIT_LOG is unused; make the package depend on it at object level only
    from plsql_deps.graph import Edge

    graph.edges.add(Edge("ORDER_API", "AUDIT_LOG", "depends"))
    precise = {a.node for a in analysis.impact(graph, ["AUDIT_LOG"])}
    wide = {a.node for a in analysis.impact(graph, ["AUDIT_LOG"], conservative=True)}
    assert precise == {"ORDER_API"}  # recompiled, but no subprogram uses the table
    assert {"ORDER_API.PLACE_ORDER", "job:NIGHTLY_ORDERS"} <= wide


def test_unused(graph) -> None:  # type: ignore[no-untyped-def]
    names = {u.node for u in analysis.unused(graph)}
    assert "AUDIT_LOG" in names
    assert "ORDERS_BIU" not in names  # triggers are entry points
    assert "ORDERS" not in names and "CUSTOMERS" not in names  # CUSTOMERS is used by APEX
    assert "ISEQ$$_1001" not in names


# --- output ------------------------------------------------------------------


def test_renderers(graph) -> None:  # type: ignore[no-untyped-def]
    obj = graph.object_level()
    data = json.loads(render.to_json(obj))
    assert {n["id"] for n in data["nodes"]} >= {"ORDERS", "ORDER_API", "job:NIGHTLY_ORDERS"}
    mm = render.to_mermaid(obj)
    assert mm.startswith("flowchart LR") and "n_ORDER_API --> n_ORDERS" in mm
    assert "-.->" in mm  # APEX and job edges are dashed
    dot = render.to_dot(obj)
    assert dot.startswith('digraph "SHOP"') and '"ORDER_API" -> "ORDERS";' in dot
    assert mm.count("n_ORDER_API --> n_ORDERS") == 1  # depends + uses drawn once
    page = render.to_html(graph, "Dependencies of SHOP")
    assert "<!doctype html>" in page and "Open orders" in page and 'scope="col"' in page


def test_cli_impact_and_unused(capsys: pytest.CaptureFixture[str]) -> None:
    main(["impact", "orders", "--snapshot", str(FX / "shop.json"), "--apex", str(FX / "apex_apx")])
    out = capsys.readouterr().out
    assert "Changing ORDERS affects" in out and "NIGHTLY_ORDERS" in out and "Open orders" in out
    main(["unused", "--snapshot", str(FX / "shop.json")])
    assert "AUDIT_LOG" in capsys.readouterr().out


def test_cli_graph_focus(capsys: pytest.CaptureFixture[str]) -> None:
    main(
        [
            "graph",
            "--snapshot",
            str(FX / "shop.json"),
            "--focus",
            "V_OPEN_ORDERS",
            "--level",
            "subprogram",
            "--format",
            "mermaid",
        ]
    )
    out = capsys.readouterr().out
    assert "V_OPEN_ORDERS" in out and "ORDER_API.OPEN_COUNT" in out
    assert "CUSTOMERS" not in out and "AUDIT_LOG" not in out


def test_cli_unknown_object_exits() -> None:
    with pytest.raises(SystemExit):
        main(["impact", "nope", "--snapshot", str(FX / "shop.json")])


# --- live database -----------------------------------------------------------


@pytest.mark.integration
def test_live_kfg_schema() -> None:
    """Needs the demo schema (kesesfigyelo-apex) in a local Oracle Free container,
    compiled with PLSCOPE_SETTINGS='IDENTIFIERS:ALL, STATEMENTS:ALL'."""
    from plsql_deps.cli import _connect, _load_env
    from plsql_deps.snapshot import from_db

    _load_env()
    if not os.environ.get("PLSQL_DEPS_DSN"):
        pytest.skip("no PLSQL_DEPS_DSN")
    conn = _connect()
    try:
        snap = from_db(conn, "KFG")
    finally:
        conn.close()  # type: ignore[attr-defined]
    g = build(snap)
    edges = {(e.src, e.dst, e.kind) for e in g.edges}
    assert ("KFG_PARSE.PARSE_ONE", "KFG_GTFS_STATIC.LOAD_FROM_RAW", "calls") in edges
    assert ("KFG_GTFS_STATIC.LOAD_FILE", "KFG_ST_STOP", "uses") in edges
    assert ("job:KFG_FETCH_RT", "KFG_FETCH.RUN_RT_FETCH", "job") in edges
