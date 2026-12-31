-- Undo of 0016. The account of the dashboard stays in Supabase Auth and can be deleted there; without the function it opens nothing.
set search_path = aky;
do $$ declare t record; begin
  if to_regclass('auth.users') is not null then drop trigger if exists aky_only_invited on auth.users; end if;
  if to_regclass('storage.objects') is not null then drop policy if exists aky_dashboard_cv on storage.objects; end if;
  for t in select tablename from pg_policies where schemaname = 'aky' and policyname = 'dashboard_read' loop
    execute format('drop policy dashboard_read on aky.%I', t.tablename);
  end loop;
end $$;
drop function public.aky_dashboard(text, jsonb);
drop function panel_overview(), panel_jobs(jsonb), panel_job(bigint), panel_packs(bigint), panel_companies(text), panel_sources(), panel_motors(), panel_cvs(), panel_inbox(),
  panel_score(), motor_figures(text, jsonb), next_slot(text, timestamptz);
drop trigger note_source_event on sources;
drop trigger note_source_event on career_checks;
drop function note_source_event(), only_invited_users(), dashboard_allowed();
drop table source_events, dashboard_users;
alter table motors drop column workflow, drop column default_per_run;
revoke all on all tables in schema aky from aky_dashboard;
revoke all on contacts, outreach from aky_dashboard;
revoke all on all functions in schema aky from aky_dashboard;
revoke usage on schema aky from aky_dashboard;
delete from schema_migrations where version = '0016_dashboard';
