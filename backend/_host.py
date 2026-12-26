"""Every place this app reaches into the Kiro Crew gateway, in one module.

An external app's Python runs inside the gateway process. No other module under
``backend/`` names a ``kiro_crew`` module; what the app takes from the gateway comes
through this file, from two public surfaces only:

1. **The App Kit context** the gateway hands the routes hook (``ctx``), bound once per
   enable by ``routes.register_routes`` (:func:`bind`), because the built-in's modules
   reach these from deep inside the domain code, far from any handler. Each is read
   off the context with ``getattr``, so a gateway without one answers ``None`` and the
   caller refuses:

   - ``hooks.routes`` records: :class:`Route`, a local frozen dataclass a level-1
     ``RouteRegistry`` accepts structurally;
   - ``ctx.require_owner(request, operation)`` (level 1): the host's own owner gate.
     Without it every dashboard caller is refused, the owner included;
   - ``ctx.audit.record`` (level 0): the security event log, as :func:`sel`
     ``().log_api_access``. Rows read caller ``app:ops-mission-control`` and operation
     ``ops-mission-control.<verb>``;
   - ``ctx.scrub.outbound`` (level 0): the outbound redaction pass, as
     :func:`redact_via_context`. With no scrubber every non-empty string is masked;
   - ``ctx.embed`` (level 1): the shared embedder, as :func:`embedder`. It fills this
     app's own ledger index (``ledger_index``); without it recall is by fingerprint and
     keyword only;
   - ``ctx.webhook_source`` (level 7, present because ``app.json`` declares
     ``permissions.webhookSource``): the ``webhooks`` governance answer for the signal
     webhook under this app's own name. Without it every delivery is refused;
   - ``ctx.data_dir`` and ``ctx.data_home`` (level 26): this app's data directory and
     the gateway's data home, where the built-in kept the autonomy ceiling;
   - ``ctx.cron`` (``permissions.cron``, the fresh listing and the unreadable-store
     refusal from level 27): this app's own jobs, armed by ``POST /rotation/arm``;
   - ``ctx.entry_point_admission`` (level 26): the fleet's plugin admission for a
     companion package, answered before any of its code runs;
   - ``ctx.app_token()`` and ``ctx.gateway_origin()`` (level 5): this app's own calls
     to the gateway's REST API (``gateway_api``): the notification push, and the
     status of a chat slot this app owns;
   - ``ctx.slack`` (``permissions.slack``, kirodotdev/KiroCrew#47401): posting the incident board in a
     Slack channel the owner configured and linking a board thread to a slot this app
     owns. A gateway without the seam has no ``ctx.slack``, and Slack is unavailable
     there;
   - ``ctx.sdk_level``: reported in ``ctx.health``.

2. **The backend SDK**, ``kiro_crew.apps.backend_sdk`` (App Kit ``api-reference.md``,
   "Backend SDK"): the gateway's own file helpers (the atomic write, the owner-only
   directory and opener, the lock file and its lock), its sandboxed child, its
   credential scan and hidden-character sanitizer, and the cron store's
   refusal. Each is a delegate to the control the gateway itself enforces, so a check
   tightened later reaches the app with the wheel. :func:`sdk` looks a name up by its
   spelling; an SDK older than :data:`REQUIRED_SDK_LEVEL`, or one without the name,
   answers ``None``, and every caller refuses (:func:`require_sdk`).

This module names one host module, the backend SDK, by name through ``importlib``, so a
missing one never breaks the load. ``tests/test_no_host_imports.py`` pins that no other
module names ``kiro_crew`` and that nothing reads the gateway's dashboard state.
:func:`missing` names what the running gateway did not provide, and
``register_routes`` reports it through ``ctx.health``.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator

from aiohttp import web

#: Must equal ``app.json`` ``name``.
APP_NAME = "ops-mission-control"

#: The public backend SDK package, the one host module this app names.
SDK = "kiro_crew.apps.backend_sdk"

#: The App Kit seam level that publishes every host name this app relies on. Level 27
#: added the cron store's refusal and the fresh listing of an app's own jobs; every
#: other name used here is older (``ctx.data_home`` and ``ctx.entry_point_admission``
#: 26, the SDK's lock file, owner-only opener and hidden-character sanitizer 22, its
#: credential scan 17, the rest of the SDK 7, ``ctx.app_token`` 5).
REQUIRED_SDK_LEVEL = 27

#: The level from which ``ctx.require_owner`` takes ``host_only``. The app runs below it.
HOST_ONLY_SDK_LEVEL = 115

#: What a string becomes when there is no scrubber to clean it.
MASK = "[REDACTED]"

logger = logging.getLogger(f"kirocrew.app.{APP_NAME}")

Handler = Callable[[web.Request, Any], Awaitable[web.StreamResponse]]


@dataclass(frozen=True)
class Route:
    """One ``hooks.routes`` record, accepted structurally by the gateway."""

    method: str
    path: str
    handler: Handler


class HostUnavailable(RuntimeError):
    """The running gateway does not provide a host control this work needs."""


# ── the backend SDK ──


def _int_level(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _sdk_module() -> Any | None:
    try:
        return importlib.import_module(SDK)
    except Exception:  # noqa: BLE001 - any import failure means "not provided"
        return None


def sdk_package_level() -> int:
    """The backend SDK's own ``SDK_LEVEL``; 0 when the package is absent."""
    return _int_level(getattr(_sdk_module(), "SDK_LEVEL", 0))


