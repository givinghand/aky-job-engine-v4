set search_path = aky;
do $$ declare def text; begin
  def := pg_get_functiondef('public.aky_owner(text,jsonb,uuid)'::regprocedure);
  def := replace(def, 'length(p_args::text) > (case when p_action = ''import_discovery_json'' then 2000000 else 4000 end)', 'length(p_args::text) > 4000');
  def := replace(def, ',''import_discovery_json'') then', ') then');
  def := replace(def, 'out := case when p_action = ''import_discovery_json'' then owner_import(p_args) when', 'out := case when');
  execute def;
end $$;
drop function owner_import(jsonb), import_field(jsonb, text[]), import_text(jsonb), import_key(text);
