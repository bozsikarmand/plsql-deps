from __future__ import annotations

import json
from pathlib import Path

import pytest

import plsql_deps
from plsql_deps import sqli
from plsql_deps.cli import main
from plsql_deps.plsql_lex import read_unit, tokenize
from plsql_deps.snapshot import Snapshot

DEMO = Path(__file__).parent.parent / "examples" / "sqli-demo"


def findings(code: str, apex: bool = False, specs: dict[str, set[str]] | None = None) -> list[sqli.Finding]:
    return sqli.check(sqli.Source("T", code, apex=apex), specs)


def by_sub(fs: list[sqli.Finding]) -> dict[str, str]:
    return {f.subprogram: f.severity for f in fs}


# --- tokenizer and scopes ---------------------------------------------------------


def test_tokenizer_strings_q_quotes_and_comments() -> None:
    toks = tokenize("x := q'[it's]' || 'a''b' -- execute immediate\n/* x */ y;")
    strs = [t.val for t in toks if t.kind == "str"]
    assert strs == ["it's", "a'b"]
    assert not any(t.val == "EXECUTE" for t in toks)
    assert toks[-2].val == "Y" and toks[-2].line == 2


def test_scopes_nested_subprograms_and_declarations() -> None:
    code = """
    create or replace package body p as
      g_name varchar2(30);
      procedure outer_proc(p_a in varchar2, p_n in number) is
        l_x varchar2(100);
        procedure inner_proc(p_b varchar2) is begin null; end inner_proc;
      begin
        if p_n > 0 then l_x := p_a; end if;
        case when 1 = 1 then null; end case;
      end outer_proc;
    end p;"""
    unit = read_unit("P", tokenize(code))
    names = {s.name for s in unit.scopes}
    assert {"P", "P.OUTER_PROC", "P.OUTER_PROC.INNER_PROC"} <= names
    outer = next(s for s in unit.scopes if s.name == "P.OUTER_PROC")
    assert outer.params["P_N"].type == "NUMBER" and outer.params["P_A"].position == 0
    assert "L_X" in outer.decls and "L_X" in outer.assigns
    assert outer.end < len(unit.toks) - 3  # closed before the package END


def test_conditional_compilation_end_does_not_break_scopes() -> None:
    # $END (and $IF/$THEN/...) are preprocessor directives, not block terminators.
    # A bare "END" lexed out of "$END" used to pop a frame, orphaning every
    # subprogram declared after it (and misclassifying private helpers as public).
    code = """
    create or replace package body p as
      function f1(p_c in varchar2) return number is
      begin
        return $IF dbms_db_version.ver_le_11 $THEN 1 $ELSE 2 $END;
      end f1;
      $if $$feature_on $then
      procedure cond_proc is begin null; end cond_proc;
      $end
      function f2(p_q in varchar2) return number is
      begin
        return 0;
      end f2;
    end p;"""
    unit = read_unit("P", tokenize(code))
    names = {s.name for s in unit.scopes}
    # f2 is declared after a $END; it must still be a package member, not orphaned.
    assert "P.F2" in names
    f2 = next(s for s in unit.scopes if s.name == "P.F2")
    assert f2.parent is not None and f2.parent.kind == "package"
    assert all(s.parent is not None for s in unit.scopes if s.kind == "subprogram")


# --- classification -----------------------------------------------------------------


def test_public_parameter_is_high_and_bind_is_safe() -> None:
    fs = findings("""
    create or replace procedure q(p_name varchar2) is
      c sys_refcursor;
    begin
      execute immediate 'delete from t where n = ''' || p_name || '''';
      execute immediate 'delete from t where n = :n' using p_name;
      open c for 'select * from t where n = :n' using p_name;
    end;""")
    assert [(f.subprogram, f.severity, f.sink) for f in fs] == [("Q", "high", "EXECUTE IMMEDIATE")]


