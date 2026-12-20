"""The gateway routes this app calls with its own app token, and nothing else.

These routes, all reached without a new grant:

* ``POST /api/notifications/push`` is every app's push endpoint: the gateway names this
  app as the source from the verified token, refuses a channel the manifest does not
  declare under ``notifications.channels`` and an app the owner disabled, and holds
  every app to one rate limit. The built-in pushed onto the bus in process and copied
  those three checks; here the gateway makes them.
* ``GET /api/chat/slots`` is under ``/api/chat``, which ``app.json`` declares. The
  gateway lists for an app token only the slots that app owns (``app.json`` declares
  the bare ``slots`` event, no wider scope), so this reads the live state of this app's
  own investigation slots and nothing else. ``POST /api/chat/slots`` and ``POST
  /api/chat?ws=1``, under the same declaration, open an incident's investigation slot
  under its exact key and start its first turn: a slot an app token creates is that
  app's.

A call authenticates with ``await ctx.app_token()`` (App Kit level 5), sent as the
gateway's session cookie ``mc_token_<port>``, against ``ctx.gateway_origin()``. No
origin or no token (an app the owner disabled) refuses the call with a reason; nothing
here guesses a port or reads a secret.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from . import _host

logger = logging.getLogger(__name__)

PUSH_PATH = "/api/notifications/push"
SLOT_PATH = "/api/chat/slots"
#: ``ws=1`` makes the gateway answer the send with a JSON receipt right away. Without
#: it the answer is an event stream that stays open until the turn ends, which no
#: call here waits for: the launch would read as failed while the turn still runs.
CHAT_PATH = "/api/chat?ws=1"

#: Seconds one call may take. Both answers are small.
_CALL_TIMEOUT_SECS = 15.0


class GatewayUnavailable(RuntimeError):
    """The app cannot call the gateway: no origin, no token, or no connection."""


@dataclass(frozen=True)
class Answer:
    """One gateway answer: the status and the decoded JSON body (``{}`` when none).

    ``rows`` is the decoded body when it is a JSON array (the slot list), else ``[]``.
    """

    status: int
    body: dict[str, Any] = field(default_factory=dict)
    rows: list[Any] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def error(self) -> str:
        message = self.body.get("error")
        return message if isinstance(message, str) else f"HTTP {self.status}"


async def _target() -> tuple[str, dict[str, str]]:
    """The gateway's origin and the cookie header carrying a fresh app token."""
    ctx = _host.context()
    origin_fn = getattr(ctx, "gateway_origin", None)
    token_fn = getattr(ctx, "app_token", None)
    if not callable(origin_fn) or not callable(token_fn):
        raise GatewayUnavailable("this Kiro Crew gives the app no token or origin to call it")
    origin = origin_fn()
    if not isinstance(origin, str) or not origin:
        raise GatewayUnavailable("this Kiro Crew gives the app no loopback origin to call it")
    try:
        port = urlsplit(origin).port
    except ValueError:
        port = None
    if port is None:
        raise GatewayUnavailable("the gateway origin names no port")
    token = await token_fn()
    if not isinstance(token, str) or not token:
        raise GatewayUnavailable("the gateway issued the app no token (is the app enabled?)")
    return origin.rstrip("/"), {"Cookie": f"mc_token_{port}={token}"}


async def _answer(resp: aiohttp.ClientResponse) -> Answer:
    try:
        body = await resp.json(content_type=None)
    except (ValueError, aiohttp.ContentTypeError):
        return Answer(resp.status)
    if isinstance(body, dict):
        return Answer(resp.status, body)
    return Answer(resp.status, rows=body if isinstance(body, list) else [])


async def _call(method: str, path: str, **kwargs: Any) -> Answer:
    origin, headers = await _target()
    timeout = aiohttp.ClientTimeout(total=_CALL_TIMEOUT_SECS)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(
                method, f"{origin}{path}", headers=headers, **kwargs
            ) as resp:
                return await _answer(resp)
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise GatewayUnavailable(
            f"the gateway could not be reached ({type(exc).__name__})"
        ) from exc


def available() -> bool:
    """Whether the bound context offers the token and origin these calls need."""
    ctx = _host.context()
    return callable(getattr(ctx, "app_token", None)) and callable(
        getattr(ctx, "gateway_origin", None)
    )


async def push_notification(payload: dict[str, Any]) -> Answer:
    """Push one notification; *payload* carries ``channel`` (the bare declared id)."""
    return await _call("POST", PUSH_PATH, json=payload)


async def open_slot(key: str, *, title: str, agent: str) -> Answer:
    """Create this app's chat slot under *key*, or answer the one it already owns.

    ``POST /api/chat/slots`` with the app token makes the slot this app's: the gateway
    stamps the caller's app on a named slot, refuses a key another owner holds, and lists
    the slot back in :func:`own_slots`.
    """
    return await _call("POST", SLOT_PATH, json={"name": key, "title": title, "agent": agent})


async def send_to_slot(key: str, message: str) -> Answer:
    """Start a turn on this app's own slot *key* with *message*.

    ``POST /api/chat?ws=1`` answers with the receipt as soon as the turn starts; the
    turn's output reaches the slot's own chat, never this call.
    """
    return await _call("POST", CHAT_PATH, json={"slot": key, "message": message})


async def own_slots() -> dict[str, dict[str, Any]]:
    """The chat slots this app owns, keyed by slot key, as the gateway lists them.

    Each row is the gateway's own slot projection (``running``, ``pending_approval``,
    ``needs_input`` and its recent ``messages``). A slot this app does not own is not
    in the gateway's answer.
    """
    answer = await _call("GET", SLOT_PATH)
    if not answer.ok:
        raise GatewayUnavailable(answer.error)
    return {
        str(row.get("key")): row
        for row in answer.rows
        if isinstance(row, dict) and isinstance(row.get("key"), str)
    }
