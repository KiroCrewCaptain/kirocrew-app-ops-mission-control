"""Open an incident's investigation chat and start it, from the app itself.

The incident panel shows the chat slot under ``ops-mission-control-<incident id>``. An
unattended dispatch run has no slot tool and no credential for ``POST /api/chat/slots``,
so when the dispatch agent was the one asked to open that slot it fell back to
``spawn_run``: the investigation ran, but no slot existed under the key and the panel said
it could not load the chat. The app holds its own token, so ``POST /dispatch`` opens the
slot here, under the exact key, and sends the kickoff as its first turn. The slot is the
app's, so the board's own-slot reads and the Slack thread link find it too.

When the gateway cannot be called (no token or origin, the app disabled, a refusal), the
claim is reported as not launched and the dispatch SOP starts the investigation with
``spawn_run`` as before.
"""

from __future__ import annotations

import logging

from . import gateway_api
from .dispatch import ClaimedIncident, _safe_field

logger = logging.getLogger(__name__)

#: The app agent an investigation runs on: the one the dispatch job runs on, whose
#: prompt already routes an investigation kickoff to ``sops/investigate.md``.
INVESTIGATOR_AGENT = "ops-mission-control-dispatch"

#: The longest slot title sent; the gateway shortens a longer one anyway.
_TITLE_MAX = 120


def kickoff(claimed: ClaimedIncident, brief: str) -> str:
    """The first message of an incident's investigation: the SOP to follow, then the brief."""
    incident = claimed.incident
    return "\n".join(
        [
            f"Investigate incident {incident.incident_id} for Ops Mission Control.",
            "Follow ~/.kiro/crew/skills/ops-mission-control/ops-mission-control/sops/"
            "investigate.md and the ops-mission-control skill.",
            f"Operating mode: {incident.operating_mode}.",
            "Phase 4 is mandatory: record your diagnosis with POST /incident/transition, "
            "or the board shows this incident as stopped with no diagnosis.",
            "",
            brief,
        ]
    )


def title(claimed: ClaimedIncident) -> str:
    """The slot's title, ``<incident id> — <signal title>``, the provider's title redacted."""
    incident = claimed.incident
    text = f"{incident.incident_id} — {_safe_field(incident.signal.title)}".strip()
    return text[:_TITLE_MAX]


async def launch(claimed: ClaimedIncident, brief: str, slot_key: str) -> bool:
    """Open *slot_key* as this app's slot and start the investigation in it.

    True once the gateway took the kickoff. False when it could not be called or
    refused either step; the dispatch SOP then launches the investigation itself.
    """
    incident_id = claimed.incident.incident_id
    if not gateway_api.available():
        return False
    try:
        opened = await gateway_api.open_slot(
            slot_key, title=title(claimed), agent=INVESTIGATOR_AGENT
        )
        if not opened.ok:
            logger.warning(
                "ops-mission-control: could not open the investigation chat for %s: %s",
                incident_id,
                opened.error,
            )
            return False
        sent = await gateway_api.send_to_slot(slot_key, kickoff(claimed, brief))
    except gateway_api.GatewayUnavailable as exc:
        logger.warning(
            "ops-mission-control: could not start the investigation chat for %s: %s",
            incident_id,
            exc,
        )
        return False
    if not sent.ok:
        logger.warning(
            "ops-mission-control: the investigation chat for %s did not take its kickoff: %s",
            incident_id,
            sent.error,
        )
        return False
    return True
