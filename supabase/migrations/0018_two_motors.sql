-- Two discovery motors. Motor B (the platform agent) hands postings in by the dozen, asks for their documents and reads
-- where each one stands; everything goes through the same bridge, inbox and work queue as before. One new column each on the
-- intake inbox, the engine state and the career checks, no new table, no row changed or deleted.
-- Undo: supabase/rollback/0018_two_motors.sql
set search_path = aky;

alter table intake_inbox add column details jsonb not null default '{}';
alter table intake_inbox drop constraint intake_inbox_channel_check;
alter table intake_inbox add constraint intake_inbox_channel_check
  check (channel in ('linkedin','kariyer.net','indeed','glassdoor','company_site','other'));
alter table automation_state add column run_requested_at timestamptz;
-- What the outside research said about each company (source_import.py).
alter table career_checks add column research jsonb not null default '{}';

-- Asks GitHub for one engine run now instead of at the next slot. Not a schedule: it happens only because an agent
-- handed something in. The run is a simulation, and without the hosted scheduler nothing is asked.
create function request_run() returns text language plpgsql set search_path = aky as $$
declare st automation_state; secret text; req bigint;
begin
  select * into st from automation_state for update;
  if not st.scheduler_enabled or st.scheduler_repository is null or st.global_state <> 'RUNNING' or to_regnamespace('net') is null then
    return 'NEXT_SCHEDULED_RUN';
  end if;
  -- GitHub keeps one waiting run per group and cancels the older one, so nothing is asked on top of a waiting run.
  if st.run_requested_at > now() - interval '3 minutes' or exists (select 1 from schedule_slots where state = 'DISPATCHED') then
    return 'ALREADY_ASKED';
  end if;
  begin
    execute 'select decrypted_secret from vault.decrypted_secrets where name = ''aky_github_dispatch''' into secret;
    if secret is null then return 'NEXT_SCHEDULED_RUN'; end if;
    execute 'select net.http_post(url := $1, body := $2, headers := $3, timeout_milliseconds := 10000)' into req using
      'https://api.github.com/repos/' || st.scheduler_repository || '/actions/workflows/process.yml/dispatches',
      jsonb_build_object('ref', 'main', 'inputs', jsonb_build_object('dry_run', 'true')),
      jsonb_build_object('Authorization', 'Bearer ' || secret, 'Accept', 'application/vnd.github+json', 'Content-Type', 'application/json',
        'X-GitHub-Api-Version', '2022-11-28', 'User-Agent', 'scheduler');
  exception when others then
    return 'NEXT_SCHEDULED_RUN';
  end;
  update automation_state set run_requested_at = now();
  return 'REQUESTED';
end $$;

-- The flow of one posting, read from what the existing tables already say. No state of its own is stored.
create function flow_state(p_job bigint, p_dry boolean)
returns table (state text, decision text, revision int, package_ready boolean, channel text, channel_reason text)
language sql stable set search_path = aky as $$
  select case
      when a.state = 'APPLIED_CONFIRMED' then 'APPLIED_CONFIRMED'
      when a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED') then 'SUBMITTED_UNVERIFIED'
      when j.status = 'CLOSED' or a.state = 'CLOSED' then 'CLOSED'
      when p.ready and a.state = 'MANUAL_ONLY' and a.channel = 'MANUAL' then 'MANUAL_HANDOFF'
      when p.ready and a.state in ('MANUAL_ONLY','SUBMIT_READY') then 'APPLICATION_READY'
      when p.ready then 'PACKAGE_READY'
      when a.state = 'TAILORING' or w.state = 'LEASED' then 'CV_GENERATING'
      when w.state = 'PENDING' then 'CV_REQUESTED'
      when j.status in ('DISCOVERED','NORMALIZED') and length(coalesce(j.description, '')) >= 400 then 'JD_READY'
      when j.status in ('DISCOVERED','NORMALIZED') then 'DISCOVERED'
      else 'SCORED'
    end,
    j.status, j.revision, coalesce(p.ready, false), coalesce(a.channel, j.channel), coalesce(a.channel_reason, j.channel_reason)
  from job_postings j
  left join applications a on a.job_id = j.id and a.dry_run = p_dry and a.submission_intent = 'initial'
  left join cv_variants v on v.id = a.cv_variant_id
  left join work_queue w on w.work_type = 'tailor' and w.entity_id = j.id and w.state in ('PENDING','LEASED')
  cross join lateral (select v.passed and v.job_revision = j.revision and v.file_hashes <> '{}' and v.files_deleted_at is null
      and j.status = 'SHORTLISTED' and a.state in ('DOCUMENTS_READY','SUBMIT_READY','MANUAL_ONLY','WAITING_USER_ANSWER') as ready) p
  where j.id = p_job
