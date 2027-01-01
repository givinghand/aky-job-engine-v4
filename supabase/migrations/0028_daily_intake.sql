-- Daily intake from the owner's research assistant (schema aky.discovery.v1), by Gmail or by the panel, and the daily
-- list of what is ready to apply to. The import itself stays the one of 0026: it is renamed and wrapped, not rewritten.
-- Adds: two small tables, the search time of the inbox and process runs, a link match for the extension, the list of the
-- day. Nothing is sent and nothing is deleted by this migration. Undo: supabase/rollback/0028_daily_intake.sql
set search_path = aky;

-- One row per delivered batch. A batch that comes twice adds no posting twice (the items are matched by their links).
create table discovery_batches (
  batch_id text primary key check (length(batch_id) between 1 and 100),
  via text not null check (via in ('gmail','panel')),
  source_agent text not null default '',
  scanned_at text not null default '',
  window_hours int,
  total int not null default 0, new int not null default 0, duplicate int not null default 0, updated int not null default 0,
  needs_text int not null default 0, invalid int not null default 0, expired int not null default 0,
  received_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
-- Each mail of the channel is looked at once, also the refused one.
create table discovery_mail (
  message_id text primary key,
  code text not null,
  batch_id text,
  received_at timestamptz not null default now()
);
-- The one notice a day that the list is ready, and whether the owner wants it.
create table daily_notices (
  day date primary key,
  state text not null check (state in ('SENDING','SENT','UNCERTAIN')),
  jobs int not null,
  updated_at timestamptz not null default now()
);
create table daily_settings (one boolean primary key default true check (one), notify boolean not null default true);
insert into daily_settings default values;
alter table discovery_batches enable row level security;
alter table discovery_mail enable row level security;
alter table daily_notices enable row level security;
alter table daily_settings enable row level security;

create function import_when(v text) returns timestamptz language plpgsql stable set search_path = aky as $$
begin return nullif(v, '')::timestamptz; exception when others then return null; end $$;

alter function owner_import(jsonb) rename to owner_import_items;
create function owner_import(p_args jsonb) returns jsonb language plpgsql set search_path = aky as $$
declare items jsonb := p_args->'items'; item jsonb; mapped jsonb := '[]'; out jsonb; meta jsonb; expired int := 0; req text; body text;
  url_ text; apply_ text; batch text;
begin
  if jsonb_typeof(items) is distinct from 'array' then raise exception 'BAD_IMPORT'; end if;
  meta := case when jsonb_typeof(p_args->'batch') = 'object' then p_args->'batch' else '{}'::jsonb end;
  if coalesce(meta->>'schema_version', 'aky.discovery.v1') <> 'aky.discovery.v1' then raise exception 'BAD_SCHEMA'; end if;
  for item in select value from jsonb_array_elements(items) loop
    if jsonb_typeof(item) = 'object' then
      if import_when(import_field(item, 'closing_at')) < date_trunc('day', now()) then expired := expired + 1; continue; end if;
      -- what the posting demands; what it only prefers stays apart, the scoring reads the two differently
      req := concat_ws(E'\n', nullif(import_field(item, 'mandatory_qualifications'), ''),
        'Education: ' || nullif(import_field(item, 'education_requirements'), ''),
        'Experience: ' || nullif(import_field(item, 'experience_requirements'), ''),
        'Software: ' || nullif(import_field(item, 'software_requirements'), ''),
        'Languages: ' || nullif(import_field(item, 'language_requirements'), ''),
        'Certifications: ' || nullif(import_field(item, 'certifications'), ''));
      if req <> '' then item := item || jsonb_build_object('mandatory_qualifications', req); end if;
      -- only what the employer states is a salary; what candidates expect is a statistic and is dropped
      item := item - 'candidate_salary_expectation_stat';
      if import_field(item, 'employer_salary') <> '' then item := item || jsonb_build_object('salary_info', import_field(item, 'employer_salary')); end if;
      body := import_field(item, 'full_text', 'job_description', 'description');
      if body = '' then
        body := import_field(item, 'responsibilities');
        if body <> '' then item := item || jsonb_build_object('full_text', body); end if;
      end if;
    end if;
    mapped := mapped || jsonb_build_array(item);
  end loop;

  if jsonb_array_length(mapped) = 0 and expired > 0 then
    out := jsonb_build_object('state', 'IMPORTED', 'total', 0, 'new', 0, 'duplicate', 0, 'updated', 0, 'needs_text', 0, 'invalid', 0,
      'queued', 0, 'errors', '[]'::jsonb, 'run', 'NOT_ASKED');
  else
    out := owner_import_items(jsonb_set(p_args, '{items}', mapped));
  end if;

  -- the form to apply on can be another page than the posting
  for item in select value from jsonb_array_elements(mapped) loop
    if jsonb_typeof(item) <> 'object' then continue; end if;
    url_ := substring(import_field(item, 'url', 'original_url', 'job_url', 'link') from 'https://[^[:space:]<>"]+');
    apply_ := substring(import_field(item, 'apply_url') from '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:[/?#][^[:space:]<>"]*)?$');
    if url_ is not null and apply_ is not null and apply_ <> url_ and length(apply_) <= 2000 then
      update intake_inbox set details = details || jsonb_build_object('apply_url', apply_)
        where processed_at is null and details->>'key' = import_key(url_);
    end if;
  end loop;

  batch := left(trim(coalesce(meta->>'batch_id', '')), 100);
  if batch <> '' then
    insert into discovery_batches as d (batch_id, via, source_agent, scanned_at, window_hours, total, new, duplicate, updated, needs_text, invalid, expired)
      values (batch, case when meta->>'via' = 'gmail' then 'gmail' else 'panel' end, left(coalesce(meta->>'source_agent', ''), 100),
        left(coalesce(meta->>'scanned_at', ''), 40), case when meta->>'window_hours' ~ '^[0-9]{1,4}$' then (meta->>'window_hours')::int end,
        (out->>'total')::int + expired, (out->>'new')::int, (out->>'duplicate')::int, (out->>'updated')::int, (out->>'needs_text')::int,
        (out->>'invalid')::int + case when coalesce(p_args->>'offset', '0') = '0' and meta->>'skipped' ~ '^[0-9]{1,4}$' then (meta->>'skipped')::int else 0 end,
        expired)
      on conflict (batch_id) do update set total = d.total + excluded.total, new = d.new + excluded.new, duplicate = d.duplicate + excluded.duplicate,
        updated = d.updated + excluded.updated, needs_text = d.needs_text + excluded.needs_text, invalid = d.invalid + excluded.invalid,
        expired = d.expired + excluded.expired, updated_at = now()
      -- the same batch handed in again from its start is counted anew, not added on top
      where coalesce(p_args->>'offset', '0') <> '0';
    if coalesce(p_args->>'offset', '0') = '0' then
      update discovery_batches set updated_at = now() where batch_id = batch;
    end if;
  end if;
  return out || jsonb_build_object('expired', expired, 'total', (out->>'total')::int + expired);
end $$;

-- The panel page of the day: every posting with documents or an application, best and newest first.
create function public.aky_daily(p_args jsonb default '{}') returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare out jsonb;
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  if jsonb_typeof(p_args->'notify') = 'boolean' then
    update daily_settings set notify = (p_args->>'notify')::boolean;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('daily_settings', '1', 'DAILY_NOTICE_SWITCH', jsonb_build_object('notify', p_args->'notify'), 'owner');
  end if;
  with rows_ as (
    select a.job_id, a.title, a.company, a.location, a.source, a.source_url, a.apply_url, a.score, a.salary_expectation, a.preparation_status,
      a.cv_revision, a.documents_ready, a.drafts_ready, a.application_status, a.followup, a.reply, a.first_seen_at, j.published_at,
      s.dimensions as dimensions, coalesce(to_jsonb(s.flags), '[]') as flags, v.storage_keys->>'cv_pdf' as cv_path, v.storage_keys->>'cover_pdf' as cover_path,
      a.family, coalesce(a.first_seen_at > now() - interval '24 hours', false) as is_new
    from assisted_jobs() a join job_postings j on j.id = a.job_id
    left join lateral (select * from job_scores x where x.job_id = a.job_id order by evaluated_at desc, id desc limit 1) s on true
    left join lateral (select * from cv_variants x where x.job_id = a.job_id and x.passed and x.files_deleted_at is null and x.storage_keys <> '{}'
      order by version desc limit 1) v on true
    where a.application_status <> 'SKIPPED' and (a.application_status <> 'NOT_APPLIED' or j.status <> 'CLOSED')
    order by (a.application_status = 'NOT_APPLIED') desc, a.documents_ready desc, is_new desc, (a.location ~* 'stanbul') desc, a.score desc nulls last, a.job_id desc
    limit 300
  )
  select jsonb_build_object('items', coalesce(jsonb_agg(rows_), '[]'),
    'notify', (select notify from daily_settings),
    'gmail_batch', (select to_jsonb(b) from discovery_batches b where via = 'gmail' order by updated_at desc limit 1),
    'panel_batch', (select to_jsonb(b) from discovery_batches b where via = 'panel' order by updated_at desc limit 1),
    'refused', (select jsonb_build_object('code', code, 'at', received_at) from discovery_mail where code <> 'OK' order by received_at desc limit 1))
  into out from rows_;
  return out;
end $$;

-- A link the extension sees is matched the way the import matches two links: tracking words and slugs do not matter.
create function job_by_link(p_url text) returns bigint language sql stable set search_path = aky as $$
  select coalesce(duplicate_of, id) from job_postings
  where p_url ~ '^https://' and (url = p_url or apply_url = p_url or import_key(url) = import_key(p_url) or import_key(apply_url) = import_key(p_url))
  order by (duplicate_of is null) desc, id limit 1
$$;

do $$ declare def text; old_ text; begin
  def := pg_get_functiondef('public.aky_assistant(text,text,jsonb)'::regprocedure);
  old_ := 'if p_method = ''POST'' and p_path = ''/v4/assistant/intake'' then';
  if strpos(def, old_) = 0 or strpos(def, 'if found then return jsonb_build_object(''status'', 200, ''body'', jsonb_build_object(''state'', ''KNOWN''') = 0 then
    raise exception 'AKY_ASSISTANT_NOT_AS_EXPECTED';
  end if;
  def := replace(def, old_, 'if p_method = ''GET'' and p_path = ''/v4/assistant/match'' then
    return jsonb_build_object(''status'', 200, ''body'', jsonb_build_object(''job_id'', job_by_link(b->>''url'')));
  end if;

  ' || old_);
  def := replace(def, 'if found then return jsonb_build_object(''status'', 200, ''body'', jsonb_build_object(''state'', ''KNOWN''',
    'if not found then n := job_by_link(x); end if;
    if n is not null then return jsonb_build_object(''status'', 200, ''body'', jsonb_build_object(''state'', ''KNOWN''');
  execute def;
end $$;

-- After 06:00 Istanbul the inbox is read several times before noon, and one more preparation runs before it.
update schedule_config set hours = '{3,4,6,7,8,11,16}' where workflow = 'inbox';
update schedule_config set hours = '{4,8,9,14,19}' where workflow = 'process';

revoke all on function import_when(text), owner_import(jsonb), owner_import_items(jsonb), job_by_link(text) from public;
revoke all on function public.aky_daily(jsonb) from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    execute 'grant execute on function public.aky_daily(jsonb) to authenticated';
  end if;
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on function public.aky_daily(jsonb) from anon';
  end if;
end $$;
notify pgrst, 'reload schema';
