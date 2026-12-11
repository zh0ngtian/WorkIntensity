import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import remote_token_usage
import storage
import token_usage


def _token_count_line(timestamp, total_tokens, last_usage=None, total_usage=None, model=None):
    info = {
        "total_token_usage": total_usage or {
            "total_tokens": total_tokens,
        }
    }
    if "total_tokens" not in info["total_token_usage"]:
        info["total_token_usage"]["total_tokens"] = total_tokens
    if last_usage is not None:
        info["last_token_usage"] = last_usage
    if model is not None:
        info["model"] = model

    return json.dumps(
        {
            "type": "event_msg",
            "timestamp": timestamp,
            "payload": {
                "type": "token_count",
                "info": info,
            },
        }
    )


def _session_meta_line(cwd):
    return json.dumps(
        {
            "type": "session_meta",
            "payload": {
                "cwd": cwd,
            },
        }
    )


def _detailed_token_count_line(timestamp, total_tokens, input_tokens, last_input_tokens):
    return _token_count_line(
        timestamp,
        total_tokens,
        last_usage={
            "input_tokens": last_input_tokens,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "reasoning_output_tokens": 0,
            "total_tokens": last_input_tokens,
        },
        total_usage={
            "input_tokens": input_tokens,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "reasoning_output_tokens": 0,
            "total_tokens": total_tokens,
        },
        model="gpt-5",
    )


def _bucket(timestamp):
    local_time = datetime.fromisoformat(timestamp[:-1] + "+00:00").astimezone() - timedelta(hours=5)
    return local_time.strftime("%Y-%m-%d"), local_time.hour


def _compress_jsonl(path):
    compressed = path.with_suffix(".jsonl.zst")
    subprocess.run([shutil.which("zstd"), "-q", "-f", str(path), "-o", str(compressed)], check=True)
    return compressed


def _antigravity_step(timestamp, **fields):
    return json.dumps({
        "type": "PLANNER_RESPONSE",
        "created_at": timestamp,
        "step_index": 1,
        "input_tokens": 10,
        "cache_read_tokens": 20,
        "output_tokens": 3,
        **fields,
    }) + "\n"


class TokenUsageAggregationTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("zstd"), "zstd is required")
    def test_compressed_history_keeps_projects_and_dedupes_plain_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            archived = root / "archived_sessions"
            sessions.mkdir()
            archived.mkdir()
            original = archived / "original.jsonl"
            original.write_text(
                _session_meta_line("/tmp/historical-project") + "\n"
                + _detailed_token_count_line("2026-05-16T00:00:00Z", 100, 100, 100) + "\n"
                + _detailed_token_count_line("2026-05-16T01:00:00Z", 250, 250, 150) + "\n",
                encoding="utf-8",
            )
            compressed = _compress_jsonl(original)
            replay = sessions / "replay.jsonl"
            replay.write_bytes(original.read_bytes())
            original.unlink()
            other = sessions / "other.jsonl"
            other.write_text(
                _session_meta_line("/tmp/other-project") + "\n"
                + _detailed_token_count_line("2026-05-16T02:00:00Z", 70, 70, 70) + "\n",
                encoding="utf-8",
            )
            _compress_jsonl(other)
            other.unlink()
            (sessions / "ignored.jsonl.tmp").write_bytes(replay.read_bytes())

            result = token_usage.aggregate_hourly_token_usage([sessions, archived])

            self.assertEqual(result["project_daily_totals"], {
                ("2026-05-16", "historical-project"): 250,
                ("2026-05-16", "other-project"): 70,
            })
            self.assertEqual(sum(result["hourly_totals"].values()), 320)
            self.assertEqual(len(result["file_states"]), 3)
            self.assertEqual(result["file_states"][str(compressed)]["processed_size"], compressed.stat().st_size)

    def test_utc_events_use_local_five_am_boundary_and_keep_real_timestamps(self):
        local_times = [
            datetime(2026, 5, 31, 5),
            datetime(2026, 6, 1, 0),
            datetime(2026, 6, 1, 4, 59, 59),
            datetime(2026, 6, 1, 5),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            lines = [_session_meta_line("/tmp/boundary-project")]
            for index, local_time in enumerate(local_times, start=1):
                utc_time = local_time.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                lines.append(_detailed_token_count_line(utc_time, index * 100, index * 100, 100))
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            result = token_usage.aggregate_hourly_token_usage([Path(tmp)])

        self.assertEqual(result["hourly_totals"], {
            ("2026-05-31", 0): 100, ("2026-05-31", 19): 100,
            ("2026-05-31", 23): 100, ("2026-06-01", 0): 100,
        })
        self.assertEqual(result["project_daily_totals"], {
            ("2026-05-31", "boundary-project"): 300,
            ("2026-06-01", "boundary-project"): 100,
        })
        self.assertEqual(
            sorted(event[0] for event in result["deduped_events"].values()),
            [int(local_time.timestamp() * 1_000_000) for local_time in local_times],
        )

    def test_aggregate_hourly_usage_from_codex_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "sessions" / "session.jsonl"
            path.parent.mkdir()
            path.write_text(
                "\n".join(
                    [
                        "{not-json",
                        _session_meta_line("/tmp/alpha-project"),
                        json.dumps({"type": "event_msg", "timestamp": "2026-05-16T00:00:00Z", "payload": {"type": "user_message"}}),
                        json.dumps({"type": "event_msg", "timestamp": "2026-05-16T00:00:00Z", "payload": {"type": "token_count", "info": None}}),
                        _token_count_line("2026-05-16T00:15:00Z", 100),
                        _token_count_line("2026-05-16T00:20:00Z", 100),
                        _token_count_line("2026-05-16T01:20:00Z", 250),
                        _token_count_line("2026-05-16T23:30:00Z", 300),
                        _token_count_line("2026-05-17T00:30:00Z", 20),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = token_usage.aggregate_hourly_token_usage([root])
            hourly_totals = result["hourly_totals"]
            project_daily_totals = result["project_daily_totals"]

            self.assertEqual(hourly_totals[_bucket("2026-05-16T00:15:00Z")], 100)
            self.assertEqual(hourly_totals[_bucket("2026-05-16T01:20:00Z")], 150)
            self.assertEqual(hourly_totals[_bucket("2026-05-16T23:30:00Z")], 50)
            self.assertEqual(hourly_totals[_bucket("2026-05-17T00:30:00Z")], 20)
            self.assertEqual(sum(hourly_totals.values()), 320)
            self.assertEqual(project_daily_totals[(_bucket("2026-05-16T00:15:00Z")[0], "alpha-project")], 250)
            self.assertEqual(project_daily_totals[(_bucket("2026-05-17T00:30:00Z")[0], "alpha-project")], 70)

    def test_aggregate_hourly_usage_skips_invalid_utf8_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "sessions" / "session.jsonl"
            path.parent.mkdir()
            path.write_bytes(
                b"\xa3\n"
                + (_token_count_line("2026-05-16T00:15:00Z", 100) + "\n").encode("utf-8")
            )

            result = token_usage.aggregate_hourly_token_usage([root])
            hourly_totals = result["hourly_totals"]

            self.assertEqual(hourly_totals[_bucket("2026-05-16T00:15:00Z")], 100)
            self.assertEqual(sum(hourly_totals.values()), 100)

    def test_restored_and_forked_files_only_count_new_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, lines in {
                "original": [
                    _detailed_token_count_line("2026-05-15T00:00:00Z", 100000000, 100000000, 100000000),
                ],
                "restored": [
                    _detailed_token_count_line("2026-05-16T00:00:00Z", 100000100, 100000100, 100),
                    _detailed_token_count_line("2026-05-16T01:00:00Z", 100000250, 100000250, 150),
                    _detailed_token_count_line("2026-05-16T01:01:00Z", 100000250, 100000250, 150),
                ],
                "fork": [
                    _detailed_token_count_line("2026-05-16T02:00:00Z", 100000120, 100000120, 20),
                    _detailed_token_count_line("2026-05-16T03:00:00Z", 100000155, 100000155, 35),
                ],
            }.items():
                (root / f"{name}.jsonl").write_text(
                    _session_meta_line(f"/tmp/{name}") + "\n" + "\n".join(lines) + "\n",
                    encoding="utf-8",
                )

            result = token_usage.aggregate_hourly_token_usage([root])

        self.assertEqual(result["project_daily_totals"], {
            (_bucket("2026-05-15T00:00:00Z")[0], "original"): 100000000,
            (_bucket("2026-05-16T00:00:00Z")[0], "restored"): 250,
            (_bucket("2026-05-16T02:00:00Z")[0], "fork"): 55,
        })
        self.assertEqual(sum(result["hourly_totals"].values()), 100000305)

    def test_restored_zero_usage_snapshot_only_sets_the_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "restored.jsonl"
            path.write_text(
                _detailed_token_count_line("2026-05-16T00:00:00Z", 100000000, 100000000, 0) + "\n"
                + _detailed_token_count_line("2026-05-16T01:00:00Z", 100000100, 100000100, 100) + "\n",
                encoding="utf-8",
            )

            result = token_usage.scan_token_file(path)

        self.assertEqual([event[3] for event in result["events"]], [100])
        self.assertEqual(result["previous_total"], 100000100)

    def test_counter_reset_only_counts_last_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text(
                _detailed_token_count_line("2026-05-16T00:00:00Z", 10000, 10000, 10000) + "\n"
                + _detailed_token_count_line("2026-05-16T01:00:00Z", 5000, 5000, 20) + "\n"
                + _detailed_token_count_line("2026-05-16T02:00:00Z", 5030, 5030, 30) + "\n",
                encoding="utf-8",
            )

            result = token_usage.scan_token_file(path)

        self.assertEqual([event[3] for event in result["events"]], [10000, 20, 30])

    def test_fork_with_partial_replay_excludes_later_inherited_jump(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "original.jsonl").write_text(
                _session_meta_line("/tmp/original") + "\n"
                + _detailed_token_count_line("2026-05-15T00:00:00Z", 100, 100, 100) + "\n"
                + _detailed_token_count_line("2026-05-15T01:00:00Z", 500, 500, 400) + "\n",
                encoding="utf-8",
            )
            (root / "fork.jsonl").write_text(
                _session_meta_line("/tmp/fork") + "\n"
                + _detailed_token_count_line("2026-05-16T00:00:00Z", 100, 100, 100) + "\n"
                + _detailed_token_count_line("2026-05-16T01:00:00Z", 520, 520, 20) + "\n"
                + _detailed_token_count_line("2026-05-16T02:00:00Z", 550, 550, 30) + "\n",
                encoding="utf-8",
            )

            result = token_usage.aggregate_hourly_token_usage([root])

        self.assertEqual(result["project_daily_totals"], {
            (_bucket("2026-05-15T00:00:00Z")[0], "original"): 500,
            (_bucket("2026-05-16T00:00:00Z")[0], "fork"): 50,
        })

    def test_real_usage_is_preserved_when_cumulative_increment_is_smaller(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text(
                _detailed_token_count_line("2026-05-16T00:00:00Z", 100, 100, 100) + "\n"
                + _detailed_token_count_line("2026-05-16T01:00:00Z", 105, 105, 20) + "\n"
                + _detailed_token_count_line("2026-05-16T02:00:00Z", 130, 130, 25) + "\n"
                + _detailed_token_count_line("2026-05-16T02:01:00Z", 130, 130, 25) + "\n",
                encoding="utf-8",
            )

            result = token_usage.scan_token_file(path)

        self.assertEqual([event[3] for event in result["events"]], [100, 20, 25])

    def test_context_estimates_do_not_count_as_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "restored.jsonl"
            estimate = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 30000}
            path.write_text(
                _token_count_line("2026-05-16T00:00:00Z", 100000000, last_usage=estimate) + "\n"
                + _detailed_token_count_line("2026-05-16T01:00:00Z", 100000100, 100000100, 100) + "\n"
                + _token_count_line("2026-05-16T02:00:00Z", 200000100, last_usage=estimate) + "\n"
                + _detailed_token_count_line("2026-05-16T03:00:00Z", 200000150, 200000150, 50) + "\n",
                encoding="utf-8",
            )

            result = token_usage.scan_token_file(path)

        self.assertEqual([event[3] for event in result["events"]], [100, 50])
        self.assertEqual(result["previous_total"], 200000150)

    def test_codex_fork_replayed_token_counts_are_deduped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            sessions.mkdir()

            original = sessions / "a-original.jsonl"
            original.write_text(
                "\n".join(
                    [
                        _session_meta_line("/tmp/original-project"),
                        _detailed_token_count_line("2026-05-16T00:00:00Z", 100, 100, 100),
                        _detailed_token_count_line("2026-05-16T01:00:00Z", 250, 250, 150),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            fork = sessions / "z-fork.jsonl"
            fork.write_text(
                "\n".join(
                    [
                        _session_meta_line("/tmp/fork-project"),
                        _detailed_token_count_line("2026-05-17T02:00:00Z", 100, 100, 100),
                        _detailed_token_count_line("2026-05-17T02:10:00Z", 250, 250, 150),
                        _detailed_token_count_line("2026-05-17T03:00:00Z", 400, 400, 150),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            result = token_usage.aggregate_hourly_token_usage([root])
            hourly_totals = result["hourly_totals"]
            project_daily_totals = result["project_daily_totals"]

            self.assertEqual(hourly_totals[_bucket("2026-05-16T00:00:00Z")], 100)
            self.assertEqual(hourly_totals[_bucket("2026-05-16T01:00:00Z")], 150)
            self.assertEqual(hourly_totals[_bucket("2026-05-17T03:00:00Z")], 150)
            self.assertNotIn(_bucket("2026-05-17T02:00:00Z"), hourly_totals)
            self.assertEqual(sum(hourly_totals.values()), 400)
            self.assertEqual(project_daily_totals[(_bucket("2026-05-16T00:00:00Z")[0], "original-project")], 250)
            self.assertEqual(project_daily_totals[(_bucket("2026-05-17T03:00:00Z")[0], "fork-project")], 150)

    def test_codex_fork_dedupe_keeps_earliest_timestamp_when_replay_sorts_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            sessions.mkdir()

            replay = sessions / "a-replay.jsonl"
            replay.write_text(
                _detailed_token_count_line("2026-05-17T02:00:00Z", 100, 100, 100) + "\n",
                encoding="utf-8",
            )

            original = sessions / "z-original.jsonl"
            original.write_text(
                _detailed_token_count_line("2026-05-16T00:00:00Z", 100, 100, 100) + "\n",
                encoding="utf-8",
            )

            result = token_usage.aggregate_hourly_token_usage([root])
            hourly_totals = result["hourly_totals"]

            self.assertEqual(hourly_totals[_bucket("2026-05-16T00:00:00Z")], 100)
            self.assertNotIn(_bucket("2026-05-17T02:00:00Z"), hourly_totals)
            self.assertEqual(sum(hourly_totals.values()), 100)


class RemoteTokenSummaryTest(unittest.TestCase):
    def test_bundle_uses_mac_day_boundary_and_keeps_only_new_usage_from_mirrored_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / ".codex" / "sessions"
            sessions.mkdir(parents=True)
            mirror = root / "mirror"
            mirror.mkdir()
            shared = (
                _session_meta_line("/tmp/shared-project") + "\n"
                + _detailed_token_count_line("2026-05-16T20:58:00Z", 100, 100, 100) + "\n"
            )
            (mirror / "session.jsonl").write_text(shared, encoding="utf-8")
            (sessions / "session.jsonl").write_text(
                shared
                + _detailed_token_count_line("2026-05-16T20:59:59Z", 170, 170, 70) + "\n"
                + _detailed_token_count_line("2026-05-16T21:00:00Z", 250, 250, 80) + "\n",
                encoding="utf-8",
            )
            transcript_dir = root / ".gemini" / "antigravity" / "brain" / "id" / ".system_generated" / "logs"
            transcript_dir.mkdir(parents=True)
            (transcript_dir / "transcript.jsonl").write_text(
                _antigravity_step("2026-05-16T21:00:00"), encoding="utf-8",
            )

            run = subprocess.run

            def run_bundle(command, **kwargs):
                self.assertIn("devbox_sg", command)
                return run([sys.executable, "-c", """
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

os.environ["TZ"] = "UTC"
time.tzset()
with patch.object(Path, "home", return_value=Path(sys.argv[1])):
    exec(sys.argv[2])
""", str(root), shlex.split(command[-1])[0]], **kwargs)

            with (
                patch.object(remote_token_usage, "_LOCAL_MIRROR", mirror),
                patch.object(subprocess, "run", side_effect=run_bundle),
                patch.dict(os.environ, {"TZ": "Asia/Shanghai"}),
            ):
                summary = remote_token_usage._fetch_summary(remote_token_usage._timezone_data())

        self.assertCountEqual(summary["hourly"], [["2026-05-16", 23, 70], ["2026-05-17", 0, 113]])
        self.assertCountEqual(summary["projects"], [
            ["2026-05-16", "shared-project", 70],
            ["2026-05-17", "shared-project", 80],
            ["2026-05-17", "Antigravity", 33],
        ])
        self.assertEqual(summary["antigravity"], [["2026-05-17", 33]])


class StorageTokenUsageCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        remote = patch.object(remote_token_usage, "_fetch_summary", return_value={"hourly": [], "projects": [], "antigravity": []})
        self.fetch_remote = remote.start()
        self.addCleanup(remote.stop)
        self.root = Path(self.tmp.name) / "codex"
        self.root.mkdir()
        self.log_dir = Path(self.tmp.name) / "log"
        self.t3_antigravity_root = Path(self.tmp.name) / "t3-antigravity"
        t3_root = patch.object(token_usage, "DEFAULT_T3_ANTIGRAVITY_ROOT", self.t3_antigravity_root)
        t3_root.start()
        self.addCleanup(t3_root.stop)
        self.t3_state_db = Path(self.tmp.name) / "t3-state.sqlite"
        t3_state = patch.object(storage, "_T3_STATE_DB_PATH", self.t3_state_db)
        t3_state.start()
        self.addCleanup(t3_state.stop)

        self.old_values = {
            "_LOG_DIR": storage._LOG_DIR,
            "_DB_PATH": storage._DB_PATH,
            "_ICLOUD_ROOT_DIR": storage._ICLOUD_ROOT_DIR,
            "_ICLOUD_BACKUP_DIR": storage._ICLOUD_BACKUP_DIR,
            "_ICLOUD_DB_PATH": storage._ICLOUD_DB_PATH,
            "_LAST_ICLOUD_BACKUP_AT": storage._LAST_ICLOUD_BACKUP_AT,
        }
        if storage._DB_CONN is not None:
            storage._DB_CONN.close()
            storage._DB_CONN = None

        storage._LOG_DIR = str(self.log_dir)
        storage._DB_PATH = str(self.log_dir / "work_intensity.sqlite3")
        storage._ICLOUD_ROOT_DIR = str(Path(self.tmp.name) / "missing-icloud")
        storage._ICLOUD_BACKUP_DIR = str(Path(storage._ICLOUD_ROOT_DIR) / "WorkIntensity")
        storage._ICLOUD_DB_PATH = str(Path(storage._ICLOUD_BACKUP_DIR) / "work_intensity.sqlite3")
        storage._LAST_ICLOUD_BACKUP_AT = 0.0

    def tearDown(self):
        if storage._DB_CONN is not None:
            storage._DB_CONN.close()
            storage._DB_CONN = None
        for name, value in self.old_values.items():
            setattr(storage, name, value)
        self.tmp.cleanup()

    def _write_jsonl(self, totals):
        path = self.root / "session.jsonl"
        path.write_text(
            "\n".join(
                [_session_meta_line("/tmp/cache-project")]
                + [_token_count_line(f"2026-05-16T0{index}:00:00Z", total) for index, total in enumerate(totals)]
            )
            + "\n",
            encoding="utf-8",
        )
        return path

    def test_codex_counts_cached_input_once_across_refreshes(self):
        day = "2026-05-16"
        path = self.root / "usage.jsonl"
        first = {"input_tokens": 100, "cached_input_tokens": 80, "output_tokens": 10, "reasoning_output_tokens": 7}
        path.write_text(
            _token_count_line(day + "T06:00:00", 110, last_usage={**first, "total_tokens": 110}, total_usage=first)
            + "\n",
            encoding="utf-8",
        )
        usage = storage.get_token_usage_by_date_range(day, day, roots=[self.root])
        self.assertEqual(usage[day], [0, 110] + [0] * 22)

        with path.open("a", encoding="utf-8") as file:
            file.write(_token_count_line(
                day + "T07:00:00", 220,
                last_usage={"input_tokens": 110, "cached_input_tokens": 110, "output_tokens": 0, "total_tokens": 110},
                total_usage={"input_tokens": 210, "cached_input_tokens": 190, "output_tokens": 10},
            ) + "\n")
            file.write(_token_count_line(day + "T08:00:00", 330, total_usage={"cache_read_input_tokens": 250}) + "\n")
        with patch.object(token_usage, "aggregate_hourly_token_usage", side_effect=AssertionError("full rebuild")):
            usage = storage.get_token_usage_by_date_range(day, day, roots=[self.root])

        self.assertEqual(usage[day], [0, 110, 110, 110] + [0] * 20)

    def test_antigravity_transcripts_join_codex_usage_and_refresh_incrementally(self):
        desktop = Path(self.tmp.name) / "antigravity"
        cli = Path(self.tmp.name) / "antigravity-cli"
        compact = desktop / "brain/desktop-session/.system_generated/logs/transcript.jsonl"
        cli_full = cli / "brain/cli-session/.system_generated/logs/transcript_full.jsonl"
        compact.parent.mkdir(parents=True)
        cli_full.parent.mkdir(parents=True)
        before = datetime(2026, 5, 16, 4, 59).astimezone(timezone.utc).isoformat()
        after = datetime(2026, 5, 16, 5, 0).astimezone(timezone.utc).isoformat()
        desktop_step = _antigravity_step(before, status="CANCELED", content="compact output")
        compact.write_text(desktop_step + "[]\n" + _antigravity_step(before, type="USER_INPUT"), encoding="utf-8")
        compact.with_name("transcript_full.jsonl").write_text(
            _antigravity_step(before, status="CANCELED", content="full output"), encoding="utf-8",
        )
        cli_full.write_text(desktop_step + _antigravity_step(after, type="CHECKPOINT"), encoding="utf-8")
        (self.root / "session.jsonl").write_text(
            _session_meta_line("/tmp/cache-project") + "\n" + _token_count_line(after, 12) + "\n", encoding="utf-8",
        )
        self.assertEqual(len(token_usage.iter_jsonl_file_records([desktop, cli])), 2)

        with patch.multiple(token_usage, DEFAULT_CODEX_ROOTS=(self.root,), DEFAULT_ANTIGRAVITY_ROOTS=(desktop, cli)):
            usage = storage.get_token_usage_by_date_range("2026-05-15", "2026-05-16")
            self.assertEqual(usage["2026-05-15"], [0] * 23 + [33])
            self.assertEqual(usage["2026-05-16"], [45] + [0] * 23)

            next_step = _antigravity_step(after, step_index=3)
            for transcript in (compact, cli_full):
                with transcript.open("a", encoding="utf-8") as file:
                    file.write(next_step)
            with patch.object(token_usage, "aggregate_hourly_token_usage", side_effect=AssertionError("full rebuild")):
                usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16")
                projects = storage.get_token_project_usage_by_date_range("2026-05-16", "2026-05-16")

        self.assertEqual(usage["2026-05-16"], [111] + [0] * 23)
        self.assertEqual(projects["2026-05-16"], [
            {"project": "Antigravity", "tokens": 99},
            {"project": "cache-project", "tokens": 12},
        ])

    def test_antigravity_cache_does_not_match_different_sessions_by_transcript_name(self):
        desktop = Path(self.tmp.name) / "antigravity"
        original = desktop / "brain/original/.system_generated/logs/transcript.jsonl"
        replacement = desktop / "brain/replacement/.system_generated/logs/transcript.jsonl"
        original.parent.mkdir(parents=True)
        replacement.parent.mkdir(parents=True)
        timestamp = "2026-05-16T06:00:00"
        original.write_text(_antigravity_step(timestamp), encoding="utf-8")

        with patch.multiple(token_usage, DEFAULT_CODEX_ROOTS=(), DEFAULT_ANTIGRAVITY_ROOTS=(desktop,)):
            self.assertTrue(storage.refresh_token_usage_cache_if_needed())
            replacement.write_text(_antigravity_step(timestamp, output_tokens=8), encoding="utf-8")
            self.assertEqual(original.stat().st_size, replacement.stat().st_size)
            original.unlink()
            usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16")

        self.assertEqual(usage["2026-05-16"][1], 38)

    def test_remote_summary_merges_into_daily_hourly_and_project_views_and_survives_timeout(self):
        day = "2026-05-16"
        session = self.root / "session.jsonl"
        session.write_text(
            _session_meta_line("/tmp/shared-project") + "\n"
            + _token_count_line(day + "T06:00:00", 100) + "\n",
            encoding="utf-8",
        )
        self.fetch_remote.return_value = {
            "hourly": [[day, 1, 80]],
            "projects": [[day, "shared-project", 50], [day, "Antigravity", 30]],
            "antigravity": [[day, 30]],
        }
        with patch.multiple(token_usage, DEFAULT_CODEX_ROOTS=(self.root,), DEFAULT_ANTIGRAVITY_ROOTS=()):
            self.assertEqual(storage.get_daily_token_totals(day), (180, 30))
            self.assertEqual(storage.get_token_usage_by_date_range(day, day)[day][1], 180)
            self.assertEqual(storage.get_token_project_usage_by_date_range(day, day, refresh=False)[day], [
                {"project": "shared-project", "tokens": 150},
                {"project": "Antigravity", "tokens": 30},
            ])
            self.assertEqual(storage.get_token_usage_by_date_range(day, day, roots=[self.root])[day][1], 100)
            self.fetch_remote.assert_called_once()

            os.utime(self.log_dir / "devbox_sg_token_usage.json", (0, 0))
            self.fetch_remote.side_effect = subprocess.TimeoutExpired("ssh", 45)
            with session.open("a", encoding="utf-8") as file:
                file.write(_token_count_line(day + "T06:01:00", 120) + "\n")
            self.assertEqual(storage.get_daily_token_totals(day), (200, 30))
            self.assertEqual(storage.get_token_usage_by_date_range(day, day, refresh=False)[day][1], 200)

            self.fetch_remote.side_effect = None
            self.fetch_remote.return_value = {"hourly": [], "projects": [], "antigravity": []}
            self.assertEqual(storage.get_daily_token_totals(day), (120, 0))

    def test_daily_token_totals_identify_antigravity_by_source(self):
        desktop = Path(self.tmp.name) / "antigravity"
        transcript = desktop / "brain/session/.system_generated/logs/transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        timestamp = "2026-05-16T06:00:00"
        transcript.write_text(_antigravity_step(timestamp), encoding="utf-8")
        (self.root / "session.jsonl").write_text(
            _session_meta_line("/tmp/Antigravity") + "\n" + _token_count_line(timestamp, 12) + "\n", encoding="utf-8",
        )
        with patch.multiple(token_usage, DEFAULT_CODEX_ROOTS=(self.root,), DEFAULT_ANTIGRAVITY_ROOTS=(desktop,)):
            self.assertEqual(storage.get_daily_token_totals("2026-05-16"), (45, 33))
            self.assertEqual(storage.get_daily_token_totals("2026-05-17"), (0, 0))

    def test_new_t3_antigravity_profile_is_counted_on_refresh(self):
        timestamp = "2026-05-16T06:00:00"
        day = "2026-05-16"
        (self.root / "session.jsonl").write_text(_token_count_line(timestamp, 12) + "\n", encoding="utf-8")
        with patch.multiple(token_usage, DEFAULT_CODEX_ROOTS=(self.root,), DEFAULT_ANTIGRAVITY_ROOTS=()):
            self.assertEqual(storage.get_daily_token_totals(day), (12, 0))
            transcript = self.t3_antigravity_root / (
                "instance/antigravity-acp/brain/session/.system_generated/logs/transcript.jsonl"
            )
            transcript.parent.mkdir(parents=True)
            transcript.write_text(_antigravity_step(timestamp), encoding="utf-8")
            with patch.object(token_usage, "aggregate_hourly_token_usage", side_effect=AssertionError("full rebuild")):
                self.assertEqual(storage.get_daily_token_totals(day), (45, 33))

    def test_t3_turn_usage_fills_in_until_its_antigravity_transcript_is_available(self):
        day = "2026-05-16"
        timestamp = day + "T06:00:00"
        (self.root / "session.jsonl").write_text(_token_count_line(timestamp, 12) + "\n", encoding="utf-8")
        with patch.multiple(token_usage, DEFAULT_CODEX_ROOTS=(self.root,), DEFAULT_ANTIGRAVITY_ROOTS=()):
            self.assertEqual(storage.get_daily_token_totals(day), (12, 0))
            source = sqlite3.connect(self.t3_state_db)
            try:
                source.executescript("""
                    CREATE TABLE orchestration_v2_projection_provider_threads (
                        provider_thread_id TEXT PRIMARY KEY, provider TEXT, payload_json TEXT
                    );
                    CREATE TABLE orchestration_v2_projection_provider_turns (
                        provider_turn_id TEXT PRIMARY KEY, provider_thread_id TEXT, completed_at TEXT, payload_json TEXT
                    );
                """)
                source.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, ?, ?)", (
                    "thread", "antigravity", json.dumps({"nativeThreadRef": {"nativeId": "native-session"}}),
                ))
                source.execute("INSERT INTO orchestration_v2_projection_provider_turns VALUES (?, ?, ?, ?)", (
                    "turn", "thread", timestamp, json.dumps({"turnTokenUsage": {
                        "usageStatus": "complete", "inputTokens": 20, "cachedInputTokens": 15, "outputTokens": 5,
                    }}),
                ))
                source.commit()
            finally:
                source.close()

            with patch.object(token_usage, "aggregate_hourly_token_usage", side_effect=AssertionError("full rebuild")):
                self.assertEqual(storage.get_daily_token_totals(day), (37, 25))
                self.assertEqual(storage.get_daily_token_totals(day), (37, 25))
                self.assertEqual(storage.get_token_usage_by_date_range(day, day)[day][1], 37)
                self.assertIn({"project": "Antigravity", "tokens": 25},
                              storage.get_token_project_usage_by_date_range(day, day, refresh=False)[day])

                self.t3_state_db.rename(self.t3_state_db.with_suffix(".unavailable"))
                transcript = self.t3_antigravity_root / (
                    "instance/antigravity-acp/brain/native-session/.system_generated/logs/transcript.jsonl"
                )
                transcript.parent.mkdir(parents=True)
                transcript.write_text(_antigravity_step(timestamp), encoding="utf-8")
                self.assertEqual(storage.get_daily_token_totals(day), (45, 33))

    @unittest.skipUnless(shutil.which("zstd"), "zstd is required")
    def test_compression_preserves_history_and_plain_appends_stay_incremental(self):
        history = self._write_jsonl([100, 250])
        storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        _compress_jsonl(history)
        history.unlink()
        self.assertTrue(storage.refresh_token_usage_cache_if_needed(roots=[self.root]))
        self.assertFalse(storage.refresh_token_usage_cache_if_needed(roots=[self.root]))
        live = self.root / "live.jsonl"
        live.write_text(
            _session_meta_line("/tmp/live-project") + "\n"
            + _token_count_line("2026-05-16T02:00:00Z", 50) + "\n",
            encoding="utf-8",
        )
        with patch.object(token_usage, "aggregate_hourly_token_usage", side_effect=AssertionError("unexpected full rebuild")):
            storage.refresh_token_usage_cache_if_needed(roots=[self.root])
            with live.open("a") as file:
                file.write(_token_count_line("2026-05-16T03:00:00Z", 90) + "\n")
            storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        usage = storage.get_token_project_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
        self.assertEqual(usage["2026-05-16"], [
            {"project": "cache-project", "tokens": 250},
            {"project": "live-project", "tokens": 90},
        ])

    @unittest.skipUnless(shutil.which("zstd"), "zstd is required")
    def test_changed_compressed_history_rebuilds_and_corruption_keeps_cache(self):
        history = self._write_jsonl([100, 250])
        compressed = _compress_jsonl(history)
        history.unlink()
        storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        self._write_jsonl([70, 180, 300])
        _compress_jsonl(history)
        history.unlink()
        with patch.object(token_usage, "aggregate_hourly_token_usage", wraps=token_usage.aggregate_hourly_token_usage) as aggregate:
            storage.refresh_token_usage_cache_if_needed(roots=[self.root])
            aggregate.assert_called_once_with([self.root])
        before = storage.get_connection().execute("SELECT * FROM token_usage_project_daily").fetchall()
        self.assertEqual(before, [("2026-05-16", "cache-project", 300)])
        compressed.write_bytes(b"invalid zstd")
        with self.assertRaisesRegex(RuntimeError, "Could not decompress"):
            storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        self.assertEqual(storage.get_connection().execute("SELECT * FROM token_usage_project_daily").fetchall(), before)

    def test_missing_decompressor_keeps_existing_cache(self):
        self._write_jsonl([100, 250])
        storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        (self.root / "history.jsonl.zst").write_bytes(b"compressed")
        with patch.object(token_usage.shutil, "which", return_value=None), patch.object(Path, "is_file", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "requires zstd"):
                storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        self.assertEqual(storage.get_connection().execute("SELECT * FROM token_usage_project_daily").fetchall(), [
            ("2026-05-16", "cache-project", 250),
        ])

    def test_cache_reuses_same_fingerprint_and_rebuilds_on_change(self):
        self._write_jsonl([100])
        first = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
        first_total = sum(next(iter(first.values())))
        self.assertEqual(first_total, 100)

        conn = sqlite3.connect(storage._DB_PATH)
        try:
            conn.execute("UPDATE token_usage_hourly SET total_tokens = 999")
            conn.commit()
        finally:
            conn.close()

        reused = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
        reused_total = sum(next(iter(reused.values())))
        self.assertEqual(reused_total, 999)

        self._write_jsonl([100, 250])
        rebuilt = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
        rebuilt_total = sum(next(iter(rebuilt.values())))
        self.assertEqual(rebuilt_total, 250)

    def test_get_token_project_usage_by_date_range(self):
        self._write_jsonl([100, 250])

        usage = storage.get_token_project_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])

        self.assertEqual(
            usage["2026-05-16"],
            [
                {
                    "project": "cache-project",
                    "tokens": 250,
                }
            ],
        )

    def test_old_cache_is_rebuilt_once_even_when_files_are_unchanged(self):
        path = self.root / "session.jsonl"
        path.write_text(
            _session_meta_line("/tmp/boundary-project") + "\n"
            + _detailed_token_count_line("2026-01-01T04:59:59", 100, 100, 100) + "\n"
            + _detailed_token_count_line("2026-01-01T05:00:00", 250, 250, 150) + "\n",
            encoding="utf-8",
        )
        conn = storage.get_connection()
        # Build the old midnight cache, including valid incremental file states.
        with patch.object(token_usage, "reporting_date", lambda value: value.date()), patch.object(
            token_usage, "reporting_hour", lambda value: value.hour
        ):
            storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        original_states = storage._load_token_usage_file_states(conn)

        for old_version in (None, "token_usage_v4_incremental", "token_usage_v5_day_start_5", "token_usage_v6_prefix_hash_day_start_5", "token_usage_v7_zstd_day_start_5", "token_usage_v8_resume_baseline_day_start_5"):
            with self.subTest(old_version=old_version):
                conn.execute("DELETE FROM token_usage_cache_meta WHERE key = ?", (storage._TOKEN_USAGE_VERSION_KEY,))
                if old_version is not None:
                    conn.execute("INSERT INTO token_usage_cache_meta VALUES (?, ?)", (storage._TOKEN_USAGE_VERSION_KEY, old_version))
                with patch.object(token_usage, "aggregate_hourly_token_usage", wraps=token_usage.aggregate_hourly_token_usage) as aggregate:
                    usage = storage.get_token_usage_by_date_range("2025-12-31", "2026-01-01", roots=[self.root])
                    self.assertFalse(storage.refresh_token_usage_cache_if_needed(roots=[self.root]))
                    aggregate.assert_called_once_with([self.root])
                self.assertEqual(usage["2025-12-31"], [0] * 23 + [100])
                self.assertEqual(usage["2026-01-01"], [150] + [0] * 23)
                projects = storage.get_token_project_usage_by_date_range("2025-12-31", "2026-01-01", refresh=False)
                self.assertEqual(projects, {
                    "2025-12-31": [{"project": "boundary-project", "tokens": 100}],
                    "2026-01-01": [{"project": "boundary-project", "tokens": 150}],
                })
                self.assertEqual(storage._load_token_usage_file_states(conn), original_states)
                self.assertEqual(conn.execute(
                    "SELECT day, hour, delta FROM token_usage_dedup_event ORDER BY timestamp_us"
                ).fetchall(), [("2025-12-31", 23, 100), ("2026-01-01", 0, 150)])

    def test_incremental_events_cross_five_am_without_rebuilding_or_double_counting(self):
        path = self.root / "session.jsonl"
        path.write_text(
            _session_meta_line("/tmp/boundary-project") + "\n"
            + _detailed_token_count_line("2026-01-01T04:59:59", 100, 100, 100) + "\n",
            encoding="utf-8",
        )
        before = datetime(2026, 1, 1, 4, 59, 59)
        initial = storage.get_token_usage_by_date_range(before, before, roots=[self.root])
        self.assertEqual(initial, {"2025-12-31": [0] * 23 + [100]})
        with path.open("a", encoding="utf-8") as file:
            file.write(_detailed_token_count_line("2026-01-01T05:00:00", 250, 250, 150) + "\n")
            file.write(_detailed_token_count_line("2026-01-01T05:01:00", 250, 250, 150) + "\n")
        with patch.object(token_usage, "aggregate_hourly_token_usage", side_effect=AssertionError("unexpected full rebuild")):
            usage = storage.get_token_usage_by_date_range("2025-12-31", "2026-01-01", roots=[self.root])
        self.assertEqual(usage["2025-12-31"], [0] * 23 + [100])
        self.assertEqual(usage["2026-01-01"], [150] + [0] * 23)
        self.assertEqual(storage.get_token_project_usage_by_date_range(before, before, refresh=False), {
            "2025-12-31": [{"project": "boundary-project", "tokens": 100}],
        })

    def test_old_file_state_schema_is_migrated_and_rebuilt(self):
        self.log_dir.mkdir()
        with sqlite3.connect(storage._DB_PATH) as conn:
            conn.execute("""
                CREATE TABLE token_usage_file_state (
                    path TEXT PRIMARY KEY, device INTEGER, inode INTEGER,
                    processed_size INTEGER, mtime_ns INTEGER, previous_total INTEGER,
                    fallback_model TEXT, project TEXT
                )
            """)
        path = self._write_jsonl([100, 250])
        storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        state = storage._load_token_usage_file_states(storage.get_connection())[str(path)]
        self.assertEqual(state["prefix_hash"], token_usage.scan_token_file(path)["prefix_hash"])
        self.assertFalse(storage.refresh_token_usage_cache_if_needed(roots=[self.root]))

    def test_token_scale_strength_is_persisted_and_clamped(self):
        self.assertEqual(storage.get_token_scale_strength(), 0)
        self.assertEqual(storage.set_token_scale_strength(73), 73)
        self.assertEqual(storage.get_token_scale_strength(), 73)
        self.assertEqual(storage.set_token_scale_strength(999), 100)
        self.assertEqual(storage.get_token_scale_strength(), 100)
        self.assertIsNone(storage._DB_CONN)

    def test_token_display_range_is_persisted_and_clamped(self):
        self.assertEqual(storage.get_token_display_range(), (0, 100))
        self.assertEqual(storage.set_token_display_range(20, 85), (20, 85))
        self.assertEqual(storage.get_token_display_range(), (20, 85))
        self.assertEqual(storage.set_token_display_range(-5, 999), (0, 100))
        self.assertEqual(storage.set_token_display_range(100, 20), (99, 100))
        self.assertIsNone(storage._DB_CONN)

    def test_slider_settings_do_not_trigger_icloud_sync(self):
        original_sync = storage.sync_to_icloud
        storage.sync_to_icloud = lambda *_args, **_kwargs: self.fail("unexpected iCloud sync")
        try:
            storage.set_token_scale_strength(50)
            storage.set_token_display_range(10, 90)
        finally:
            storage.sync_to_icloud = original_sync

    def test_cache_reads_only_appended_jsonl_content(self):
        path = self._write_jsonl([100])
        storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])

        original_aggregate = token_usage.aggregate_hourly_token_usage
        token_usage.aggregate_hourly_token_usage = lambda _roots=None: self.fail("unexpected full rebuild")
        try:
            with path.open("a", encoding="utf-8") as file:
                file.write(_token_count_line("2026-05-16T01:00:00Z", 250) + "\n")
            usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
        finally:
            token_usage.aggregate_hourly_token_usage = original_aggregate

        self.assertEqual(sum(usage["2026-05-16"]), 250)

    def test_incremental_restored_file_excludes_history_and_keeps_append_baseline(self):
        self._write_jsonl([100])
        storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        restored = self.root / "restored.jsonl"
        restored.write_text(
            _session_meta_line("/tmp/restored") + "\n"
            + _detailed_token_count_line("2026-05-16T01:00:00Z", 100000020, 100000020, 20) + "\n",
            encoding="utf-8",
        )

        with patch.object(token_usage, "aggregate_hourly_token_usage", side_effect=AssertionError("unexpected full rebuild")):
            usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
            self.assertEqual(sum(usage["2026-05-16"]), 120)
            with restored.open("a", encoding="utf-8") as file:
                file.write(_detailed_token_count_line("2026-05-16T02:00:00Z", 100000050, 100000050, 30) + "\n")
                file.write(_detailed_token_count_line("2026-05-16T02:01:00Z", 100000050, 100000050, 30) + "\n")
                file.write(_detailed_token_count_line("2026-05-16T03:00:00Z", 200000080, 200000080, 30) + "\n")
            usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
            self.assertEqual(sum(usage["2026-05-16"]), 180)
            self.assertFalse(storage.refresh_token_usage_cache_if_needed(roots=[self.root]))

        self.assertEqual(storage.get_token_project_usage_by_date_range("2026-05-16", "2026-05-16", refresh=False), {
            "2026-05-16": [
                {"project": "cache-project", "tokens": 100},
                {"project": "restored", "tokens": 80},
            ],
        })

    def test_incremental_new_fork_preserves_global_deduplication(self):
        original = self.root / "original.jsonl"
        original.write_text(
            "\n".join(
                [
                    _session_meta_line("/tmp/original-project"),
                    _detailed_token_count_line("2026-05-16T00:00:00Z", 100, 100, 100),
                    _detailed_token_count_line("2026-05-16T01:00:00Z", 250, 250, 150),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        storage.get_token_usage_by_date_range("2026-05-16", "2026-05-17", roots=[self.root])

        fork = self.root / "fork.jsonl"
        fork.write_text(
            "\n".join(
                [
                    _session_meta_line("/tmp/fork-project"),
                    _detailed_token_count_line("2026-05-17T02:00:00Z", 100, 100, 100),
                    _detailed_token_count_line("2026-05-17T02:10:00Z", 250, 250, 150),
                    _detailed_token_count_line("2026-05-17T03:00:00Z", 400, 400, 150),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-17", roots=[self.root])

        self.assertEqual(sum(sum(hours) for hours in usage.values()), 400)
        self.assertEqual(usage[_bucket("2026-05-17T02:00:00Z")[0]][_bucket("2026-05-17T02:00:00Z")[1]], 0)
        self.assertEqual(usage[_bucket("2026-05-17T03:00:00Z")[0]][_bucket("2026-05-17T03:00:00Z")[1]], 150)

    def test_truncated_jsonl_falls_back_to_full_rebuild(self):
        self._write_jsonl([100, 250])
        storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])

        original_aggregate = token_usage.aggregate_hourly_token_usage
        aggregate_calls = []

        def counted_aggregate(roots=None):
            aggregate_calls.append(True)
            return original_aggregate(roots)

        token_usage.aggregate_hourly_token_usage = counted_aggregate
        try:
            self._write_jsonl([50])
            usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
        finally:
            token_usage.aggregate_hourly_token_usage = original_aggregate

        self.assertEqual(sum(usage["2026-05-16"]), 50)
        self.assertEqual(len(aggregate_calls), 1)

    def test_growing_rewritten_jsonl_rebuilds_instead_of_reusing_old_offset(self):
        path = self._write_jsonl([100, 250])
        storage.refresh_token_usage_cache_if_needed(roots=[self.root])
        # Keep the inode and grow the file, but replace its already-read history.
        path.write_text(
            _session_meta_line("/tmp/rewritten-project") + "\n"
            + json.dumps({"type": "turn_context", "payload": {"model": "new-model"}}) + "\n"
            + _token_count_line("2026-05-16T00:00:00Z", 50) + "\n"
            + _token_count_line("2026-05-16T01:00:00Z", 80) + "\n"
            + _token_count_line("2026-05-16T02:00:00Z", 120) + "\n",
            encoding="utf-8",
        )
        expected = token_usage.aggregate_hourly_token_usage([self.root])
        with patch.object(token_usage, "aggregate_hourly_token_usage", wraps=token_usage.aggregate_hourly_token_usage) as aggregate:
            storage.refresh_token_usage_cache_if_needed(roots=[self.root])
            aggregate.assert_called_once_with([self.root])
        conn = storage.get_connection()
        actual = {(day, project): total for day, project, total in conn.execute(
            "SELECT day, project, total_tokens FROM token_usage_project_daily"
        )}
        self.assertEqual(actual, expected["project_daily_totals"])
        self.assertEqual(storage._load_token_usage_file_states(conn), expected["file_states"])

    def test_incremental_reader_waits_for_complete_jsonl_line(self):
        path = self._write_jsonl([100])
        storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])
        next_line = _token_count_line("2026-05-16T01:00:00Z", 250)
        split_index = len(next_line) // 2

        with path.open("a", encoding="utf-8") as file:
            file.write(next_line[:split_index])
        partial = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])

        with path.open("a", encoding="utf-8") as file:
            file.write(next_line[split_index:] + "\n")
        complete = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-16", roots=[self.root])

        self.assertEqual(sum(partial["2026-05-16"]), 100)
        self.assertEqual(sum(complete["2026-05-16"]), 250)
        self.assertEqual(
            storage._load_token_usage_file_states(storage.get_connection()),
            token_usage.aggregate_hourly_token_usage([self.root])["file_states"],
        )

    def test_incremental_earlier_dedup_event_replaces_cached_replay(self):
        replay = self.root / "replay.jsonl"
        replay.write_text(
            _detailed_token_count_line("2026-05-17T02:00:00Z", 100, 100, 100) + "\n",
            encoding="utf-8",
        )
        storage.get_token_usage_by_date_range("2026-05-16", "2026-05-17", roots=[self.root])

        original = self.root / "original.jsonl"
        original.write_text(
            _detailed_token_count_line("2026-05-16T02:00:00Z", 100, 100, 100) + "\n",
            encoding="utf-8",
        )
        usage = storage.get_token_usage_by_date_range("2026-05-16", "2026-05-17", roots=[self.root])

        original_day, original_hour = _bucket("2026-05-16T02:00:00Z")
        replay_day, replay_hour = _bucket("2026-05-17T02:00:00Z")
        self.assertEqual(usage[original_day][original_hour], 100)
        self.assertEqual(usage[replay_day][replay_hour], 0)

    def test_icloud_backup_failure_does_not_raise(self):
        storage.set_icloud_sync_enabled(True)
        storage.get_connection()
        icloud_root = Path(self.tmp.name) / "icloud"
        icloud_backup_dir = icloud_root / "WorkIntensity"
        icloud_backup_dir.mkdir(parents=True)
        storage._ICLOUD_ROOT_DIR = str(icloud_root)
        storage._ICLOUD_BACKUP_DIR = str(icloud_backup_dir)
        storage._ICLOUD_DB_PATH = str(icloud_backup_dir / "work_intensity.sqlite3")

        original_connect = storage.sqlite3.connect

        def failing_connect(path, *args, **kwargs):
            if path == storage._ICLOUD_DB_PATH + ".tmp":
                raise sqlite3.OperationalError("unable to open database file")
            return original_connect(path, *args, **kwargs)

        try:
            storage.sqlite3.connect = failing_connect
            self.assertFalse(storage.sync_to_icloud(force=True))
        finally:
            storage.sqlite3.connect = original_connect

    def test_get_icloud_backup_time_uses_backup_file_mtime(self):
        backup_file = self.log_dir / "backup.sqlite3"
        backup_file.parent.mkdir()
        backup_file.write_text("", encoding="utf-8")
        expected_timestamp = datetime(2026, 6, 1, 14, 5).timestamp()
        os.utime(backup_file, (expected_timestamp, expected_timestamp))
        storage._ICLOUD_DB_PATH = str(backup_file)

        self.assertEqual(storage.get_icloud_backup_time(), datetime.fromtimestamp(expected_timestamp))


if __name__ == "__main__":
    unittest.main()
