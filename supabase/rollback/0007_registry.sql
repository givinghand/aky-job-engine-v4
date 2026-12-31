-- Stops if an application was confirmed by the owner's own word (USER_CONFIRMED): the older schema has no name for it.
begin;
set search_path = aky;
drop view source_aliases;
drop trigger job_revision on job_postings;
drop function job_revision();
alter table job_postings drop column requisition_id, drop column revision, drop column jd_origin, drop column jd_source_url,
  drop column jd_observed_at, drop column possible_duplicate_of;
alter table cv_variants drop column job_revision, drop column file_hashes;
alter table applications drop constraint applications_confirmation_source_check;
alter table applications add constraint applications_confirmation_source_check
  check (confirmation_source in ('PORTAL_ID','PORTAL_EMAIL','PROVIDER_API','EMAIL_SENT','SIMULATED'));
create or replace function outreach_guard() returns trigger language plpgsql set search_path = aky as $$
declare a applications; c contacts;
begin
  if new.state in ('SENDING','OUTREACH_SENT') then
    select * into a from applications where id = new.application_id;
    select * into c from contacts where id = new.contact_id;
    if a.state not in ('APPLIED_CONFIRMED','MANUAL_ONLY','SUBMITTED_UNVERIFIED') then
      raise exception 'OUTREACH_WITHOUT_PREPARED_APPLICATION'; end if;
    if a.dry_run <> new.dry_run then raise exception 'OUTREACH_DRY_RUN_MISMATCH'; end if;
    if c.company_id <> a.company_id then raise exception 'OUTREACH_COMPANY_MISMATCH'; end if;
    if new.dry_run and c.verification_status <> 'SYNTHETIC' then raise exception 'DRY_RUN_NEEDS_SYNTHETIC_CONTACT'; end if;
    if not new.dry_run and c.verification_status <> 'VERIFIED' then raise exception 'OUTREACH_UNVERIFIED_CONTACT'; end if;
    if new.state = 'SENDING' and exists (select 1 from suppressions s where s.email_hash = c.email_hash) then
      raise exception 'OUTREACH_SUPPRESSED_CONTACT'; end if;
  end if;
  return new;
end $$;
drop function cv_by_email_refused(bigint);
drop table company_registry;
delete from schema_migrations where version = '0007_registry';
commit;
