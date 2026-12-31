-- Undo of 0010_engines.sql. No application, posting or file is touched.
set search_path = aky;
drop function if exists engine_switch(text), engine_lock(), engine_enter(text, boolean, boolean);
drop table if exists engines;
delete from schema_migrations where version = '0010_engines';