@pytest.mark.parametrize(
    "expr, expected",
    [
        ("dbms_assert.enquote_literal(p_v)", None),
        ("sys.dbms_assert.simple_sql_name(p_v)", None),
        ("apex_escape.enquote_name(p_v)", None),
        ("dbms_assert.noop(p_v)", "high"),
        ("to_char(p_n)", None),
        ("p_d", "low"),
        ("to_char(p_d, 'YYYY-MM-DD')", None),
        ("upper(trim(p_v))", "high"),
        ("case when p_n = 1 then 'a' else p_v end", "high"),
        ("length(p_v)", None),
        ("other_pkg.c_table", "low"),
    ],
)
def test_operand_classification(expr: str, expected: str | None) -> None:
    fs = findings(f"""
    create or replace procedure q(p_v varchar2, p_n number, p_d date) is
    begin
      execute immediate 'select 1 from t where x = ' || {expr};
    end;""")
    assert (fs[0].severity if fs else None) == expected


def test_manual_enquote_literal_idiom_is_a_sanitiser() -> None:
    # '...''' || replace(x, '''', '''''') || '''' is the manual equivalent of
    # DBMS_ASSERT.ENQUOTE_LITERAL: the value is wrapped in single quotes with its
    # inner single quotes doubled, so it cannot break out of the literal.
    safe = findings("""
    create or replace procedure q(p_v varchar2) is
      c sys_refcursor;
    begin
      open c for 'select * from t where x = ''' || replace(p_v, '''', '''''') || '''';
    end;""")
    assert safe == []
    # wrapping without doubling the quotes is NOT safe
    unsafe = findings("""
    create or replace procedure q(p_v varchar2) is
      c sys_refcursor;
    begin
      open c for 'select * from t where x = ''' || p_v || '''';
    end;""")
    assert [f.severity for f in unsafe] == ["high"]


def test_variable_traced_through_assignments() -> None:
    fs = findings("""
    create or replace procedure q(p_v varchar2) is
      l_a varchar2(100) := 'select ';
      l_b varchar2(100);
    begin
      l_b := l_a || ' * from t where c = ''';
      l_b := l_b || p_v || '''';
      execute immediate l_b;
    end;""")
    assert fs[0].severity == "high" and "p_v" in fs[0].reasons[0]


def test_constants_only_is_not_reported() -> None:
    assert not findings("""
    create or replace procedure q is
      c_tab constant varchar2(30) := 'T1';
      l_sql varchar2(100);
    begin
      l_sql := 'truncate table ' || c_tab;
      execute immediate l_sql;
      execute immediate 'select ' || 42 || ' from dual';
    end;""")


def test_numeric_loop_index_and_arithmetic_are_safe() -> None:
    assert not findings("""
    create or replace procedure q(p_n number) is
    begin
      for i in 1 .. 10 loop
        execute immediate 'select ' || i || ' from dual';
        execute immediate 'select ' || (p_n * 2 + i) || ' from dual';
      end loop;
    end;""")


def test_second_order_and_dictionary_values() -> None:
    fs = findings("""
    create or replace procedure q is
      l_q varchar2(4000);
    begin
      select txt into l_q from saved_queries where id = 1;
      execute immediate l_q;
      for t in (select table_name from user_tables) loop
        execute immediate 'drop table ' || t.table_name;
      end loop;
      for r in (select name from my_tables) loop
        execute immediate 'drop table ' || r.name;
      end loop;
    end;""")
    reasons = {f.reasons[0].split(":")[0]: f.severity for f in fs}
    assert reasons == {"database": "medium", "dictionary": "low"}
    assert len(fs) == 3


def test_private_helper_with_constant_callers_is_low() -> None:
    fs = findings("""
    create or replace package body p as
      procedure run_all is
        procedure ddl(p_sql varchar2) is begin execute immediate p_sql; end ddl;
      begin
        ddl('alter index a rebuild');
        ddl(p_sql => 'alter index b rebuild');
      end run_all;
    end p;""")
    assert by_sub(fs) == {"P.RUN_ALL.DDL": "low"}
    assert "all 2 call sites pass constants" in fs[0].reasons[0]


