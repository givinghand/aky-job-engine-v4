"""A cloud machine that was given nothing but the secret."""

from __future__ import annotations

import json
import os
import re

import httpx
import pytest
import yaml

from operators import cli
from operators.core import config
from operators.core.config import CLOUD_CONFIG, OperatorConfig, OperatorMode, RuntimeTarget, cloud_defaults

SECRET = "aky_" + "0" * 64
URL = "https://pyeswuveihkkkjwmwdwj.supabase.co/functions/v1/quick-responder"


@pytest.fixture(autouse=True)
def bare_machine(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("AKY_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("AKY_SESSION_FILE", str(tmp_path / "session"))
    monkeypatch.chdir(tmp_path)  # the file is found from any folder
    return monkeypatch


def test_the_secret_alone_is_enough(bare_machine):
    bare_machine.setenv("AKY_SERVICE_SECRET", SECRET)
    cfg = OperatorConfig.from_env()
    cfg.validate()
    assert (cfg.bridge_url, cfg.operator_id, cfg.mode) == (URL, "antigravity-cloud-v4", OperatorMode.DRY_RUN)


def test_doctor_on_a_new_cloud_machine(bare_machine, capsys):
    seen = []

    def bridge(_self, r: httpx.Request) -> httpx.Response:
        seen.append((str(r.url), r.headers["authorization"], json.loads(r.content or b"{}")))
        if r.url.path.endswith("/v3/token"):
            body = {"access_token": "short", "expires_in": 1800, "session_id": "s", "operator_id": "antigravity-cloud-v4", "mode": "DRY_RUN"}  # fmt: skip
        else:
            body = {"mode": "DRY_RUN", "schema_version": "3.0", "operator_id": "antigravity-cloud-v4"}
        return httpx.Response(200, json=body, headers={"x-schema-version": "3.0"}, request=r)

    bare_machine.setattr("httpx.HTTPTransport.handle_request", bridge)
    bare_machine.setenv("AKY_SERVICE_SECRET", f"  {SECRET}\r\n")
    assert cli.main(["--runtime", "cloud", "doctor"]) == 0
    assert seen[0] == (f"{URL}/v3/token", f"Bearer {SECRET}",
                       {"mode": "DRY_RUN", "schema_version": "3.0", "operator_id": "antigravity-cloud-v4"})  # fmt: skip
    assert seen[1][:2] == (f"{URL}/v3/doctor", "Bearer short")
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err


def test_a_variable_that_is_set_wins_over_the_file(bare_machine):
    bare_machine.setenv("AKY_BRIDGE_URL", " https://other.example/bridge/ ")
    bare_machine.setenv("AKY_OPERATOR_ID", "other-op")
    cfg = OperatorConfig.from_env()
    assert (cfg.bridge_url, cfg.operator_id) == ("https://other.example/bridge", "other-op")
    given = OperatorConfig.from_env(bridge_url="https://code.example/b", operator_id="code-op")
    assert (given.bridge_url, given.operator_id) == ("https://code.example/b", "code-op")


@pytest.mark.parametrize("blank", ["", " ", "\n"])
def test_a_blank_variable_counts_as_missing(bare_machine, blank):
    for name in ("AKY_BRIDGE_URL", "AKY_OPERATOR_ID", "AKY_MODE", "AKY_SERVICE_SECRET"):
        bare_machine.setenv(name, blank)
    cfg = OperatorConfig.from_env()
    assert (cfg.bridge_url, cfg.operator_id, cfg.mode) == (URL, "antigravity-cloud-v4", OperatorMode.DRY_RUN)
    with pytest.raises(ValueError, match="AKY_SERVICE_SECRET"):
        cfg.validate()


@pytest.mark.parametrize("name", ["AKY_SERVICE_SECRET", "AKY_BRIDGE_TOKEN"])
@pytest.mark.parametrize("pasted", [" {}", "{} ", "{}\n", "\t{}\r\n"])
def test_spaces_around_a_pasted_secret_are_removed(bare_machine, name, pasted):
    bare_machine.setenv(name, pasted.format(SECRET))
    cfg = OperatorConfig.from_env()
    cfg.validate()
    assert SECRET in (cfg.service_secret, cfg.bridge_token)


def test_a_space_inside_a_secret_is_still_refused(bare_machine):
    bare_machine.setenv("AKY_SERVICE_SECRET", SECRET[:20] + " " + SECRET[20:])
    with pytest.raises(ValueError, match="AKY_SERVICE_SECRET") as e:
        OperatorConfig.from_env().validate()
    assert SECRET[:20] not in str(e.value)


def test_live_never_comes_from_the_file(bare_machine, tmp_path):
    bad = tmp_path / "config.yaml"
    text = CLOUD_CONFIG.read_text(encoding="utf-8")
    bad.write_text(text.replace("mode: DRY_RUN", "mode: LIVE"), encoding="utf-8")
    bare_machine.setattr(config, "CLOUD_CONFIG", bad)
    with pytest.raises(ValueError, match="DRY_RUN"):
        OperatorConfig.from_env()


def test_live_in_the_environment_stops_a_machine_with_a_service_secret(bare_machine):
    bare_machine.setenv("AKY_SERVICE_SECRET", SECRET)
    bare_machine.setenv("AKY_MODE", "LIVE")
    with pytest.raises(ValueError, match="DRY_RUN only"):
        OperatorConfig.from_env().validate()


def test_the_file_holds_no_secret_and_gives_none():
    text = CLOUD_CONFIG.read_text(encoding="utf-8")
    assert not re.search(r"aky_[0-9a-f]{8}", text)
    assert set(cloud_defaults()) == {"AKY_BRIDGE_URL", "AKY_OPERATOR_ID", "AKY_MODE"}
    assert not {"service_secret", "bridge_token"} & set(yaml.safe_load(text)["defaults"])


def test_a_local_machine_does_not_use_the_cloud_file(bare_machine):
    cfg = OperatorConfig.from_env(runtime=RuntimeTarget.LOCAL)
    assert (cfg.bridge_url, cfg.operator_id) == ("", "local-op")
