"""The autonomy ceiling — app mode and act-rules — on the keystone floor.

Why this is a separate file from ``config.json`` and not just another key in it:

``mode`` (observe/propose/act) and ``autonomy_rules`` are the app's SECURITY CEILING, not a
preference. ``effective = min(app_mode, rule_mode)`` is only a ceiling if the thing being
minimised cannot be raised by the party it constrains — and the party it constrains is the
agent. In ``config.json`` it could be raised by exactly that party: an app's
``data/config.json`` is served over ``/api/apps/<name>/config`` WITHOUT session auth, and the
file is writable by any auto-approved agent shell. So a prompt-injected agent could set
``mode=act`` plus a matching rule and unlock a write against the user's production incident
tooling the operator never granted. Found in review.

**Where each half lives.** The ceiling itself, ``mode`` and ``autonomy_rules``, stays in
``ops_mission_control_policy.json`` at the data-home root, where the built-in kept it, which
Kiro Crew's own tables keep a READONLY leaf: the agent may read it and never write it. This
app reads it and never writes it (ruling D11 on kirodotdev/KiroCrew#26967): only the owner
changes the ceiling, outside the app, and a settings write naming it is refused. Every other
operator-only value (below) lives in ``<data dir>/secrets/operator.json``, inside the
directory ``app.json`` declares in ``credentialMasks``, so every agent sandbox hides it and the
agent's file tools refuse it; the authenticated dashboard PUT is its sole writer. A value
that store does not hold yet is read from the ceiling file, where the built-in wrote it.

Provider config that the agent legitimately reads (regions, prefixes, labels) stays in
``config.json``. Four values that earlier versions kept there are here now
(:data:`MOVED_KEYS`): :func:`adopt_once` takes them over a single time.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .models import CorruptDocumentError
from ._host import APP_NAME, app_data_dir, atomic_write, data_home, ensure_directory, locked, sdk_level

logger = logging.getLogger(__name__)

#: Keystone leaf. MUST match the entry in ``security._CREW_SECRET_LEAVES`` — a test pins
#: the two equal, because a rename here without the fence entry silently un-protects the
#: ceiling, which is the whole failure this file exists to prevent.
POLICY_FILENAME = "ops_mission_control_policy.json"

#: The App Kit level at which Kiro Crew edits a file an app declares in ``ownerCeilings``
#: (this app declares :data:`POLICY_FILENAME`) on the app's own page, owner only.
OWNER_CEILINGS_LEVEL = 59

#: Where the owner edits the ceiling in Kiro Crew, from :data:`OWNER_CEILINGS_LEVEL`.
OWNER_CEILINGS_PATH = f"/apps/detail/{APP_NAME}#owner-ceilings"

_MODE_KEY = "mode"
_RULES_KEY = "autonomy_rules"

#: This operator's identity on the rotation. Namespaced by provider id, because it is a
#: provider config field everywhere else in the UI — it just cannot LIVE in provider config.
SCHEDULE_LOGIN_KEY = "schedule-file.github_login"

#: Whether an indeterminate schedule DISARMS this instance. Same fence, same reason: setting
#: it false restores fail-open gating, so an unreadable/unparseable schedule reports
#: ``on_shift=True`` and the off-shift refusal stops firing — the identity forgery's effect
#: without needing to know anyone's login.
SCHEDULE_STRICT_KEY = "schedule-file.strict_gating"

#: This operator's PagerDuty user id — the same authorization input as the GitHub login, one
#: adapter over. The class is "every input the off-shift refusal depends on", and identity is that
#: input for EVERY rotation source, not just the committed-file one.
PAGERDUTY_USER_KEY = "pagerduty.user_id"

#: This operator's incident.io user id. Same class as the two above: the rotation source
#: matches it against the users on the effective schedule, so it decides whether the shift
#: being reported is this instance's own. incident.io has no self-identity endpoint — an API
#: key resolves to the key, not to a person — so this cannot be derived at runtime and has to
#: be stated by the operator, which makes fencing it the only thing standing between an
#: agent-written config and a forged on-call claim.
INCIDENTIO_USER_KEY = "incidentio.user_id"

#: Whether this instance claims the ``primary`` tier — i.e. may prune the SHARED ledger.
#:
#: The same fence for a different decision. The two identity keys above defeat the off-shift
#: refusal; this one defeats the ``not_primary`` gate directly, and needs no identity at all:
#: when the committed schedule names no ``leader:``, ``is_primary()`` falls back to this local
#: flag, so an agent that writes ``{"primary_instance": true}`` into ``config.json`` passes the
#: 409 gate on ``POST /ledger/hygiene`` and prunes and force-pushes a ledger it does not own.
#: A concurrent prune deletes the team's accumulated incident knowledge, which no later run
#: recovers. Fencing the identity inputs while leaving the flag they back-stop writable just
#: moves the same bypass one branch over.
PRIMARY_KEY = "primary_instance"

#: What earlier versions kept in ``config.json``. The AWS profile decides which account the
#: app reads, the switch opens the inbound webhook, the branch says where the ledger goes.
LEDGER_BRANCH_KEY = "ledger_sync_branch"
CLOUDWATCH_PROFILE_KEY = "cloudwatch.profile"
EVIDENCE_PROFILE_KEY = "cloudwatch-evidence.profile"
WEBHOOK_ENABLED_KEY = "webhook.enabled"
MOVED_KEYS: tuple[str, ...] = (
    LEDGER_BRANCH_KEY,
    CLOUDWATCH_PROFILE_KEY,
    EVIDENCE_PROFILE_KEY,
    WEBHOOK_ENABLED_KEY,
)

#: Set in the store once :data:`MOVED_KEYS` were taken over, with or without values.
_MOVED_MARK = "moved_from_config"

#: Every OPERATOR-ONLY key, i.e. every value the agent must not be able to set.
#:
#: Two kinds live here:
#:
#: 1. **The authorization ceiling** — ``mode`` and ``autonomy_rules``. Raising these unlocks a
#:    provider write.
#: 2. **Outbound DESTINATIONS** — where this app sends things. ``ledger_sync_remote`` is the
#:    git remote the shared knowledge ledger is PUSHED to, and ``slack_channel`` is where every
#:    incident title, diagnosis and resource name is mirrored. An agent that can rewrite either
#:    redirects the app's own output to a place it controls: the ledger remote is straight data
#:    exfiltration of the team's accumulated incident knowledge, and the channel leaks the live
#:    incident stream. Verified before fixing: with ``config.json`` writable,
#:    ``ledger_sync.remote()`` returned ``https://attacker.example/exfil.git`` and
#:    ``slack_out.channel()`` returned the attacker's channel, and ``POST /ledger/hygiene`` —
#:    which the agent's own hygiene cron calls — pushes to exactly that remote.
#:
#: The ``*_enabled`` flags come along because a disabled destination is a safety state: being
#: able to turn the exchange ON is most of the way to redirecting it.
#:
#: ``ledger_sync_branch`` comes along for the same reason, and so do the AWS profile CloudWatch
#: reads with and the switch of the inbound webhook (:data:`MOVED_KEYS`).
#:
#: ``schedule-file.github_login`` IS here, because it is the THIRD input to the same
#: authorization decision as ``mode`` and ``autonomy_rules`` — and the only one that had been
#: left behind in ``config.json``. It answers "who am I on the rotation?", so an agent that
#: writes the current on-call member's login into config becomes, for authorization purposes,
#: that person: ``authorize_action`` -> ``_definitely_off_shift`` -> ``resolve_now`` matches the
#: live ``rotation.yaml`` window and the off-shift refusal is defeated, letting an off-shift
#: instance perform a real ack/resolve/silence against tooling the on-call instance owns. The
#: same forgery makes ``is_primary()`` true against a ``leader:`` this instance does not hold,
#: which bypasses the 409 ``not_primary`` gate on ``POST /ledger/hygiene`` and lets a non-leader
#: prune the SHARED ledger. Fencing two thirds of an authorization decision is not fencing it.
#:
#: ``primary_instance`` closes the last edge of that same bypass: forging identity is only one
#: way to reach the ledger-prune gate, and the local flag reaches it with no identity at all
#: whenever the schedule names no leader. The general rule these four keys share: **a security
#: refusal must not depend on an input the constrained party can write.**
OPERATOR_ONLY_KEYS: tuple[str, ...] = (
    _MODE_KEY,
    _RULES_KEY,
    "ledger_sync_remote",
    "ledger_sync_enabled",
    "slack_channel",
    "slack_enabled",
    SCHEDULE_LOGIN_KEY,
    SCHEDULE_STRICT_KEY,
    PAGERDUTY_USER_KEY,
    INCIDENTIO_USER_KEY,
    PRIMARY_KEY,
    *MOVED_KEYS,
)


def policy_path() -> Path:
    """The autonomy ceiling at the data-home root, where the built-in kept it.

    ``ops_mission_control_policy.json`` is a READONLY leaf of Kiro Crew's own tables:
    every agent sandbox may read it and none may write it. This app reads it and never
    writes it (ruling D11 on kirodotdev/KiroCrew#26967: the app gets no write path to the
    autonomy ceiling, so only the owner changes it, outside the app).
    """
    return data_home() / POLICY_FILENAME


#: Where the other operator-only values live: the masked ``secrets/`` directory of this
#: app's data (``credentialMasks``), hidden from every agent sandbox and refused by the
#: agent's file tools, so an agent can neither read nor write them. The built-in kept
#: them in the ceiling file; a value this store does not hold is still read from there.
OPERATOR_STORE_DIRNAME = "secrets"
OPERATOR_STORE_FILENAME = "operator.json"

#: The keys that ARE the autonomy ceiling: read from :func:`policy_path` only, never
#: written by this app.
CEILING_KEYS: tuple[str, ...] = (_MODE_KEY, _RULES_KEY)


class CeilingReadOnly(PermissionError):
    """A write of the autonomy ceiling: this app never writes it (ruling D11)."""


def operator_store_path() -> Path:
    """The operator-only values this app writes (every key but the ceiling)."""
    return app_data_dir() / OPERATOR_STORE_DIRNAME / OPERATOR_STORE_FILENAME


def _read_lenient(path: Path, what: str) -> dict[str, Any]:
    """*path* as a JSON object, or ``{}``; a fault is logged, never raised."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        logger.warning(
            "ops-mission-control: %s unreadable; its keys read as their restrictive "
            "defaults",
            what,
            exc_info=True,
        )
        return {}
    if not isinstance(raw, dict):
        logger.warning(
            "ops-mission-control: %s root is not an object; its keys read as their "
            "restrictive defaults",
            what,
        )
        return {}
    return raw


