-- Ten motors with their own switch and run records, one application channel per job, and batches that survive the
-- end of the machine that works on them. Nothing existing is deleted and nothing is sent. Every motor starts ON, as today.
-- Undo: supabase/rollback/0013_motors_and_batches.sql
set search_path = aky;

-- 1. Motors. `requested` is what the owner wants. What a motor really does is worked out in motor_status().
create table motors (
  name text primary key check (name in ('discovery','career_pages','scoring','cv','api_submission','browser','outreach','inbox','cleanup','audit')),
  position int not null unique,
  requested text not null default 'ON' check (requested in ('ON','OFF')),
  max_per_run int check (max_per_run between 1 and 1000),  -- null: the motor's own default
  updated_by text not null default 'migration',
  updated_at timestamptz not null default now()
);
insert into motors (name, position) select n, i from unnest(array['discovery','career_pages','scoring','cv','api_submission','browser',
  'outreach','inbox','cleanup','audit']) with ordinality x(n, i);
create table motor_runs (
  id bigint generated always as identity primary key,
  motor text not null references motors(name),
  dry_run boolean not null,
  run_ref text not null,             -- GitHub run or batch
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  outcome text not null default 'RUNNING' check (outcome in ('RUNNING','OK','FAILED','BLOCKED','INTERRUPTED','SKIPPED')),
  code text not null default '',
  counts jsonb not null default '{}'
);
create index motor_last_run on motor_runs (motor, id desc);

create function motor_status() returns table (motor text, requested text, effective text, reason text, max_per_run int,
  last_outcome text, last_run timestamptz, last_counts jsonb, runs_7d bigint, failed_7d bigint)
language sql stable set search_path = aky as $$
  select m.name, m.requested,
    case when m.requested = 'OFF' then 'OFF'
         when s.global_state <> 'RUNNING' and m.name <> 'audit' then 'STOPPED'
         when r.id is null then 'READY'
         when r.outcome = 'BLOCKED' then 'BLOCKED'
         when r.outcome = 'FAILED' or (r.outcome = 'RUNNING' and r.started_at < now() - interval '3 hours') then 'FAILING'
         when r.outcome = 'RUNNING' then 'RUNNING'
         else 'ON' end,
    case when m.requested = 'OFF' then 'SWITCHED_OFF'
         when s.global_state <> 'RUNNING' and m.name <> 'audit' then 'GLOBAL_STOP'
         when r.id is null then 'NOT_RUN_YET'
         when r.outcome = 'RUNNING' and r.started_at < now() - interval '3 hours' then 'RUN_LOST'
         else r.code end,
    m.max_per_run, r.outcome, coalesce(r.finished_at, r.started_at), r.counts,
    (select count(*) from motor_runs x where x.motor = m.name and x.outcome <> 'SKIPPED' and x.started_at > now() - interval '7 days'),
    (select count(*) from motor_runs x where x.motor = m.name and x.outcome = 'FAILED' and x.started_at > now() - interval '7 days')
  from motors m cross join automation_state s
  left join lateral (select * from motor_runs x where x.motor = m.name and x.outcome <> 'SKIPPED' order by x.id desc limit 1) r on true
  order by m.position
$$;

-- 2. The one way an application may go out. The engine decides it from config/application_channels.yaml; a wall met on
-- the way (channel_reason GATE_...) turns it into a handoff for good.
alter table applications
  add column channel text not null default 'MANUAL' check (channel in ('API','BROWSER','MANUAL')),
  add column channel_reason text not null default 'NOT_CLASSIFIED';

-- Real and simulated results, never in one number.
create view application_counters with (security_invoker = true) as
  select case when w.dry then 'SIMULATED' else 'REAL' end as world,
    count(a.id) filter (where a.state = 'APPLIED_CONFIRMED') as confirmed,
    count(a.id) filter (where a.state in ('SUBMITTED_UNVERIFIED','SUBMITTING')) as unverified,
    count(a.id) filter (where a.state in ('MANUAL_ONLY','WAITING_USER_ANSWER')) as waiting,
    count(a.id) filter (where a.state = 'SUBMISSION_FAILED') as failed
  from (values (true), (false)) w(dry) left join applications a on a.dry_run = w.dry group by w.dry;

