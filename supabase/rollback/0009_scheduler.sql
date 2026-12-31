-- Run `select aky.scheduler_off();` first. Slot history is lost.
begin;
set search_path = aky;
drop function scheduler_on(text), scheduler_off(), scheduler_tick(timestamptz), slot_finish(text, timestamptz, text, text),
  slot_start(text, timestamptz, text, text), latest_slot(text, timestamptz);
drop table schedule_slots, schedule_config;
alter table automation_state drop column scheduler_enabled, drop column scheduler_repository, drop column scheduler_seen_at;
delete from schema_migrations where version = '0009_scheduler';
commit;
