create or replace package body hr_report as

  -- 1. HIGH: caller input concatenated into the WHERE clause
  procedure search_by_name(p_name in varchar2) is
    l_sql varchar2(4000);
    l_cnt number;
  begin
    l_sql := 'select count(*) from employees where last_name = ''' || p_name || '''';
    execute immediate l_sql into l_cnt;
  end search_by_name;

  -- 2. Safe: the column name is checked with DBMS_ASSERT, the value is a bind variable
  procedure sort_report(p_column in varchar2) is
    c sys_refcursor;
  begin
    open c for 'select * from employees where status = :s order by '
               || sys.dbms_assert.simple_sql_name(p_column) using 'ACTIVE';
    close c;
  end sort_report;

  -- 3. HIGH: DBMS_ASSERT.NOOP does not check anything
  procedure purge_table(p_table in varchar2) is
  begin
    execute immediate 'truncate table ' || dbms_assert.noop(p_table);
  end purge_table;

  -- 4. LOW: a DATE is converted with the session NLS_DATE_FORMAT (lateral SQL injection)
  procedure hired_since(p_date in date) is
    l_cnt number;
  begin
    execute immediate 'select count(*) from employees where hire_date > ''' || p_date || '''' into l_cnt;
  end hired_since;

  -- 5. Safe: numbers cannot carry SQL
  procedure by_department(p_dept_id in number) is
    l_cnt number;
  begin
    execute immediate 'select count(*) from employees where department_id = ' || p_dept_id into l_cnt;
  end by_department;

  -- 6. LOW: a nested helper takes SQL text, but every call passes a constant
  procedure rebuild_indexes is
    procedure run_ddl(p_ddl in varchar2) is
    begin
      execute immediate p_ddl;
    end run_ddl;
  begin
    run_ddl('alter index emp_name_ix rebuild online');
    run_ddl('alter index emp_dept_ix rebuild online');
  end rebuild_indexes;

  -- 7. MEDIUM: table names read from a table (second-order injection)
  function count_rows(p_table in varchar2) return number is
    l_total number := 0;
    l_n     number;
  begin
    for t in (select table_name from report_tables where enabled = 'Y') loop
      execute immediate 'select count(*) from ' || t.table_name into l_n;
      l_total := l_total + l_n;
    end loop;
    return l_total;
  end count_rows;

  -- 8. MEDIUM: a stored query runs as is (second-order injection)
  procedure run_saved_query(p_query_id in number) is
    l_query saved_queries.query_text%type;
    l_cur   integer := dbms_sql.open_cursor;
  begin
    select query_text into l_query from saved_queries where id = p_query_id;
    dbms_sql.parse(l_cur, l_query, dbms_sql.native);
    dbms_sql.close_cursor(l_cur);
  end run_saved_query;

  -- 9. HIGH (via call site): a private helper (not in the spec), called with public caller input
  procedure exec_private(p_stmt in varchar2) is
  begin
    execute immediate p_stmt;
  end exec_private;

  procedure archive(p_where in varchar2) is
  begin
    exec_private('delete from employees_archive where ' || p_where);
    -- execute immediate 'drop table ' || p_where;   (comments are ignored)
    dbms_output.put_line('execute immediate ''x'' || p_where');  -- so are strings
  end archive;

end hr_report;
/
