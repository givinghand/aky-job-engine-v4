set search_path = aky;
drop trigger mirror_application on applications;
drop function bridge(text, text, text, jsonb, jsonb, text);
alter function bridge_before_channels(text, text, text, jsonb, jsonb, text) rename to bridge;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
drop function panel_overview();
alter function panel_overview_before_operations() rename to panel_overview;
drop function panel_operations(), bridge_channels(api_tokens, text, text, jsonb, jsonb, text), submission_files(bigint), resolve_submission(bigint, text),
  expire_submissions(), ask_receipt(bigint), submission_blockers(bigint, text, text, boolean, bigint), name_key_of(text), platform_report(text, text, text),
  platform_waiting(text, boolean), platform_open(text), platform_level(text), mirror_application(), refresh_platform_tasks();
drop table submissions, platform_health;
drop function target_key(text, bigint), platform_of(text);
alter table cv_files drop column damaged_at;
alter table cv_variants drop column restore_wanted_at;
alter table manual_actions drop column task_text, drop column task_closed_at;
delete from schema_migrations where filename = '0019_operational_hardening.sql';
