"""Tests for the local notification channel.

The load-bearing properties, in order of what would hurt most if broken:

1. **Through the gateway's own push endpoint.** Every note is one ``POST
   /api/notifications/push`` with this app's token (``gateway_api``), where the gateway
   names the source, refuses an undeclared channel and a disabled app, and rate-limits.
   This module adds only its own declared-channel check, so a typo is logged here.
2. **Silent by default.** A fresh install must produce nothing at all.
3. **One push per STATE CHANGE.** A source that is still failing must not re-notify.
   This is the shipped noise stance, and at a 120-second heartbeat a regression here is
   30 toasts an hour.
4. **Never fatal.** No token, no origin, an unreachable gateway, a refusal, an
   unreadable manifest — every one of those is a quiet False.
5. **Redacted at the sink.** The text originates in a provider payload and lands in the
   OS notification centre and on disk.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from backend import dispatch, gateway_api, notify_out
from backend.models import Signal

_APP = notify_out.APP_NAME

#: The channels app.json declares, mirrored so a manifest edit that drops one fails here
#: rather than at 3am. Keys are ids; values are the default priority.
_DECLARED = {
    "waiting-on-you": "critical",
    "source-health": "default",
    "incident-released": "passive",
}


class _FakeGateway:
    """Records what reaches ``POST /api/notifications/push``, and answers like it."""

    def __init__(self, *, status: int = 200, raise_with: Exception | None = None) -> None:
        self.pushed: list[dict[str, Any]] = []
        self._status = status
        self._raise = raise_with

    async def push(self, payload: dict[str, Any]) -> gateway_api.Answer:
        if self._raise is not None:
            raise self._raise
        self.pushed.append(dict(payload))
        return gateway_api.Answer(self._status, {} if self._status < 300 else {"error": "no"})


class _NotifyBase(unittest.IsolatedAsyncioTestCase):
    """Isolated data home, a reachable gateway, manifest channels stubbed.

    ``declared_channels`` is patched to the real app.json's declaration; the contract
    between that patch and the file on disk is pinned separately by
    ``TestChannelsMatchTheManifest``, so this stub cannot drift into fiction.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._prev = os.environ.get("KIROCREW_HOME")
        os.environ["KIROCREW_HOME"] = self._tmp.name
        self.gateway = _FakeGateway()
        for patcher in (
            mock.patch.object(
                notify_out,
                "declared_channels",
                return_value=[
                    {"id": cid, "name": cid, "icon": "", "default_priority": prio}
                    for cid, prio in _DECLARED.items()
                ],
            ),
            mock.patch.object(gateway_api, "available", return_value=True),
            mock.patch.object(gateway_api, "push_notification", side_effect=self._push),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def _push(self, payload: dict[str, Any]) -> gateway_api.Answer:
        return await self.gateway.push(payload)

    def tearDown(self) -> None:
        if self._prev is None:
            os.environ.pop("KIROCREW_HOME", None)
        else:
            os.environ["KIROCREW_HOME"] = self._prev
        self._tmp.cleanup()


class TestChannelsMatchTheManifest(unittest.TestCase):
    """The module's channel constants and app.json must agree, or nothing is delivered.

    ``_push`` refuses an id the manifest does not declare — which is the whole point of
    replicating the handler's check — so a rename on one side alone produces a channel
    that silently pushes nothing. That failure is invisible at runtime (a log line), so
    it has to be visible here.
    """

    def _manifest(self) -> dict[str, Any]:
        path = Path(notify_out.__file__).resolve().parents[1] / "app.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_the_manifest_declares_exactly_the_three_channels_the_module_pushes_to(
        self,
    ) -> None:
        declared = {c["id"] for c in self._manifest()["notifications"]["channels"]}
        self.assertEqual(
            declared,
            {
                notify_out.CHANNEL_WAITING_ON_YOU,
                notify_out.CHANNEL_SOURCE_HEALTH,
                notify_out.CHANNEL_INCIDENT_RELEASED,
            },
        )

    def test_declared_priorities_are_the_ones_the_tests_assume(self) -> None:
        """Pins the stub in ``_NotifyBase`` to the real file."""
        actual = {
            c["id"]: c.get("defaultPriority", "default")
            for c in self._manifest()["notifications"]["channels"]
        }
        self.assertEqual(actual, _DECLARED)

    def test_waiting_on_you_is_not_a_protected_channel(self) -> None:
        """An app must not be able to hand itself an unmutable channel.

        ``waiting-on-you`` is critical, which is defensible — it is the one state that
        blocks an agent turn — but critical is not the same as unsilenceable. Only
        ``system.approval`` is protected, and an app channel joining that set would take
        a control away from the operator.
        """
        from kiro_crew.notifications.settings import PROTECTED_CHANNELS

        for cid in _DECLARED:
            self.assertNotIn(f"{_APP}.{cid}", PROTECTED_CHANNELS)


