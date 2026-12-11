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

from . import analysis, apex, i18n, render, sqli
from .graph import Graph, build, known_names
from .i18n import t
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
        sys.exit(t("msg.missing_settings", missing=", ".join(missing), env_file=ENV_FILE))
    return oracledb.connect(
        user=os.environ["PLSQL_DEPS_USER"],
        password=os.environ["PLSQL_DEPS_PASSWORD"],
        dsn=os.environ["PLSQL_DEPS_DSN"],
    )


def _snapshot(args: argparse.Namespace) -> Snapshot:
    if args.snapshot:
        return Snapshot.load(Path(args.snapshot))
    if not args.schema:
        sys.exit(t("msg.schema_or_snapshot"))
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
        print(t("msg.written", path=out), file=sys.stderr)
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
            sys.exit(t("msg.no_such_object", name=args.focus, schema=g.schema))
        keep = set(targets) | {a.node for a in analysis.impact(g, targets, args.depth)}
        g = g.subgraph(keep)
    if args.level == "object":
        g = g.object_level()
    title = t("graph.title", schema=g.schema)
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
        sys.exit(t("msg.no_such_object", name=args.object, schema=g.schema))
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
        sys.exit(t("msg.nothing_to_check"))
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


def build_parser() -> argparse.ArgumentParser:
    """The argument parser, with help texts in the current language (see `i18n.set_lang`)."""
    p = argparse.ArgumentParser(prog="plsql-deps", description=t("cli.description"))
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser, apex_opt: bool = True) -> None:
        sp.add_argument("--schema", help=t("cli.schema"))
        sp.add_argument("--snapshot", help=t("cli.snapshot"))
        if apex_opt:
            sp.add_argument("--apex", help=t("cli.apex"))
        sp.add_argument("-o", "--output", help=t("cli.output"))

    s = sub.add_parser("snapshot", help=t("cli.cmd.snapshot"), description=t("cli.cmd.snapshot"))
    common(s, apex_opt=False)
    s.set_defaults(func=cmd_snapshot)

    s = sub.add_parser("graph", help=t("cli.cmd.graph"), description=t("cli.cmd.graph"))
    common(s)
    s.add_argument(
        "--format", choices=["json", "mermaid", "dot", "html"], default="json", help=t("cli.graph.format")
    )
    s.add_argument("--level", choices=["object", "subprogram"], default="object", help=t("cli.graph.level"))
    s.add_argument("--focus", help=t("cli.graph.focus"))
    s.add_argument("--depth", type=int, default=50, help=t("cli.graph.depth"))
    s.set_defaults(func=cmd_graph)

    s = sub.add_parser("impact", help=t("cli.cmd.impact"), description=t("cli.cmd.impact"))
    s.add_argument("object", help=t("cli.impact.object"))
    common(s)
    s.add_argument("--depth", type=int, default=50, help=t("cli.impact.depth"))
    s.add_argument(
        "--conservative",
        action="store_true",
        help=t("cli.impact.conservative"),
    )
    s.set_defaults(func=cmd_impact)

    s = sub.add_parser("unused", help=t("cli.cmd.unused"), description=t("cli.cmd.unused"))
    common(s)
    s.set_defaults(func=cmd_unused)

    s = sub.add_parser("sqli", help=t("cli.cmd.sqli"), description=t("cli.cmd.sqli"))
    common(s)
    s.add_argument("--source", action="append", help=t("cli.sqli.source"))
    s.add_argument("--format", choices=["text", "json", "sarif"], default="text", help=t("cli.sqli.format"))
    s.add_argument(
        "--min-severity", choices=["low", "medium", "high"], default="low", help=t("cli.sqli.min_severity")
    )
    s.add_argument("--fail-on", choices=["low", "medium", "high"], help=t("cli.sqli.fail_on"))
    s.set_defaults(func=cmd_sqli)

    i18n.add_lang_option(p)
    return p


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    i18n.set_lang(i18n.lang_from_argv(argv))
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
