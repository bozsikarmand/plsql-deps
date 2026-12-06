"""Command line interface.

    plsql-deps snapshot --schema KFG -o kfg.json
    plsql-deps graph    --snapshot kfg.json --apex ./apex --format mermaid
    plsql-deps impact   KFG_ST_STOP --snapshot kfg.json --apex ./apex
    plsql-deps unused   --snapshot kfg.json --apex ./apex
    plsql-deps sqli     --source ./db --apex ./apex --format sarif

Without --snapshot the commands read the database directly. Connection settings
come from PLSQL_DEPS_USER, PLSQL_DEPS_PASSWORD and PLSQL_DEPS_DSN, or from a
.env file in the current directory or ~/.config/plsql-deps/.env. The account
only needs read access to the dictionary (SELECT_CATALOG_ROLE); it never writes.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import analysis, apex, render, sqli
from .graph import Graph, build, known_names
from .snapshot import Snapshot, from_db

ENV_FILE = Path.home() / ".config" / "plsql-deps" / ".env"


def _load_env() -> None:
    """Fill missing settings from ./.env, then ~/.config/plsql-deps/.env.

    Variables already set in the environment always win.
    """
    for env_file in (Path.cwd() / ".env", ENV_FILE):
        if not env_file.is_file():
            continue
        for line in env_file.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() and not key.lstrip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())


def _connect() -> object:
    import oracledb

    _load_env()
    missing = [
        k for k in ("PLSQL_DEPS_USER", "PLSQL_DEPS_PASSWORD", "PLSQL_DEPS_DSN") if not os.environ.get(k)
    ]
    if missing:
        sys.exit(f"Missing connection settings: {', '.join(missing)} (environment, ./.env or {ENV_FILE})")
    return oracledb.connect(
        user=os.environ["PLSQL_DEPS_USER"],
        password=os.environ["PLSQL_DEPS_PASSWORD"],
        dsn=os.environ["PLSQL_DEPS_DSN"],
    )


def _snapshot(args: argparse.Namespace) -> Snapshot:
    if args.snapshot:
        return Snapshot.load(Path(args.snapshot))
    if not args.schema:
        sys.exit("Give --schema (read from the database) or --snapshot FILE.")
    conn = _connect()
    try:
        return from_db(conn, args.schema)
    finally:
        conn.close()  # type: ignore[attr-defined]


def _graph(args: argparse.Namespace) -> Graph:
    snap = _snapshot(args)
    refs = None
    if args.apex:
        objects, members = known_names(snap)
        refs = apex.scan(Path(args.apex), snap.schema, objects, members)
    return build(snap, refs)


def _write(text: str, out: str | None) -> None:
    if out:
        Path(out).write_text(text, encoding="utf-8")
        print(f"written: {out}", file=sys.stderr)
    else:
        sys.stdout.write(text)


def cmd_snapshot(args: argparse.Namespace) -> None:
    snap = _snapshot(args)
    _write(snap.to_json() + "\n", args.output)


def cmd_graph(args: argparse.Namespace) -> None:
    g = _graph(args)
    if args.focus:
        targets = analysis.resolve(g, args.focus)
        if not targets:
            sys.exit(f"{args.focus}: no such object or subprogram in schema {g.schema}")
        keep = set(targets) | {a.node for a in analysis.impact(g, targets, args.depth)}
        g = g.subgraph(keep)
    if args.level == "object":
        g = g.object_level()
    title = f"Dependencies of schema {g.schema}"
    if args.format == "json":
        text = render.to_json(g)
    elif args.format == "mermaid":
        text = render.to_mermaid(g)
    elif args.format == "dot":
        text = render.to_dot(g)
    else:
        text = render.to_html(g, title)
    _write(text, args.output)


def cmd_impact(args: argparse.Namespace) -> None:
    g = _graph(args)
    targets = analysis.resolve(g, args.object)
    if not targets:
        sys.exit(f"{args.object}: no such object or subprogram in schema {g.schema}")
    affected = analysis.impact(g, targets, args.depth, args.conservative)
    _write(render.impact_text(g, targets, affected), args.output)


def cmd_unused(args: argparse.Namespace) -> None:
    g = _graph(args)
    _write(render.unused_text(analysis.unused(g)), args.output)


def cmd_sqli(args: argparse.Namespace) -> None:
    snap = _snapshot(args) if (args.snapshot or args.schema) else None
    blocks = []
    if args.apex:
        blocks = [
            (
                f"apex:{b.component}" + (f" ({b.label})" if b.label else ""),
                str(Path(args.apex) / b.file),
                b.line,
                b.code,
            )
            for b in apex.code_blocks(Path(args.apex))
        ]
    sources, specs = sqli.collect(
        [(s.name, s.type, s.text) for s in snap.sources] if snap else [],
        [Path(d) for d in args.source or []],
        blocks,
    )
    if not sources:
        sys.exit("Nothing to check: give --source DIR, --apex DIR, or a snapshot taken with source code.")
    findings = sqli.run(sources, specs)
    floor = sqli.SEVERITY[args.min_severity]
    findings = [f for f in findings if sqli.SEVERITY[f.severity] >= floor]
    if snap is not None:
        g = _graph(args) if args.apex else build(snap, None)
        for f in findings:
            node = ".".join(f.subprogram.split(".")[:2])
            if node not in g.nodes:
                continue
            entries = [
                g.nodes[a.node].label if g.nodes[a.node].kind == "apex" else a.node
                for a in analysis.impact(g, [node])
                if g.nodes[a.node].kind in analysis.ENTRY_KINDS
            ]
            f.reachable_from = sorted(set(entries))
    if args.format == "json":
        text = sqli.to_json(findings)
    elif args.format == "sarif":
        text = sqli.to_sarif(findings)
    else:
        text = sqli.to_text(findings)
    _write(text, args.output)
    if args.fail_on and any(sqli.SEVERITY[f.severity] >= sqli.SEVERITY[args.fail_on] for f in findings):
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="plsql-deps", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser, apex_opt: bool = True) -> None:
        sp.add_argument("--schema", help="schema to read from the database")
        sp.add_argument("--snapshot", help="read a snapshot file instead of the database")
        if apex_opt:
            sp.add_argument("--apex", help="directory of an exported APEX application (.apx or split .sql)")
        sp.add_argument("-o", "--output", help="write to a file instead of stdout")

    s = sub.add_parser("snapshot", help="save the schema metadata as JSON")
    common(s, apex_opt=False)
    s.set_defaults(func=cmd_snapshot)

    s = sub.add_parser("graph", help="dependency graph")
    common(s)
    s.add_argument("--format", choices=["json", "mermaid", "dot", "html"], default="json")
    s.add_argument("--level", choices=["object", "subprogram"], default="object")
    s.add_argument("--focus", help="only OBJECT and everything a change to it affects")
    s.add_argument("--depth", type=int, default=50, help="hops for --focus (default 50)")
    s.set_defaults(func=cmd_graph)

    s = sub.add_parser("impact", help="what is affected if OBJECT changes")
    s.add_argument("object", help="OBJECT, OBJECT.SUBPROGRAM or SCHEMA.OBJECT")
    common(s)
    s.add_argument("--depth", type=int, default=50, help="maximum number of hops (default 50)")
    s.add_argument(
        "--conservative",
        action="store_true",
        help="follow the full object-level invalidation chain instead of PL/Scope call paths",
    )
    s.set_defaults(func=cmd_impact)

    s = sub.add_parser("unused", help="objects and subprograms nothing references")
    common(s)
    s.set_defaults(func=cmd_unused)

    s = sub.add_parser("sqli", help="SQL injection risks in dynamic SQL")
    common(s)
    s.add_argument(
        "--source", action="append", help="directory or file of PL/SQL scripts (.sql, .pks, .pkb ...)"
    )
    s.add_argument("--format", choices=["text", "json", "sarif"], default="text")
    s.add_argument("--min-severity", choices=["low", "medium", "high"], default="low")
    s.add_argument("--fail-on", choices=["low", "medium", "high"], help="exit 1 if a finding is this severe")
    s.set_defaults(func=cmd_sqli)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
