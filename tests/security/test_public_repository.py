"""What a stranger can read once the repository, its runs and their files are public."""

import subprocess
import sys

import demo
import pytest

from aky_job_engine import cli
from aky_job_engine.adapters import gmail
from aky_job_engine.settings import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import secret_scan


@pytest.fixture
def runner(conn, settings, monkeypatch, tmp_path):
    demo.pipeline(conn, settings)
    conn.commit()
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("CANDIDATE_EMAIL", "me@example.invalid")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    names = [r["x"] for r in conn.execute("select title as x from job_postings union select legal_name from companies where id in (select company_id from job_postings)").fetchall()]  # fmt: skip
    assert names
    return names, tmp_path / "summary.md"


def test_run_summary_names_no_posting(runner, capsys):
    names, summary = runner
    assert cli.main(["report"]) == 0
    seen = capsys.readouterr().out + summary.read_text()
    assert "Kaynaklar" in seen and not [n for n in names if n in seen]
    assert "başvuru" not in seen.lower() and "Uygun" not in seen


def test_queue_goes_to_the_owner_not_to_the_log(runner, monkeypatch, capsys, conn):
    names, _ = runner
    sent = []
    monkeypatch.setattr(gmail.Gmail, "send", lambda self, to, subject, body, key, **k: sent.append((to, body)) or "1")
    assert cli.main(["queue"]) == 0
    seen = capsys.readouterr().out
    assert not [n for n in names if n in seen]
    waiting = conn.execute("select count(*) as n from manual_actions where resolved_at is null").fetchone()["n"]
    assert len(sent) == (1 if waiting else 0) and f'"rows": {waiting}' in seen
    assert all(to == "me@example.invalid" for to, _ in sent)


def test_backup_is_never_left_on_the_runner(settings, monkeypatch, capsys, conn, tmp_path):
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    monkeypatch.delenv("SUPABASE_STORAGE_CREDENTIAL", raising=False)
    (tmp_path / "x.enc").write_bytes(b"x")
    assert cli.main(["store-backup", str(tmp_path / "x.enc")]) == 1
    assert "STORAGE_NOT_CONFIGURED" in capsys.readouterr().err


def test_scan_knows_private_files_and_new_tokens():
    bad = {"private/cv.pdf", "x.docx", "a/aky.enc", ".env", "sub/.env.local", "k.pem", "d.sqlite"}
    assert len(secret_scan.private_files(bad)) == len(bad)
    assert secret_scan.private_files({"examples/profile/cover.pdf", ".env.example", "src/a.py", "docs/keys.md"}) == []
    assert secret_scan.scan("x", "aky_" + "0" * 64) == [] and secret_scan.scan("x", "aky_" + "ab" * 32)
    assert secret_scan.scan("x", "sbp_" + "0a" * 20)


def test_ignored_files_cover_what_the_scan_forbids():
    for name in (
        "cv.pdf",
        "x.docx",
        "aky.enc",
        ".env",
        ".env.local",
        "k.pem",
        "k.key",
        "x.zip",
        "private/keys.txt",
        "var/a",
    ):
        assert subprocess.run(["git", "check-ignore", "-q", "--no-index", name], cwd=ROOT).returncode == 0, name  # noqa: S603, S607
