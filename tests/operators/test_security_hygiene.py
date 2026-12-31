"""Secret scanning, personal-data redaction, and Cloud-First hygiene tests for operators/."""

from __future__ import annotations

import json
import sys

import yaml

from aky_job_engine.settings import ROOT
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget, format_safe_event

sys.path.insert(0, str(ROOT / "scripts"))
import secret_scan


def test_operator_config_and_events_redact_secrets_and_pii():
    fake_token = "aky_" + ("a" * 64)
    cfg = OperatorConfig(
        bridge_url="https://example.supabase.co/functions/v1/bridge",
        bridge_token=fake_token,
        operator_id="cloud-op",
        mode=OperatorMode.DRY_RUN,
        runtime=RuntimeTarget.CLOUD,
    )
    assert fake_token not in repr(cfg)
    assert fake_token not in json.dumps(cfg.safe_summary())

    line = format_safe_event(
        "job_result_recorded",
        job_id=12,
        outcome="APPLIED_CONFIRMED",
        token=fake_token,
        email="owner@example.invalid",
        phone="+00-555-0100",
        full_name="Private Person",
        title="Secret Role",
        company="Secret Corp",
        url="https://secret.example.invalid/job",
        cookie="sid=secret",
    )
    parsed = json.loads(line)
    assert parsed["job_id"] == 12 and parsed["outcome"] == "APPLIED_CONFIRMED"
    for forbidden in ("token", "email", "phone", "full_name", "title", "company", "url", "cookie"):
        assert forbidden not in parsed
    assert fake_token not in line


def test_operators_tree_passes_secret_and_personal_data_scan():
    operator_files = list((ROOT / "operators").rglob("*")) + list((ROOT / "tests/operators").rglob("*"))
    rel_paths = {p.relative_to(ROOT).as_posix() for p in operator_files if p.is_file() and "__pycache__" not in p.parts}
    assert secret_scan.private_files(rel_paths) == []

    hits: list[str] = []
    for rel in sorted(rel_paths):
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        hits.extend(secret_scan.scan(rel, text))
    assert hits == [], hits


def test_no_powershell_dependency_and_cloud_config_is_cloud_first():
    ps_files = list((ROOT / "operators").rglob("*.ps1")) + list((ROOT / "operators").rglob("*.psm1"))
    assert ps_files == []

    cloud_cfg = yaml.safe_load((ROOT / "operators/cloud/remote_agent_config.yaml").read_text(encoding="utf-8"))
    assert cloud_cfg["defaults"]["mode"] == "DRY_RUN"
    assert cloud_cfg["execution_guarantees"]["local_machine_required"] is False
    assert cloud_cfg["execution_guarantees"]["powershell_required"] is False
    assert cloud_cfg["execution_guarantees"]["pdf_upload_strategy"] == "in_memory_buffer"
    assert cloud_cfg["scheduling"]["enabled"] is False
    assert set(cloud_cfg["platform_policy"]["restricted_manual_handoff"]) >= {
        "linkedin",
        "indeed",
        "kariyer.net",
        "glassdoor",
    }

    env_json = json.loads((ROOT / ".agents/environment.json").read_text(encoding="utf-8"))
    assert "uv sync" in env_json["install"]