$$;

-- One posting of an agent. Returns the id of its inbox row. `p_strict`: the full record that a batch must carry.
create function intake_one(t api_tokens, p_item jsonb, p_strict boolean) returns bigint
language plpgsql set search_path = aky as $$
declare x text; ts timestamptz; id_ bigint; need text; extra jsonb;
begin
  if jsonb_typeof(p_item) is distinct from 'object' then perform bridge_fail(422, 'BAD_FIELDS'); end if;
  x := p_item->>'url';
  if x is null or length(x) > 2000 or x !~ '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(/[^[:space:]]*)?$' then perform bridge_fail(422, 'BAD_URL'); end if;
  if coalesce(p_item->>'source', '') not in ('linkedin','kariyer.net','indeed','glassdoor','company_site','other') then perform bridge_fail(422, 'BAD_SOURCE'); end if;
  if length(coalesce(trim(p_item->>'title'), '')) not between 3 and 300 or length(coalesce(trim(p_item->>'employer'), '')) not between 2 and 200
    or length(coalesce(p_item->>'location', '')) > 300 or length(coalesce(p_item->>'requisition_id', '')) > 100 then perform bridge_fail(422, 'BAD_FIELDS'); end if;
  if length(coalesce(p_item->>'full_text', '')) > 60000 then perform bridge_fail(422, 'TEXT_TOO_LONG'); end if;
  if p_strict then
    foreach need in array array['external_id','location','requirements','language','assessment','application_channel'] loop
      if length(trim(coalesce(p_item->>need, ''))) = 0 then perform bridge_fail(422, 'MISSING_' || upper(need)); end if;
    end loop;
    if length(trim(coalesce(p_item->>'full_text', ''))) < 400 then perform bridge_fail(422, 'TEXT_TOO_SHORT'); end if;
    if p_item->>'application_channel' not in ('API','BROWSER','MANUAL') then perform bridge_fail(422, 'BAD_CHANNEL'); end if;
  end if;
  if length(coalesce(p_item->>'external_id', '')) > 100 or length(coalesce(p_item->>'requirements', '')) > 20000
    or length(coalesce(p_item->>'language', '')) > 20 or length(coalesce(p_item->>'assessment', '')) > 2000
    or length(coalesce(p_item->>'application_channel', '')) > 20 then perform bridge_fail(422, 'BAD_FIELDS'); end if;
  begin ts := (p_item->>'observed_at')::timestamptz; exception when others then ts := null; end;
  if ts is null or ts > now() + interval '10 minutes' then perform bridge_fail(422, 'BAD_OBSERVED_AT'); end if;
  -- What the agent thinks is kept as its opinion. The engine scores and picks the channel by its own rules.
  extra := jsonb_strip_nulls(jsonb_build_object('external_id', p_item->'external_id', 'requirements', p_item->'requirements',
    'language', p_item->'language', 'assessment', p_item->'assessment', 'application_channel', p_item->'application_channel'));
  insert into intake_inbox (token_id, channel, url, title, employer, location, full_text, requisition_id, observed_at, details)
    values (t.id, p_item->>'source', x, trim(p_item->>'title'), trim(p_item->>'employer'), coalesce(p_item->>'location', ''),
            coalesce(p_item->>'full_text', ''), nullif(trim(p_item->>'requisition_id'), ''), ts, extra) returning id into id_;
  return id_;
end $$;

