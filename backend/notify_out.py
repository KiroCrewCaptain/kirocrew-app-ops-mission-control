"""The local notification bus as an output channel — the credential-free push.

``app.json`` has declared the ``notification`` event permission since the app's first
commit and the app never produced a single notification: no ``notification_bus``
reference, no ``notifications.channels`` block, no push of any shape. So the ONE
push channel Kiro Crew offers that needs no credential and no inbound URL was inert,
and every operator-facing fact this app computes — an incident waiting on a person,
a source that stopped answering, work released because an agent died — required
either an open dashboard tab or a Slack workspace this app deliberately holds no
token for. A declared permission that produces nothing is exactly the machinery
that looks deliberate while doing nothing.

**Through the gateway's own producer endpoint.** Every note goes to ``POST
/api/notifications/push`` with this app's own token (``ctx.app_token()``, App Kit level 5),
which every app may reach: the gateway names this app as the source from the verified
token, refuses an undeclared channel and a disabled app, and holds every producer to one
per-app rate limit. The built-in pushed onto the bus in process and had to copy those
guards; an external app has the endpoint, so it uses the endpoint and copies nothing.

**One push per STATE CHANGE, never per tick.** The dispatch cron runs every 120
seconds. ``SKILL.md``'s noise discipline forbids re-notifying for an unchanged
condition, and a source that has been failing for an hour is an unchanged condition
— so the caller diffs against the previous cycle and pushes only on the edge. The
``group_key`` is the incident id, so if a state does recur the notification feed
collapses it into one stack rather than a column of near-identical rows.

**Nothing is pushed on a claim.** A claim is the heartbeat working correctly, and it
is already visible on the board and in Slack. Notifying every claim would turn this
channel into the heartbeat feed the whole design refuses. Stated here so a later
reader does not "fix" the omission.

**Silent by default.** ``notify_enabled`` absent reads as False, so every existing
install stays quiet until an operator turns this on in Settings.

**Everything outbound runs both redaction passes here** as well as the gateway's central
one. Titles and bodies carry provider text, and the note
lands in the OS notification centre and in persisted JSONL — a separate egress boundary
from the Slack board, registered in ``security_posture._REDACTION_SINKS``. Both passes,
because core ``security.redact`` alone leaves a provider ``?api_key=`` in a URL intact;
see :func:`_redacted`.

See ``docs/system-specs/modules/ops-mission-control.md`` § Local notifications.
"""

from __future__ import annotations

import logging
from typing import Any

from .providers import (
    read_config,
    set_top_level,
)

# Imported at module scope, not deferred into ``_push``. ``routes`` already imports both of
# these at module scope and imports this module, so nothing is saved by deferring — and a
# deferred ``from ... import`` resolves through ``sys.modules`` while a test's
# ``mock.patch("pkg.mod.fn")`` resolves through PACKAGE ATTRIBUTES. Those two are normally
# the same object and are NOT after ``test_ledger_sync_git`` evicts this app's modules to
# simulate two processes: the patch then lands on one copy and the gate reads the other, so
# a mocked "app is enabled" silently did not apply and every push test failed with "0
# notifications" depending only on test order. Binding here makes the gate patchable by
# identity (``mock.patch.object(notify_out, ...)``) and immune to that.
from . import gateway_api
from ._host import own_manifest as _own_manifest
from ._text import grapheme_boundary as _grapheme_boundary

logger = logging.getLogger(__name__)

#: Must match ``app.json``'s ``name``: the bus namespaces an app's channels as
#: ``<app>.<channel-id>`` and the limiter buckets by this exact string.
APP_NAME = "ops-mission-control"

_ENABLED_KEY = "notify_enabled"

#: Channel ids, mirroring ``app.json``'s ``notifications.channels``. Duplicated as
#: constants rather than read from the manifest at call time because a typo here must
#: fail loudly in a test, not silently at 3am — ``_push`` refuses an id the manifest
#: does not declare, and ``test_notify_out.py`` pins these three against the manifest.
CHANNEL_WAITING_ON_YOU = "waiting-on-you"
CHANNEL_SOURCE_HEALTH = "source-health"
CHANNEL_INCIDENT_RELEASED = "incident-released"

#: The dashboard page this app owns. Path-only, because ``bus._validate_internal_url``
#: refuses anything else — and deliberately NOT a per-incident deep link: the page
#: selects an incident from React state and reads no query parameter, so ``?id=`` would
#: be the UI promising a jump it cannot make.
_APP_URL = "/apps/ops-mission-control"

#: Seconds a released-incident note lives before the passive sweeper drops it. A
#: release is history the moment the work is picked up again, so it should not sit in
#: the feed for a week. The other two channels are deliberately untl'd: a person is
#: still waiting, and a source is still down, until something changes.
RELEASED_TTL_SECS = 24 * 60 * 60

