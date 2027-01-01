set search_path = aky;
drop function public.aky_daily(jsonb);
drop function owner_import(jsonb);
alter function owner_import_items(jsonb) rename to owner_import;
do $$ declare def text; begin
  def := pg_get_functiondef('public.aky_assistant(text,text,jsonb)'::regprocedure);
  def := replace(def, 'if p_method = ''GET'' and p_path = ''/v4/assistant/match'' then
    return jsonb_build_object(''status'', 200, ''body'', jsonb_build_object(''job_id'', job_by_link(b->>''url'')));
  end if;

  ', '');
  def := replace(def, 'if not found then n := job_by_link(x); end if;
    if n is not null then', 'if found then');
  execute def;
end $$;
drop function job_by_link(text), import_when(text);
drop table discovery_batches, discovery_mail, daily_notices, daily_settings;
update schedule_config set hours = '{6,11,16}' where workflow = 'inbox';
update schedule_config set hours = '{4,9,14,19}' where workflow = 'process';
notify pgrst, 'reload schema';
