-- Safeguards before anything real: platform health kept apart for DRY_RUN and LIVE, one central bank for the owner's
-- answers, the channels of a posting read from its records, repeated failures judged by their kind, and a readiness check
-- in front of LIVE. Nothing is sent and no file is deleted.
-- Undo: supabase/rollback/0021_production_safeguards.sql
set search_path = aky;

-- 1. Platform health per world. What the synthetic tests did stays in the DRY_RUN rows; LIVE starts on its own rows.
create function current_world() returns boolean language sql stable set search_path = aky as $$
  select bridge_mode = 'DRY_RUN' from automation_state
$$;
alter table platform_health rename to platform_health_worlds;
alter table platform_health_worlds add column dry_run boolean not null default true;
alter table platform_health_worlds alter column dry_run set default current_world();
alter table platform_health_worlds drop constraint platform_health_pkey, add primary key (platform, dry_run);
insert into platform_health_worlds (platform, dry_run) select p, false from unnest(array['linkedin','kariyer.net','indeed','glassdoor','email']) p;
-- the switch the owner set stays set in both worlds
insert into platform_health_worlds (platform, dry_run, status, updated_by)
  select platform, false, status, updated_by from platform_health_worlds where dry_run and status = 'DISABLED'
  on conflict (platform, dry_run) do update set status = excluded.status, updated_by = excluded.updated_by;
-- Everything that reads or writes "platform_health" sees the world the bridge is in.
create view platform_health with (security_invoker = true) as
  select * from platform_health_worlds where dry_run = current_world();
grant select on platform_health to aky_dashboard;

create function platform_open(p_platform text, p_dry boolean) returns boolean language sql stable set search_path = aky as $$
  select coalesce((select status = 'HEALTHY' or (platform_level(status) in (1,2) and (retry_at is null or retry_at <= now()))
    from platform_health_worlds where platform = p_platform and dry_run = p_dry), true)
$$;
create or replace function platform_open(p_platform text) returns boolean language sql stable set search_path = aky as $$
  select platform_open(p_platform, current_world())
$$;

