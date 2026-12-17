**English** · [Magyar](README.hu.md)

# plsql-deps

[![CI](https://github.com/bozsikarmand/plsql-deps/actions/workflows/ci.yml/badge.svg)](https://github.com/bozsikarmand/plsql-deps/actions/workflows/ci.yml)

Dependency, impact and SQL injection analysis for Oracle PL/SQL schemas and the Oracle APEX applications built on them.

**Status:** active, version 0.2.0, started in December 2026. A command-line tool written in Python; it only reads the database.

It answers four questions before a change goes out:

- **What breaks if I change this?** `impact` lists every package subprogram, object type method, view, APEX page component and scheduler job that uses a table, a package or a single procedure, directly or through a chain of calls.
- **What does this schema look like?** `graph` draws the dependencies as Mermaid, Graphviz DOT, JSON or a self-contained HTML report.
- **What is no longer used?** `unused` lists objects and subprograms nothing references, as candidates for review.
- **Can this dynamic SQL be injected?** `sqli` traces every string that is executed (`EXECUTE IMMEDIATE`, `OPEN ... FOR`, `DBMS_SQL.PARSE`, `APEX_EXEC`, APEX "function body returning SQL") back to where its parts come from, and reports which APEX page or scheduler job reaches it.

The database already knows object-level dependencies. `plsql-deps` adds the two things it does not track: **which subprogram** calls or reads what (from PL/Scope), and **what the APEX application and the scheduler jobs reference** in their embedded SQL and PL/SQL.

## Example: the Budapest Transit Delays schema

The examples in [`examples/`](examples/) come from the schema of [Budapest Transit Delays APEX](https://github.com/bozsikarmand/budapest-transit-delays-apex) (kesesfigyelo-apex), a Budapest public transit delay monitor built entirely in Oracle Database and APEX (14 packages, 28 tables, 9 views, 9 scheduler jobs, an APEX application of 12 pages including the global and login pages, with an AI agent).

What is affected if the stops table `KFG_ST_STOP` changes:

```text
$ plsql-deps impact KFG_ST_STOP --snapshot examples/kfg-snapshot.json --apex examples/kfg-apex
Changing KFG_ST_STOP affects 13 units:

Database objects:
  KFG_GTFS_STATIC (PACKAGE) <- depends KFG_ST_STOP
  KFG_GTFS_STATIC.LOAD_FILE (PROCEDURE) <- uses KFG_ST_STOP
  KFG_GTFS_STATIC.LOAD_FROM_RAW (PROCEDURE) <- uses KFG_ST_STOP
    KFG_PARSE.PARSE_ONE (PROCEDURE) <- calls KFG_GTFS_STATIC.LOAD_FROM_RAW
      KFG_FETCH.RUN_STATIC_FETCH (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
      KFG_PARSE.PARSE_PENDING (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
      KFG_PARSE.REPARSE (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
      KFG_TEST_FETCH_PARSE.RUN (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
        KFG_FETCH.RUN_PARSE (PROCEDURE) <- calls KFG_PARSE.PARSE_PENDING

APEX components:
  Megállónkénti késés (region) <- apex KFG_ST_STOP
  Késéstérkép (region) <- apex KFG_ST_STOP

Scheduler jobs:
        KFG_FETCH_STATIC (JOB) <- job KFG_FETCH.RUN_STATIC_FETCH
          KFG_PARSE_RT (JOB) <- job KFG_FETCH.RUN_PARSE
```

Object-level dependencies alone would report 27 affected units here (`--conservative` shows that view), because every package that depends on an affected package counts. PL/Scope narrows it to the subprograms that actually read the table and their callers.

The same question for one function, drawn with `graph --focus`:

```mermaid
flowchart LR
    T["KFG_GTFS_STATIC.GTFS_TIME_TO_SECS"]:::changed
    LSTF["KFG_GTFS_STATIC.LOAD_STOP_TIMES_FILTERED"]
    LFR["KFG_GTFS_STATIC.LOAD_FROM_RAW"]
    PO["KFG_PARSE.PARSE_ONE"]
    PP["KFG_PARSE.PARSE_PENDING"]
    RP["KFG_PARSE.REPARSE"]
    RSF["KFG_FETCH.RUN_STATIC_FETCH"]
    RPA["KFG_FETCH.RUN_PARSE"]
    TM["KFG_TEST_METRICS.RUN"]
    TFP["KFG_TEST_FETCH_PARSE.RUN"]
    J1(["job KFG_FETCH_STATIC"]):::job
    J2(["job KFG_PARSE_RT"]):::job
    LSTF --> T
    TM --> T
    LFR --> LSTF
    PO --> LFR
    PP --> PO
    RP --> PO
    TFP --> PO
    TFP --> RP
    RSF --> PO
    RPA --> PP
    J1 -.-> RSF
    J2 -.-> RPA
    classDef changed fill:#fdeaea,stroke:#8f1d1d,color:#111
    classDef job fill:#e7f6f7,stroke:#0f5f66,color:#111
```

All example commands run from a fresh clone without a database: [`examples/kfg-snapshot.json`](examples/kfg-snapshot.json) is the dictionary snapshot and [`examples/kfg-apex/`](examples/kfg-apex/) is a copy of the application's `.apx` export (pages and shared components; translated text messages and binary files left out), taken from kesesfigyelo-apex commit `f06c7a7`.

```bash
uv sync
uv run plsql-deps impact KFG_ST_STOP --snapshot examples/kfg-snapshot.json --apex examples/kfg-apex
uv run plsql-deps graph --snapshot examples/kfg-snapshot.json --apex examples/kfg-apex --format html -o report.html
```

Generated files: [full graph (Mermaid)](examples/kfg-graph.mmd), [DOT](examples/kfg-graph.dot), [JSON](examples/kfg-graph.json), [HTML report](examples/kfg-graph.html), [unused candidates](examples/unused.txt), [snapshot](examples/kfg-snapshot.json).

## SQL injection in dynamic SQL

`sqli` reads PL/SQL source (script files, `DBA_SOURCE` through a snapshot, and the code embedded in an APEX export) and checks every place that runs a string as SQL or PL/SQL. Each part of the string is traced back through local variables and assignments:

| Where the value comes from | Severity | Why |
|---|---|---|
| a parameter of a public subprogram | high | any caller decides the SQL text |
| APEX session state: `:P1_X`, `V('P1_X')`, `&P1_X.` | high | the user types it |
| a parameter of a private or nested subprogram | follows the callers | the call sites in the same unit are checked; if every caller passes a constant it drops to low |
| a value read with `SELECT ... INTO`, `FETCH` or a cursor loop | medium | second-order injection: whoever can write that table can inject |
| an object name from `USER_`/`ALL_`/`DBA_` views | low | quoted identifiers can still contain unexpected text |
| a `DATE` or `TIMESTAMP` converted implicitly | low | lateral SQL injection through the session's NLS format |
| a constant elsewhere or a function result it cannot follow | low | untraced, worth a look |

Safe and not reported: literals, numbers, bind variables in `USING`, `DBMS_ASSERT.ENQUOTE_LITERAL`/`ENQUOTE_NAME`/`SIMPLE_SQL_NAME`/`QUALIFIED_SQL_NAME`/`SQL_OBJECT_NAME`/`SCHEMA_NAME`, `APEX_ESCAPE.ENQUOTE_LITERAL`/`ENQUOTE_NAME`, and `TO_CHAR` of a date with an explicit format. `DBMS_ASSERT.NOOP` is reported, because it checks nothing.

[`examples/sqli-demo/`](examples/sqli-demo/) is a small package and APEX page with one case of each kind (the comments in [`hr_report.pkb`](examples/sqli-demo/db/hr_report.pkb) say what to expect):

```text
$ plsql-deps sqli --source examples/sqli-demo/db --apex examples/sqli-demo/apex
10 dynamic SQL finding(s): 6 high, 2 medium, 2 low

[HIGH] HR_REPORT.EXEC_PRIVATE (examples/sqli-demo/db/hr_report.pkb:77)
  EXECUTE IMMEDIATE: p_stmt
  - parameter: parameter p_stmt of hr_report.exec_private <- parameter p_where of hr_report.archive (public: any caller)

[HIGH] apex:page 10 / region employees (Employees) (examples/sqli-demo/apex/page-00010.apx:8)
  substitution string in code: where ename like '%&P10_SEARCH.%'
  - apex-item: &P10_SEARCH. is pasted into the code text; use the bind variable :P10_SEARCH

[LOW] HR_REPORT.REBUILD_INDEXES.RUN_DDL (examples/sqli-demo/db/hr_report.pkb:45)
  EXECUTE IMMEDIATE: p_ddl
  - parameter: parameter p_ddl of hr_report.rebuild_indexes.run_ddl; all 2 call sites pass constants
...
```

Full output: [`report.txt`](examples/sqli-demo/report.txt), [`report.sarif`](examples/sqli-demo/report.sarif). With a snapshot, each finding also lists the APEX components and scheduler jobs that reach it through the call graph. The example snapshot holds no `DBA_SOURCE` text, so for the Budapest Transit Delays schema the package sources of kesesfigyelo-apex are passed with `--source` next to `--snapshot`; there the one finding is a nested batch-delete helper whose six call sites all pass constants, run by the `KFG_BUILD_METRICS` and `KFG_BUILD_FULL` jobs.

In CI, `--fail-on high` makes the run fail and `--format sarif` produces a report that GitHub code scanning can show on pull requests:

```yaml
- run: uv run plsql-deps sqli --source db --apex apex --format sarif -o sqli.sarif
- uses: github/codeql-action/upload-sarif@v4
  with: { sarif_file: sqli.sarif }
- run: uv run plsql-deps sqli --source db --apex apex --fail-on high
```

## How it works

| Source | What it gives | Edge kind |
|---|---|---|
| `DBA_DEPENDENCIES` | object-level dependencies (package bodies are folded into their package) | `depends` |
| PL/Scope `DBA_IDENTIFIERS` | which subprogram calls which subprogram, in packages and object types | `calls` |
| PL/Scope `DBA_IDENTIFIERS` + `DBA_STATEMENTS` | which subprogram reads or writes which table, view or sequence, or refers to which object or collection type | `uses` |
| PL/Scope `DBA_IDENTIFIERS` | which object type is created under which supertype | `inherits` |
| the two above | which subtype method may run when the supertype's method is called | `override` |
| `DBA_SCHEDULER_JOBS` | which package or procedure a job runs | `job` |
| APEX export | which page, region, process or AI agent tool references which object | `apex` |

The PL/Scope walk follows each identifier's context up to the subprogram that contains it. With `STATEMENTS:ALL` the context of a table reference is the SQL statement, so the statements are read as well.

**Object types.** For a call such as `item.do_execute()` PL/Scope names the method of the declared type, while the method that runs may belong to a subtype. The `override` edge leads from the supertype's method to the nearest method of the same name in each subtype, so `impact` on an overriding method also finds the callers of the supertype's method. It marks a possible call, not a certain one, and is drawn dashed.

**Stable output.** The same snapshot and export give byte-identical output on every run, so generated files can be committed and diffed. Edges are sorted by source, target, kind and line number. When several references collapse into one object-level edge, it keeps the detail of the first of them in this order.

**APEX exports.** Both layouts are supported. In the readable `.apx` export (APEX 24.2 and later) components open with `type id (` and code sits in fenced `sql` or `plsql` blocks; each block is attributed to the innermost named component, for example `page 2 / region megallo-report`. In the classic split export (`apex export -split`) each `create_*` call is one component. Comments, string literals and bind variables are removed before names are matched.

## Getting started

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

**1. A read-only account.** The tool never writes. A dedicated account needs only dictionary access:

```sql
create user plsql_deps identified by "..." ;
grant create session, select_catalog_role to plsql_deps;
```

Connection settings come from `PLSQL_DEPS_USER`, `PLSQL_DEPS_PASSWORD` and `PLSQL_DEPS_DSN` (for example `localhost:1521/FREEPDB1`), or from a `.env` file in the current directory or `~/.config/plsql-deps/.env` (template: [`.env.example`](.env.example)). Environment variables take precedence. Without access to the `DBA_*` views it falls back to `ALL_*`.

**2. PL/Scope data** (for subprogram-level results), compiled once by the schema owner:

```sql
alter session set plscope_settings = 'IDENTIFIERS:ALL, STATEMENTS:ALL';
declare
  has_dependents exception;
  pragma exception_init(has_dependents, -2311);
begin
  for t in (select object_name, object_type from user_objects
             where object_type in ('TYPE', 'TYPE BODY') order by object_type, object_name) loop
    begin
      execute immediate 'alter type "' || t.object_name || '" compile '
        || case t.object_type when 'TYPE' then 'specification' else 'body' end;
    exception
      when has_dependents then
        dbms_output.put_line('skipped: ' || t.object_name);
    end;
  end loop;
end;
/
exec dbms_utility.compile_schema(schema => user, compile_all => true, reuse_settings => false)
```

`compile_schema` skips object types, so they are compiled first. Oracle refuses to recompile a type specification that a table uses (ORA-02311); such a type has no supertype, attribute or parameter references in the graph unless the setting was on when it was created. Without PL/Scope the analysis still works at object level.

**3. Run it.**

```bash
uv run plsql-deps snapshot --schema KFG -o kfg.json            # read the dictionary once
uv run plsql-deps impact KFG_ST_STOP --snapshot kfg.json --apex ./apex
uv run plsql-deps impact KFG_PARSE.PARSE_ONE --snapshot kfg.json   # one subprogram
uv run plsql-deps graph --snapshot kfg.json --apex ./apex --format html -o report.html
uv run plsql-deps graph --snapshot kfg.json --focus KFG_ST_STOP --level subprogram --format mermaid
uv run plsql-deps unused --snapshot kfg.json --apex ./apex
uv run plsql-deps sqli --source ./db --apex ./apex                 # dynamic SQL, from files
uv run plsql-deps sqli --snapshot kfg.json --apex ./apex           # ... from DBA_SOURCE, with reachability
```

Main options: `-o` writes to a file (all commands); `graph` takes `--format` (json, mermaid, dot, html), `--level` (object, subprogram), `--focus` and `--depth`; `impact` takes `--depth` and `--conservative`; `sqli` takes `--source`, `--format` (text, json, sarif), `--min-severity` and `--fail-on`. `uv run plsql-deps <command> --help` lists all of them.

**Language.** Help texts, error messages, the `impact`, `unused` and `sqli` text output and the HTML report are in English or Hungarian: `--lang en|hu` on any command. Without it, Hungarian is used when `LC_ALL`, `LC_MESSAGES` or `LANG` starts with `hu`, English otherwise. JSON, SARIF, Mermaid and DOT output, object names, edge kinds, severities and the finding reasons (which JSON and SARIF carry too) are not translated. argparse's own error messages stay in English.

Every command also runs directly against the database with `--schema` instead of `--snapshot`. A snapshot makes the analysis repeatable, easy to diff over time and usable in CI without database access.

## Limitations

- Dynamic SQL (`EXECUTE IMMEDIATE` with built strings) is invisible to both the dictionary and PL/Scope, so the graph does not see what it references. The same is true for code in other schemas and in applications outside APEX. `unused` therefore lists candidates, not verdicts.
- `sqli` is a static check with a small PL/SQL reader, not a full parser or a data-flow engine. It follows values within one source unit (a package body, a script, an APEX code block); a parameter of a public subprogram is reported as high even if every real caller is safe, and values passed between packages are not followed. Treat findings as review items.
- Overloaded subprograms share one node, because nodes are identified by name. For the same reason a subtype method that has the name of a supertype method but does not override it also gets an `override` edge.
- The database calls `MAP` and `ORDER` methods itself when it compares objects, so `unused` may list them.
- Objects in other schemas are recorded as external dependencies, not followed.
- In the APEX export, references are found by name matching against the schema's objects; a column alias or a variable with the same name as a table would match too.

## Layout

```
src/plsql_deps/
  cli.py         command line: snapshot, graph, impact, unused, sqli
  snapshot.py    reads the data dictionary and PL/Scope into a JSON snapshot
  graph.py       dependency graph model
  analysis.py    impact and unused analysis
  apex.py        parser for .apx and split .sql APEX exports
  textrefs.py    finds object names in embedded SQL and PL/SQL
  plsql_lex.py   small PL/SQL lexer
  sqli.py        dynamic SQL tracing and severity rules
  render.py      Mermaid, DOT, JSON and HTML output
tests/           unit tests and the integration test
examples/        Budapest Transit Delays snapshot, APEX export and generated output; sqli-demo
```

## Development

```bash
uv run pytest                  # 53 unit tests on a small fixture schema, no database needed
uv run pytest -m integration   # against a live Oracle Free container with the demo schema
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

CI (GitHub Actions, `.github/workflows/ci.yml`) runs lint, format check, strict type checks and the unit tests on every push and pull request. The integration test does not run in CI.

The local demo database is the Oracle AI Database 26ai Free container image (release 23.26) with the kesesfigyelo-apex schema installed. kesesfigyelo-apex ships a Docker Compose setup for this (`./run.sh up && ./run.sh install`, database on `localhost:1531/FREEPDB1`); create the read-only account from step 1 there, recompile the KFG schema with PL/Scope (step 2), fill in `.env` and run `uv run pytest -m integration`.

## Licence and author

MIT licence, see [LICENSE](LICENSE). Built by Armand Viktor Bozsik with AI assistance (Claude Code); I designed the analysis and reviewed every change.