#: Bus caps are 500/20000; stay well under so we truncate rather than being refused.
_MAX_TITLE_CHARS = 200
_MAX_BODY_CHARS = 2000


def configured() -> bool:
    """True when the operator turned this channel on.

    Unlike Slack there is nothing else to configure — no destination, no credential —
    so this is the whole of the operator's half. Whether a bus exists at all is a
    runtime condition, reported by :func:`status`.
    """
    return bool(read_config().get(_ENABLED_KEY))


def set_settings(*, enabled: bool | None = None) -> None:
    """Persist the operator's choice. Non-secret, so plain app config."""
    if enabled is None:
        return
    # `set_top_level` holds `_ConfigLock` across the read-modify-write; the open-coded sequence
    # here did not, so a concurrent settings PUT could silently drop this flag.
    set_top_level(_ENABLED_KEY, bool(enabled))


def declared_channels() -> list[dict[str, str]]:
    """The channels this app's INSTALLED manifest declares, for Settings to render.

    Read from the manifest rather than from the bus on purpose. Registration is lazy —
    a channel appears in ``GET /api/notifications/channels`` (and therefore in the
    central Settings → Notifications rail) only after its first push — so a freshly
    installed app would show nothing there until something fired. Returning the
    declaration closes that window: an operator can see which channels exist before any
    of them has ever spoken.

    The manifest is this copy's own ``app.json``, the file the gateway installed and
    parsed. Empty when it cannot be read.
    """
    try:
        manifest = _own_manifest()
    except Exception:  # noqa: BLE001 — a status probe must never raise
        return []
    if manifest is None:
        return []
    notifications = manifest.get("notifications")
    channels = notifications.get("channels") if isinstance(notifications, dict) else None
    if not isinstance(channels, list):
        return []
    return [
        {
            "id": str(ch.get("id", "")),
            "name": str(ch.get("name", "")),
            "icon": str(ch.get("icon", "")),
            # The manifest parser's own default for an omitted priority.
            "default_priority": str(ch.get("defaultPriority", "default")),
        }
        for ch in channels
        if isinstance(ch, dict)
    ]


def status() -> dict[str, Any]:
    """Why this channel is or is not usable — surfaced in Settings.

    Distinguishes the two failure modes because they need different fixes: off (flip
    the toggle) and no way to reach the gateway's push endpoint (this Kiro Crew hands the
    app no token or origin, which no operator action in this app would change).
    ``bus_available`` keeps the field name the page reads.
    """
    enabled = bool(read_config().get(_ENABLED_KEY))
    bus_available = gateway_api.available()
    if not enabled:
        detail = (
            "Off. Turn on to get a desktop notification when an incident needs you, "
            "a source stops answering, or work is released."
        )
    elif not bus_available:
        detail = (
            "This Kiro Crew gives the app no way to reach its notification endpoint, so "
            "nothing can be delivered. If the dashboard is up and this persists, check "
            "the gateway log."
        )
    else:
        detail = "Notifying you on state changes only — never on a quiet heartbeat."
    return {
        "enabled": enabled,
        "bus_available": bus_available,
        "ready": enabled and bus_available,
        "detail": detail,
        "channels": declared_channels(),
    }


def _redacted(text: str) -> str:
    """Run ``text`` through BOTH redaction passes, as ``store._redacted`` does.

    Which passes are needed is not obvious, so it is stated rather than rediscovered:
    core ``security.redact`` catches recognizable vendor credentials and exfiltration
    URLs but leaves a bare-hex Datadog key and a provider ``?api_key=`` in a URL
    untouched, and the app's ``secrets.redact_tokens`` covers exactly those provider
    shapes. Measured, not assumed — a source-health note whose body is
    ``401 from https://api.datadoghq.com?api_key=<hex>`` comes back UNCHANGED from core
    alone, and that string is a real provider error message, not a contrivance.

    ``slack_out`` runs core only, which is why it was not the pattern to copy here.
    ``store.write_log`` and ``registry.gather_evidence`` compose both, and the symmetry
    is deliberate: the places provider text leaves this app must not sanitize to
    different standards.

    Imported inside the function for the same reason those two do it: ``security`` is a
    large module and this one is imported by the route module at gateway start.
    """
    if not text:
        return text
    from .secrets import redact_tokens

    # Through the CPP shim, not the core directly — see the note in `slack_out`.
    from ._host import redact_via_context as redact

    return redact_tokens(redact(text))


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    # Pull the cut back to a grapheme-cluster boundary so a ZWJ family, flag,
    # skin-tone, keycap or accented sequence is never split (a lone regional
    # indicator renders as a boxed letter, not a flag).
    #
    # A leading cluster wider than the limit has no boundary below it, so the cut
    # is the limit itself. Emitting that cluster whole would defeat the cap, and
    # the oversize body is then rejected by payload validation, which drops the
    # notification and logs it: the one "an incident is waiting" note is lost.
    cut = _grapheme_boundary(text, limit - 1) or (limit - 1)
    return text[:cut].rstrip() + "…"


