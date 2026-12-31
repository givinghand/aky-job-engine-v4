-- The life of a CV pack: what was made, for which posting, where its archive copy is, when its files may go.
-- Records are never deleted, only the generated files in the private bucket, and those only by the cleanup motor.
-- Every pack that exists today is held: nothing made before this step goes away by itself.
-- Undo: supabase/rollback/0014_cv_lifecycle.sql
set search_path = aky;

alter table cv_variants
  add column master_sha256 text not null default '',   -- fingerprint of the V18 text the pack was made from
  add column build_input jsonb not null default '{}',  -- what is needed to make the same pack again
  add column held_by text,                             -- set: the files stay until somebody releases them
  add column restored_at timestamptz;                  -- made again after its files were deleted
update cv_variants set held_by = 'MADE_BEFORE_RETENTION_RULES';
update cv_variants v set build_input = jsonb_build_object('title', j.title, 'company', c.legal_name, 'text', j.description, 'family', v.profile)
  from job_postings j join companies c on c.id = j.company_id where j.id = v.job_id and j.revision = v.job_revision and j.description is not null;

create table cv_files (
  variant_id bigint not null references cv_variants(id),
  kind text not null check (kind in ('cv_pdf','cv_docx','cover_letter_pdf','cover_letter_docx')),
  path text not null,
  sha256 text not null,
  bytes int,                         -- null: older file, not measured yet
  stored_at timestamptz not null default now(),
  deleted_at timestamptz,
  primary key (variant_id, kind)
);
insert into cv_files (variant_id, kind, path, sha256, stored_at)
  select v.id, k.key, k.value, coalesce(v.file_hashes->>k.key, ''), v.created_at from cv_variants v, jsonb_each_text(v.storage_keys) k
  where k.key in ('cv_pdf','cv_docx','cover_letter_pdf','cover_letter_docx');

-- The copy that goes to the owner's own mailbox after a real application is confirmed. VERIFIED: seen in the Sent folder.
create table cv_archives (
  application_id bigint primary key references applications(id),
  variant_id bigint not null references cv_variants(id),
  state text not null default 'SENDING' check (state in ('SENDING','SENT','VERIFIED','FAILED')),
  attempts int not null default 0,
  code text not null default '',
  message_id text,
  sent_at timestamptz,
  verified_at timestamptz,
  check (state <> 'VERIFIED' or (verified_at is not null and message_id is not null))
);
create index cv_archive_variant on cv_archives (variant_id);

-- Hours that a pack is kept. The values come from config/cv_retention.yaml with every run of the motor.
create table cv_retention (
  policy text primary key check (policy in ('APPLIED','SIMULATED','CANCELLED','REPLACED','UNUSED')),
  keep_hours int not null check (keep_hours >= 24),
  check (policy <> 'APPLIED' or keep_hours >= 48),
  updated_at timestamptz not null default now()
);
insert into cv_retention (policy, keep_hours) values ('APPLIED', 48), ('SIMULATED', 168), ('CANCELLED', 168), ('REPLACED', 48), ('UNUSED', 336);

create table storage_samples (
  id bigint generated always as identity primary key,
  measured_at timestamptz not null default now(),
  area text not null check (area in ('jobs','profile','backups','other')),
  files int not null,
  bytes bigint not null
);
create index storage_sample_time on storage_samples (measured_at);

