"""Ledger → this app's own vector index: git carries text, the data directory carries vectors.

This is the "back to database" half of the git-native sync. ``ledger.jsonl`` is the
synced source of truth (small, diffable, merge-reconcilable); this module projects it
into an index of this app's own, ``<data dir>/ledger_index.json``, so a *similar*
failure — not just a fingerprint-identical one — can surface a lesson a teammate
learned.

**The index is this app's, not Crew's memory.** The built-in projected the ledger into
Kiro Crew's shared episodic memory (``VectorMemoryStore``, source ``ops-ledger-import``),
which put teammate text from a git remote into every chat's recall. Ruling D6 on
kirodotdev/KiroCrew#26967 (option A) keeps an app's writes to its own data: the index
lives in this app's data directory and is embedded with the gateway's shared embedder,
``ctx.embed``, so the vectors match what the host's memory uses and no new reach is
needed. The cost the ruling accepted: a ledger lesson no longer comes up in an ordinary
chat's memory recall, only in this app's investigation briefs. Rows the built-in wrote
into Crew's memory stay there; this app never touches Crew's memory.

**Vectors are never committed.** A vector is derivable from its text, so git moves text
and each instance embeds locally; an instance rebuilds its whole index from a fresh
clone with no extra state. Each vector is stored with the embedder's ``model_id``, and a
model change drops the old vectors so they are embedded again.

**Import is incremental.** The index is keyed by ledger entry id: an import adds the
entries it does not hold (or whose text changed), drops the ones the ledger no longer
has, and embeds at most ``MAX_EMBED_PER_IMPORT`` rows per call, so a large first import
drains over successive cycles instead of stalling one. A row waiting for its vector is
still found by keyword.

See ``docs/spec.md`` § Ledger sync.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _host, ledger
from .models import LedgerEntry
from ._host import app_data_dir, atomic_write, sel

logger = logging.getLogger(__name__)

APP_NAME = "ops-mission-control"

#: The index file, in this app's data directory. Local and NOT synced: it records what
#: THIS machine embedded. Safe to delete — the next import rebuilds it from the ledger.
INDEX_FILENAME = "ledger_index.json"

#: The index format this module writes; any other is rebuilt.
_INDEX_VERSION = 1

#: A lesson too short to be a sentence is not worth indexing; one over the cap is cut,
#: because a truncated fix still points at the answer.
TEXT_MIN = 10
TEXT_MAX = 2000

#: Tag applied to every projected row, kept for the rows' shape: the index holds only
#: ledger text.
SOURCE_TAG = "ops-ledger"

#: Rows embedded per import. Each embed costs a fraction of a second on CPU, so this
#: bounds the work one hygiene pass or dispatch cycle can trigger.
MAX_EMBED_PER_IMPORT = 200

#: Rows the index holds at most. The ledger's own hygiene prunes it far below this.
MAX_INDEX_ROWS = 10_000

_WORD = re.compile(r"[A-Za-z0-9_]{3,}")


def index_path() -> Path:
    return app_data_dir(APP_NAME) / INDEX_FILENAME


def entry_text(entry: LedgerEntry) -> str:
    """The searchable text for one ledger entry.

    Pattern AND fix together: the pattern is what a responder recognizes, the fix is
    what they need, and embedding only the pattern would match the right lesson and hand
    back nothing actionable.
    """
    text = f"{entry.pattern.strip()} — fix: {entry.fix.strip()}".strip()
    return text[:TEXT_MAX]


def _importance(entry: LedgerEntry) -> float:
    """Map ledger confidence/trust onto a 0..1 importance, used to break score ties.

    A verified, high-confidence, frequently-used lesson should outrank a one-off
    observation — otherwise the ledger's own quality signals are thrown away at the
    boundary.
    """
    score = 0.4
    if entry.trust == "verified":
        score += 0.25
    if entry.confidence == "high":
        score += 0.20
    if entry.use_count >= 3:
        score += 0.15
    return min(1.0, score)


def _pack(vector: list[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")


def _unpack(raw: Any) -> list[float] | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        data = base64.b64decode(raw.encode("ascii"), validate=True)
    except (ValueError, UnicodeError):
        return None
    if not data or len(data) % 4:
        return None
    return list(struct.unpack(f"<{len(data) // 4}f", data))


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def _words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text)}


@dataclass
class AppLedgerIndex:
    """This app's ledger index: one row per ledger entry, a vector once embedded.

    Blocking file and embed work throughout: use it from a worker thread.
    """

    path: Path
    embed: Any = None
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    model: str = ""

    @classmethod
    def open(cls, path: Path | None = None, embed: Any = None) -> AppLedgerIndex:
        """Load the index at *path* (this app's by default); an unreadable one is empty.

        An index that cannot be read is rebuilt, never trusted: it holds only what the
        ledger already says.
        """
        index = cls(path=path if path is not None else index_path(), embed=embed)
        try:
            raw = json.loads(index.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = None
        except (OSError, ValueError):
            logger.warning("ops-mission-control: ledger index unreadable; rebuilding it")
            raw = None
        if isinstance(raw, dict) and raw.get("version") == _INDEX_VERSION:
            rows = raw.get("rows")
            if isinstance(rows, dict):
                index.rows = {
                    str(k): v for k, v in rows.items() if isinstance(v, dict) and "text" in v
                }
            model = raw.get("model")
            index.model = model if isinstance(model, str) else ""
        return index

    def _model_id(self) -> str:
        try:
            model = getattr(self.embed, "model_id", "")
        except Exception:  # noqa: BLE001 — an embedder that cannot name its model
            return ""
        return model if isinstance(model, str) else ""

    def _embed(self, text: str) -> list[float] | None:
        call = getattr(self.embed, "embed_sync", None)
        if not callable(call):
            return None
        try:
            vector = call(text)
        except Exception:  # noqa: BLE001 — a failed embed leaves the row keyword-only
            logger.debug("ops-mission-control: ledger index embed failed", exc_info=True)
            return None
        if not isinstance(vector, list) or not vector:
            return None
        return [float(v) for v in vector]

    def sync(self, entries: list[LedgerEntry]) -> dict[str, int]:
        """Hold one row per indexable entry of *entries*; drop the rest.

        Returns ``{"scanned", "written", "skipped", "removed"}``. A row whose text is
        unchanged keeps its vector.
        """
        result = {"scanned": len(entries), "written": 0, "skipped": 0, "removed": 0}
        keep: set[str] = set()
        for entry in entries:
            text = entry_text(entry)
            if len(text) < TEXT_MIN:
                result["skipped"] += 1
                continue
            keep.add(entry.entry_id)
            row = self.rows.get(entry.entry_id)
            tags = [SOURCE_TAG, f"confidence:{entry.confidence}", f"trust:{entry.trust}"]
            if row is not None and row.get("text") == text:
                row["tags"] = tags
                row["importance"] = _importance(entry)
                continue
            if row is None and len(self.rows) >= MAX_INDEX_ROWS:
                result["skipped"] += 1
                continue
            self.rows[entry.entry_id] = {
                "text": text,
                "tags": tags,
                "importance": _importance(entry),
                "vector": None,
            }
            result["written"] += 1
        for entry_id in [k for k in self.rows if k not in keep]:
            del self.rows[entry_id]
            result["removed"] += 1
        return result

    def embed_pending(self, limit: int = MAX_EMBED_PER_IMPORT) -> int:
        """Embed up to *limit* rows that have no vector for the current model."""
        model = self._model_id()
        if not model:
            return 0
        if model != self.model:
            for row in self.rows.values():
                row["vector"] = None
            self.model = model
        embedded = 0
        for row in self.rows.values():
            if embedded >= limit:
                break
            if row.get("vector"):
                continue
            vector = self._embed(str(row.get("text", "")))
            if vector is None:
                break
            row["vector"] = _pack(vector)
            embedded += 1
        return embedded

    def embed_query(self, text: str) -> list[float] | None:
        """*text*'s vector in the index's space, or ``None``."""
        if not text.strip() or not self.model or self._model_id() != self.model:
            return None
        return self._embed(text)

    def search_episodic(
        self,
        *,
        query_embedding: list[float] | None = None,
        query_text: str = "",
        limit: int = 5,
        tag_filter: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Rows most like the query: by vector when both sides have one, else by words."""
        wanted = set(tag_filter or ())
        query_words = _words(query_text)
        scored: list[tuple[float, float, dict[str, Any]]] = []
        for row in self.rows.values():
            if wanted and not wanted.issubset(set(row.get("tags") or ())):
                continue
            vector = _unpack(row.get("vector")) if query_embedding else None
            if vector is not None and query_embedding:
                score = _cosine(query_embedding, vector)
            else:
                words = _words(str(row.get("text", "")))
                overlap = len(query_words & words)
                score = overlap / math.sqrt(len(words) * max(len(query_words), 1)) if words else 0.0
            if score <= 0.0:
                continue
            scored.append((score, float(row.get("importance") or 0.0), row))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [
            {"text": row.get("text", ""), "tags": list(row.get("tags") or ()), "score": score}
            for score, _importance_value, row in scored[: max(0, int(limit))]
        ]

    def save(self) -> None:
        payload = json.dumps(
            {"version": _INDEX_VERSION, "model": self.model, "rows": self.rows},
            sort_keys=True,
        )
        atomic_write(self.path, payload)

    def close(self) -> None:
        """Nothing to release: kept so a caller can treat the index like a store."""


def open_index() -> AppLedgerIndex:
    """This app's index, with the gateway's embedder when it can serve."""
    return AppLedgerIndex.open(embed=_host.embedder())


def import_pending(store: Any = None, *, limit: int = MAX_EMBED_PER_IMPORT) -> dict[str, int]:
    """Bring the index level with the ledger, then embed up to *limit* rows.

    ``store`` is the index to write (this app's own by default), injected so a caller
    that already holds it does not load it twice. Returns
    ``{"scanned", "written", "skipped", "removed", "embedded"}``. Never raises — the
    index is an enhancement to matching, and failing to build it must not fail the cycle
    that asked for it.
    """
    result = {"scanned": 0, "written": 0, "skipped": 0, "removed": 0, "embedded": 0}
    try:
        entries = ledger.read_entries()
    except Exception:  # noqa: BLE001 — a ledger fault is reported, never fatal here
        logger.exception("ops-mission-control: could not read ledger for indexing")
        return result
    try:
        index = store if store is not None else open_index()
        result.update(index.sync(entries))
        result["embedded"] = index.embed_pending(limit)
        index.save()
    except Exception:  # noqa: BLE001 — no index is a supported state
        logger.exception("ops-mission-control: ledger index import failed")
        return result
    if result["written"] or result["removed"] or result["embedded"]:
        sel().log_api_access(
            caller="ops-mission-control",
            operation="ledger_index_import",
            outcome="success",
            resources=(
                f"written={result['written']} removed={result['removed']} "
                f"embedded={result['embedded']}"
            ),
        )
    return result


def search_similar(
    store: Any,
    query: str,
    *,
    limit: int = 5,
    query_embedding: list[float] | None = None,
) -> list[dict]:
    """Ledger rows similar to ``query``, most relevant first.

    Returns ``[]`` on any fault: semantic recall is additive to fingerprint matching,
    never a prerequisite for it.
    """
    if not query.strip():
        return []
    try:
        return list(
            store.search_episodic(
                query_embedding=query_embedding,
                query_text=query,
                limit=limit,
                tag_filter=[SOURCE_TAG],
            )
            or []
        )
    except Exception:  # noqa: BLE001 — never break an investigation over search
        logger.exception("ops-mission-control: semantic ledger search failed")
        return []


def reset_cursor() -> None:
    """Forget the index, forcing a full re-projection and re-embed.

    For an operator whose index was lost or corrupted. The ledger is untouched; the next
    import rebuilds the index from it.
    """
    try:
        index_path().unlink(missing_ok=True)
    except OSError:
        logger.exception("ops-mission-control: could not reset the ledger index")
