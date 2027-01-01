-- Operational hardening: one ledger of real application attempts per channel, platform health, and the checks that stand
-- in front of a submission. Nothing is deleted and nothing is sent. The existing bridge and overview are wrapped, not
-- replaced, so this file does not depend on what is inside them.
-- Undo: supabase/rollback/0019_operational_hardening.sql
set search_path = aky;

-- 1. Where an application really goes. The platform names who we deal with, the target key names the form itself.
create function platform_of(p_url text) returns text language sql immutable as $$
  with h as (select lower(coalesce(substring(p_url from '^[a-zA-Z]+://([^/?#:@]+)'), '')) as host)
  select case
    when p_url ~* '^mailto:' then 'email'
    when host ~ '(^|\.)linkedin\.com$' then 'linkedin'
    when host ~ '(^|\.)kariyer\.net$' then 'kariyer.net'
    when host ~ '(^|\.)indeed\.(com|com\.tr)$' then 'indeed'
    when host ~ '(^|\.)glassdoor\.(com|com\.tr|co\.uk)$' then 'glassdoor'
    else 'company:' || regexp_replace(host, '^www\.', '') end from h
$$;

-- Two links to one form give one key. Applicant-tracking ids win over the address; otherwise the address without
-- tracking parameters. A mail address counts per opportunity: one HR mailbox serves many different jobs.
create function target_key(p_url text, p_opportunity bigint) returns text language plpgsql immutable set search_path = aky as $$
declare u text := trim(coalesce(p_url, '')); m text[]; host text; path text; query text;
begin
  if u ~* '^mailto:' then
    return 'mail:' || encode(sha256(convert_to(lower(split_part(substr(u, 8), '?', 1)), 'UTF8')), 'hex') || ':' || p_opportunity;
  end if;
  m := regexp_match(u, '^[a-zA-Z]+://([^/?#]+)([^?#]*)(\?[^#]*)?');
  if m is null then return 'unknown:' || p_opportunity; end if;
  host := regexp_replace(lower(m[1]), '^www\.', ''); path := coalesce(m[2], ''); query := coalesce(ltrim(m[3], '?'), '');
  if query ~ '(^|&)gh_jid=[0-9]+' then return 'greenhouse:' || substring(query from '(?:^|&)gh_jid=([0-9]+)'); end if;
  if host ~ 'greenhouse\.io$' then
    if path ~ '/jobs/[0-9]+' then return 'greenhouse:' || substring(path from '/jobs/([0-9]+)'); end if;
    if query ~ '(^|&)token=[0-9]+' then return 'greenhouse:' || substring(query from '(?:^|&)token=([0-9]+)'); end if;
  end if;
  if host ~ '(lever\.co|ashbyhq\.com)$' and path ~* '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' then
    return case when host ~ 'lever' then 'lever:' else 'ashby:' end || lower(substring(path from '(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'));
  end if;
  if host ~ 'smartrecruiters\.com$' and path ~ '/[0-9]{6,}' then return 'smartrecruiters:' || substring(path from '/([0-9]{6,})'); end if;
  if host ~ 'workable\.com$' and path ~* '/j/[0-9a-z]+' then return 'workable:' || upper(substring(path from '(?i)/j/([0-9a-z]+)')); end if;
  if host ~ '(^|\.)linkedin\.com$' then
    if query ~ '(^|&)currentJobId=[0-9]+' then return 'linkedin:' || substring(query from '(?:^|&)currentJobId=([0-9]+)'); end if;
    if path ~ '/jobs/view/' then return 'linkedin:' || coalesce(substring(path from '([0-9]{6,})/?$'), path); end if;
  end if;
  if host ~ '(^|\.)indeed\.' and query ~ '(^|&)v?jk=[0-9a-zA-Z]+' then return 'indeed:' || substring(query from '(?:^|&)v?jk=([0-9a-zA-Z]+)'); end if;
  if host ~ '(^|\.)glassdoor\.' and query ~ '(^|&)(jl|jobListingId)=[0-9]+' then return 'glassdoor:' || substring(query from '(?:^|&)(?:jl|jobListingId)=([0-9]+)'); end if;
  if host ~ '(^|\.)kariyer\.net$' and path ~ '[0-9]{5,}/?$' then return 'kariyer:' || substring(path from '([0-9]{5,})/?$'); end if;
  path := regexp_replace(regexp_replace(path, '/+$', ''), '/(apply|application|basvur)$', '');
  select coalesce(string_agg(p, '&' order by p), '') into query from unnest(string_to_array(query, '&')) p
    where p <> '' and p !~* '^(utm_[a-z]+|ref|refid|src|source|trk|trackingid|gh_src|lever-source|lever-origin|fbclid|gclid)=';
  return 'url:' || host || path || case when query <> '' then '?' || query else '' end;
end $$;

