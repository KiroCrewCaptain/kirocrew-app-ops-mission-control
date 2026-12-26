"""CloudWatch's AWS profile, the webhook switch and the ledger branch live in the masked store.

Earlier versions kept them in ``config.json``. They are taken over once, at start; after that
nothing written to ``config.json`` changes them.
"""

import json
import unittest
from unittest import mock

from backend import ledger_sync, policy_store, providers, routes
from tests.harness import make_ctx

OLD = {
    "stale_after_secs": 60,
    "ledger_sync_branch": "trunk",
    "providers": {
        "cloudwatch": {"enabled": True, "profile": "prod"},
        "cloudwatch-evidence": {"region": "us-west-2", "profile": "logs"},
        "webhook": {"enabled": True},
        "pagerduty": {"enabled": True},
    },
}
LEFT = {
    "stale_after_secs": 60,
    "providers": {
        "cloudwatch": {"enabled": True},
        "cloudwatch-evidence": {"region": "us-west-2"},
        "webhook": {},
        "pagerduty": {"enabled": True},
    },
}


def _config(payload) -> None:
    path = providers._config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _values():
    return (
        providers.config_value("cloudwatch", "profile"),
        providers.config_value("cloudwatch-evidence", "profile"),
        providers.provider_enabled("webhook"),
        ledger_sync.branch(),
    )


OLD_VALUES = ("prod", "logs", True, "trunk")
UNSET = ("", "", False, "main")


class TestTheMoveOutOfConfigJson(unittest.TestCase):
    def test_a_start_carries_over_what_was_set(self):
        _config(OLD)
        with self.assertLogs(providers.logger, "INFO") as logs:
            routes.register_routes(make_ctx())
        self.assertEqual(sum("carried over" in line for line in logs.output), 1)
        self.assertEqual(_values(), OLD_VALUES)
        self.assertEqual(providers.read_config(), LEFT)
        # The page is told what it was told before.
        self.assertEqual(providers.provider_config("cloudwatch"), OLD["providers"]["cloudwatch"])
        self.assertEqual(providers.provider_config("webhook"), {"enabled": True})

    def test_with_nothing_set_a_later_value_is_removed_and_not_adopted(self):
        providers.settle_operator_fields()
        self.assertEqual(_values(), UNSET)
        _config(OLD)
        self.assertEqual(_values(), UNSET)
        providers.settle_operator_fields()
        self.assertEqual(_values(), UNSET)
        self.assertEqual(providers.read_config(), LEFT)

    def test_replacing_config_json_changes_none_of_them(self):
        _config(OLD)
        providers.settle_operator_fields()
        for replacement in (
            {},
            {
                "ledger_sync_branch": "other",
                "providers": {
                    "cloudwatch": {"profile": "admin"},
                    "cloudwatch-evidence": {"profile": "admin"},
                    "webhook": {"enabled": False},
                },
            },
        ):
            _config(replacement)
            self.assertEqual(_values(), OLD_VALUES)
            providers.settle_operator_fields()
            self.assertEqual(_values(), OLD_VALUES)

    def test_a_failed_write_changes_nothing_and_a_later_start_finishes_it(self):
        _config(OLD)
        with mock.patch.object(policy_store, "_write", side_effect=OSError("disk full")):
            providers.settle_operator_fields()
        self.assertEqual(_values(), UNSET)
        self.assertEqual(providers.read_config(), OLD)
        self.assertFalse(policy_store.operator_store_path().exists())
        providers.settle_operator_fields()
        self.assertEqual(_values(), OLD_VALUES)

    def test_a_value_the_owner_saved_first_is_kept(self):
        _config(OLD)
        policy_store.put(policy_store.CLOUDWATCH_PROFILE_KEY, "newer")
        providers.settle_operator_fields()
        self.assertEqual(_values(), ("newer", *OLD_VALUES[1:]))

    def test_an_unreadable_store_reads_as_unset_and_a_start_goes_on(self):
        _config(OLD)
        providers.settle_operator_fields()
        policy_store.operator_store_path().write_text("{", encoding="utf-8")
        self.assertEqual(_values(), UNSET)
        self.assertTrue(routes.register_routes(make_ctx()))
        self.assertEqual(_values(), UNSET)

    def test_an_unreadable_config_leaves_the_store_unmarked(self):
        _config([])
        providers.settle_operator_fields()
        self.assertFalse(policy_store.operator_store_path().exists())

    def test_a_save_writes_each_field_to_its_own_file(self):
        saved = providers.merge_provider_config("cloudwatch", {"region": "r", "profile": "p"})
        self.assertEqual(saved, {"region": "r", "profile": "p"})
        self.assertEqual(providers.read_config(), {"providers": {"cloudwatch": {"region": "r"}}})
        self.assertEqual(policy_store.get(policy_store.CLOUDWATCH_PROFILE_KEY), "p")
