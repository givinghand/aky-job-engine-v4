-- Expose the resolved country/role-scoped salary_expectation for a job strictly inside panel_job()
-- to the signed-in owner (gated by dashboard_allowed()). Direct table access to answer_bank stays revoked.
-- Undo: supabase/rollback/0024_dashboard_salary_display.sql
set search_path = aky;

create function panel_salary_expectation(p_country text, p_family text) returns jsonb
language plpgsql stable security definer set search_path = aky, pg_temp as $$
declare out jsonb;
begin
  if not dashboard_allowed() then
    return null;
  end if;
  select jsonb_build_object('scope', x.scope, 'value', x.value) into out
    from (
      select scope, value, case when scope like 'role:%' then 1 else 2 end as rank
        from answer_bank_scopes
        where key = 'salary_expectation'
          and scope in ('role:' || upper(coalesce(p_family, '-')), 'country:' || upper(coalesce(p_country, '-')))
      union all
      select 'default', value, 3 from answer_bank where key = 'salary_expectation'
    ) x
    order by x.rank limit 1;
  return out;
end $$;

alter function panel_job(bigint) rename to panel_job_before_salary;
create function panel_job(p_id bigint) returns jsonb language sql stable set search_path = aky as $$
  select case when base is null then null
    else base || jsonb_build_object(
      'salary_expectation',
      panel_salary_expectation(base->'score'->'parts'->>'country', base->'score'->>'family')
    ) end
  from (select panel_job_before_salary(p_id) as base) t
$$;

revoke all on function panel_salary_expectation(text, text), panel_job(bigint), panel_job_before_salary(bigint) from public;
grant execute on function panel_salary_expectation(text, text), panel_job(bigint), panel_job_before_salary(bigint) to aky_dashboard;
notify pgrst, 'reload schema';
