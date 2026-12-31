-- The read-only door of the dashboard. A browser with a signed-in session can call one function, public.aky_dashboard().
-- It runs as the role aky_dashboard, which may only read, and every row passes a policy that asks: is this the invited person?
-- Nothing existing is changed or deleted. Undo: supabase/rollback/0016_dashboard.sql
set search_path = aky;

-- 1. Who may look. An invited address (as a hash) becomes a user id when the account is made. Nobody else can get an account.
create table dashboard_users (
  email_hash text primary key check (email_hash ~ '^[0-9a-f]{64}$'),
  user_id uuid unique,
  invited_at timestamptz not null default now(),
  revoked_at timestamptz
);
alter table dashboard_users enable row level security;

-- Signature and expiry of the session were checked by the Data API. This adds: the invited person, not revoked, not signed out.
create function dashboard_allowed() returns boolean language plpgsql stable security definer set search_path = aky, pg_temp as $$
declare c jsonb := nullif(current_setting('request.jwt.claims', true), '')::jsonb; ok boolean;
begin
  if c is null or c->>'role' is distinct from 'authenticated' then return false; end if;
  if not exists (select 1 from dashboard_users where user_id::text = c->>'sub' and revoked_at is null) then return false; end if;
  if to_regclass('auth.sessions') is null then return false; end if;
  execute 'select exists (select 1 from auth.sessions where id::text = $1 and user_id::text = $2)' into ok using c->>'session_id', c->>'sub';
  return ok;
end $$;

create function only_invited_users() returns trigger language plpgsql security definer set search_path = aky, pg_temp as $$
begin
  if not exists (select 1 from dashboard_users where email_hash = encode(sha256(convert_to(lower(coalesce(new.email, '')), 'UTF8')), 'hex')
      and user_id is null and revoked_at is null) then
    raise exception 'SIGNUP_CLOSED';
  end if;
  return new;
end $$;

-- 2. What the dashboard needs and no table kept yet: when a source changed its state, and which workflow a motor belongs to.
create table source_events (
  id bigint generated always as identity primary key,
  kind text not null check (kind in ('SOURCE','CAREER_PAGE')),
  ref text not null,
  status text not null,
  code text not null default '',
  occurred_at timestamptz not null default now()
);
create index source_event_ref on source_events (kind, ref, id desc);
alter table source_events enable row level security;
insert into source_events (kind, ref, status, code, occurred_at)
  select 'CAREER_PAGE', catalog_id, page_status, reason, checked_at from career_checks;
insert into source_events (kind, ref, status, code, occurred_at)
  select 'SOURCE', id, health, coalesce(last_error_code, ''), coalesce(last_success, now()) from sources where health <> 'UNKNOWN';
create function note_source_event() returns trigger language plpgsql security definer set search_path = aky, pg_temp as $$
begin
  if tg_table_name = 'sources' then
    if tg_op = 'UPDATE' and (new.health, new.last_error_code) is not distinct from (old.health, old.last_error_code) then return null; end if;
    if new.health <> 'UNKNOWN' then insert into source_events (kind, ref, status, code) values ('SOURCE', new.id, new.health, coalesce(new.last_error_code, '')); end if;
  else
    if tg_op = 'UPDATE' and (new.page_status, new.reason) is not distinct from (old.page_status, old.reason) then return null; end if;
    insert into source_events (kind, ref, status, code) values ('CAREER_PAGE', new.catalog_id, new.page_status, new.reason);
  end if;
  return null;
end $$;
create trigger note_source_event after insert or update on sources for each row execute function note_source_event();
create trigger note_source_event after insert or update on career_checks for each row execute function note_source_event();

-- Shown, not used: the engine keeps its own copy in state/motors.py and a test compares the two.
alter table motors add column workflow text, add column default_per_run int;
update motors m set workflow = v.w, default_per_run = v.n from (values ('discovery','discover',800), ('career_pages','discover',6), ('scoring','process',null),
  ('cv','process',15), ('api_submission','process',10), ('browser',null,50), ('outreach','outreach',null), ('inbox','inbox',null),
  ('cleanup','process',100), ('audit','watchdog',null)) v(name, w, n) where v.name = m.name;

