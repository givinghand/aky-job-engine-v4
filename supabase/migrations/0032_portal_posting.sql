-- What the posting page of the panel shows and what its copy and download buttons ask for at the moment of the click:
-- the posting's text and the current pack of that one posting (paths, fingerprints, letter). The list of the day also
-- says which packs were taken out of use and are being made again. Read only: nothing is sent, changed or deleted.
-- Undo: supabase/rollback/0032_portal_posting.sql
set search_path = aky;

create function public.aky_posting(p_job bigint) returns jsonb
language plpgsql stable security definer set search_path = aky, pg_temp as $$
declare out jsonb;
begin
  if not dashboard_allowed() then raise insufficient_privilege using message = 'NOT_ALLOWED'; end if;
  select jsonb_build_object('job_id', j.id, 'description', j.description,
      'cv_revision', v.version, 'cv_built_at', v.created_at,
      'cv_path', v.storage_keys->>'cv_pdf', 'cv_sha256', v.file_hashes->>'cv_pdf',
      'cover_path', v.storage_keys->>'cover_letter_pdf', 'cover_sha256', v.file_hashes->>'cover_letter_pdf',
      'cover_current', v.id is not null and (v.letter_edited is null or v.letter_edited_info is not null),
      'letter', coalesce(v.letter_edited, v.letter_text), 'letter_text', v.letter_text, 'letter_short', v.letter_short,
      'letter_edited', v.letter_edited, 'letter_language', v.letter_language, 'letter_info', v.letter_info,
      'letter_edited_info', v.letter_edited_info, 'requirements', v.requirements,
      'keyword_coverage', v.ats_validation->>'keyword_coverage',
      'rebuilding', v.id is null and exists (select 1 from cv_variants q where q.job_id = j.id and q.quarantined_at is not null))
    into out
    from job_postings j
    left join lateral (select * from cv_variants x where x.job_id = j.id and x.passed and x.files_deleted_at is null and x.storage_keys <> '{}'
      order by version desc limit 1) v on true
    where j.id = p_job;
  return out;
end $$;

revoke all on function public.aky_posting(bigint) from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    execute 'grant execute on function public.aky_posting(bigint) to authenticated';
  end if;
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on function public.aky_posting(bigint) from anon';
  end if;
end $$;

do $$ declare def text; old_ text := 'd.recipient as contact, d.subject as draft_subject';
begin
  def := pg_get_functiondef('public.aky_daily(jsonb)'::regprocedure);
  if strpos(def, old_) = 0 then raise exception 'AKY_DAILY_NOT_AS_EXPECTED'; end if;
  def := replace(def, old_, 'v.id is null and exists (select 1 from cv_variants q where q.job_id = a.job_id and q.quarantined_at is not null) as rebuilding, ' || old_);
  execute def;
end $$;
notify pgrst, 'reload schema';
