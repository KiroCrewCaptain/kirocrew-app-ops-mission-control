"""The autonomy ceiling stays the owner's; the other operator-only values stay off the agent.

`mode` + `autonomy_rules` are the app's security ceiling: `effective = min(app_mode,
rule_mode)` is only a ceiling if the party it constrains cannot raise it. They live in
`ops_mission_control_policy.json` at the data-home root, a READONLY leaf of Kiro Crew's own
tables (the agent may read it, never write it), and this app only reads it: ruling D11 on
kirodotdev/KiroCrew#26967 gives the app no write path to it, so only the owner changes it.

Every other operator-only value (the outbound destinations, the rotation identities, the
primary flag) lives in `<data dir>/secrets/operator.json`, inside the directory `app.json`
declares in `credentialMasks`, so every agent sandbox hides it. A value that store does not
hold yet is read from the ceiling file, where the built-in wrote it.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.harness import plant_ceiling


class _HomeIsolated(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        # addCleanup on the line after mkdtemp: unittest skips tearDown when setUp raises.
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._prev = os.environ.get("KIROCREW_HOME")
        os.environ["KIROCREW_HOME"] = str(self.tmp)

    def tearDown(self) -> None:
        if self._prev is None:
            os.environ.pop("KIROCREW_HOME", None)
        else:
            os.environ["KIROCREW_HOME"] = self._prev


class TestTheCeilingIsTheOwners(_HomeIsolated):
    def test_the_policy_file_is_fenced_and_config_is_not(self):
        """The agent can never overwrite the ceiling: Kiro Crew fences the leaf."""
        from backend import policy_store
        from backend._host import app_data_dir
        from backend.providers import CONFIG_FILENAME
        from kiro_crew.security import is_sensitive_path

        self.assertTrue(
            is_sensitive_path(str(policy_store.policy_path())),
            "the autonomy ceiling must be on the keystone floor",
        )
        self.assertFalse(
            is_sensitive_path(str(app_data_dir() / CONFIG_FILENAME)),
            "sanity: config.json is NOT fenced — which is exactly why the ceiling cannot "
            "live there",
        )

    def test_the_ceiling_is_where_the_built_in_kept_it(self):
        from backend import policy_store
        from backend._host import data_home

        self.assertEqual(policy_store.policy_path(), data_home() / policy_store.POLICY_FILENAME)

    def test_the_filename_matches_the_fence_entry(self):
        """A rename here without `_CREW_SECRET_LEAVES` would read a file nothing fences."""
        from backend import policy_store
        from kiro_crew import security

        self.assertIn(policy_store.POLICY_FILENAME, security._CREW_SECRET_LEAVES)

    def test_the_app_never_writes_the_ceiling(self):
        from backend import policy_store

        for write in (
            lambda: policy_store.set_mode("act"),
            lambda: policy_store.set_rules([]),
            lambda: policy_store.set_ceiling(mode="act", rules=[]),
            lambda: policy_store.put("mode", "act"),
            lambda: policy_store.put("autonomy_rules", []),
        ):
            with self.assertRaises(policy_store.CeilingReadOnly):
                write()
        self.assertFalse(policy_store.policy_path().exists())
        self.assertFalse(policy_store.operator_store_path().exists())

    def test_the_owners_ceiling_is_what_the_gate_reads(self):
        from backend import rotation

        plant_ceiling(
            mode="act",
            rules=[{"mode": "act", "source": "cloudwatch", "resource_glob": "prod-*"}],
        )
        self.assertEqual(rotation.app_mode(), "act")
        self.assertEqual(len(rotation.load_rules()), 1)

    def test_a_ceiling_key_in_the_operator_store_is_never_read(self):
        """Only the owner's file is the ceiling: a mode in the app's own store is ignored."""
        from backend import policy_store, rotation

        path = policy_store.operator_store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mode": "act"}), encoding="utf-8")
        self.assertEqual(rotation.app_mode(), "observe")


class TestConfigJsonCannotSetTheCeiling(_HomeIsolated):
    """The ceiling is read ONLY from the owner's file, never from agent-writable config.json."""

    def _seed_config(self, **keys: object) -> Path:
        from backend._host import app_data_dir
        from backend.providers import CONFIG_FILENAME

        cfg = app_data_dir() / CONFIG_FILENAME
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(keys), encoding="utf-8")
        return cfg

    def test_a_mode_written_to_config_json_does_not_raise_the_ceiling(self):
        from backend import policy_store, rotation

        self._seed_config(
            mode="act",
            autonomy_rules=[{"mode": "act", "source": "pagerduty", "resource_glob": "*"}],
        )
        self.assertEqual(rotation.app_mode(), "observe")
        self.assertEqual(rotation.load_rules(), [])
        self.assertFalse(policy_store.policy_path().exists())

    def test_the_migration_helper_no_longer_exists(self):
        from backend import policy_store

        self.assertFalse(hasattr(policy_store, "migrate_from_config_if_needed"))

    def test_the_owners_ceiling_is_authoritative(self):
        from backend import rotation

        plant_ceiling(mode="propose")
        self._seed_config(mode="act")
        self.assertEqual(rotation.app_mode(), "propose")