create function next_slot(p_workflow text, p_at timestamptz default now()) returns timestamptz language sql stable set search_path = aky as $$
  select min(s) from schedule_config c, generate_series(0, 7) d, unnest(c.hours) h,
    lateral (select ((date_trunc('day', p_at at time zone 'UTC') + make_interval(days => d)) + make_interval(hours => h, mins => c.minute)) at time zone 'UTC' as s) x
  where c.workflow = p_workflow and c.enabled and s > p_at and extract(dow from s at time zone 'UTC')::int = any(c.days)
$$;

-- 3. The views of the dashboard. Each one is a plain read. REAL and SIMULATED never share a number.
-- The newest score of every posting.
create function panel_score() returns table (job_id bigint, duplicate_of bigint, score int) language sql stable set search_path = aky as $$
  select distinct on (s.job_id) s.job_id, j.duplicate_of, s.total_score from job_scores s join job_postings j on j.id = s.job_id order by s.job_id, s.evaluated_at desc, s.id desc
$$;

create function panel_packs(p_job bigint) returns jsonb language sql stable set search_path = aky as $$
  select coalesce(jsonb_agg(jsonb_build_object('id', k.variant_id, 'job_id', k.job_id, 'company', c.legal_name, 'title', j.title, 'version', k.version, 'master', k.master,
    'created_at', k.created_at, 'world', k.world, 'archive', k.archive_state, 'archived_at', k.archived_at, 'policy', k.policy, 'protected_by', k.protected_by,
    'held', k.held_by is not null, 'delete_state', k.delete_state, 'due_at', k.due_at, 'deleted_at', k.deleted_at, 'bytes', k.bytes_stored,
    'can_be_made_again', k.can_be_made_again, 'files', (select coalesce(jsonb_agg(jsonb_build_object('kind', f.kind, 'path', f.path, 'bytes', f.bytes,
      'there', f.deleted_at is null and f.missing_since is null) order by f.kind desc), '[]') from cv_files f where f.variant_id = k.variant_id)) order by k.created_at desc), '[]')
  from cv_packs k join job_postings j on j.id = k.job_id join companies c on c.id = j.company_id where p_job is null or k.job_id = p_job
$$;

