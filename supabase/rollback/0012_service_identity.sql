-- Undo of 0012_service_identity.sql. Every session of a service identity ends; tokens issued by hand keep working.
set search_path = aky;
update api_tokens set revoked_at = now() where id in (select token_id from service_sessions) and revoked_at is null;
create or replace function bridge(p_token text, p_method text, p_path text, p_query jsonb, p_body jsonb, p_key text) returns jsonb
language plpgsql security definer set search_path = aky, pg_temp as $$
declare t api_tokens;
begin
  select * into t from api_tokens where token_hash = encode(sha256(convert_to(coalesce(p_token, ''), 'UTF8')), 'hex');
  if found and t.revoked_at is null and t.expires_at > now() and t.mode <> (select bridge_mode from automation_state) then
    insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
      values ('bridge', '-', 'BRIDGE_REFUSED', jsonb_build_object('code', 'TOKEN_MODE', 'token_mode', t.mode), 'agent:' || t.operator_id);
    return '{"status": 403, "body": {"error": "MODE_MISMATCH"}}';
  end if;
  return bridge_core(p_token, p_method, p_path, p_query, p_body, p_key);
end $$;
drop function revoke_service(text), rotate_service(text, int), create_service(text, text[]), service_token(text, jsonb), secret_hash(text), new_secret();
drop table access_tokens, service_sessions, service_credentials, service_accounts;
delete from schema_migrations where version = '0012_service_identity';
