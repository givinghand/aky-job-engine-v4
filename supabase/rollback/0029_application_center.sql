-- Undo of 0029: run 0028's aky_daily again first, then this.
set search_path = aky;
alter table job_postings drop column category, drop column category_tags, drop column seniority, drop column sectors,
  drop column city_side, drop column work_model;
alter table cv_variants drop column letter_text, drop column letter_short, drop column letter_language, drop column letter_info,
  drop column letter_edited, drop column letter_edited_info;
delete from public.schema_migrations where version = '0029_application_center';
