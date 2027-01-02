-- Undo of 0032_letter_versions.sql. The versions made meanwhile stay; they are ordinary packs.
set search_path = aky;
do $$ declare def text; begin
  def := pg_get_functiondef('public.aky_daily(jsonb)'::regprocedure);
  def := replace(def, 'not letter_pending(v.id) as cover_current', '(v.letter_edited is null or v.letter_edited_info is not null) as cover_current');
  def := replace(def, '
    if exists (select 1 from applications a where a.job_id = n and not a.dry_run
        and a.state in (''SUBMITTING'',''SUBMITTED_UNVERIFIED'',''APPLIED_CONFIRMED'')) then raise exception ''ALREADY_APPLIED''; end if;', '');
  execute def;
  def := pg_get_functiondef('public.aky_assistant(text,text,jsonb)'::regprocedure);
  def := replace(def, '''job_id'', n, ''cover_current'', not letter_pending(v.id),
        ', '');
  def := replace(def, ' where not (k.key like ''cover_letter%'' and letter_pending(v.id))', '');
  def := replace(def, 'job_by_page(b->>''url'')', 'job_by_link(b->>''url'')');
  execute def;
end $$;
drop function job_by_page(text);
drop function page_key(text);
drop function letter_pending(bigint);
delete from aky.schema_migrations where version = '0032_letter_versions';
notify pgrst, 'reload schema';
