"""This app writes no data-home leaf: the ceiling is read, the old token store retired.

Kiro Crew masks two data-home files by their exact names for this app: the provider
token store the built-in kept (``ops_mission_control_secrets.json``, HIDDEN) and the
autonomy ceiling (``ops_mission_control_policy.json``, READONLY). A mask covers a PATH, so
a plain atomic write onto either would stage its temp, with the whole payload, at a
data-home name no mask covers. The gateway's staged publish for those leaves is not
offered to apps (ruling D11 on kirodotdev/KiroCrew#26967), so this app never writes
either: it reads the ceiling, and removes the old token store on the first change.
Every file it does write that an agent must not see is inside its own masked
``secrets/`` data directory, temp included.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from unittest import mock

from backend import policy_store, secrets
from backend._host import app_data_dir, data_home
from tests.harness import plant_ceiling


def _recording_mkstemp(seen: list[str]):
    real = tempfile.mkstemp

    def _mkstemp(*args, **kwargs):
        seen.append(str(kwargs.get("dir") or (args[2] if len(args) > 2 else "")))
        return real(*args, **kwargs)

    return _mkstemp


def test_every_fenced_write_stages_its_temp_inside_the_masked_directory() -> None:
    masked = str(app_data_dir() / "secrets")
    seen: list[str] = []
    with mock.patch("kiro_crew.atomic_write.tempfile.mkstemp", _recording_mkstemp(seen)):
        policy_store.put(policy_store.PRIMARY_KEY, False)
        secrets.KeystoneFileBackend().put("pagerduty", "token", "pd-token-value-1234")
    assert seen, "premise: the writes staged a temp at all"
    for directory in seen:
        assert os.path.normcase(directory).startswith(os.path.normcase(masked)), directory


def test_the_ceiling_file_is_never_written() -> None:
    path = plant_ceiling(mode="propose", rules=[])
    before = path.read_bytes()
    policy_store.put("slack_channel", "C123")
    policy_store.put(policy_store.PRIMARY_KEY, True)
    for write in (lambda: policy_store.set_mode("act"), lambda: policy_store.put("mode", "act")):
        try:
            write()
        except policy_store.CeilingReadOnly:
            pass
    assert path.read_bytes() == before


def test_the_old_token_store_is_removed_never_rewritten() -> None:
    legacy = data_home() / secrets.LEGACY_SECRETS_FILENAME
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(json.dumps({"pagerduty": {"token": "old"}}), encoding="utf-8")
    seen: list[str] = []
    with mock.patch("kiro_crew.atomic_write.tempfile.mkstemp", _recording_mkstemp(seen)):
        secrets.KeystoneFileBackend().put("pagerduty", "token", "new-token-value-1234")
    assert not os.path.lexists(legacy)
    home = os.path.normcase(str(data_home()))
    assert all(os.path.normcase(str(Path(d))) != home for d in seen), seen
