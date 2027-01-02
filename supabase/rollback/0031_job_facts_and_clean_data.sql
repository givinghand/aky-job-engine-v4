-- Undo of 0031. Removed simulation records come back only from the backup taken before `data-clean`.
set search_path = aky;
drop function public.aky_job_facts();
drop trigger refuse_test_posting on job_postings;
drop function job_facts(), status_reason(text, text[], text[], int), merge_duplicates(boolean), plain_title(text),
  purge_simulation(boolean), test_jobs(), refuse_test_posting(), test_url(text);
alter table automation_state drop column production_clean;
alter table job_postings drop column work_area, drop column work_area_tags, drop column industry, drop column level,
  drop column country_code, drop column city, drop column employment_type, drop column published_raw,
  drop column published_precision, drop column published_observed_at, drop column facts_version;
