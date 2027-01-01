-- Sources found through the register of target companies, what each of them delivered, and the application channel of a
-- posting. Only new columns and one replaced view function; no row is changed or deleted.
-- Undo: supabase/rollback/0017_target_sources.sql
set search_path = aky;

alter table sources
  add column origin text not null default 'CONFIG' check (origin in ('CONFIG','REGISTER')),
  add column catalog_id text,
  add column company text not null default '',
  add column last_checked timestamptz,
  add column listed int,
  add column opened int,
  add column unparsed int,
  add column waiting int;
create index source_catalog on sources (catalog_id) where catalog_id is not null;

alter table career_checks
  add column access text not null default '',
  add column code text not null default '',
  add column adapter text not null default '',
  add column jobs_url text not null default '',
  add column terms_url text not null default '',
  add column listed int;

alter table job_postings
  add column channel text check (channel in ('API','BROWSER','MANUAL')),
  add column channel_reason text;

-- The whole register is looked at again with the new readers, thirty companies a run.
update motors set default_per_run = 30 where name = 'career_pages';
update career_checks set checked_at = now() - interval '8 days';

create or replace function panel_companies(p_id text) returns jsonb language sql stable set search_path = aky as $$
with m as (
  select r.catalog_id, c.id as company_id from company_registry r join companies c on r.hiring_company_id = c.id or c.name_key = r.match_key or c.name_key like r.match_key || ' %'
  union
  select s.catalog_id, j.company_id from sources s join job_postings j on j.source_id = s.id where s.catalog_id is not null
), found as (
  select distinct m.catalog_id, j.id, j.status, j.channel from m join job_postings j on j.company_id = m.company_id and j.duplicate_of is null and j.status <> 'DUPLICATE'
), n as (
  select f.catalog_id, count(distinct f.id) as jobs, count(distinct f.id) filter (where f.status = 'SHORTLISTED') as fit,
    count(distinct f.id) filter (where f.status in ('SHORTLISTED','REVIEW_REQUIRED')) as applicable,
    count(distinct f.id) filter (where f.status in ('SHORTLISTED','REVIEW_REQUIRED') and f.channel = 'API') as by_api,
    count(distinct f.id) filter (where f.status in ('SHORTLISTED','REVIEW_REQUIRED') and f.channel = 'BROWSER') as by_browser,
    count(distinct f.id) filter (where f.status in ('SHORTLISTED','REVIEW_REQUIRED') and f.channel = 'MANUAL') as by_hand,
    count(distinct a.id) filter (where not a.dry_run and a.state = 'APPLIED_CONFIRMED') as applied_real, count(distinct a.id) filter (where a.dry_run and a.state = 'APPLIED_CONFIRMED') as applied_simulated
  from found f left join applications a on a.job_id = f.id group by 1
)
select coalesce(jsonb_agg(x order by x.priority, x.name), '[]') from (
  select r.catalog_id as id, r.name, r.priority, r.record->>'sector' as sector, r.email_policy,
    coalesce(nullif(k.careers_url, ''), nullif(r.evidence->>'careers_url', ''), nullif(r.evidence->>'jobs_url', ''), nullif(r.record->>'career_entry_candidate', '')) as careers_url,
    case when src.id is not null and src.health in ('OK','DEGRADED') then 'OK' else coalesce(nullif(k.access, ''), k.page_status, r.source_status) end as access,
    coalesce(nullif(src.last_error_code, ''), nullif(k.code, ''), k.reason, r.evidence->>'reason', '') as reason,
    coalesce(greatest(src.last_checked, k.checked_at), r.checked_at) as checked_at,
    coalesce(src.last_success, case when k.access in ('OK','NO_JOBS') then k.checked_at end) as last_ok,
    coalesce(src.type, nullif(k.adapter, ''), '') as adapter, coalesce((select string_agg(key, ', ' order by key) from jsonb_each_text(k.systems)), '') as systems,
    coalesce(nullif(k.jobs_url, ''), '') as source_url, coalesce(src.terms_url, nullif(k.terms_url, '')) as terms_url,
    coalesce(src.listed, k.listed) as listed, src.opened, src.unparsed, src.polling_interval_minutes as every_minutes,
    coalesce(n.jobs, 0) as jobs, coalesce(n.fit, 0) as fit, coalesce(n.applicable, 0) as applicable,
    coalesce(n.by_api, 0) as by_api, coalesce(n.by_browser, 0) as by_browser, coalesce(n.by_hand, 0) as by_hand,
    coalesce(n.applied_real, 0) as applied_real, coalesce(n.applied_simulated, 0) as applied_simulated,
    (select count(*) from source_events e where (e.kind = 'CAREER_PAGE' and e.ref = r.catalog_id or e.kind = 'SOURCE' and e.ref = src.id) and e.status <> 'OK') as errors,
    case when p_id is not null then (select coalesce(jsonb_agg(jsonb_build_object('at', e.occurred_at, 'status', e.status, 'code', e.code) order by e.id desc), '[]')
      from source_events e where e.kind = 'CAREER_PAGE' and e.ref = r.catalog_id or e.kind = 'SOURCE' and e.ref = src.id) end as history
  from company_registry r left join career_checks k on k.catalog_id = r.catalog_id left join n on n.catalog_id = r.catalog_id
    left join lateral (select * from sources s where s.catalog_id = r.catalog_id and s.permitted order by s.last_success desc nulls last, s.id limit 1) src on true
  where p_id is null or r.catalog_id = p_id) x
$$;
