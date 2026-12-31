-- Two corrections to 0014 after its first look at the real records.
-- A pack of an open application is IN_USE, and the reason that protects it comes before the owner's hold.
-- A file that has a record but is not in the bucket is counted as missing, not as stored. Nothing is deleted.
-- Undo: supabase/rollback/0015_cv_packs_in_use.sql
set search_path = aky;
alter table cv_files add column missing_since timestamptz;
create or replace view cv_packs with (security_invoker = true) as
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
      when held_by is not null then 'HELD'
    end as protected_by,
    case when applied then 'APPLIED' when application_state = 'APPLIED_CONFIRMED' then 'SIMULATED' when application_state <> 'CLOSED' then 'IN_USE'
      when application_id is not null then 'CANCELLED'
      when next_made_at is not null then 'REPLACED' else 'UNUSED' end as policy
  from p
), d as (
  select g.*, greatest(g.created_at, g.restored_at, case g.policy when 'APPLIED' then greatest(g.verified_at, g.application_changed_at)
      when 'REPLACED' then g.next_made_at when 'UNUSED' then g.created_at else g.application_changed_at end) + make_interval(hours => r.keep_hours) as due
  from g left join cv_retention r on r.policy = g.policy
)
select d.id as variant_id, d.job_id, d.version, 'V18' as master, d.master_sha256, d.created_at, d.content_hash, d.file_hashes, d.posting_url, d.posting_status,
  d.application_id, d.application_state, case when d.dry_run then 'SIMULATED' when not d.dry_run then 'REAL' end as world,
  case when d.archive is not null then d.archive when d.applied then 'PENDING' else 'NOT_NEEDED' end as archive_state, d.verified_at as archived_at,
  f.files, f.files_stored, f.bytes_stored, f.bytes_deleted, d.policy, d.protected_by, d.held_by,
  case when d.protected_by is null then d.due end as due_at,
  case when d.files_deleted_at is not null then 'DELETED' when f.files_stored = 0 then 'NO_FILES' when d.protected_by is not null then 'PROTECTED'
    when d.due <= now() then 'DUE' else 'SCHEDULED' end as delete_state,
  d.files_deleted_at as deleted_at, d.restored_at, d.build_input ? 'text' as can_be_made_again, f.files_missing
from d cross join lateral (select count(*) as files, count(*) filter (where deleted_at is null and missing_since is null) as files_stored,
  count(*) filter (where deleted_at is null and missing_since is not null) as files_missing,
  coalesce(sum(bytes) filter (where deleted_at is null and missing_since is null), 0)::bigint as bytes_stored, coalesce(sum(bytes) filter (where deleted_at is not null), 0)::bigint as bytes_deleted
  from cv_files x where x.variant_id = d.id) f;

-- For the dashboard to come: numbers of now, and one row per run of the motor.
create or replace view cv_lifecycle_totals with (security_invoker = true) as
  select count(*) as packs_made, count(*) filter (where files_stored > 0) as packs_stored, coalesce(sum(files_stored), 0)::int as files_stored,
    coalesce(sum(bytes_stored), 0)::bigint as bytes_stored, count(*) filter (where delete_state = 'DELETED') as packs_deleted,
    coalesce(sum(files - files_stored - files_missing), 0)::int as files_deleted, coalesce(sum(bytes_deleted), 0)::bigint as bytes_deleted,
    count(*) filter (where delete_state = 'PROTECTED') as packs_protected, count(*) filter (where delete_state = 'SCHEDULED') as packs_scheduled,
    count(*) filter (where delete_state = 'DUE') as packs_due, count(*) filter (where archive_state = 'VERIFIED') as packs_archived,
    coalesce(sum(files_missing), 0)::int as files_missing
  from cv_packs;
