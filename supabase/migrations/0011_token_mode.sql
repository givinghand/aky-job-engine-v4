-- A bridge token belongs to one world. Before this, a token followed bridge_mode: a DRY_RUN token would have written real
-- records as soon as the owner turned the bridge to LIVE. Existing tokens become DRY_RUN tokens. No application, posting
-- or file is touched. Undo: supabase/rollback/0011_token_mode.sql
set search_path = aky;

alter table api_tokens add column mode text not null default 'DRY_RUN' check (mode in ('DRY_RUN','LIVE'));

alter function bridge(text, text, text, jsonb, jsonb, text) rename to bridge_core;
revoke all on function bridge_core(text, text, text, jsonb, jsonb, text) from public, aky_bridge;

create function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare t api_tokens;
begin
  -- An unknown, revoked or expired token gets its 401 from bridge_core.
  select * into t from api_tokens where token_hash = encode(sha256(convert_to(coalesce(p_token, ''), 'UTF8')), 'hex');
  if found and t.revoked_at is null and t.expires_at > now() and t.mode <> (select bridge_mode from automation_state) then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('bridge', '-', 'BRIDGE_REFUSED', jsonb_build_object('code', 'TOKEN_MODE', 'token_mode', t.mode), 'agent:' || t.operator_id);
    return '{"status": 403, "body": {"error": "MODE_MISMATCH"}}';
  end if;
  return bridge_core(p_token, p_method, p_path, p_query, p_body, p_key);
end $$;
revoke all on function bridge(text, text, text, jsonb, jsonb, text) from public;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;

drop function issue_token(text, text[], int);
create function issue_token(p_operator text, p_scopes text[], p_hours int default 12, p_mode text default 'DRY_RUN') returns text
language plpgsql set search_path = aky as $$
declare raw text := 'aky_' || replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');
begin
  if p_hours not between 1 and 744 then raise exception 'HOURS_1_TO_744'; end if;
  insert into api_tokens (token_hash, operator_id, scopes, expires_at, mode)
    values (encode(sha256(convert_to(raw, 'UTF8')), 'hex'), p_operator, p_scopes, now() + make_interval(hours => p_hours), p_mode);
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('api_tokens', p_operator, 'TOKEN_ISSUED', jsonb_build_object('scopes', p_scopes, 'hours', p_hours, 'mode', p_mode), 'owner');
  return raw;
end $$;
revoke all on function issue_token(text, text[], int, text) from public;
