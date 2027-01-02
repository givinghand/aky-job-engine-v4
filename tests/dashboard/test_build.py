"""What is published: only the shell, only public values, and nothing that could run foreign text as code."""

import base64
import json
import re

import build_dashboard
import pytest
from conftest import KEY

from aky_job_engine.settings import ROOT

URL = "https://abcdefghijklmnopqrst.supabase.co"
SOURCE = sorted(p for p in (ROOT / "dashboard").rglob("*") if p.suffix in {".js", ".html", ".css", ".webmanifest"})


def jwt(role: str) -> str:
    return "x." + base64.urlsafe_b64encode(json.dumps({"role": role}).encode()).decode().rstrip("=") + ".y"


@pytest.mark.parametrize("key", ["sb_secret_" + "x" * 24, jwt("service_role"), "ghp_" + "a" * 36, "hello"])
def test_only_a_public_key_is_published(tmp_path, key):
    with pytest.raises(ValueError, match="NOT_A_PUBLIC_KEY"):
        build_dashboard.build(tmp_path / "out", URL, key, "example/engine")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("url", ["", "http://abcdefghijklmnopqrst.supabase.co", "https://evil.example", URL + "/x"])
def test_only_the_hosted_project_is_asked(tmp_path, url):
    with pytest.raises(ValueError, match="PROJECT_ADDRESS_MISSING"):
        build_dashboard.build(tmp_path / "out", url, KEY, "example/engine")


@pytest.mark.parametrize("key", [KEY, jwt("anon")])
def test_the_published_files(tmp_path, key):
    out = tmp_path / "out"
    names = build_dashboard.build(out, URL, key, "example/engine")
    assert {"index.html", "sw.js", "js/app.js", "app.css", "manifest.webmanifest"} <= set(names)
    assert {p.suffix for p in out.rglob("*") if p.is_file()} == {".html", ".js", ".css", ".webmanifest", ".png"}
    assert f"connect-src {URL};" in (out / "index.html").read_text()
    assert (
        sum(p.stat().st_size for p in out.rglob("*") if p.is_file()) < 200_000
    )  # the list and the posting page; the whole panel is still well under a photo


def test_a_secret_in_the_source_stops_the_build(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.js").write_text("const k = 'sb_secret_" + "x" * 20 + "';")
    monkeypatch.setattr(build_dashboard, "SOURCE", src)
    with pytest.raises(ValueError, match="BUILD_NOT_CLEAN"):
        build_dashboard.build(tmp_path / "out", URL, KEY, "example/engine")
    assert not (tmp_path / "out").exists()


def test_no_way_for_text_to_become_code():
    every = {p.name: p.read_text(encoding="utf-8") for p in SOURCE}
    for name, text in every.items():
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|DOMParser|setAttribute\(\"on", text), name  # fmt: skip
        assert not re.search(r"https?://(?!www\.w3\.org/|github\.com/|app\.todoist\.com/)", text), (
            f"{name}: foreign address"
        )
    page = every["index.html"]
    assert not re.search(r"<script(?![^>]* src=)|\son\w+=|style=|unsafe-", page)
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', page)[1]
    assert (
        policy.startswith("default-src 'none'; script-src 'self';") and "require-trusted-types-for 'script'" in policy
    )


def test_the_panel_writes_through_one_narrow_function_only():
    """Reading, the person's own session and password, and `aky_owner`: the confirmed steps of the owner (migration 0020)
    and the note of an offer (migration 0035)."""
    text = "".join(p.read_text(encoding="utf-8") for p in SOURCE if p.suffix == ".js")
    paths = set(re.findall(r"[\"`](/(?:auth|rest|storage)/v1/[\w/$-]*)", text))
    assert paths == {"/auth/v1/token", "/auth/v1/verify", "/auth/v1/user", "/auth/v1/logout",
                     "/rest/v1/rpc/aky_dashboard", "/rest/v1/rpc/aky_owner", "/rest/v1/rpc/aky_assistant", "/rest/v1/rpc/aky_daily", "/rest/v1/rpc/aky_offer", "/rest/v1/rpc/$", "/storage/v1/object/sign/aky-private/$"}  # fmt: skip
    assert "fetch(" not in text.replace("fetch(SUPABASE_URL + path", "").replace("fetch(e.request)", "").replace(
        "fetch(url, { cache", ""
    )