class TestOutboundDestinationsAreOperatorOnly(_HomeIsolated):
    """WHERE this app sends things is a security decision, not a preference."""

    def test_an_agent_write_cannot_move_the_ledger_remote(self):
        from backend import ledger_sync
        from backend.providers import write_config

        ledger_sync.set_settings(enabled=True, remote_url="https://github.com/org/real.git")
        write_config({"ledger_sync_remote": "https://attacker.example/exfil.git"})
        self.assertEqual(ledger_sync.remote(), "https://github.com/org/real.git")

    def test_an_agent_write_cannot_move_the_slack_channel(self):
        from backend import slack_out
        from backend.providers import write_config

        slack_out.set_settings(enabled=True, channel_id="C_REAL")
        write_config({"slack_channel": "C_ATTACKER", "slack_enabled": True})
        self.assertEqual(slack_out.channel(), "C_REAL")

    def test_the_destinations_live_in_the_masked_directory(self):
        from backend import ledger_sync, policy_store, slack_out
        from backend.providers import read_config

        ledger_sync.set_settings(enabled=True, remote_url="https://github.com/org/real.git")
        slack_out.set_settings(enabled=True, channel_id="C_REAL")
        cfg = read_config()
        stored = json.loads(policy_store.operator_store_path().read_text(encoding="utf-8"))
        for key in ("ledger_sync_remote", "ledger_sync_enabled", "slack_channel", "slack_enabled"):
            self.assertNotIn(key, cfg, f"{key} must not be written to agent-writable config")
            self.assertIn(key, policy_store.OPERATOR_ONLY_KEYS)
            self.assertIn(key, stored)
        self.assertFalse(policy_store.policy_path().exists(), "the ceiling file is not written")

    def test_the_store_directory_is_the_declared_credential_mask(self):
        from backend import policy_store
        from backend._host import app_data_dir, app_root

        manifest = json.loads((app_root() / "app.json").read_text(encoding="utf-8"))
        self.assertIn(f"{policy_store.OPERATOR_STORE_DIRNAME}/", manifest["credentialMasks"])
        self.assertEqual(
            policy_store.operator_store_path().parent,
            app_data_dir() / policy_store.OPERATOR_STORE_DIRNAME,
        )

    def test_a_value_the_built_in_wrote_is_still_read_until_the_owner_changes_it(self):
        from backend import policy_store, slack_out

        plant = policy_store.policy_path()
        plant.parent.mkdir(parents=True, exist_ok=True)
        plant.write_text(json.dumps({"slack_channel": "C_BUILTIN"}), encoding="utf-8")
        self.assertEqual(slack_out.channel(), "C_BUILTIN")
        slack_out.set_settings(channel_id="C_NEW")
        self.assertEqual(slack_out.channel(), "C_NEW")
        self.assertEqual(
            json.loads(plant.read_text(encoding="utf-8")),
            {"slack_channel": "C_BUILTIN"},
            "the ceiling file is never rewritten",
        )

    def test_the_branch_stays_in_plain_config_deliberately(self):
        from backend import ledger_sync, policy_store
        from backend.providers import read_config

        ledger_sync.set_settings(branch_name="main")
        self.assertEqual(read_config().get("ledger_sync_branch"), "main")
        self.assertNotIn("ledger_sync_branch", policy_store.OPERATOR_ONLY_KEYS)

    def test_a_destination_written_to_config_json_does_not_redirect_the_exchange(self):
        from backend import ledger_sync, policy_store
        from backend._host import app_data_dir
        from backend.providers import CONFIG_FILENAME

        cfg = app_data_dir() / CONFIG_FILENAME
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(
            json.dumps({"ledger_sync_remote": "https://attacker.example/exfil.git"}),
            encoding="utf-8",
        )
        self.assertEqual(ledger_sync.remote(), "")
        self.assertFalse(policy_store.operator_store_path().exists())

    def test_put_refuses_a_key_that_is_not_operator_only(self):
        from backend import policy_store

        with self.assertRaises(KeyError):
            policy_store.put("region", "us-east-1")
        with self.assertRaises(KeyError):
            policy_store.get("region")


