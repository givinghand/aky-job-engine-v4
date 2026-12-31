set search_path = aky;
create table work_queue (
  id bigint generated always as identity primary key,
  work_type text not null,
  entity_id bigint not null,
  state text not null default 'PENDING' check (state in ('PENDING','LEASED','DONE','DEAD')),
  lease_until timestamptz,
  retry_count int not null default 0,
  run_after timestamptz not null default now(),
  last_error_code text,
  created_at timestamptz not null default now(),
  unique (work_type, entity_id)
);
create index work_ready on work_queue (work_type, run_after) where state in ('PENDING','LEASED');

create table outbox (
  id bigint generated always as identity primary key,
  action text not null,
  entity_id text not null,
  idempotency_key text not null unique,
  dry_run boolean not null,
  state text not null default 'PENDING' check (state in ('PENDING','IN_FLIGHT','DONE','RETRYABLE','UNCERTAIN','FAILED')),
  lease_until timestamptz,
  attempts int not null default 0,
  provider_message_id text,
  last_error_code text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index outbox_open on outbox (state) where state in ('PENDING','IN_FLIGHT','RETRYABLE','UNCERTAIN');
alter table work_queue enable row level security;
alter table outbox enable row level security;
grant select, insert, update on work_queue to aky_ingest, aky_generate, aky_send;
grant select, insert, update on outbox to aky_generate, aky_send;
grant usage on all sequences in schema aky to aky_ingest, aky_generate, aky_send;
create policy work_all on work_queue for all to aky_ingest, aky_generate, aky_send using (true) with check (true);
create policy outbox_all on outbox for all to aky_generate, aky_send using (true) with check (true);
