set search_path = aky;
create table audit_log (
  event_id bigint generated always as identity primary key,
  entity_type text not null,
  entity_id text not null,
  event_code text not null,
  safe_metadata jsonb not null default '{}',
  actor text not null,
  occurred_at timestamptz not null default now()
);
create index audit_entity on audit_log (entity_type, entity_id);
create index audit_code on audit_log (event_code, occurred_at);
alter table audit_log enable row level security;
grant insert, select on audit_log to aky_ingest, aky_generate, aky_send;
grant usage on all sequences in schema aky to aky_ingest, aky_generate, aky_send;
create policy audit_read on audit_log for select to aky_ingest, aky_generate, aky_send using (true);
create policy audit_append on audit_log for insert to aky_ingest, aky_generate, aky_send with check (true);

create function audit_is_append_only() returns trigger language plpgsql as $$
begin raise exception 'audit_log is append-only'; end $$;
create trigger audit_no_change before update or delete on audit_log
  for each row execute function audit_is_append_only();

-- Last line of defence: the database itself refuses a sent e-mail without a confirmed application.
create function outreach_guard() returns trigger language plpgsql set search_path = aky as $$
declare a applications; c contacts;
begin
  if new.state in ('SENDING','OUTREACH_SENT') then
    select * into a from applications where id = new.application_id;
    select * into c from contacts where id = new.contact_id;
    if a.state <> 'APPLIED_CONFIRMED' then raise exception 'OUTREACH_WITHOUT_CONFIRMED_APPLICATION'; end if;
    if a.dry_run <> new.dry_run then raise exception 'OUTREACH_DRY_RUN_MISMATCH'; end if;
    if c.company_id <> a.company_id then raise exception 'OUTREACH_COMPANY_MISMATCH'; end if;
    if new.dry_run and c.verification_status <> 'SYNTHETIC' then raise exception 'DRY_RUN_NEEDS_SYNTHETIC_CONTACT'; end if;
    if not new.dry_run and c.verification_status <> 'VERIFIED' then raise exception 'OUTREACH_UNVERIFIED_CONTACT'; end if;
    if new.state = 'SENDING' and exists (select 1 from suppressions s where s.email_hash = c.email_hash) then
      raise exception 'OUTREACH_SUPPRESSED_CONTACT'; end if;
  end if;
  return new;
end $$;
create trigger outreach_guard before insert or update on outreach
  for each row execute function outreach_guard();
