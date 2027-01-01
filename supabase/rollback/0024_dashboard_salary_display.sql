-- Rollback for 0024_dashboard_salary_display.sql
set search_path = aky;

drop function if exists panel_job(bigint);
alter function panel_job_before_salary(bigint) rename to panel_job;
drop function if exists panel_salary_expectation(text, text);
grant execute on function panel_job(bigint) to aky_dashboard;
delete from schema_migrations where version = '0024_dashboard_salary_display';
notify pgrst, 'reload schema';