def sdk(name: str) -> Any | None:
    """The backend SDK's *name*, or ``None`` when the gateway does not provide it.

    ``None`` also for an SDK older than :data:`REQUIRED_SDK_LEVEL`, so a name is never
    taken from a build whose other seams this app cannot use. A name whose binding
    fails is not provided.
    """
    module = _sdk_module()
    if module is None or _int_level(getattr(module, "SDK_LEVEL", 0)) < REQUIRED_SDK_LEVEL:
        return None
    try:
        return getattr(module, name, None)
    except Exception:  # noqa: BLE001 - a failed lazy binding means "not provided"
        return None


def require_sdk(name: str) -> Any:
    """The backend SDK's *name*; raise :class:`HostUnavailable` when absent."""
    value = sdk(name)
    if value is None:
        raise HostUnavailable(
            f"this Kiro Crew does not provide {SDK}.{name} (App Kit level "
            f"{REQUIRED_SDK_LEVEL} or later is needed)"
        )
    return value


#: The SDK names this app uses, each checked by ``tests/test_no_host_imports.py``
#: against the level the SDK publishes it at.
SDK_NAMES: tuple[str, ...] = (
    "CronStoreUnreadable",
    "SandboxUnavailableError",
    "atomic_write",
    "ensure_owner_only_dir",
    "file_lock",
    "iter_credential_matches",
    "open_lock_file",
    "owner_only_opener_for",
    "run_sandboxed",
    "run_sandboxed_async",
    "sanitize_json_values",
)


# ── the bound hook context ──

_ctx: Any = None


def bind(ctx: Any) -> None:
    """Make *ctx* the context the domain modules read their seams from."""
    global _ctx
    _ctx = ctx


def context() -> Any:
    """The bound hook context, or ``None`` before the routes hook ran."""
    return _ctx


def sdk_level(ctx: Any = None) -> int:
    """The seam level the gateway reports; 0 for a gateway that predates the field."""
    return _int_level(getattr(ctx if ctx is not None else _ctx, "sdk_level", 0))


def seam(name: str, *, level: int = REQUIRED_SDK_LEVEL) -> Any | None:
    """``ctx.<name>`` of the bound context, or ``None`` below *level*."""
    if _ctx is None or sdk_level(_ctx) < level:
        return None
    try:
        return getattr(_ctx, name, None)
    except Exception:  # noqa: BLE001 - a property that raises is a seam not provided
        return None


def _owner_denied() -> web.Response:
    return web.json_response(
        {"error": "owner authorization required", "code": "owner_only"}, status=403
    )


async def require_owner(
    request: web.Request, operation: str, *, host_only: bool = False
) -> web.StreamResponse | None:
    """``None`` when the caller is the dashboard owner, else the refusal to return.

    *operation* is bare (``"put_secret"``): the host prefixes the app's own name when it
    audits a denial. A gateway without the seam refuses everyone.

    *host_only* asks for the machine's owner alone. A gateway below
    :data:`HOST_ONLY_SDK_LEVEL` does not know the argument and gets the plain call. That is
    on purpose: a refusal there would take the setting from its owner too.
    """
    gate = getattr(_ctx, "require_owner", None)
    if not callable(gate):
        return _owner_denied()
    if host_only and sdk_level() >= HOST_ONLY_SDK_LEVEL:
        return await gate(request, operation, host_only=True)
    return await gate(request, operation)


