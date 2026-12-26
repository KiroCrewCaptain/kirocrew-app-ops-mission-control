"""Serve the backend the way the gateway's RouteRegistry does, and build its context.

The registry mounts one catch-all at ``/api/apps/{app_name}/{path}``, matches the
remainder against each route record, injects path params into ``match_info`` and
calls ``handler(request, ctx)``. :func:`mount` does the same on a test's own
``web.Application``, with aiohttp's router doing the matching under the same
prefix, so a test request uses the URL a dashboard request uses.

:func:`make_ctx` builds the context at the pinned Kiro Crew's App Kit level with the
host's real ``ScrubSDK``, ``AuditSDK`` and ``EmbedSDK`` (Kiro Crew is a pinned test
dependency), the host's own owner gate, data home and plugin admission. It has no cron
seam, no Slack seam and no app token unless a test gives it one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web

APP_NAME = "ops-mission-control"
PREFIX = f"/api/apps/{APP_NAME}"


class FakeHealth:
    def __init__(self) -> None:
        self.status = "healthy"
        self.issues: list[str] = []

    def mark_degraded(self, issue: str) -> None:
        self.status = "degraded"
        self.issues.append(issue)


@dataclass
class FakeCtx:
    """The hook context, as ``AppContext`` shapes it, for one test."""

    name: str = APP_NAME
    sdk_level: int = field(default_factory=lambda: _host_level())
    scrub: Any = None
    audit: Any = None
    embed: Any = None
    cron: Any = None
    slack: Any = None
    webhook_source: Any = None
    http_app: Any = None
    health: FakeHealth = field(default_factory=FakeHealth)
    fixed_data_dir: Path | None = None

    async def require_owner(self, request: web.Request, operation: str, **scope: bool) -> Any:
        """The host's own level-1 owner gate (``AppContext.require_owner``), unchanged."""
        from kiro_crew.apps.context import AppContext

        return await AppContext.require_owner(self, request, operation, **scope)  # type: ignore[arg-type]

    def entry_point_admission(self, ep: Any) -> Any:
        """The host's own level-26 plugin admission (``AppContext.entry_point_admission``)."""
        from kiro_crew.apps.context import AppContext

        return AppContext.entry_point_admission(self, ep)  # type: ignore[arg-type]

    @property
    def data_home(self) -> Path:
        """The host's level-26 ``ctx.data_home``: the data home ``KIROCREW_HOME`` names."""
        from kiro_crew.config.paths import config_dir

        return Path(config_dir())

    @property
    def data_dir(self) -> Path:
        """The host's ``app_dir(<name>) / "data"``, read on every access.

        Computed exactly as the gateway computes ``ctx.data_dir``
        (``apps/hooks_integration.py``), so it is the same spelling the host's own
        helpers produce (a resolved data home on macOS, where the temp directory
        sits behind ``/var`` -> ``/private/var``). Read per access because the
        built-in's suite moves ``KIROCREW_HOME`` per test, often in ``setUp``.
        """
        if self.fixed_data_dir is not None:
            return self.fixed_data_dir
        from kiro_crew.apps.manager import app_dir

        return Path(app_dir(self.name)) / "data"


def _host_level() -> int:
    """The pinned Kiro Crew's App Kit level."""
    from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL

    return APP_SDK_LEVEL


def make_ctx(**overrides: Any) -> FakeCtx:
    from kiro_crew.apps.audit_sdk import AuditSDK
    from kiro_crew.apps.embed_sdk import EmbedSDK
    from kiro_crew.apps.scrub_sdk import ScrubSDK
    from kiro_crew.apps.webhook_source_sdk import WebhookSourceSDK

    values: dict[str, Any] = {
        "scrub": ScrubSDK(),
        "audit": AuditSDK(APP_NAME),
        "embed": EmbedSDK(),
        # The manifest declares permissions.webhookSource, so the gateway builds this.
        "webhook_source": WebhookSourceSDK(APP_NAME),
    }
    values.update(overrides)
    return FakeCtx(**values)


def machine_owner_ctx(level: int) -> FakeCtx:
    """A context at App Kit *level* whose owner gate knows a machine owner and a teammate.

    The pinned Kiro Crew is older than ``host_only``, so the gate is a stand-in: it passes
    ``owner-user`` always and ``teammate`` unless the machine's owner alone is asked for, and
    takes that argument only from level 115.
    """

    async def plain(request: web.Request, _operation: str) -> Any:
        return None if request.get("user") in ("owner-user", "teammate") else _refused()

    async def gate(request: web.Request, operation: str, *, host_only: bool = False) -> Any:
        if host_only and request.get("user") != "owner-user":
            return _refused()
        return await plain(request, operation)

    ctx = make_ctx(sdk_level=level)
    ctx.require_owner = gate if level >= 115 else plain  # type: ignore[method-assign]
    return ctx


def _refused() -> web.Response:
    return web.json_response({"error": "refused", "code": "owner_only"}, status=403)


def mount(app: web.Application, ctx: Any = None) -> Any:
    """Register the app's routes on *app* under its prefix, as the gateway does.

    Returns the context. With no *ctx*, the bound one (the autouse fixture's) is
    reused, so a test's own patches on it stay in force.
    """
    from backend import _host, routes

    if ctx is None:
        ctx = _host.context() or make_ctx()
    ctx.http_app = app
    for route in routes.register_routes(ctx):

        async def _dispatch(request: web.Request, _route=route) -> web.StreamResponse:
            return await _route.handler(request, ctx)

        app.router.add_route(route.method, PREFIX + route.path, _dispatch)
    return ctx


def plant_ceiling(*, mode: str | None = None, rules: list[Any] | None = None) -> Path:
    """Write the autonomy ceiling as the owner does: by hand, outside the app.

    The app never writes ``ops_mission_control_policy.json`` (ruling D11), so a test that
    needs a ceiling plants it here, merged over what the file already holds.
    """
    import json

    from backend import policy_store

    path = policy_store.policy_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if mode is not None:
        data["mode"] = mode
    if rules is not None:
        data["autonomy_rules"] = rules
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path
