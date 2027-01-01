set search_path = aky;
drop function public.aky_assistant(text, text, jsonb);
drop function assisted_result(bigint, jsonb);
drop function assisted_jobs();
drop function owner_operate(text, jsonb);
alter function owner_operate_before_assisted(text, jsonb) rename to owner_operate;
update approved_scope set revoked_at = now() where note = 'assisted-followup' and revoked_at is null;
drop table assisted_drafts, assisted_results, assisted_profile;
drop function followup_approved();
drop function request_run(text);
delete from operating_settings where key = 'assisted';
alter table operating_settings drop constraint operating_settings_key_check;
alter table operating_settings add constraint operating_settings_key_check
  check (key in ('mode','daily_limit','search_areas','gmail_notices','cv_cleanup_delete'));
-- public.aky_owner keeps naming the two removed actions; owner_operate answers them with UNKNOWN_ACTION.
delete from schema_migrations where version = '0025_assisted_applications';
notify pgrst, 'reload schema';
