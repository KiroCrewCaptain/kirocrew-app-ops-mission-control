"""Tests for the ledger → this app's own vector index.

Ruling D6 on kirodotdev/KiroCrew#26967 keeps the projection in this app's data
directory, embedded with the gateway's shared embedder (``ctx.embed``), never in Crew's
shared memory. The properties tested here:

1. **The index is the app's own file.** It lives under ``ctx.data_dir`` and nothing in
   Crew's memory is written or read.
2. **Import is incremental and bounded.** A second import of an unchanged ledger embeds
   nothing; an import embeds at most a bounded number of rows; a removed entry drops.
3. **Vectors follow the embedder's model.** A model change drops the old vectors.
4. **Recall works with or without vectors**, by cosine similarity when both sides have
   one and by words otherwise.
5. **Nothing is fatal.** A broken index or embedder degrades to "no semantic search",
   never to a failed cycle.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from backend import ledger, ledger_index
from backend.models import LedgerEntry


class _FakeEmbed:
    """``ctx.embed``'s two members the index uses: ``model_id`` and ``embed_sync``.

    A bag-of-words vector over a fixed vocabulary, so similar text is near in cosine.
    """

    VOCAB = ("dlq", "queue", "access", "denied", "database", "outage", "pipeline", "config")

    def __init__(self, model_id: str = "fake-model-1") -> None:
        self.model_id = model_id
        self.calls = 0

    def embed_sync(self, text: str) -> list[float] | None:
        self.calls += 1
        words = text.lower()
        vector = [float(words.count(w)) for w in self.VOCAB]
        return vector if any(vector) else [0.01] * len(self.VOCAB)


class _Env(unittest.TestCase):
    """Isolated data home: the ledger and the index are real files."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self._prev = os.environ.get("KIROCREW_HOME")
        os.environ["KIROCREW_HOME"] = str(self.tmp)

    def tearDown(self) -> None:
        if self._prev is None:
            os.environ.pop("KIROCREW_HOME", None)
        else:
            os.environ["KIROCREW_HOME"] = self._prev
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _seed(n: int, *, prefix: str = "lesson") -> None:
        """Seed n entries in ONE write (``upsert`` per entry is O(N^2))."""
        entries = [
            LedgerEntry.create(
                pattern=f"{prefix} {i}: a failure that recurs in the pipeline",
                fix=f"apply remediation number {i} to the upstream config",
            )
            for i in range(n)
        ]
        existing = ledger.read_entries() if ledger.ledger_path().exists() else []
        ledger._write_all(existing + entries)

    @staticmethod
    def _index(embed: Any = None) -> ledger_index.AppLedgerIndex:
        return ledger_index.AppLedgerIndex.open(embed=embed)


