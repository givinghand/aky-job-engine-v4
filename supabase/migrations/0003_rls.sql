-- RLS on every table with no policy for anon/authenticated: the public API keys can read nothing.
-- Three narrow NOLOGIN group roles; docs/SUPABASE_SETUP.md shows how to create login users in them.
set search_path = aky;
do $$
declare r text;
begin
  foreach r in array array['aky_ingest','aky_generate','aky_send'] loop
    if not exists (select 1 from pg_roles where rolname = r) then execute format('create role %I nologin', r); end if;
    execute format('grant usage on schema aky to %I', r);
  end loop;
  foreach r in array array['anon','authenticated'] loop
    if exists (select 1 from pg_roles where rolname = r) then
      execute format('revoke all on schema aky from %I', r);
      execute format('revoke all on all tables in schema aky from %I', r);
    end if;
  end loop;
end $$;
revoke all on schema aky from public;

do $$
declare t record;
begin
  for t in select tablename from pg_tables where schemaname = 'aky' loop
    execute format('alter table aky.%I enable row level security', t.tablename);
  end loop;
end $$;

create function grant_role(r text, privs text, tables text[]) returns void language plpgsql as $$
declare t text;
begin
  foreach t in array tables loop
    execute format('grant %s on aky.%I to %I', privs, t, r);
    execute format('drop policy if exists %I on aky.%I', r || '_all', t);
    execute format('create policy %I on aky.%I for all to %I using (true) with check (true)', r || '_all', t, r);
  end loop;
end $$;

-- ingest: public posting data only, never contacts, outreach or candidate facts
select grant_role('aky_ingest', 'select, insert, update',
  array['companies','sources','job_postings','sync_cursors','workflow_runs']);
select grant_role('aky_ingest', 'select', array['automation_state']);
-- generate: scoring and documents, never contacts or outreach
select grant_role('aky_generate', 'select, insert, update',
  array['job_postings','job_scores','candidate_facts','cv_variants','applications','workflow_runs','llm_usage','manual_actions']);
select grant_role('aky_generate', 'select', array['companies','sources','automation_state','approved_scope']);
-- send: cannot grant itself a scope or lift the kill switch
select grant_role('aky_send', 'select, insert, update',
  array['applications','contacts','outreach','suppressions','inbox_events','manual_actions','workflow_runs','sync_cursors']);
select grant_role('aky_send', 'select',
  array['companies','sources','job_postings','job_scores','cv_variants','candidate_facts','automation_state','approved_scope']);
drop function grant_role(text, text, text[]);
grant usage on all sequences in schema aky to aky_ingest, aky_generate, aky_send;
