-- An edited letter is a new version of the pack (pipelines/enrich.py makes it). Until it exists, neither the panel nor
-- the extension offers the old letter file, and a letter that already went out with an application is not edited.
-- The extension is told which posting a page is only when the address names exactly one.
-- Nothing is deleted and nothing is sent.
-- Undo: supabase/rollback/0031_letter_versions.sql
set search_path = aky;

-- The files of a pack carry the wording written down in build_input->>'edited_sha'; without it, the automatic letter.
create function letter_pending(p_variant bigint) returns boolean language sql stable set search_path = aky as $$
  select coalesce((select coalesce(v.build_input->>'edited_sha', '') <> coalesce(encode(sha256(convert_to(v.letter_edited, 'UTF8')), 'hex'), '')
    from cv_variants v where v.id = p_variant and not exists (select 1 from applications a where a.job_id = v.job_id and not a.dry_run
      and a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED'))), false)
$$;

-- The key of one page: the board's own posting number, or the whole address without tracking words. Unlike import_key it
-- keeps every other parameter and the part after "#", which on many career sites is what names the posting.
create function page_key(u text) returns text language sql immutable set search_path = aky as $$
  select case
    when h ~ '(^|\.)linkedin\.com$' and u ~ '[?&]currentJobId=[0-9]{6,}' then 'linkedin:' || substring(u from '[?&]currentJobId=([0-9]{6,})')
    when h ~ '(^|\.)linkedin\.com$' and u ~ '/jobs/view/' then import_key(u)
    when h ~ '(^|\.)kariyer\.net$' and u ~ '/is-ilani/' then import_key(u)
    when h ~ '(^|\.)indeed\.com$' and u ~ '[?&]v?jk=' then 'indeed:' || substring(u from '[?&]v?jk=([0-9a-f]{16})')
    else h || rtrim(lower(coalesce(substring(u from '^https://[^/?#]+([^?#]*)'), '')), '/')
      || coalesce((select '?' || string_agg(q, '&' order by q) from unnest(string_to_array(substring(u from '\?([^#]*)'), '&')) q
           where q <> '' and q !~* '^(utm_[a-z]*|trk|trackingid|refid|ref|gclid|fbclid|lang|locale|source|src)='), '')
      || coalesce('#' || nullif(substring(u from '#(.*)$'), ''), '')
  end
  from (select lower(substring(u from '^https://([^/?#]+)')) as h) x
$$;

-- One posting or none: an address that several postings share (a general careers page) names none of them.
create function job_by_page(p_url text) returns bigint language sql stable set search_path = aky as $$
  with hit as (
    select distinct coalesce(duplicate_of, id) as id from job_postings
    where p_url ~ '^https://' and (url = p_url or apply_url = p_url or page_key(url) = page_key(p_url) or page_key(apply_url) = page_key(p_url))
  )
  select min(id) from hit having count(*) = 1
$$;
revoke all on function letter_pending(bigint), page_key(text), job_by_page(text) from public;

do $$ declare def text; old_ text;
begin
  def := pg_get_functiondef('public.aky_daily(jsonb)'::regprocedure);
  old_ := '(v.letter_edited is null or v.letter_edited_info is not null) as cover_current';
  if strpos(def, old_) = 0 then raise exception 'AKY_DAILY_NOT_AS_EXPECTED'; end if;
  def := replace(def, old_, 'not letter_pending(v.id) as cover_current');
  old_ := 'if length(t) > 12000 then raise exception ''LETTER_TOO_LONG''; end if;';
  if strpos(def, old_) = 0 then raise exception 'AKY_DAILY_NOT_AS_EXPECTED'; end if;
  def := replace(def, old_, old_ || '
    if exists (select 1 from applications a where a.job_id = n and not a.dry_run
        and a.state in (''SUBMITTING'',''SUBMITTED_UNVERIFIED'',''APPLIED_CONFIRMED'')) then raise exception ''ALREADY_APPLIED''; end if;');
  execute def;

  def := pg_get_functiondef('public.aky_assistant(text,text,jsonb)'::regprocedure);
  old_ := 'select jsonb_build_object(''cover_letter_text'', coalesce(v.letter_edited, v.letter_text), ''cv_revision'', v.version,';
  if strpos(def, old_) = 0 or strpos(def, 'from jsonb_each_text(v.storage_keys) k))') = 0
      or strpos(def, 'job_by_link(b->>''url'')') = 0 then
    raise exception 'AKY_ASSISTANT_NOT_AS_EXPECTED';
  end if;
  def := replace(def, old_, 'select jsonb_build_object(''job_id'', n, ''cover_current'', not letter_pending(v.id),
        ''cover_letter_text'', coalesce(v.letter_edited, v.letter_text), ''cv_revision'', v.version,');
  def := replace(def, 'from jsonb_each_text(v.storage_keys) k))',
    'from jsonb_each_text(v.storage_keys) k where not (k.key like ''cover_letter%'' and letter_pending(v.id))))');
  -- the match route only: the intake keeps its wider idea of "this posting is already here"
  def := replace(def, '''job_id'', job_by_link(b->>''url'')', '''job_id'', job_by_page(b->>''url'')');
  execute def;
end $$;
notify pgrst, 'reload schema';
