-- Removes the posting page's function and the "being made again" mark of the list of the day.
set search_path = aky;
drop function public.aky_posting(bigint);
do $$ declare def text;
begin
  def := pg_get_functiondef('public.aky_daily(jsonb)'::regprocedure);
  def := replace(def, 'v.id is null and exists (select 1 from cv_variants q where q.job_id = a.job_id and q.quarantined_at is not null) as rebuilding, ', '');
  execute def;
end $$;
notify pgrst, 'reload schema';