drop function platform_report(text, text, text);
create function platform_report(p_platform text, p_status text, p_by text, p_dry boolean default null) returns platform_health
language plpgsql set search_path = aky as $$
declare h platform_health_worlds; old platform_health_worlds; lvl int := platform_level(p_status); wait interval; dry boolean := coalesce(p_dry, current_world()); n int; seen platform_health;
begin
  -- The owner's off switch is not a health report: it holds in both worlds, and so does taking it back.
  if p_dry is null and p_by = 'owner' and (p_status = 'DISABLED'
      or exists (select 1 from platform_health_worlds where platform = p_platform and dry_run = not dry and status = 'DISABLED')) then
    perform platform_report(p_platform, p_status, p_by, not dry);
  end if;
  insert into platform_health_worlds (platform, dry_run) values (p_platform, dry) on conflict do nothing;
  select * into old from platform_health_worlds where platform = p_platform and dry_run = dry for update;
  h := old;
  h.status := p_status; h.updated_by := p_by; h.updated_at := now(); h.session_checked_at := now();
  if p_status = 'HEALTHY' then
    h.failures := 0; h.retry_at := null; h.last_ok_at := now();
  else
    h.failures := old.failures + 1; h.last_error := p_status; h.last_error_at := now();
    if old.status <> p_status then h.episode := old.episode + 1; end if;
    -- exponential backoff with jitter; a single network hiccup does not open the breaker
    wait := case lvl when 1 then case when h.failures < 3 then interval '0' else least(interval '1 minute' * power(2, least(h.failures - 3, 10)), interval '1 hour') end
      when 2 then least(interval '15 minutes' * power(2, least(h.failures - 1, 10)), interval '12 hours') end;
    h.retry_at := now() + wait * (0.8 + random() * 0.4);
  end if;
  update platform_health_worlds set (status, failures, episode, last_ok_at, last_error, last_error_at, session_checked_at, retry_at, updated_by, updated_at)
    = (h.status, h.failures, h.episode, h.last_ok_at, h.last_error, h.last_error_at, h.session_checked_at, h.retry_at, h.updated_by, h.updated_at)
    where platform = p_platform and dry_run = dry;

  -- One task per platform and kind of trouble, however many jobs wait. A solved problem closes it.
  update manual_actions set resolved_at = now()
    where action_key like '%platform:' || p_platform || ':%' and resolved_at is null and dry_run = dry
      and action_key not like '%platform:' || p_platform || ':' || p_status || ':%';
  if lvl = 3 then
    n := platform_waiting(p_platform, dry);
    insert into manual_actions (action_key, reason, instructions, dry_run, priority)
      values (case when dry then 'dry:' else '' end || 'platform:' || p_platform || ':' || p_status || ':' || h.episode,
        case when p_status = 'ACCOUNT_RESTRICTED' then 'PLATFORM_SECURITY' else 'PLATFORM_SESSION' end,
        case p_status when 'ACCOUNT_RESTRICTED' then p_platform || ' hesabı kısıtlanmış görünüyor. Hesabını ve güvenlik bildirimlerini hemen kontrol et'
          when 'ACCESS_NOT_PERMITTED' then p_platform || ' erişime izin vermiyor. Başvurular elle yapılmalı'
          when 'CAPTCHA_REQUIRED' then p_platform || ' doğrulama (CAPTCHA) istiyor. Tarayıcıda kendin geç'
          when 'MFA_REQUIRED' then p_platform || ' ikinci adım doğrulaması istiyor'
          else p_platform || ' oturumu yenilenmeli' end || ' — ' || n || ' işlem bekliyor.',
        dry, case when p_status = 'ACCOUNT_RESTRICTED' then 1 else 2 end)
      on conflict (action_key) do update set instructions = excluded.instructions, resolved_at = null;
  end if;
  if old.status <> p_status then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('platform_health', p_platform, case when p_status = 'HEALTHY' then 'PLATFORM_RECOVERED' else 'PLATFORM_TROUBLE' end,
        jsonb_build_object('from', old.status, 'to', p_status, 'level', lvl, 'mode', case when dry then 'DRY_RUN' else 'LIVE' end), p_by);
  end if;
  seen := row(h.platform, h.status, h.failures, h.episode, h.last_ok_at, h.last_error, h.last_error_at, h.session_checked_at, h.retry_at, h.updated_by, h.updated_at, h.dry_run);
  return seen;
end $$;

create or replace function submission_blockers(p_job bigint, p_url text, p_account text, p_dry boolean, p_own bigint default null) returns text[]
language plpgsql stable set search_path = aky as $$
declare j job_postings; c job_postings; a applications; v cv_variants; st automation_state; trouble text;
  opp bigint; plat text := platform_of(p_url); key text; out text[] := '{}';