-- 2. One row per attempt on one channel. An opportunity (the posting and its duplicates) may have many of them.
create table submissions (
  id bigint generated always as identity primary key,
  opportunity_id bigint not null references job_postings(id),
  application_id bigint references applications(id),   -- set when the engine's own application record made the row
  platform text not null,
  target_key text not null,
  account text not null default 'primary' check (account ~ '^[a-z0-9_-]{1,40}$'),
  target_url text not null,
  dry_run boolean not null,
  state text not null check (state in ('RESERVED','SUBMITTING','RECONCILIATION_REQUIRED','CONFIRMED','NOT_SENT','RELEASED')),
  cv_variant_id bigint references cv_variants(id),
  cv_sha256 text,
  cover_sha256 text,
  receipt_id text,
  confirmation_source text,
  token_id bigint references api_tokens(id),
  fencing_token bigint,
  expires_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint confirmed_submission_has_receipt check (state <> 'CONFIRMED' or receipt_id is not null),
  constraint simulated_submission_only_dry check (confirmation_source is distinct from 'SIMULATED' or dry_run)
);
-- The two rules against a second send. Released and not-sent attempts free the place again.
create unique index one_send_per_target on submissions (target_key, account, dry_run)
  where state not in ('NOT_SENT','RELEASED');
create unique index one_send_per_channel on submissions (opportunity_id, platform, account, dry_run)
  where state not in ('NOT_SENT','RELEASED');
create index submission_application on submissions (application_id);
create index submission_opportunity on submissions (opportunity_id);

-- The engine's own applications (API, mail, job-level bridge path) are written into the same ledger by the database,
-- so no path can forget it. Recording never fails: a clash is noted, and the gates in front of sending prevent it.
create function mirror_application() returns trigger language plpgsql security definer set search_path = aky, pg_temp as $$
declare s text; j job_postings; v cv_variants;
begin
  s := case new.state when 'SUBMITTING' then 'SUBMITTING' when 'SUBMITTED_UNVERIFIED' then 'RECONCILIATION_REQUIRED'
    when 'APPLIED_CONFIRMED' then 'CONFIRMED' when 'SUBMISSION_FAILED' then 'NOT_SENT' when 'SUBMIT_READY' then 'NOT_SENT'
    when 'MANUAL_ONLY' then 'NOT_SENT' end;
  if s is null then return null; end if;
  update submissions set state = s, receipt_id = new.receipt_id, confirmation_source = new.confirmation_source, updated_at = now()
    where application_id = new.id and state not in ('NOT_SENT','RELEASED');
  if found or s = 'NOT_SENT' then return null; end if;
  select * into j from job_postings where id = new.job_id;
  select * into v from cv_variants where id = new.cv_variant_id;
  insert into submissions (opportunity_id, application_id, platform, target_key, target_url, dry_run, state, cv_variant_id,
      cv_sha256, cover_sha256, receipt_id, confirmation_source)
    values (coalesce(j.duplicate_of, j.id), new.id, platform_of(j.apply_url), target_key(j.apply_url, coalesce(j.duplicate_of, j.id)),
      j.apply_url, new.dry_run, s, new.cv_variant_id, v.file_hashes->>'cv_pdf', v.file_hashes->>'cover_letter_pdf',
      new.receipt_id, new.confirmation_source)
    on conflict do nothing;
  if not found then
    insert into audit_log (entity_type, entity_id, event_code, actor) values ('applications', new.id::text, 'DUPLICATE_TARGET_SEEN', 'engine');
  end if;
  return null;
end $$;
create trigger mirror_application after insert or update of state on applications for each row execute function mirror_application();

-- What has happened before this migration, oldest first, so that it counts too.
insert into submissions (opportunity_id, application_id, platform, target_key, target_url, dry_run, state, cv_variant_id,
    cv_sha256, cover_sha256, receipt_id, confirmation_source, created_at)
  select coalesce(j.duplicate_of, j.id), a.id, platform_of(j.apply_url), target_key(j.apply_url, coalesce(j.duplicate_of, j.id)),
    j.apply_url, a.dry_run, case a.state when 'SUBMITTING' then 'SUBMITTING' when 'SUBMITTED_UNVERIFIED' then 'RECONCILIATION_REQUIRED' else 'CONFIRMED' end,
    a.cv_variant_id, v.file_hashes->>'cv_pdf', v.file_hashes->>'cover_letter_pdf', a.receipt_id, a.confirmation_source, coalesce(a.submitted_at, a.created_at)
  from applications a join job_postings j on j.id = a.job_id left join cv_variants v on v.id = a.cv_variant_id
  where a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED') order by a.id
  on conflict do nothing;

-- 3. Platform health. One platform in trouble stops only its own work.
create table platform_health (
  platform text primary key check (platform ~ '^(linkedin|kariyer\.net|indeed|glassdoor|email|company:[a-z0-9.-]{3,80})$'),
  status text not null default 'HEALTHY' check (status in ('HEALTHY','AUTH_REQUIRED','MFA_REQUIRED','CAPTCHA_REQUIRED','RATE_LIMITED',
    'ACCOUNT_RESTRICTED','ACCESS_NOT_PERMITTED','NETWORK_ERROR','MAINTENANCE','SESSION_EXPIRED','DISABLED')),
  failures int not null default 0,
  episode int not null default 0,          -- grows with every new kind of trouble; one task per episode
  last_ok_at timestamptz,
  last_error text,
  last_error_at timestamptz,
  session_checked_at timestamptz,
  retry_at timestamptz,                    -- null with a trouble status: only a person or a fresh report opens it again
  updated_by text not null default 'migration',
  updated_at timestamptz not null default now()
);
insert into platform_health (platform) values ('linkedin'), ('kariyer.net'), ('indeed'), ('glassdoor'), ('email');