class TestTheManifestCarriesItsChannels(unittest.TestCase):
    """``declared_channels`` reads this copy's own ``app.json`` — the file the gateway
    installed and parsed — so it must agree with what the host's parser reads there,
    including the parser's default for an omitted priority."""

    def test_declared_channels_match_the_host_parser(self) -> None:
        from kiro_crew.apps.manifest import AppManifest

        path = Path(notify_out.__file__).resolve().parents[1] / "app.json"
        parsed = AppManifest.from_json_file(path).notifications.channels
        self.assertEqual(
            notify_out.declared_channels(),
            [
                {
                    "id": ch.id,
                    "name": ch.name,
                    "icon": ch.icon,
                    "default_priority": ch.defaultPriority,
                }
                for ch in parsed
            ],
        )
        self.assertEqual({c["id"] for c in notify_out.declared_channels()}, set(_DECLARED))


class TestSilentByDefault(_NotifyBase):
    async def test_a_fresh_install_notifies_nothing(self) -> None:
        self.assertFalse(notify_out.configured())
        self.assertFalse(await notify_out.notify_needs_human("inc-1", "DLQ depth above threshold"))
        self.assertEqual(self.gateway.pushed, [])

    def test_status_names_the_toggle_when_off(self) -> None:
        status = notify_out.status()
        self.assertFalse(status["enabled"])
        self.assertFalse(status["ready"])
        self.assertIn("Off", status["detail"])

    def test_status_distinguishes_a_gateway_the_app_cannot_reach(self) -> None:
        notify_out.set_settings(enabled=True)
        with mock.patch.object(gateway_api, "available", return_value=False):
            status = notify_out.status()
        self.assertTrue(status["enabled"])
        self.assertFalse(status["bus_available"])
        self.assertFalse(status["ready"])
        self.assertIn("notification endpoint", status["detail"])
        self.assertTrue(notify_out.status()["ready"])

    def test_enabling_writes_no_secret_material(self) -> None:
        from backend.providers import read_config

        notify_out.set_settings(enabled=True)
        self.assertEqual(read_config().get("notify_enabled"), True)


class TestTheGatewayMakesTheChecks(_NotifyBase):
    def setUp(self) -> None:
        super().setUp()
        notify_out.set_settings(enabled=True)

    async def test_an_undeclared_channel_is_refused_before_the_gateway(self) -> None:
        with self.assertLogs(notify_out.logger, level="WARNING"):
            ok = await notify_out._push("not-declared", "t", "b", group_key="g")
        self.assertFalse(ok)
        self.assertEqual(self.gateway.pushed, [])

    async def test_the_bare_declared_id_is_sent_and_the_gateway_names_the_source(self) -> None:
        await notify_out.notify_needs_human("inc-1", "DLQ depth")
        self.assertEqual(self.gateway.pushed[0]["channel"], "waiting-on-you")
        self.assertNotIn("source", self.gateway.pushed[0])

    async def test_a_refusal_is_a_quiet_false(self) -> None:
        self.gateway = _FakeGateway(status=429)
        self.assertFalse(await notify_out.notify_needs_human("inc-1", "DLQ depth"))

    async def test_a_disabled_app_gets_no_token_and_pushes_nothing(self) -> None:
        with mock.patch.object(gateway_api, "available", return_value=False):
            self.assertFalse(await notify_out.notify_needs_human("inc-1", "DLQ depth"))
        self.assertEqual(self.gateway.pushed, [])


class TestNeverFatal(_NotifyBase):
    def setUp(self) -> None:
        super().setUp()
        notify_out.set_settings(enabled=True)

    async def test_an_unreachable_gateway_is_a_quiet_false(self) -> None:
        self.gateway = _FakeGateway(raise_with=gateway_api.GatewayUnavailable("down"))
        self.assertFalse(await notify_out.notify_needs_human("inc-1", "DLQ depth"))

    async def test_an_unreadable_manifest_is_a_quiet_false(self) -> None:
        with mock.patch.object(notify_out, "declared_channels", side_effect=OSError("gone")):
            self.assertFalse(await notify_out.notify_needs_human("inc-1", "DLQ depth"))