create function panel_overview() returns jsonb language sql stable set search_path = aky as $$
select jsonb_build_object(
  'mode', (select jsonb_build_object('global_state', s.global_state, 'bridge_mode', s.bridge_mode, 'scheduler', s.scheduler_enabled,
      'last_run_dry', (select dry_run from workflow_runs order by id desc limit 1),
      'real_runs', (select count(*) from workflow_runs where not dry_run)) from automation_state s),
  'jobs', (select jsonb_build_object('total', count(*), 'new', count(*) filter (where first_seen_at > now() - interval '24 hours'),
      'out', count(*) filter (where status = 'FILTERED_OUT'), 'fit', count(*) filter (where status = 'SHORTLISTED'),
      'review', count(*) filter (where status = 'REVIEW_REQUIRED'), 'closed', count(*) filter (where status = 'CLOSED'),
      'waiting', count(*) filter (where status in ('DISCOVERED','NORMALIZED','SCORED'))) from job_postings where duplicate_of is null and status <> 'DUPLICATE'),
  'worlds', (select jsonb_object_agg(case when w.dry then 'SIMULATED' else 'REAL' end, jsonb_build_object(
      'ready', (select count(*) from applications a join job_postings j on j.id = a.job_id join cv_variants v on v.id = a.cv_variant_id
        where a.dry_run = w.dry and a.state in ('DOCUMENTS_READY','SUBMIT_READY','MANUAL_ONLY') and v.passed and v.job_revision = j.revision
          and j.status <> 'CLOSED' and j.duplicate_of is null and not exists (select 1 from job_leases l where l.job_id = j.id and l.dry_run = w.dry and l.state = 'UNCERTAIN')),
      'confirmed', (select count(*) from applications a where a.dry_run = w.dry and a.state = 'APPLIED_CONFIRMED'),
      'unverified', (select count(*) from applications a where a.dry_run = w.dry and (a.state in ('SUBMITTED_UNVERIFIED','SUBMITTING')
        or exists (select 1 from job_leases l where l.job_id = a.job_id and l.dry_run = w.dry and l.state = 'UNCERTAIN'))),
      'actions', (select count(*) from manual_actions m where m.dry_run = w.dry and m.resolved_at is null),
      'mails', (select count(*) from outreach o where o.dry_run = w.dry and o.sent_at is not null),
      'replies', (select count(*) from inbox_events i where i.dry_run = w.dry and i.classification in ('REPLY','INTERVIEW','REJECTION','OPT_OUT')),
      'interviews', (select count(*) from inbox_events i where i.dry_run = w.dry and i.classification = 'INTERVIEW')))
      from (values (true), (false)) w(dry)),
  'cv', (select to_jsonb(t) from cv_lifecycle_totals t),
  'last_ok', (select jsonb_build_object('workflow', workflow, 'at', finished_at, 'dry_run', dry_run) from workflow_runs where exit_status = 'OK' order by finished_at desc limit 1),
  'runs', (select coalesce(jsonb_agg(x), '[]') from (select distinct on (workflow) workflow, started_at, finished_at, exit_status, dry_run, github_run_id,
      next_slot(workflow) as next_at from workflow_runs order by workflow, id desc) x),
  'health', (select jsonb_build_object('at', finished_at, 'problems', coalesce(counts->'problems', '[]')) from motor_runs where motor = 'audit' and outcome = 'OK' order by id desc limit 1),
  'days', (select jsonb_agg(jsonb_build_object('day', d::date, 'found', (select count(*) from job_postings j where j.duplicate_of is null and j.status <> 'DUPLICATE'
        and j.first_seen_at >= d at time zone 'Europe/Istanbul' and j.first_seen_at < (d + interval '1 day') at time zone 'Europe/Istanbul')) order by d)
      from generate_series((now() at time zone 'Europe/Istanbul')::date - interval '13 days', (now() at time zone 'Europe/Istanbul')::date, interval '1 day') d),
  'scores', (select jsonb_agg(jsonb_build_object('from', b * 10, 'n', (select count(*) from panel_score() p where p.duplicate_of is null and p.score > 0
        and least(p.score / 10, 9) = b)) order by b) from generate_series(0, 9) b))
$$;

create function panel_jobs(p jsonb) returns jsonb language sql stable set search_path = aky as $$
with rows as (
  select j.id, c.legal_name as company, j.title, j.location, j.status, j.source_id as source, j.url, j.published_at, j.first_seen_at, s.score,
    a.channel, a.state as application, case when a.id is null then null when a.dry_run then 'SIMULATED' else 'REAL' end as world,
    exists (select 1 from cv_variants v where v.job_id = j.id and v.passed) as has_cv,
    exists (select 1 from manual_actions m where m.job_id = j.id and m.resolved_at is null) as waiting
  from job_postings j join companies c on c.id = j.company_id left join panel_score() s on s.job_id = j.id
  left join lateral (select * from applications x where x.job_id = j.id order by x.dry_run, x.id desc limit 1) a on true
  where j.duplicate_of is null and j.status <> 'DUPLICATE'
), hits as (
  select * from rows where (coalesce(p->>'q', '') = '' or strpos(lower(company || ' ' || title), lower(p->>'q')) > 0)
    and (coalesce(p->>'status', '') = '' or status = p->>'status') and (coalesce(p->>'source', '') = '' or source = p->>'source')
    and (coalesce(p->>'channel', '') = '' or channel = p->>'channel') and (coalesce(p->>'application', '') = '' or application = p->>'application')
    and (coalesce(p->>'world', '') = '' or world = p->>'world')
    and (coalesce(p->>'min', '') = '' or score >= (p->>'min')::int) and (coalesce(p->>'days', '') = '' or first_seen_at > now() - make_interval(days => (p->>'days')::int))
), page as (
  select * from hits order by case when p->>'sort' = 'new' then extract(epoch from first_seen_at) else coalesce(score, -1) end desc, id desc
    limit 25 offset greatest(0, least(100000, coalesce((p->>'offset')::int, 0)))
)
select jsonb_build_object('total', (select count(*) from hits), 'rows', (select coalesce(jsonb_agg(page), '[]') from page),
  'sources', (select coalesce(jsonb_agg(distinct source), '[]') from rows))
