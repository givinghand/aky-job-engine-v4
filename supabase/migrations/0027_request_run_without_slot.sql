-- Fix of 0025: request_run(text) wrote a time that is not in the timetable into schedule_slots, so the run that took it
-- stopped at once (slot_start: NOT_A_SLOT) and the waiting row held back the other dispatches. A requested run now
-- starts without a slot. Removes only the rows that the fault wrote, then asks for the two runs that were lost.
-- Nothing is approved and no setting changes. Undo: supabase/rollback/0027_request_run_without_slot.sql
set search_path = aky;

create or replace function request_run(p_workflow text) returns void language plpgsql set search_path = aky as $$
declare st automation_state; secret text; req bigint;
begin
  if p_workflow not in ('process', 'outreach') then raise exception 'UNKNOWN_WORKFLOW'; end if;
  select * into st from automation_state;
  -- where GitHub cannot be asked, the next timed run does the same work
  if not st.scheduler_enabled or st.scheduler_repository is null or st.global_state <> 'RUNNING' or to_regnamespace('net') is null then
    return;
  end if;
  begin
    execute 'select decrypted_secret from vault.decrypted_secrets where name = ''aky_github_dispatch''' into secret;
    if secret is null then return; end if;
    -- 'false' does not force a simulation: the central settings and the owner's approvals decide, as for a timed run
    execute 'select net.http_post(url := $1, body := $2, headers := $3, timeout_milliseconds := 10000)' into req using
      'https://api.github.com/repos/' || st.scheduler_repository || '/actions/workflows/' || p_workflow || '.yml/dispatches',
      jsonb_build_object('ref', 'main', 'inputs', jsonb_build_object('dry_run', 'false')),
      jsonb_build_object('Authorization', 'Bearer ' || secret, 'Accept', 'application/vnd.github+json', 'Content-Type', 'application/json',
        'X-GitHub-Api-Version', '2022-11-28', 'User-Agent', 'scheduler');
  exception when others then
    return; -- a request for an earlier run never undoes the step that asked for it
  end;
end $$;

delete from schedule_slots where workflow in ('process', 'outreach') and state <> 'DONE'
  and slot is distinct from latest_slot(workflow, slot)
  and slot >= date_trunc('minute', coalesce((select applied_at from schema_migrations where version = '0025_assisted_applications'), now()));

select request_run('process'), request_run('outreach');