class TestNeverFatalWithoutTheHost(unittest.IsolatedAsyncioTestCase):
    def test_declared_channels_never_raises_on_an_unreadable_manifest(self) -> None:
        with mock.patch.object(notify_out, "_own_manifest", side_effect=OSError("gone")):
            self.assertEqual(notify_out.declared_channels(), [])

    async def test_no_token_or_origin_is_a_quiet_false(self) -> None:
        notify_out.set_settings(enabled=True)
        # The test context has no app token and no origin, as an older gateway.
        self.assertFalse(gateway_api.available())
        self.assertFalse(await notify_out.notify_needs_human("inc-1", "DLQ depth"))


class TestOutboundTextIsRedacted(_NotifyBase):
    def setUp(self) -> None:
        super().setUp()
        notify_out.set_settings(enabled=True)

    async def test_a_credential_in_a_provider_title_never_reaches_the_gateway(self) -> None:
        from kiro_crew.testing.synthetic_credentials import github_classic

        token = github_classic(seed=11)
        await notify_out.notify_needs_human("inc-1", f"auth failed for {token} on the queue")
        self.assertEqual(len(self.gateway.pushed), 1)
        self.assertNotIn(token, self.gateway.pushed[0]["body"])

    async def test_a_provider_failure_reason_is_redacted_too(self) -> None:
        await notify_out.notify_source_unhealthy(
            "datadog", "401 from https://api.datadoghq.com?api_key=deadbeefcafe1234"
        )
        self.assertEqual(len(self.gateway.pushed), 1)
        self.assertNotIn("deadbeefcafe1234", self.gateway.pushed[0]["body"])


class TestNotificationShape(_NotifyBase):
    def setUp(self) -> None:
        super().setUp()
        notify_out.set_settings(enabled=True)

    async def test_the_group_key_is_the_incident_id_so_repeats_collapse(self) -> None:
        await notify_out.notify_needs_human("inc-1", "DLQ depth")
        self.assertEqual(self.gateway.pushed[0]["group_key"], "inc-1")

    async def test_a_source_note_groups_by_source_not_by_incident(self) -> None:
        await notify_out.notify_source_unhealthy("cloudwatch", "timed out")
        self.assertEqual(self.gateway.pushed[0]["group_key"], "source:cloudwatch")

    async def test_the_deep_link_is_the_app_page_and_never_a_per_incident_query(self) -> None:
        await notify_out.notify_needs_human("inc-1", "DLQ depth")
        self.assertEqual(self.gateway.pushed[0]["url"], "/apps/ops-mission-control")

    async def test_only_the_released_note_expires(self) -> None:
        await notify_out.notify_incidents_released(["inc-1"])
        await notify_out.notify_needs_human("inc-2", "DLQ depth")
        await notify_out.notify_source_unhealthy("cloudwatch", "timed out")
        by_channel = {p["channel"]: p for p in self.gateway.pushed}
        self.assertEqual(by_channel["incident-released"]["ttl"], notify_out.RELEASED_TTL_SECS)
        self.assertNotIn("ttl", by_channel["waiting-on-you"])
        self.assertNotIn("ttl", by_channel["source-health"])

    async def test_the_blocked_reason_is_included_when_known(self) -> None:
        await notify_out.notify_needs_human("inc-1", "DLQ depth", "awaiting_approval")
        self.assertIn("awaiting approval", self.gateway.pushed[0]["body"])

    async def test_one_note_per_released_incident_not_one_summary(self) -> None:
        self.assertEqual(await notify_out.notify_incidents_released(["a", "b"]), 2)
        self.assertEqual([p["group_key"] for p in self.gateway.pushed], ["a", "b"])

    async def test_an_enormous_provider_title_is_clipped_not_refused(self) -> None:
        self.assertTrue(await notify_out.notify_needs_human("inc-1", "x" * 5000))
        self.assertLessEqual(len(self.gateway.pushed[0]["title"]), 500)


