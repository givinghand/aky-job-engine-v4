-- The result of the automatic link check of open postings, and the review list of possible duplicates. Nothing is removed
-- or merged here. Undo: supabase/rollback/0034_link_check.sql
set search_path = aky;

alter table job_postings add column link_status text check (link_status in ('OK','GONE','UNKNOWN')), add column link_checked_at timestamptz;

-- Same company, title and place, but not certainly one posting: each other one beside the first, for a person to judge.
create function possible_duplicates() returns table (job_id bigint, other_id bigint, company text, title text, location text, url text, other_url text)
language sql stable set search_path = aky as $$
  with j as (select p.id, p.company_id, p.title, p.location, p.url,
      min(p.id) over (partition by p.company_id, plain_title(p.title), plain_title(p.location)) as first_id
    from job_postings p where p.duplicate_of is null and p.status not in ('CLOSED','DUPLICATE') and not test_url(p.url))
  select a.id, b.id, c.legal_name, a.title, a.location, a.url, b.url from j b join j a on a.id = b.first_id join companies c on c.id = a.company_id
  where b.id <> b.first_id order by a.id, b.id
$$;
revoke all on function possible_duplicates() from public;

-- One row per posting that is not a duplicate. The panel and the audit export read the same rows.
create or replace function job_facts() returns setof jsonb language sql stable set search_path = aky as $$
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
    'duplicate_group', coalesce((select p.job_id from possible_duplicates() p where p.other_id = j.id limit 1), j.possible_duplicate_of, j.id),
    'link_status', coalesce(j.link_status, 'NOT_CHECKED'), 'link_checked_at', j.link_checked_at,
    'validation_status', case when length(coalesce(j.description, '')) < 400 then 'TEXT_MISSING' when j.url !~ '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}' then 'BAD_URL'
      when j.country_code is null then 'LOCATION_UNKNOWN' when j.published_at is null then 'DATE_UNKNOWN' else 'OK' end)
  from job_postings j join companies c on c.id = j.company_id
  left join lateral (select * from job_scores x where x.job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
  where j.duplicate_of is null and j.status <> 'DUPLICATE' and not test_url(j.url)
  order by j.id
$$;

notify pgrst, 'reload schema';
