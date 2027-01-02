-- Undo 0035: the offers recorded on the panel are lost with the table.
set search_path = aky;
drop function public.aky_offer(bigint, boolean);
drop function public.aky_portal();
drop function posting_salary(text);
drop table job_offers;
delete from schema_migrations where version = '0035_portal_extras';