begin
  select * into j from job_postings where id = p_job;
  if not found then return array['UNKNOWN_JOB']; end if;
  opp := coalesce(j.duplicate_of, j.id);
  select * into c from job_postings where id = opp;
  key := target_key(p_url, opp);
  select * into st from automation_state;
  if st.global_state <> 'RUNNING' then out := out || 'STOPPED'::text; end if;
  if (st.bridge_mode = 'DRY_RUN') <> p_dry then out := out || 'MODE_MISMATCH'::text; end if;
  if (select requested from motors where name = 'browser') = 'OFF' then out := out || 'MOTOR_OFF'::text; end if;
  if coalesce(p_url, '') !~* '^(https://[a-z0-9.-]+\.[a-z]{2,}([/?#][^[:space:]]*)?|mailto:[^[:space:]@]+@[a-z0-9.-]+\.[a-z]{2,})$' then out := out || 'UNSAFE_TARGET'::text; end if;
  if c.status = 'CLOSED' or j.status = 'CLOSED' then out := out || 'POSTING_CLOSED'::text; end if;
  if greatest(c.last_seen, j.last_seen) < now() - interval '30 days' then out := out || 'POSTING_STALE'::text; end if;
  if c.status not in ('SHORTLISTED','CLOSED') then out := out || 'NOT_SHORTLISTED'::text; end if;
  select * into a from applications where job_id = opp and dry_run = p_dry and submission_intent = 'initial';
  select * into v from cv_variants where id = a.cv_variant_id;
  if v.id is null then out := out || 'CV_NOT_READY'::text;
  elsif v.job_id <> opp then out := out || 'CV_OF_ANOTHER_JOB'::text;
  elsif not v.passed then out := out || 'CV_NOT_PASSED'::text;
  elsif v.job_revision <> c.revision then out := out || 'CV_STALE'::text;
  elsif v.files_deleted_at is not null or v.file_hashes->>'cv_pdf' is null
      or exists (select 1 from cv_files f where f.variant_id = v.id and f.deleted_at is null and (f.missing_since is not null or f.damaged_at is not null)) then
    out := out || 'CV_FILES_MISSING'::text;
  end if;
  if a.id is not null and exists (select 1 from form_questions q where q.application_id = a.id and q.answered_at is null) then out := out || 'UNANSWERED_QUESTION'::text; end if;
  if not platform_open(plat, p_dry) then
    select status into trouble from platform_health_worlds where platform = plat and dry_run = p_dry;
    out := out || ('PLATFORM_' || trouble);
  end if;
  if exists (select 1 from submissions s where s.target_key = key and s.account = p_account and s.dry_run = p_dry
      and s.state not in ('NOT_SENT','RELEASED') and s.id is distinct from p_own) then out := out || 'TARGET_ALREADY_USED'::text;
  elsif exists (select 1 from submissions s where s.opportunity_id = opp and s.platform = plat and s.account = p_account and s.dry_run = p_dry
      and s.state not in ('NOT_SENT','RELEASED') and s.id is distinct from p_own) then out := out || 'CHANNEL_ALREADY_USED'::text;
  end if;
  return out;
end $$;

create or replace function requeue_after_recovery() returns trigger language plpgsql security definer set search_path = aky, pg_temp as $$
begin
  update applications a set channel = 'BROWSER', channel_reason = 'RESUMED_AFTER_INTERVENTION', updated_at = now()
    from job_postings j
    where j.id = a.job_id and a.dry_run = new.dry_run and platform_of(j.apply_url) = new.platform and a.state = 'MANUAL_ONLY' and j.status <> 'CLOSED'
      and a.channel_reason in ('GATE_LOGIN_REQUIRED','GATE_MFA','GATE_CAPTCHA')
      and not exists (select 1 from submissions s where s.application_id = a.id and s.state not in ('NOT_SENT','RELEASED'));
  return null;
end $$;

-- 2. The central answer bank. Values are read by the engine only; the panel and the operator see names.
create table answer_bank (
  key text primary key check (key ~ '^[a-z0-9_]{2,60}$'),
  value text not null check (length(value) between 1 and 2000),
  source text not null default 'OWNER_PANEL',
  updated_at timestamptz not null default now()
);
alter table answer_bank enable row level security;

create function save_answer(p_key text, p_value text) returns void language plpgsql set search_path = aky as $$
begin
  insert into answer_bank (key, value) values (p_key, p_value) on conflict (key) do update set value = excluded.value, updated_at = now();
  update answer_keys set state = 'APPROVED', updated_at = now() where key = p_key;
  update form_questions q set answered_at = now() from applications a
    where a.id = q.application_id and a.dry_run = current_world() and q.answered_at is null and q.answer_key = p_key;
  update manual_actions m set resolved_at = now() where m.reason = 'AGENT_QUESTION' and m.resolved_at is null and m.dry_run = current_world()
    and exists (select 1 from form_questions q where q.application_id = m.application_id)
    and not exists (select 1 from form_questions q where q.application_id = m.application_id and q.answered_at is null);