-- 3. Which answers the owner has approved. Only the names: no answer is stored here.
create table answer_keys (
  key text primary key check (key ~ '^[a-z0-9_]{2,60}$'),
  state text not null check (state in ('APPROVED','ASK_OWNER')),
  updated_at timestamptz not null default now()
);
create table form_questions (
  id bigint generated always as identity primary key,
  application_id bigint not null references applications(id),
  question text not null check (length(question) between 1 and 300),
  answer_key text,                   -- null: no approved answer can cover it
  asked_at timestamptz not null default now(),
  answered_at timestamptz,
  unique (application_id, question)
);

-- 4. Batches. An operator has one open batch. Whoever opens it last owns it: the machine before it can finish nothing more.
create table batches (
  id uuid primary key default gen_random_uuid(),
  operator_id text not null,
  token_id bigint not null references api_tokens(id),
  dry_run boolean not null check (dry_run),  -- a batch that applies for real needs its own migration and the owner's yes
  max_jobs int not null check (max_jobs between 1 and 50),
  state text not null default 'OPEN' check (state in ('OPEN','DONE','EXPIRED')),
  resumed int not null default 0,
  motor_run_id bigint references motor_runs(id),
  created_at timestamptz not null default now(),
  finished_at timestamptz
);
create unique index one_open_batch on batches (operator_id) where state = 'OPEN';
create index batch_token on batches (token_id);
create index batch_motor_run on batches (motor_run_id);
create table batch_items (
  batch_id uuid not null references batches(id),
  job_id bigint not null references job_postings(id),
  position int not null,
  attempts int not null default 0,
  outcome text check (outcome in ('APPLIED_CONFIRMED','SUBMITTED_UNVERIFIED','UNCERTAIN','WAITING_USER','HANDOFF','CLOSED','SKIPPED')),
  code text not null default '',
  finished_at timestamptz,
  primary key (batch_id, job_id)
);
create index batch_item_job on batch_items (job_id);
alter table job_leases
  add column batch_id uuid references batches(id),
  add column submitting_at timestamptz;  -- the operator said "now I press submit"
create index lease_batch on job_leases (batch_id);

-- Inside a batch nothing can have gone out before that mark, so a machine that ended earlier leaves a job that is free again.
-- Outside a batch the old rule stays: documents taken and no answer means that a person has to look.
create or replace function expire_leases() returns int language plpgsql set search_path = aky as $$
declare l record; n int := 0; unsure boolean;
begin
  for l in select x.*, a.id as app from job_leases x
      left join applications a on a.job_id = x.job_id and a.dry_run = x.dry_run and a.submission_intent = 'initial'
      where x.state = 'ACTIVE' and x.expires_at <= now() for update of x skip locked loop
    unsure := case when l.batch_id is null then l.pack_taken_at is not null else l.submitting_at is not null end;
    update job_leases set state = case when unsure then 'UNCERTAIN' else 'EXPIRED' end, closed_at = now() where id = l.id;
    if unsure then
      perform bridge_note('CHECK_RECEIPT', l.app, l.job_id, l.dry_run,
        'The local agent stopped after it took the documents. Check whether the application went out. Do not apply again before that.');
    end if;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('job_postings', l.job_id::text, 'LEASE_EXPIRED', jsonb_build_object('uncertain', unsure), 'agent:' || l.operator_id);
    n := n + 1;
  end loop;
  return n;
end $$;

-- Closes every item whose job has moved on, and the batch itself after its last item.
create function batch_settle(p_batch uuid) returns void language plpgsql set search_path = aky as $$
declare b batches; c jsonb;
begin
  update batch_items i set finished_at = now(), code = case when q.status in ('APPLIED_CONFIRMED','SUBMITTED_UNVERIFIED') then '' else q.status end,
      outcome = case q.status when 'APPLIED_CONFIRMED' then 'APPLIED_CONFIRMED' when 'SUBMITTED_UNVERIFIED' then 'UNCERTAIN' else 'SKIPPED' end
    from bridge_jobs(true) q where i.batch_id = p_batch and i.outcome is null and q.job_id = i.job_id and q.status not in ('READY_TO_APPLY','CLAIMED');
  update batch_items set finished_at = now(), outcome = 'SKIPPED', code = 'THREE_ATTEMPTS' where batch_id = p_batch and outcome is null and attempts >= 3
    and not exists (select 1 from job_leases l where l.batch_id = p_batch and l.job_id = batch_items.job_id and l.state = 'ACTIVE');
  if exists (select 1 from batch_items where batch_id = p_batch and outcome is null) then return; end if;
  update batches set state = 'DONE', finished_at = now() where id = p_batch and state = 'OPEN' returning * into b;
  if not found then return; end if;
  select coalesce(jsonb_object_agg(lower(outcome), n), '{}') into c from (select outcome, count(*) as n from batch_items where batch_id = p_batch group by 1) x;
  update motor_runs set outcome = 'OK', finished_at = now(), counts = jsonb_build_object('simulated', c, 'real_applications', 0) where id = b.motor_run_id;
