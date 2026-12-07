import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage


class StatusBarSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patches = patch.multiple(storage, _LOG_DIR=str(self.root), _DB_CONN=None)
        patches.start()
        self.addCleanup(patches.stop)

    def test_defaults_to_all_fields_and_persists_selection_across_connections(self):
        self.assertEqual(storage.get_status_bar_fields(), storage.STATUS_BAR_FIELDS)
        self.assertEqual(storage.set_status_bar_fields(["quota_reset", "work_hours"]), ("work_hours", "quota_reset"))
        self.assertEqual(storage.get_status_bar_fields(), ("work_hours", "quota_reset"))
        self.assertTrue((self.root / storage._LOCAL_SETTINGS_DB_FILENAME).is_file())

    def test_existing_selection_uses_default_positions_for_token_fields(self):
        storage._store_local_settings({"status_bar_show_work_hours": 0, "status_bar_show_quota_reset": 0})
        self.assertEqual(storage.get_status_bar_settings(), (
            storage.STATUS_BAR_FIELDS, ("tokens", "quota_remaining", "tps", "codex_tokens", "antigravity_tokens"),
        ))

    def test_existing_custom_order_inserts_codex_before_antigravity(self):
        storage._store_local_settings({
            "status_bar_field_order": "tps,antigravity_tokens,tokens,work_hours,quota_reset,quota_remaining",
            "status_bar_show_tokens": 0,
        })
        order = ("tps", "codex_tokens", "antigravity_tokens", "tokens", "work_hours", "quota_reset", "quota_remaining")
        self.assertEqual(storage.get_status_bar_settings(), (order, tuple(field for field in order if field != "tokens")))

    def test_custom_order_persists_when_fields_are_hidden_and_restored(self):
        order = storage.STATUS_BAR_FIELDS[::-1]
        self.assertEqual(storage.set_status_bar_order(order), order)
        self.assertEqual(storage.set_status_bar_fields(["tokens", "quota_reset"]), ("quota_reset", "tokens"))
        self.assertEqual(storage.get_status_bar_settings(), (order, ("quota_reset", "tokens")))
        self.assertEqual(storage.set_status_bar_fields(storage.STATUS_BAR_FIELDS), order)
        self.assertEqual(storage.get_status_bar_settings(), (order, order))
        with self.assertRaises(ValueError):
            storage.set_status_bar_order(order[1:])
        self.assertEqual(storage.get_status_bar_settings(), (order, order))

    def test_empty_selection_is_preserved_and_all_fields_can_be_restored(self):
        self.assertEqual(storage.set_status_bar_fields([]), ())
        self.assertEqual(storage.get_status_bar_fields(), ())
        storage.set_status_bar_fields(storage.STATUS_BAR_FIELDS)
        self.assertEqual(storage.get_status_bar_fields(), storage.STATUS_BAR_FIELDS)

    def test_unknown_fields_are_rejected_without_changing_saved_selection(self):
        storage.set_status_bar_fields(["tokens"])
        with self.assertRaises(ValueError):
            storage.set_status_bar_fields(["work_hours", "unknown"])
        self.assertEqual(storage.get_status_bar_fields(), ("tokens",))

    def test_icloud_sync_defaults_to_disabled_and_persists_changes(self):
        self.assertFalse(storage.get_icloud_sync_enabled())
        self.assertTrue(storage.set_icloud_sync_enabled(True))
        self.assertTrue(storage.get_icloud_sync_enabled())
        self.assertFalse(storage.set_icloud_sync_enabled(False))
        self.assertFalse(storage.get_icloud_sync_enabled())

    def test_quota_reset_percentage_only_defaults_to_off_and_persists_changes(self):
        self.assertFalse(storage.get_quota_reset_percent_only())
        self.assertTrue(storage.set_quota_reset_percent_only(True))
        self.assertTrue(storage.get_quota_reset_percent_only())
        self.assertFalse(storage.set_quota_reset_percent_only(False))
        self.assertFalse(storage.get_quota_reset_percent_only())

    def test_settings_use_only_local_database_and_preserve_other_preferences(self):
        with (
            patch.object(storage, "get_connection", side_effect=AssertionError("unexpected activity database access")),
            patch.object(storage, "sync_to_icloud", side_effect=AssertionError("unexpected iCloud sync")),
        ):
            storage.set_token_display_range(20, 80)
            storage.set_status_bar_fields(["tokens"])
            storage.set_status_bar_order(storage.STATUS_BAR_FIELDS[::-1])
            storage.set_icloud_sync_enabled(True)
            self.assertEqual(storage.get_status_bar_fields(), ("tokens",))
            self.assertEqual(storage.get_token_display_range(), (20, 80))
            self.assertTrue(storage.get_icloud_sync_enabled())
        self.assertIsNone(storage._DB_CONN)


if __name__ == "__main__":
    unittest.main()
