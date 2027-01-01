-- Back to asking for no early run at all: the timed runs do the work. The 0025 version is not restored, it was faulty.
set search_path = aky;
create or replace function request_run(p_workflow text) returns void language sql set search_path = aky as $$ select $$;
delete from schema_migrations where version = '0027_request_run_without_slot';