create function bridge_motor_b(t api_tokens, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql set search_path = aky as $$
declare
  st automation_state; old api_idempotency; j job_postings; v cv_variants; f record; item jsonb; hash text; out jsonb; x text;
  code int := 200; n int := 0; id_ bigint; jid bigint; dry boolean := t.mode = 'DRY_RUN'; results jsonb := '[]'; need text;
begin
  need := case when p_path like '/v3/intake%' then 'intake' when p_path = '/v3/flow' then 'read' else 'pack' end;
  if not need = any(t.scopes) then perform bridge_fail(403, 'SCOPE_MISSING'); end if;
  x := case when p_method = 'POST' then p_body->>'mode' else p_query->>'mode' end;
  if x is null then perform bridge_fail(422, 'MODE_MISSING'); end if;
  if x <> t.mode then perform bridge_fail(403, 'MODE_MISMATCH'); end if;
  select * into st from automation_state;
  if st.global_state <> 'RUNNING' and p_path <> '/v3/flow' then perform bridge_fail(403, 'STOPPED'); end if;

  if p_method = 'POST' then
    if p_body->>'schema_version' is distinct from '3.0' then perform bridge_fail(422, 'SCHEMA_VERSION'); end if;
    if p_key is null or length(p_key) not between 8 and 200 then perform bridge_fail(422, 'IDEMPOTENCY_KEY_MISSING'); end if;
    hash := encode(sha256(convert_to(p_path || p_body::text, 'UTF8')), 'hex');
    insert into api_idempotency (token_id, key, payload_hash) values (t.id, p_key, hash) on conflict do nothing;
    if not found then
      select * into old from api_idempotency where token_id = t.id and key = p_key;
      if old.payload_hash <> hash then perform bridge_fail(409, 'IDEMPOTENCY_KEY_REUSED'); end if;
      return jsonb_build_object('status', old.status, 'body', old.body);
    end if;
  end if;

  if p_path = '/v3/intake' then
    id_ := intake_one(t, p_body, false);
    code := 202; out := jsonb_build_object('intake_id', id_, 'state', 'ACCEPTED', 'run', request_run());

  elsif p_path = '/v3/intake/batch' then
    if jsonb_typeof(p_body->'items') is distinct from 'array' then perform bridge_fail(422, 'ITEMS_1_TO_20'); end if;
    if jsonb_array_length(p_body->'items') not between 1 and 20 then perform bridge_fail(422, 'ITEMS_1_TO_20'); end if;
    for item in select value from jsonb_array_elements(p_body->'items') loop
      begin
        id_ := intake_one(t, item, true);
        results := results || jsonb_build_object('index', n, 'intake_id', id_, 'state', 'ACCEPTED');
      exception when others then  -- one bad record does not stop the rest; never the server's own words
        results := results || jsonb_build_object('index', n, 'state', 'REFUSED', 'error', case when sqlstate like 'AK%' then sqlerrm else 'BAD_RECORD' end);
      end;
      n := n + 1;
    end loop;
    code := 202;
    out := jsonb_build_object('items', results, 'run', case when results @> '[{"state": "ACCEPTED"}]' then request_run() else 'NOTHING_ACCEPTED' end);

  elsif p_path = '/v3/documents/request' then
    if jsonb_typeof(p_body->'job_ids') is distinct from 'array' then perform bridge_fail(422, 'JOB_IDS_1_TO_50'); end if;
    if jsonb_array_length(p_body->'job_ids') not between 1 and 50 then perform bridge_fail(422, 'JOB_IDS_1_TO_50'); end if;
    for x in select value from jsonb_array_elements_text(p_body->'job_ids') loop
      if x !~ '^[0-9]{1,15}$' then perform bridge_fail(422, 'JOB_IDS_1_TO_50'); end if;
      jid := x::bigint;
      select * into f from flow_state(jid, dry);
      if f.state is null then need := 'UNKNOWN_JOB';
      elsif f.package_ready then need := 'ALREADY_READY';
      elsif f.state in ('APPLIED_CONFIRMED','SUBMITTED_UNVERIFIED','CLOSED') then need := 'NOT_ELIGIBLE';
      elsif (select length(coalesce(description, '')) from job_postings where id = jid) < 400 then need := 'NEEDS_JD';
      elsif f.decision in ('DISCOVERED','NORMALIZED') then need := 'WAITING_FOR_SCORE'; n := n + 1;
      elsif f.decision = 'REVIEW_REQUIRED' then need := 'OWNER_DECIDES';
      elsif f.decision <> 'SHORTLISTED' then need := 'NOT_ELIGIBLE';
      else
        insert into work_queue (work_type, entity_id) values ('tailor', jid) on conflict (work_type, entity_id) do update
          set state = 'PENDING', run_after = now(), retry_count = 0 where work_queue.state in ('DONE','DEAD');
        need := 'QUEUED'; n := n + 1;
      end if;
      results := results || jsonb_build_object('job_id', jid, 'result', need, 'state', (select q.state from flow_state(jid, dry) q));
    end loop;
    out := jsonb_build_object('items', results, 'run', case when n > 0 then request_run() else 'NOTHING_TO_DO' end);

  elsif p_path = '/v3/flow' then
    -- The postings this operator handed in, newest first, one row per posting.
    select jsonb_build_object('items', coalesce(jsonb_agg(to_jsonb(q) order by q.intake_id desc), '[]')) into out from (
      select distinct on (coalesce(i.job_id, -i.id)) i.id as intake_id, i.job_id, i.details->>'external_id' as external_id, i.channel as source,
        i.employer as company, i.title, i.url, i.error_code as error,
        coalesce(s.state, case when length(i.full_text) >= 400 then 'JD_READY' else 'DISCOVERED' end) as state,
        s.decision, s.revision, coalesce(s.package_ready, false) as package_ready, s.channel, s.channel_reason
      from intake_inbox i join api_tokens k on k.id = i.token_id
      left join lateral flow_state(i.job_id, dry) s on true
      where k.operator_id = t.operator_id and k.mode = t.mode and i.received_at > now() - interval '30 days'
      order by coalesce(i.job_id, -i.id), i.id desc limit 200) q;

  else  -- GET /v3/documents/{job_id}
    jid := split_part(p_path, '/', 4)::bigint;
    select * into j from job_postings where id = jid;
    if not found then perform bridge_fail(404, 'UNKNOWN_JOB'); end if;
    select * into f from flow_state(jid, dry);
    if not f.package_ready then perform bridge_fail(409, 'NOT_READY'); end if;
    select c.* into v from cv_variants c join applications a on a.cv_variant_id = c.id
      where a.job_id = jid and a.dry_run = dry and a.submission_intent = 'initial';
    out := jsonb_build_object('job_id', jid, 'revision', j.revision, 'cv_version', v.version, 'master', 'V18', 'content_hash', v.content_hash,
      'apply_url', j.apply_url, 'state', f.state, 'channel', f.channel,
      '_files', (select jsonb_agg(jsonb_build_object('kind', k.key, 'path', k.value, 'name', regexp_replace(k.value, '^.*/', ''), 'sha256', v.file_hashes->>k.key) order by k.key)
                 from jsonb_each_text(v.storage_keys) k));
  end if;

  if p_path <> '/v3/flow' then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor) values (case when jid is null then 'intake_inbox' else 'job_postings' end,
      coalesce(jid, id_, 0)::text, case when p_path like '/v3/intake%' then 'BRIDGE_INTAKE' when p_method = 'POST' then 'BRIDGE_DOCUMENTS_ASKED' else 'BRIDGE_DOCUMENTS' end,
      jsonb_build_object('mode', t.mode), 'agent:' || t.operator_id);
  end if;
  if p_method = 'POST' then update api_idempotency set status = code, body = out where token_id = t.id and key = p_key; end if;
  return jsonb_build_object('status', code, 'body', out);
