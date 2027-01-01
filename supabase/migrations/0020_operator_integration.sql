-- The operator and the shared infrastructure as one system: platform state steers the batches, every batch item names its
-- channel, the walls get their own codes, a pressed button is on the ledger, and the invited owner can act on what waits
-- for them through one narrow function. Nothing is deleted and nothing is sent.
-- Undo: supabase/rollback/0020_operator_integration.sql
set search_path = aky;

-- 1. The owner's own answers to form questions, and the history of what the owner did on the panel.
alter table form_questions add column owner_answer text check (length(owner_answer) between 1 and 2000);
create table owner_actions (
  request_id uuid primary key,
  user_id text not null,
  action text not null,
  target text not null default '',
  payload_hash text not null,
  result jsonb not null default '{}',
  created_at timestamptz not null default now()
);
alter table owner_actions enable row level security;

-- 2. The batch steps of the contract, now aware of platform state, channels, the ledger and the detailed codes.
-- The batch steps of the contract. The caller has already passed bridge_session: token, rate limit and mode are checked.
create or replace function bridge_batch(t api_tokens, p_path text, p_body jsonb, p_key text) returns jsonb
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
      update batch_items i set outcome = 'SKIPPED', code = 'PLATFORM_' || h.status, finished_at = now()
        from job_postings j, platform_health h
        where i.batch_id = b.id and i.outcome is null and j.id = i.job_id and h.platform = platform_of(j.apply_url)
          and not platform_open(h.platform)
          and not exists (select 1 from job_leases z where z.batch_id = b.id and z.job_id = i.job_id and z.state = 'ACTIVE');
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
            where v.status = 'READY_TO_APPLY' and p.channel = 'BROWSER' and platform_open(platform_of(v.url))
              -- the ledger of real targets: what went out, or may have, on any path is not offered again
              and not exists (select 1 from submissions s where s.dry_run and s.account = 'primary' and s.state not in ('NOT_SENT','RELEASED')
                and (s.target_key = target_key(v.url, v.job_id) or (s.opportunity_id = v.job_id and s.platform = platform_of(v.url))))
              and not exists (select 1 from batch_items i where i.job_id = v.job_id and i.outcome = 'SKIPPED'
                and i.code not like 'PLATFORM\_%' and i.finished_at > now() - interval '24 hours')
              and not exists (select 1 from batch_items i join batches o on o.id = i.batch_id where i.job_id = v.job_id and i.outcome is null and o.state = 'OPEN')
            order by coalesce(v.score, 0) desc, v.job_id limit b.max_jobs) y;
      get diagnostics n = row_count;
      insert into motor_runs (motor, dry_run, run_ref) values ('browser', true, 'batch:' || b.id) returning id into b.motor_run_id;
      update batches set motor_run_id = b.motor_run_id where id = b.id;
      if n = 0 then
        perform batch_settle(b.id);
        if exists (select 1 from bridge_jobs(true) v where v.status = 'READY_TO_APPLY') then
          update motor_runs set outcome = 'BLOCKED', code = case when exists (select 1 from bridge_jobs(true) v join applications p on p.id = v.application_id
              where v.status = 'READY_TO_APPLY' and p.channel = 'BROWSER' and not platform_open(platform_of(v.url)))
            then 'PLATFORM_WAITING' else 'NO_JOB_ON_A_PERMITTED_PORTAL' end where id = b.motor_run_id;
        end if;
        select * into b from batches where id = b.id;
      end if;
    end if;
    select coalesce(jsonb_agg(jsonb_build_object('job_id', i.job_id, 'revision', j.revision, 'url', j.apply_url, 'attempts', i.attempts,
        'outcome', i.outcome, 'code', i.code, 'channel_key', platform_of(j.apply_url), 'channel', platform_of(j.apply_url),
        'target_channel', platform_of(j.apply_url),
        'owner_answers', (select coalesce(jsonb_agg(f.question order by f.id), '[]') from form_questions f
          join applications p on p.id = f.application_id where p.job_id = i.job_id and p.dry_run and f.answered_at is not null and f.owner_answer is not null),
        'busy', exists (select 1 from job_leases z where z.job_id = i.job_id and z.dry_run and z.state = 'ACTIVE'))
        order by i.position), '[]') into q from batch_items i join job_postings j on j.id = i.job_id where i.batch_id = b.id;
    out := jsonb_build_object('batch_id', b.id, 'state', b.state, 'resumed', b.resumed, 'items', q,
      'answers', (select coalesce(jsonb_object_agg(key, state), '{}') from answer_keys),
      'by_hand', (select coalesce(jsonb_object_agg(channel_reason, c), '{}') from (select p.channel_reason, count(*) as c from bridge_jobs(true) v
         join applications p on p.id = v.application_id where v.status = 'READY_TO_APPLY' and p.channel <> 'BROWSER' group by 1) y),
      'waiting_platforms', (select coalesce(jsonb_agg(jsonb_build_object('platform', w.platform, 'status', h.status, 'waiting', w.n) order by w.platform), '[]')
         from (select platform_of(v.url) as platform, count(*) as n from bridge_jobs(true) v join applications p on p.id = v.application_id
           where v.status = 'READY_TO_APPLY' and p.channel = 'BROWSER' and not platform_open(platform_of(v.url)) group by 1) w join platform_health h on h.platform = w.platform),
      'recovering', (select coalesce(jsonb_agg(platform order by platform), '[]') from platform_health where status <> 'HEALTHY' and platform_open(platform)),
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
      if x not in ('CAPTCHA','MFA','LOGIN_REQUIRED','ACCESS_DENIED','UNSUPPORTED_AUTH','UNKNOWN_QUESTION','FORM_NOT_UNDERSTOOD','ALREADY_APPLIED',
          'EXTERNAL_ATS_REDIRECT','ASSESSMENT_OR_VIDEO_REQUIRED','JOB_FORM_MISMATCH','FORM_CHANGED','UNSUPPORTED_FILE_FORMAT') then
        perform bridge_fail(422, 'BAD_CODE'); end if;
      if l.submitting_at is not null then perform bridge_fail(409, 'ALREADY_SUBMITTING'); end if;
      if x = 'UNKNOWN_QUESTION' or (x = 'FORM_CHANGED' and jsonb_typeof(p_body->'questions') = 'array' and p_body->'questions' <> '[]') then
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

-- 3. A button that was pressed, or may have been, on the job path is on the ledger of real targets at once, so that no
-- other path sends to that form while nobody knows. The application record settles the row later (mirror_application).
create function note_lease_send() returns trigger language plpgsql security definer set search_path = aky, pg_temp as $$
declare s text; j job_postings; a applications; v cv_variants;
begin
  s := case when new.state = 'ACTIVE' and to_jsonb(new)->>'submitting_at' is not null and to_jsonb(old)->>'submitting_at' is null then 'SUBMITTING'
    when new.state = 'UNCERTAIN' and old.state = 'ACTIVE' then 'RECONCILIATION_REQUIRED' end;
  if s is null then return null; end if;
  select * into a from applications where job_id = new.job_id and dry_run = new.dry_run and submission_intent = 'initial';
  if a.id is null then return null; end if;
  update submissions set state = s, updated_at = now() where application_id = a.id and state in ('SUBMITTING','RECONCILIATION_REQUIRED');
  if found then return null; end if;
  select * into j from job_postings where id = new.job_id;
  select * into v from cv_variants where id = a.cv_variant_id;
  insert into submissions (opportunity_id, application_id, platform, target_key, target_url, dry_run, state, cv_variant_id, cv_sha256, cover_sha256)
    values (coalesce(j.duplicate_of, j.id), a.id, platform_of(j.apply_url), target_key(j.apply_url, coalesce(j.duplicate_of, j.id)),
      j.apply_url, new.dry_run, s, v.id, v.file_hashes->>'cv_pdf', v.file_hashes->>'cover_letter_pdf')
    on conflict do nothing;
  return null;
end $$;
create trigger note_lease_send after update on job_leases for each row execute function note_lease_send();

-- 4. After the session of a platform is back, the jobs that stopped at its sign-in wall go into the queue again.
create function requeue_after_recovery() returns trigger language plpgsql security definer set search_path = aky, pg_temp as $$
begin
  update applications a set channel = 'BROWSER', channel_reason = 'RESUMED_AFTER_INTERVENTION', updated_at = now()
    from job_postings j
    where j.id = a.job_id and platform_of(j.apply_url) = new.platform and a.state = 'MANUAL_ONLY' and j.status <> 'CLOSED'
      and a.channel_reason in ('GATE_LOGIN_REQUIRED','GATE_MFA','GATE_CAPTCHA')
      and not exists (select 1 from submissions s where s.application_id = a.id and s.state not in ('NOT_SENT','RELEASED'));
  return null;
end $$;
create trigger requeue_after_recovery after update on platform_health for each row
  when (new.status = 'HEALTHY' and old.status <> 'HEALTHY') execute function requeue_after_recovery();

-- 5. What the owner may do from the panel, and nothing else. Every write needs an explicit confirmation and a request id,
-- is done once, and is written down.
create function owner_list() returns jsonb language plpgsql stable set search_path = aky as $$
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
    'history', (select coalesce(jsonb_agg(x order by x.at desc), '[]') from (
      select action, target, result->>'state' as state, created_at as at from owner_actions order by created_at desc limit 20) x));