-- 1: recovers by itself. 2: postponed. 3: a person is needed. 0: fine, or switched off by the owner.
create function platform_level(p_status text) returns int language sql immutable as $$
  select case when p_status = 'NETWORK_ERROR' then 1 when p_status in ('RATE_LIMITED','MAINTENANCE') then 2
    when p_status in ('HEALTHY','DISABLED') then 0 else 3 end
$$;

-- May work go to this platform now? A circuit breaker: closed while healthy, open until retry_at, then one more try.
create function platform_open(p_platform text) returns boolean language sql stable set search_path = aky as $$
  select coalesce((select status = 'HEALTHY' or (platform_level(status) in (1,2) and (retry_at is null or retry_at <= now()))
    from platform_health where platform = p_platform), true)
$$;

create function platform_waiting(p_platform text, p_dry boolean) returns int language sql stable set search_path = aky as $$
  select count(*)::int from applications a join job_postings j on j.id = a.job_id
   where a.dry_run = p_dry and a.state in ('SUBMIT_READY','MANUAL_ONLY') and j.status <> 'CLOSED' and platform_of(j.apply_url) = p_platform
$$;

create function platform_report(p_platform text, p_status text, p_by text) returns platform_health
language plpgsql set search_path = aky as $$
declare h platform_health; old platform_health; lvl int := platform_level(p_status); wait interval; dry boolean; n int;
begin
  insert into platform_health (platform) values (p_platform) on conflict do nothing;
  select * into old from platform_health where platform = p_platform for update;
  select bridge_mode = 'DRY_RUN' into dry from automation_state;
  h := old;
  h.status := p_status; h.updated_by := p_by; h.updated_at := now(); h.session_checked_at := now();
  if p_status = 'HEALTHY' then
    h.failures := 0; h.retry_at := null; h.last_ok_at := now();
  else
    h.failures := old.failures + 1; h.last_error := p_status; h.last_error_at := now();
    if old.status <> p_status then h.episode := old.episode + 1; end if;
    -- exponential backoff with jitter; a single network hiccup does not open the breaker
    wait := case lvl when 1 then case when h.failures < 3 then interval '0' else least(interval '1 minute' * power(2, least(h.failures - 3, 10)), interval '1 hour') end
      when 2 then least(interval '15 minutes' * power(2, least(h.failures - 1, 10)), interval '12 hours') end;
    h.retry_at := now() + wait * (0.8 + random() * 0.4);
  end if;
  update platform_health set (status, failures, episode, last_ok_at, last_error, last_error_at, session_checked_at, retry_at, updated_by, updated_at)
    = (h.status, h.failures, h.episode, h.last_ok_at, h.last_error, h.last_error_at, h.session_checked_at, h.retry_at, h.updated_by, h.updated_at)
    where platform = p_platform;

  -- One task per platform and kind of trouble, however many jobs wait. A solved problem closes it.
  update manual_actions set resolved_at = now()
    where action_key like '%platform:' || p_platform || ':%' and resolved_at is null
      and action_key not like '%platform:' || p_platform || ':' || p_status || ':%';
  if lvl = 3 then
    n := platform_waiting(p_platform, dry);
    insert into manual_actions (action_key, reason, instructions, dry_run, priority)
      values (case when dry then 'dry:' else '' end || 'platform:' || p_platform || ':' || p_status || ':' || h.episode,
        case when p_status = 'ACCOUNT_RESTRICTED' then 'PLATFORM_SECURITY' else 'PLATFORM_SESSION' end,
        case p_status when 'ACCOUNT_RESTRICTED' then p_platform || ' hesabı kısıtlanmış görünüyor. Hesabını ve güvenlik bildirimlerini hemen kontrol et'
          when 'ACCESS_NOT_PERMITTED' then p_platform || ' erişime izin vermiyor. Başvurular elle yapılmalı'
          when 'CAPTCHA_REQUIRED' then p_platform || ' doğrulama (CAPTCHA) istiyor. Tarayıcıda kendin geç'
          when 'MFA_REQUIRED' then p_platform || ' ikinci adım doğrulaması istiyor'
          else p_platform || ' oturumu yenilenmeli' end || ' — ' || n || ' işlem bekliyor.',
        dry, case when p_status = 'ACCOUNT_RESTRICTED' then 1 else 2 end)
      on conflict (action_key) do update set instructions = excluded.instructions, resolved_at = null;
  end if;
  if old.status <> p_status then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('platform_health', p_platform, case when p_status = 'HEALTHY' then 'PLATFORM_RECOVERED' else 'PLATFORM_TROUBLE' end,
        jsonb_build_object('from', old.status, 'to', p_status, 'level', lvl), p_by);
  end if;
  return h;
end $$;