end $$;

-- 3. Ready for LIVE? The engine writes down what is missing per sending motor; no row means not ready.
create table live_readiness (
  motor text primary key check (motor in ('api_submission','browser','outreach','cv_delete')),
  ready boolean not null,
  blockers text[] not null default '{}',
  checked_at timestamptz not null default now()
);
alter table live_readiness enable row level security;
grant select on live_readiness to aky_dashboard;
create policy dashboard_read on live_readiness for select to aky_dashboard using ((select aky.dashboard_allowed()));

-- 4. Three attempts that did not work are judged by what stopped them.
alter table batch_items add column last_code text;
create function fresh_attempt() returns trigger language plpgsql as $$
begin
  new.last_code := null;
  return new;
end $$;
create trigger fresh_attempt before update of attempts on batch_items for each row
  when (new.attempts > old.attempts) execute function fresh_attempt();
-- no code at all means that the machine ended
create function passing_fault(p_code text) returns boolean language sql immutable as $$
  select p_code is null or split_part(p_code, '/', 1) ~ '^(WORK_.*|TRANSPORT_ERROR|DEGRADED|RATE_LIMITED|PACK_DOWNLOAD_FAILED|ConnectionError|ConnectionResetError|ConnectionRefusedError|TimeoutError|TimeoutException|ConnectError|ConnectTimeout|ReadError|ReadTimeout|WriteError|WriteTimeout|PoolTimeout|RemoteProtocolError|TransportError|NetworkError)$'
$$;

create or replace function batch_settle(p_batch uuid) returns void language plpgsql set search_path = aky as $$
declare b batches; c jsonb; r record;
begin
  update batch_items i set finished_at = now(), code = case when q.status in ('APPLIED_CONFIRMED','SUBMITTED_UNVERIFIED') then '' else q.status end,
      outcome = case q.status when 'APPLIED_CONFIRMED' then 'APPLIED_CONFIRMED' when 'SUBMITTED_UNVERIFIED' then 'UNCERTAIN' else 'SKIPPED' end
    from bridge_jobs(true) q where i.batch_id = p_batch and i.outcome is null and q.job_id = i.job_id and q.status not in ('READY_TO_APPLY','CLAIMED');
  -- Three tries did not work. A passing fault (network, a busy service, a machine that ended) is tried again after a day,
  -- once. Anything else, or the same again within a week, needs a person: the job leaves the queue until the owner asks.
  for r in select i.job_id, i.last_code, x.dry_run from batch_items i join batches x on x.id = i.batch_id
      where i.batch_id = p_batch and i.outcome is null and i.attempts >= 3
        and not exists (select 1 from job_leases l where l.batch_id = p_batch and l.job_id = i.job_id and l.state = 'ACTIVE') loop
    if passing_fault(r.last_code) and not exists (select 1 from batch_items o where o.job_id = r.job_id and o.batch_id <> p_batch
        and o.code = 'THREE_ATTEMPTS' and o.finished_at > now() - interval '7 days') then
      update batch_items set finished_at = now(), outcome = 'SKIPPED', code = 'THREE_ATTEMPTS' where batch_id = p_batch and job_id = r.job_id;
    else
      update batch_items set finished_at = now(), outcome = 'HANDOFF', code = 'REPEATED_FAILURE' where batch_id = p_batch and job_id = r.job_id;
      update applications set channel = 'MANUAL', channel_reason = 'GATE_REPEATED_FAILURE', updated_at = now()
        where job_id = r.job_id and dry_run = r.dry_run and submission_intent = 'initial' and state = 'MANUAL_ONLY';
    end if;
  end loop;
  if exists (select 1 from batch_items where batch_id = p_batch and outcome is null) then return; end if;
  update batches set state = 'DONE', finished_at = now() where id = p_batch and state = 'OPEN' returning * into b;
  if not found then return; end if;
  select coalesce(jsonb_object_agg(lower(outcome), n), '{}') into c from (select outcome, count(*) as n from batch_items where batch_id = p_batch group by 1) x;
  update motor_runs set outcome = 'OK', finished_at = now(), counts = jsonb_build_object('simulated', c, 'real_applications', 0) where id = b.motor_run_id;