end $$;

create function owner_write(p_action text, p_args jsonb) returns jsonb language plpgsql set search_path = aky as $$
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
  if coalesce(p_args->>'id', '') !~ '^[0-9]{1,15}$' then raise exception 'BAD_ID'; end if;
  n := (p_args->>'id')::bigint;

  if p_action = 'answer_question' then
    x := trim(coalesce(p_args->>'answer', ''));
    if length(x) not between 1 and 2000 then raise exception 'BAD_ANSWER'; end if;
    select f.* into q from form_questions f join applications p on p.id = f.application_id where f.id = n and p.dry_run = dry for update of f;
    if not found then raise exception 'UNKNOWN_QUESTION_ID'; end if;
    if q.answered_at is not null then raise exception 'ALREADY_ANSWERED'; end if;
    update form_questions set answered_at = now(), owner_answer = x where id = q.id;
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

create function public.aky_owner(p_action text, p_args jsonb default '{}', p_request uuid default null) returns jsonb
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
    values (p_request, who, p_action, left(coalesce(p_args->>'platform', p_args->>'id', ''), 100), hash) on conflict do nothing;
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

-- 6. The door. A channel named by the operator has to be the platform of the address; a repeated "I press now" of the
-- same lease is not refused by its own ledger row. Everything else goes on as before.
alter function bridge(text, text, text, jsonb, jsonb, text) rename to bridge_before_operator;
revoke all on function bridge_before_operator(text, text, text, jsonb, jsonb, text) from public, aky_bridge;

