-- The owner imports postings found outside (a JSON file or pasted JSON) on the panel. They go into the same intake inbox
-- as the agent's and the extension's postings, and the engine scores and prepares them like any other. Only new functions
-- and one more action of public.aky_owner. Nothing is sent, nothing is deleted. Undo: supabase/rollback/0026_json_import.sql
set search_path = aky;

-- What makes two links the same posting. Mirrors collectors/inbox_alerts.job_ref and pipelines/intake.py.
create function import_key(u text) returns text language sql immutable set search_path = aky as $$
  select case
    when h ~ '(^|\.)linkedin\.com$' and u ~ '/jobs/view/' then 'linkedin:' || substring(u from '/jobs/view/(?:[^/?#]*-)?([0-9]{6,})')
    when h ~ '(^|\.)kariyer\.net$' and u ~ '/is-ilani/' then 'kariyer:' || substring(u from '/is-ilani/[^/?#]*-([0-9]{4,})')
    when h ~ '(^|\.)indeed\.com$' and u ~ '[?&]jk=' then 'indeed:' || substring(u from '[?&]jk=([0-9a-f]{16})')
    else h || rtrim(lower(coalesce(substring(u from '^https://[^/?#]+([^?#]*)'), '')), '/')
      || coalesce('?' || lower((regexp_match(u, '[?&]((gh_jid|jobid|job_id|jid|vacancyid|positionid|currentjobid|jl|joblistingid|id)=[^&#]+)', 'i'))[1]), '')
  end
  from (select lower(substring(u from '^https://([^/?#]+)')) as h) x
$$;

