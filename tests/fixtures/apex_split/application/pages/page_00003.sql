prompt --application/pages/page_00003
begin
wwv_flow_imp_page.create_page(
 p_id=>3
,p_name=>'Customers'
);
wwv_flow_imp_page.create_page_plug(
 p_id=>wwv_flow_imp.id(100)
,p_plug_name=>'Customer list'
,p_plug_source=>wwv_flow_string.join(wwv_flow_t_varchar2(
'select id, name',
'  from customers'))
);
wwv_flow_imp_page.create_page_process(
 p_id=>wwv_flow_imp.id(101)
,p_process_name=>'Count'
,p_process_sql_clob=>':P3_N := order_api.open_count;'
);
end;
/
