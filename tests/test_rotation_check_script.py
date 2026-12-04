"""``rotation-check`` runs as a script: one arm call every 300 seconds, no model turn.

The job is one fixed call whose usual answer is "nothing moved". An agent job pays for
a model turn per run before that answer is read, so the manifest names a script for it
and the scheduler makes the call itself. These tests install this tree's manifest and
script into a data home the way an adopted record has them, register the crons with the
host's real scheduler, and run the script against a fake ``ctx``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
import shutil
from pathlib import Path

import kiro_crew.apps.execution as execution_mod
import pytest
from kiro_crew.apps.bridges import _register_crons, register_app_crons_with_service
from kiro_crew.apps.manager import app_dir
from kiro_crew.apps.manifest import AppManifest, CronEntry
from kiro_crew.cron import _AUTO_PAUSE_THRESHOLD, CronService
from kiro_crew.cron_service.service.run_execution import JOB_KIND_SCRIPT, job_kind

APP = "ops-mission-control"
APP_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "backend/crons/rotation_check.py"

# The manifest key reaches a job only on a host whose manifest parser knows it
# (kirodotdev/KiroCrew#46840). An older host ignores the key and keeps its default.
HOST_READS_THE_LIMIT = "auto_pause_after_failures" in {
    f.name for f in dataclasses.fields(CronEntry)
}


def _entry() -> dict:
    manifest = json.loads((APP_ROOT / "app.json").read_text(encoding="utf-8"))
    return next(c for c in manifest["crons"] if c["name"] == "rotation-check")


class FakeCtx:
    """The two ``ctx`` calls the script makes, recorded."""

    def __init__(self, answer):
        self._answer = answer
        self.calls: list[tuple[str, str, dict]] = []
        self.notified: list[str] = []

    def call_tool(self, server, tool, args):
        self.calls.append((server, tool, args))
        return self._answer if isinstance(self._answer, str) else json.dumps(self._answer)

    def notify(self, text, **kwargs):
        self.notified.append(text)
        return {"ok": True}


@pytest.fixture()
def installed(_isolated_home, monkeypatch) -> Path:
    """This tree's manifest and script as an adopted record has them: in the data
    home, with the wheel copy of the same name released and the app trusted."""
    bundle = app_dir(APP)
    (bundle / "backend" / "crons").mkdir(parents=True)
    shutil.copy(APP_ROOT / "app.json", bundle / "app.json")
    shutil.copy(APP_ROOT / SCRIPT, bundle / SCRIPT)
    (_isolated_home / "crons").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(execution_mod, "_wheel_copy_released", lambda name: name == APP)
    monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
    return bundle


def _registered_jobs(home: Path, bundle: Path) -> dict:
    async def _go():
        svc = CronService(base_dir=home / "crons")
        await svc.start()
        try:
            _register_crons(APP, AppManifest.from_json_file(bundle / "app.json"))
            await register_app_crons_with_service(APP, svc)
            return {j.name: j for j in svc.list_jobs(include_disabled=True)}
        finally:
            await svc.stop()

    with asyncio.Runner() as runner:
        return runner.run(_go())


class TestTheManifestEntry:
    def test_it_names_the_script_and_turns_the_failure_pause_off(self):
        entry = _entry()
        assert entry["script"] == f"{SCRIPT}:run"
        assert entry["auto_pause_after_failures"] == 0
        assert entry["every"] == 300 and entry["enabled"] is True

    def test_the_script_sits_alone_in_its_directory(self):
        """The launcher puts the script's directory first on ``sys.path``, and
        ``backend/secrets.py`` there would shadow the standard library module."""
        names = sorted(p.name for p in (APP_ROOT / SCRIPT).parent.glob("*.py"))
        assert names == ["rotation_check.py"]


class TestTheInstalledTreeRegistersAScriptJob:
    def test_rotation_check_is_a_script_job_so_no_model_turn_starts(self, _isolated_home, installed):
        job = _registered_jobs(_isolated_home, installed)[f"{APP}/rotation-check"]

        assert job_kind(job) == JOB_KIND_SCRIPT, "an agent job spends a model turn per run"
        assert job.script == f"{(installed / SCRIPT).resolve()}:run"
        assert job.schedule.every_secs == 300
        assert job.enabled is True

    def test_the_other_jobs_are_still_agent_jobs_with_the_default_limit(self, _isolated_home, installed):
        jobs = _registered_jobs(_isolated_home, installed)
        others = {n: j for n, j in jobs.items() if n != f"{APP}/rotation-check"}

        assert {f"{APP}/dispatch", f"{APP}/reconcile", f"{APP}/ledger-hygiene"} == set(others)
        for name, job in others.items():
            assert job_kind(job) != JOB_KIND_SCRIPT, name
            assert job.auto_pause_after_failures == _AUTO_PAUSE_THRESHOLD, name

    @pytest.mark.skipif(
        not HOST_READS_THE_LIMIT,
        reason="this host's manifest has no auto_pause_after_failures (kirodotdev/KiroCrew#46840)",
    )
    def test_no_run_of_failures_pauses_it(self, _isolated_home, installed):
        """It is what re-arms the gated jobs: paused, nothing would ever resume them."""
        job = _registered_jobs(_isolated_home, installed)[f"{APP}/rotation-check"]

        assert job.auto_pause_after_failures == 0
        for _ in range(_AUTO_PAUSE_THRESHOLD * 4):
            job.record_failure()
        assert job.enabled is True and job.auto_paused is False


@pytest.fixture()
def rotation_check():
    """The module the manifest's ``script`` names, loaded from its file as the launcher does."""
    rel_path, func = _entry()["script"].rsplit(":", 1)
    spec = importlib.util.spec_from_file_location("rotation_check_under_test", APP_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert func == "run" and callable(module.run)
    return module


class TestTheScript:
    def test_it_makes_the_one_arm_call(self, rotation_check):
        ctx = FakeCtx({"ok": True, "changed": [], "tiers": {}})
        rotation_check.run(ctx)
        assert ctx.calls == [
            (
                "kirocrew-core",
                "ops_mission_control_api",
                {"method": "POST", "path": "/rotation/arm"},
            )
        ]

    def test_the_arm_call_is_one_the_apps_agent_tool_allows(self, rotation_check):
        tool = json.loads((APP_ROOT / "app.json").read_text(encoding="utf-8"))["agentTools"]["tools"][0]
        assert tool["name"] == "ops_mission_control_api"
        properties = tool["inputSchema"]["properties"]
        assert rotation_check.ARM_CALL["method"] in properties["method"]["enum"]
        assert rotation_check.ARM_CALL["path"] in properties["path"]["enum"]

    @pytest.mark.parametrize("answer", [{"ok": True, "changed": []}, {"ok": True}])
    def test_nothing_changed_ends_quietly(self, rotation_check, answer):
        ctx = FakeCtx(answer)
        rotation_check.run(ctx)
        assert len(ctx.calls) == 1
        assert ctx.notified == []

    def test_a_transition_is_reported_once_naming_each_job(self, rotation_check):
        ctx = FakeCtx(
            {
                "ok": True,
                "changed": [
                    {"name": "ops-mission-control/dispatch", "enabled": True},
                    {"name": "ops-mission-control/handover", "enabled": False},
                ],
            }
        )
        rotation_check.run(ctx)
        assert ctx.notified == [
            "Ops Mission Control rotation check: resumed ops-mission-control/dispatch; "
            "paused ops-mission-control/handover."
        ]

    @pytest.mark.parametrize(
        "answer",
        [
            {"ok": False, "error": "scheduler unavailable"},
            {"error": "tool refused"},
            "not json",
            "[]",
        ],
    )
    def test_a_failed_arm_call_fails_the_run_and_reports_nothing(self, rotation_check, answer):
        """A raise records a failed run; the next tick tries again."""
        ctx = FakeCtx(answer)
        with pytest.raises(RuntimeError, match="rotation arm failed"):
            rotation_check.run(ctx)
        assert ctx.notified == []
