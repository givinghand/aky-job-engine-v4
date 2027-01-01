-- Undo 0022_desktop_and_dashboard_readiness.sql without touching jobs, applications, or existing answer_bank rows.
set search_path = aky;

drop function if exists panel_operations();
alter function panel_operations_before_desktop() rename to panel_operations;
drop function if exists panel_operators();
drop policy if exists dashboard_read on service_accounts;
revoke select on service_accounts from aky_dashboard;

drop function if exists bridge(text, text, text, jsonb, jsonb, text);
alter function bridge_before_answers(text, text, text, jsonb, jsonb, text) rename to bridge;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;

drop function if exists save_scoped_answer(text, text, text);
drop table if exists answer_bank_scopes;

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

delete from schema_migrations where version = '0022_desktop_and_dashboard_readiness';
notify pgrst, 'reload schema';