async def _push(
    channel_id: str,
    title: str,
    body: str,
    *,
    group_key: str,
    priority: str | None = None,
    url: str | None = _APP_URL,
    ttl: int | None = None,
) -> bool:
    """The single chokepoint. Returns whether a note was delivered; never raises.

    The note goes to the gateway's own producer endpoint, ``POST
    /api/notifications/push``, with this app's own token (``gateway_api``). The gateway
    makes the three checks the built-in had to copy while it pushed onto the bus in
    process: it refuses an app the owner disabled, a channel the manifest does not
    declare, and a push past the per-app rate limit, and it names this app as the
    source from the verified token. This module keeps only its own two:

    1. Off unless the operator turned it on (:func:`configured`).
    2. The channel must be DECLARED in this copy's manifest. A push at an undeclared id
       is a bug in THIS module, so it is logged loudly instead of sent for the gateway
       to refuse.

    Titles and bodies are redacted and clipped here as well as centrally: this text
    starts in a third-party provider's alarm payload and ends up in the OS notification
    centre and on disk.
    """
    try:
        if not configured():
            return False
        declared = {ch["id"] for ch in declared_channels()}
        if channel_id not in declared:
            logger.warning(
                "ops-mission-control: refusing to push to undeclared channel %r "
                "(declared: %s)",
                channel_id,
                sorted(declared),
            )
            return False
        if not gateway_api.available():
            return False
        payload: dict[str, Any] = {
            "channel": channel_id,
            "title": _clip(_redacted(title), _MAX_TITLE_CHARS),
            "body": _clip(_redacted(body), _MAX_BODY_CHARS),
            "group_key": group_key,
        }
        if priority is not None:
            payload["priority"] = priority
        if url is not None:
            payload["url"] = url
        if ttl is not None:
            payload["ttl"] = ttl
        answer = await gateway_api.push_notification(payload)
    except Exception as exc:  # noqa: BLE001 — never fatal to a cycle or a transition
        logger.warning("ops-mission-control: notification push failed: %s", exc)
        return False
    if not answer.ok:
        logger.info(
            "ops-mission-control: the gateway refused a %s note (%s)", channel_id, answer.error
        )
        return False
    return True


async def notify_needs_human(incident_id: str, title: str, blocked_reason: str = "") -> bool:
    """An incident just started waiting on a person.

    Critical priority, because it is the one state in this app that blocks an agent
    turn — but it is NOT ``system.approval`` and stays mutable: an app must not be able
    to hand itself an unsilenceable channel.

    ``blocked_reason`` is included when known for the same reason the Slack board shows
    it instead of the bare status: "needs human" does not say whether a click or a
    decision is wanted.
    """
    reason = blocked_reason.replace("_", " ").strip()
    body = f"{title}\n\n{reason}" if reason else title
    return await _push(
        CHANNEL_WAITING_ON_YOU,
        f"{incident_id} is waiting on you",
        body,
        group_key=incident_id,
    )


async def notify_source_unhealthy(source_id: str, detail: str) -> bool:
    """A signal source stopped answering, on the cycle it flipped.

    The ``group_key`` is the source id rather than an incident id: consecutive
    failures of one source are one condition, and stacking them is the honest
    rendering. Body carries the backend's verbatim reason — this module invents no
    diagnosis of a provider it cannot see.
    """
    return await _push(
        CHANNEL_SOURCE_HEALTH,
        f"{source_id} stopped answering",
        (
            f"{detail}\n\nUntil it answers again, a signal missing from the board means "
            "\"we could not look\" — not \"it recovered\"."
        ),
        group_key=f"source:{source_id}",
    )


async def notify_incidents_released(incident_ids: list[str]) -> int:
    """Work released for re-pickup because its investigation went idle.

    Passive and TTL'd: it is worth knowing, and it is not worth interrupting for. One
    note per incident (not one summary) so the ``group_key`` stays the incident id and
    a re-release of the same incident collapses instead of accumulating.
    """
    pushed = 0
    for incident_id in incident_ids:
        if await _push(
            CHANNEL_INCIDENT_RELEASED,
            f"{incident_id} was released for re-pickup",
            (
                "Its investigation went idle, so the claim was dropped and the next "
                "heartbeat may pick it up again. Nothing was resolved."
            ),
            group_key=incident_id,
            ttl=RELEASED_TTL_SECS,
        ):
            pushed += 1
    return pushed
