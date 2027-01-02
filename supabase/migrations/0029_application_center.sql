-- The application centre of the panel: category and seniority of a posting, the detailed cover letter next to its CV,
-- and a list of the day without a cap. Nothing is sent and nothing is deleted except the note that an intake mail was
-- read, so that a batch with refused records is read once more (the import itself adds no posting twice).
-- Undo: supabase/rollback/0029_application_center.sql
set search_path = aky;

alter table job_postings add column category text, add column category_tags text[] not null default '{}', add column seniority text,
  add column sectors text[] not null default '{}', add column city_side text, add column work_model text;
alter table cv_variants add column letter_text text, add column letter_short text, add column letter_language text,
  add column letter_info jsonb, add column letter_edited text, add column letter_edited_info jsonb;


delete from discovery_mail where batch_id in (select batch_id from discovery_batches where invalid > 0);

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
    return jsonb_build_object('saved', true);
  end if;
  with rows_ as (
    select a.job_id, a.title, a.company, a.location, a.country, a.source, a.source_url, a.apply_url, a.score, a.salary_expectation,
      a.preparation_status, a.cv_revision, a.documents_ready, a.drafts_ready, a.application_status, a.followup, a.reply, a.first_seen_at,
      j.published_at, s.dimensions, coalesce(to_jsonb(s.flags), '[]') as flags, a.family,
      coalesce(a.first_seen_at >= date_trunc('day', now() at time zone 'Europe/Istanbul') at time zone 'Europe/Istanbul', false) as is_new,
      j.category, j.category_tags, j.seniority, j.sectors, j.city_side, j.work_model,
      v.storage_keys->>'cv_pdf' as cv_path, v.storage_keys->>'cover_letter_pdf' as cover_path,
      v.requirements, v.created_at as cv_built_at, v.file_hashes->>'cv_pdf' as cv_sha256,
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

-- The extension gets the letter as text too, the owner's own wording first.
do $$ declare def text; old_ text := 'select jsonb_build_object(''cv_revision'', v.version, ''documents''';
begin
  def := pg_get_functiondef('public.aky_assistant(text,text,jsonb)'::regprocedure);
  if strpos(def, old_) = 0 then raise exception 'AKY_ASSISTANT_NOT_AS_EXPECTED'; end if;
  def := replace(def, old_, 'select jsonb_build_object(''cover_letter_text'', coalesce(v.letter_edited, v.letter_text), ''cv_revision'', v.version, ''documents''');
  execute def;
end $$;
notify pgrst, 'reload schema';
