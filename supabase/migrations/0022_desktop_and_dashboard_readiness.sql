-- Desktop & Remote operator visibility, scoped candidate answer overrides (country/role), and owner job-review
-- decisions from the dashboard. Nothing is sent, no CV file is deleted, and no broad write access is added.
-- Undo: supabase/rollback/0022_desktop_and_dashboard_readiness.sql
set search_path = aky;

-- 1. Operator status visibility (Remote vs Desktop) for the read-only dashboard.
-- service_accounts contains only operator_id, scopes, mode and created_at (never secrets or hashes).
grant select on service_accounts to aky_dashboard;
do $$ begin
  if not exists (select 1 from pg_policies where schemaname = 'aky' and tablename = 'service_accounts' and policyname = 'dashboard_read') then
    create policy dashboard_read on service_accounts for select to aky_dashboard using ((select aky.dashboard_allowed()));
  end if;
end $$;

create function panel_operators() returns jsonb language sql stable set search_path = aky as $$
  with names as (
    select operator_id from service_accounts
    union
    select distinct operator_id from batches
  )
  select coalesce(jsonb_agg(jsonb_build_object(
    'operator_id', n.operator_id,
    'runtime', case
      when n.operator_id like '%desktop%' or n.operator_id like '%local%' then 'desktop'
      when n.operator_id like '%cloud%' or n.operator_id like '%remote%' then 'remote'
      else 'other' end,
    'mode', coalesce(sa.mode, 'DRY_RUN'),
    'scopes', coalesce(to_jsonb(sa.scopes), '[]'::jsonb),
    'registered', sa.operator_id is not null,
    'last_batch_at', (select max(b.created_at) from batches b where b.operator_id = n.operator_id),
    'open_batches', (select count(*) from batches b where b.operator_id = n.operator_id and b.state = 'OPEN'),
    'total_batches', (select count(*) from batches b where b.operator_id = n.operator_id),
    'active_leases', (select count(*) from job_leases l where l.operator_id = n.operator_id and l.state = 'ACTIVE')
  ) order by n.operator_id), '[]')
  from names n left join service_accounts sa on sa.operator_id = n.operator_id
$$;

alter function panel_operations() rename to panel_operations_before_desktop;
create function panel_operations() returns jsonb language sql stable set search_path = aky as $$
  select panel_operations_before_desktop() || jsonb_build_object('operators', panel_operators())
$$;

-- 2. Optional country/role-scoped candidate answers. The general answer stays in answer_bank (0021), in one place only.
-- Values stay inside engine-only tables (RLS enabled, no select for aky_dashboard).
create table answer_bank_scopes (
  key text not null check (key ~ '^[a-z0-9_]{2,60}$'),
  scope text not null check (scope ~ '^(country:[A-Z]{2,6}|role:[A-Z0-9_]{2,40})$'),
  value text not null check (length(value) between 1 and 2000),
  source text not null default 'OWNER_PANEL',
  updated_at timestamptz not null default now(),
  primary key (key, scope)
);
alter table answer_bank_scopes enable row level security;

create function save_scoped_answer(p_key text, p_value text, p_scope text default 'default') returns void
language plpgsql set search_path = aky as $$
declare sc text := coalesce(nullif(trim(p_scope), ''), 'default');
begin
  if sc = 'default' then
    perform save_answer(p_key, p_value);
    return;
  end if;
  if sc !~ '^(country:[A-Z]{2,6}|role:[A-Z0-9_]{2,40})$' then
    raise exception 'BAD_SCOPE';
  end if;
  insert into answer_bank_scopes (key, scope, value) values (p_key, sc, p_value)
    on conflict (key, scope) do update set value = excluded.value, updated_at = now();
end $$;

