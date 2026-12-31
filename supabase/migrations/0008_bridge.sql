-- The shared bridge (contract 3.0). One function decides everything; the HTTP layer only carries the request and
-- signs file links. Undo: supabase/rollback/0008_bridge.sql
set search_path = aky;

-- Which of the two separate worlds the bridge shows. LIVE records real applications; it sends nothing by itself.
alter table automation_state add column bridge_mode text not null default 'DRY_RUN' check (bridge_mode in ('DRY_RUN','LIVE'));

create table api_tokens (
  id bigint generated always as identity primary key,
  token_hash text not null unique,
  operator_id text not null check (operator_id ~ '^[a-z0-9_-]{2,40}$'),
  scopes text[] not null check (scopes <@ array['read','intake','claim','write_jd','pack','result'] and cardinality(scopes) > 0),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  revoked_at timestamptz,
  window_start timestamptz not null default now(),
  window_calls int not null default 0,
  check (expires_at <= created_at + interval '31 days')
);
create table api_idempotency (
  token_id bigint not null references api_tokens(id),
  key text not null check (length(key) between 8 and 200),
  payload_hash text not null,
  status int,
  body jsonb,
  created_at timestamptz not null default now(),
  primary key (token_id, key)
);
-- Monotonic across all jobs: a later claim always has a higher number.
create sequence fencing_seq;
create table job_leases (
  id uuid primary key default gen_random_uuid(),
  job_id bigint not null references job_postings(id),
  dry_run boolean not null,
  token_id bigint not null references api_tokens(id),
  operator_id text not null,
  fencing_token bigint not null default nextval('fencing_seq'),
  revision int not null,
  state text not null default 'ACTIVE' check (state in ('ACTIVE','DONE','RELEASED','EXPIRED','UNCERTAIN')),
  acquired_at timestamptz not null default now(),
  expires_at timestamptz not null,
  pack_taken_at timestamptz,
  closed_at timestamptz
);
create unique index one_open_lease on job_leases (job_id, dry_run) where state in ('ACTIVE','UNCERTAIN');
create index lease_token on job_leases (token_id);
-- Postings a local agent hands in. The engine's next run reads them with the same rules as every other source.
create table intake_inbox (
  id bigint generated always as identity primary key,
  token_id bigint not null references api_tokens(id),
  channel text not null check (channel in ('linkedin','kariyer.net','company_site','other')),
  url text not null,
  title text not null,
  employer text not null,
  location text not null default '',
  full_text text not null default '',
  requisition_id text,
  observed_at timestamptz not null,
  received_at timestamptz not null default now(),
  processed_at timestamptz,
  job_id bigint references job_postings(id),
  error_code text
);
create index intake_waiting on intake_inbox (id) where processed_at is null;
create index intake_token on intake_inbox (token_id);
create index intake_job on intake_inbox (job_id);