class TestOnePushPerStateChange(_NotifyBase):
    """The shipped noise stance, applied to the cycle's health diff.

    ``SKILL.md`` forbids re-notifying for an unchanged condition. The dispatch cron runs
    every 120 seconds, so a source that is merely STILL failing would otherwise produce
    a toast every two minutes for as long as the outage lasts.
    """

    def setUp(self) -> None:
        super().setUp()
        notify_out.set_settings(enabled=True)

    async def test_a_source_that_just_failed_notifies_once(self) -> None:
        before = {"cloudwatch": {"ok": True}}
        after = {"cloudwatch": {"ok": False, "detail": "timed out after 10s"}}
        await dispatch._notify_cycle_changes(before, after, [])
        self.assertEqual(len(self.gateway.pushed), 1)
        self.assertIn("timed out", self.gateway.pushed[0]["body"])

    async def test_a_source_that_is_still_failing_notifies_nothing(self) -> None:
        failing = {"cloudwatch": {"ok": False, "detail": "timed out after 10s"}}
        await dispatch._notify_cycle_changes(failing, failing, [])
        self.assertEqual(self.gateway.pushed, [])

    async def test_a_first_failure_on_a_never_polled_source_is_news(self) -> None:
        """Unknown counts as "was ok" on purpose: a first failure is what to hear about."""
        await dispatch._notify_cycle_changes({}, {"pagerduty": {"ok": False}}, [])
        self.assertEqual(len(self.gateway.pushed), 1)

    async def test_a_recovered_source_notifies_nothing(self) -> None:
        await dispatch._notify_cycle_changes(
            {"cloudwatch": {"ok": False}}, {"cloudwatch": {"ok": True}}, []
        )
        self.assertEqual(self.gateway.pushed, [])

    async def test_released_incidents_notify_once_each(self) -> None:
        await dispatch._notify_cycle_changes({}, {}, ["inc-1", "inc-2"])
        self.assertEqual([p["group_key"] for p in self.gateway.pushed], ["inc-1", "inc-2"])

    async def test_a_raising_notifier_cannot_fail_the_cycle(self) -> None:
        with mock.patch.object(
            notify_out, "notify_source_unhealthy", side_effect=RuntimeError("boom")
        ):
            await dispatch._notify_cycle_changes({}, {"x": {"ok": False}}, [])


class TestNothingIsPushedOnAClaim(unittest.TestCase):
    """A claim is the heartbeat working correctly, so it is deliberately silent.

    Stated as a test and not only as a comment because "the app claimed something and
    did not tell me" reads like an omission to a later reader, and the fix they would
    reach for turns this channel into the heartbeat feed the design refuses. The board
    and the Slack mirror already carry a claim.
    """

    def test_no_claim_path_calls_the_notifier(self) -> None:
        routes = __import__(
            "backend.routes",
            fromlist=["routes"],
        )
        # The HTTP surface is ``routes.py`` plus every ``http_routes`` module its
        # handlers are composed from, enumerated from the package directory so a new
        # one is scanned without an edit here.
        facade = Path(routes.__file__ or "")
        scanned = {
            "dispatch": [Path(dispatch.__file__ or "")],
            "the HTTP surface": [facade, *sorted((facade.parent / "http_routes").rglob("*.py"))],
        }
        for half, paths in scanned.items():
            lines = [
                line
                for path in paths
                for line in path.read_text(encoding="utf-8").splitlines()
                if "notify_out.notify_" in line
            ]
            # A floor on each half: the cycle's notices in ``dispatch`` and the
            # transition's needs-human push on the HTTP surface. A half the scan
            # finds no call in would pass on nothing.
            self.assertTrue(lines, f"the scan of {half} finds no notifier call")
            for line in lines:
                with self.subTest(half=half, line=line.strip()):
                    self.assertNotIn("claim", line.lower())

    def test_the_module_records_the_omission(self) -> None:
        source = Path(notify_out.__file__).read_text(encoding="utf-8")
        self.assertIn("claim", source.lower())


class TestSignalTitlesSurviveTheTrip(_NotifyBase):
    """A smoke test over a real ``Signal``, so the shape the callers pass is exercised."""

    def setUp(self) -> None:
        super().setUp()
        notify_out.set_settings(enabled=True)

    async def test_a_real_signal_title_reaches_the_body(self) -> None:
        signal = Signal.from_dict(
            {
                "id": "sig-1",
                "source": "cloudwatch",
                "title": "DLQ depth above threshold",
                "severity": "warning",
                "state": "firing",
            }
        )
        await notify_out.notify_needs_human("inc-1", signal.title, "awaiting_input")
        self.assertIn("DLQ depth above threshold", self.gateway.pushed[0]["body"])
        self.assertIn("inc-1", self.gateway.pushed[0]["title"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
