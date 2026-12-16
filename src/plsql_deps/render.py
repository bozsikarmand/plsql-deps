"""Output formats: JSON, Mermaid, Graphviz DOT and a self-contained HTML report."""

from __future__ import annotations

import html
import json
import re
from collections import Counter

from .analysis import Affected, Unused
from .graph import Graph
from .i18n import get_lang, t

_STYLE = {
    "TABLE": ("table", "#e8f1fb", "#1d4f91"),
    "VIEW": ("view", "#eaf6ec", "#1f6b33"),
    "PACKAGE": ("package", "#fdf1e3", "#8a4b08"),
    "TYPE": ("type", "#f3ecfa", "#5b2d86"),
    "SEQUENCE": ("sequence", "#f1f1f1", "#444444"),
    "job": ("job", "#fdeaea", "#8f1d1d"),
    "apex": ("apex", "#e7f6f7", "#0f5f66"),
}


def _sid(node_id: str) -> str:
    return "n_" + re.sub(r"\W", "_", node_id)


def _key(g: Graph, node_id: str) -> str:
    n = g.nodes[node_id]
    if n.kind in ("job", "apex"):
        return n.kind
    if n.kind == "subprogram":
        return "TYPE" if g.in_type(node_id) else "PACKAGE"
    return n.type


def _cls(g: Graph, node_id: str) -> str:
    return _STYLE.get(_key(g, node_id), ("other", "#ffffff", "#333333"))[0]


def _pairs(g: Graph) -> list[tuple[str, str, bool]]:
    """One drawn edge per (src, dst); dashed when it comes only from APEX, a job or an override."""
    kinds: dict[tuple[str, str], set[str]] = {}
    for e in g.edges:
        kinds.setdefault((e.src, e.dst), set()).add(e.kind)
    return [(s, d, k <= {"apex", "job", "override"}) for (s, d), k in sorted(kinds.items())]


def to_json(g: Graph) -> str:
    return json.dumps(
        {
            "schema": g.schema,
            "nodes": [vars(n) for n in sorted(g.nodes.values(), key=lambda n: n.id)],
            "edges": [vars(e) for e in sorted(g.edges, key=lambda e: (e.src, e.dst, e.kind))],
            "external": {k: sorted(v) for k, v in sorted(g.external.items())},
        },
        ensure_ascii=False,
        indent=1,
    )


def to_mermaid(g: Graph) -> str:
    lines = ["flowchart LR"]
    for n in sorted(g.nodes.values(), key=lambda n: n.id):
        label = n.label.replace('"', "'")
        shape = f'[("{label}")]' if n.type == "TABLE" else f'["{label}"]'
        lines.append(f"    {_sid(n.id)}{shape}:::{_cls(g, n.id)}")
    for src, dst, dashed in _pairs(g):
        lines.append(f"    {_sid(src)} {'-.->' if dashed else '-->'} {_sid(dst)}")
    for name, fill, stroke in _STYLE.values():
        lines.append(f"    classDef {name} fill:{fill},stroke:{stroke},color:#111")
    return "\n".join(lines) + "\n"


def to_dot(g: Graph) -> str:
    lines = [f'digraph "{g.schema}" {{', "  rankdir=LR;", '  node [shape=box, fontname="Helvetica"];']
    for n in sorted(g.nodes.values(), key=lambda n: n.id):
        _, fill, stroke = _STYLE.get(_key(g, n.id), ("", "#ffffff", "#333333"))
        shape = "cylinder" if n.type == "TABLE" else "box"
        lines.append(
            f'  "{n.id}" [label="{n.label}", shape={shape}, style=filled, '
            f'fillcolor="{fill}", color="{stroke}"];'
        )
    for src, dst, dashed in _pairs(g):
        lines.append(f'  "{src}" -> "{dst}"{" [style=dashed]" if dashed else ""};')
    lines.append("}")
    return "\n".join(lines) + "\n"


def impact_text(g: Graph, targets: list[str], affected: list[Affected]) -> str:
    if not affected:
        return t("impact.nothing", schema=g.schema, targets=", ".join(targets)) + "\n"
    out = [t("impact.header", target=targets[0], n=len(affected)) + "\n"]
    groups: dict[str, list[Affected]] = {}
    for a in affected:
        n = g.nodes[a.node]
        key = n.kind if n.kind in ("apex", "job") else "object"
        groups.setdefault(key, []).append(a)
    for key in ("object", "apex", "job"):
        if key in groups:
            out.append(t(f"impact.{key}") + ":")
            for a in groups[key]:
                n = g.nodes[a.node]
                out.append(f"  {'  ' * (a.distance - 1)}{n.label} ({n.type}) <- {a.kind} {a.via}")
            out.append("")
    return "\n".join(out)


def unused_text(items: list[Unused]) -> str:
    if not items:
        return t("unused.none") + "\n"
    out = [t("unused.header"), ""]
    for u in items:
        out.append(f"  {u.type:<10} {u.node:<45} {u.reason}")
    return "\n".join(out) + "\n"


def to_html(g: Graph, title: str) -> str:
    obj = g.object_level()
    db_only = obj.subgraph({n.id for n in obj.nodes.values() if n.kind == "object"})
    counts = Counter(n.type if n.kind == "object" else n.kind for n in g.nodes.values())
    edge_counts = Counter(e.kind for e in g.edges)
    rows = []
    for e in sorted(g.edges, key=lambda e: (e.src, e.dst)):
        rows.append(
            f"<tr><td>{html.escape(g.nodes[e.src].label)}</td><td>{e.kind}</td>"
            f"<td>{html.escape(g.nodes[e.dst].label)}</td><td>{html.escape(e.detail)}</td></tr>"
        )
    stats = "".join(f"<li>{html.escape(k)}: {v}</li>" for k, v in sorted(counts.items()))
    estats = "".join(f"<li>{html.escape(k)}: {v}</li>" for k, v in sorted(edge_counts.items()))
    keys = ("nodes", "edges", "objects", "objects_note", "all_edges", "from", "kind", "to", "where")
    h = {k: html.escape(t(f"html.{k}")) for k in keys}
    cols = (
        f'<div class="cols"><div><h2>{h["nodes"]}</h2><ul>{stats}</ul></div>'
        f"<div><h2>{h['edges']}</h2><ul>{estats}</ul></div></div>"
    )
    th = "".join(f'<th scope="col">{h[k]}</th>' for k in ("from", "kind", "to"))
    return f"""<!doctype html>
<html lang="{get_lang()}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
 body{{font:15px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:1200px;padding:0 1rem;color:#1b1b1b}}
 table{{border-collapse:collapse;width:100%;font-size:13px}}
 th,td{{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left}}
 th{{background:#f4f4f4;position:sticky;top:0}} .cols{{display:flex;gap:3rem}} pre.mermaid{{overflow:auto}}
</style></head><body>
<h1>{html.escape(title)}</h1>
{cols}
<h2>{h["objects"]}</h2>
<p>{h["objects_note"]}</p>
<pre class="mermaid">{html.escape(to_mermaid(db_only))}</pre>
<h2>{h["all_edges"]}</h2>
<table><thead><tr>{th}
<th scope="col">{h["where"]}</th></tr></thead><tbody>{"".join(rows)}</tbody></table>
<script type="module">import m from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";
m.initialize({{startOnLoad:true,maxTextSize:500000,flowchart:{{useMaxWidth:false}}}});</script>
</body></html>
"""