end $$;

-- The batch steps of the contract. The caller has already passed bridge_session: token, rate limit and mode are checked.
create function bridge_batch(t api_tokens, p_path text, p_body jsonb, p_key text) returns jsonb
language plpgsql set search_path = aky as $$
declare
  st automation_state; b batches; l job_leases; a applications; old api_idempotency; m motors;
  jid bigint; hash text; out jsonb; x text; n int; again boolean := false; action text := substring(p_path from '[a-z]+$'); q jsonb;
begin
  if not (case action when 'batches' then 'claim' when 'pause' then 'claim' else 'result' end) = any(t.scopes) then perform bridge_fail(403, 'SCOPE_MISSING'); end if;
  if jsonb_typeof(p_body) is distinct from 'object' then perform bridge_fail(422, 'BODY_NOT_AN_OBJECT'); end if;
  if p_body->>'mode' is null then perform bridge_fail(422, 'MODE_MISSING'); end if;
  if p_body->>'mode' <> t.mode then perform bridge_fail(403, 'MODE_MISMATCH'); end if;
  if t.mode <> 'DRY_RUN' then perform bridge_fail(403, 'BATCH_IS_DRY_RUN_ONLY'); end if;
  if p_body->>'schema_version' is distinct from '3.0' then perform bridge_fail(422, 'SCHEMA_VERSION'); end if;
  select * into st from automation_state;
  select * into m from motors where name = 'browser';
  if action in ('batches','submitting') then  -- the last look before anything can go out
    if st.global_state <> 'RUNNING' then perform bridge_fail(403, 'STOPPED'); end if;
    if m.requested = 'OFF' then perform bridge_fail(403, 'MOTOR_OFF'); end if;
  end if;
  if p_key is null or length(p_key) not between 8 and 200 then perform bridge_fail(422, 'IDEMPOTENCY_KEY_MISSING'); end if;
  hash := encode(sha256(convert_to(p_path || p_body::text, 'UTF8')), 'hex');
  insert into api_idempotency (token_id, key, payload_hash) values (t.id, p_key, hash) on conflict do nothing;
  if not found then
    select * into old from api_idempotency where token_id = t.id and key = p_key;
    if old.payload_hash <> hash then perform bridge_fail(409, 'IDEMPOTENCY_KEY_REUSED'); end if;
    return jsonb_build_object('status', old.status, 'body', old.body);
  end if;
  perform expire_leases();

  if action = 'batches' then
    if p_body->>'operator_id' is distinct from t.operator_id then perform bridge_fail(403, 'OPERATOR_MISMATCH'); end if;
    if coalesce(p_body->>'max_jobs', '10') !~ '^([1-9]|[1-4][0-9]|50)$' then perform bridge_fail(422, 'MAX_JOBS_1_TO_50'); end if;
    perform pg_advisory_xact_lock(824512, hashtext(t.operator_id));
    select * into b from batches where operator_id = t.operator_id and state = 'OPEN' for update;
    if found then
      -- The machine before this one is gone. What it held without having pressed submit is free at once.
      if b.token_id <> t.id then
        update job_leases set state = 'RELEASED', closed_at = now() where batch_id = b.id and state = 'ACTIVE' and submitting_at is null;
      end if;
      update motor_runs set outcome = 'INTERRUPTED', code = coalesce(nullif(code, ''), 'MACHINE_ENDED'), finished_at = coalesce(finished_at, now())
        where id = b.motor_run_id and outcome in ('RUNNING','INTERRUPTED');
      perform batch_settle(b.id);
      if b.created_at < now() - interval '24 hours' then  -- the list is too old; what is left goes into a new one
        update batches set state = 'EXPIRED', finished_at = now() where id = b.id and state = 'OPEN';
      end if;
      select * into b from batches where id = b.id;
      again := b.state = 'OPEN';
    end if;
    if again then
      insert into motor_runs (motor, dry_run, run_ref) values ('browser', true, 'batch:' || b.id) returning id into b.motor_run_id;
      update batches set token_id = t.id, resumed = resumed + 1, motor_run_id = b.motor_run_id where id = b.id returning * into b;
    else
      insert into batches (operator_id, token_id, dry_run, max_jobs)
        values (t.operator_id, t.id, true, least(coalesce(p_body->>'max_jobs', '10')::int, coalesce(m.max_per_run, 50))) returning * into b;
      insert into batch_items (batch_id, job_id, position)
        select b.id, y.job_id, row_number() over (order by coalesce(y.score, 0) desc, y.job_id) from (
          select v.job_id, v.score from bridge_jobs(true) v join applications p on p.id = v.application_id
            where v.status = 'READY_TO_APPLY' and p.channel = 'BROWSER'
              and not exists (select 1 from batch_items i where i.job_id = v.job_id and i.outcome = 'SKIPPED' and i.finished_at > now() - interval '24 hours')
              and not exists (select 1 from batch_items i join batches o on o.id = i.batch_id where i.job_id = v.job_id and i.outcome is null and o.state = 'OPEN')
            order by coalesce(v.score, 0) desc, v.job_id limit b.max_jobs) y;
      get diagnostics n = row_count;
      insert into motor_runs (motor, dry_run, run_ref) values ('browser', true, 'batch:' || b.id) returning id into b.motor_run_id;
      update batches set motor_run_id = b.motor_run_id where id = b.id;
      if n = 0 then
        perform batch_settle(b.id);
        if exists (select 1 from bridge_jobs(true) v where v.status = 'READY_TO_APPLY') then
          update motor_runs set outcome = 'BLOCKED', code = 'NO_JOB_ON_A_PERMITTED_PORTAL' where id = b.motor_run_id;
        end if;
        select * into b from batches where id = b.id;
      end if;
    end if;
    select coalesce(jsonb_agg(jsonb_build_object('job_id', i.job_id, 'revision', j.revision, 'url', j.apply_url, 'attempts', i.attempts,
        'outcome', i.outcome, 'code', i.code, 'busy', exists (select 1 from job_leases z where z.job_id = i.job_id and z.dry_run and z.state = 'ACTIVE'))
        order by i.position), '[]') into q from batch_items i join job_postings j on j.id = i.job_id where i.batch_id = b.id;
    out := jsonb_build_object('batch_id', b.id, 'state', b.state, 'resumed', b.resumed, 'items', q,
      'answers', (select coalesce(jsonb_object_agg(key, state), '{}') from answer_keys),
      'by_hand', (select coalesce(jsonb_object_agg(channel_reason, c), '{}') from (select p.channel_reason, count(*) as c from bridge_jobs(true) v
         join applications p on p.id = v.application_id where v.status = 'READY_TO_APPLY' and p.channel <> 'BROWSER' group by 1) y),
      'counters', (select jsonb_object_agg(world, to_jsonb(k) - 'world') from application_counters k));

  elsif action = 'pause' then
    x := coalesce(p_body->>'reason', '');
    if x not in ('TIME_LIMIT','QUOTA','INTERRUPTED','BRIDGE_ERROR') then perform bridge_fail(422, 'BAD_REASON'); end if;
    select * into b from batches where id::text = split_part(p_path, '/', 4) and token_id = t.id and state = 'OPEN' for update;
    if not found then perform bridge_fail(409, 'BATCH_NOT_YOURS'); end if;
    update motor_runs set outcome = 'INTERRUPTED', code = x, finished_at = now() where id = b.motor_run_id;
    out := jsonb_build_object('batch_id', b.id, 'state', 'OPEN', 'left', (select count(*) from batch_items where batch_id = b.id and outcome is null));

  else
    jid := split_part(p_path, '/', 4)::bigint;
    perform 1 from job_postings where id = jid for update;
    select * into l from job_leases where id::text = p_body->>'lease_id' and job_id = jid and token_id = t.id and batch_id is not null for update;
    if not found or l.state <> 'ACTIVE' or l.expires_at <= now() or l.fencing_token::text is distinct from p_body->>'fencing_token' then
      perform bridge_fail(409, 'LEASE_LOST');
    end if;
    select * into a from applications where job_id = jid and dry_run = l.dry_run and submission_intent = 'initial' for update;
    if action = 'submitting' then
      if l.pack_taken_at is null then perform bridge_fail(409, 'PACK_NOT_TAKEN'); end if;
      if a.channel <> 'BROWSER' then perform bridge_fail(409, 'CHANNEL_NOT_PERMITTED'); end if;
      if a.state <> 'MANUAL_ONLY' then perform bridge_fail(409, 'STATE_' || a.state); end if;
      if (select revision from job_postings where id = jid) <> l.revision then perform bridge_fail(409, 'REVISION_CHANGED'); end if;
      update job_leases set submitting_at = coalesce(submitting_at, now()),
        expires_at = least(now() + interval '15 minutes', acquired_at + interval '2 hours', t.expires_at) where id = l.id returning * into l;
      out := jsonb_build_object('job_id', jid, 'lease_id', l.id, 'expires_at', l.expires_at);
    else  -- handoff: nothing was sent, and a person goes on
      x := coalesce(p_body->>'code', '');
      if x not in ('CAPTCHA','MFA','LOGIN_REQUIRED','ACCESS_DENIED','UNSUPPORTED_AUTH','UNKNOWN_QUESTION','FORM_NOT_UNDERSTOOD','ALREADY_APPLIED') then
        perform bridge_fail(422, 'BAD_CODE'); end if;
      if l.submitting_at is not null then perform bridge_fail(409, 'ALREADY_SUBMITTING'); end if;
      if x = 'UNKNOWN_QUESTION' then
        q := coalesce(p_body->'questions', '[]');
        if jsonb_typeof(q) <> 'array' then perform bridge_fail(422, 'QUESTIONS_1_TO_20'); end if;
        if jsonb_array_length(q) not between 1 and 20 then perform bridge_fail(422, 'QUESTIONS_1_TO_20'); end if;
        if exists (select 1 from jsonb_array_elements(q) e where jsonb_typeof(e) <> 'object' or length(coalesce(trim(e->>'question'), '')) not between 1 and 300) then
          perform bridge_fail(422, 'QUESTIONS_1_TO_20'); end if;
        insert into form_questions (application_id, question, answer_key)
          select a.id, trim(e->>'question'), (select key from answer_keys where key = e->>'key') from jsonb_array_elements(q) e
          on conflict (application_id, question) do update set answered_at = null, asked_at = now(), answer_key = excluded.answer_key;
        perform bridge_note('AGENT_QUESTION', a.id, jid, l.dry_run, 'The form asks something that has no approved answer: '
          || (select string_agg(question, ' | ' order by id) from form_questions where application_id = a.id and answered_at is null));
      else
        update applications set channel = 'MANUAL', channel_reason = 'GATE_' || x, updated_at = now() where id = a.id;
        if x = 'ALREADY_APPLIED' then
          perform bridge_note('CHECK_RECEIPT', a.id, jid, l.dry_run, 'The portal says that an application already exists. Check it there. Do not apply again before that.');
          update job_leases set state = 'UNCERTAIN', closed_at = now() where id = l.id;
        end if;
      end if;
      update job_leases set state = 'DONE', closed_at = now() where id = l.id and state = 'ACTIVE';
      update batch_items set outcome = 'HANDOFF', code = x, finished_at = now() where batch_id = l.batch_id and job_id = jid;
      perform batch_settle(l.batch_id);
      out := jsonb_build_object('job_id', jid, 'application_id', a.id, 'status', 'HANDOFF', 'code', x);
    end if;
  end if;
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor) values (case when jid is null then 'batches' else 'job_postings' end,
    coalesce(jid::text, b.id::text), 'BRIDGE_' || case action when 'batches' then 'BATCH' else upper(action) end,
    jsonb_strip_nulls(jsonb_build_object('mode', t.mode, 'reason', x, 'resumed', b.resumed, 'fencing_token', l.fencing_token)), 'agent:' || t.operator_id);
  update api_idempotency set status = 200, body = out where token_id = t.id and key = p_key;
  return jsonb_build_object('status', 200, 'body', out);