class _Audit:
    """``sel().log_api_access(...)`` over ``ctx.audit.record``.

    The built-in's call sites keep their shape. ``caller`` is dropped: the host
    attributes the row to this app itself, so an app cannot write a row as anyone
    else. Never raises, like the SEL write it replaces.
    """

    def log_api_access(
        self,
        *,
        operation: str,
        outcome: str,
        resources: str = "",
        error: str = "",
        caller: str = "",
        **_extra: Any,
    ) -> None:
        audit = getattr(_ctx, "audit", None)
        record = getattr(audit, "record", None)
        if not callable(record):
            logger.warning("ops-mission-control: no audit seam; an audit row was not written")
            return
        try:
            record(operation, outcome, resources=resources, error=error)
        except Exception:  # noqa: BLE001 - auditing must not break the operation
            logger.debug("ops-mission-control: audit record failed", exc_info=True)


_AUDIT = _Audit()


def sel() -> _Audit:
    """The audit writer (the name the built-in's call sites use)."""
    return _AUDIT


def redact_via_context(text: str) -> str:
    """``ctx.scrub.outbound(text).text``; every non-empty string masked without it.

    A host whose policy companion failed to compose raises from the scrubber; that
    propagates, so the caller publishes nothing, as the built-in's
    ``platform.context.redact_via_context`` did.
    """
    if not text:
        return text
    scrub = getattr(_ctx, "scrub", None)
    outbound = getattr(scrub, "outbound", None)
    if not callable(outbound):
        return MASK
    result = outbound(text)
    cleaned = getattr(result, "text", None)
    return cleaned if isinstance(cleaned, str) else MASK


def embedder() -> Any | None:
    """The shared embedder (``ctx.embed``) when it can serve, or ``None``.

    Its ``embed_sync`` and ``embed_batch_sync`` are blocking: call them off the loop.
    """
    embed = getattr(_ctx, "embed", None)
    if embed is None or not callable(getattr(embed, "embed_sync", None)):
        return None
    available = getattr(embed, "available", None)
    try:
        if callable(available) and not available():
            return None
    except Exception:  # noqa: BLE001 - an embedder that cannot say is not available
        return None
    return embed


def webhook_source() -> Any:
    """The bound context's ``webhook_source`` seam, or ``None`` when the gateway lacks it.

    Present on a level-7 gateway for an app whose manifest declares
    ``permissions.webhookSource``. Its ``refusal()`` is blocking, so the caller runs off
    the event loop.
    """
    seam_obj = getattr(_ctx, "webhook_source", None)
    return seam_obj if callable(getattr(seam_obj, "refusal", None)) else None


def cron_service() -> Any | None:
    """``ctx.cron``, this app's own jobs, or ``None`` below :data:`REQUIRED_SDK_LEVEL`."""
    cron = seam("cron")
    if cron is None or not callable(getattr(cron, "list_jobs_async", None)):
        return None
    return cron


def slack() -> Any | None:
    """``ctx.slack``, or ``None`` on a gateway without it.

    Detected by the member itself, not by a level number: a gateway publishes it only
    with the seam, and a level a later release renumbers must not hide it.
    """
    seam_obj = seam("slack")
    return seam_obj if callable(getattr(seam_obj, "post", None)) else None


def entry_point_admission(ep: Any) -> tuple[bool, str]:
    """``(admitted, reason)`` from ``ctx.entry_point_admission(ep)``; refused without it.

    Blocking (it reads the fleet's admission policy and audits the answer): call it off
    the event loop.
    """
    check = seam("entry_point_admission")
    if not callable(check):
        return False, "this Kiro Crew does not provide plugin admission for an app"
    answer = check(ep)
    # Only a plain ``True`` admits: anything else the answer carries is a refusal.
    return getattr(answer, "admitted", False) is True, str(getattr(answer, "reason", ""))


def app_data_dir(name: str = APP_NAME) -> Path:
    """This app's data directory: ``ctx.data_dir``, created owner-only if absent.

    Refused before a context is bound, so nothing is written to a guessed location.
    """
    if name != APP_NAME:
        raise HostUnavailable(f"{APP_NAME} has no data directory for {name!r}")
    data_dir = getattr(_ctx, "data_dir", None)
    if not isinstance(data_dir, (str, os.PathLike)):
        raise HostUnavailable("no Kiro Crew context is bound, so there is no data directory")
    path = Path(data_dir)
    ensure_directory(path)
    return path