-- The number of waiting jobs in an open platform task follows the facts.
create function refresh_platform_tasks() returns int language plpgsql set search_path = aky as $$
declare n int;
begin
  with x as (
    select id, regexp_replace(instructions, '— [0-9]+ işlem', '— ' || platform_waiting(substring(action_key from '^(?:dry:)?platform:(.+):[A-Z_]+:[0-9]+$'), dry_run) || ' işlem') as text
    from manual_actions where reason in ('PLATFORM_SESSION','PLATFORM_SECURITY') and resolved_at is null
  )
  update manual_actions m set instructions = x.text from x where m.id = x.id and m.instructions <> x.text;
  get diagnostics n = row_count;
  return n;
end $$;

-- 4. Everything that has to be true before something is sent. An empty list means yes.
create function name_key_of(p text) returns text language sql immutable as $$
  select regexp_replace(translate(lower(replace(coalesce(p, ''), 'İ', 'i')), 'çğışöü', 'cgisou'), '[^a-z0-9]', '', 'g')
$$;

create function submission_blockers(p_job bigint, p_url text, p_account text, p_dry boolean, p_own bigint default null) returns text[]
language plpgsql stable set search_path = aky as $$
declare j job_postings; c job_postings; a applications; v cv_variants; st automation_state; h platform_health;
  opp bigint; plat text := platform_of(p_url); key text; out text[] := '{}';
begin
  select * into j from job_postings where id = p_job;
  if not found then return array['UNKNOWN_JOB']; end if;
  opp := coalesce(j.duplicate_of, j.id);
  select * into c from job_postings where id = opp;
  key := target_key(p_url, opp);
  select * into st from automation_state;
  if st.global_state <> 'RUNNING' then out := out || 'STOPPED'::text; end if;
  if (st.bridge_mode = 'DRY_RUN') <> p_dry then out := out || 'MODE_MISMATCH'::text; end if;
  if (select requested from motors where name = 'browser') = 'OFF' then out := out || 'MOTOR_OFF'::text; end if;
  if coalesce(p_url, '') !~* '^(https://[a-z0-9.-]+\.[a-z]{2,}([/?#][^[:space:]]*)?|mailto:[^[:space:]@]+@[a-z0-9.-]+\.[a-z]{2,})$' then out := out || 'UNSAFE_TARGET'::text; end if;
  if c.status = 'CLOSED' or j.status = 'CLOSED' then out := out || 'POSTING_CLOSED'::text; end if;
  if greatest(c.last_seen, j.last_seen) < now() - interval '30 days' then out := out || 'POSTING_STALE'::text; end if;
  if c.status not in ('SHORTLISTED','CLOSED') then out := out || 'NOT_SHORTLISTED'::text; end if;
  select * into a from applications where job_id = opp and dry_run = p_dry and submission_intent = 'initial';
  select * into v from cv_variants where id = a.cv_variant_id;
  if v.id is null then out := out || 'CV_NOT_READY'::text;
  elsif v.job_id <> opp then out := out || 'CV_OF_ANOTHER_JOB'::text;
  elsif not v.passed then out := out || 'CV_NOT_PASSED'::text;
  elsif v.job_revision <> c.revision then out := out || 'CV_STALE'::text;
  elsif v.files_deleted_at is not null or v.file_hashes->>'cv_pdf' is null
      or exists (select 1 from cv_files f where f.variant_id = v.id and f.deleted_at is null and (f.missing_since is not null or f.damaged_at is not null)) then
    out := out || 'CV_FILES_MISSING'::text;
  end if;
  if a.id is not null and exists (select 1 from form_questions q where q.application_id = a.id and q.answered_at is null) then out := out || 'UNANSWERED_QUESTION'::text; end if;
  if not platform_open(plat) then
    select * into h from platform_health where platform = plat;
    out := out || ('PLATFORM_' || h.status);
  end if;
  if exists (select 1 from submissions s where s.target_key = key and s.account = p_account and s.dry_run = p_dry
      and s.state not in ('NOT_SENT','RELEASED') and s.id is distinct from p_own) then out := out || 'TARGET_ALREADY_USED'::text;
  elsif exists (select 1 from submissions s where s.opportunity_id = opp and s.platform = plat and s.account = p_account and s.dry_run = p_dry
      and s.state not in ('NOT_SENT','RELEASED') and s.id is distinct from p_own) then out := out || 'CHANNEL_ALREADY_USED'::text;
  end if;
  return out;
end $$;

-- A reservation that ran out before the button is free again. After the button nobody knows: a person looks.
create function expire_submissions() returns int language plpgsql set search_path = aky as $$
declare s submissions; n int := 0;
begin
  for s in select * from submissions where state in ('RESERVED','SUBMITTING') and token_id is not null and expires_at <= now() for update skip locked loop
    update submissions set state = case when s.state = 'RESERVED' then 'RELEASED' else 'RECONCILIATION_REQUIRED' end, updated_at = now() where id = s.id;
    if s.state = 'SUBMITTING' then perform ask_receipt(s.id); end if;
    n := n + 1;
  end loop;
  return n;
end $$;

create function ask_receipt(p_submission bigint) returns void language sql set search_path = aky as $$
  insert into manual_actions (action_key, reason, instructions, dry_run, priority, job_id, original_url)
    select case when dry_run then 'dry:' else '' end || 'reconcile:' || id, 'CHECK_RECEIPT',
      'Başvurunun gidip gitmediği belli değil (' || platform || ', kayıt ' || id || '). Portalı veya e-postanı kontrol et. Sonucu yazmadan yeniden başvurma.',
      dry_run, 1, opportunity_id, target_url from submissions where id = p_submission
  on conflict (action_key) do nothing