end $$;

-- The door. bridge_batches (0013) goes on deciding everything it decided before; only the paths of this file are new,
-- and /v3/intake now also takes the sources and fields of the platform agent.
alter function bridge(text, text, text, jsonb, jsonb, text) rename to bridge_batches;
revoke all on function bridge_batches(text, text, text, jsonb, jsonb, text) from public, aky_bridge;

create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare t api_tokens; out jsonb; x text; code int;
begin
  if not ((p_method = 'POST' and p_path in ('/v3/intake','/v3/intake/batch','/v3/documents/request'))
      or (p_method = 'GET' and (p_path = '/v3/flow' or p_path ~ '^/v3/documents/[0-9]{1,15}$'))) then
    return bridge_batches(p_token, p_method, p_path, p_query, p_body, p_key);
  end if;
  out := bridge_batches(p_token, 'GET', '/v3/doctor', '{}', '{}', null);  -- token, rate limit, mode
  if out->>'status' <> '200' then return out; end if;
  select k.* into t from api_tokens k where k.token_hash = secret_hash(p_token) or k.id = (select s.token_id from access_tokens a
    join service_sessions s on s.id = a.session_id where a.token_hash = secret_hash(p_token));
  if jsonb_typeof(coalesce(p_body, '{}')) <> 'object' then return '{"status": 422, "body": {"error": "BODY_NOT_AN_OBJECT"}}'; end if;
  begin
    return bridge_motor_b(t, p_method, p_path, coalesce(p_query, '{}'), coalesce(p_body, '{}'), p_key);
  exception when others then
    if sqlstate not like 'AK%' then
      return jsonb_build_object('status', 503, 'body', jsonb_build_object('error', 'DEGRADED', 'code', sqlstate));
    end if;
    x := sqlerrm; code := substr(sqlstate, 3)::int;
  end;
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('bridge', '-', 'BRIDGE_REFUSED', jsonb_build_object('action', substring(p_path from '^/v3/([a-z]+)'), 'code', x), 'agent:' || t.operator_id);
  return jsonb_build_object('status', code, 'body', jsonb_build_object('error', x));