class TestTheIndexIsTheAppsOwn(_Env):
    def test_the_index_lives_in_the_apps_data_directory(self) -> None:
        from backend import _host

        self._seed(2)
        ledger_index.import_pending(self._index(_FakeEmbed()))
        path = ledger_index.index_path()
        self.assertTrue(path.is_file())
        self.assertEqual(path.parent, _host.app_data_dir())

    def test_nothing_reaches_crews_memory(self) -> None:
        import ast

        tree = ast.parse(Path(ledger_index.__file__).read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        for private in ("VectorMemoryStore", "write_episodic", "write_episodic_outcome"):
            self.assertNotIn(private, names)

    def test_the_default_index_uses_the_contexts_embedder(self) -> None:
        from backend import _host

        embed = _FakeEmbed()
        with mock.patch.object(_host, "embedder", return_value=embed):
            index = ledger_index.open_index()
        self.assertIs(index.embed, embed)


class TestIncrementalImport(_Env):
    def test_second_import_of_an_unchanged_ledger_embeds_nothing(self) -> None:
        self._seed(5)
        embed = _FakeEmbed()
        first = ledger_index.import_pending(self._index(embed))
        self.assertEqual((first["written"], first["embedded"]), (5, 5))
        calls = embed.calls
        second = ledger_index.import_pending(self._index(embed))
        self.assertEqual((second["written"], second["embedded"]), (0, 0))
        self.assertEqual(embed.calls, calls)

    def test_only_new_entries_are_written(self) -> None:
        self._seed(3)
        ledger_index.import_pending(self._index(_FakeEmbed()))
        self._seed(2, prefix="new")
        result = ledger_index.import_pending(self._index(_FakeEmbed()))
        self.assertEqual(result["written"], 2)

    def test_embedding_is_bounded_per_call(self) -> None:
        self._seed(30)
        result = ledger_index.import_pending(self._index(_FakeEmbed()), limit=10)
        self.assertEqual((result["written"], result["embedded"]), (30, 10))
        again = ledger_index.import_pending(self._index(_FakeEmbed()), limit=10)
        self.assertEqual((again["written"], again["embedded"]), (0, 10))

    def test_a_removed_entry_leaves_the_index(self) -> None:
        self._seed(3)
        ledger_index.import_pending(self._index(_FakeEmbed()))
        kept = ledger.read_entries()[:2]
        ledger._write_all(kept)
        result = ledger_index.import_pending(self._index(_FakeEmbed()))
        self.assertEqual(result["removed"], 1)
        self.assertEqual(set(self._index().rows), {e.entry_id for e in kept})

    def test_a_deleted_index_rebuilds_from_the_ledger(self) -> None:
        self._seed(4)
        ledger_index.import_pending(self._index(_FakeEmbed()))
        ledger_index.reset_cursor()
        self.assertFalse(ledger_index.index_path().exists())
        result = ledger_index.import_pending(self._index(_FakeEmbed()))
        self.assertEqual(result["written"], 4)

    def test_a_corrupt_index_is_rebuilt_not_trusted(self) -> None:
        self._seed(2)
        path = ledger_index.index_path()
        path.write_text("{not json", encoding="utf-8")
        result = ledger_index.import_pending(self._index(_FakeEmbed()))
        self.assertEqual(result["written"], 2)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], 1)

    def test_a_non_utf8_index_is_rebuilt(self) -> None:
        self._seed(1)
        ledger_index.index_path().write_bytes(b"\xff\xfe\x00garbage")
        result = ledger_index.import_pending(self._index(_FakeEmbed()))
        self.assertEqual(result["written"], 1)

    def test_without_an_embedder_rows_are_kept_for_keyword_recall(self) -> None:
        self._seed(2)
        result = ledger_index.import_pending(self._index(None))
        self.assertEqual((result["written"], result["embedded"]), (2, 0))
        rows = self._index().rows.values()
        self.assertTrue(all(row["vector"] is None for row in rows))


class TestVectorsFollowTheModel(_Env):
    def test_a_model_change_drops_the_old_vectors(self) -> None:
        self._seed(3)
        ledger_index.import_pending(self._index(_FakeEmbed("model-a")))
        result = ledger_index.import_pending(self._index(_FakeEmbed("model-b")))
        self.assertEqual(result["embedded"], 3)
        self.assertEqual(self._index().model, "model-b")

    def test_a_query_in_another_space_gets_no_vector(self) -> None:
        self._seed(1)
        ledger_index.import_pending(self._index(_FakeEmbed("model-a")))
        self.assertIsNone(self._index(_FakeEmbed("model-b")).embed_query("dlq"))
        self.assertIsNotNone(self._index(_FakeEmbed("model-a")).embed_query("dlq"))


class TestRowShape(_Env):
    def test_rows_are_tagged_so_ops_search_stays_scoped(self) -> None:
        self._seed(1)
        ledger_index.import_pending(self._index(_FakeEmbed()))
        row = next(iter(self._index().rows.values()))
        self.assertIn(ledger_index.SOURCE_TAG, row["tags"])

    def test_text_carries_both_pattern_and_fix(self) -> None:
        self._seed(1)
        ledger_index.import_pending(self._index(_FakeEmbed()))
        row = next(iter(self._index().rows.values()))
        self.assertIn("recurs in the pipeline", row["text"])
        self.assertIn("fix:", row["text"])

    def test_overlong_text_is_truncated_not_dropped(self) -> None:
        entry = LedgerEntry.create(pattern="x" * 5000, fix="y")
        ledger._write_all([entry])
        result = ledger_index.import_pending(self._index(_FakeEmbed()))
        self.assertEqual(result["written"], 1)
        row = self._index().rows[entry.entry_id]
        self.assertLessEqual(len(row["text"]), ledger_index.TEXT_MAX)

    def test_importance_reflects_ledger_quality(self) -> None:
        weak = LedgerEntry.create(pattern="p", fix="f")
        strong = LedgerEntry.create(pattern="p", fix="f")
        strong.trust = "verified"
        strong.confidence = "high"
        strong.use_count = 5
        self.assertGreater(ledger_index._importance(strong), ledger_index._importance(weak))
        self.assertLessEqual(ledger_index._importance(strong), 1.0)


