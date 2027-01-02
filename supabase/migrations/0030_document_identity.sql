-- A document belongs to exactly one posting and says so: every pack that was not sent is taken out of use (quarantined)
-- and made again by the next runs, with the posting number in its file names. The panel gets the fingerprint of the
-- letter file too, so that both files can be checked before they are saved, and can ask for a new pack.
-- Nothing is deleted and nothing is sent. Packs of confirmed or uncertain real applications stay untouched.
-- Undo: supabase/rollback/0030_document_identity.sql
set search_path = aky;

alter table cv_variants add column quarantined_at timestamptz, add column quarantine_reason text;

-- `passed` false is what every reader already skips; the input hash is marked so that the same input builds anew.
create function quarantine_packs(p_job bigint, p_reason text) returns int language plpgsql set search_path = aky as $$
declare n int;
begin
  update cv_variants v set passed = false, quarantined_at = now(), quarantine_reason = p_reason,
      input_hash = v.input_hash || ':quarantined-' || v.id
    where v.passed and (p_job is null or v.job_id = p_job)
      and not exists (select 1 from applications a where a.job_id = v.job_id and not a.dry_run
        and a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED'));
  get diagnostics n = row_count;
  if n > 0 then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('cv_variants', coalesce(p_job::text, 'all'), 'PACKS_QUARANTINED', jsonb_build_object('packs', n, 'reason', p_reason), 'engine');
  end if;
  return n;
end $$;
revoke all on function quarantine_packs(bigint, text) from public;

select quarantine_packs(null, 'SHARED_FILE_NAME_AND_CONTENT');
-- one run builds up to 50 packs, so the rebuild is done in a few runs (shown on the panel, state/motors.py uses it)
update motors set default_per_run = 50 where name = 'cv';

create or replace function public.aky_daily(p_args jsonb default '{}') returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare out jsonb; n bigint; t text;
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  if jsonb_typeof(p_args->'notify') = 'boolean' then
    update daily_settings set notify = (p_args->>'notify')::boolean;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('daily_settings', '1', 'DAILY_NOTICE_SWITCH', jsonb_build_object('notify', p_args->'notify'), 'owner');
  end if;
  -- the owner's own wording of one letter; an empty text goes back to the written one, which is never changed
  if p_args->>'job_id' ~ '^[0-9]{1,15}$' and jsonb_typeof(p_args->'letter') = 'string' then
    n := (p_args->>'job_id')::bigint;
    t := nullif(trim(p_args->>'letter'), '');
    if length(t) > 12000 then raise exception 'LETTER_TOO_LONG'; end if;
    update cv_variants set letter_edited = t, letter_edited_info = null
      where id = (select id from cv_variants where job_id = n and passed order by version desc limit 1);
    if not found then raise exception 'NO_LETTER'; end if;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('job_postings', n::text, 'LETTER_EDITED', '{}', 'owner');
    perform request_run('process');  -- the PDF of the new wording is made now, not at the next timed run
    return jsonb_build_object('saved', true);
  end if;
  -- a document the panel could not verify is taken out of use and made again
  if p_args->>'rebuild' ~ '^[0-9]{1,15}$' then
    n := (p_args->>'rebuild')::bigint;
    if quarantine_packs(n, 'OWNER_COULD_NOT_VERIFY') = 0 then raise exception 'NOTHING_TO_REBUILD'; end if;
    insert into work_queue (work_type, entity_id) values ('tailor', n) on conflict (work_type, entity_id) do update
      set state = 'PENDING', run_after = now(), retry_count = 0;
    perform request_run('process');
    return jsonb_build_object('queued', true);
  end if;
  with rows_ as (
    select a.job_id, a.title, a.company, a.location, a.country, a.source, a.source_url, a.apply_url, a.score, a.salary_expectation,
      a.preparation_status, a.cv_revision, a.documents_ready, a.drafts_ready, a.application_status, a.followup, a.reply, a.first_seen_at,
      j.published_at, s.dimensions, coalesce(to_jsonb(s.flags), '[]') as flags, a.family,
      coalesce(a.first_seen_at >= date_trunc('day', now() at time zone 'Europe/Istanbul') at time zone 'Europe/Istanbul', false) as is_new,
      j.category, j.category_tags, j.seniority, j.sectors, j.city_side, j.work_model,
      v.storage_keys->>'cv_pdf' as cv_path, v.storage_keys->>'cover_letter_pdf' as cover_path,
      v.requirements, v.created_at as cv_built_at, v.file_hashes->>'cv_pdf' as cv_sha256, v.file_hashes->>'cover_letter_pdf' as cover_sha256,
      (v.letter_edited is null or v.letter_edited_info is not null) as cover_current,
      v.ats_validation->>'keyword_coverage' as keyword_coverage,
      v.letter_text, v.letter_short, v.letter_language, v.letter_info, v.letter_edited, v.letter_edited_info,
      d.recipient as contact, d.subject as draft_subject, r.applied_at, r.platform as applied_on
    from assisted_jobs() a join job_postings j on j.id = a.job_id
    left join lateral (select * from job_scores x where x.job_id = a.job_id order by evaluated_at desc, id desc limit 1) s on true
    left join lateral (select * from cv_variants x where x.job_id = a.job_id and x.passed and x.files_deleted_at is null and x.storage_keys <> '{}'
      order by version desc limit 1) v on true
    left join assisted_drafts d on d.job_id = a.job_id
    left join assisted_results r on r.job_id = a.job_id
    where a.application_status <> 'NOT_APPLIED' or j.status <> 'CLOSED'
  )
  select jsonb_build_object('items', coalesce(jsonb_agg(rows_ order by rows_.score desc nulls last, rows_.job_id desc), '[]'),
    'notify', (select notify from daily_settings),
    'needs_text', (select coalesce(jsonb_agg(x), '[]') from (
        select j.id as job_id, j.title, c.legal_name as company, j.location, j.url as source_url from job_postings j
        join companies c on c.id = j.company_id
        where j.duplicate_of is null and j.status = 'REVIEW_REQUIRED' and length(coalesce(j.description, '')) < 400 order by j.id desc) x),
    'gmail_batch', (select to_jsonb(b) from discovery_batches b where via = 'gmail' order by updated_at desc limit 1),
    'panel_batch', (select to_jsonb(b) from discovery_batches b where via = 'panel' order by updated_at desc limit 1),
    'refused', (select jsonb_build_object('code', code, 'at', received_at) from discovery_mail where code <> 'OK' order by received_at desc limit 1))
  into out from rows_;
  return out;
end $$;

-- The CV page of the panel checks a file the same way, and offers nothing from a quarantined pack.
do $$ declare def text;
  file_ constant text := $a$'path', f.path, 'bytes', f.bytes$a$;
  pack_ constant text := $a$'can_be_made_again', k.can_be_made_again,$a$;
begin
  def := pg_get_functiondef('panel_packs(bigint)'::regprocedure);
  if strpos(def, file_) = 0 or strpos(def, pack_) = 0 then raise exception 'PANEL_PACKS_NOT_AS_EXPECTED'; end if;
  def := replace(def, file_, file_ || $a$, 'sha256', f.sha256$a$);
  def := replace(def, pack_, pack_ || $a$ 'quarantined', exists (select 1 from cv_variants q where q.id = k.variant_id and q.quarantined_at is not null),$a$);
  execute def;
end $$;
notify pgrst, 'reload schema';
