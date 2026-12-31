-- Undo of 0013_motors_and_batches.sql. Motor switches, run records and batches are lost; applications and their results stay.
set search_path = aky;
drop function bridge(text, text, text, jsonb, jsonb, text), bridge_batch(api_tokens, text, jsonb, text), batch_settle(uuid), motor_status();
alter function bridge_session(text, text, text, jsonb, jsonb, text) rename to bridge;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
create or replace function expire_leases() returns int language plpgsql set search_path = aky as $$
declare l record; n int := 0;
begin
  for l in select x.*, a.id as app from job_leases x
      left join applications a on a.job_id = x.job_id and a.dry_run = x.dry_run and a.submission_intent = 'initial'
      where x.state = 'ACTIVE' and x.expires_at <= now() for update of x skip locked loop
    update job_leases set state = case when l.pack_taken_at is null then 'EXPIRED' else 'UNCERTAIN' end, closed_at = now() where id = l.id;
    if l.pack_taken_at is not null then
      perform bridge_note('CHECK_RECEIPT', l.app, l.job_id, l.dry_run,
        'The local agent stopped after it took the documents. Check whether the application went out. Do not apply again before that.');
    end if;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('job_postings', l.job_id::text, 'LEASE_EXPIRED', jsonb_build_object('uncertain', l.pack_taken_at is not null), 'agent:' || l.operator_id);
    n := n + 1;
  end loop;
  return n;
end $$;
-- A job of an open batch may be in the middle of a submission: a person looks.
update job_leases set state = case when submitting_at is null then 'RELEASED' else 'UNCERTAIN' end, closed_at = now() where batch_id is not null and state = 'ACTIVE';
alter table job_leases drop column batch_id, drop column submitting_at;
drop view application_counters;
drop table batch_items, batches, form_questions, answer_keys, motor_runs, motors, career_checks;
alter table applications drop column channel, drop column channel_reason;
alter table cv_variants drop column files_deleted_at;
delete from schema_migrations where version = '0013_motors_and_batches';
