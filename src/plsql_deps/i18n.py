"""English and Hungarian text for the command line and the text and HTML reports.

Only text a person reads is here. JSON, SARIF, Mermaid and DOT output, object names, edge kinds,
severities (low, medium, high: also the values of --min-severity) and the finding reasons, which
JSON and SARIF carry too, stay as they are.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

LANGS = ("en", "hu")
_current = "en"


def default_lang(environ: Mapping[str, str] | None = None) -> str:
    """`hu` if the locale (LC_ALL, LC_MESSAGES, then LANG) is Hungarian, otherwise `en`."""
    env = os.environ if environ is None else environ
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = env.get(var)
        if value:
            return "hu" if value.lower().startswith("hu") else "en"
    return "en"


def lang_from_argv(argv: Sequence[str], environ: Mapping[str, str] | None = None) -> str:
    """The `--lang` value anywhere on the command line, else the locale default.

    Read before the parser is built, so that `--help` is already in that language. An invalid
    value is left to the parser to report.
    """
    for i, arg in enumerate(argv):
        if arg == "--":
            break
        value = None
        if arg == "--lang" and i + 1 < len(argv):
            value = argv[i + 1]
        elif arg.startswith("--lang="):
            value = arg.split("=", 1)[1]
        if value in LANGS:
            return value
    return default_lang(environ)


def set_lang(lang: str) -> None:
    global _current
    if lang not in LANGS:
        raise ValueError(f"unknown language {lang!r}; known: {', '.join(LANGS)}")
    _current = lang


def get_lang() -> str:
    return _current


def t(key: str, /, lang: str | None = None, **values: Any) -> str:
    """The text for `key` in `lang` (default: the current language), formatted with `values`."""
    text = MESSAGES[lang or _current].get(key) or MESSAGES["en"][key]
    return text.format(**values) if values else text


class _Formatter(argparse.HelpFormatter):
    def add_usage(
        self, usage: str | None, actions: Iterable[Any], groups: Iterable[Any], prefix: str | None = None
    ) -> None:
        super().add_usage(usage, actions, groups, t("cli.usage") if prefix is None else prefix)


def add_lang_option(parser: argparse.ArgumentParser) -> None:
    """Add `--lang` to the parser and every subcommand, and translate argparse's own headings.

    argparse's error messages stay in English: Python ships no Hungarian catalogue for them.
    """
    parser.formatter_class = _Formatter
    parser._positionals.title = t("cli.positionals")
    parser._optionals.title = t("cli.options")
    parser.add_argument("--lang", choices=LANGS, default=_current, help=t("cli.lang"))
    for action in parser._actions:
        if isinstance(action, argparse._HelpAction):
            action.help = t("cli.help")
        elif isinstance(action, argparse._SubParsersAction):
            for sub in set(action.choices.values()):
                add_lang_option(sub)


COMMON: dict[str, dict[str, str]] = {
    "en": {
        "cli.usage": "usage: ",
        "cli.positionals": "positional arguments",
        "cli.options": "options",
        "cli.help": "show this help message and exit",
        "cli.lang": "language of the messages and reports (default: hu if LC_ALL, LC_MESSAGES or LANG "
        "starts with hu, otherwise en)",
    },
    "hu": {
        "cli.usage": "használat: ",
        "cli.positionals": "pozicionális argumentumok",
        "cli.options": "kapcsolók",
        "cli.help": "ez a súgó, majd kilépés",
        "cli.lang": "az üzenetek és a jelentések nyelve (alapértelmezés: hu, ha az LC_ALL, az LC_MESSAGES "
        "vagy a LANG hu-val kezdődik, egyébként en)",
    },
}

_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "cli.description": "Command line interface.",
        "cli.schema": "schema to read from the database",
        "cli.snapshot": "read a snapshot file instead of the database",
        "cli.apex": "directory of an exported APEX application (.apx or split .sql)",
        "cli.output": "write to a file instead of stdout",
        "cli.cmd.snapshot": "save the schema metadata as JSON",
        "cli.cmd.graph": "dependency graph",
        "cli.graph.format": "output format (default json)",
        "cli.graph.level": "draw objects or subprograms (default object)",
        "cli.graph.focus": "only OBJECT and everything a change to it affects",
        "cli.graph.depth": "hops for --focus (default 50)",
        "cli.cmd.impact": "what is affected if OBJECT changes",
        "cli.impact.object": "OBJECT, OBJECT.SUBPROGRAM or SCHEMA.OBJECT",
        "cli.impact.depth": "maximum number of hops (default 50)",
        "cli.impact.conservative": "follow the full object-level invalidation chain instead of PL/Scope "
        "call paths",
        "cli.cmd.unused": "objects and subprograms nothing references",
        "cli.cmd.sqli": "SQL injection risks in dynamic SQL",
        "cli.sqli.source": "directory or file of PL/SQL scripts (.sql, .pks, .pkb ...)",
        "cli.sqli.format": "output format (default text)",
        "cli.sqli.min_severity": "report findings of at least this severity (default low)",
        "cli.sqli.fail_on": "exit 1 if a finding is this severe",
        "msg.missing_settings": "Missing connection settings: {missing} (environment, ./.env or {env_file})",
        "msg.schema_or_snapshot": "Give --schema (read from the database) or --snapshot FILE.",
        "msg.no_such_object": "{name}: no such object or subprogram in schema {schema}",
        "msg.nothing_to_check": "Nothing to check: give --source DIR, --apex DIR, or a snapshot taken with "
        "source code.",
        "msg.written": "written: {path}",
        "graph.title": "Dependencies of schema {schema}",
        "impact.nothing": "Nothing in schema {schema} uses {targets}.",
        "impact.header": "Changing {target} affects {n} units:",
        "impact.object": "Database objects",
        "impact.apex": "APEX components",
        "impact.job": "Scheduler jobs",
        "unused.none": "Every object and subprogram is referenced.",
        "unused.header": "Candidates (verify before removing: dynamic SQL and other schemas are not "
        "visible):",
        "unused.object": "no reference from code, views, APEX or jobs",
        "unused.subprogram": "subprogram not called inside the schema, APEX or jobs",
        "sqli.none": "No SQL injection risks found in dynamic SQL.",
        "sqli.summary": "{n} dynamic SQL finding(s): ",
        "sqli.line": "line {line}",
        "sqli.reachable": "reachable from: ",
        "html.nodes": "Nodes",
        "html.edges": "Edges",
        "html.objects": "Database objects",
        "html.objects_note": "APEX components and scheduler jobs are listed in the edge table below.",
        "html.all_edges": "All edges",
        "html.from": "From",
        "html.kind": "Kind",
        "html.to": "To",
        "html.where": "Where",
    },
    "hu": {
        "cli.description": "Parancssori felület.",
        "cli.schema": "az adatbázisból olvasandó séma",
        "cli.snapshot": "pillanatképfájl olvasása az adatbázis helyett",
        "cli.apex": "exportált APEX-alkalmazás könyvtára (.apx vagy szétbontott .sql)",
        "cli.output": "fájlba írás a standard kimenet helyett",
        "cli.cmd.snapshot": "a séma metaadatainak mentése JSON-ként",
        "cli.cmd.graph": "függőségi gráf",
        "cli.graph.format": "kimeneti formátum (alapértelmezés: json)",
        "cli.graph.level": "objektumok vagy alprogramok rajzolása (alapértelmezés: object)",
        "cli.graph.focus": "csak az OBJEKTUM és minden, amit a módosítása érint",
        "cli.graph.depth": "lépések száma --focus mellett (alapértelmezés: 50)",
        "cli.cmd.impact": "mit érint az OBJEKTUM módosítása",
        "cli.impact.object": "OBJEKTUM, OBJEKTUM.ALPROGRAM vagy SÉMA.OBJEKTUM",
        "cli.impact.depth": "a lépések legnagyobb száma (alapértelmezés: 50)",
        "cli.impact.conservative": "a teljes objektumszintű érvénytelenítési láncot követi a PL/Scope "
        "hívási útjai helyett",
        "cli.cmd.unused": "objektumok és alprogramok, amelyekre semmi nem hivatkozik",
        "cli.cmd.sqli": "SQL injection kockázatok dinamikus SQL-ben",
        "cli.sqli.source": "PL/SQL-szkriptek könyvtára vagy fájlja (.sql, .pks, .pkb ...)",
        "cli.sqli.format": "kimeneti formátum (alapértelmezés: text)",
        "cli.sqli.min_severity": "csak legalább ilyen súlyos találatok (alapértelmezés: low)",
        "cli.sqli.fail_on": "1-es kilépési kód, ha egy találat legalább ilyen súlyos",
        "msg.missing_settings": "Hiányzó kapcsolódási adatok: {missing} (környezet, ./.env vagy {env_file})",
        "msg.schema_or_snapshot": "Adja meg a --schema (olvasás az adatbázisból) vagy a --snapshot FÁJL "
        "kapcsolót.",
        "msg.no_such_object": "{name}: nincs ilyen objektum vagy alprogram a(z) {schema} sémában",
        "msg.nothing_to_check": "Nincs mit ellenőrizni: adja meg a --source KÖNYVTÁR, az --apex KÖNYVTÁR "
        "kapcsolót, vagy egy forráskóddal készült pillanatképet.",
        "msg.written": "kiírva: {path}",
        "graph.title": "A(z) {schema} séma függőségei",
        "impact.nothing": "A(z) {schema} sémában semmi nem használja ezt: {targets}.",
        "impact.header": "A(z) {target} módosítása {n} egységet érint:",
        "impact.object": "Adatbázis-objektumok",
        "impact.apex": "APEX-komponensek",
        "impact.job": "Ütemezett jobok",
        "unused.none": "Minden objektumra és alprogramra van hivatkozás.",
        "unused.header": "Jelöltek (törlés előtt ellenőrizze: a dinamikus SQL és a többi séma nem látszik):",
        "unused.object": "nincs rá hivatkozás kódból, nézetből, APEX-ből vagy jobból",
        "unused.subprogram": "az alprogramot sem a sémán belül, sem APEX-ből, sem jobból nem hívják",
        "sqli.none": "Dinamikus SQL-ben nem található SQL injection kockázat.",
        "sqli.summary": "{n} dinamikus SQL-találat: ",
        "sqli.line": "{line}. sor",
        "sqli.reachable": "elérhető innen: ",
        "html.nodes": "Csomópontok",
        "html.edges": "Élek",
        "html.objects": "Adatbázis-objektumok",
        "html.objects_note": "Az APEX-komponensek és az ütemezett jobok a lenti éltáblázatban szerepelnek.",
        "html.all_edges": "Minden él",
        "html.from": "Honnan",
        "html.kind": "Fajta",
        "html.to": "Hová",
        "html.where": "Hol",
    },
}

MESSAGES: dict[str, dict[str, str]] = {lang: {**COMMON[lang], **_TEXT[lang]} for lang in LANGS}
