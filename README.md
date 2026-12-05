# plsql-deps

Dependency and impact analysis for Oracle PL/SQL schemas and the Oracle APEX applications built on them.

It answers three questions before a change goes out:

- **What breaks if I change this?** `impact` lists every package subprogram, view, APEX page component and scheduler job that uses a table, a package or a single procedure, directly or through a chain of calls.
- **What does this schema look like?** `graph` draws the dependencies as Mermaid, Graphviz DOT, JSON or a self-contained HTML report.
- **What is no longer used?** `unused` lists objects and subprograms nothing references, as candidates for review.

The database already knows object-level dependencies. `plsql-deps` adds the two things it does not track: **which subprogram** calls or reads what (from PL/Scope), and **what the APEX application and the scheduler jobs reference** in their embedded SQL and PL/SQL.

## Example: the Késésfigyelő schema

The examples in [`examples/`](examples/) come from the schema of [kesesfigyelo-apex](https://gitlab.com/bozsikarmand/kesesfigyelo-apex), a public transit delay monitor built entirely in Oracle Database and APEX (14 packages, 28 tables, 9 views, 9 scheduler jobs, an APEX application of 12 pages including the global and login pages, with an AI agent).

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

## How it works

| Source | What it gives | Edge kind |
|---|---|---|
| `DBA_DEPENDENCIES` | object-level dependencies (package bodies are folded into their package) | `depends` |
| PL/Scope `DBA_IDENTIFIERS` | which subprogram calls which subprogram | `calls` |
| PL/Scope `DBA_IDENTIFIERS` + `DBA_STATEMENTS` | which subprogram reads or writes which table, view or sequence | `uses` |
| `DBA_SCHEDULER_JOBS` | which package or procedure a job runs | `job` |
| APEX export | which page, region, process or AI agent tool references which object | `apex` |

The PL/Scope walk follows each identifier's context up to the subprogram that contains it. With `STATEMENTS:ALL` the context of a table reference is the SQL statement, so the statements are read as well.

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
exec dbms_utility.compile_schema(schema => user, compile_all => true, reuse_settings => false)
```

Without PL/Scope the analysis still works at object level.

**3. Run it.**

```bash
uv run plsql-deps snapshot --schema KFG -o kfg.json            # read the dictionary once
uv run plsql-deps impact KFG_ST_STOP --snapshot kfg.json --apex ./apex
uv run plsql-deps impact KFG_PARSE.PARSE_ONE --snapshot kfg.json   # one subprogram
uv run plsql-deps graph --snapshot kfg.json --apex ./apex --format html -o report.html
uv run plsql-deps graph --snapshot kfg.json --focus KFG_ST_STOP --level subprogram --format mermaid
uv run plsql-deps unused --snapshot kfg.json --apex ./apex
```

Every command also runs directly against the database with `--schema` instead of `--snapshot`. A snapshot makes the analysis repeatable, easy to diff over time and usable in CI without database access.

## Limitations

- Dynamic SQL (`EXECUTE IMMEDIATE` with built strings) is invisible to both the dictionary and PL/Scope. The same is true for code in other schemas and in applications outside APEX. `unused` therefore lists candidates, not verdicts.
- Objects in other schemas are recorded as external dependencies, not followed.
- In the APEX export, references are found by name matching against the schema's objects; a column alias or a variable with the same name as a table would match too.

## Development

```bash
uv run pytest                  # unit tests on a small fixture schema, no database needed
uv run pytest -m integration   # against a live Oracle Free container with the demo schema
uv run ruff check . && uv run mypy
```

The local demo database is the Oracle AI Database 26ai Free container image (release 23.26) with the kesesfigyelo-apex schema installed. kesesfigyelo-apex ships a Docker Compose setup for this (`./run.sh up && ./run.sh install`, database on `localhost:1531/FREEPDB1`); create the read-only account from step 1 there, recompile the KFG schema with PL/Scope (step 2), fill in `.env` and run `uv run pytest -m integration`.

## About

Built with AI assistance (Claude Code); I designed the analysis and reviewed every change. MIT licensed.