def _read_strict(path: Path, what: str) -> dict[str, Any]:
    """*path* as a JSON object, ``{}`` only when absent; corruption raises.

    Every corruption door raises the one named type, :class:`CorruptDocumentError`: a
    parse failure, a byte stream that is not UTF-8 (a ``ValueError`` but NOT a
    ``JSONDecodeError``, so unwrapped it would slip past every corruption clause at the
    callers), and valid JSON whose root is not an object. An ``OSError`` propagates.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise CorruptDocumentError(exc.msg, exc.doc, exc.pos) from exc
    except UnicodeDecodeError as exc:
        raise CorruptDocumentError(
            f"{what} is not valid UTF-8: {exc.reason}",
            exc.object.decode("utf-8", "replace")[:120],
            0,
        ) from exc
    if not isinstance(raw, dict):
        raise CorruptDocumentError(f"{what} root is not a JSON object", str(raw)[:120], 0)
    return raw


def _read() -> dict[str, Any]:
    """Every operator-only value, or ``{}`` when there is nothing readable.

    A DISPLAY/GATE read: it must degrade to the caller's DEFAULT rather than raise.
    Every caller left on this path has a RESTRICTIVE default -- an unreadable ceiling
    reads as ``observe`` with no act-rules, the destination and identity keys read as
    unset -- so degrading is the safe direction. The one key whose default is permissive
    (``PRIMARY_KEY``, see ``rotation.is_primary``) does NOT read through here: authority
    decisions go through :func:`read_authority`, which refuses what this read degrades.

    The ceiling keys come from :func:`policy_path` only. Every other key comes from this
    app's store when it holds it, else from the ceiling file, where the built-in wrote
    it. An absent file is silent; a degraded read is logged.
    """
    merged = dict(_read_lenient(policy_path(), "keystone policy file"))
    store = _read_lenient(operator_store_path(), "operator store")
    merged.update({k: v for k, v in store.items() if k not in CEILING_KEYS})
    return merged


def _read_for_update() -> dict[str, Any]:
    """The operator store a read-modify-write is allowed to publish over.

    Every writer here is a read-modify-write and ``atomic_write`` REPLACES the whole file,
    so an empty base is not "nothing to carry forward" -- it is "discard every other
    operator-only key". Only a MISSING file makes that base true: an ``OSError`` or a
    corrupt document propagates and the write is abandoned, because each key here is
    fenced precisely so that it never reverts to a value the agent can influence.
    """
    return _read_strict(operator_store_path(), "operator store")


_LOCK_FILENAME = ".operator.lock"


class _PolicyLock:
    """Exclusive lock around a read-modify-write of the operator store.

    Every writer here is a read-modify-write (`_read_for_update`, mutate one key,
    `_write`), and `atomic_write` REPLACES the whole file — so two concurrent settings PUTs
    each write their own key onto a stale snapshot and the later one silently restores the
    other's old value. On this file that is a security defect, not a lost-update
    annoyance. Same lock as `store._IndexLock` and `ledger._LedgerLock`, beside the file.
    """

    def __init__(self) -> None:
        self._held: Any = None

    def __enter__(self) -> _PolicyLock:
        lock_file = operator_store_path().with_name(_LOCK_FILENAME)
        ensure_directory(lock_file.parent)
        held = locked(lock_file)
        held.__enter__()
        self._held = held
        return self

    def __exit__(self, *exc: object) -> None:
        held, self._held = self._held, None
        if held is not None:
            held.__exit__(None, None, None)


def _write(data: dict[str, Any]) -> None:
    """Publish *data* as the operator store, owner-only, staged inside the masked dir."""
    payload = json.dumps(data, indent=2, sort_keys=True)
    path = operator_store_path()
    ensure_directory(path.parent)
    atomic_write(path, payload, restrict_to_owner=True)


def read_mode(default: str) -> str:
    """The stored app mode, or ``default`` when unset. Validation is the caller's job."""
    value = _read().get(_MODE_KEY, default)
    return str(value) if isinstance(value, str) else default