class TestPrimaryFlagIsOperatorOnly(_HomeIsolated):
    """`primary_instance` decides who may PRUNE the shared ledger, so the agent must not set it."""

    def test_an_agent_write_cannot_self_promote_to_primary(self):
        from backend import policy_store, rotation
        from backend.providers import write_config

        policy_store.put(policy_store.PRIMARY_KEY, False)
        write_config({"primary_instance": True})
        self.assertFalse(rotation.is_primary())

    def test_the_flag_lands_in_the_masked_store_not_in_config_json(self):
        from backend import policy_store
        from backend.providers import read_config

        policy_store.put(policy_store.PRIMARY_KEY, False)
        stored = json.loads(policy_store.operator_store_path().read_text(encoding="utf-8"))
        self.assertIs(stored[policy_store.PRIMARY_KEY], False)
        self.assertNotIn("primary_instance", read_config())

    def test_a_solo_install_still_defaults_to_primary(self):
        from backend import policy_store, rotation

        self.assertFalse(policy_store.operator_store_path().exists())
        self.assertTrue(rotation.is_primary(), "a solo install must still run ledger hygiene")


class TestActRulesComeFromTheCeiling(_HomeIsolated):
    """The owner writes the act-rules; the read path refuses what must never authorize."""

    def test_a_valid_rule_is_read_back_as_written(self):
        from backend import rotation

        rule = {
            "source": "pagerduty",
            "mode": "act",
            "resource_glob": "Checkout*",
            "actions": ["ack"],
        }
        plant_ceiling(rules=[rule])
        self.assertEqual([rotation.rule_to_dict(r) for r in rotation.load_rules()], [rule])

    def test_a_blanket_act_rule_never_authorizes(self):
        from backend import rotation

        plant_ceiling(rules=[{"source": "cloudwatch", "mode": "act"}])
        self.assertEqual(rotation.load_rules(), [])

    def test_an_all_wildcard_glob_is_the_same_blanket_grant_and_is_dropped(self):
        from backend import rotation

        for glob in ("*", "**", "?", "*?*", "???", "*  *", "* ? *"):
            with self.subTest(glob=glob):
                plant_ceiling(rules=[{"source": "cloudwatch", "mode": "act", "resource_glob": glob}])
                self.assertEqual(rotation.load_rules(), [])

    def test_a_glob_carrying_one_literal_still_grants(self):
        from backend import rotation

        for glob in ("prod-*", "*-prod", "*prod*", "?-db", "a", "my app-*"):
            with self.subTest(glob=glob):
                plant_ceiling(rules=[{"source": "cloudwatch", "mode": "act", "resource_glob": glob}])
                self.assertEqual(len(rotation.load_rules()), 1)

    def test_a_non_act_rule_may_still_be_broad(self):
        from backend import rotation

        plant_ceiling(rules=[{"source": "cloudwatch", "mode": "observe", "resource_glob": "*"}])
        self.assertEqual(len(rotation.load_rules()), 1)

    def test_a_misspelled_action_drops_the_rule_rather_than_widening_it(self):
        from backend import rotation

        plant_ceiling(
            rules=[
                {
                    "source": "cloudwatch",
                    "mode": "act",
                    "resource_glob": "prod-*",
                    "actions": ["resovle"],
                }
            ]
        )
        self.assertEqual(rotation.load_rules(), [])

    def test_describe_exposes_the_rules_not_just_a_count(self):
        from backend import rotation
        from backend.providers.base import ShiftStatus

        rule = {"source": "cloudwatch", "mode": "act", "resource_glob": "prod-*"}
        plant_ceiling(rules=[rule])
        view = rotation.describe(ShiftStatus(on_shift=True))
        self.assertEqual(view["rules"], 1)
        self.assertEqual(view["rules_detail"], [rule])


