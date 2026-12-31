-- A lasting identity for a machine. The owner creates it once; the machine turns its service secret into access tokens
-- that live 30 minutes, as often as it needs. The secret opens one path, POST /v3/token, and nothing else.
-- No application, posting or file is touched, and tokens issued by hand keep working.
-- Undo: supabase/rollback/0012_service_identity.sql
set search_path = aky;

create table service_accounts (
  operator_id text primary key check (operator_id ~ '^[a-z0-9_-]{2,40}$'),
  scopes text[] not null check (scopes <@ array['read','intake','claim','write_jd','pack','result'] and cardinality(scopes) > 0),
  -- On purpose there is no LIVE here. A machine that may write real records needs its own migration and its own identity.
  mode text not null default 'DRY_RUN' check (mode = 'DRY_RUN'),
  created_at timestamptz not null default now()
);
create table service_credentials (
  id bigint generated always as identity primary key,
  operator_id text not null references service_accounts(operator_id),
  secret_hash text not null unique,
  created_at timestamptz not null default now(),
  valid_until timestamptz,  -- null: until the owner rotates or revokes it
  last_used_at timestamptz
);
create index credential_operator on service_credentials (operator_id);
-- One run of the operator. Leases and idempotency keys belong to its api_tokens row, so they outlive every renewal.
create table service_sessions (
  id uuid primary key default gen_random_uuid(),
  token_id bigint not null unique references api_tokens(id),
  credential_id bigint not null references service_credentials(id),
  created_at timestamptz not null default now()
);
create index session_credential on service_sessions (credential_id);
create table access_tokens (
  token_hash text primary key,
  session_id uuid not null references service_sessions(id),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null check (expires_at <= created_at + interval '1 hour')
);
create index access_session on access_tokens (session_id);
create index access_created on access_tokens (created_at);

create function new_secret() returns text language sql volatile set search_path = aky as $$
  select 'aky_' || replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '')
$$;
create function secret_hash(p text) returns text language sql immutable set search_path = aky as $$
  select encode(sha256(convert_to(p, 'UTF8')), 'hex')
$$;

-- POST /v3/token. Asking twice is harmless: each answer is another valid token of the same or of a new session.
create function service_token(p_secret text, p_body jsonb) returns jsonb
language plpgsql set search_path = aky as $$
declare c service_credentials; a service_accounts; s service_sessions; t api_tokens; raw text := new_secret(); ends timestamptz; x text;
begin
  select * into c from service_credentials where secret_hash = secret_hash(coalesce(p_secret, ''));
  if not found or c.valid_until <= now() then
    return '{"status": 401, "body": {"error": "SERVICE_CREDENTIAL_INVALID"}}';
  end if;
  select * into a from service_accounts where operator_id = c.operator_id for update;  -- renewals of one machine take turns
  select * into c from service_credentials where id = c.id;                            -- it may have been revoked while waiting
  if c.valid_until <= clock_timestamp() then return '{"status": 401, "body": {"error": "SERVICE_CREDENTIAL_INVALID"}}'; end if;
  if (select count(*) from access_tokens q join service_sessions y on y.id = q.session_id join service_credentials z on z.id = y.credential_id
      where z.operator_id = a.operator_id and q.created_at > now() - interval '1 minute') >= 60 then
    return '{"status": 429, "body": {"error": "RATE_LIMIT", "retry_after": 60}}';
  end if;
  if jsonb_typeof(p_body) is distinct from 'object' then return '{"status": 422, "body": {"error": "BODY_NOT_AN_OBJECT"}}'; end if;
  if p_body->>'schema_version' is distinct from '3.0' then return '{"status": 422, "body": {"error": "SCHEMA_VERSION"}}'; end if;
  if p_body->>'mode' is distinct from a.mode or a.mode <> (select bridge_mode from automation_state) then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('service_accounts', a.operator_id, 'SERVICE_REFUSED', '{"code": "MODE_MISMATCH"}', 'agent:' || a.operator_id);
    return '{"status": 403, "body": {"error": "MODE_MISMATCH"}}';
  end if;
  if p_body->>'operator_id' is distinct from a.operator_id then return '{"status": 403, "body": {"error": "OPERATOR_MISMATCH"}}'; end if;

  x := p_body->>'session_id';
  if x is not null then
    select y.* into s from service_sessions y join service_credentials z on z.id = y.credential_id
      where y.id::text = x and z.operator_id = a.operator_id;
    if found then select * into t from api_tokens where id = s.token_id; end if;
    if t.id is null or t.revoked_at is not null or t.expires_at <= now() + interval '1 minute' then
      return '{"status": 409, "body": {"error": "SESSION_ENDED"}}';
    end if;
    update service_sessions set credential_id = c.id where id = s.id;  -- a session survives the rotation of the secret
  else
    s.id := gen_random_uuid();
    insert into api_tokens (token_hash, operator_id, scopes, expires_at, mode)
      values (secret_hash('session:' || s.id), a.operator_id, a.scopes, now() + interval '24 hours', a.mode) returning * into t;
    insert into service_sessions (id, token_id, credential_id) values (s.id, t.id, c.id) returning * into s;
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('service_accounts', a.operator_id, 'SERVICE_SESSION', jsonb_build_object('mode', a.mode), 'agent:' || a.operator_id);
  end if;
  ends := least(now() + interval '30 minutes', t.expires_at);
  delete from access_tokens where expires_at < now() - interval '1 day';
  insert into access_tokens (token_hash, session_id, expires_at) values (secret_hash(raw), s.id, ends);
  update service_credentials set last_used_at = now() where id = c.id;
  return jsonb_build_object('status', 200, 'body', jsonb_build_object('access_token', raw, 'token_type', 'Bearer',
    'expires_in', floor(extract(epoch from ends - now()))::int, 'expires_at', ends, 'session_id', s.id, 'session_expires_at', t.expires_at,
    'operator_id', a.operator_id, 'mode', a.mode, 'scopes', t.scopes));
