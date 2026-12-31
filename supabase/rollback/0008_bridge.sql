-- Undeploy the Edge Function first. Tokens, leases and waiting intake rows are lost; jobs and applications stay.
begin;
set search_path = aky;
drop function bridge(text, text, text, jsonb, jsonb, text), issue_token(text, text[], int), revoke_tokens(text), expire_leases(),
  bridge_note(text, bigint, bigint, boolean, text), bridge_fail(int, text), bridge_jobs(boolean);
drop table intake_inbox, job_leases, api_idempotency, api_tokens;
drop sequence fencing_seq;
alter table automation_state drop column bridge_mode;
revoke usage on schema aky from aky_bridge;
drop role aky_bridge;
delete from schema_migrations where version = '0008_bridge';
commit;