class TestNeverFatal(_Env):
    def test_a_broken_index_is_survived(self) -> None:
        self._seed(1)

        class _Broken:
            def sync(self, _entries: Any) -> dict[str, int]:
                raise RuntimeError("index is broken")

        result = ledger_index.import_pending(_Broken())
        self.assertEqual(result["written"], 0)

    def test_a_raising_embedder_leaves_rows_keyword_only(self) -> None:
        self._seed(2)

        class _Raising(_FakeEmbed):
            def embed_sync(self, text: str) -> list[float] | None:
                raise RuntimeError("model unavailable")

        result = ledger_index.import_pending(self._index(_Raising()))
        self.assertEqual((result["written"], result["embedded"]), (2, 0))

    def test_an_empty_ledger_is_a_quiet_noop(self) -> None:
        result = ledger_index.import_pending(self._index(_FakeEmbed()))
        self.assertEqual(result["written"], 0)
        self.assertEqual(result["scanned"], 0)


class TestSearch(_Env):
    def _store_with(self, *pairs: tuple[str, str], embed: Any = None) -> Any:
        ledger._write_all([LedgerEntry.create(pattern=p, fix=f) for p, f in pairs])
        index = self._index(embed)
        ledger_index.import_pending(index)
        return index

    def test_a_vector_query_ranks_the_nearest_lesson_first(self) -> None:
        index = self._store_with(
            ("database outage on the primary", "fail over to the replica"),
            ("dlq fills on access denied", "fix the queue policy"),
            embed=_FakeEmbed(),
        )
        query = "queue dlq access denied"
        rows = ledger_index.search_similar(
            index, query, limit=1, query_embedding=index.embed_query(query)
        )
        self.assertEqual(len(rows), 1)
        self.assertIn("dlq fills", rows[0]["text"])

    def test_without_vectors_recall_is_by_words(self) -> None:
        index = self._store_with(
            ("database outage on the primary", "fail over to the replica"),
            ("dlq fills on access denied", "fix the queue policy"),
        )
        rows = ledger_index.search_similar(index, "database outage", limit=5)
        self.assertEqual(len(rows), 1)
        self.assertIn("database outage", rows[0]["text"])

    def test_blank_query_does_not_search(self) -> None:
        index = mock.Mock()
        self.assertEqual(ledger_index.search_similar(index, "   "), [])
        index.search_episodic.assert_not_called()

    def test_search_failure_returns_empty_rather_than_raising(self) -> None:
        class _Broken:
            def search_episodic(self, **kw: Any) -> list[dict]:
                raise RuntimeError("index corrupt")

        self.assertEqual(ledger_index.search_similar(_Broken(), "q"), [])


class TestScale(_Env):
    def test_two_thousand_entries_import_incrementally(self) -> None:
        self._seed(2000)
        first = ledger_index.import_pending(self._index(None))
        self.assertEqual(first["written"], 2000)
        again = ledger_index.import_pending(self._index(None))
        self.assertEqual(again["written"], 0)


