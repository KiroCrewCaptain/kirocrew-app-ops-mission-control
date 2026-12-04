"""Every way this app reaches the gateway fails CLOSED when the gateway lacks it.

``backend/_host.py`` feature-detects the App Kit seams on the hook context and looks up
the backend SDK's names by spelling. These tests take each one away and check the app
refuses rather than weakening: no owner gate refuses the owner too, no scrubber masks
the text, no SDK writes no file and starts no child, no governance answer admits no
webhook, no admission loads no companion, and a route that needs a missing control
answers a coded 503 instead of running without it.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from backend import _host, routes
from tests.harness import make_ctx, mount


def _request() -> web.Request:
    return mock.MagicMock(spec=web.Request)


class TestTheContextSeams(unittest.IsolatedAsyncioTestCase):
    async def test_no_owner_seam_refuses_everyone(self) -> None:
        _host.bind(SimpleNamespace())
        refusal = await _host.require_owner(_request(), "put_secret")
        assert refusal is not None
        self.assertEqual(refusal.status, 403)
        self.assertEqual(json.loads(refusal.text or "{}")["code"], "owner_only")

    async def test_the_owner_seam_gets_the_bare_operation(self) -> None:
        seen: list[str] = []

        async def gate(_request: web.Request, operation: str) -> None:
            seen.append(operation)

        _host.bind(SimpleNamespace(require_owner=gate))
        self.assertIsNone(await _host.require_owner(_request(), "put_secret"))
        self.assertEqual(seen, ["put_secret"])

    async def test_the_hosts_refusal_is_returned_unchanged(self) -> None:
        refusal = web.json_response({"code": "owner_only"}, status=403)

        async def gate(_request: web.Request, _operation: str) -> web.Response:
            return refusal

        _host.bind(SimpleNamespace(require_owner=gate))
        self.assertIs(await _host.require_owner(_request(), "put_settings"), refusal)

    def test_no_scrubber_masks_every_string(self) -> None:
        _host.bind(SimpleNamespace())
        self.assertEqual(_host.redact_via_context("disk full on db-1"), _host.MASK)
        self.assertEqual(_host.redact_via_context(""), "")

    def test_a_scrubber_that_returns_no_text_masks(self) -> None:
        scrub = SimpleNamespace(outbound=lambda _t: SimpleNamespace(text=None))
        _host.bind(SimpleNamespace(scrub=scrub))
        self.assertEqual(_host.redact_via_context("x"), _host.MASK)

    def test_a_scrubber_that_raises_publishes_nothing(self) -> None:
        def broken(_text: str) -> None:
            raise RuntimeError("companion did not compose")

        _host.bind(SimpleNamespace(scrub=SimpleNamespace(outbound=broken)))
        with self.assertRaises(RuntimeError):
            _host.redact_via_context("x")

    def test_the_hosts_scrubber_removes_a_credential(self) -> None:
        from kiro_crew.testing.synthetic_credentials import github_classic

        _host.bind(make_ctx())
        # A GitHub token with a valid checksum: since Kiro Crew #29423 the host's scrubber
        # keeps an AWS key ID visible as an identifier.
        token = github_classic(seed=7)
        self.assertNotIn(token, _host.redact_via_context(f"token {token} leaked"))

    def test_the_audit_row_goes_to_the_seam_with_the_apps_verb(self) -> None:
        record = mock.MagicMock()
        _host.bind(SimpleNamespace(audit=SimpleNamespace(record=record)))
        _host.sel().log_api_access(
            caller="core:ops-mission-control",
            operation="incident.action",
            outcome="denied",
            resources="inc-1",
            error="no rule",
        )
        record.assert_called_once_with("incident.action", "denied", resources="inc-1", error="no rule")

    def test_no_audit_seam_never_raises(self) -> None:
        _host.bind(SimpleNamespace())
        with self.assertLogs(_host.logger, level="WARNING"):
            _host.sel().log_api_access(operation="x", outcome="allowed")

    def test_an_audit_seam_that_raises_never_breaks_the_operation(self) -> None:
        def boom(*_a: object, **_k: object) -> None:
            raise RuntimeError("sel down")

        _host.bind(SimpleNamespace(audit=SimpleNamespace(record=boom)))
        _host.sel().log_api_access(operation="x", outcome="allowed")

    def test_no_embed_seam_means_no_vectors(self) -> None:
        _host.bind(SimpleNamespace())
        self.assertIsNone(_host.embedder())
        _host.bind(SimpleNamespace(embed=SimpleNamespace(embed_sync=lambda _t: [0.0], available=lambda: False)))
        self.assertIsNone(_host.embedder())
        embed = SimpleNamespace(embed_sync=lambda _t: [0.0], available=lambda: True)
        _host.bind(SimpleNamespace(embed=embed))
        self.assertIs(_host.embedder(), embed)

    def test_the_data_dir_is_the_contexts_and_only_this_apps(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "apps" / "ops-mission-control" / "data"
            _host.bind(make_ctx(fixed_data_dir=data))
            self.assertEqual(_host.app_data_dir(), data)
            self.assertTrue(data.is_dir())
            with self.assertRaises(_host.HostUnavailable):
                _host.app_data_dir("another-app")

    def test_no_context_has_no_data_dir(self) -> None:
        _host.bind(None)
        with self.assertRaises(_host.HostUnavailable):
            _host.app_data_dir()

    def test_the_data_home_is_the_contexts(self) -> None:
        _host.bind(make_ctx())
        self.assertEqual(_host.data_home(), make_ctx().data_home)
        _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL - 1, data_home=Path("x")))
        with self.assertRaises(_host.HostUnavailable):
            _host.data_home()

    def test_a_seam_below_the_required_level_is_absent(self) -> None:
        cron = SimpleNamespace(list_jobs_async=lambda *_a: [])
        _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL, cron=cron))
        self.assertIs(_host.cron_service(), cron)
        _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL - 1, cron=cron))
        self.assertIsNone(_host.cron_service())

    def test_slack_is_detected_by_the_member_not_a_level(self) -> None:
        seam = SimpleNamespace(post=lambda *_a, **_k: None)
        _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL, slack=seam))
        self.assertIs(_host.slack(), seam)
        _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL))
        self.assertIsNone(_host.slack())
        _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL, slack=object()))
        self.assertIsNone(_host.slack(), "a member with no post is no seam")
        _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL - 1, slack=seam))
        self.assertIsNone(_host.slack())

    def test_sdk_level_reads_only_an_int(self) -> None:
        self.assertEqual(_host.sdk_level(SimpleNamespace()), 0)
        self.assertEqual(_host.sdk_level(SimpleNamespace(sdk_level=True)), 0)
        self.assertEqual(_host.sdk_level(SimpleNamespace(sdk_level="1")), 0)
        self.assertEqual(_host.sdk_level(SimpleNamespace(sdk_level=1)), 1)


class TestEveryStandInRefuses(unittest.IsolatedAsyncioTestCase):
    """Without the backend SDK (absent, or older than the level the app needs)."""

    def setUp(self) -> None:
        patcher = mock.patch.object(_host, "_sdk_module", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_sdk_name_is_absent(self) -> None:
        for name in _host.SDK_NAMES:
            with self.subTest(name=name):
                self.assertIsNone(_host.sdk(name))
                with self.assertRaises(_host.HostUnavailable):
                    _host.require_sdk(name)

    def test_an_older_sdk_counts_as_none(self) -> None:
        old = SimpleNamespace(SDK_LEVEL=_host.REQUIRED_SDK_LEVEL - 1, atomic_write=print)
        with mock.patch.object(_host, "_sdk_module", return_value=old):
            self.assertIsNone(_host.sdk("atomic_write"))
        boolean = SimpleNamespace(SDK_LEVEL=True, atomic_write=print)
        with mock.patch.object(_host, "_sdk_module", return_value=boolean):
            self.assertIsNone(_host.sdk("atomic_write"))

    def test_the_file_helpers_refuse(self) -> None:
        with self.assertRaises(_host.HostUnavailable):
            _host.atomic_write(Path("x"), "y")
        with self.assertRaises(_host.HostUnavailable):
            _host.ensure_directory(Path("x"))
        with self.assertRaises(_host.HostUnavailable):
            with _host.locked(Path("x.lock")):
                self.fail("entered a lock the host does not provide")
        with self.assertRaises(_host.HostUnavailable):
            list(_host.iter_credential_matches("x"))
        with self.assertRaises(_host.HostUnavailable):
            _host.sanitize_json_values({"a": "b"})

    async def test_the_sandbox_refuses_with_the_class_the_app_catches(self) -> None:
        with self.assertRaises(_host.SandboxUnavailableStandIn):
            await _host.run_sandboxed_async(["git", "status"])
        with self.assertRaises(_host.SandboxUnavailableStandIn):
            _host.run_sandboxed(["gh", "api", "user"])
        self.assertTrue(issubclass(_host.SandboxUnavailableStandIn, _host.HostUnavailable))

    def test_missing_names_every_absent_control(self) -> None:
        _host.bind(SimpleNamespace())
        absent = _host.missing()
        for name in _host.SDK_NAMES:
            self.assertIn(f"backend_sdk.{name}", absent)
        self.assertIn("ctx.data_home", absent)
        self.assertIn("ctx.entry_point_admission", absent)


class TestAppBehaviourWithoutTheHostControls(unittest.IsolatedAsyncioTestCase):
    async def test_a_secret_write_without_the_sdk_is_a_coded_503_and_writes_nothing(self) -> None:
        from backend import secrets

        async def owner(_request: web.Request, _operation: str) -> None:
            return None

        ctx = make_ctx()
        ctx.require_owner = owner  # type: ignore[method-assign]
        _host.bind(ctx)
        app = web.Application()
        mount(app, ctx)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        registry = SimpleNamespace(
            catalog=lambda: [SimpleNamespace(id="pagerduty", secret_fields=("api_token",))]
        )
        with (
            mock.patch.object(routes, "get_registry", return_value=registry),
            mock.patch.object(_host, "_sdk_module", return_value=None),
        ):
            resp = await client.put(
                "/api/apps/ops-mission-control/providers/pagerduty/secret",
                json={"field": "api_token", "value": "pd-token-value"},
            )
        self.assertEqual(resp.status, 503)
        self.assertEqual((await resp.json())["code"], "host_unsupported")
        self.assertFalse(secrets.secrets_path().exists())

    def test_a_webhook_without_governance_is_refused(self) -> None:
        from backend.providers import webhook

        _host.bind(SimpleNamespace())
        ok, reason = webhook.enqueue(b'{"title": "disk full"}', "sig")
        self.assertFalse(ok)
        self.assertIn("fail-closed", reason)
        self.assertEqual(webhook.queue_depth(), 0)

    def test_a_companion_without_admission_is_never_loaded(self) -> None:
        from backend import companion

        _host.bind(SimpleNamespace())
        ep = SimpleNamespace(name="acme", value="acme_ops:register", dist=None)
        allowed, _reason = companion._admitted(ep)  # type: ignore[arg-type]
        self.assertFalse(allowed)

    def test_an_admission_answer_that_is_not_a_plain_true_is_refused(self) -> None:
        from backend import companion

        answer = SimpleNamespace(admitted="yes", reason="allowlisted")
        _host.bind(
            SimpleNamespace(
                sdk_level=_host.REQUIRED_SDK_LEVEL, entry_point_admission=lambda _ep: answer
            )
        )
        ep = SimpleNamespace(name="acme", value="acme_ops:register", dist=None)
        allowed, _reason = companion._admitted(ep)  # type: ignore[arg-type]
        self.assertFalse(allowed)

    def test_without_an_embedder_dispatch_keeps_fingerprint_recall(self) -> None:
        from backend import dispatch

        _host.bind(make_ctx(embed=None))
        claimed = SimpleNamespace(similar=[], matches=[], incident=None)
        dispatch._attach_similar_safely(claimed)  # must not raise
        self.assertEqual(claimed.similar, [])


if __name__ == "__main__":
    unittest.main()
