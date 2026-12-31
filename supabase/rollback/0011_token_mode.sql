-- Undo of 0011_token_mode.sql. LIVE tokens are revoked first: without the column nothing would tell them apart.
set search_path = aky;
update api_tokens set revoked_at = now() where mode = 'LIVE' and revoked_at is null;
drop function bridge(text, text, text, jsonb, jsonb, text);
alter function bridge_core(text, text, text, jsonb, jsonb, text) rename to bridge;
grant execute on function bridge(text, text, text, jsonb, jsonb, text) to aky_bridge;
drop function issue_token(text, text[], int, text);
create function issue_token(p_operator text, p_scopes text[], p_hours int default 12) returns text
language plpgsql set search_path = aky as $$
declare raw text := 'aky_' || replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');
begin
  if p_hours not between 1 and 744 then raise exception 'HOURS_1_TO_744'; end if;
  insert into api_tokens (token_hash, operator_id, scopes, expires_at)
    values (encode(sha256(convert_to(raw, 'UTF8')), 'hex'), p_operator, p_scopes, now() + make_interval(hours => p_hours));
  insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor)
    values ('api_tokens', p_operator, 'TOKEN_ISSUED', jsonb_build_object('scopes', p_scopes, 'hours', p_hours), 'owner');
  return raw;
end $$;
revoke all on function issue_token(text, text[], int) from public;
alter table api_tokens drop column mode;
delete from schema_migrations where version = '0011_token_mode';
