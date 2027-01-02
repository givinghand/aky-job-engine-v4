-- What the panel shows beyond the facts of a posting: the salary line the posting itself states, the company's own
-- recorded address, and the owner's own note that an offer arrived. Nothing here is estimated or looked up, and nothing
-- is sent. One new table (empty); no existing row is changed.
-- Undo: supabase/rollback/0035_portal_extras.sql
set search_path = aky;

create table job_offers (
  job_id bigint primary key references job_postings(id) on delete cascade,
  recorded_at timestamptz not null default now()
);
alter table job_offers enable row level security;

-- The first sentence of the text that names a pay figure, as written. A line about a project's value or a turnover is
-- not a salary, and "competitive salary" without a figure stays unknown.
create function posting_salary(p_text text) returns text language sql immutable set search_path = aky as $$
  select left(trim(l.line), 240)
  from regexp_split_to_table(coalesce(p_text, ''), '\n|(?<=[.;!?])\s+(?=[A-ZÇĞİÖŞÜ])') with ordinality l(line, n)
  where l.line ~* '([$€£₺]\s?\d|\d\s?[$€£₺]|\d[\d.,]*\s?k?\s?(usd|eur|gbp|try|tl|aed|sar)\y|\y(usd|eur|gbp|try|tl|aed|sar)\s?\d)'
    and l.line ~* '(\y(salary|salaries|compensation|remuneration|base pay|pay range|pay rate|wage)\y|maaş|ücret (aralığı|skalası)|per (annum|year|month)|/ ?(year|month|yr)\y)'
    and l.line !~* '(million|billion|milyon|milyar|\d\s?(m|bn)\y|turnover|revenue|budget|portfolio|ciro|bütçe|(project|contract) value)'
  order by l.n limit 1
$$;
revoke all on function posting_salary(text) from public;

create function public.aky_portal() returns jsonb
language plpgsql stable security definer set search_path = aky, pg_temp as $$
declare out jsonb;
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  with site as (
    select c.id,
      case when c.canonical_domain ~ '^[a-z0-9.-]+\.[a-z]{2,}$' then 'https://' || c.canonical_domain end as company_site,
      (select u.url from company_registry r left join career_checks k on k.catalog_id = r.catalog_id,
         lateral (select coalesce(nullif(k.careers_url, ''), nullif(r.evidence->>'careers_url', ''), nullif(r.evidence->>'jobs_url', '')) as url) u
       where r.hiring_company_id = c.id and u.url like 'https://%' order by r.catalog_id limit 1) as careers_url
    from companies c)
  select jsonb_build_object('items', coalesce(jsonb_agg(x), '[]')) into out from (
    select j.id as job_id, posting_salary(j.description) as salary, s.company_site, s.careers_url, o.recorded_at as offer_at
    from job_postings j join site s on s.id = j.company_id left join job_offers o on o.job_id = j.id) x
  where x.salary is not null or x.company_site is not null or x.careers_url is not null or x.offer_at is not null;
  return out;
end $$;

-- An offer is the owner's own word about an application that went out; it can be taken back.
create function public.aky_offer(p_job bigint, p_offer boolean) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  if p_offer then
    if not exists (select 1 from assisted_jobs() a where a.job_id = p_job
        and (a.application_status in ('APPLIED_CONFIRMED', 'SUBMITTED_UNVERIFIED') or a.reply is not null)) then
      raise exception 'NOT_APPLIED';
    end if;
    insert into job_offers (job_id) values (p_job) on conflict (job_id) do nothing;
  else
    delete from job_offers where job_id = p_job;
  end if;
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('job_postings', p_job::text, case when p_offer then 'OFFER_RECORDED' else 'OFFER_REMOVED' end, '{}', 'owner');
  return jsonb_build_object('offer', p_offer);
end $$;

do $$ declare f text; begin
  foreach f in array array['public.aky_portal()', 'public.aky_offer(bigint, boolean)'] loop
    execute format('revoke all on function %s from public', f);
    if exists (select 1 from pg_roles where rolname = 'anon') then execute format('revoke all on function %s from anon', f); end if;
    if exists (select 1 from pg_roles where rolname = 'authenticated') then execute format('grant execute on function %s to authenticated', f); end if;
  end loop;
end $$;
notify pgrst, 'reload schema';
