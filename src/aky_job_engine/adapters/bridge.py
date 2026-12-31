from __future__ import annotations

import httpx


def check(supabase_url: str, client: httpx.Client | None = None) -> str:
    """READY only when the function itself, after asking the database, refuses an unknown token."""
    url = supabase_url.rstrip("/") + "/functions/v1/bridge/v3/doctor"
    try:
        r = (client or httpx.Client(timeout=30)).get(url, headers={"Authorization": "Bearer aky_" + "0" * 64})
    except httpx.HTTPError:
        return "NO_ANSWER"
    if r.headers.get("x-schema-version") != "3.0":  # Supabase answered, not our function
        return {404: "NOT_DEPLOYED", 401: "VERIFY_JWT_IS_ON"}.get(r.status_code, f"HTTP_{r.status_code}")
    return {401: "READY", 503: "NO_DATABASE"}.get(r.status_code, f"HTTP_{r.status_code}")
