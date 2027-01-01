-- Undo 0023: the panel and the scheduler go back to how 0022 and 0009 left them. Saved operating settings are lost.
set search_path = aky;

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

create or replace function scheduler_tick(p_at timestamptz default now()) returns jsonb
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

drop function owner_operate(text, jsonb), operating_status(), pilot_stage(), panel_world(), engine_live();
drop table operating_settings;
delete from schema_migrations where version = '0023_operating_settings';
notify pgrst, 'reload schema';