$$;

-- The owner's verdict on an uncertain attempt that has no application record of its own.
create function resolve_submission(p_id bigint, p_receipt text) returns text language plpgsql set search_path = aky as $$
declare s submissions;
begin
  select * into s from submissions where id = p_id for update;
  if not found or s.state <> 'RECONCILIATION_REQUIRED' or s.application_id is not null then raise exception 'NOT_WAITING_FOR_A_VERDICT'; end if;
  if p_receipt is not null and (length(trim(p_receipt)) < 3 or (not s.dry_run and upper(p_receipt) like 'SIM-%')) then raise exception 'BAD_RECEIPT'; end if;
  update submissions set state = case when p_receipt is null then 'NOT_SENT' else 'CONFIRMED' end, receipt_id = trim(p_receipt),
    confirmation_source = case when p_receipt is not null then 'USER_CONFIRMED' end, updated_at = now() where id = p_id;
  update manual_actions set resolved_at = now() where action_key in ('reconcile:' || p_id, 'dry:reconcile:' || p_id) and resolved_at is null;
  insert into audit_log (entity_type, entity_id, event_code, actor) values ('submissions', p_id::text, 'SUBMISSION_RESOLVED', 'owner');
  return case when p_receipt is null then 'NOT_SENT' else 'CONFIRMED' end;
end $$;

-- 5. A damaged or lost CV file is marked; the engine makes the same pack again on its next run.
alter table cv_files add column damaged_at timestamptz;
alter table cv_variants add column restore_wanted_at timestamptz;  -- a later channel needs a pack whose time to stay was over

-- 6. The bridge, with the new paths in front of it. Everything else goes through unchanged.
alter function bridge(text, text, text, jsonb, jsonb, text) rename to bridge_before_channels;
revoke all on function bridge_before_channels(text, text, text, jsonb, jsonb, text) from public, aky_bridge;

create function submission_files(p_variant bigint) returns jsonb language sql stable set search_path = aky as $$
  select jsonb_agg(jsonb_build_object('kind', k.key, 'path', k.value, 'name', regexp_replace(k.value, '^.*/', ''), 'sha256', v.file_hashes->>k.key) order by k.key)
    from cv_variants v, jsonb_each_text(v.storage_keys) k where v.id = p_variant
$$;

