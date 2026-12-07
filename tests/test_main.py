import json
import subprocess
import tempfile
import unittest
from datetime import date, datetime
from itertools import combinations
from pathlib import Path
from unittest.mock import Mock, patch

import main


class CopyCredentialsTest(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.path = Path(temporary_directory.name) / "tos-credentials.json"
        path_patch = patch.object(main, "_TOS_CREDENTIALS_PATH", self.path)
        path_patch.start()
        self.addCleanup(path_patch.stop)

    def test_copies_export_command_and_reads_latest_credentials(self):
        with patch("main.subprocess.run") as copy:
            for token in ["zzz", "updated"]:
                self.path.write_text(json.dumps({"AK": "xxx", "SK": "yyy", "TOKEN": token}), encoding="utf-8")
                main._copy_tos_credentials()
                copy.assert_called_with(
                    ["pbcopy"],
                    input=f'export AK="xxx" && export SK="yyy" && export TOKEN="{token}"',
                    text=True,
                    check=True,
                )

    def test_export_command_preserves_shell_special_characters(self):
        credentials = {"AK": 'a"b\\c', "SK": "$(printf expanded)`printf expanded`$HOME", "TOKEN": "x'y\nz+/="}
        self.path.write_text(json.dumps(credentials), encoding="utf-8")
        with patch("main.subprocess.run") as copy:
            main._copy_tos_credentials()
            command = copy.call_args.kwargs["input"]
        for shell in ["/bin/sh", "/bin/zsh"]:
            with self.subTest(shell=shell):
                result = subprocess.run(
                    [shell, "-c", command + ''' && printf '%s\\0' "$AK" "$SK" "$TOKEN"'''],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(result.stdout.split("\0"), [*credentials.values(), ""])

    def test_copies_errors_for_missing_file_or_invalid_credentials(self):
        invalid_contents = [
            "{", "[]", "{}",
            json.dumps({"AK": "xxx", "SK": "yyy"}),
            json.dumps({"AK": "xxx", "SK": "yyy", "TOKEN": ""}),
            json.dumps({"AK": "xxx", "SK": "yyy", "TOKEN": 123}),
        ]
        with patch("main.subprocess.run") as copy:
            main._copy_tos_credentials()
            self.assertIn("FileNotFoundError", copy.call_args.kwargs["input"])
            for content in invalid_contents:
                with self.subTest(content=content):
                    self.path.write_text(content, encoding="utf-8")
                    main._copy_tos_credentials()
                    self.assertTrue(copy.call_args.kwargs["input"].startswith("复制凭证失败："))
                    self.assertIn("Error:", copy.call_args.kwargs["input"])

    def test_retries_copying_clipboard_error(self):
        self.path.write_text(json.dumps({"AK": "xxx", "SK": "yyy", "TOKEN": "zzz"}), encoding="utf-8")
        with patch("main.subprocess.run", side_effect=[OSError("clipboard unavailable"), None]) as copy:
            main._copy_tos_credentials()
            self.assertEqual(copy.call_count, 2)
            copy.assert_called_with(
                ["pbcopy"],
                input="复制凭证失败：OSError: clipboard unavailable",
                text=True,
                check=True,
            )


class StatusTitleTest(unittest.TestCase):
    def test_tps_menu_distinguishes_idle_disconnected_and_duplicate_thread_titles(self):
        self.assertEqual(main._tps_menu_rows({"connected": False}), [("tps_empty", "未连接桌面 Codex")])
        self.assertEqual(main._tps_menu_rows({"connected": True, "threads": []}), [("tps_empty", "暂无活跃对话")])
        rows = main._tps_menu_rows({"connected": True, "threads": [
            {"id": "thread-111111", "title": "Same title", "tps": 10},
            {"id": "thread-222222", "title": "Same title", "tps": 0},
        ]})
        self.assertNotEqual(rows[0][0], rows[1][0])
        self.assertEqual(rows[1][1], "Same title [222222] · 0.0 TPS")

    def test_all_visibility_combinations_follow_custom_order(self):
        now = datetime(2026, 7, 26, 14, 30)
        storage = Mock()
        storage.get_activity_seconds_for_date.return_value = list(range(150))
        storage.get_daily_token_totals.return_value = (250, 60)
        expected_parts = ("1.5h", "250", "82%", "2d20h(40%)", "-- TPS", "190", "60")
        for count in range(len(main.STATUS_BAR_FIELDS) + 1):
            for indices in combinations(range(len(main.STATUS_BAR_FIELDS)), count):
                fields = [main.STATUS_BAR_FIELDS[index] for index in reversed(indices)]
                with self.subTest(fields=fields):
                    self.assertEqual(
                        main._build_status_title(now, storage, str, lambda _: "82% · 2d20h(40%)", fields),
                        " · ".join(expected_parts[index] for index in reversed(indices)),
                    )

    def test_visibility_and_order_changes_reuse_last_snapshot_without_querying_data(self):
        storage = Mock()
        storage.get_activity_seconds_for_date.return_value = list(range(100))
        storage.get_daily_token_totals.return_value = (250, 60)
        quota = Mock(return_value="82% · 2d20h(40%)")
        parts = main._build_status_parts(datetime(2026, 7, 26, 14, 30), storage, str, quota)

        self.assertEqual(main._format_status_title(parts, ("quota_reset",)), "2d20h(40%)")
        self.assertEqual(main._format_status_title(parts, ()), "")
        self.assertEqual(
            main._format_status_title(parts, main.STATUS_BAR_FIELDS),
            "1.0h · 250 · 82% · 2d20h(40%) · -- TPS · 190 · 60",
        )
        self.assertEqual(main._format_status_title(parts, ("antigravity_tokens", "tokens")), "60 · 250")
        self.assertEqual(storage.get_activity_seconds_for_date.call_count, 1)
        self.assertEqual(storage.get_daily_token_totals.call_count, 1)
        quota.assert_called_once()

    def test_quota_failure_placeholders_follow_visibility_settings(self):
        storage = Mock()
        storage.get_activity_seconds_for_date.return_value = []
        storage.get_daily_token_totals.return_value = (0, 0)
        quota = Mock(side_effect=RuntimeError("quota unavailable"))
        for fields, expected in [
            (("quota_remaining",), "--%"),
            (("quota_reset",), "--"),
            (("quota_remaining", "quota_reset"), "--% · --"),
        ]:
            with self.subTest(fields=fields):
                self.assertEqual(
                    main._build_status_title(datetime(2026, 7, 26), storage, str, quota, fields),
                    expected,
                )

    def test_quota_reset_percentage_only_uses_the_time_percentage(self):
        parts = {"quota_remaining": "82%", "quota_reset": "2d20h(40%)"}
        fields = ("quota_remaining", "quota_reset")
        self.assertEqual(main._format_status_title(parts, fields, quota_reset_percent_only=True), "82% · 40%")
        self.assertEqual(main._format_status_title(parts, fields), "82% · 2d20h(40%)")
        self.assertEqual(main._format_status_title(parts, ("quota_remaining",), True), "82%")
        parts["quota_reset"] = "--"
        self.assertEqual(main._format_status_title(parts, fields, quota_reset_percent_only=True), "82% · --%")

    def test_status_title_switches_at_five_and_quota_receives_real_time(self):
        for now, expected_day in [
            (datetime(2026, 1, 1, 4, 59, 59), date(2025, 12, 31)),
            (datetime(2026, 1, 1, 5), date(2026, 1, 1)),
        ]:
            with self.subTest(now=now):
                storage = Mock()
                storage.get_activity_seconds_for_date.return_value = list(range(100))
                storage.get_daily_token_totals.return_value = (250, 60)
                quota = Mock(return_value="82% · 7d12h")

                self.assertEqual(
                    main._build_status_title(now, storage, str, quota),
                    "1.0h · 250 · 82% · 7d12h · -- TPS · 190 · 60",
                )
                storage.get_activity_seconds_for_date.assert_called_once_with(expected_day)
                storage.get_daily_token_totals.assert_called_once_with(expected_day)
                quota.assert_called_once_with(now)

    def test_status_title_shows_today_work_hours_and_tokens(self):
        now = datetime(2026, 7, 26, 14, 30)

        class Storage:
            @staticmethod
            def get_activity_seconds_for_date(_value):
                return list(range(325))

            @staticmethod
            def get_daily_token_totals(_value):
                return 1200, 400

        title = main._build_status_title(
            now,
            Storage,
            lambda value: f"{value / 1000:.1f}K",
            lambda _now: "82% · 7d12h",
        )

        self.assertEqual(title, "3.2h · 1.2K · 82% · 7d12h · -- TPS · 0.8K · 0.4K")

    def test_status_title_keeps_available_metric_when_the_other_fails(self):
        now = datetime(2026, 7, 26, 14, 30)

        class ActivityUnavailableStorage:
            @staticmethod
            def get_activity_seconds_for_date(_value):
                raise RuntimeError("activity unavailable")

            @staticmethod
            def get_daily_token_totals(_value):
                return 250, 60

        class TokenUnavailableStorage:
            @staticmethod
            def get_activity_seconds_for_date(_value):
                return list(range(150))

            @staticmethod
            def get_daily_token_totals(_value):
                raise RuntimeError("token usage unavailable")

        self.assertEqual(
            main._build_status_title(now, ActivityUnavailableStorage, str, lambda _now: "82% · 7d12h"),
            "--h · 250 · 82% · 7d12h · -- TPS · 190 · 60",
        )
        self.assertEqual(
            main._build_status_title(now, TokenUnavailableStorage, str, lambda _now: "82% · 7d12h"),
            "1.5h · -- · 82% · 7d12h · -- TPS · -- · --",
        )

    def test_status_title_keeps_local_metrics_when_quota_fails(self):
        now = datetime(2026, 7, 26, 14, 30)

        class Storage:
            @staticmethod
            def get_activity_seconds_for_date(_value):
                return list(range(150))

            @staticmethod
            def get_daily_token_totals(_value):
                return 250, 60

        def quota_unavailable(_now):
            raise RuntimeError("quota unavailable")

        self.assertEqual(
            main._build_status_title(now, Storage, str, quota_unavailable),
            "1.5h · 250 · --% · -- · -- TPS · 190 · 60",
        )


if __name__ == "__main__":
    unittest.main()
