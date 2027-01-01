-- Assisted applications: the engine prepares (CV, company research, mail draft), the owner applies with the Chrome
-- extension, and only a confirmed application may be followed by one targeted mail, under its own approval.
-- The extension and the panel use one function, public.aky_assistant(), open only to the invited owner.
-- Nothing is sent and nothing is deleted by this migration. Undo: supabase/rollback/0025_assisted_applications.sql
set search_path = aky;

alter table operating_settings drop constraint operating_settings_key_check;
alter table operating_settings add constraint operating_settings_key_check
  check (key in ('mode','daily_limit','search_areas','gmail_notices','cv_cleanup_delete','assisted'));

-- One draft per posting. `contact_id` stays empty until a published business address is known.
create table assisted_drafts (
  job_id bigint primary key references job_postings(id),
  contact_id bigint references contacts(id),
  recipient text not null default '',
  language text not null check (language in ('tr','en')),
  subject text not null,
  body text not null,
  body_applied text not null,
  rationale jsonb not null default '{}',
  followup text not null default 'NONE' check (followup in
    ('NONE','QUEUED','NEEDS_APPROVAL','NO_VERIFIED_CONTACT','NOT_ELIGIBLE','LIMIT','SENT','BLOCKED','UNCERTAIN')),
  outreach_id bigint references outreach(id),
  updated_at timestamptz not null default now()
);
-- What the owner reported. A row never replaces the application record; it says what the extension was told.
create table assisted_results (
  job_id bigint primary key references job_postings(id),
  result text not null check (result in ('USER_CONFIRMED','RECEIPT_CONFIRMED','SUBMITTED_UNVERIFIED','SKIPPED')),
  platform text not null default '',
  cv_variant_id bigint references cv_variants(id),
  receipt_id text,
  applied_at timestamptz,
  updated_at timestamptz not null default now()
);
-- The contact fields a form asks for. The engine fills them from its own private settings; only the owner reads them.
create table assisted_profile (
  key text primary key check (key in ('full_name','first_name','last_name','email','phone')),
  value text not null check (length(value) between 1 and 200)
);
alter table assisted_profile enable row level security;
alter table assisted_drafts enable row level security;
alter table assisted_results enable row level security;

create function followup_approved() returns boolean language sql stable set search_path = aky as $$
  select exists (select 1 from approved_scope where kind = 'outreach' and note = 'assisted-followup' and revoked_at is null and expires_at > now())
$$;

-- Asks the scheduler for one run now. Without a dispatch token the next timed run does the same work.
create function request_run(p_workflow text) returns void language sql set search_path = aky as $$
  insert into schedule_slots (workflow, slot, origin, run_after)
    select workflow, date_trunc('minute', now()), 'SUPABASE', now() from schedule_config where workflow = p_workflow and enabled
    on conflict do nothing
$$;

create function assisted_jobs() returns table (job_id bigint, title text, company text, location text, country text, source text,
    source_url text, apply_url text, score int, status text, family text, salary_expectation text, preparation_status text,
    cv_revision int, documents_ready boolean, contacts_ready boolean, drafts_ready boolean, application_status text, followup text,
    first_seen_at timestamptz, reply text)