-- 3. Narrow owner actions: add job review decision (SHORTLISTED / FILTERED_OUT) and optional answer scope.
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
    'review_jobs', (select coalesce(jsonb_agg(x order by x.score desc nulls last, x.id), '[]') from (
      select j.id, j.title, c.legal_name as company, j.location, j.url, length(coalesce(j.description, '')) as text_length,
        s.total_score as score, coalesce(to_jsonb(s.flags), '[]'::jsonb) as flags
      from job_postings j join companies c on c.id = j.company_id
      left join lateral (select total_score, flags from job_scores sc where sc.job_id = j.id order by sc.evaluated_at desc, sc.id desc limit 1) s on true
      where j.status = 'REVIEW_REQUIRED' and j.duplicate_of is null order by s.total_score desc nulls last, j.id limit 30) x),
    'missing_answers', (select coalesce(jsonb_agg(key order by key), '[]') from answer_keys where state = 'ASK_OWNER'),
    'readiness', (select coalesce(jsonb_agg(jsonb_build_object('motor', motor, 'ready', ready, 'blockers', to_jsonb(blockers), 'at', checked_at) order by motor), '[]') from live_readiness),
    'history', (select coalesce(jsonb_agg(x order by x.at desc), '[]') from (
      select action, target, result->>'state' as state, created_at as at from owner_actions order by created_at desc limit 20) x));
end $$;

create or replace function owner_write(p_action text, p_args jsonb) returns jsonb language plpgsql set search_path = aky as $$
declare dry boolean; q form_questions; a applications; h platform_health; s submissions; j job_postings; x text; sc text; n bigint; sent boolean;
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
  -- one of the candidate's answers that is still missing (or a scoped override), before any form asks for it
  if p_action = 'answer_question' and p_args->>'key' is not null then
    x := trim(coalesce(p_args->>'answer', ''));
    sc := coalesce(nullif(trim(coalesce(p_args->>'scope', '')), ''), 'default');
    if length(x) not between 1 and 2000 then raise exception 'BAD_ANSWER'; end if;
    if sc = 'default' then
      perform 1 from answer_keys where key = p_args->>'key' and state = 'ASK_OWNER' for update;
      if not found then raise exception 'ALREADY_ANSWERED'; end if;
    else
      perform 1 from answer_keys where key = p_args->>'key' for update;
      if not found then raise exception 'UNKNOWN_ANSWER_KEY'; end if;
    end if;
    perform save_scoped_answer(p_args->>'key', x, sc);
    return jsonb_build_object('state', 'SAVED');
  end if;
  if coalesce(p_args->>'id', '') !~ '^[0-9]{1,15}$' then raise exception 'BAD_ID'; end if;
  n := (p_args->>'id')::bigint;

  if p_action = 'review_job' then
    x := coalesce(p_args->>'decision', '');
    if x not in ('SHORTLISTED', 'FILTERED_OUT') then raise exception 'BAD_DECISION'; end if;
    select * into j from job_postings where id = n for update;
    if not found or j.status not in ('REVIEW_REQUIRED', 'SHORTLISTED', 'FILTERED_OUT') then
      raise exception 'JOB_NOT_OVERRIDABLE';
    end if;
    if x = 'SHORTLISTED' and length(coalesce(j.description, '')) < 400 then
      raise exception 'FULL_TEXT_NEEDED';
    end if;
    update job_postings set status = x where id = n;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('job_postings', n::text, 'MANUAL_OVERRIDE', jsonb_build_object('status', x), 'owner');
    if x = 'SHORTLISTED' then
      insert into work_queue (work_type, entity_id) values ('tailor', n)
        on conflict (work_type, entity_id) do update
          set state = 'PENDING', run_after = now(), retry_count = 0 where work_queue.state = 'DONE';
    else
      update applications set state = 'CLOSED', updated_at = now()
        where job_id = n and state in ('TAILORING','DOCUMENTS_READY','DOCUMENTS_FAILED','WAITING_USER_ANSWER','SUBMIT_READY','MANUAL_ONLY')
          and not exists (select 1 from job_leases l where l.job_id = n and l.state in ('ACTIVE','UNCERTAIN'));
      update manual_actions set resolved_at = now() where job_id = n and resolved_at is null;
    end if;
    return jsonb_build_object('state', x);

  elsif p_action = 'answer_question' then
    x := trim(coalesce(p_args->>'answer', ''));
    if length(x) not between 1 and 2000 then raise exception 'BAD_ANSWER'; end if;
    select f.* into q from form_questions f join applications p on p.id = f.application_id where f.id = n and p.dry_run = dry for update of f;
    if not found then raise exception 'UNKNOWN_QUESTION_ID'; end if;
    if q.answered_at is not null then raise exception 'ALREADY_ANSWERED'; end if;
    update form_questions set answered_at = now(), owner_answer = x where id = q.id;
    -- a question that asks for one of the candidate's standard answers fills the central bank, unless an answer is there
    if exists (select 1 from answer_keys where key = q.answer_key and state = 'ASK_OWNER') then
      perform save_scoped_answer(q.answer_key, x, 'default');
    end if;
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
  if p_action is null or p_action not in ('answer_question','platform_ready','requeue','reconcile','review_job') then
    raise exception 'UNKNOWN_ACTION';
  end if;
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

