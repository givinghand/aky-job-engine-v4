-- Undo of 0017. Sources added from the register are switched off; their postings stay.
set search_path = aky;
update sources set permitted = false, health = 'DISABLED' where origin = 'REGISTER';
update motors set default_per_run = 6 where name = 'career_pages';
-- A register entry belongs to a company of a posting by the link that was set, or by the name, as in cv_by_email_refused().
create or replace function panel_companies(p_id text) returns jsonb language sql stable set search_path = aky as $$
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
alter table job_postings drop column channel, drop column channel_reason;
alter table career_checks drop column access, drop column code, drop column adapter, drop column jobs_url, drop column terms_url, drop column listed;
alter table sources drop column origin, drop column catalog_id, drop column company, drop column last_checked, drop column listed,
  drop column opened, drop column unparsed, drop column waiting;
delete from schema_migrations where version = '0017_target_sources';