end $$;

create or replace function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare t api_tokens; ends timestamptz; sid uuid; out jsonb;
begin
  if p_token is null or p_token !~ '^aky_[0-9a-f]{64}$' then return '{"status": 401, "body": {"error": "TOKEN_INVALID_OR_EXPIRED"}}'; end if;
  if p_path = '/v3/token' and p_method = 'POST' then return service_token(p_token, p_body); end if;

  -- An access token stands for its session. bridge_core then sees the session's own api_tokens row.
  select x.session_id, x.expires_at into sid, ends from access_tokens x join service_sessions s on s.id = x.session_id
    join service_credentials c on c.id = s.credential_id
    where x.token_hash = secret_hash(p_token) and x.expires_at > now() and (c.valid_until is null or c.valid_until > now());
  if found then p_token := 'session:' || sid; end if;

  -- An unknown, revoked or expired token gets its 401 from bridge_core.
  select * into t from api_tokens where token_hash = secret_hash(p_token);
  if found and t.revoked_at is null and t.expires_at > now() and t.mode <> (select bridge_mode from automation_state) then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('bridge', '-', 'BRIDGE_REFUSED', jsonb_build_object('code', 'TOKEN_MODE', 'token_mode', t.mode), 'agent:' || t.operator_id);
    return '{"status": 403, "body": {"error": "MODE_MISMATCH"}}';
  end if;
  out := bridge_core(p_token, p_method, p_path, p_query, p_body, p_key);
  if sid is not null and p_path = '/v3/doctor' and out->>'status' = '200' then
    out := jsonb_set(out, '{body,token_expires_at}', to_jsonb(ends));
  end if;
  return out;
end $$;

-- Run by the owner in the SQL editor. Each secret is shown once and stored only as a hash.
create function create_service(p_operator text, p_scopes text[] default array['read','intake','claim','write_jd','pack','result']) returns text
language plpgsql set search_path = aky as $$
declare raw text := new_secret();
begin
  if exists (select 1 from service_credentials where operator_id = p_operator and (valid_until is null or valid_until > now())) then
    raise exception 'SERVICE_EXISTS_USE_ROTATE_SERVICE';
  end if;
  insert into service_accounts (operator_id, scopes) values (p_operator, p_scopes)
    on conflict (operator_id) do update set scopes = excluded.scopes;
  insert into service_credentials (operator_id, secret_hash) values (p_operator, secret_hash(raw));
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('service_accounts', p_operator, 'SERVICE_CREATED', jsonb_build_object('scopes', p_scopes, 'mode', 'DRY_RUN'), 'owner');
  return raw;
end $$;
-- A new secret. The old one still works for p_overlap_hours, so that the machine can be changed over without a gap.
create function rotate_service(p_operator text, p_overlap_hours int default 24) returns text
language plpgsql set search_path = aky as $$
declare raw text := new_secret();
begin
  if p_overlap_hours not between 0 and 168 then raise exception 'OVERLAP_0_TO_168_HOURS'; end if;
  perform 1 from service_accounts where operator_id = p_operator for update;
  update service_credentials set valid_until = least(coalesce(valid_until, 'infinity'), now() + make_interval(hours => p_overlap_hours))
    where operator_id = p_operator and (valid_until is null or valid_until > now());
  if not found then raise exception 'NO_SUCH_SERVICE'; end if;
  insert into service_credentials (operator_id, secret_hash) values (p_operator, secret_hash(raw));
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('service_accounts', p_operator, 'SERVICE_ROTATED', jsonb_build_object('overlap_hours', p_overlap_hours), 'owner');
  return raw;
end $$;
-- Everything of this machine stops at once: its secrets, its sessions and tokens issued by hand under the same name.
create function revoke_service(p_operator text) returns int language plpgsql set search_path = aky as $$
declare n int;
begin
  perform 1 from service_accounts where operator_id = p_operator for update;
  update service_credentials set valid_until = now() where operator_id = p_operator and (valid_until is null or valid_until > now());
  get diagnostics n = row_count;
  perform revoke_tokens(p_operator);
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('service_accounts', p_operator, 'SERVICE_REVOKED', jsonb_build_object('secrets', n), 'owner');
  return n;
end $$;

do $$ declare t text; begin
  foreach t in array array['service_accounts','service_credentials','service_sessions','access_tokens'] loop
    execute format('alter table aky.%I enable row level security', t);
  end loop;
end $$;
revoke all on function new_secret(), secret_hash(text), service_token(text, jsonb), create_service(text, text[]), rotate_service(text, int),
  revoke_service(text) from public;
