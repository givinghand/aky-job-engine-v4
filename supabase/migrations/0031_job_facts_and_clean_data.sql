-- What the panel filters by (work area, industry, level, country, city, dates), one owner-only read of it for every real
-- posting, and the two clean-up steps: simulation and readiness-test records are taken out, and postings that are certainly
-- one and the same are tied together. This file adds and reads only; nothing is removed until `data-clean --apply` runs,
-- after a backup. Real applications are never touched. Undo: supabase/rollback/0031_job_facts_and_clean_data.sql
set search_path = aky;

alter table job_postings add column work_area text, add column work_area_tags text[] not null default '{}',
  add column industry text[] not null default '{}', add column level text, add column country_code text, add column city text,
  add column employment_type text, add column published_raw text, add column published_precision text,
  add column published_observed_at timestamptz, add column facts_version text;
-- set by the clean-up: from then on a run takes simulated records out again and no test posting gets in
alter table automation_state add column production_clean boolean not null default false;

create function test_url(u text) returns boolean language sql immutable as $$
  select coalesce(u ~* '^https?://([a-z0-9-]+\.)*(example\.(com|org|net)|[a-z0-9-]+\.(test|invalid|example))([:/?#]|$)', false)
$$;

create function refuse_test_posting() returns trigger language plpgsql set search_path = aky as $$
begin
  if test_url(new.url) and (select production_clean from automation_state) then return null; end if;
  return new;
end $$;
create trigger refuse_test_posting before insert on job_postings for each row execute function refuse_test_posting();