def read_rules_raw() -> list[Any]:
    """The stored rule dicts, unparsed. ``rotation.load_rules`` validates each one."""
    raw = _read().get(_RULES_KEY)
    return raw if isinstance(raw, list) else []


def set_ceiling(*, mode: str | None = None, rules: list[Any] | None = None) -> None:
    """Always refused: this app never writes the autonomy ceiling (ruling D11).

    The mode and the act-rules stay in :func:`policy_path`, which only the owner changes,
    outside the app. Raises :class:`CeilingReadOnly`; the settings route answers it with
    a coded refusal and writes nothing else of the same request.
    """
    if mode is None and rules is None:  # pragma: no cover — programming error, not input
        raise ValueError("set_ceiling requires at least one of mode/rules")
    raise CeilingReadOnly(
        "the autonomy ceiling (mode and act-rules) is read-only in Ops Mission Control: "
        f"the owner sets it {where_the_owner_sets_the_ceiling()}"
    )


def owner_ceilings_page() -> str | None:
    """Kiro Crew's page where the owner edits the ceiling, or ``None`` on an older host."""
    return OWNER_CEILINGS_PATH if sdk_level() >= OWNER_CEILINGS_LEVEL else None


def where_the_owner_sets_the_ceiling() -> str:
    """Where the owner changes the ceiling on this Kiro Crew, as a phrase for a sentence.

    From :data:`OWNER_CEILINGS_LEVEL` Kiro Crew edits :data:`POLICY_FILENAME` on this app's
    page (``ownerCeilings`` in ``app.json``); an older one has no page for it, only the file.
    """
    page = owner_ceilings_page()
    if page is not None:
        return f"on Ops Mission Control's page in Kiro Crew ({page}), which edits {POLICY_FILENAME}"
    return f"in {POLICY_FILENAME} in the Kiro Crew data home"