create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare out jsonb; key text;
begin
  if p_method = 'POST' and p_path = '/v3/submissions' and jsonb_typeof(p_body) = 'object' then
    key := platform_of(coalesce(p_body->>'target_url', ''));
    if coalesce(p_body->>'channel_key', key) is distinct from key or coalesce(p_body->>'target_channel', key) is distinct from key then
      out := bridge_before_channels(p_token, 'GET', '/v3/doctor', '{}', '{}', null);  -- the token first
      if out->>'status' <> '200' then return out; end if;
      return '{"status": 409, "body": {"error": "CHANNEL_MISMATCH"}}';
    end if;
  end if;
  if p_method = 'POST' and p_path ~ '^/v3/jobs/[0-9]{1,15}/submitting$' and exists (select 1 from job_leases
      where id::text = p_body->>'lease_id' and job_id = split_part(p_path, '/', 4)::bigint and state = 'ACTIVE' and submitting_at is not null) then
    return bridge_before_channels(p_token, p_method, p_path, p_query, p_body, p_key);
  end if;
  out := bridge_before_operator(p_token, p_method, p_path, p_query, p_body, p_key);
  if p_path = '/v3/submissions' and out->>'status' = '200' and out->'body' ? 'platform' then
    out := jsonb_set(out, '{body}', out->'body' || jsonb_build_object('channel_key', out->'body'->>'platform', 'target_channel', out->'body'->>'platform'));
  end if;
  return out;
end $$;

revoke all on function note_lease_send(), requeue_after_recovery(), owner_list(), owner_write(text, jsonb), public.aky_owner(text, jsonb, uuid),
  bridge(text, text, text, jsonb, jsonb, text) from public;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
do $$ declare r text; begin
  foreach r in array array['anon','service_role'] loop  -- the hosted project gives new functions of `public` to all three by itself
    if exists (select 1 from pg_roles where rolname = r) then execute format('revoke all on function public.aky_owner(text, jsonb, uuid) from %I', r); end if;
  end loop;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    grant execute on function public.aky_owner(text, jsonb, uuid) to authenticated;
  end if;
end $$;
notify pgrst, 'reload schema';
