-- Undo 0018_two_motors.sql. Postings that came from Indeed or Glassdoor keep their inbox rows as 'other'.
set search_path = aky;

drop function bridge(text, text, text, jsonb, jsonb, text);
alter function bridge_batches(text, text, text, jsonb, jsonb, text) rename to bridge;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
drop function bridge_motor_b(api_tokens, text, text, jsonb, jsonb, text);
drop function intake_one(api_tokens, jsonb, boolean);
drop function flow_state(bigint, boolean);
drop function request_run();

drop function panel_overview();
alter function panel_overview_core() rename to panel_overview;
drop function panel_engines();
drop policy dashboard_read on intake_inbox;
revoke select (id, job_id, channel, received_at, processed_at, error_code) on intake_inbox from aky_dashboard;

update intake_inbox set channel = 'other' where channel in ('indeed','glassdoor');
alter table intake_inbox drop constraint intake_inbox_channel_check;
alter table intake_inbox add constraint intake_inbox_channel_check check (channel in ('linkedin','kariyer.net','company_site','other'));
alter table intake_inbox drop column details;
alter table automation_state drop column run_requested_at;
alter table career_checks drop column research;
delete from schema_migrations where version = '0018_two_motors';
