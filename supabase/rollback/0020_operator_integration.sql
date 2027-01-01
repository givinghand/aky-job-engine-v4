set search_path = aky;
drop function public.aky_owner(text, jsonb, uuid);
drop function bridge(text, text, text, jsonb, jsonb, text);
alter function bridge_before_operator(text, text, text, jsonb, jsonb, text) rename to bridge;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
drop trigger note_lease_send on job_leases;
drop trigger requeue_after_recovery on platform_health;
drop function note_lease_send(), requeue_after_recovery(), owner_list(), owner_write(text, jsonb);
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
alter table form_questions drop column owner_answer;
drop table owner_actions;
delete from schema_migrations where version = '0020_operator_integration';