create function bridge_channels(t api_tokens, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql set search_path = aky as $$
declare st automation_state; s submissions; h platform_health; j job_postings; c companies; v cv_variants; old api_idempotency;
  out jsonb; code int := 200; hash text; x text; acct text; url text; sid bigint; jid bigint; opp bigint; blockers text[]; dry boolean; action text;
begin
  action := case when p_path = '/v3/platforms' then 'platforms' when p_path = '/v3/platforms/status' then 'platform-status'
    when p_path = '/v3/submissions' then 'reserve' else substring(p_path from '^/v3/submissions/[0-9]{1,15}/([a-z-]+)$') end;
  if action is null or (p_method = 'GET') <> (action in ('platforms','documents')) then perform bridge_fail(404, 'UNKNOWN_PATH'); end if;
  if not (case action when 'platforms' then 'read' when 'documents' then 'pack' when 'reserve' then 'pack' when 'document-problem' then 'pack'
      else 'result' end) = any(t.scopes) then perform bridge_fail(403, 'SCOPE_MISSING'); end if;
  select * into st from automation_state;
  dry := st.bridge_mode = 'DRY_RUN';
  p_body := coalesce(p_body, '{}'); p_query := coalesce(p_query, '{}');
  if jsonb_typeof(p_body) <> 'object' then perform bridge_fail(422, 'BODY_NOT_AN_OBJECT'); end if;
  x := case when p_method = 'POST' then p_body->>'mode' else p_query->>'mode' end;
  if x is distinct from st.bridge_mode then perform bridge_fail(403, 'MODE_MISMATCH'); end if;
  if p_method = 'POST' then
    if p_body->>'schema_version' is distinct from '3.0' then perform bridge_fail(422, 'SCHEMA_VERSION'); end if;
    if p_key is null or length(p_key) not between 8 and 200 then perform bridge_fail(422, 'IDEMPOTENCY_KEY_MISSING'); end if;
    hash := encode(sha256(convert_to(p_path || p_body::text, 'UTF8')), 'hex');
    insert into api_idempotency (token_id, key, payload_hash) values (t.id, p_key, hash) on conflict do nothing;
    if not found then
      select * into old from api_idempotency where token_id = t.id and key = p_key;
      if old.payload_hash <> hash then perform bridge_fail(409, 'IDEMPOTENCY_KEY_REUSED'); end if;
      return jsonb_build_object('status', old.status, 'body', old.body);
    end if;
  end if;
  perform expire_submissions();

  if action = 'platforms' then
    select jsonb_build_object('platforms', coalesce(jsonb_agg(jsonb_build_object('platform', platform, 'status', status,
      'open', platform_open(platform), 'retry_at', retry_at, 'session_checked_at', session_checked_at) order by platform), '[]')) into out from platform_health;

  elsif action = 'platform-status' then
    x := coalesce(p_body->>'platform', '');
    if x !~ '^(linkedin|kariyer\.net|indeed|glassdoor|email|company:[a-z0-9.-]{3,80})$' then perform bridge_fail(422, 'BAD_PLATFORM'); end if;
    if coalesce(p_body->>'status', '') not in ('HEALTHY','AUTH_REQUIRED','MFA_REQUIRED','CAPTCHA_REQUIRED','RATE_LIMITED','ACCOUNT_RESTRICTED',
      'ACCESS_NOT_PERMITTED','NETWORK_ERROR','MAINTENANCE','SESSION_EXPIRED') then perform bridge_fail(422, 'BAD_STATUS'); end if;
    if (select status from platform_health where platform = x) = 'DISABLED' then perform bridge_fail(403, 'PLATFORM_DISABLED'); end if;
    h := platform_report(x, p_body->>'status', 'agent:' || t.operator_id);
    out := jsonb_build_object('platform', h.platform, 'status', h.status, 'open', platform_open(h.platform), 'retry_at', h.retry_at);

  elsif action = 'reserve' then
    if not dry then perform bridge_fail(403, 'SUBMISSIONS_ARE_DRY_RUN_ONLY'); end if;
    if coalesce(p_body->>'job_id', '') !~ '^[0-9]{1,15}$' then perform bridge_fail(422, 'BAD_FIELDS'); end if;
    jid := (p_body->>'job_id')::bigint; url := coalesce(p_body->>'target_url', ''); acct := coalesce(p_body->>'account', 'primary');
    if length(url) > 2000 or acct !~ '^[a-z0-9_-]{1,40}$' then perform bridge_fail(422, 'BAD_FIELDS'); end if;
    select * into j from job_postings where id = jid;
    if not found then perform bridge_fail(404, 'UNKNOWN_JOB'); end if;
    opp := coalesce(j.duplicate_of, j.id);
    select * into j from job_postings where id = opp for update;  -- two agents on one opportunity are served one after the other
    select * into c from companies where id = j.company_id;
    blockers := submission_blockers(jid, url, acct, dry);
    -- what the operator sees on the form must be this company and this position
    x := name_key_of(p_body->>'company');
    if length(x) < 2 or not (strpos(x, name_key_of(c.legal_name)) > 0 or strpos(name_key_of(c.legal_name), x) > 0) then blockers := blockers || 'COMPANY_MISMATCH'::text; end if;
    x := name_key_of(p_body->>'title');
    if length(x) < 4 or not (strpos(x, name_key_of(j.title)) > 0 or strpos(name_key_of(j.title), x) > 0) then blockers := blockers || 'TITLE_MISMATCH'::text; end if;
    if cardinality(blockers) > 0 then
      code := 409; out := jsonb_build_object('error', blockers[1], 'blockers', to_jsonb(blockers));
      if blockers = array['CV_FILES_MISSING'] then  -- nothing else stands in the way: the engine makes the same pack again
        update cv_variants set restore_wanted_at = now() where files_deleted_at is not null
          and id = (select cv_variant_id from applications where job_id = opp and dry_run = dry and submission_intent = 'initial');
      end if;
    else
      select cv.* into v from applications a join cv_variants cv on cv.id = a.cv_variant_id
        where a.job_id = opp and a.dry_run = dry and a.submission_intent = 'initial';
      insert into submissions (opportunity_id, platform, target_key, account, target_url, dry_run, state, cv_variant_id, cv_sha256, cover_sha256, token_id, fencing_token, expires_at)
        values (opp, platform_of(url), target_key(url, opp), acct, url, dry, 'RESERVED', v.id, v.file_hashes->>'cv_pdf', v.file_hashes->>'cover_letter_pdf',
          t.id, nextval('fencing_seq'), least(now() + interval '15 minutes', t.expires_at)) returning * into s;
      out := jsonb_build_object('submission_id', s.id, 'opportunity_id', opp, 'job_id', jid, 'platform', s.platform, 'fencing_token', s.fencing_token,
        'expires_at', s.expires_at, 'revision', j.revision, 'cv_version', v.version, '_files', submission_files(v.id));
    end if;

  else
    sid := split_part(p_path, '/', 4)::bigint;
    select * into s from submissions where id = sid and token_id = t.id and dry_run = dry for update;
    x := case when p_method = 'POST' then p_body->>'fencing_token' else p_query->>'fencing_token' end;
    if not found or s.fencing_token::text is distinct from x or s.state not in ('RESERVED','SUBMITTING') or s.expires_at <= now() then
      perform bridge_fail(409, 'LEASE_LOST'); end if;
    if action = 'documents' then  -- a link that ran out is asked for again
      out := jsonb_build_object('submission_id', s.id, '_files', submission_files(s.cv_variant_id));
    elsif action = 'document-problem' then
      x := coalesce(p_body->>'problem', '');
      if x not in ('HASH_MISMATCH','FILE_MISSING','UNSUPPORTED_FORMAT') then perform bridge_fail(422, 'BAD_PROBLEM'); end if;
      if s.state <> 'RESERVED' then perform bridge_fail(409, 'ALREADY_SUBMITTING'); end if;
      if x <> 'UNSUPPORTED_FORMAT' then update cv_files set damaged_at = now() where variant_id = s.cv_variant_id and deleted_at is null; end if;
      update submissions set state = 'RELEASED', updated_at = now() where id = s.id;
      out := jsonb_build_object('submission_id', s.id, 'state', 'RELEASED', 'next', case when x = 'UNSUPPORTED_FORMAT' then 'MANUAL' else 'RETRY_AFTER_ENGINE_RUN' end);
    elsif action = 'submitting' then  -- the last look before the button
      if s.state <> 'RESERVED' then perform bridge_fail(409, 'ALREADY_SUBMITTING'); end if;
      blockers := submission_blockers(s.opportunity_id, s.target_url, s.account, s.dry_run, s.id);
      if s.cv_variant_id is distinct from (select cv_variant_id from applications where job_id = s.opportunity_id and dry_run = dry and submission_intent = 'initial') then
        blockers := blockers || 'CV_CHANGED'::text; end if;
      if cardinality(blockers) > 0 then
        code := 409; out := jsonb_build_object('error', blockers[1], 'blockers', to_jsonb(blockers));
        update submissions set state = 'RELEASED', updated_at = now() where id = s.id;
      else
        update submissions set state = 'SUBMITTING', expires_at = least(now() + interval '15 minutes', t.expires_at), updated_at = now() where id = s.id returning * into s;
        out := jsonb_build_object('submission_id', s.id, 'state', s.state, 'expires_at', s.expires_at);
      end if;
    elsif action = 'result' then
      x := p_body->>'outcome';
      if x = 'NOT_SENT' then
        if s.state = 'SUBMITTING' then perform bridge_fail(409, 'ONLY_UNCERTAIN_AFTER_SUBMITTING'); end if;
        update submissions set state = 'RELEASED', updated_at = now() where id = s.id;
      elsif x in ('CONFIRMED','UNCERTAIN') then
        if s.state <> 'SUBMITTING' then perform bridge_fail(409, 'SUBMITTING_NOT_ANNOUNCED'); end if;
        if x = 'CONFIRMED' then
          if coalesce(p_body->'receipt'->>'kind', '') <> 'SIMULATED' or upper(coalesce(p_body->'receipt'->>'id', '')) not like 'SIM-%'
              or length(p_body->'receipt'->>'id') > 300 then perform bridge_fail(422, 'DRY_RUN_TAKES_ONLY_SIM_RECEIPTS'); end if;
          update submissions set state = 'CONFIRMED', receipt_id = p_body->'receipt'->>'id', confirmation_source = 'SIMULATED', updated_at = now() where id = s.id;
        else
          update submissions set state = 'RECONCILIATION_REQUIRED', updated_at = now() where id = s.id;
          perform ask_receipt(s.id);
        end if;
      else perform bridge_fail(422, 'BAD_OUTCOME'); end if;
      out := jsonb_build_object('submission_id', s.id, 'state', (select state from submissions where id = s.id));
    else perform bridge_fail(404, 'UNKNOWN_PATH');
    end if;
  end if;

  if p_method = 'POST' then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('submissions', coalesce(s.id::text, '-'), 'BRIDGE_' || upper(replace(action, '-', '_')),
        jsonb_strip_nulls(jsonb_build_object('mode', st.bridge_mode, 'code', out->>'error')), 'agent:' || t.operator_id);
    update api_idempotency set status = code, body = out where token_id = t.id and key = p_key;
  end if;
  return jsonb_build_object('status', code, 'body', out);
end $$;

create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare t api_tokens; out jsonb; x text; code int; jid bigint; l job_leases; blockers text[]; url text;
begin
  if p_path ~ '^/v3/(platforms(/status)?|submissions(/[0-9]{1,15}/[a-z-]+)?)$' or (p_method = 'POST' and p_path ~ '^/v3/jobs/[0-9]{1,15}/submitting$')
      or (p_method = 'GET' and p_path ~ '^/v3/jobs/[0-9]{1,15}/pack$') then
    out := bridge_before_channels(p_token, 'GET', '/v3/doctor', '{}', '{}', null);  -- token, rate limit
    if out->>'status' <> '200' then return out; end if;
    select k.* into t from api_tokens k where k.token_hash = secret_hash(p_token) or k.id = (select s.token_id from access_tokens a
      join service_sessions s on s.id = a.session_id where a.token_hash = secret_hash(p_token));
    if p_path ~ '^/v3/jobs/' then
      -- the job-level path: before its documents and before its button, the same two questions: platform health and a used target
      jid := split_part(p_path, '/', 4)::bigint;
      select * into l from job_leases where id::text = case when p_method = 'GET' then p_query->>'lease_id' else p_body->>'lease_id' end
        and job_id = jid and token_id = t.id and state = 'ACTIVE';
      if found then
        select apply_url into url from job_postings where id = jid;
        select array_agg(b) into blockers from unnest(submission_blockers(jid, url, 'primary', l.dry_run)) b
          where b like 'PLATFORM\_%' or b in ('TARGET_ALREADY_USED','CHANNEL_ALREADY_USED');
        if blockers is not null then return jsonb_build_object('status', 409, 'body', jsonb_build_object('error', blockers[1])); end if;
      end if;
      return bridge_before_channels(p_token, p_method, p_path, p_query, p_body, p_key);
    end if;
    begin
      return bridge_channels(t, p_method, p_path, p_query, p_body, p_key);
    exception
      when unique_violation then x := 'TARGET_ALREADY_USED'; code := 409;
      when others then
        if sqlstate not like 'AK%' then return jsonb_build_object('status', 503, 'body', jsonb_build_object('error', 'DEGRADED', 'code', sqlstate)); end if;
        x := sqlerrm; code := substr(sqlstate, 3)::int;
    end;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('bridge', '-', 'BRIDGE_REFUSED', jsonb_build_object('code', x), 'agent:' || t.operator_id);
    return jsonb_build_object('status', code, 'body', jsonb_build_object('error', x));
  end if;
  return bridge_before_channels(p_token, p_method, p_path, p_query, p_body, p_key);
end $$;
revoke all on function bridge(text, text, text, jsonb, jsonb, text), bridge_channels(api_tokens, text, text, jsonb, jsonb, text) from public;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;

-- 7. The panel: one more key in the overview. Reading only.
create function panel_operations() returns jsonb language sql stable set search_path = aky as $$
select jsonb_build_object(
  'opportunities', (select count(*) from job_postings where duplicate_of is null and status <> 'DUPLICATE'),
  'applications', (select coalesce(jsonb_agg(x order by x.world, x.platform), '[]') from (
     select case when dry_run then 'SIMULATED' else 'REAL' end as world, platform, count(*) filter (where state = 'CONFIRMED') as confirmed,
       count(*) filter (where state in ('SUBMITTING','RECONCILIATION_REQUIRED')) as unclear, count(distinct opportunity_id) as opportunities
     from submissions where state in ('CONFIRMED','SUBMITTING','RECONCILIATION_REQUIRED') group by 1, 2) x),
  'platforms', (select jsonb_agg(jsonb_build_object('platform', h.platform, 'status', h.status, 'level', platform_level(h.status), 'open', platform_open(h.platform),
     'last_ok_at', h.last_ok_at, 'last_error', h.last_error, 'last_error_at', h.last_error_at, 'checked_at', h.session_checked_at, 'retry_at', h.retry_at,
     'waiting', platform_waiting(h.platform, a.bridge_mode = 'DRY_RUN')) order by h.platform) from platform_health h cross join automation_state a),
  'packs_waiting', (select count(*) from applications a join automation_state s on a.dry_run = (s.bridge_mode = 'DRY_RUN') where a.state in ('TAILORING','DOCUMENTS_FAILED')),
  'packs_damaged', (select count(distinct variant_id) from cv_files where deleted_at is null and (damaged_at is not null or missing_since is not null)),
  'recovered_7d', (select count(*) from audit_log where event_code in ('PLATFORM_RECOVERED','CV_RECOVERED') and occurred_at > now() - interval '7 days'),
  'postponed', (select count(*) from platform_health where platform_level(status) in (1,2) and not platform_open(platform))
     + (select count(*) from work_queue where state = 'PENDING' and retry_count > 0),
  'for_owner', (select count(*) from manual_actions m join automation_state s on m.dry_run = (s.bridge_mode = 'DRY_RUN') where m.resolved_at is null),
  'uncertain', (select count(*) from submissions where state = 'RECONCILIATION_REQUIRED'),
  'at', now())
$$;
alter function panel_overview() rename to panel_overview_before_operations;
create function panel_overview() returns jsonb language sql stable set search_path = aky as $$
  select panel_overview_before_operations() || jsonb_build_object('operations', panel_operations())
$$;

do $$ declare t text; begin
  foreach t in array array['submissions','platform_health'] loop
    execute format('alter table aky.%I enable row level security', t);
    execute format('grant select on aky.%I to aky_dashboard', t);
    execute format('create policy dashboard_read on aky.%I for select to aky_dashboard using ((select aky.dashboard_allowed()))', t);
  end loop;
end $$;
grant select on work_queue to aky_dashboard;
do $$ begin
  if not exists (select 1 from pg_policies where schemaname = 'aky' and tablename = 'work_queue' and policyname = 'dashboard_read') then
    create policy dashboard_read on work_queue for select to aky_dashboard using ((select aky.dashboard_allowed()));
  end if;
end $$;
revoke all on function panel_overview(), panel_operations(), platform_of(text), target_key(text, bigint), platform_level(text), platform_open(text),
  platform_waiting(text, boolean), platform_report(text, text, text), refresh_platform_tasks(), name_key_of(text), submission_blockers(bigint, text, text, boolean, bigint),
  expire_submissions(), ask_receipt(bigint), resolve_submission(bigint, text), submission_files(bigint), mirror_application() from public;
grant execute on function panel_overview(), panel_operations(), platform_of(text), platform_level(text), platform_open(text), platform_waiting(text, boolean) to aky_dashboard;

-- The existing Todoist tasks of a platform are kept up to date and closed when the problem is gone.
alter table manual_actions add column task_text text, add column task_closed_at timestamptz;