def data_home() -> Path:
    """The gateway's data home (``ctx.data_home``, level 26); refused without it."""
    if seam("data_home") is None:
        raise HostUnavailable("this Kiro Crew does not provide its data home to an app")
    value = getattr(_ctx, "data_home", None)
    if not isinstance(value, (str, os.PathLike)):
        raise HostUnavailable("this Kiro Crew does not provide its data home to an app")
    return Path(value)


def app_root() -> Path:
    """This app's root directory (the parent of ``backend/``)."""
    return Path(__file__).resolve().parents[1]


def own_manifest() -> dict[str, Any] | None:
    """This app's own ``app.json``, read from the app's tree; ``None`` if unreadable."""
    try:
        raw = json.loads((app_root() / "app.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


# ── backend SDK delegates ──


def atomic_write(path: Path | str, content: str | bytes, **kwargs: Any) -> None:
    """The gateway's atomic write (``backend_sdk.atomic_write``)."""
    require_sdk("atomic_write")(path, content, **kwargs)


def ensure_directory(path: Path | str) -> None:
    """``mkdir -p``, owner-only inside the data home (``backend_sdk.ensure_owner_only_dir``)."""
    require_sdk("ensure_owner_only_dir")(path)


def owner_only_opener_for(path: Path | str) -> Callable[[str, int], int] | None:
    """An ``open`` opener that creates *path* ``0600`` inside the data home."""
    opener: Callable[[str, int], int] | None = require_sdk("owner_only_opener_for")(path)
    return opener


@contextlib.contextmanager
def locked(path: Path | str) -> Iterator[None]:
    """Hold an exclusive lock on the lock file *path* for the block.

    ``backend_sdk.open_lock_file`` (created ``0600`` when absent, never truncated) and
    ``backend_sdk.file_lock``, which fails closed: past the gateway's ceiling, or on
    the event loop while another holder has it, it raises instead of entering the
    block unlocked. The parent directory must exist.
    """
    open_lock = require_sdk("open_lock_file")
    lock = require_sdk("file_lock")
    with open_lock(path) as fd, lock(fd, exclusive=True):
        yield


class SandboxUnavailableStandIn(HostUnavailable):
    """Raised when the gateway has no sandboxed spawn to run a child in."""

    kind = "unavailable"


class _CronStoreUnreadableStandIn(Exception):
    """Never raised: without the host's cron seam there is no store to read."""


#: The class the sandbox raises when it refuses a spawn; the stand-in without an SDK.
SandboxUnavailableError: type[Exception] = (
    sdk("SandboxUnavailableError") or SandboxUnavailableStandIn
)

#: The class ``ctx.cron.raise_if_store_unreadable`` raises; a never-raised stand-in
#: without an SDK.
CronStoreUnreadable: type[Exception] = sdk("CronStoreUnreadable") or _CronStoreUnreadableStandIn


def _sandbox(name: str) -> Callable[..., Any]:
    fn = sdk(name)
    if fn is None:
        raise SandboxUnavailableStandIn(f"this Kiro Crew does not provide {SDK}.{name}")
    return fn  # type: ignore[no-any-return]


async def run_sandboxed_async(argv: list[str], **kwargs: Any) -> Any:
    """The gateway's sandboxed child, output captured (``backend_sdk.run_sandboxed_async``).

    Raises :data:`SandboxUnavailableError` when the host refuses the spawn, and
    ``subprocess.TimeoutExpired`` past ``timeout``; the child's tree is reaped either way.
    """
    return await _sandbox("run_sandboxed_async")(argv, **kwargs)


def run_sandboxed(argv: list[str], **kwargs: Any) -> Any:
    """The blocking form (``backend_sdk.run_sandboxed``); call it off the event loop."""
    return _sandbox("run_sandboxed")(argv, **kwargs)


def iter_credential_matches(text: str) -> Iterator[Any]:
    """The gateway's credential scan of *text* (``backend_sdk.iter_credential_matches``)."""
    matches: Iterator[Any] = require_sdk("iter_credential_matches")(text)
    return matches


def sanitize_json_values(value: Any) -> Any:
    """The gateway's hidden-character pass over *value* (``backend_sdk.sanitize_json_values``)."""
    return require_sdk("sanitize_json_values")(value)


def missing() -> list[str]:
    """The required host controls the running gateway did not provide, for ``ctx.health``.

    Slack is optional and says why it is unavailable in its own status; the
    cron seam is reported by the rotation arm's own 503.
    """
    absent = [f"backend_sdk.{name}" for name in SDK_NAMES if sdk(name) is None]
    for name in ("data_home", "entry_point_admission"):
        if seam(name) is None:
            absent.append(f"ctx.{name}")
    return absent