$$;

create function panel_job(p_id bigint) returns jsonb language sql stable set search_path = aky as $$
select to_jsonb(x) from (select j.id, c.legal_name as company, j.title, j.location, j.workplace_type, j.status, j.source_id as source, j.url, j.apply_url,
    j.published_at, j.first_seen_at, j.last_seen, length(coalesce(j.description, '')) as text_length,
  (select jsonb_build_object('total', total_score, 'parts', dimensions, 'family', role_family, 'rejected', rejection_reasons, 'flags', flags, 'at', evaluated_at)
    from job_scores s where s.job_id = j.id order by evaluated_at desc, id desc limit 1) as score,
  (select coalesce(jsonb_agg(jsonb_build_object('id', a.id, 'world', case when a.dry_run then 'SIMULATED' else 'REAL' end, 'state', a.state, 'channel', a.channel,
    'reason', a.channel_reason, 'submitted_at', a.submitted_at, 'confirmed_by', a.confirmation_source, 'updated_at', a.updated_at) order by a.dry_run, a.id), '[]')
    from applications a where a.job_id = j.id) as applications,
  (select coalesce(jsonb_agg(jsonb_build_object('reason', m.reason, 'world', case when m.dry_run then 'SIMULATED' else 'REAL' end, 'text', m.instructions,
    'priority', m.priority, 'task', m.todoist_task_id, 'created_at', m.created_at, 'resolved_at', m.resolved_at) order by m.id desc), '[]')
    from manual_actions m where m.job_id = j.id) as actions,
  (select coalesce(jsonb_agg(q.question order by q.id), '[]') from form_questions q join applications a on a.id = q.application_id
    where a.job_id = j.id and q.answered_at is null) as questions,
  (select coalesce(jsonb_agg(jsonb_build_object('last_error', o.last_error_code, 'action', o.action, 'state', o.state, 'at', o.updated_at) order by o.id desc), '[]')
    from outbox o where o.last_error_code is not null and o.state <> 'DONE' and o.action = 'submit' and o.entity_id in (select a.id::text from applications a where a.job_id = j.id)) as errors,
  (select coalesce(jsonb_agg(h order by h.event_id desc), '[]') from (select l.event_id, l.occurred_at as at, l.entity_type as entity, l.event_code as code, l.actor,
      l.safe_metadata as meta from audit_log l where (l.entity_type = 'job_postings' and l.entity_id = j.id::text)
      or (l.entity_type = 'applications' and l.entity_id in (select a.id::text from applications a where a.job_id = j.id))
      or (l.entity_type = 'cv_variants' and l.entity_id in (select v.id::text from cv_variants v where v.job_id = j.id))
    order by l.event_id desc limit 40) h) as history,
  panel_packs(j.id) as packs
  from job_postings j join companies c on c.id = j.company_id where j.id = p_id) x
$$;

