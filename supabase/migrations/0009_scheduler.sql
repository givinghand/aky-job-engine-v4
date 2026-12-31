-- One row per workflow and UTC slot, whoever starts it: Supabase Cron, GitHub's own schedule, or a retry.
-- This migration switches nothing on. docs/SCHEDULER.md shows the one statement that does.
-- Undo: supabase/rollback/0009_scheduler.sql
set search_path = aky;

create table schedule_config (
  workflow text primary key,
  minute int not null check (minute between 0 and 59),
  hours int[] not null,             -- UTC
  days int[] not null,              -- 0 is Sunday
  stage int not null default 2 check (stage in (1, 2)),  -- 1: canary, reads only; 2: waits for two finished canary slots
  enabled boolean not null default true
);
insert into schedule_config (workflow, minute, hours, days, stage) values
  ('discover', 17, '{3,8,13,18}', '{1,2,3,4,5,6}', 1),
  ('watchdog', 53, '{5,17}', '{0,1,2,3,4,5,6}', 1),
  ('process', 23, '{4,9,14,19}', '{0,1,2,3,4,5,6}', 2),
  ('inbox', 41, '{6,11,16}', '{0,1,2,3,4,5,6}', 2),
  ('outreach', 37, '{7,12}', '{1,2,3,4,5}', 2),
  ('backup', 31, '{0}', '{0}', 2);

create table schedule_slots (
  workflow text not null references schedule_config(workflow),
  slot timestamptz not null,
  state text not null default 'PENDING' check (state in ('PENDING','DISPATCHED','RUNNING','DONE','RETRY','FAILED')),
  origin text not null check (origin in ('SUPABASE','GITHUB')),
  attempts int not null default 0,
  run_after timestamptz not null default now(),
  lease_until timestamptz,
  request_id bigint,
  github_run_id text,
  last_error text,
  dispatched_at timestamptz,
  started_at timestamptz,
  finished_at timestamptz,
  primary key (workflow, slot)
);
create index slot_open on schedule_slots (state, run_after) where state not in ('DONE','FAILED');

alter table automation_state
  add column scheduler_enabled boolean not null default false,
  add column scheduler_repository text check (scheduler_repository ~ '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'),
  add column scheduler_seen_at timestamptz;

-- The newest slot at or before a moment. Both schedulers ask this, so they always name the same slot.
create function latest_slot(p_workflow text, p_at timestamptz default now()) returns timestamptz
language sql stable set search_path = aky as $$
  select max(s) from schedule_config c, generate_series(0, 7) d, unnest(c.hours) h,
    lateral (select ((date_trunc('day', p_at at time zone 'UTC') - make_interval(days => d)) + make_interval(hours => h, mins => c.minute)) at time zone 'UTC' as s) x
  where c.workflow = p_workflow and s <= p_at and extract(dow from s at time zone 'UTC')::int = any(c.days)
$$;

-- The run itself takes the slot. False: another run has it or finished it, so this one ends without work.
create function slot_start(p_workflow text, p_slot timestamptz, p_run text, p_origin text) returns boolean
language plpgsql set search_path = aky as $$
declare n int;
begin
  if p_slot is null or p_slot is distinct from latest_slot(p_workflow, p_slot) then raise exception 'NOT_A_SLOT'; end if;
  insert into schedule_slots as x (workflow, slot, state, origin, attempts, github_run_id, started_at, lease_until)
    values (p_workflow, p_slot, 'RUNNING', p_origin, 1, p_run, now(), now() + interval '45 minutes')
  on conflict (workflow, slot) do update set state = 'RUNNING', github_run_id = p_run, started_at = now(), lease_until = now() + interval '45 minutes'
    where x.state in ('PENDING','DISPATCHED','RETRY','FAILED') or (x.state = 'RUNNING' and x.lease_until < now());
  get diagnostics n = row_count;
  return n = 1;
end $$;