end $$;
revoke all on function request_run(), flow_state(bigint, boolean), intake_one(api_tokens, jsonb, boolean),
  bridge_motor_b(api_tokens, text, text, jsonb, jsonb, text), bridge(text, text, text, jsonb, jsonb, text) from public;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;

-- The dashboard shows where postings come from, one discovery channel apart from the other.
grant select (id, job_id, channel, received_at, processed_at, error_code) on intake_inbox to aky_dashboard;
create policy dashboard_read on intake_inbox for select to aky_dashboard using ((select aky.dashboard_allowed()));

create function panel_engines() returns jsonb language sql stable set search_path = aky as $$
with jobs as (
  select j.id, j.status, j.first_seen_at, case
      when exists (select 1 from intake_inbox i where i.job_id = j.id) then 'PLATFORM_AGENT'
      when s.origin = 'REGISTER' or s.type in ('greenhouse','lever','ashby','smartrecruiters','recruitee','personio','workable','teamtailor','site') then 'COMPANY'
      else 'OTHER' end as engine
  from job_postings j join sources s on s.id = j.source_id where j.duplicate_of is null and j.status <> 'DUPLICATE'
)
select jsonb_agg(jsonb_build_object('engine', e.engine, 'jobs', count_, 'new', new_, 'fit', fit_, 'review', review_,
    'waiting', case when e.engine = 'PLATFORM_AGENT' then (select count(*) from intake_inbox where processed_at is null) else 0 end,
    'last', last_) order by e.pos)
  from (select v.engine, v.pos, count(j.id) as count_, count(j.id) filter (where j.first_seen_at > now() - interval '24 hours') as new_,
      count(j.id) filter (where j.status = 'SHORTLISTED') as fit_, count(j.id) filter (where j.status = 'REVIEW_REQUIRED') as review_,
      max(j.first_seen_at) as last_
    from (values ('COMPANY', 1), ('PLATFORM_AGENT', 2), ('OTHER', 3)) v(engine, pos) left join jobs j on j.engine = v.engine group by v.engine, v.pos) e
$$;
alter function panel_overview() rename to panel_overview_core;
create function panel_overview() returns jsonb language sql stable set search_path = aky as $$
  select panel_overview_core() || jsonb_build_object('engines', panel_engines())
$$;
revoke all on function panel_engines(), panel_overview() from public;
grant execute on function panel_engines(), panel_overview() to aky_dashboard;
