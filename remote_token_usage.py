import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import TZPATH, ZoneInfo

import token_usage


_HOST = "devbox_sg"
_LOCAL_MIRROR = Path.home() / ".codex" / "archived_sessions" / "kaboo-remote" / "devbox"
_EMPTY_SUMMARY = {"hourly": [], "projects": [], "antigravity": []}
_RECENT_SUMMARY_SECONDS = 60
_RUN_BUNDLE = """
import runpy
import sys
import tempfile

with tempfile.NamedTemporaryFile(suffix=".pyz") as bundle:
    bundle.write(sys.stdin.buffer.read())
    bundle.flush()
    runpy.run_path(bundle.name, run_name="__main__")
"""


def _timezone_data():
    name = os.environ.get("TZ")
    if name is None:
        return Path("/etc/localtime").read_bytes()
    path = Path(name.removeprefix(":") or "UTC")
    if path.is_absolute():
        return path.read_bytes()
    for directory in TZPATH:
        zone_file = Path(directory) / path
        if zone_file.is_file():
            return zone_file.read_bytes()
    raise FileNotFoundError(f"Time zone data unavailable for {name}")


def _fetch_summary(timezone_data):
    mirror_events = token_usage.aggregate_hourly_token_usage([_LOCAL_MIRROR])["deduped_events"]
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as bundle:
        for name in ("day_boundary.py", "token_usage.py", "storage.py", "remote_token_usage.py"):
            bundle.write(Path(__file__).with_name(name), name)
        bundle.writestr("__main__.py", "from remote_token_usage import _print_summary\n_print_summary()\n")
        bundle.writestr("timezone", timezone_data)
        bundle.writestr("mirror_keys.json", json.dumps(sorted(mirror_events)))
    result = subprocess.run(
        [
            "ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=5", "-oClearAllForwardings=yes",
            _HOST, "python3", "-c", shlex.quote(_RUN_BUNDLE),
        ],
        input=buffer.getvalue(), capture_output=True, timeout=45, check=True,
    )
    summary = json.loads(result.stdout)
    if not isinstance(summary, dict) or any(not isinstance(summary.get(key), list) for key in _EMPTY_SUMMARY):
        raise ValueError("Invalid remote token summary")
    return summary


def _read_cache(path, timezone_key):
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached["timezone"] == timezone_key:
            return cached["summary"], path.stat().st_mtime
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return _EMPTY_SUMMARY, 0


def get_summary(log_dir, refresh=True):
    try:
        timezone_data = _timezone_data()
    except OSError:
        return _EMPTY_SUMMARY
    timezone_key = hashlib.sha256(timezone_data).hexdigest()
    path = Path(log_dir) / f"{_HOST}_token_usage.json"
    if not refresh:
        return _read_cache(path, timezone_key)[0]

    try:
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            cached, fetched_at = _read_cache(path, timezone_key)
            if time.time() - fetched_at < _RECENT_SUMMARY_SECONDS:
                return cached
            summary = _fetch_summary(timezone_data)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"timezone": timezone_key, "summary": summary}), encoding="utf-8")
            temporary.replace(path)
            return summary
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return _read_cache(path, timezone_key)[0]


def _print_summary():
    import storage

    with ZipFile(sys.argv[0]) as bundle:
        timezone_data = bundle.read("timezone")
        mirror_keys = set(json.loads(bundle.read("mirror_keys.json")))
    token_usage.REPORTING_TIMEZONE = ZoneInfo.from_file(BytesIO(timezone_data))
    token_usage.CACHE_VERSION += ":" + hashlib.sha256(timezone_data).hexdigest()

    cache_dir = Path.home() / ".cache" / "workintensity"
    cache_dir.mkdir(parents=True, exist_ok=True)
    storage._LOG_DIR = str(cache_dir)
    storage._DB_PATH = str(cache_dir / "token_usage.sqlite3")
    with (cache_dir / "token_usage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        storage.refresh_token_usage_cache_if_needed()
        conn = storage.get_connection()
        hourly = {(day, hour): total for day, hour, total in conn.execute(
            "SELECT day, hour, total_tokens FROM token_usage_hourly"
        )}
        projects = {(day, project): total for day, project, total in conn.execute(
            "SELECT day, project, total_tokens FROM token_usage_project_daily"
        )}
        for key, day, hour, project, total in conn.execute(
            "SELECT dedup_key, day, hour, project, delta FROM token_usage_dedup_event WHERE dedup_key GLOB 'codex:*'"
        ):
            if key in mirror_keys:
                hourly[day, hour] -= total
                projects[day, project] -= total
        antigravity = conn.execute(
            "SELECT day, SUM(delta) FROM token_usage_dedup_event WHERE dedup_key GLOB ? GROUP BY day",
            (token_usage.ANTIGRAVITY_DEDUP_PREFIX + "*",),
        ).fetchall()
    print(json.dumps({
        "hourly": [(*key, total) for key, total in hourly.items() if total > 0],
        "projects": [(*key, total) for key, total in projects.items() if total > 0],
        "antigravity": antigravity,
    }, separators=(",", ":")))