def test_private_helper_follows_public_caller_input() -> None:
    code = """
    create or replace package body p as
      procedure exec_it(p_stmt varchar2) is begin execute immediate p_stmt; end exec_it;
      procedure api(p_where varchar2) is
      begin
        exec_it('delete from t where ' || p_where);
      end api;
    end p;"""
    specs = {"P": {"API"}}
    fs = findings(code, specs=specs)
    assert by_sub(fs) == {"P.EXEC_IT": "high"}
    assert "<- parameter p_where of p.api (public: any caller)" in fs[0].reasons[0]
    # without a spec every package subprogram counts as public
    assert by_sub(findings(code)) == {"P.EXEC_IT": "high"}


def test_local_builder_returning_no_taint_does_not_propagate_arguments() -> None:
    # build_q returns a constant template (the parameter appears only as bind text),
    # so a call cannot be tainted by its argument even though the argument is public.
    code = """
    create or replace package body p as
      function build_q(p_owner varchar2) return varchar2 is
        l varchar2(4000);
      begin
        l := 'select * from t where owner = :o';
        return l;
      end build_q;
      procedure run_it(p_owner varchar2) is
        c sys_refcursor;
      begin
        open c for build_q(p_owner) using p_owner;
      end run_it;
      -- contrast: a builder that concatenates its argument stays high
      function bad_q(p_owner varchar2) return varchar2 is
      begin
        return 'select * from t where owner = ''' || p_owner || '''';
      end bad_q;
      procedure run_bad(p_owner varchar2) is
        c sys_refcursor;
      begin
        open c for bad_q(p_owner);
      end run_bad;
    end p;"""
    subs = by_sub(findings(code))
    assert "P.RUN_IT" not in subs  # constant-template builder: not tainted by its arg
    assert subs.get("P.RUN_BAD") == "high"  # concatenating builder still flagged


def test_sink_calls_dbms_sql_and_apex_exec() -> None:
    fs = findings("""
    create or replace procedure q(p_sql varchar2) is
      c integer := dbms_sql.open_cursor;
      ctx apex_exec.t_context;
    begin
      dbms_sql.parse(c, p_sql, dbms_sql.native);
      ctx := apex_exec.open_query_context(p_location => apex_exec.c_location_local_db, p_sql_query => p_sql);
      dbms_sql.parse(c, 'select 1 from dual', dbms_sql.native);
    end;""")
    assert sorted(f.sink for f in fs) == ["APEX_EXEC.OPEN_QUERY_CONTEXT", "DBMS_SQL.PARSE"]


def test_dbms_xmlgen_ref_cursor_overload_is_not_a_string_sink() -> None:
    # DBMS_XMLGEN.NEWCONTEXT/GETXML have a sys_refcursor overload: the argument is
    # an already-compiled cursor, not a SQL string, so it is not an injection sink.
    code = """
    create or replace package body p as
      function from_query(p_query in varchar2) return clob is
        l_ctx number;
      begin
        l_ctx := dbms_xmlgen.newcontext(p_query);
        return dbms_xmlgen.getxml(l_ctx);
      end from_query;
      function from_cursor(p_cur in sys_refcursor) return clob is
        l_ctx number;
      begin
        l_ctx := dbms_xmlgen.newcontext(p_cur);
        return dbms_xmlgen.getxml(l_ctx);
      end from_cursor;
    end p;"""
    subs = by_sub(findings(code))
    assert subs.get("P.FROM_QUERY") == "high"  # the varchar2 query overload is a sink
    assert "P.FROM_CURSOR" not in subs  # the ref-cursor overload is not


def test_strings_and_comments_do_not_create_findings() -> None:
    assert not findings("""
    create or replace procedure q(p_v varchar2) is
    begin
      -- execute immediate 'x' || p_v;
      dbms_output.put_line('execute immediate ''x'' || p_v');
    end;""")


# --- APEX --------------------------------------------------------------------------------