create function slot_finish(p_workflow text, p_slot timestamptz, p_run text, p_error text) returns void
language sql set search_path = aky as $$
  update schedule_slots set lease_until = null, finished_at = now(), last_error = p_error,
    state = case when p_error is null then 'DONE' when attempts >= 3 then 'FAILED' else 'RETRY' end,
    run_after = now() + make_interval(mins => 5 * (2 ^ attempts)::int)
  where workflow = p_workflow and slot = p_slot and github_run_id = p_run and state = 'RUNNING'
$$;

-- Called by pg_cron every five minutes. `net` and `vault` exist only on Supabase, hence the dynamic statements.
create function scheduler_tick(p_at timestamptz default now()) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare st automation_state; c record; s record; r record; secret text; req bigint; made int := 0; sent int := 0; canary int;
begin
  if not pg_try_advisory_xact_lock(824509) then return '{"skipped": "ANOTHER_TICK"}'; end if;
  update automation_state set scheduler_seen_at = now() returning * into st;
  if not st.scheduler_enabled then return '{"skipped": "DISABLED"}'; end if;

  -- What GitHub answered. An accepted request is not a finished run: only slot_finish writes DONE.
  for s in select * from schedule_slots where state = 'DISPATCHED' for update loop
    execute 'select status_code, content, timed_out, error_msg from net._http_response where id = $1' into r using s.request_id;
    if r.status_code = 200 and s.github_run_id is null then
      update schedule_slots set github_run_id = substring(r.content from '"workflow_run_id"\s*:\s*(\d+)') where workflow = s.workflow and slot = s.slot;
    elsif r.status_code in (401, 403, 404, 422) then  -- a retry cannot repair the token or the workflow name
      update schedule_slots set state = 'FAILED', last_error = 'GITHUB_' || r.status_code, finished_at = now() where workflow = s.workflow and slot = s.slot;
      continue;
    end if;
    -- Refused, lost, or accepted without a run that ever took the slot. Taking the slot is atomic, so a late twin run ends without work.
    if r.status_code >= 400 or r.timed_out or r.error_msg is not null or s.dispatched_at < p_at - interval '40 minutes' then
      update schedule_slots set state = case when attempts >= 3 then 'FAILED' else 'RETRY' end, run_after = p_at + make_interval(mins => 5 * (2 ^ attempts)::int),
        last_error = case when r.status_code >= 400 then 'GITHUB_' || r.status_code when r.timed_out or r.error_msg is not null then 'NO_ANSWER' else 'ACCEPTED_BUT_NO_RUN' end
        where workflow = s.workflow and slot = s.slot;
    end if;
  end loop;
  update schedule_slots set state = case when attempts >= 3 then 'FAILED' else 'RETRY' end, last_error = 'RUN_LOST', lease_until = null,
    run_after = p_at where state = 'RUNNING' and lease_until < p_at;

  if st.global_state <> 'RUNNING' then return '{"skipped": "STOPPED"}'; end if;
  select count(*) into canary from schedule_slots x join schedule_config y using (workflow) where y.stage = 1 and x.origin = 'SUPABASE' and x.state = 'DONE';
  for c in select * from schedule_config where enabled and (stage = 1 or canary >= 2) loop
    -- A slot older than two hours is not caught up: the next one does the same work.
    insert into schedule_slots (workflow, slot, origin, run_after) select c.workflow, t, 'SUPABASE', p_at from latest_slot(c.workflow, p_at) t
      where t > p_at - interval '2 hours' on conflict do nothing;
    if found then made := made + 1; end if;
  end loop;
  update schedule_slots set state = 'FAILED', last_error = coalesce(last_error, 'TOO_LATE'), finished_at = now()
    where state in ('PENDING','RETRY') and slot < p_at - interval '4 hours';

  if exists (select 1 from schedule_slots where state in ('PENDING','RETRY') and run_after <= p_at) then
    execute 'select decrypted_secret from vault.decrypted_secrets where name = ''aky_github_dispatch''' into secret;
  end if;
  -- One at a time: GitHub keeps a single waiting run per concurrency group and cancels the older one.
  for s in select * from schedule_slots where state in ('PENDING','RETRY') and run_after <= p_at
      and not exists (select 1 from schedule_slots where state = 'DISPATCHED') order by slot, workflow limit 1 for update skip locked loop
    if secret is null or st.scheduler_repository is null then
      update schedule_slots set last_error = 'TOKEN_MISSING' where workflow = s.workflow and slot = s.slot;
      continue;
    end if;
    execute 'select net.http_post(url := $1, body := $2, headers := $3, timeout_milliseconds := 10000)' into req using
      'https://api.github.com/repos/' || st.scheduler_repository || '/actions/workflows/' || s.workflow || '.yml/dispatches',
      -- dry_run is fixed here: this scheduler cannot start a live run.
      jsonb_build_object('ref', 'main', 'return_run_details', true, 'inputs',
        jsonb_build_object('dry_run', 'true', 'slot', to_char(s.slot at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI"Z"'))),
      jsonb_build_object('Authorization', 'Bearer ' || secret, 'Accept', 'application/vnd.github+json', 'Content-Type', 'application/json',
        'X-GitHub-Api-Version', '2022-11-28', 'User-Agent', 'scheduler');
    update schedule_slots set state = 'DISPATCHED', attempts = attempts + 1, request_id = req, github_run_id = null, dispatched_at = p_at
      where workflow = s.workflow and slot = s.slot;
    sent := sent + 1;
  end loop;
  return jsonb_build_object('new_slots', made, 'dispatched', sent, 'canary_done', canary);
end $$;

-- The owner's switch, run in the Supabase SQL editor after the token is in Vault.
create function scheduler_on(p_repository text) returns text language plpgsql set search_path = aky as $$
declare ready boolean;
begin
  execute 'create extension if not exists pg_cron';
  execute 'create extension if not exists pg_net';
  execute 'select exists (select 1 from vault.decrypted_secrets where name = ''aky_github_dispatch'')' into ready;
  if not ready then raise exception 'Put the GitHub token into Vault first, under the name aky_github_dispatch'; end if;
  update automation_state set scheduler_enabled = true, scheduler_repository = p_repository;
  execute $c$select cron.schedule('aky-scheduler', '*/5 * * * *', 'select aky.scheduler_tick()')$c$;
  -- pg_cron keeps its own history forever unless it is cleared
  execute $c$select cron.schedule('aky-scheduler-clean', '9 1 * * *', 'delete from cron.job_run_details where end_time < now() - interval ''7 days''')$c$;
  insert into audit_log (entity_type, entity_id, event_code, actor) values ('automation_state', 'scheduler', 'SCHEDULER_ON', 'owner');
  return 'ON';
end $$;
create function scheduler_off() returns text language plpgsql set search_path = aky as $$
begin
  update automation_state set scheduler_enabled = false;
  if to_regnamespace('cron') is not null then
    execute 'select cron.unschedule(jobname) from cron.job where jobname like ''aky-scheduler%''';
  end if;
  insert into audit_log (entity_type, entity_id, event_code, actor) values ('automation_state', 'scheduler', 'SCHEDULER_OFF', 'owner');
  return 'OFF';
end $$;

alter table schedule_config enable row level security;
alter table schedule_slots enable row level security;
grant select on schedule_config to aky_ingest, aky_generate, aky_send;
grant select, insert, update on schedule_slots to aky_ingest, aky_generate, aky_send;
create policy schedule_read on schedule_config for select to aky_ingest, aky_generate, aky_send using (true);
create policy slots_all on schedule_slots for all to aky_ingest, aky_generate, aky_send using (true) with check (true);
revoke all on function scheduler_tick(timestamptz), scheduler_on(text), scheduler_off() from public;