create function import_text(v jsonb) returns text language sql immutable set search_path = aky as $$
  select trim(case jsonb_typeof(v)
    when 'array' then (select coalesce(string_agg(case jsonb_typeof(e) when 'string' then e #>> '{}' else e::text end, E'\n'), '') from jsonb_array_elements(v) e)
    when 'object' then (select coalesce(string_agg(key || ': ' || (value #>> '{}'), E'\n'), '') from jsonb_each(v) where jsonb_typeof(value) <> 'null')
    when 'null' then '' else coalesce(v #>> '{}', '') end)
$$;

create function import_field(p jsonb, variadic names text[]) returns text language sql immutable set search_path = aky as $$
  select coalesce((select import_text(p->n) from unnest(names) with ordinality as x(n, i) where import_text(p->n) <> '' order by i limit 1), '')
$$;

create function owner_import(p_args jsonb) returns jsonb language plpgsql set search_path = aky as $$
declare
  items jsonb := p_args->'items'; item jsonb; known jsonb; j job_postings; w intake_inbox; ts bigint;
  i int := 0; start_ int; total int := 0; n_new int := 0; n_dup int := 0; n_upd int := 0; n_jd int := 0; n_bad int := 0; n_queued int := 0;
  errors jsonb := '[]'; code text; title_ text; employer text; raw text; url_ text; note text; ch text; body text; k text; extra jsonb;
  score_ text; published timestamptz; hit bigint; state_ text; run_ text := 'NOT_ASKED';
begin
  if jsonb_typeof(items) is distinct from 'array' or jsonb_array_length(items) not between 1 and 50 then raise exception 'BAD_IMPORT'; end if;
  start_ := case when p_args->>'offset' ~ '^[0-9]{1,5}$' then (p_args->>'offset')::int else 0 end;
  -- one import at a time, so two of them never both call a posting new
  perform pg_advisory_xact_lock(hashtext('aky-import'));
  insert into api_tokens (token_hash, operator_id, scopes, created_at, expires_at, revoked_at)
    values (encode(sha256(convert_to('aky-dashboard-import', 'UTF8')), 'hex'), 'dashboard-import', '{intake}', now(), now(), now())
    on conflict (token_hash) do nothing;
  select id into ts from api_tokens where token_hash = encode(sha256(convert_to('aky-dashboard-import', 'UTF8')), 'hex');
  select coalesce(jsonb_object_agg(key_, id_), '{}') into known from (
    select distinct on (key_) key_, id_ from (
      select import_key(url) as key_, coalesce(duplicate_of, id) as id_ from job_postings
      union all select import_key(apply_url), coalesce(duplicate_of, id) from job_postings) a
    where key_ is not null order by key_, id_) b;

  for item in select value from jsonb_array_elements(items) loop
    i := i + 1; total := total + 1; code := null;
    if jsonb_typeof(item) <> 'object' then code := 'NOT_AN_OBJECT';
    else
      title_ := regexp_replace(import_field(item, 'title', 'job_title', 'position'), '\s+', ' ', 'g');
      employer := regexp_replace(import_field(item, 'employer', 'company', 'company_name'), '\s+', ' ', 'g');
      raw := import_field(item, 'url', 'original_url', 'job_url', 'apply_url', 'link');
      -- a link field may carry words around the link: "https://... (company page)" or a markdown link
      url_ := regexp_replace(coalesce(substring(raw from 'https?://[^][:space:]<>"''`(){}|[]+'), ''), '[.,;:!]+$', '');
      note := trim(replace(raw, url_, ''));
      url_ := regexp_replace(url_, '^http://', 'https://');
      if url_ ~* '^https://([a-z]+\.)?linkedin\.com/' and url_ ~ '[?&]currentJobId=[0-9]{6,}' then
        url_ := 'https://www.linkedin.com/jobs/view/' || substring(url_ from '[?&]currentJobId=([0-9]{6,})');
      end if;
      body := import_field(item, 'full_text', 'job_description', 'description');
      if length(title_) not between 3 and 300 then code := 'BAD_TITLE';
      elsif length(employer) not between 2 and 200 then code := 'BAD_EMPLOYER';
      elsif length(url_) > 2000 or url_ !~ '^https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}([/?#][^[:space:]]*)?$' then code := 'BAD_URL';
      elsif length(body) > 60000 then code := 'TEXT_TOO_LONG';
      end if;
    end if;
    if code is not null then
      n_bad := n_bad + 1;
      errors := errors || jsonb_build_object('n', start_ + i, 'code', code);
      continue;
    end if;

    ch := lower(import_field(item, 'channel', 'platform', 'source'));
    if ch = '' then ch := lower(coalesce(p_args->>'channel', '')); end if;
    ch := case when url_ ~* '^https://([a-z0-9-]+\.)*linkedin\.com/' then 'linkedin' when url_ ~* '^https://([a-z0-9-]+\.)*kariyer\.net/' then 'kariyer.net'
      when url_ ~* '^https://([a-z0-9-]+\.)*indeed\.com/' then 'indeed' when url_ ~* '^https://([a-z0-9-]+\.)*glassdoor\.' then 'glassdoor'
      when ch like '%linkedin%' then 'linkedin' when ch like '%kariyer%' then 'kariyer.net' when ch like '%indeed%' then 'indeed'
      when ch like '%glassdoor%' then 'glassdoor' when ch like '%company%' or ch like '%career%' then 'company_site' else 'other' end;
    -- what other candidates expect is a statistic of the platform, not a salary the employer states
    if ch = 'kariyer.net' then
      body := regexp_replace(body, '[^\n]*(maaş|ücret) beklent[^\n]*(\n[^\n]{0,60}(TL|₺)[^\n]{0,60})*', '', 'gi');
    end if;
    k := import_key(url_);
    score_ := import_field(item, 'fit_score');
    begin published := nullif(import_field(item, 'published_at', 'publish_date'), '')::timestamptz; exception when others then published := null; end;
    extra := jsonb_strip_nulls(jsonb_build_object('import', true, 'key', k,
      'external_id', nullif(left(import_field(item, 'external_id', 'job_id'), 100), ''),
      'requirements', nullif(left(concat_ws(E'\n', nullif(import_field(item, 'mandatory_qualifications'), ''),
        'Preferred: ' || nullif(replace(import_field(item, 'preferred_qualifications'), E'\n', E'\nPreferred: '), '')), 20000), ''),
      'salary_info', nullif(left(import_field(item, 'salary_info'), 500), ''),
      'work_model', nullif(left(import_field(item, 'work_model'), 60), ''),
      'pre_score', case when score_ ~ '^[0-9]{1,3}(\.[0-9]+)?$' then score_::numeric end,
      'pre_rationale', nullif(left(import_field(item, 'fit_rationale'), 2000), ''),
      'published_at', published, 'url_note', nullif(left(note, 300), '')));

    select * into w from intake_inbox where processed_at is null and (details->>'key' = k or url = url_) order by id limit 1;
    if found then
      if length(body) >= 400 and length(w.full_text) < 400 then
        update intake_inbox set full_text = body, details = details || extra where id = w.id;
        state_ := 'updated';
      else
        state_ := 'duplicate';
        if length(w.full_text) < 400 then n_jd := n_jd + 1; end if;
      end if;
    else
      hit := (known->>k)::bigint;
      if hit is null then state_ := 'new';
      else
        select * into j from job_postings where id = hit;
        state_ := case when j.status = 'CLOSED' or length(body) < 400 or (j.description is null and j.status = 'FILTERED_OUT') then 'duplicate'
          when length(coalesce(j.description, '')) < 400 then 'updated'
          -- only a text that came from outside is replaced; what the company's own site says stays
          when (j.source_id like 'alert:%' or j.source_id = 'manual:owner')
            and strpos(regexp_replace(lower(j.description), '[^[:alnum:]]', '', 'g'), regexp_replace(lower(body), '[^[:alnum:]]', '', 'g')) = 0 then 'updated'
          else 'duplicate' end;
        if state_ = 'duplicate' and length(body) < 400 and length(coalesce(j.description, '')) < 400 then n_jd := n_jd + 1; end if;
        if state_ = 'updated' then extra := extra || jsonb_build_object('job_id', hit); end if;
      end if;
      if state_ <> 'duplicate' then
        insert into intake_inbox (token_id, channel, url, title, employer, location, full_text, requisition_id, observed_at, details)
          values (ts, ch, url_, title_, employer, left(import_field(item, 'location'), 300), body, null, now(), extra);
      end if;
    end if;
    if state_ = 'new' then n_new := n_new + 1; elsif state_ = 'updated' then n_upd := n_upd + 1; else n_dup := n_dup + 1; end if;
    if state_ <> 'duplicate' then
      n_queued := n_queued + 1;
      if length(body) < 400 then n_jd := n_jd + 1; end if;
    end if;
  end loop;

  if p_args->>'run' = 'true' then
    -- one simulated engine run now; where GitHub cannot be asked at once, the scheduler's next tick does it
    run_ := request_run();
    if run_ <> 'REQUESTED' then perform request_run('process'); end if;
  end if;
  return jsonb_build_object('state', 'IMPORTED', 'total', total, 'new', n_new, 'duplicate', n_dup, 'updated', n_upd, 'needs_text', n_jd,
    'invalid', n_bad, 'queued', n_queued, 'errors', errors, 'run', run_);
end $$;

do $$ declare def text; old_ text; begin
  def := pg_get_functiondef('public.aky_owner(text,jsonb,uuid)'::regprocedure);
  foreach old_ in array array['length(p_args::text) > 4000', '''approve_followup'',''revoke_followup'') then', 'out := case when'] loop
    if strpos(def, old_) = 0 then raise exception 'AKY_OWNER_NOT_AS_EXPECTED'; end if;
  end loop;
  def := replace(def, 'length(p_args::text) > 4000', 'length(p_args::text) > (case when p_action = ''import_discovery_json'' then 2000000 else 4000 end)');
  def := replace(def, '''approve_followup'',''revoke_followup'') then', '''approve_followup'',''revoke_followup'',''import_discovery_json'') then');
  def := replace(def, 'out := case when', 'out := case when p_action = ''import_discovery_json'' then owner_import(p_args) when');
  execute def;
end $$;

revoke all on function import_key(text), import_text(jsonb), import_field(jsonb, text[]), owner_import(jsonb) from public;
notify pgrst, 'reload schema';