end $$;

-- 5. The channels of one opportunity, from its own posting records and nothing else.
create function opportunity_channels(p_job bigint) returns jsonb language sql stable set search_path = aky as $$
  with o as (select p.id, p.title, p.status, c.legal_name from job_postings j
      join job_postings p on p.id = coalesce(j.duplicate_of, j.id) join companies c on c.id = p.company_id where j.id = p_job),
    r as (select platform_of(x.apply_url) as channel, target_key(x.apply_url, o.id) as target, x.apply_url as url, x.id, o.id as opp
      from o join job_postings x on x.id = o.id or x.duplicate_of = o.id
      where x.apply_url ~* '^https://[a-z0-9.-]+\.[a-z]{2,}([/?#][^[:space:]]*)?$' and o.status <> 'CLOSED' and x.status <> 'CLOSED'
        and x.last_seen > now() - interval '30 days'),
    g as (select channel, count(distinct target) as targets, (array_agg(url order by (id = opp) desc, id))[1] as url from r group by channel)
  select jsonb_build_object('job_id', p_job, 'opportunity_id', o.id, 'company', o.legal_name, 'title', o.title,
    'channels', (select coalesce(jsonb_agg(jsonb_build_object('channel_key', g.channel, 'ambiguous', g.targets > 1,
        'url', case when g.targets = 1 then g.url end,
        'blockers', case when g.targets = 1 then to_jsonb(submission_blockers(p_job, g.url, 'primary', current_world())) else '["AMBIGUOUS_TARGET"]'::jsonb end)
      order by g.channel), '[]') from g))
  from o
$$;

-- 6. The owner's panel: missing answers and what stands in front of LIVE. The same four actions.
create or replace function owner_list() returns jsonb language plpgsql stable set search_path = aky as $$
declare dry boolean;
begin
  select bridge_mode = 'DRY_RUN' into dry from automation_state;
  return jsonb_build_object('mode', case when dry then 'DRY_RUN' else 'LIVE' end,
    'questions', (select coalesce(jsonb_agg(x order by x.id), '[]') from (
      select q.id, q.question, j.title, c.legal_name as company, j.apply_url as url, q.asked_at
      from form_questions q join applications a on a.id = q.application_id join job_postings j on j.id = a.job_id join companies c on c.id = j.company_id
      where q.answered_at is null and a.dry_run = dry and j.status <> 'CLOSED' order by q.id limit 50) x),
    'platforms', (select coalesce(jsonb_agg(jsonb_build_object('platform', platform, 'status', status, 'waiting', platform_waiting(platform, dry),
        'since', last_error_at) order by platform), '[]') from platform_health where status not in ('HEALTHY','DISABLED')),
    'uncertain', (select coalesce(jsonb_agg(x order by x.submission_id), '[]') from (
      select s.id as submission_id, s.application_id, s.platform, s.target_url as url, j.title, c.legal_name as company, s.updated_at as at
      from submissions s join job_postings j on j.id = s.opportunity_id join companies c on c.id = j.company_id
      where s.state = 'RECONCILIATION_REQUIRED' and s.dry_run = dry order by s.id limit 50) x),
    'handoffs', (select coalesce(jsonb_agg(x order by x.application_id), '[]') from (
      select a.id as application_id, a.channel_reason as reason, platform_of(j.apply_url) as platform, j.title, c.legal_name as company, j.apply_url as url
      from applications a join job_postings j on j.id = a.job_id join companies c on c.id = j.company_id
      where a.dry_run = dry and a.state = 'MANUAL_ONLY' and a.channel_reason like 'GATE\_%' and a.channel_reason <> 'GATE_ALREADY_APPLIED'
        and j.status <> 'CLOSED' order by a.id limit 50) x),
    'missing_answers', (select coalesce(jsonb_agg(key order by key), '[]') from answer_keys where state = 'ASK_OWNER'),
    'readiness', (select coalesce(jsonb_agg(jsonb_build_object('motor', motor, 'ready', ready, 'blockers', to_jsonb(blockers), 'at', checked_at) order by motor), '[]') from live_readiness),
    'history', (select coalesce(jsonb_agg(x order by x.at desc), '[]') from (
      select action, target, result->>'state' as state, created_at as at from owner_actions order by created_at desc limit 20) x));
