-- Company register with its checked career source, posting revisions, and the stricter company e-mail rule.
-- Undo: supabase/rollback/0007_registry.sql
set search_path = aky;

-- One row per register entry. `catalog_id` is the register's own number and `group_key` only a relation:
-- neither says which legal entity hires. `hiring_company_id` stays empty until a real posting shows it.
create table company_registry (
  catalog_id text primary key,
  name text not null,
  group_key text,
  priority text not null check (priority in ('P0','P1','P2')),
  record jsonb not null,
  record_hash text not null,
  match_key text not null,
  email_policy text not null default 'NORMAL' check (email_policy in ('NORMAL','NO_CV_BY_EMAIL')),
  hiring_company_id bigint references companies(id),
  source_status text not null default 'UNVERIFIED' check (source_status in ('OK','NO_JOBS','ERROR','POLICY_BLOCKED','UNVERIFIED')),
  evidence jsonb not null default '{}',
  checked_at timestamptz,
  imported_at timestamptz not null default now()
);
create index registry_company on company_registry (hiring_company_id);
create index registry_match on company_registry (match_key) where email_policy <> 'NORMAL';

alter table job_postings
  add column requisition_id text,
  add column revision int not null default 1,
  add column jd_origin text not null default 'SOURCE' check (jd_origin in ('SOURCE','OWNER','LOCAL_AGENT')),
  add column jd_source_url text,
  add column jd_observed_at timestamptz,
  add column possible_duplicate_of bigint references job_postings(id);
create index job_requisition on job_postings (company_id, requisition_id) where requisition_id is not null;
create index job_possible_duplicate on job_postings (possible_duplicate_of) where possible_duplicate_of is not null;

-- A pack belongs to one revision of the posting. Any change of the text or of the place to apply makes it stale.
create function job_revision() returns trigger language plpgsql set search_path = aky as $$
begin
  if (new.description_hash, new.apply_url) is distinct from (old.description_hash, old.apply_url) then
    new.revision := old.revision + 1;
  end if;
  return new;
end $$;
create trigger job_revision before update on job_postings for each row execute function job_revision();

alter table cv_variants
  add column job_revision int not null default 1,
  add column file_hashes jsonb not null default '{}';

-- The same job on a second channel is an alias of the first, never a second application.
create view source_aliases with (security_invoker = true) as
  select duplicate_of as job_id, source_id, external_id, url, first_seen_at, last_seen
  from job_postings where duplicate_of is not null;

alter table applications drop constraint applications_confirmation_source_check;
alter table applications add constraint applications_confirmation_source_check
  check (confirmation_source in ('PORTAL_ID','PORTAL_EMAIL','PROVIDER_API','EMAIL_SENT','USER_CONFIRMED','SIMULATED'));

-- Some companies state that they accept no CV by e-mail. The rule holds for every entity that carries the name.
create function cv_by_email_refused(p_company bigint) returns boolean language sql stable set search_path = aky as $$
  select exists (select 1 from company_registry r join companies c on c.id = p_company
    where r.email_policy = 'NO_CV_BY_EMAIL'
      and (r.hiring_company_id = c.id or c.name_key = r.match_key or c.name_key like r.match_key || ' %'))
$$;

-- Replaces the rule of 0006: a company is written to only after the application itself is confirmed,
-- and not at all if the application already went out by e-mail.
create or replace function outreach_guard() returns trigger language plpgsql set search_path = aky as $$
declare a applications; c contacts;
begin
  if new.state in ('SENDING','OUTREACH_SENT') then
    select * into a from applications where id = new.application_id;
    select * into c from contacts where id = new.contact_id;
    if a.state <> 'APPLIED_CONFIRMED' then raise exception 'OUTREACH_WITHOUT_CONFIRMED_APPLICATION'; end if;
    if a.confirmation_source = 'EMAIL_SENT' then raise exception 'OUTREACH_AFTER_EMAIL_APPLICATION'; end if;
    if a.dry_run <> new.dry_run then raise exception 'OUTREACH_DRY_RUN_MISMATCH'; end if;
    if c.company_id <> a.company_id then raise exception 'OUTREACH_COMPANY_MISMATCH'; end if;
    if new.dry_run and c.verification_status <> 'SYNTHETIC' then raise exception 'DRY_RUN_NEEDS_SYNTHETIC_CONTACT'; end if;
    if not new.dry_run and c.verification_status <> 'VERIFIED' then raise exception 'OUTREACH_UNVERIFIED_CONTACT'; end if;
    if new.state = 'SENDING' and cv_by_email_refused(a.company_id) then raise exception 'OUTREACH_REFUSED_BY_COMPANY'; end if;
    if new.state = 'SENDING' and exists (select 1 from suppressions s where s.email_hash = c.email_hash) then
      raise exception 'OUTREACH_SUPPRESSED_CONTACT'; end if;
  end if;
  return new;
end $$;

alter table company_registry enable row level security;
grant select on company_registry to aky_ingest, aky_generate, aky_send;
create policy registry_read on company_registry for select to aky_ingest, aky_generate, aky_send using (true);