def test_apex_items_binds_and_substitutions() -> None:
    fs = findings(
        """
        declare
          l_sql varchar2(200);
        begin
          l_sql := 'update t set f = 1 where j = ''' || v('P1_JOB') || '''';
          execute immediate l_sql;
          execute immediate 'update t set g = 1 where e = ''' || :P1_EMP || '''';
          execute immediate 'update t set h = 1 where e = :e' using :P1_EMP;
          l_sql := 'select ''&P1_NAME.'' from dual where &APP_ID. = 1';
        end;""",
        apex=True,
    )
    assert sorted(f.sink for f in fs) == [
        "EXECUTE IMMEDIATE",
        "EXECUTE IMMEDIATE",
        "substitution string in code",
    ]
    assert all(f.severity == "high" for f in fs)


def test_apex_substitution_ignores_javascript_and() -> None:
    assert not findings("x := 'if (a&&navigator.clipboard) {}';", apex=True)


def test_apex_function_body_returning_sql() -> None:
    fs = findings("return 'select * from emp where d = ''' || :P2_DEPT || '''';", apex=True)
    assert fs[0].sink == "function body returning SQL" and fs[0].severity == "high"


# --- the demo, CLI and outputs ----------------------------------------------------------------


def test_demo_report_matches_the_comments() -> None:
    sources, specs = sqli.collect([], [DEMO / "db"], [])
    got = by_sub(sqli.run(sources, specs))
    assert got == {
        "HR_REPORT.SEARCH_BY_NAME": "high",
        "HR_REPORT.PURGE_TABLE": "high",
        "HR_REPORT.EXEC_PRIVATE": "high",
        "HR_REPORT.COUNT_ROWS": "medium",
        "HR_REPORT.RUN_SAVED_QUERY": "medium",
        "HR_REPORT.HIRED_SINCE": "low",
        "HR_REPORT.REBUILD_INDEXES.RUN_DDL": "low",
    }
    assert specs["HR_REPORT"] >= {"SEARCH_BY_NAME", "ARCHIVE"}


def test_cli_text_sarif_and_fail_on(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["sqli", "--source", str(DEMO / "db"), "--apex", str(DEMO / "apex"), "--min-severity", "high"])
    out = capsys.readouterr().out
    assert out.startswith("6 dynamic SQL finding(s): 6 high")

    sarif = tmp_path / "r.sarif"
    main(["sqli", "--source", str(DEMO / "db"), "--format", "sarif", "-o", str(sarif)])
    doc = json.loads(sarif.read_text())
    assert doc["version"] == "2.1.0"
    assert doc["runs"][0]["tool"]["driver"]["version"] == plsql_deps.__version__
    results = doc["runs"][0]["results"]
    assert {r["level"] for r in results} == {"error", "warning", "note"}
    assert all(r["locations"][0]["physicalLocation"]["region"]["startLine"] > 0 for r in results)

    with pytest.raises(SystemExit) as e:
        main(["sqli", "--source", str(DEMO / "db"), "--fail-on", "high", "-o", str(tmp_path / "x.txt")])
    assert e.value.code == 1


def test_snapshot_sources_round_trip_and_old_snapshots_load() -> None:
    snap = Snapshot.from_dict(
        {"schema": "S", "sources": [{"name": "P", "type": "PACKAGE BODY", "text": "package body p as end;"}]}
    )
    assert Snapshot.from_dict(json.loads(snap.to_json())).sources == snap.sources
    assert Snapshot.from_dict({"schema": "S"}).sources == []
    sources, _ = sqli.collect([("P", "PACKAGE BODY", "package body p as end;")], [], [])
    assert sources[0].file == "P.package_body"


def test_local_collection_constructor_of_constants_is_safe() -> None:
    assert not findings("""
    declare
      type t_names is table of varchar2(30);
      l_names t_names := t_names('A', 'B');
    begin
      for i in 1 .. l_names.count loop
        execute immediate 'drop synonym ' || l_names(i);
      end loop;
    end;""")