-- 4. The operator never gets the answer bank. For the one job it holds a lease on, it may ask for the values of the
-- answers that this job's form needs. Country and role scopes are applied here; the log keeps names, never values.
alter function bridge(text, text, text, jsonb, jsonb, text) rename to bridge_before_answers;
revoke all on function bridge_before_answers(text, text, text, jsonb, jsonb, text) from public, aky_bridge;

create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare out jsonb; t api_tokens; l job_leases; jid bigint; wanted text[]; vals jsonb; land text; family text; mode text;
begin
  if p_method <> 'POST' or p_path !~ '^/v3/jobs/[0-9]{1,15}/answers$' then
    return bridge_before_answers(p_token, p_method, p_path, p_query, p_body, p_key);
  end if;
  out := bridge_before_answers(p_token, 'GET', '/v3/doctor', '{}', '{}', null);  -- token, rate limit
  if out->>'status' <> '200' then return out; end if;
  select k.* into t from api_tokens k where k.token_hash = secret_hash(p_token) or k.id = (select s.token_id from access_tokens a
    join service_sessions s on s.id = a.session_id where a.token_hash = secret_hash(p_token));
  if not 'result' = any(t.scopes) then return '{"status": 403, "body": {"error": "SCOPE_MISSING"}}'; end if;
  select bridge_mode into mode from automation_state;
  if coalesce(p_body->>'mode', '') <> mode or t.mode <> mode then return '{"status": 403, "body": {"error": "MODE_MISMATCH"}}'; end if;
  if jsonb_typeof(p_body->'keys') is distinct from 'array' or jsonb_array_length(p_body->'keys') not between 1 and 5 then
    return '{"status": 422, "body": {"error": "KEYS_1_TO_5"}}';
  end if;
  jid := split_part(p_path, '/', 4)::bigint;
  select * into l from job_leases where id::text = p_body->>'lease_id' and job_id = jid and token_id = t.id
    and dry_run = (mode = 'DRY_RUN') and state = 'ACTIVE' and expires_at > now() and fencing_token::text = p_body->>'fencing_token';
  if not found then return '{"status": 409, "body": {"error": "LEASE_NOT_HELD"}}'; end if;
  select s.dimensions->>'country', s.role_family into land, family from job_scores s
    where s.job_id = jid order by s.evaluated_at desc, s.id desc limit 1;
  select array_agg(distinct e) into wanted from jsonb_array_elements_text(p_body->'keys') e;
  select coalesce(jsonb_object_agg(k.key, v.value), '{}') into vals
    from answer_keys k cross join lateral (
      select x.value from (
        select value, case when scope like 'role:%' then 1 else 2 end as rank from answer_bank_scopes
          where key = k.key and scope in ('role:' || upper(coalesce(family, '-')), 'country:' || upper(coalesce(land, '-')))
        union all
        select value, 3 from answer_bank where key = k.key) x
      order by x.rank limit 1) v
    where k.key = any(wanted);
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('job_postings', jid::text, 'ANSWERS_READ',
      jsonb_build_object('keys', (select coalesce(jsonb_agg(x), '[]') from jsonb_object_keys(vals) x)), 'agent:' || t.operator_id);
  return jsonb_build_object('status', 200, 'body', jsonb_build_object('job_id', jid, 'answers', vals));
end $$;
revoke all on function bridge(text, text, text, jsonb, jsonb, text) from public;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;

revoke all on function panel_operators(), panel_operations(), save_scoped_answer(text, text, text), owner_list(), owner_write(text, jsonb) from public;
grant execute on function panel_operators(), panel_operations() to aky_dashboard;
notify pgrst, 'reload schema';