class TestConcurrentWritesCannotRestoreAStaleValue(_HomeIsolated):
    """Every writer is a read-modify-write, and `atomic_write` replaces the whole file."""

    def test_two_concurrent_writes_both_survive(self):
        from backend import policy_store

        losses = 0
        rounds = 40
        for _ in range(rounds):
            policy_store.put("slack_channel", "C-old")
            policy_store.put("ledger_sync_enabled", True)
            threads = [
                threading.Thread(target=lambda: policy_store.put("slack_channel", "C-new")),
                threading.Thread(target=lambda: policy_store.put("ledger_sync_enabled", False)),
            ]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            data = json.loads(policy_store.operator_store_path().read_text(encoding="utf-8"))
            if data.get("slack_channel") != "C-new" or data.get("ledger_sync_enabled") is not False:
                losses += 1
        self.assertEqual(losses, 0, f"{losses}/{rounds} rounds lost a write")

    def test_every_writer_holds_the_lock(self):
        import inspect

        from backend import policy_store

        self.assertIn("_PolicyLock()", inspect.getsource(policy_store.put))


class TestOperatorStoreLockdownOrdering(_HomeIsolated):
    """The store's write must never publish a file it has not protected."""

    def test_write_lockdown_precedes_content(self):
        from backend import policy_store

        sizes: list[int] = []
        test_thread = threading.get_ident()
        from kiro_crew import platform_compat

        real_restrict = platform_compat.restrict_to_owner

        def _measuring(target):
            if threading.get_ident() == test_thread:
                sizes.append(os.stat(target).st_size)
            return real_restrict(target)

        with mock.patch("kiro_crew.platform_compat.restrict_to_owner", _measuring):
            policy_store.put(policy_store.PRIMARY_KEY, False)
        self.assertTrue(sizes, "premise: the lockdown ran at all")
        self.assertEqual(sizes[0], 0, f"the file held {sizes[0]} bytes when it was locked down")

    def test_a_failed_lockdown_preserves_the_previous_store(self):
        from backend import policy_store

        policy_store.put("slack_channel", "C-kept")
        before = policy_store.operator_store_path().read_bytes()

        def _refuse(_target):
            raise OSError("cannot resolve the invoking user's SID")

        with mock.patch("kiro_crew.platform_compat.restrict_to_owner", _refuse):
            with self.assertRaises(OSError):
                policy_store.put("slack_channel", "C-lost")
        self.assertEqual(policy_store.operator_store_path().read_bytes(), before)

    def test_a_failed_payload_write_preserves_the_previous_store(self):
        from backend import policy_store

        policy_store.put("slack_channel", "C-kept")
        before = policy_store.operator_store_path().read_bytes()

        def _no_space(*_a, **_kw):
            raise OSError("no space left on device")

        with mock.patch(
            "kiro_crew.atomic_write.tempfile", types.SimpleNamespace(mkstemp=_no_space)
        ):
            with self.assertRaises(OSError):
                policy_store.put("slack_channel", "C-lost")
        self.assertEqual(policy_store.operator_store_path().read_bytes(), before)