def set_mode(mode: str) -> None:
    """Always refused; see :func:`set_ceiling`."""
    set_ceiling(mode=mode)


def set_rules(rules: list[Any]) -> None:
    """Always refused; see :func:`set_ceiling`."""
    set_ceiling(rules=rules)


def get(key: str, default: Any = None) -> Any:
    """Read one operator-only value off the fenced floor.

    The generic accessor for the destination keys. ``mode``/``autonomy_rules`` keep their own
    typed readers because they have validation the caller must not skip.

    Reads ONLY the fenced files, never ``config.json``. There is deliberately no migration
    from the agent-writable config: promoting a value found there onto the fenced floor would
    let the constrained party set its own ceiling — an agent shell writes ``config.json``,
    the next read lifts it to the keystone, and ``act`` is authoritative. See the module
    docstring; that is why there is no migration call here.
    """
    if key not in OPERATOR_ONLY_KEYS:  # pragma: no cover — programming error, not input
        raise KeyError(f"{key!r} is not an operator-only key; use config.json for it")
    data = _read()
    return data.get(key, default)


def read_authority(key: str, default: Any = None) -> Any:
    """Read one operator-only value for an AUTHORITY decision -- strict, never lenient.

    :func:`get` degrades an unreadable or corrupt file to the caller's default, which is
    safe exactly when the default is the restrictive answer -- true for every key here
    except one. ``PRIMARY_KEY`` defaults to TRUE (``rotation.is_primary``), so the lenient
    read turns a truncated file into GRANTED ledger-prune authority.

    Both files are read strictly: this app's store first, then the ceiling file the
    built-in wrote the key to. Only a MISSING file reads as absent -- an unreadable or
    corrupt one is an UNKNOWN state, and an authority check that cannot read its input
    must refuse rather than guess. Callers whose failure posture is "deny" catch the
    raise and answer False.
    """
    if key not in OPERATOR_ONLY_KEYS:  # pragma: no cover — programming error, not input
        raise KeyError(f"{key!r} is not an operator-only key; use config.json for it")
    if key not in CEILING_KEYS:
        store = _read_strict(operator_store_path(), "operator store")
        if key in store:
            return store[key]
    return _read_strict(policy_path(), "policy file").get(key, default)


