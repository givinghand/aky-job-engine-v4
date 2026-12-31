-- Undo of 0014_cv_lifecycle.sql. Archive and size records are lost; packs, applications and files stay.
set search_path = aky;
drop view cleanup_history, cv_lifecycle_totals, cv_packs;
drop table storage_samples, cv_retention, cv_archives, cv_files;
alter table cv_variants drop column master_sha256, drop column build_input, drop column held_by, drop column restored_at;
delete from schema_migrations where version = '0014_cv_lifecycle';