-- The bridge's names for what the existing tables already say. No second state is stored anywhere.
create function bridge_jobs(p_dry boolean)
returns table (job_id bigint, title text, company text, url text, location text, revision int, score int, application_id bigint, cv_id bigint, status text)
language sql stable set search_path = aky as $$
  select j.id, j.title, c.legal_name, j.apply_url, j.location, j.revision, s.total_score, a.id, v.id,
    case
      when a.state = 'APPLIED_CONFIRMED' then 'APPLIED_CONFIRMED'
      when a.state in ('SUBMITTED_UNVERIFIED','SUBMITTING') or l.state = 'UNCERTAIN' then 'SUBMITTED_UNVERIFIED'
      when j.status = 'CLOSED' or a.state = 'CLOSED' then 'CLOSED'
      when l.state = 'ACTIVE' and l.expires_at > now() then 'CLAIMED'
      when l.state = 'ACTIVE' and l.pack_taken_at is not null then 'SUBMITTED_UNVERIFIED'
      when j.status in ('DISCOVERED','NORMALIZED') then 'DISCOVERED'
      when j.status = 'FILTERED_OUT' then 'FILTERED_OUT'
      when length(coalesce(j.description, '')) < 400 then 'NEEDS_JD'
      when j.status = 'REVIEW_REQUIRED' then 'REVIEW_REQUIRED'
      when a.state = 'WAITING_USER_ANSWER' or exists (select 1 from manual_actions m where m.application_id = a.id
        and m.reason = 'AGENT_QUESTION' and m.resolved_at is null) then 'WAITING_USER'
      when a.state in ('MANUAL_ONLY','SUBMIT_READY','DOCUMENTS_READY') and v.passed and v.job_revision = j.revision and v.file_hashes <> '{}'
        then case when a.state = 'MANUAL_ONLY' then 'READY_TO_APPLY' else 'DOCUMENTS_READY' end  -- the others are the engine's own
      else 'SHORTLISTED'
    end
  from job_postings j
  join companies c on c.id = j.company_id
  left join applications a on a.job_id = j.id and a.dry_run = p_dry and a.submission_intent = 'initial'
  left join cv_variants v on v.id = a.cv_variant_id
  left join job_leases l on l.job_id = j.id and l.dry_run = p_dry and l.state in ('ACTIVE','UNCERTAIN')
  left join lateral (select total_score from job_scores where job_scores.job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
  where j.duplicate_of is null
$$;

create function bridge_fail(p_status int, p_code text) returns void language plpgsql as $$
begin raise exception using errcode = 'AK' || p_status, message = p_code; end $$;

create function bridge_note(p_reason text, p_app bigint, p_job bigint, p_dry boolean, p_text text) returns void
language sql set search_path = aky as $$
  insert into manual_actions (action_key, reason, instructions, dry_run, priority, job_id, application_id, original_url)
  select case when p_dry then 'dry:' else '' end || lower(p_reason) || ':' || coalesce(p_app::text, 'job-' || p_job), p_reason, p_text,
         p_dry, 1, p_job, p_app, j.apply_url from job_postings j where j.id = p_job
  on conflict (action_key) do update set resolved_at = null, instructions = excluded.instructions
$$;

-- A lease that ran out after its pack was taken may have ended in a submission: only a person can tell.
create function expire_leases() returns int language plpgsql set search_path = aky as $$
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

-- Returns {status, body}. Body key `_files` is internal: the HTTP layer replaces the storage keys with signed links.
create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare
  t api_tokens; st automation_state; l job_leases; j job_postings; a applications; v cv_variants; old api_idempotency; b record;
  dry boolean; is_write boolean := p_method = 'POST'; action text; need text; jid bigint; hash text; out jsonb; code int := 200;
  n int; x text; y text; ts timestamptz; sc int; last_id bigint;
begin
  -- 1. Who is asking
  select * into t from api_tokens where token_hash = encode(sha256(convert_to(coalesce(p_token, ''), 'UTF8')), 'hex') for update;
  if not found or t.revoked_at is not null or t.expires_at <= now() then
    return '{"status": 401, "body": {"error": "TOKEN_INVALID_OR_EXPIRED"}}';
  end if;
  if t.window_start < now() - interval '1 minute' then t.window_start := now(); t.window_calls := 0; end if;
  update api_tokens set window_start = t.window_start, window_calls = t.window_calls + 1 where id = t.id;
  if t.window_calls >= 60 then return '{"status": 429, "body": {"error": "RATE_LIMIT", "retry_after": 60}}'; end if;

  begin
    -- 2. What is asked
    action := case
      when p_method = 'GET' and p_path in ('/v3/doctor','/v3/queue','/v3/status') then substr(p_path, 5)
      when is_write and p_path = '/v3/intake' then 'intake'
      when p_path ~ '^/v3/jobs/[0-9]{1,15}/(claim|heartbeat|jd|result|release)$' and is_write then split_part(p_path, '/', 5)
      when p_path ~ '^/v3/jobs/[0-9]{1,15}/pack$' and p_method = 'GET' then 'pack' end;
    if action is null then perform bridge_fail(404, 'UNKNOWN_PATH'); end if;
    need := case action when 'doctor' then 'read' when 'queue' then 'read' when 'status' then 'read' when 'heartbeat' then 'claim'
      when 'release' then 'claim' when 'jd' then 'write_jd' else action end;
    if not need = any(t.scopes) then perform bridge_fail(403, 'SCOPE_MISSING'); end if;
    if p_path like '/v3/jobs/%' then jid := split_part(p_path, '/', 4)::bigint; end if;
    p_body := coalesce(p_body, '{}'); p_query := coalesce(p_query, '{}');
    if jsonb_typeof(p_body) <> 'object' then perform bridge_fail(422, 'BODY_NOT_AN_OBJECT'); end if;
    select * into st from automation_state;
    dry := st.bridge_mode = 'DRY_RUN';

    if action <> 'doctor' then
      x := case when is_write then p_body->>'mode' else p_query->>'mode' end;
      if x is null then perform bridge_fail(422, 'MODE_MISSING'); end if;
      if x <> st.bridge_mode then perform bridge_fail(403, 'MODE_MISMATCH'); end if;
      if is_write and p_body->>'schema_version' is distinct from '3.0' then perform bridge_fail(422, 'SCHEMA_VERSION'); end if;
    end if;
    -- A stop ends every step that leads to an application. What already happened can still be reported.
    if st.global_state <> 'RUNNING' and action in ('intake','claim','heartbeat','jd','pack') then perform bridge_fail(403, 'STOPPED'); end if;

    -- 3. Every write once
    if is_write then
      if p_key is null or length(p_key) not between 8 and 200 then perform bridge_fail(422, 'IDEMPOTENCY_KEY_MISSING'); end if;
      hash := encode(sha256(convert_to(p_path || p_body::text, 'UTF8')), 'hex');
      insert into api_idempotency (token_id, key, payload_hash) values (t.id, p_key, hash) on conflict do nothing;
      if not found then
        select * into old from api_idempotency where token_id = t.id and key = p_key;
        if old.payload_hash <> hash then perform bridge_fail(409, 'IDEMPOTENCY_KEY_REUSED'); end if;
        return jsonb_build_object('status', old.status, 'body', old.body);
      end if;
    end if;

    -- 4. The job and its lease, locked so that two agents are served one after the other
    if jid is not null then
      perform expire_leases();
      select * into j from job_postings where id = jid for update;
      if not found then perform bridge_fail(404, 'UNKNOWN_JOB'); end if;
      if j.duplicate_of is not null then perform bridge_fail(409, 'DUPLICATE_OF_ANOTHER_JOB'); end if;
      select * into a from applications where job_id = jid and dry_run = dry and submission_intent = 'initial' for update;
      select * into b from bridge_jobs(dry) q where q.job_id = jid;
      if action <> 'claim' then
        x := case when is_write then p_body->>'lease_id' else p_query->>'lease_id' end;
        y := case when is_write then p_body->>'fencing_token' else p_query->>'fencing_token' end;
        select * into l from job_leases where id::text = x and job_id = jid and dry_run = dry and token_id = t.id for update;
        if not found or l.state <> 'ACTIVE' or l.expires_at <= now() or l.fencing_token::text is distinct from y then
          perform bridge_fail(409, 'LEASE_LOST');
        end if;
      end if;
      if action in ('claim','jd','pack','result') then
        x := case when is_write then p_body->>'expected_revision' else p_query->>'expected_revision' end;
        if x is null or x !~ '^[0-9]{1,9}$' then perform bridge_fail(422, 'REVISION_MISSING'); end if;
        -- An application that already happened is recorded even if the posting changed meanwhile.
        if x::int <> j.revision and not (action = 'result' and x::int = l.revision) then perform bridge_fail(409, 'REVISION_CHANGED'); end if;
      end if;
    end if;

    -- 5. The step itself
    if action = 'doctor' then
      out := jsonb_build_object('mode', st.bridge_mode, 'schema_version', '3.0', 'stopped', st.global_state <> 'RUNNING', 'server_time', now(),
        'operator_id', t.operator_id, 'scopes', t.scopes, 'token_expires_at', t.expires_at);

    elsif action = 'status' then
      select jsonb_build_object('mode', st.bridge_mode, 'jobs', coalesce(jsonb_object_agg(q.status, q.c), '{}')) into out
        from (select status, count(*) as c from bridge_jobs(dry) group by status) q;
      out := out || jsonb_build_object('active_leases', (select count(*) from job_leases where state = 'ACTIVE' and expires_at > now() and dry_run = dry),
        'needs_reconciliation', (select count(*) from job_leases where state = 'UNCERTAIN' and dry_run = dry),
        'intake_waiting', (select count(*) from intake_inbox where processed_at is null));

    elsif action = 'queue' then
      if coalesce(p_query->>'limit', '10') !~ '^([1-9]|10)$' then perform bridge_fail(422, 'LIMIT_1_TO_10'); end if;
      n := coalesce(p_query->>'limit', '10')::int;
      if p_query ? 'cursor' then
        if p_query->>'cursor' !~ '^[0-9]{1,3}-[0-9]{1,15}$' then perform bridge_fail(422, 'BAD_CURSOR'); end if;
        sc := split_part(p_query->>'cursor', '-', 1)::int; last_id := split_part(p_query->>'cursor', '-', 2)::bigint;
      end if;
      if p_query->>'status' is not null and p_query->>'status' not in ('NEEDS_JD','READY_TO_APPLY','WAITING_USER','SUBMITTED_UNVERIFIED') then
        perform bridge_fail(422, 'BAD_STATUS'); end if;
      select jsonb_build_object('items', coalesce(jsonb_agg(to_jsonb(q) - 'rn' order by q.rn) filter (where q.rn <= n), '[]'),
          'next_cursor', case when count(*) > n then max(q.score || '-' || q.job_id) filter (where q.rn = n) end) into out
        from (select row_number() over (order by coalesce(score, 0) desc, job_id) as rn, job_id, title, company, url, location, status,
                coalesce(score, 0) as score, revision from bridge_jobs(dry)
              where status = coalesce(p_query->>'status', status) and status in ('NEEDS_JD','READY_TO_APPLY','WAITING_USER','SUBMITTED_UNVERIFIED')
                and (p_query->>'status' is not null or status in ('NEEDS_JD','READY_TO_APPLY'))
                and (sc is null or (-coalesce(score, 0), job_id) > (-sc, last_id))
              order by coalesce(score, 0) desc, job_id limit n + 1) q;

    elsif action = 'intake' then
      x := p_body->>'url';
      if x is null or length(x) > 2000 or x !~ '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(/[^[:space:]]*)?$' then perform bridge_fail(422, 'BAD_URL'); end if;
      if coalesce(p_body->>'source', '') not in ('linkedin','kariyer.net','company_site','other') then perform bridge_fail(422, 'BAD_SOURCE'); end if;
      if length(coalesce(trim(p_body->>'title'), '')) not between 3 and 300 or length(coalesce(trim(p_body->>'employer'), '')) not between 2 and 200
        or length(coalesce(p_body->>'location', '')) > 300 or length(coalesce(p_body->>'requisition_id', '')) > 100 then perform bridge_fail(422, 'BAD_FIELDS'); end if;
      if length(coalesce(p_body->>'full_text', '')) > 60000 then perform bridge_fail(422, 'TEXT_TOO_LONG'); end if;
      begin ts := (p_body->>'observed_at')::timestamptz; exception when others then ts := null; end;
      if ts is null or ts > now() + interval '10 minutes' then perform bridge_fail(422, 'BAD_OBSERVED_AT'); end if;
      insert into intake_inbox (token_id, channel, url, title, employer, location, full_text, requisition_id, observed_at)
        values (t.id, p_body->>'source', x, trim(p_body->>'title'), trim(p_body->>'employer'), coalesce(p_body->>'location', ''),
                coalesce(p_body->>'full_text', ''), nullif(trim(p_body->>'requisition_id'), ''), ts) returning id into last_id;
      code := 202; out := jsonb_build_object('intake_id', last_id, 'state', 'ACCEPTED');

    elsif action = 'claim' then
      if p_body->>'operator_id' is distinct from t.operator_id then perform bridge_fail(403, 'OPERATOR_MISMATCH'); end if;
      if b.status = 'CLAIMED' then perform bridge_fail(409, 'LEASE_HELD'); end if;
      if b.status = 'SUBMITTED_UNVERIFIED' then perform bridge_fail(409, 'NEEDS_RECONCILIATION'); end if;
      if b.status not in ('NEEDS_JD','READY_TO_APPLY','WAITING_USER') then perform bridge_fail(409, 'NOT_CLAIMABLE_' || b.status); end if;
      insert into job_leases (job_id, dry_run, token_id, operator_id, revision, expires_at)
        values (jid, dry, t.id, t.operator_id, j.revision, least(now() + interval '15 minutes', t.expires_at)) returning * into l;
      out := jsonb_build_object('job_id', jid, 'application_id', a.id, 'lease_id', l.id, 'expires_at', l.expires_at, 'fencing_token', l.fencing_token,
        'revision', j.revision, 'work', b.status);

    elsif action = 'heartbeat' then
      update job_leases set expires_at = least(now() + interval '15 minutes', acquired_at + interval '2 hours', t.expires_at) where id = l.id returning * into l;
      out := jsonb_build_object('lease_id', l.id, 'expires_at', l.expires_at);

    elsif action = 'jd' then
      x := p_body->>'source_url'; y := regexp_replace(coalesce(p_body->>'full_text', ''), '[\x01-\x08\x0B-\x1F\x7F]', '', 'g');
      if x is null or length(x) > 2000 or x !~ '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(/[^[:space:]]*)?$' then perform bridge_fail(422, 'BAD_URL'); end if;
      if length(trim(y)) < 400 then perform bridge_fail(422, 'TEXT_TOO_SHORT'); end if;
      if length(y) > 60000 then perform bridge_fail(422, 'TEXT_TOO_LONG'); end if;
      begin ts := (p_body->>'observed_at')::timestamptz; exception when others then ts := null; end;
      if ts is null or ts > now() + interval '10 minutes' then perform bridge_fail(422, 'BAD_OBSERVED_AT'); end if;
      update job_postings set description = trim(y), jd_origin = 'LOCAL_AGENT', jd_source_url = x, jd_observed_at = ts, status = 'NORMALIZED',
          description_hash = encode(sha256(convert_to(title || E'\x1f' || location || E'\x1f' || trim(y), 'UTF8')), 'hex')
        where id = jid returning * into j;
      update job_leases set state = 'DONE', closed_at = now() where id = l.id;
      out := jsonb_build_object('job_id', jid, 'revision', j.revision, 'status', 'DISCOVERED', 'lease', 'DONE');

    elsif action = 'pack' then
      select * into v from cv_variants where id = a.cv_variant_id;
      if length(coalesce(j.description, '')) < 400 then perform bridge_fail(409, 'NEEDS_JD'); end if;
      if j.status <> 'SHORTLISTED' or a.state is distinct from 'MANUAL_ONLY' or v.id is null or not v.passed then perform bridge_fail(409, 'NOT_READY'); end if;
      if v.job_revision <> j.revision or v.file_hashes = '{}' then perform bridge_fail(409, 'PACK_STALE'); end if;
      update job_leases set pack_taken_at = coalesce(pack_taken_at, now()) where id = l.id;
      out := jsonb_build_object('job_id', jid, 'application_id', a.id, 'revision', j.revision, 'apply_url', j.apply_url, 'cv_version', v.version,
        'master', 'V18', 'content_hash', v.content_hash,
        '_files', (select jsonb_agg(jsonb_build_object('kind', k.key, 'path', k.value, 'name', regexp_replace(k.value, '^.*/', ''), 'sha256', v.file_hashes->>k.key) order by k.key)
                   from jsonb_each_text(v.storage_keys) k));

    elsif action = 'result' then
      x := p_body->>'outcome'; y := trim(coalesce(p_body->'receipt'->>'id', ''));
      if a.id is null then perform bridge_fail(409, 'NO_APPLICATION'); end if;
      if x in ('SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED') then
        if l.pack_taken_at is null then perform bridge_fail(409, 'PACK_NOT_TAKEN'); end if;
        if a.state <> 'MANUAL_ONLY' then perform bridge_fail(409, 'STATE_' || a.state); end if;
        if x = 'APPLIED_CONFIRMED' then
          need := p_body->'receipt'->>'kind';
          if length(y) not between 3 and 300 then perform bridge_fail(422, 'RECEIPT_MISSING'); end if;
          if dry and (need is distinct from 'SIMULATED' or upper(y) not like 'SIM-%') then perform bridge_fail(422, 'DRY_RUN_TAKES_ONLY_SIM_RECEIPTS'); end if;
          if not dry and (need is null or need not in ('PORTAL_ID','PORTAL_EMAIL','USER_CONFIRMED') or upper(y) like 'SIM-%') then perform bridge_fail(422, 'BAD_RECEIPT'); end if;
          if need = 'USER_CONFIRMED' and p_body->'receipt'->>'user_confirmed' is distinct from 'true' then perform bridge_fail(422, 'USER_DID_NOT_CONFIRM'); end if;
        end if;
        update applications set state = 'SUBMITTED_UNVERIFIED', submitted_at = now(), updated_at = now() where id = a.id;
        if x = 'APPLIED_CONFIRMED' then
          update applications set state = 'APPLIED_CONFIRMED', receipt_id = y, confirmation_source = need where id = a.id;
          update manual_actions set resolved_at = now() where application_id = a.id and resolved_at is null;
        else
          perform bridge_note('CHECK_RECEIPT', a.id, jid, dry, 'Submitted without a receipt. Check the portal or your e-mail. Do not submit again before that.');
        end if;
      elsif x = 'WAITING_USER' then
        perform bridge_note('AGENT_QUESTION', a.id, jid, dry, 'The form asks something only you can answer. Open the posting and look at the open field.');
      elsif x = 'CLOSED' then
        update job_postings set status = 'CLOSED' where id = jid;
        update applications set state = 'CLOSED', updated_at = now() where id = a.id and state in ('TAILORING','DOCUMENTS_READY','DOCUMENTS_FAILED','WAITING_USER_ANSWER','SUBMIT_READY','MANUAL_ONLY');
        update manual_actions set resolved_at = now() where job_id = jid and resolved_at is null;
      else
        perform bridge_fail(422, 'BAD_OUTCOME');
      end if;
      update job_leases set state = 'DONE', closed_at = now() where id = l.id;
      out := jsonb_build_object('job_id', jid, 'application_id', a.id, 'status', x);

    elsif action = 'release' then
      x := p_body->>'reason';
      if x is null or x not in ('NOT_STARTED','STOPPED_BEFORE_SUBMIT','UNCERTAIN') then perform bridge_fail(422, 'BAD_REASON'); end if;
      if x = 'UNCERTAIN' then
        perform bridge_note('CHECK_RECEIPT', a.id, jid, dry, 'The local agent does not know whether the application went out. Check it. Do not apply again before that.');
      end if;
      update job_leases set state = case when x = 'UNCERTAIN' then 'UNCERTAIN' else 'RELEASED' end, closed_at = now() where id = l.id;
      out := jsonb_build_object('job_id', jid, 'state', case when x = 'UNCERTAIN' then 'RECONCILIATION' else 'RELEASED' end);
    end if;

    if is_write or action = 'pack' then
      insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
        values (case when jid is null then 'intake_inbox' else 'job_postings' end, coalesce(jid, last_id)::text, 'BRIDGE_' || upper(action),
          jsonb_strip_nulls(jsonb_build_object('mode', st.bridge_mode, 'outcome', p_body->>'outcome', 'reason', out->>'state', 'fencing_token', l.fencing_token)), 'agent:' || t.operator_id);
    end if;
    if is_write then update api_idempotency set status = code, body = out where token_id = t.id and key = p_key; end if;
    return jsonb_build_object('status', code, 'body', out);
  exception when others then
    if sqlstate not like 'AK%' then  -- never the server's own words: they can quote a row
      return jsonb_build_object('status', 503, 'body', jsonb_build_object('error', 'DEGRADED', 'code', sqlstate));
    end if;
    x := sqlerrm;
    code := substr(sqlstate, 3)::int;
  end;
  -- A refusal undid the step above, so an expired lease is settled again outside it.
  if jid is not null then perform expire_leases(); end if;
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('bridge', coalesce(jid::text, '-'), 'BRIDGE_REFUSED', jsonb_build_object('action', action, 'code', x), 'agent:' || t.operator_id);
  return jsonb_build_object('status', code, 'body', jsonb_build_object('error', x));
end $$;

-- Run by the owner in the SQL editor. The token is shown once and stored only as a hash.
create function issue_token(p_operator text, p_scopes text[], p_hours int default 12) returns text
language plpgsql set search_path = aky as $$
declare raw text := 'aky_' || replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');
begin
  if p_hours not between 1 and 744 then raise exception 'HOURS_1_TO_744'; end if;
  insert into api_tokens (token_hash, operator_id, scopes, expires_at)
    values (encode(sha256(convert_to(raw, 'UTF8')), 'hex'), p_operator, p_scopes, now() + make_interval(hours => p_hours));
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('api_tokens', p_operator, 'TOKEN_ISSUED', jsonb_build_object('scopes', p_scopes, 'hours', p_hours), 'owner');
  return raw;
end $$;
create function revoke_tokens(p_operator text) returns int language plpgsql set search_path = aky as $$
declare n int;
begin
  update api_tokens set revoked_at = now() where operator_id = p_operator and revoked_at is null;
  get diagnostics n = row_count;
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('api_tokens', p_operator, 'TOKEN_REVOKED', jsonb_build_object('count', n), 'owner');
  return n;
end $$;

-- The HTTP layer works as this role: it may call one function and read no table.
do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'aky_bridge') then create role aky_bridge nologin; end if;
  execute format('grant aky_bridge to %I', current_user);
end $$;
do $$ declare t text; begin
  foreach t in array array['api_tokens','api_idempotency','job_leases','intake_inbox'] loop
    execute format('alter table aky.%I enable row level security', t);
  end loop;
end $$;
revoke all on function bridge(text, text, text, jsonb, jsonb, text), issue_token(text, text[], int), revoke_tokens(text), bridge_jobs(boolean),
  expire_leases(), bridge_note(text, bigint, bigint, boolean, text), bridge_fail(int, text) from public;
grant usage on schema aky to aky_bridge;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