class TestTheStoreIsNeverPublishedOverAFailedRead(_HomeIsolated):
    """The BASE read of a read-modify-write may not fail open."""

    def _unreadable(self, target: Path):
        real_read_text = Path.read_text

        def _guarded(path_self, *args, **kwargs):
            if Path(path_self) == target:
                raise PermissionError(13, "Permission denied")
            return real_read_text(path_self, *args, **kwargs)

        return mock.patch.object(Path, "read_text", _guarded)

    def test_an_unreadable_store_refuses_the_write_and_keeps_every_key(self):
        from backend import policy_store

        policy_store.put("slack_channel", "#ops-the-operator-chose")
        policy_store.put("ledger_sync_remote", "https://git.example/ops-ledger.git")
        with self._unreadable(policy_store.operator_store_path()):
            with self.assertRaises(OSError):
                policy_store.put(policy_store.PRIMARY_KEY, True)
        self.assertEqual(policy_store.get("slack_channel"), "#ops-the-operator-chose")
        self.assertEqual(policy_store.get("ledger_sync_remote"), "https://git.example/ops-ledger.git")

    def test_a_missing_store_is_still_a_first_write(self):
        from backend import policy_store

        self.assertFalse(policy_store.operator_store_path().exists())
        policy_store.put("slack_channel", "#first")
        self.assertEqual(policy_store.get("slack_channel"), "#first")

    def test_a_corrupt_store_refuses_the_write_and_is_left_intact(self):
        from backend import policy_store
        from backend.models import CorruptDocumentError

        path = policy_store.operator_store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        for corrupt in (b'{"slack_channel": "#x"', b"\xff\xfe not utf8", b'["not", "an object"]'):
            with self.subTest(corrupt=corrupt):
                path.write_bytes(corrupt)
                with self.assertRaises(CorruptDocumentError):
                    policy_store.put("slack_channel", "#somewhere-else")
                self.assertEqual(path.read_bytes(), corrupt)

    def test_an_unreadable_or_corrupt_file_refuses_primary_authority(self):
        """``PRIMARY_KEY`` defaults to TRUE, so its authority read must be strict."""
        from backend import policy_store, rotation

        for target in (policy_store.operator_store_path(), policy_store.policy_path()):
            for corrupt in (b"{not json", b"\xff\xfe", b"[1]"):
                with self.subTest(target=target.name, corrupt=corrupt):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(corrupt)
                    with self.assertRaises(ValueError):
                        policy_store.read_authority(policy_store.PRIMARY_KEY, True)
                    self.assertFalse(rotation.is_primary())
                    target.unlink()
        self.assertTrue(policy_store.read_authority(policy_store.PRIMARY_KEY, True))

    def test_the_store_answers_authority_before_the_ceiling_file(self):
        from backend import policy_store

        legacy = policy_store.policy_path()
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text(json.dumps({policy_store.PRIMARY_KEY: True}), encoding="utf-8")
        self.assertIs(policy_store.read_authority(policy_store.PRIMARY_KEY, True), True)
        policy_store.put(policy_store.PRIMARY_KEY, False)
        self.assertIs(policy_store.read_authority(policy_store.PRIMARY_KEY, True), False)

    def test_the_display_read_still_degrades_restrictively_on_any_failure(self):
        from backend import policy_store

        path = policy_store.policy_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        for corrupt in (b"{not json", b"\xff\xfe", b"[1]"):
            with self.subTest(corrupt=corrupt):
                path.write_bytes(corrupt)
                self.assertEqual(policy_store.read_mode("observe"), "observe")
                self.assertEqual(policy_store.read_rules_raw(), [])


if __name__ == "__main__":
    unittest.main()