end $$;

create or replace function owner_write(p_action text, p_args jsonb) returns jsonb language plpgsql set search_path = aky as $$
declare dry boolean; q form_questions; a applications; h platform_health; s submissions; x text; n bigint; sent boolean;
begin
  select bridge_mode = 'DRY_RUN' into dry from automation_state;
  if p_action = 'platform_ready' then
    x := coalesce(p_args->>'platform', '');
    select * into h from platform_health where platform = x;
    if not found then raise exception 'UNKNOWN_PLATFORM'; end if;
    if h.status = 'DISABLED' then raise exception 'PLATFORM_DISABLED'; end if;
    perform platform_report(x, 'HEALTHY', 'owner');
    return jsonb_build_object('state', 'HEALTHY');
  end if;
  -- one of the candidate's answers that is still missing, before any form asks for it
  if p_action = 'answer_question' and p_args->>'key' is not null then
    x := trim(coalesce(p_args->>'answer', ''));
    if length(x) not between 1 and 2000 then raise exception 'BAD_ANSWER'; end if;
    perform 1 from answer_keys where key = p_args->>'key' and state = 'ASK_OWNER' for update;
    if not found then raise exception 'ALREADY_ANSWERED'; end if;
    perform save_answer(p_args->>'key', x);
    return jsonb_build_object('state', 'SAVED');
  end if;
  if coalesce(p_args->>'id', '') !~ '^[0-9]{1,15}$' then raise exception 'BAD_ID'; end if;
  n := (p_args->>'id')::bigint;

  if p_action = 'answer_question' then
    x := trim(coalesce(p_args->>'answer', ''));
    if length(x) not between 1 and 2000 then raise exception 'BAD_ANSWER'; end if;
    select f.* into q from form_questions f join applications p on p.id = f.application_id where f.id = n and p.dry_run = dry for update of f;
    if not found then raise exception 'UNKNOWN_QUESTION_ID'; end if;
    if q.answered_at is not null then raise exception 'ALREADY_ANSWERED'; end if;
    update form_questions set answered_at = now(), owner_answer = x where id = q.id;
    -- a question that asks for one of the candidate's standard answers fills the central bank, unless an answer is there
    if exists (select 1 from answer_keys where key = q.answer_key and state = 'ASK_OWNER') then perform save_answer(q.answer_key, x); end if;
    if not exists (select 1 from form_questions where application_id = q.application_id and answered_at is null) then
      update manual_actions set resolved_at = now() where application_id = q.application_id and reason = 'AGENT_QUESTION' and resolved_at is null;
      return jsonb_build_object('state', 'QUEUED_AGAIN');
    end if;
    return jsonb_build_object('state', 'MORE_QUESTIONS');

  elsif p_action = 'requeue' then
    select * into a from applications where id = n and dry_run = dry for update;
    if not found or a.state <> 'MANUAL_ONLY' or a.channel_reason not like 'GATE\_%' or a.channel_reason = 'GATE_ALREADY_APPLIED' then
      raise exception 'NOT_WAITING_FOR_A_NEW_LOOK'; end if;
    if exists (select 1 from submissions where application_id = a.id and state not in ('NOT_SENT','RELEASED')) then raise exception 'RESULT_UNCERTAIN'; end if;
    update applications set channel = 'BROWSER', channel_reason = 'REQUEUED_BY_OWNER', updated_at = now() where id = a.id;
    return jsonb_build_object('state', 'QUEUED_AGAIN');

  elsif p_action = 'reconcile' then
    -- the owner says what happened: a receipt, or that nothing went out. Nothing is sent from here.
    select * into s from submissions where id = n and dry_run = dry for update;
    if not found or s.state <> 'RECONCILIATION_REQUIRED' then raise exception 'NOT_WAITING_FOR_A_VERDICT'; end if;
    if p_args->>'verdict' not in ('SENT','NOT_SENT') or p_args->>'verdict' is null then raise exception 'BAD_VERDICT'; end if;
    sent := p_args->>'verdict' = 'SENT';
    x := case when sent then trim(coalesce(p_args->>'receipt', '')) end;
    if sent and (length(x) not between 3 and 300 or (upper(x) like 'SIM-%') <> dry) then raise exception 'BAD_RECEIPT'; end if;
    if s.application_id is null then
      perform resolve_submission(s.id, x);
    else
      select * into a from applications where id = s.application_id for update;
      if sent then
        if a.state in ('MANUAL_ONLY','SUBMITTING','WAITING_USER_ANSWER') then
          update applications set state = 'SUBMITTED_UNVERIFIED', submitted_at = coalesce(submitted_at, now()), updated_at = now() where id = a.id;
        elsif a.state <> 'SUBMITTED_UNVERIFIED' then raise exception 'NOT_WAITING_FOR_A_VERDICT'; end if;
        update applications set state = 'APPLIED_CONFIRMED', receipt_id = x,
          confirmation_source = case when dry then 'SIMULATED' else 'USER_CONFIRMED' end, updated_at = now() where id = a.id;
      elsif a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED') then
        update applications set state = 'MANUAL_ONLY', submitted_at = null, updated_at = now() where id = a.id;
      end if;
      if not sent then update submissions set state = 'NOT_SENT', updated_at = now() where id = s.id; end if;
      update job_leases set state = case when sent then 'DONE' else 'RELEASED' end, closed_at = now()
        where job_id = a.job_id and dry_run = dry and state = 'UNCERTAIN';
      update manual_actions set resolved_at = now() where resolved_at is null
        and ((application_id = a.id and reason = 'CHECK_RECEIPT') or action_key in ('reconcile:' || s.id, 'dry:reconcile:' || s.id));
    end if;
    return jsonb_build_object('state', case when sent then 'CONFIRMED' else 'NOT_SENT' end);
  end if;
  raise exception 'UNKNOWN_ACTION';