class TestSemanticRecallWiring(_Env):
    """`attach_similar_lessons` is where the index finally reaches an investigation.

    The property that matters most is the SEPARATION: a semantic hit must never be
    presented, counted, or ranked as though the fingerprint had matched.
    """

    @staticmethod
    def _claimed(title: str = "DLQ fills on AccessDenied", resource: str = "my-queue"):
        from backend import store as inc_store
        from backend.dispatch import ClaimedIncident
        from backend.models import Signal

        signal = Signal.create(
            source="cloudwatch", native_id="alarm/x", title=title, resource=resource
        )
        incident = inc_store.claim(signal, operating_mode="observe")
        assert incident is not None
        return ClaimedIncident(incident=incident)

    def _indexed(self, n: int = 3) -> ledger_index.AppLedgerIndex:
        self._seed(n)
        index = self._index(_FakeEmbed())
        ledger_index.import_pending(index)
        return index

    def test_similar_entries_are_attached(self) -> None:
        from backend import dispatch

        index = self._indexed(3)
        claimed = dispatch.attach_similar_lessons(self._claimed(title="pipeline config"), index)
        self.assertTrue(claimed.similar)

    def test_production_dispatch_reads_the_apps_index(self) -> None:
        from backend import _host, dispatch

        self._seed(2)
        with mock.patch.object(_host, "embedder", return_value=_FakeEmbed()):
            ledger_index.import_pending()
            claimed = self._claimed(title="pipeline config")
            dispatch._attach_similar_safely(claimed)
        self.assertTrue(claimed.similar)

    def test_a_fingerprint_match_is_never_repeated_as_similar(self) -> None:
        from backend import dispatch

        index = self._indexed(2)
        entries = ledger.read_entries()
        claimed = self._claimed(title="pipeline config")
        claimed.matches = [entries[0]]
        dispatch.attach_similar_lessons(claimed, index, limit=5)
        self.assertNotIn(entries[0].entry_id, {e.entry_id for e in claimed.similar})

    def test_recall_does_not_inflate_use_counts(self) -> None:
        from backend import dispatch

        index = self._indexed(2)
        before = {e.entry_id: e.use_count for e in ledger.read_entries()}
        dispatch.attach_similar_lessons(self._claimed(title="pipeline config"), index, limit=5)
        after = {e.entry_id: e.use_count for e in ledger.read_entries()}
        self.assertEqual(before, after, "recall must not record a use")

    def test_no_index_is_a_quiet_noop(self) -> None:
        from backend import dispatch

        self._seed(1)
        claimed = dispatch.attach_similar_lessons(self._claimed(), None)
        self.assertEqual(claimed.similar, [])

    def test_a_broken_index_leaves_matches_intact(self) -> None:
        from backend import dispatch

        self._seed(1)
        entries = ledger.read_entries()

        class _Broken:
            def search_episodic(self, **kw: Any) -> list[dict]:
                raise RuntimeError("index corrupt")

        claimed = self._claimed()
        claimed.matches = list(entries)
        dispatch.attach_similar_lessons(claimed, _Broken())
        self.assertEqual(claimed.similar, [])
        self.assertEqual(len(claimed.matches), 1, "fingerprint matches survive")

    def test_brief_frames_similar_as_leads_not_fixes(self) -> None:
        from backend import dispatch

        index = self._indexed(2)
        claimed = dispatch.attach_similar_lessons(
            self._claimed(title="pipeline config"), index, limit=2
        )
        brief = dispatch.investigation_brief(claimed)
        self.assertIn("Related lessons", brief)
        self.assertIn("fingerprints do NOT match", brief)
        self.assertIn("never as a fix to apply", brief)

    def test_brief_omits_the_section_when_there_is_nothing_similar(self) -> None:
        from backend import dispatch

        claimed = self._claimed()
        self.assertNotIn("Related lessons", dispatch.investigation_brief(claimed))

    def test_similar_is_serialized_for_the_cron(self) -> None:
        from backend import dispatch

        index = self._indexed(1)
        claimed = dispatch.attach_similar_lessons(
            self._claimed(title="pipeline config"), index, limit=1
        )
        payload = claimed.to_dict()
        self.assertIn("similar", payload)
        self.assertEqual(len(payload["similar"]), 1)


class TestLedgerMutationsAreLocked(_Env):
    """Every read-modify-write of the ledger holds one exclusive file lock.

    `hygiene` reads, dedupes/prunes, and calls `_write_all`, which OVERWRITES the file. A
    `POST /ledger` (`upsert`) or a `record_use` landing between the pass's `read_entries` and
    its write was silently erased — the ledger analogue of the incident-index race, and the
    write half of the peek/ack lesson (a rewrite from a stale snapshot drops everything
    appended since). The ledger had no lock at all. Found in review.
    """

    def test_hygiene_does_not_erase_an_append_that_races_its_read(self):
        """Drive the exact interleaving deterministically: a new entry is appended DURING
        hygiene's read, in the window `_write_all` would otherwise clobber.

        A real thread race would be flaky; patching `_read_counted_for_update` (the
        mutation-path read hygiene starts from) to append-then-return reproduces it every
        run. The lock does not prevent the interleaving here (same process, re-entrant
        open) — the assertion is that the appended entry SURVIVES, which it cannot if
        hygiene rewrites from a snapshot taken before it."""
        from unittest import mock

        from backend import ledger

        ledger.upsert(LedgerEntry.create(pattern="original", fix="f"))
        latecomer = LedgerEntry.create(pattern="arrived during hygiene", fix="f2")

        real_read = ledger._read_counted_for_update
        fired = {"done": False}

        def read_then_append():
            read = real_read()
            if not fired["done"]:
                fired["done"] = True
                ledger._append(latecomer)  # the concurrent POST
            return read

        with mock.patch.object(ledger, "_read_counted_for_update", read_then_append):
            ledger.hygiene()

        patterns = {e.pattern for e in ledger.read_entries()}
        self.assertIn(
            "arrived during hygiene",
            patterns,
            "hygiene rewrote from a stale snapshot and erased a concurrent append",
        )
        self.assertIn("original", patterns)

    def test_each_mutator_takes_the_lock(self):
        """Structural: a behavioural cross-process race needs two processes inside one file
        lock and produces a single winner in-process, so what is assertable is that every
        read-modify-write path enters `_LedgerLock`."""
        import inspect

        from backend import ledger

        for fn in (
            ledger.upsert,
            ledger.record_use,
            ledger.record_miss,
            ledger.remove,
            ledger.hygiene,
        ):
            src = inspect.getsource(fn)
            self.assertIn(
                "_LedgerLock()",
                src,
                f"{fn.__name__} rewrites the ledger without holding _LedgerLock",
            )