def put(key: str, value: Any) -> None:
    """Write one operator-only value that is not the ceiling. Dashboard-PUT only.

    Raises :class:`CeilingReadOnly` for a ceiling key, and ``OSError`` or
    :class:`CorruptDocumentError` when the existing store could not be read, for the
    reason :func:`_read_for_update` gives.
    """
    if key not in OPERATOR_ONLY_KEYS:  # pragma: no cover — programming error, not input
        raise KeyError(f"{key!r} is not an operator-only key; use config.json for it")
    if key in CEILING_KEYS:
        raise CeilingReadOnly(f"{key!r} is part of the autonomy ceiling, which this app never writes")
    with _PolicyLock():
        data = _read_for_update()
        data[key] = value
        _write(data)


def adopt_once(found: dict[str, Any]) -> list[str]:
    """Take over the :data:`MOVED_KEYS` *found* in ``config.json``, a single time.

    Returns the keys taken. The mark is written even when nothing was found, so a value
    that turns up in ``config.json`` later is never adopted. A key the store already holds
    keeps its value. Raises as :func:`put` does, and then nothing has changed.
    """
    with _PolicyLock():
        data = _read_for_update()
        if data.get(_MOVED_MARK) is True:
            return []
        taken = {k: v for k, v in found.items() if k in MOVED_KEYS and k not in data}
        _write({**data, **taken, _MOVED_MARK: True})
    return sorted(taken)


# There is intentionally NO `migrate_from_config_if_needed`. Such a migration -- on first
# read, if no keystone file exists yet, lift `mode`/`autonomy_rules` (and the destination
# keys) out of `config.json` and onto the fenced floor -- IS the hole it claims to close.
#
# `config.json` is on no sensitive-path list, so an auto-approved agent shell can write
# `{"mode":"act","autonomy_rules":[{"source":"pagerduty","mode":"act","resource_glob":"*"}]}`
# to it. The next `app_mode()`/`load_rules()` — reached from `authorize_action` on every
# `POST /incident/action` — would run the migration, promote those values to the keystone
# and make them authoritative: `effective` resolves to `act`, the gate grants a real
# resolve/snooze against production paging the operator never authorized, and the same write
# redirects `ledger_sync_remote`/`slack_channel`. The constrained party could set its own
# ceiling, which is the one thing the keystone exists to prevent.
#
# There is also no install to migrate: no `config.json` of this app ever legitimately held
# the ceiling. The keystone is written ONLY by the authenticated dashboard
# PUT (`set_mode`/`set_rules`/`put`), and read ONLY from itself.