end $$;

create or replace function public.aky_owner(p_action text, p_args jsonb default '{}', p_request uuid default null) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare who text; old owner_actions; hash text; out jsonb;
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  who := current_setting('request.jwt.claims', true)::jsonb->>'sub';
  p_args := coalesce(p_args, '{}');
  if jsonb_typeof(p_args) <> 'object' or length(p_args::text) > 4000 then raise exception 'BAD_ARGUMENTS'; end if;
  if p_action = 'list' then return owner_list(); end if;
  if p_action is null or p_action not in ('answer_question','platform_ready','requeue','reconcile') then raise exception 'UNKNOWN_ACTION'; end if;
  if p_args->>'confirm' is distinct from 'true' then raise exception 'CONFIRMATION_REQUIRED'; end if;
  if p_request is null then raise exception 'REQUEST_ID_REQUIRED'; end if;
  hash := encode(sha256(convert_to(p_action || p_args::text, 'UTF8')), 'hex');
  insert into owner_actions (request_id, user_id, action, target, payload_hash)
    values (p_request, who, p_action, left(coalesce(p_args->>'platform', p_args->>'id', p_args->>'key', ''), 100), hash) on conflict do nothing;
  if not found then
    select * into old from owner_actions where request_id = p_request;
    if old.user_id <> who or old.payload_hash <> hash then raise exception 'REQUEST_ID_REUSED'; end if;
    return old.result;
  end if;
  out := owner_write(p_action, p_args);
  update owner_actions set result = out where request_id = p_request;
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('owner_actions', p_request::text, 'OWNER_' || upper(p_action), jsonb_build_object('state', out->>'state'), 'owner');
  return out;