end $$;

-- 5. The door. bridge_session (0012) stays as it is and goes on deciding everything it decided before.
alter function bridge(text, text, text, jsonb, jsonb, text) rename to bridge_session;
revoke all on function bridge_session(text, text, text, jsonb, jsonb, text) from public, aky_bridge;

create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare t api_tokens; out jsonb; l job_leases; x text; code int; jid bigint; step text;
begin
  if p_method = 'POST' and p_path ~ '^/v3/(batches|batches/[0-9a-f-]{36}/pause|jobs/[0-9]{1,15}/(submitting|handoff))$' then
    out := bridge_session(p_token, 'GET', '/v3/doctor', '{}', '{}', null);  -- token, rate limit, mode
    if out->>'status' <> '200' then return out; end if;
    select k.* into t from api_tokens k where k.token_hash = secret_hash(p_token) or k.id = (select s.token_id from access_tokens a
      join service_sessions s on s.id = a.session_id where a.token_hash = secret_hash(p_token));
    begin
      return bridge_batch(t, p_path, p_body, p_key);
    exception when others then
      if sqlstate not like 'AK%' then
        return jsonb_build_object('status', 503, 'body', jsonb_build_object('error', 'DEGRADED', 'code', sqlstate));
      end if;
      x := sqlerrm; code := substr(sqlstate, 3)::int;
    end;
    perform expire_leases();
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('bridge', '-', 'BRIDGE_REFUSED', jsonb_build_object('action', substring(p_path from '[a-z]+$'), 'code', x), 'agent:' || t.operator_id);
    return jsonb_build_object('status', code, 'body', jsonb_build_object('error', x));
  end if;

  step := substring(p_path from '^/v3/jobs/[0-9]{1,15}/(claim|pack|result|release)$');
  if step is null or jsonb_typeof(p_body) is distinct from 'object' then return bridge_session(p_token, p_method, p_path, p_query, p_body, p_key); end if;
  jid := split_part(p_path, '/', 4)::bigint;
  select k.* into t from api_tokens k where k.token_hash = secret_hash(p_token) or k.id = (select s.token_id from access_tokens a
    join service_sessions s on s.id = a.session_id where a.token_hash = secret_hash(p_token));
  if t.id is not null then  -- an unknown token gets its 401 below
    if step in ('claim','pack') and (select requested from motors where name = 'browser') = 'OFF' then
      return '{"status": 403, "body": {"error": "MOTOR_OFF"}}';
    end if;
    if step = 'claim' and p_body ? 'batch_id' and not exists (select 1 from batches b join batch_items i on i.batch_id = b.id
        where b.id::text = p_body->>'batch_id' and b.token_id = t.id and b.state = 'OPEN' and i.job_id = jid and i.outcome is null) then
      -- also what a replaced machine hears when it comes back
      return '{"status": 409, "body": {"error": "BATCH_NOT_YOURS"}}';
    end if;
    select * into l from job_leases where id::text = p_body->>'lease_id' and job_id = jid and token_id = t.id and batch_id is not null;
    if l.state = 'ACTIVE' then
      if step = 'result' and p_body->>'outcome' in ('APPLIED_CONFIRMED','SUBMITTED_UNVERIFIED') and l.submitting_at is null then
        return '{"status": 409, "body": {"error": "SUBMITTING_NOT_ANNOUNCED"}}';
      end if;
      if step = 'release' and p_body->>'reason' is distinct from 'UNCERTAIN' and l.submitting_at is not null then
        return '{"status": 409, "body": {"error": "ONLY_UNCERTAIN_AFTER_SUBMITTING"}}';
      end if;
    end if;
  end if;
  out := bridge_session(p_token, p_method, p_path, p_query, p_body, p_key);
  if out->>'status' <> '200' then return out; end if;
  if step = 'claim' and p_body ? 'batch_id' then
    update job_leases set batch_id = (p_body->>'batch_id')::uuid where id::text = out->'body'->>'lease_id' and batch_id is null;
    if found then update batch_items set attempts = attempts + 1 where batch_id::text = p_body->>'batch_id' and job_id = jid; end if;
  elsif step in ('result','release') and l.id is not null then
    update batch_items set finished_at = now(), outcome = case when step = 'result' then p_body->>'outcome' else 'UNCERTAIN' end
      where batch_id = l.batch_id and job_id = jid and outcome is null and (step = 'result' or p_body->>'reason' = 'UNCERTAIN');
    perform batch_settle(l.batch_id);
  end if;
  return out;
end $$;

do $$ declare t text; begin
  foreach t in array array['motors','motor_runs','answer_keys','form_questions','batches','batch_items'] loop
    execute format('alter table aky.%I enable row level security', t);
  end loop;
end $$;
alter table cv_variants add column files_deleted_at timestamptz;
-- What the career page watcher saw at each company of the register.
create table career_checks (
  catalog_id text primary key references company_registry(catalog_id),
  checked_at timestamptz not null default now(),
  page_status text not null,
  reason text not null default '',
  careers_url text not null default '',
  systems jsonb not null default '{}',
  page_hash text not null default '',
  changed_at timestamptz
);
alter table career_checks enable row level security;
revoke all on function motor_status(), batch_settle(uuid), bridge_batch(api_tokens, text, jsonb, text), bridge(text, text, text, jsonb, jsonb, text) from public;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
