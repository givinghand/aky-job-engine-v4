-- Two repositories can share one database while a move is under way. Exactly one of them is the active engine.
-- Nothing existing is changed: one new table, three new functions, and a row for the engine the scheduler starts today.
-- Undo: supabase/rollback/0010_engines.sql
set search_path = aky;

create table engines (
  repository text primary key check (repository ~ '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'),
  role text not null check (role in ('ACTIVE','CANDIDATE','ARCHIVED')),
  since timestamptz not null default now()
);
create unique index one_active_engine on engines (role) where role = 'ACTIVE';
insert into engines (repository, role) select scheduler_repository, 'ACTIVE' from automation_state where scheduler_repository is not null;

-- May this run work? The first repository on an empty database becomes the active one.
-- A second one is a candidate: it may be tried by hand in DRY_RUN, but no schedule and no live run counts for it.
create function engine_enter(p_repository text, p_scheduled boolean, p_dry_run boolean) returns text
language plpgsql set search_path = aky as $$
declare r text;
begin
  perform pg_advisory_xact_lock(824511);
  insert into engines (repository, role)
    select p_repository, case when exists (select 1 from engines where role = 'ACTIVE') then 'CANDIDATE' else 'ACTIVE' end
    on conflict do nothing;
  select role into r from engines where repository = p_repository;
  if r = 'ACTIVE' then return 'OK'; end if;
  if r = 'CANDIDATE' and p_dry_run and not p_scheduled then return 'OK'; end if;
  return 'NOT_ACTIVE';
end $$;

-- The work lock. It belongs to the database session, so a crashed run frees it by itself.
create function engine_lock() returns boolean language sql as $$ select pg_try_advisory_lock(824510) $$;

-- The hand-over, in one step. The caller holds the work lock, so no run of the other engine is under way.
create function engine_switch(p_repository text) returns text
language plpgsql set search_path = aky as $$
begin
  if not exists (select 1 from pg_locks where locktype = 'advisory' and objid = 824510 and pid = pg_backend_pid() and granted) then
    raise exception 'ENGINE_LOCK_NEEDED';
  end if;
  if not exists (select 1 from engines where repository = p_repository) then raise exception 'ENGINE_UNKNOWN'; end if;
  update engines set role = 'ARCHIVED', since = now() where role = 'ACTIVE' and repository <> p_repository;
  update engines set role = 'ACTIVE', since = now() where repository = p_repository and role <> 'ACTIVE';
  update automation_state set scheduler_repository = p_repository where scheduler_repository is not null;
  insert into audit_log (entity_type, entity_id, event_code, actor) values ('engines', 'active', 'ENGINE_SWITCHED', 'owner');
  return 'ACTIVE';
end $$;

alter table engines enable row level security;
revoke all on function engine_enter(text, boolean, boolean), engine_switch(text) from public;