end $$;

alter function panel_overview() rename to panel_overview_before_safeguards;
create function panel_overview() returns jsonb language sql stable set search_path = aky as $$
  select panel_overview_before_safeguards() || jsonb_build_object('safeguards', jsonb_build_object(
    'missing_answers', (select coalesce(jsonb_agg(key order by key), '[]') from answer_keys where state = 'ASK_OWNER'),
    'readiness', (select coalesce(jsonb_agg(jsonb_build_object('motor', motor, 'ready', ready, 'blockers', to_jsonb(blockers), 'at', checked_at) order by motor), '[]') from live_readiness)))
$$;
grant select on answer_keys to aky_dashboard;

-- 7. The door. New: the channels of a job, the code that came with a release, and no documents in LIVE while the
-- browser motor is not ready. Everything else goes on as before.
alter function bridge(text, text, text, jsonb, jsonb, text) rename to bridge_before_safeguards;
revoke all on function bridge_before_safeguards(text, text, text, jsonb, jsonb, text) from public, aky_bridge;

create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare out jsonb; t api_tokens; jid bigint;
begin
  if p_method = 'GET' and (p_path ~ '^/v3/jobs/[0-9]{1,15}/channels$' or (p_path ~ '^/v3/jobs/[0-9]{1,15}/pack$' and not current_world())) then
    out := bridge_before_channels(p_token, 'GET', '/v3/doctor', '{}', '{}', null);  -- token, rate limit
    if out->>'status' <> '200' then return out; end if;
    if p_path ~ '/channels$' then
      select k.* into t from api_tokens k where k.token_hash = secret_hash(p_token) or k.id = (select s.token_id from access_tokens a
        join service_sessions s on s.id = a.session_id where a.token_hash = secret_hash(p_token));
      if not 'read' = any(t.scopes) then return '{"status": 403, "body": {"error": "SCOPE_MISSING"}}'; end if;
      if coalesce(p_query->>'mode', '') <> (select bridge_mode from automation_state) then
        return '{"status": 403, "body": {"error": "MODE_MISMATCH"}}'; end if;
      jid := split_part(p_path, '/', 4)::bigint;
      out := opportunity_channels(jid);
      if out is null then return '{"status": 404, "body": {"error": "UNKNOWN_JOB"}}'; end if;
      return jsonb_build_object('status', 200, 'body', out);
    end if;
    if not exists (select 1 from live_readiness where motor = 'browser' and ready and checked_at > now() - interval '24 hours') then
      return '{"status": 403, "body": {"error": "NOT_LIVE_READY"}}';
    end if;
  end if;
  -- the code is only kept; whether the lease may be released is decided further in
  if p_method = 'POST' and p_path ~ '^/v3/jobs/[0-9]{1,15}/release$' and p_body->>'code' ~ '^[A-Za-z0-9_/]{2,80}$' then
    update batch_items i set last_code = p_body->>'code' from job_leases l
      where l.id::text = p_body->>'lease_id' and l.job_id = split_part(p_path, '/', 4)::bigint and l.state = 'ACTIVE'
        and l.fencing_token::text = p_body->>'fencing_token' and i.batch_id = l.batch_id and i.job_id = l.job_id and i.outcome is null;
  end if;
  return bridge_before_safeguards(p_token, p_method, p_path, p_query, p_body, p_key);
end $$;

revoke all on function current_world(), platform_open(text, boolean), platform_report(text, text, text, boolean), save_answer(text, text),
  fresh_attempt(), passing_fault(text), opportunity_channels(bigint), panel_overview(), bridge(text, text, text, jsonb, jsonb, text) from public;
grant execute on function current_world(), platform_open(text, boolean), panel_overview() to aky_dashboard;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
notify pgrst, 'reload schema';