-- A register entry belongs to a company of a posting by the link that was set, or by the name, as in cv_by_email_refused().
create function panel_companies(p_id text) returns jsonb language sql stable set search_path = aky as $$
with m as (
  select r.catalog_id, c.id as company_id from company_registry r join companies c on r.hiring_company_id = c.id or c.name_key = r.match_key or c.name_key like r.match_key || ' %'
), n as (
  select m.catalog_id, count(distinct j.id) as jobs, count(distinct j.id) filter (where j.status = 'SHORTLISTED') as fit,
    count(distinct a.id) filter (where not a.dry_run and a.state = 'APPLIED_CONFIRMED') as applied_real, count(distinct a.id) filter (where a.dry_run and a.state = 'APPLIED_CONFIRMED') as applied_simulated
  from m join job_postings j on j.company_id = m.company_id and j.duplicate_of is null and j.status <> 'DUPLICATE' left join applications a on a.job_id = j.id group by 1
)
select coalesce(jsonb_agg(x order by x.priority, x.name), '[]') from (
  select r.catalog_id as id, r.name, r.priority, r.record->>'sector' as sector, r.email_policy,
    coalesce(nullif(k.careers_url, ''), nullif(r.evidence->>'careers_url', ''), nullif(r.evidence->>'jobs_url', ''), nullif(r.record->>'career_entry_candidate', '')) as careers_url,
    coalesce(k.page_status, r.source_status) as access, coalesce(k.reason, r.evidence->>'reason', '') as reason,
    coalesce(k.checked_at, r.checked_at) as checked_at,
    greatest(case when k.page_status = 'OK' then k.checked_at end, case when r.source_status in ('OK','NO_JOBS') then r.checked_at end) as last_ok,
    coalesce(n.jobs, 0) as jobs, coalesce(n.fit, 0) as fit, coalesce(n.applied_real, 0) as applied_real, coalesce(n.applied_simulated, 0) as applied_simulated,
    (select count(*) from source_events e where e.kind = 'CAREER_PAGE' and e.ref = r.catalog_id and e.status <> 'OK') as errors,
    case when p_id is not null then (select coalesce(jsonb_agg(jsonb_build_object('at', e.occurred_at, 'status', e.status, 'code', e.code) order by e.id desc), '[]')
      from source_events e where e.kind = 'CAREER_PAGE' and e.ref = r.catalog_id) end as history
  from company_registry r left join career_checks k on k.catalog_id = r.catalog_id left join n on n.catalog_id = r.catalog_id where p_id is null or r.catalog_id = p_id) x
$$;
create function panel_sources() returns jsonb language sql stable set search_path = aky as $$
  select coalesce(jsonb_agg(x order by x.jobs desc, x.id), '[]') from (select s.id, s.type, s.health, coalesce(s.last_error_code, '') as code, s.last_success,
    (select count(*) from job_postings j where j.source_id = s.id and j.duplicate_of is null) as jobs,
    (select coalesce(jsonb_agg(jsonb_build_object('at', e.occurred_at, 'status', e.status, 'code', e.code) order by e.id desc), '[]')
      from (select * from source_events e where e.kind = 'SOURCE' and e.ref = s.id order by e.id desc limit 5) e) as history
    from sources s where s.permitted) x
$$;