-- Postings the engine's own tests made: a reserved address that no employer can have, or closed by the readiness test.
create function test_jobs() returns setof bigint language sql stable set search_path = aky as $$
  select j.id from job_postings j
  where (test_url(j.url) or exists (select 1 from audit_log a where a.entity_type = 'job_postings' and a.entity_id = j.id::text
      and a.event_code = 'READINESS_TEST_CLOSED'))
    and not exists (select 1 from applications a where a.job_id = j.id and not a.dry_run and a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED'))
    and not exists (select 1 from assisted_results r where r.job_id = j.id and r.result <> 'SKIPPED')
$$;

-- Counts of what is simulated, and with p_apply the removal of it. The storage files of the removed CV packs come back in
-- `paths`: the caller deletes them after the commit.
create function purge_simulation(p_apply boolean) returns jsonb language plpgsql set search_path = aky as $$
declare jobs_ bigint[]; apps bigint[]; packs_ bigint[]; mails bigint[]; out jsonb; paths jsonb;
begin
  select coalesce(array_agg(x), '{}') into jobs_ from test_jobs() x;
  select coalesce(array_agg(id), '{}') into apps from applications where dry_run or job_id = any(jobs_);
  select coalesce(array_agg(id), '{}') into packs_ from cv_variants where job_id = any(jobs_);
  select coalesce(array_agg(id), '{}') into mails from outreach where dry_run or application_id = any(apps);
  select coalesce(jsonb_agg(path), '[]') into paths from cv_files where variant_id = any(packs_) and deleted_at is null;
  out := jsonb_build_object(
    'test_postings', cardinality(jobs_),
    'test_companies', (select count(*) from companies c where exists (select 1 from job_postings j where j.company_id = c.id and j.id = any(jobs_))
      and not exists (select 1 from job_postings j where j.company_id = c.id and not j.id = any(jobs_))),
    'simulated_applications', (select count(*) from applications where dry_run),
    'simulated_submissions', (select count(*) from submissions where dry_run),
    'simulated_mails', (select count(*) from outreach where dry_run),
    'simulated_notes', (select count(*) from manual_actions where dry_run),
    'simulated_queue', (select count(*) from outbox where dry_run),
    'simulated_leases', (select count(*) from job_leases where dry_run),
    'simulated_batches', (select count(*) from batches),
    'test_cv_packs', cardinality(packs_));
  if not p_apply then return out; end if;

  delete from inbox_events where related_outreach_id = any(mails);
  delete from assisted_drafts where job_id = any(jobs_) or outreach_id = any(mails);
  delete from outreach where id = any(mails);
  delete from form_questions where application_id = any(apps);
  delete from manual_actions where dry_run or application_id = any(apps) or job_id = any(jobs_);
  delete from submissions where dry_run or application_id = any(apps) or opportunity_id = any(jobs_);
  delete from cv_archives where application_id = any(apps) or variant_id = any(packs_);
  delete from outbox where dry_run;
  delete from job_leases where dry_run or job_id = any(jobs_);
  delete from batch_items where job_id = any(jobs_) or batch_id in (select id from batches);
  delete from batches;
  delete from applications where id = any(apps);
  delete from assisted_results where job_id = any(jobs_);
  delete from cv_files where variant_id = any(packs_);
  delete from cv_variants where id = any(packs_);
  delete from llm_usage where job_id = any(jobs_);
  delete from intake_inbox where job_id = any(jobs_) or test_url(url);
  delete from work_queue where work_type = 'tailor' and entity_id = any(jobs_);
  update job_postings set duplicate_of = null, status = 'NORMALIZED' where duplicate_of = any(jobs_) and not id = any(jobs_);
  update job_postings set possible_duplicate_of = null where possible_duplicate_of = any(jobs_);
  delete from job_postings where id = any(jobs_);
  delete from companies c where c.legal_name ~ '^Readiness Check [0-9a-f]{8}$'
    and not exists (select 1 from job_postings j where j.company_id = c.id) and not exists (select 1 from contacts k where k.company_id = c.id)
    and not exists (select 1 from company_registry r where r.hiring_company_id = c.id);
  if out <> (select jsonb_object_agg(key, 0) from jsonb_object_keys(out) key) then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('job_postings', 'all', 'SIMULATION_REMOVED', out, 'engine');
  end if;
  return out || jsonb_build_object('paths', paths);
end $$;

create function plain_title(t text) returns text language sql immutable as $$
  select trim(regexp_replace(lower(translate(t, 'İIŞĞÜÖÇışğüöç', 'iisguocisguoc')), '[^a-z0-9]+', ' ', 'g'))
$$;

-- Certain duplicates only: one company, one title, and the same posting link or the very same text. The one with a history
-- or documents stays; the other is marked as its duplicate and kept. A posting with a history of its own is never marked.
create function merge_duplicates(p_apply boolean) returns jsonb language plpgsql set search_path = aky as $$
declare r record; n int := 0; history int := 0; ids jsonb := '[]';
begin
  for r in
    with j as (
      select p.id, p.company_id, plain_title(p.title) as t, import_key(p.url) as k, p.canonical_hash as h, plain_title(p.location) as l,
        (exists (select 1 from applications a where a.job_id = p.id and not a.dry_run and a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED'))
          or exists (select 1 from assisted_results x where x.job_id = p.id)) as used,
        exists (select 1 from cv_variants v where v.job_id = p.id and v.passed) as docs,
        length(coalesce(p.description, '')) as chars
      from job_postings p where p.duplicate_of is null and p.status not in ('CLOSED','DUPLICATE') and not test_url(p.url)
    )
    select b.id as id, a.id as keep, b.used from j b join lateral (
      select a.id from j a where a.id <> b.id and a.company_id = b.company_id and a.t = b.t and (a.k = b.k or (a.h = b.h and a.l = b.l))
        and (a.used, a.docs, a.chars, -a.id) > (b.used, b.docs, b.chars, -b.id)
      order by a.used desc, a.docs desc, a.chars desc, a.id limit 1) a on true
    order by b.id
  loop
    if r.used then history := history + 1; continue; end if;
    n := n + 1;
    ids := ids || to_jsonb(r.id);
    if p_apply then
      update job_postings set duplicate_of = r.keep, status = 'DUPLICATE' where id = r.id;
      update job_postings set duplicate_of = r.keep where duplicate_of = r.id;
      insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
        values ('job_postings', r.id::text, 'MERGED_DUPLICATE', jsonb_build_object('kept', r.keep), 'engine');
    end if;
  end loop;
  -- a chain (A kept B, B kept C) ends at the first posting
  if p_apply then
    loop
      update job_postings x set duplicate_of = y.duplicate_of from job_postings y where x.duplicate_of = y.id and y.duplicate_of is not null;
      exit when not found;
    end loop;
  end if;
  return jsonb_build_object('certain', n, 'kept_for_history', history, 'ids', ids);
end $$;

create function status_reason(p_status text, p_rejected text[], p_flags text[], p_text int) returns text language sql immutable as $$
  select case
    when p_status = 'CLOSED' then 'Kapandı: kaynakta artık listelenmiyor'
    when p_status = 'FILTERED_OUT' then case
      when 'SITE_FOCUS' = any(p_rejected) or 'SITE_ROLE' = any(p_rejected) then 'Düşük uyum: saha ağırlıklı'
      when 'QUANTITY_FOCUS' = any(p_rejected) or 'QS_ROLE' = any(p_rejected) then 'Düşük uyum: rutin metraj ağırlıklı'
      when 'OUTSIDE_SEARCH_AREA' = any(p_rejected) then 'Arama alanı dışında'
      when 'UNRELATED_TITLE' = any(p_rejected) or 'UNRELATED_FUNCTION' = any(p_rejected) then 'Düşük uyum: farklı meslek alanı'
      when 'OUT_OF_DOMAIN' = any(p_rejected) then 'Düşük uyum: inşaat ve proje alanı dışında'
      when 'BELOW_SALARY_FLOOR' = any(p_rejected) then 'İlan maaşı beklentinin altında'
      else 'Düşük uyum puanı' end
    when p_status = 'REVIEW_REQUIRED' then case
      when p_text < 400 then 'İnceleme bekliyor: ilan metni eksik'
      when 'SITE_SHARE_UNCLEAR' = any(p_flags) then 'İnceleme bekliyor: saha payı belirsiz'
      when 'LANGUAGE_REQUIREMENT' = any(p_flags) then 'İnceleme bekliyor: başka dil şartı'
      when 'LICENCE_REQUIRED' = any(p_flags) then 'İnceleme bekliyor: lisans veya belge şartı'
      when 'OTHER_DISCIPLINE' = any(p_flags) then 'İnceleme bekliyor: başka mühendislik diploması isteniyor'
      when 'POSSIBLE_DUPLICATE' = any(p_flags) then 'İnceleme bekliyor: olası tekrar ilan'
      when 'UNKNOWN_LOCATION' = any(p_flags) then 'İnceleme bekliyor: lokasyon belirsiz'
      else 'İnceleme bekliyor: sınırda uyum puanı' end
    when p_status = 'SHORTLISTED' then 'Uygun'
    else 'Puanlanmayı bekliyor' end
$$;

-- One row per posting that is not a duplicate. The panel and the audit export read the same rows.
create function job_facts() returns setof jsonb language sql stable set search_path = aky as $$
  select jsonb_build_object(
    'job_id', j.id, 'title', j.title, 'company', c.legal_name, 'status', j.status,
    'status_reason', status_reason(j.status, coalesce(s.rejection_reasons, '{}'), coalesce(s.flags, '{}'), length(coalesce(j.description, ''))),
    'location', j.location, 'country', j.country_code, 'city', j.city,
    'region', case when j.country_code = 'TR' then 'TR' else coalesce(s.dimensions->>'country', case when j.country_code is not null then 'OTHER' end) end,
    'city_side', j.city_side, 'work_model', j.work_model, 'work_area', j.work_area, 'work_area_tags', j.work_area_tags,
    'sectors', j.industry, 'seniority', coalesce(j.level, 'UNKNOWN'), 'employment_type', j.employment_type,
    'published_at', j.published_at, 'published_precision', case when j.published_at is null then 'UNKNOWN' else coalesce(j.published_precision, 'EXACT') end,
    'published_raw', j.published_raw, 'published_observed_at', j.published_observed_at,
    'first_seen_at', j.first_seen_at, 'last_seen_at', j.last_seen, 'last_verified_at', case when j.source_id <> 'manual:owner' then j.last_seen end,
    'source', j.source_id,
    'platform', case when j.url ~* '^https://([a-z0-9-]+\.)*linkedin\.com/' then 'LINKEDIN' when j.url ~* '^https://([a-z0-9-]+\.)*kariyer\.net/' then 'KARIYER'
      when j.url ~* '^https://([a-z0-9-]+\.)*indeed\.com/' then 'INDEED' when j.url ~* '^https://([a-z0-9-]+\.)*glassdoor\.' then 'GLASSDOOR'
      when j.source_id ~ '^(adzuna|jobicy|rss):' then 'AGGREGATOR' when j.source_id ~ '^(greenhouse|lever|ashby|recruitee|personio|workable|teamtailor|smartrecruiters|workday|site):' then 'COMPANY_SITE'
      when j.source_id = 'manual:owner' then 'MANUAL' else 'OTHER' end,
    'url', j.url, 'apply_url', j.apply_url, 'channel', j.channel,
    'score', s.total_score, 'score_breakdown', s.dimensions - 'country' - 'fx_date' - 'fx_source' - 'salary_target',
    'application_status', coalesce((select a.state from applications a where a.job_id = j.id and not a.dry_run
        and a.state in ('SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED') order by a.id desc limit 1),
      (select case when r.result = 'SKIPPED' then 'SKIPPED' else r.result end from assisted_results r where r.job_id = j.id), 'NOT_APPLIED'),
    'possible_duplicate_of', j.possible_duplicate_of,
    'duplicate_group', coalesce(j.possible_duplicate_of, j.id),
    'validation_status', case when length(coalesce(j.description, '')) < 400 then 'TEXT_MISSING' when j.url !~ '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}' then 'BAD_URL'
      when j.country_code is null then 'LOCATION_UNKNOWN' when j.published_at is null then 'DATE_UNKNOWN' else 'OK' end)
  from job_postings j join companies c on c.id = j.company_id
  left join lateral (select * from job_scores x where x.job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
  where j.duplicate_of is null and j.status <> 'DUPLICATE' and not test_url(j.url)
  order by j.id
$$;

create function public.aky_job_facts() returns jsonb language plpgsql stable security definer set search_path = aky, pg_temp as $$
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  return jsonb_build_object('items', (select coalesce(jsonb_agg(x), '[]') from job_facts() x));
end $$;

revoke all on function test_url(text), refuse_test_posting(), test_jobs(), purge_simulation(boolean), plain_title(text),
  merge_duplicates(boolean), status_reason(text, text[], text[], int), job_facts() from public;
revoke all on function public.aky_job_facts() from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    execute 'grant execute on function public.aky_job_facts() to authenticated';
  end if;
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on function public.aky_job_facts() from anon';
  end if;
end $$;

-- A date the import cannot read as a timestamp ("4 months ago") is kept as written; the next run estimates it.
do $$ declare def text; old_ text := '''published_at'', published, ''url_note'''; begin
  def := pg_get_functiondef('owner_import_items(jsonb)'::regprocedure);
  if strpos(def, old_) = 0 then raise exception 'IMPORT_NOT_AS_EXPECTED'; end if;
  def := replace(def, old_, '''published_at'', published, ''published_raw'', nullif(left(import_field(item, ''published_raw'', ''published_at'', ''publish_date'', ''posted_at'', ''date_posted'', ''posted''), 80), ''''), ''url_note''');
  execute def;
end $$;
notify pgrst, 'reload schema';