language sql stable set search_path = aky as $$
  select j.id, j.title, c.legal_name, j.location, s.dimensions->>'country', j.source_id, j.url, j.apply_url, s.total_score, j.status, s.role_family,
    coalesce(s.dimensions->>'salary_target',
      (select value from answer_bank_scopes where key = 'salary_expectation' and scope = 'role:' || upper(coalesce(s.role_family, '-'))),
      (select value from answer_bank_scopes where key = 'salary_expectation' and scope = 'country:' || upper(coalesce(s.dimensions->>'country', '-'))),
      (select value from answer_bank where key = 'salary_expectation')),
    case when length(coalesce(j.description, '')) < 400 then 'NEEDS_TEXT' when v.id is null then 'QUEUED'
      when d.job_id is null then 'CV_READY' else 'READY' end,
    v.version, v.id is not null, d.contact_id is not null, d.job_id is not null,
    coalesce(a.state, case when r.result = 'SKIPPED' then 'SKIPPED' end, 'NOT_APPLIED'),
    case when d.followup is null then 'NONE' else d.followup end,
    j.first_seen_at,
    (select i.classification from inbox_events i join outreach o on o.id = i.related_outreach_id join applications p on p.id = o.application_id
      where p.job_id = j.id and not i.dry_run and i.classification in ('REPLY','INTERVIEW','REJECTION')
      order by (i.classification = 'INTERVIEW') desc, i.id desc limit 1)
  from job_postings j join companies c on c.id = j.company_id
  left join lateral (select * from job_scores x where x.job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
  left join lateral (select * from cv_variants x where x.job_id = j.id and x.passed and x.files_deleted_at is null and x.storage_keys <> '{}'
    order by version desc limit 1) v on true
  left join assisted_drafts d on d.job_id = j.id
  left join assisted_results r on r.job_id = j.id
  left join applications a on a.job_id = j.id and not a.dry_run and a.submission_intent = 'initial' and a.state in ('SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED')
  where j.duplicate_of is null and (j.status = 'SHORTLISTED' or r.job_id is not null or a.id is not null)
$$;

create function assisted_result(p_job bigint, p jsonb) returns jsonb language plpgsql set search_path = aky as $$
declare j job_postings; a applications; v cv_variants; k text := p->>'result'; rec text := nullif(trim(coalesce(p->>'receipt_id', '')), '');
  at_ timestamptz; plat text := left(coalesce(p->>'platform', ''), 60); f text; score int;
begin
  if k is null or k not in ('USER_CONFIRMED','RECEIPT_CONFIRMED','SUBMITTED_UNVERIFIED','SKIPPED') then return '{"status":422,"body":{"error":"BAD_RESULT"}}'; end if;
  if rec is not null and (length(rec) not between 3 and 300 or upper(rec) like 'SIM-%') then return '{"status":422,"body":{"error":"BAD_RECEIPT"}}'; end if;
  if k = 'RECEIPT_CONFIRMED' and rec is null then return '{"status":422,"body":{"error":"RECEIPT_MISSING"}}'; end if;
  begin at_ := coalesce((p->>'applied_at')::timestamptz, now()); exception when others then return '{"status":422,"body":{"error":"BAD_APPLIED_AT"}}'; end;
  if at_ > now() + interval '10 minutes' then return '{"status":422,"body":{"error":"BAD_APPLIED_AT"}}'; end if;
  select * into j from job_postings where id = p_job for update;
  if not found or j.duplicate_of is not null then return '{"status":404,"body":{"error":"UNKNOWN_JOB"}}'; end if;
  if coalesce(p->>'cv_revision', '') ~ '^[0-9]{1,6}$' then
    select * into v from cv_variants where job_id = p_job and version = (p->>'cv_revision')::int;
    if not found then return '{"status":409,"body":{"error":"UNKNOWN_CV_REVISION"}}'; end if;
  else
    select * into v from cv_variants where job_id = p_job and passed order by version desc limit 1;
  end if;
  select * into a from applications where job_id = p_job and not dry_run and candidate_id = 'primary' and submission_intent = 'initial' for update;

  if k = 'SKIPPED' then
    if a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED') then return '{"status":409,"body":{"error":"ALREADY_APPLIED"}}'; end if;
  elsif a.state is distinct from 'APPLIED_CONFIRMED' then
    if a.id is null then
      insert into applications (job_id, company_id, dry_run, cv_variant_id, provider, submission_mode, state)
        select j.id, j.company_id, false, v.id, s.type, 'ASSISTED', 'MANUAL_ONLY' from sources s where s.id = j.source_id returning * into a;
    end if;
    update applications set state = 'SUBMITTED_UNVERIFIED', submitted_at = coalesce(submitted_at, at_), cv_variant_id = coalesce(v.id, cv_variant_id),
      updated_at = now() where id = a.id returning * into a;
    if k <> 'SUBMITTED_UNVERIFIED' then
      update applications set state = 'APPLIED_CONFIRMED', receipt_id = coalesce(rec, 'USER-' || j.id),
        confirmation_source = case when k = 'RECEIPT_CONFIRMED' then 'PORTAL_ID' else 'USER_CONFIRMED' end, updated_at = now() where id = a.id returning * into a;
      update manual_actions set resolved_at = now() where job_id = p_job and not dry_run and resolved_at is null;
    end if;
  end if;

  insert into assisted_results (job_id, result, platform, cv_variant_id, receipt_id, applied_at)
    values (p_job, k, plat, v.id, rec, case when k <> 'SKIPPED' then at_ end)
    on conflict (job_id) do update set result = excluded.result, platform = excluded.platform, cv_variant_id = excluded.cv_variant_id,
      receipt_id = excluded.receipt_id, applied_at = excluded.applied_at, updated_at = now()
    -- a confirmed application is never taken back by a later, weaker report
    where assisted_results.result not in ('USER_CONFIRMED','RECEIPT_CONFIRMED') or excluded.result = 'RECEIPT_CONFIRMED';

  f := 'NONE';
  if a.state = 'APPLIED_CONFIRMED' then
    select total_score into score from job_scores where job_id = p_job order by evaluated_at desc, id desc limit 1;
    select case when d.followup in ('SENT','UNCERTAIN','BLOCKED') then d.followup when coalesce(score, 0) < 80 then 'NOT_ELIGIBLE'
        when d.contact_id is null then 'NO_VERIFIED_CONTACT' when not followup_approved() then 'NEEDS_APPROVAL' else 'QUEUED' end
      into f from assisted_drafts d where d.job_id = p_job;
    if not found then f := 'NONE'; perform request_run('outreach');
    else
      update assisted_drafts set followup = f, updated_at = now() where job_id = p_job;
      if f = 'QUEUED' then perform request_run('outreach'); end if;
    end if;
  end if;
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('job_postings', p_job::text, 'ASSISTED_RESULT', jsonb_build_object('result', k, 'followup', f), 'owner');
  return jsonb_build_object('status', 200, 'body', jsonb_build_object('application_status', coalesce(a.state, case when k = 'SKIPPED' then 'SKIPPED' else 'NOT_APPLIED' end), 'followup', f));
end $$;

create function public.aky_assistant(p_method text, p_path text, p_body jsonb default '{}') returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare b jsonb := coalesce(p_body, '{}'); m text[]; n bigint; what text; out jsonb; j job_postings; x text; ts bigint; q record;
  lim int; off_ int;
  bad_url constant text := '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(/[^[:space:]]*)?$';
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  if jsonb_typeof(b) <> 'object' or length(b::text) > 200000 then return '{"status":422,"body":{"error":"BAD_BODY"}}'; end if;

  if p_method = 'GET' and p_path = '/v4/assistant/jobs' then
    lim := case when b->>'limit' ~ '^[0-9]{1,2}$' then least(greatest((b->>'limit')::int, 1), 50) else 25 end;
    off_ := case when b->>'offset' ~ '^[0-9]{1,5}$' then (b->>'offset')::int else 0 end;
    with all_ as (select * from assisted_jobs()), hits as (
      select * from all_ where (coalesce(b->>'q', '') = '' or strpos(lower(company || ' ' || title), lower(b->>'q')) > 0)
        and (coalesce(b->>'source', '') = '' or source = b->>'source') and (coalesce(b->>'country', '') = '' or country = b->>'country')
        and (coalesce(b->>'preparation_status', '') = '' or preparation_status = b->>'preparation_status')
        and (case when coalesce(b->>'application_status', '') = '' then application_status <> 'SKIPPED' else application_status = b->>'application_status' end)
        and (coalesce(b->>'min_score', '') !~ '^[0-9]{1,3}$' or score >= (b->>'min_score')::int)
    ), page as (
      select * from hits order by (application_status = 'NOT_APPLIED') desc, documents_ready desc, (location ~* 'istanbul') desc, score desc nulls last, job_id desc
      limit lim offset off_
    )
    select jsonb_build_object('total', (select count(*) from hits), 'items', (select coalesce(jsonb_agg(page), '[]') from page),
      'sources', (select coalesce(jsonb_agg(distinct source), '[]') from all_), 'countries', (select coalesce(jsonb_agg(distinct country) filter (where country is not null), '[]') from all_),
      'followup_approved', followup_approved(),
      'counts', (select jsonb_build_object(
        'new', count(*) filter (where first_seen_at > now() - interval '24 hours' and application_status = 'NOT_APPLIED'),
        'preparing', count(*) filter (where preparation_status in ('QUEUED','NEEDS_TEXT') and application_status = 'NOT_APPLIED'),
        'cv_ready', count(*) filter (where documents_ready), 'draft_ready', count(*) filter (where drafts_ready),
        'applicable', count(*) filter (where documents_ready and application_status = 'NOT_APPLIED'),
        'applied', count(*) filter (where application_status in ('SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED')),
        'mailed', count(*) filter (where followup = 'SENT'), 'replied', count(*) filter (where reply is not null),
        'interview', count(*) filter (where reply = 'INTERVIEW')) from all_)) into out;
    return jsonb_build_object('status', 200, 'body', out);
  end if;

  if p_method = 'POST' and p_path = '/v4/assistant/intake' then
    x := b->>'url';
    if x is null or length(x) > 2000 or x !~ bad_url then return '{"status":422,"body":{"error":"BAD_URL"}}'; end if;
    if length(coalesce(trim(b->>'title'), '')) not between 3 and 300 or length(coalesce(trim(b->>'employer'), '')) not between 2 and 200
      or length(coalesce(b->>'location', '')) > 300 or length(coalesce(b->>'requisition_id', '')) > 100
      or length(coalesce(b->>'full_text', '')) > 60000 then return '{"status":422,"body":{"error":"BAD_FIELDS"}}'; end if;
    if coalesce(b->>'source', 'other') not in ('linkedin','kariyer.net','company_site','other') then return '{"status":422,"body":{"error":"BAD_SOURCE"}}'; end if;
    select id into n from job_postings where url = x or apply_url = x or (b->>'apply_url' is not null and apply_url = b->>'apply_url')
      order by (duplicate_of is null) desc, id limit 1;
    if found then return jsonb_build_object('status', 200, 'body', jsonb_build_object('state', 'KNOWN', 'job_id', n)); end if;
    select id into n from intake_inbox where url = x and processed_at is null;
    if not found then
      -- the intake keeps who handed a posting in: the extension has one fixed, already expired entry that opens nothing
      insert into api_tokens (token_hash, operator_id, scopes, created_at, expires_at, revoked_at)
        values (encode(sha256(convert_to('aky-extension-intake', 'UTF8')), 'hex'), 'chrome-extension', '{intake}', now(), now(), now())
        on conflict (token_hash) do nothing;
      select id into ts from api_tokens where token_hash = encode(sha256(convert_to('aky-extension-intake', 'UTF8')), 'hex');
      insert into intake_inbox (token_id, channel, url, title, employer, location, full_text, requisition_id, observed_at)
        values (ts, coalesce(b->>'source', 'other'), x, trim(b->>'title'), trim(b->>'employer'), coalesce(b->>'location', ''),
          coalesce(b->>'full_text', ''), nullif(trim(b->>'requisition_id'), ''), now()) returning id into n;
      perform request_run('process');
    end if;
    return jsonb_build_object('status', 202, 'body', jsonb_build_object('state', 'ACCEPTED', 'intake_id', n));
  end if;

  m := regexp_match(p_path, '^/v4/assistant/jobs/([0-9]{1,15})(/(prepare|documents|answers|contacts|drafts|application-result))?$');
  if m is null then return '{"status":404,"body":{"error":"UNKNOWN_PATH"}}'; end if;
  n := m[1]::bigint; what := coalesce(m[3], '');
  if (what in ('prepare','application-result')) <> (p_method = 'POST') or p_method not in ('GET','POST') then return '{"status":404,"body":{"error":"UNKNOWN_PATH"}}'; end if;
  if what = 'application-result' then return assisted_result(n, b); end if;
  select * into j from job_postings where id = n and duplicate_of is null;
  if not found then return '{"status":404,"body":{"error":"UNKNOWN_JOB"}}'; end if;
  select * into q from assisted_jobs() a where a.job_id = n;

  if what = '' then
    if q.job_id is null then return '{"status":404,"body":{"error":"NOT_IN_QUEUE"}}'; end if;
    out := to_jsonb(q) || jsonb_build_object('description', j.description);
  elsif what = 'prepare' then
    if q.preparation_status = 'READY' then out := '{"state":"READY"}';
    else
      if j.status = 'SHORTLISTED' then
        insert into work_queue (work_type, entity_id) values ('tailor', n) on conflict (work_type, entity_id) do update
          set state = 'PENDING', run_after = now(), retry_count = 0 where work_queue.state = 'DONE';
      end if;
      perform request_run('process');
      out := '{"state":"QUEUED"}';
    end if;
  elsif what = 'documents' then
    select jsonb_build_object('cv_revision', v.version, 'documents', (select coalesce(jsonb_agg(jsonb_build_object('kind', k.key, 'name', regexp_replace(k.value, '^.*/', ''),
        'bucket', 'aky-private', 'path', k.value, 'sha256', v.file_hashes->>k.key) order by k.key), '[]') from jsonb_each_text(v.storage_keys) k))
      into out from cv_variants v where v.job_id = n and v.passed and v.files_deleted_at is null and v.storage_keys <> '{}' order by v.version desc limit 1;
    if out is null then return '{"status":409,"body":{"error":"NOT_READY"}}'; end if;
  elsif what = 'answers' then
    out := jsonb_build_object('salary_expectation', q.salary_expectation, 'profile', (select coalesce(jsonb_object_agg(key, value), '{}') from assisted_profile), 'answers',
      (select coalesce(jsonb_object_agg(key, value), '{}') from answer_bank where key <> 'salary_expectation' and key not like 'salary%')
      || (select coalesce(jsonb_object_agg(key, value), '{}') from answer_bank_scopes where scope = 'country:' || upper(coalesce(q.country, '-')) and key not like 'salary%')
      || (select coalesce(jsonb_object_agg(key, value), '{}') from answer_bank_scopes where scope = 'role:' || upper(coalesce(q.family, '-')) and key not like 'salary%'));
  elsif what = 'contacts' then
    select jsonb_build_object('contacts', coalesce(jsonb_agg(jsonb_build_object('name', c.person_name, 'role', c.role, 'email', d.recipient,
        'source', c.source, 'source_url', c.source_url, 'selected', true)), '[]'))
      into out from assisted_drafts d join contacts c on c.id = d.contact_id where d.job_id = n;
  else
    select jsonb_build_object('drafts', coalesce(jsonb_agg(jsonb_build_object('language', d.language, 'subject', d.subject, 'body', d.body,
        'body_after_application', d.body_applied, 'to', d.recipient, 'state', d.followup,
        'sent_at', (select sent_at from outreach o where o.id = d.outreach_id))), '[]'))
      into out from assisted_drafts d where d.job_id = n;
  end if;
  return jsonb_build_object('status', 200, 'body', out);
end $$;

-- The one approval for the new channel, on the panel. The global stop revokes it like every other approval.
alter function owner_operate(text, jsonb) rename to owner_operate_before_assisted;
create function owner_operate(p_action text, p_args jsonb) returns jsonb language plpgsql set search_path = aky as $$
declare countries constant text[] := array['TR','UK','EU','ME','ANZ','NA'];
begin
  if p_action = 'revoke_followup' then
    update approved_scope set revoked_at = now() where note = 'assisted-followup' and revoked_at is null;
    return '{"state":"FOLLOWUP_REVOKED"}';
  elsif p_action <> 'approve_followup' then
    return owner_operate_before_assisted(p_action, p_args);
  end if;
  if p_args->>'statement' is distinct from 'I APPROVE MAIL AFTER APPLICATION' then raise exception 'APPROVAL_STATEMENT_REQUIRED'; end if;
  if (select global_state from automation_state) <> 'RUNNING' then raise exception 'STOPPED_RESUME_FIRST'; end if;
  update approved_scope set revoked_at = now() where note = 'assisted-followup' and revoked_at is null;
  insert into approved_scope (kind, role_families, countries, companies, max_per_day, approved_by, note, expires_at)
    values ('outreach', array['PROJECT_CONTROLS_PMO','COST_VALUE_ENGINEERING','CONTRACTS_COMMERCIAL','TENDER_BID_MANAGEMENT','TECHNICAL_ADVISORY_EPCM'],
      countries, '{}', 5, 'owner-panel', 'assisted-followup', now() + interval '90 days');
  -- the messages that waited for this approval go out with the next run, within the limits
  update assisted_drafts set followup = 'QUEUED', updated_at = now() where followup = 'NEEDS_APPROVAL';
  perform request_run('outreach');
  return '{"state":"FOLLOWUP_APPROVED"}';
end $$;

do $$ declare def text; begin
  def := pg_get_functiondef('public.aky_owner(text,jsonb,uuid)'::regprocedure);
  def := replace(def, '''resume'',''motor'') then', '''resume'',''motor'',''approve_followup'',''revoke_followup'') then');
  execute def;
end $$;

revoke all on function followup_approved(), request_run(text), assisted_jobs(), assisted_result(bigint, jsonb), owner_operate(text, jsonb),
  owner_operate_before_assisted(text, jsonb) from public;
revoke all on function public.aky_assistant(text, text, jsonb) from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    execute 'grant execute on function public.aky_assistant(text, text, jsonb) to authenticated';
  end if;
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on function public.aky_assistant(text, text, jsonb) from anon';
  end if;
end $$;
notify pgrst, 'reload schema';