-- One row per pack, the only place where "may this go" is decided. The motor deletes what is DUE and nothing else.
create view cv_packs with (security_invoker = true) as
with p as (
  -- Once a job has a real application, its simulated one no longer counts.
  select v.*, w.dry_run as sim, j.url as posting_url, j.status as posting_status, app.id as application_id, app.state as application_state,
    app.dry_run, app.updated_at as application_changed_at,
    coalesce(not app.dry_run and app.state in ('APPLIED_CONFIRMED','CLOSED') and app.confirmation_source is not null, false) as applied,
    ar.state as archive, ar.verified_at, next.created_at as next_made_at,
    -- the pack that an open application of this job would use
    app.id is not null or next.created_at is null as current
  from cv_variants v join job_postings j on j.id = v.job_id
  cross join lateral (select not exists (select 1 from applications a where a.job_id = v.job_id and not a.dry_run) as dry_run) w
  left join lateral (select * from applications a where a.cv_variant_id = v.id and a.dry_run = w.dry_run
    order by a.state in ('APPLIED_CONFIRMED','CLOSED'), a.state = 'CLOSED', a.id desc limit 1) app on true
  left join cv_archives ar on ar.application_id = app.id and ar.variant_id = v.id
  left join lateral (select min(n.created_at) as created_at from cv_variants n where n.job_id = v.job_id and n.version > v.version) next on true
), g as (
  select p.*, case
      when held_by is not null then 'HELD'
      when exists (select 1 from job_leases l where l.job_id = p.job_id and l.state = 'UNCERTAIN') then 'RESULT_UNCERTAIN'
      when exists (select 1 from job_leases l where l.job_id = p.job_id and l.state = 'ACTIVE') then 'APPLICATION_ACTIVE'
      when exists (select 1 from applications a where a.cv_variant_id = p.id and a.dry_run = p.sim and a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED')) then 'RESULT_UNCERTAIN'
      when exists (select 1 from applications a join outbox o on o.entity_id = a.id::text and o.action = 'submit'
        where a.cv_variant_id = p.id and a.dry_run = p.sim and o.state in ('IN_FLIGHT','UNCERTAIN')) then 'RESULT_UNCERTAIN'
      when exists (select 1 from applications a where a.cv_variant_id = p.id and a.dry_run = p.sim and a.state = 'WAITING_USER_ANSWER') then 'WAITING_FOR_OWNER'
      when exists (select 1 from applications a where a.cv_variant_id = p.id and a.dry_run = p.sim and a.state = 'MANUAL_ONLY') then 'MANUAL_HANDOFF'
      when exists (select 1 from applications a where a.cv_variant_id = p.id and a.dry_run = p.sim and a.state not in ('APPLIED_CONFIRMED','CLOSED')) then 'APPLICATION_ACTIVE'
      when current and exists (select 1 from applications a where a.job_id = p.job_id and a.dry_run = p.sim and a.state not in ('APPLIED_CONFIRMED','CLOSED')) then 'APPLICATION_ACTIVE'
      when current and exists (select 1 from manual_actions m where m.resolved_at is null and m.dry_run = p.sim
        and (m.job_id = p.job_id or m.application_id in (select a.id from applications a where a.job_id = p.job_id))) then 'WAITING_FOR_OWNER'
      when current and exists (select 1 from batch_items i join batches b on b.id = i.batch_id
        where i.job_id = p.job_id and i.outcome is null and b.state = 'OPEN') then 'APPLICATION_ACTIVE'
      when exists (select 1 from outreach o join applications a on a.id = o.application_id
        where a.cv_variant_id = p.id and a.dry_run = p.sim and o.state in ('SENDING','SEND_UNCERTAIN')) then 'MAIL_IN_PROGRESS'
      when applied and archive = 'FAILED' then 'ARCHIVE_FAILED'
      when applied and archive is distinct from 'VERIFIED' then 'ARCHIVE_PENDING'
    end as protected_by,
    case when applied then 'APPLIED' when application_state = 'APPLIED_CONFIRMED' then 'SIMULATED' when application_id is not null then 'CANCELLED'
      when next_made_at is not null then 'REPLACED' else 'UNUSED' end as policy
  from p
), d as (
  select g.*, greatest(g.created_at, g.restored_at, case g.policy when 'APPLIED' then greatest(g.verified_at, g.application_changed_at)
      when 'REPLACED' then g.next_made_at when 'UNUSED' then g.created_at else g.application_changed_at end) + make_interval(hours => r.keep_hours) as due
  from g join cv_retention r on r.policy = g.policy
)
select d.id as variant_id, d.job_id, d.version, 'V18' as master, d.master_sha256, d.created_at, d.content_hash, d.file_hashes, d.posting_url, d.posting_status,
  d.application_id, d.application_state, case when d.dry_run then 'SIMULATED' when not d.dry_run then 'REAL' end as world,
  case when d.archive is not null then d.archive when d.applied then 'PENDING' else 'NOT_NEEDED' end as archive_state, d.verified_at as archived_at,
  f.files, f.files_stored, f.bytes_stored, f.bytes_deleted, d.policy, d.protected_by, d.held_by,
  case when d.protected_by is null then d.due end as due_at,
  case when d.files_deleted_at is not null then 'DELETED' when f.files_stored = 0 then 'NO_FILES' when d.protected_by is not null then 'PROTECTED'
    when d.due <= now() then 'DUE' else 'SCHEDULED' end as delete_state,
  d.files_deleted_at as deleted_at, d.restored_at, d.build_input ? 'text' as can_be_made_again
from d cross join lateral (select count(*) as files, count(*) filter (where deleted_at is null) as files_stored,
  coalesce(sum(bytes) filter (where deleted_at is null), 0)::bigint as bytes_stored, coalesce(sum(bytes) filter (where deleted_at is not null), 0)::bigint as bytes_deleted
  from cv_files x where x.variant_id = d.id) f;

-- For the dashboard to come: numbers of now, and one row per run of the motor.
create view cv_lifecycle_totals with (security_invoker = true) as
  select count(*) as packs_made, count(*) filter (where files_stored > 0) as packs_stored, coalesce(sum(files_stored), 0)::int as files_stored,
    coalesce(sum(bytes_stored), 0)::bigint as bytes_stored, count(*) filter (where delete_state = 'DELETED') as packs_deleted,
    coalesce(sum(files - files_stored), 0)::int as files_deleted, coalesce(sum(bytes_deleted), 0)::bigint as bytes_deleted,
    count(*) filter (where delete_state = 'PROTECTED') as packs_protected, count(*) filter (where delete_state = 'SCHEDULED') as packs_scheduled,
    count(*) filter (where delete_state = 'DUE') as packs_due, count(*) filter (where archive_state = 'VERIFIED') as packs_archived
  from cv_packs;
create view cleanup_history with (security_invoker = true) as
  select r.id, r.run_ref, r.dry_run, r.started_at, r.finished_at, r.outcome, r.code, r.counts->>'mode' as mode, r.counts->'due' as due,
    r.counts->'deleted' as deleted, r.counts->'archive' as archive, r.counts->'storage' as storage
  from motor_runs r where r.motor = 'cleanup' order by r.id desc;

do $$ declare t text; begin
  foreach t in array array['cv_files','cv_archives','cv_retention','storage_samples'] loop
    execute format('alter table aky.%I enable row level security', t);
  end loop;
end $$;
