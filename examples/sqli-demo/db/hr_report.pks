create or replace package hr_report authid definer as
  -- Public API: everything declared here can be called by any user with EXECUTE.
  procedure search_by_name(p_name in varchar2);
  procedure sort_report(p_column in varchar2);
  procedure purge_table(p_table in varchar2);
  procedure hired_since(p_date in date);
  procedure by_department(p_dept_id in number);
  procedure rebuild_indexes;
  function count_rows(p_table in varchar2) return number;
  procedure run_saved_query(p_query_id in number);
  procedure archive(p_where in varchar2);
end hr_report;
/