-- Items and errors of one motor run, out of the counts that the motor wrote.
create function motor_figures(p_motor text, c jsonb, out items bigint, out errors bigint) language sql immutable as $$
  select case p_motor
      when 'discovery' then (c->>'fetched')::bigint
      when 'career_pages' then coalesce((c#>>'{boards,fetched}')::bigint, 0) + coalesce((c#>>'{pages,looked}')::bigint, 0)
      when 'scoring' then (select sum(value::bigint) from jsonb_each_text(case when jsonb_typeof(c->'score') = 'object' then c->'score' else '{}' end))
      when 'cv' then coalesce((c->>'cv_built')::bigint, 0) + coalesce((c->>'cv_failed')::bigint, 0) + coalesce((c->>'errors')::bigint, 0)
      when 'api_submission' then coalesce((c->>'confirmed')::bigint, 0) + coalesce((c->>'blocked')::bigint, 0) + coalesce((c->>'uncertain')::bigint, 0)
      when 'browser' then (select sum(value::bigint) from jsonb_each_text(case when jsonb_typeof(c->'simulated') = 'object' then c->'simulated' else '{}' end))
      when 'outreach' then coalesce((c#>>'{prepare,drafted}')::bigint, 0) + coalesce((c#>>'{send,sent}')::bigint, 0)
      when 'inbox' then coalesce((c->>'processed')::bigint, 0) + coalesce((c->>'alert_mails')::bigint, 0)
      when 'cleanup' then (c#>>'{totals,packs_made}')::bigint
      when 'audit' then jsonb_array_length(case when jsonb_typeof(c->'problems') = 'array' then c->'problems' else '[]' end) end,
    case p_motor
      when 'discovery' then (c->>'sources_failed')::bigint
      when 'career_pages' then coalesce((c#>>'{boards,sources_failed}')::bigint, 0) + coalesce((c#>>'{pages,error}')::bigint, 0)
      when 'cv' then coalesce((c->>'cv_failed')::bigint, 0) + coalesce((c->>'errors')::bigint, 0)
      when 'api_submission' then (c->>'uncertain')::bigint
      when 'outreach' then (c#>>'{send,uncertain}')::bigint
      when 'cleanup' then (c#>>'{archive,failed}')::bigint else 0 end
$$;
create function panel_motors() returns jsonb language sql stable set search_path = aky as $$
select jsonb_build_object('motors', (select jsonb_agg(jsonb_build_object('motor', s.motor, 'requested', s.requested, 'effective', s.effective, 'reason', s.reason,
    'limit', coalesce(m.max_per_run, m.default_per_run), 'workflow', m.workflow, 'next_at', case when s.requested = 'ON' and a.global_state = 'RUNNING' and a.scheduler_enabled then next_slot(m.workflow) end,
    'runs_7d', s.runs_7d, 'failed_7d', s.failed_7d, 'last', case when r.id is not null then jsonb_build_object('at', r.started_at, 'dry_run', r.dry_run,
      'seconds', extract(epoch from r.finished_at - r.started_at)::int, 'outcome', r.outcome, 'code', r.code, 'items', f.items, 'errors', coalesce(f.errors, 0) + (r.outcome = 'FAILED')::int) end,
    'last_error', (select jsonb_build_object('at', e.started_at, 'code', case when e.outcome = 'RUNNING' then 'RUN_LOST' else e.code end) from motor_runs e where e.motor = s.motor
      and (e.outcome in ('FAILED','BLOCKED','INTERRUPTED') or e.outcome = 'RUNNING' and e.started_at < now() - interval '3 hours') order by e.id desc limit 1)) order by m.position)
    from motor_status() s join motors m on m.name = s.motor cross join automation_state a
    left join lateral (select * from motor_runs x where x.motor = s.motor and x.outcome <> 'SKIPPED' order by x.id desc limit 1) r on true
    left join lateral motor_figures(s.motor, r.counts) f on true),
  'batches', (select coalesce(jsonb_agg(b order by b.created_at desc), '[]') from (select b.state, b.created_at, b.finished_at, b.resumed, count(i.job_id) as jobs,
    count(i.job_id) filter (where i.outcome is null) as jobs_left from batches b left join batch_items i on i.batch_id = b.id group by b.id order by b.created_at desc limit 5) b))
$$;

create function panel_cvs() returns jsonb language sql stable set search_path = aky as $$
select jsonb_build_object('totals', (select to_jsonb(t) from cv_lifecycle_totals t), 'packs', panel_packs(null),
  'keep_hours', (select jsonb_object_agg(policy, keep_hours) from cv_retention),
  'storage', (select coalesce(jsonb_agg(x), '[]') from (select distinct on (area) area, files, bytes, measured_at from storage_samples order by area, id desc) x),
  'cleanups', (select coalesce(jsonb_agg(h order by h.id desc), '[]') from (select id, dry_run, started_at, outcome, code, mode, due, deleted from cleanup_history order by id desc limit 10) h))
$$;

create function panel_inbox() returns jsonb language sql stable set search_path = aky as $$
select jsonb_build_object(
  'mails', (select coalesce(jsonb_agg(x order by x.id desc), '[]') from (select o.id, case when o.dry_run then 'SIMULATED' else 'REAL' end as world, c.legal_name as company, j.title, a.job_id,
      p.person_name as person, p.role, o.subject, o.outreach_kind as kind, o.state, o.sent_at, o.created_at from outreach o join applications a on a.id = o.application_id
      join job_postings j on j.id = a.job_id join contacts p on p.id = o.contact_id join companies c on c.id = p.company_id order by o.id desc limit 50) x),
  'replies', (select coalesce(jsonb_agg(x order by x.id desc), '[]') from (select i.id, case when i.dry_run then 'SIMULATED' else 'REAL' end as world, i.classification as kind, i.processed_at as at,
      c.legal_name as company, j.title, a.job_id from inbox_events i left join outreach o on o.id = i.related_outreach_id left join applications a on a.id = o.application_id
      left join job_postings j on j.id = a.job_id left join companies c on c.id = j.company_id
      where i.classification in ('REPLY','INTERVIEW','REJECTION','OPT_OUT','AUTO_REPLY','BOUNCE','APPLICATION_RECEIPT') order by i.id desc limit 50) x),
  'mail_count', (select coalesce(jsonb_object_agg(classification, n), '{}') from (select classification, count(*) as n from inbox_events group by 1) x),
  'actions', (select coalesce(jsonb_agg(x order by x.world, x.priority, x.id), '[]') from (select m.id, case when m.dry_run then 'SIMULATED' else 'REAL' end as world, m.reason, m.priority,
      m.instructions as text, m.original_url as url, m.todoist_task_id as task, m.created_at, m.job_id, c.legal_name as company, j.title, a.channel_reason
      from manual_actions m left join job_postings j on j.id = m.job_id left join companies c on c.id = j.company_id left join applications a on a.id = m.application_id
      where m.resolved_at is null order by m.dry_run, m.priority, m.id limit 100) x),
  'answers', (select coalesce(jsonb_agg(key order by key), '[]') from answer_keys where state = 'ASK_OWNER'),
  'questions', (select coalesce(jsonb_agg(jsonb_build_object('question', q.question, 'job_id', a.job_id, 'at', q.asked_at) order by q.id desc), '[]')
      from form_questions q join applications a on a.id = q.application_id where q.answered_at is null),
  'walls', (select coalesce(jsonb_agg(x order by x.world, x.n desc), '[]') from (select case when dry_run then 'SIMULATED' else 'REAL' end as world, channel_reason as reason, count(*) as n
      from applications where channel = 'MANUAL' and channel_reason <> 'NOT_CLASSIFIED' and state <> 'CLOSED' group by 1, 2) x),
  'uncertain', (select coalesce(jsonb_agg(x order by x.world, x.id), '[]') from (select a.id, a.job_id, case when a.dry_run then 'SIMULATED' else 'REAL' end as world, c.legal_name as company, j.title, a.state, a.updated_at as at
      from applications a join job_postings j on j.id = a.job_id join companies c on c.id = a.company_id where a.state in ('SUBMITTED_UNVERIFIED','SUBMITTING')
        or exists (select 1 from job_leases l where l.job_id = a.job_id and l.dry_run = a.dry_run and l.state = 'UNCERTAIN')) x))
$$;

-- 4. The door. A new view is one more line here; an action would become a function of its own with its own right, never part of this one.
-- STABLE: PostgreSQL refuses every write inside it, and its owner has no right to write anyway.
create function public.aky_dashboard(p_view text, p_args jsonb default '{}') returns jsonb
language plpgsql stable security definer set search_path = aky, pg_temp set jit = off as $$
begin
  if not dashboard_allowed() then raise exception using errcode = '42501', message = 'NOT_ALLOWED'; end if;
  if p_view is null or p_view not in ('overview','jobs','job','companies','company','motors','cvs','inbox') then
    raise exception using errcode = '22023', message = 'UNKNOWN_VIEW';
  end if;
  return jsonb_build_object('at', now(), 'data', case p_view
    when 'overview' then panel_overview()
    when 'jobs' then panel_jobs(p_args)
    when 'job' then panel_job((p_args->>'id')::bigint)
    when 'companies' then jsonb_build_object('companies', panel_companies(null), 'sources', panel_sources())
    when 'company' then panel_companies(coalesce(p_args->>'id', ''))->0
    when 'motors' then panel_motors()
    when 'cvs' then panel_cvs()
    when 'inbox' then panel_inbox()
    end);
end $$;

-- 5. Rights. The role reads named tables only; people's addresses, letter texts, tokens and service secrets are not among them.
do $$
declare t text; r text;
begin
  if not exists (select 1 from pg_roles where rolname = 'aky_dashboard') then create role aky_dashboard nologin; end if;
  execute format('grant aky_dashboard to %I', current_user);
  grant usage on schema aky to aky_dashboard;
  foreach t in array array['companies','sources','job_postings','job_scores','applications','inbox_events','manual_actions','workflow_runs','automation_state',
      'audit_log','company_registry','career_checks','schedule_config','motors','motor_runs','answer_keys','form_questions','batches','batch_items','job_leases','outbox',
      'cv_variants','cv_files','cv_archives','cv_retention','storage_samples','source_events','cv_packs','cv_lifecycle_totals','cleanup_history'] loop
    execute format('grant select on aky.%I to aky_dashboard', t);
  end loop;
  grant select (id, company_id, person_name, role) on contacts to aky_dashboard;
  grant select (id, application_id, contact_id, outreach_kind, dry_run, subject, state, sent_at, created_at) on outreach to aky_dashboard;
  foreach t in array array['companies','sources','job_postings','job_scores','applications','inbox_events','manual_actions','workflow_runs','automation_state',
      'audit_log','company_registry','career_checks','schedule_config','motors','motor_runs','answer_keys','form_questions','batches','batch_items','job_leases','outbox',
      'cv_variants','cv_files','cv_archives','cv_retention','storage_samples','source_events','contacts','outreach'] loop
    execute format('create policy dashboard_read on aky.%I for select to aky_dashboard using ((select aky.dashboard_allowed()))', t);
  end loop;

  revoke all on function public.aky_dashboard(text, jsonb), dashboard_allowed(), only_invited_users(), note_source_event(), next_slot(text, timestamptz), panel_overview(), panel_score(),
    panel_jobs(jsonb), panel_job(bigint), panel_packs(bigint), panel_companies(text), panel_sources(), motor_figures(text, jsonb), panel_motors(), panel_cvs(), panel_inbox() from public;
  grant execute on function dashboard_allowed(), next_slot(text, timestamptz), panel_overview(), panel_score(), panel_jobs(jsonb), panel_job(bigint), panel_packs(bigint),
    panel_companies(text), panel_sources(), motor_figures(text, jsonb), panel_motors(), panel_cvs(), panel_inbox(), motor_status() to aky_dashboard;
  foreach r in array array['anon','service_role'] loop  -- the hosted project gives new functions of `public` to all three by itself
    if exists (select 1 from pg_roles where rolname = r) then execute format('revoke all on function public.aky_dashboard(text, jsonb) from %I', r); end if;
  end loop;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    grant execute on function public.aky_dashboard(text, jsonb) to authenticated;
    grant execute on function dashboard_allowed() to authenticated;  -- for the file rule below; the schema itself stays closed
  end if;
  grant create on schema public to aky_dashboard;
  alter function public.aky_dashboard(text, jsonb) owner to aky_dashboard;
  revoke create on schema public from aky_dashboard;

  -- Hosted project only: the account lock and the right to open a generated CV. The master CV, the profile and the backups are outside the pattern.
  if to_regclass('auth.users') is not null then
    execute 'select exists (select 1 from auth.users)::text' into r;
    if r = 'false' then  -- with other people's accounts in the project the lock would hit them; `dashboard check` reports it
      create trigger aky_only_invited before insert on auth.users for each row execute function aky.only_invited_users();
    end if;
  end if;
  if to_regclass('storage.objects') is not null then
    create policy aky_dashboard_cv on storage.objects for select to authenticated
      using (bucket_id = 'aky-private' and name ~ '^jobs/[0-9]+/v[0-9]+/[A-Za-z0-9_]+\.(pdf|docx)$' and (select aky.dashboard_allowed()));
  end if;
end $$;
notify pgrst, 'reload schema';
