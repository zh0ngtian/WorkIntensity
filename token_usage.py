import hashlib
import json
import shutil
import subprocess
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from day_boundary import DAY_START_HOUR, reporting_date, reporting_hour


DEFAULT_CODEX_ROOTS = (
    Path.home() / ".codex" / "sessions",
    Path.home() / ".codex" / "archived_sessions",
)
DEFAULT_ANTIGRAVITY_ROOTS = tuple(
    Path.home() / ".gemini" / name for name in ("antigravity", "antigravity-cli", "antigravity-ide")
)
DEFAULT_T3_ANTIGRAVITY_ROOT = Path.home() / ".t3" / "userdata" / "providers" / "antigravity"
CACHE_VERSION = f"token_usage_v11_codex_display_total_day_start_{DAY_START_HOUR}"
ANTIGRAVITY_DEDUP_PREFIX = "antigravity:"
_UNKNOWN_PROJECT = "unknown"
_ANTIGRAVITY_TRANSCRIPTS = ("transcript.jsonl", "transcript_full.jsonl")


def is_antigravity_transcript(path):
    path = Path(path)
    return path.name in _ANTIGRAVITY_TRANSCRIPTS and path.match("brain/*/.system_generated/logs/*")


def iter_jsonl_file_records(roots=None):
    paths = {
        path
        for root in roots or DEFAULT_CODEX_ROOTS
        for path in Path(root).expanduser().rglob("*.jsonl*")
        if path.name.endswith((".jsonl", ".jsonl.zst"))
    }
    if roots is None:
        antigravity_roots = (
            *DEFAULT_ANTIGRAVITY_ROOTS,
            *DEFAULT_T3_ANTIGRAVITY_ROOT.glob("*/antigravity-acp"),
        )
        paths.update(
            path
            for root in antigravity_roots
            for path in root.glob("brain/*/.system_generated/logs/transcript*.jsonl")
            if path.name in _ANTIGRAVITY_TRANSCRIPTS and path.is_file()
        )

    records = []
    for path in paths:
        if (
            path.name == "transcript_full.jsonl"
            and is_antigravity_transcript(path)
            and path.with_name("transcript.jsonl") in paths
        ):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        records.append((str(path), stat.st_size, stat.st_mtime_ns))
    return sorted(records)


def build_fingerprint(file_records):
    digest = hashlib.sha256()
    digest.update(CACHE_VERSION.encode("ascii"))
    digest.update(b"\n")
    for path, size, mtime_ns in file_records:
        digest.update(path.encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\0")
        digest.update(str(mtime_ns).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _parse_local_timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        if value.endswith("Z"):
            return datetime.fromisoformat(value[:-1] + "+00:00").astimezone()
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone() if parsed.tzinfo is not None else parsed


def _project_name_from_cwd(value):
    if not isinstance(value, str) or not value.strip():
        return _UNKNOWN_PROJECT
    name = Path(value).expanduser().name
    return name or _UNKNOWN_PROJECT


def _extract_total_tokens(obj):
    if obj.get("type") != "event_msg":
        return None

    payload = obj.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "token_count":
        return None

    info = payload.get("info")
    if not isinstance(info, dict):
        return None

    total_usage = info.get("total_token_usage")
    if not isinstance(total_usage, dict):
        return None

    total_tokens = total_usage.get("total_tokens")
    if isinstance(total_tokens, bool) or not isinstance(total_tokens, int):
        return None
    return total_tokens


def _json_int(obj, key):
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _codex_cached_input(usage):
    key = "cached_input_tokens" if "cached_input_tokens" in usage else "cache_read_input_tokens"
    return max(0, _json_int(usage, key))


def _codex_display_total(usage):
    cached_input = _codex_cached_input(usage)
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    if type(input_tokens) is int and type(output_tokens) is int:
        return max(0, input_tokens - cached_input) + max(0, output_tokens)
    return max(0, _json_int(usage, "total_tokens") - cached_input)


def _has_component_usage_detail(usage):
    return any(
        key in usage and isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool)
        for key in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "cache_read_input_tokens",
            "reasoning_output_tokens",
        )
    )


def _codex_token_dedup_key(info, fallback_model):
    total_usage = info.get("total_token_usage")
    if not isinstance(total_usage, dict):
        return None

    usage = info.get("last_token_usage")
    if not isinstance(usage, dict):
        usage = total_usage if _has_component_usage_detail(total_usage) else None
    if not isinstance(usage, dict) or not (
        _has_component_usage_detail(usage) or _has_component_usage_detail(total_usage)
    ):
        return None

    model = info.get("model")
    if not isinstance(model, str) or not model:
        model = fallback_model or ""

    cached_input = _codex_cached_input(usage)
    reasoning_output = _json_int(usage, "reasoning_output_tokens")
    input_tokens = max(0, _json_int(usage, "input_tokens") - cached_input)
    output_tokens = max(0, _json_int(usage, "output_tokens") - reasoning_output)

    digest = hashlib.sha256()
    digest.update(
        "|".join(
            (
                "codex-token",
                model,
                str(input_tokens),
                str(output_tokens),
                str(cached_input),
                str(reasoning_output),
                str(_json_int(usage, "total_tokens")),
                str(_json_int(total_usage, "input_tokens")),
                str(_json_int(total_usage, "output_tokens")),
                str(_json_int(total_usage, "total_tokens")),
            )
        ).encode("utf-8")
    )
    return "codex:" + digest.hexdigest()[:32]


def _extract_token_event(obj, fallback_model="", project=_UNKNOWN_PROJECT):
    total_tokens = _extract_total_tokens(obj)
    if total_tokens is None:
        return None

    info = obj["payload"]["info"]
    return obj.get("timestamp"), total_tokens, _codex_token_dedup_key(info, fallback_model), project


@contextmanager
def _open_token_file(path):
    if not str(path).endswith(".jsonl.zst"):
        with Path(path).open("rb") as file:
            yield file
        return

    zstd = shutil.which("zstd")
    if zstd is None:
        zstd = next((str(p) for p in (Path("/opt/homebrew/bin/zstd"), Path("/usr/local/bin/zstd")) if p.is_file()), None)
    if zstd is None:
        raise RuntimeError("Reading compressed Codex logs requires zstd (brew install zstd)")
    process = subprocess.Popen([zstd, "-q", "-d", "-c", "--", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        yield process.stdout
        error = process.stderr.read()
        if process.wait() != 0:
            raise RuntimeError(f"Could not decompress {path}: {error.decode('utf-8', errors='replace').strip()}")
    finally:
        process.stdout.close()
        process.stderr.close()
        if process.poll() is None:
            process.terminate()
        process.wait()


def _iter_token_events(path):
    try:
        fallback_model = ""
        project = _UNKNOWN_PROJECT
        with _open_token_file(path) as file:
            for line in file:
                try:
                    obj = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue

                payload = obj.get("payload")
                if obj.get("type") == "session_meta" and isinstance(payload, dict):
                    project = _project_name_from_cwd(payload.get("cwd"))

                if obj.get("type") == "turn_context":
                    if isinstance(payload, dict):
                        model = payload.get("model")
                        if isinstance(model, str) and model:
                            fallback_model = model
                        if "cwd" in payload:
                            project = _project_name_from_cwd(payload.get("cwd"))

                event = _extract_token_event(obj, fallback_model, project)
                if event is None:
                    continue

                yield event
    except OSError:
        return


def scan_token_file(
    path, start_offset=0, previous_total=None, fallback_model="", project=_UNKNOWN_PROJECT,
    expected_prefix_hash=None,
):
    events = []
    processed_size = start_offset
    digest = hashlib.sha256()
    is_antigravity = is_antigravity_transcript(path)
    if is_antigravity:
        project = "Antigravity"
    try:
        with _open_token_file(path) as file:
            # A larger file may have been rewritten, not merely appended to.
            remaining = start_offset
            while remaining:
                chunk = file.read(min(remaining, 1024 * 1024))
                if not chunk:
                    return {"ok": True, "prefix_changed": True}
                digest.update(chunk)
                remaining -= len(chunk)
            if expected_prefix_hash is not None and digest.hexdigest() != expected_prefix_hash:
                return {"ok": True, "prefix_changed": True}
            while True:
                line = file.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    break
                processed_size += len(line)
                digest.update(line)

                try:
                    obj = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue

                if is_antigravity:
                    if obj.get("type") not in ("PLANNER_RESPONSE", "CHECKPOINT"):
                        continue
                    timestamp = obj.get("created_at")
                    delta = sum(
                        max(0, _json_int(obj, key)) for key in ("input_tokens", "output_tokens")
                    )
                    dedup_key = ANTIGRAVITY_DEDUP_PREFIX + digest.hexdigest()[:32]
                    event_project = project
                else:
                    payload = obj.get("payload")
                    if obj.get("type") == "session_meta" and isinstance(payload, dict):
                        project = _project_name_from_cwd(payload.get("cwd"))

                    if obj.get("type") == "turn_context" and isinstance(payload, dict):
                        model = payload.get("model")
                        if isinstance(model, str) and model:
                            fallback_model = model
                        if "cwd" in payload:
                            project = _project_name_from_cwd(payload.get("cwd"))

                    event = _extract_token_event(obj, fallback_model, project)
                    if event is None:
                        continue

                    timestamp, raw_total, dedup_key, event_project = event
                    info = payload["info"]
                    display_total = _codex_display_total(info["total_token_usage"])
                    if previous_total is None or display_total < previous_total:
                        delta = display_total
                    else:
                        delta = display_total - previous_total
                    previous_total = display_total

                    last_usage = info.get("last_token_usage")
                    last_tokens = last_usage.get("total_tokens") if isinstance(last_usage, dict) else None
                    if delta > 0 and isinstance(last_tokens, int) and not isinstance(last_tokens, bool) and 0 <= last_tokens <= raw_total:
                        delta = _codex_display_total(last_usage)

                if delta <= 0:
                    continue
                local_timestamp = _parse_local_timestamp(timestamp)
                if local_timestamp is None:
                    continue
                events.append(
                    (
                        int(local_timestamp.timestamp() * 1_000_000),
                        reporting_date(local_timestamp).strftime("%Y-%m-%d"),
                        reporting_hour(local_timestamp),
                        delta,
                        dedup_key,
                        event_project,
                    )
                )
    except OSError:
        return {
            "ok": False,
            "events": [],
            "processed_size": start_offset,
            "previous_total": previous_total,
            "fallback_model": fallback_model,
            "project": project,
        }

    return {
        "ok": True,
        "events": events,
        # Compressed files are immutable snapshots, tracked by on-disk size.
        "processed_size": Path(path).stat().st_size if str(path).endswith(".jsonl.zst") else processed_size,
        "prefix_hash": digest.hexdigest(),
        "previous_total": previous_total,
        "fallback_model": fallback_model,
        "project": project,
    }


def aggregate_hourly_token_usage(roots=None):
    file_records = iter_jsonl_file_records(roots)
    hourly_totals = defaultdict(int)
    project_daily_totals = defaultdict(int)
    deduped_events = {}
    file_states = {}

    for path, _size, _mtime_ns in file_records:
        scan = scan_token_file(path)
        if not scan["ok"]:
            continue
        try:
            stat = Path(path).stat()
        except OSError:
            continue
        file_states[path] = {
            "device": stat.st_dev,
            "inode": stat.st_ino,
            "processed_size": scan["processed_size"],
            "prefix_hash": scan["prefix_hash"],
            "mtime_ns": stat.st_mtime_ns,
            "previous_total": scan["previous_total"],
            "fallback_model": scan["fallback_model"],
            "project": scan["project"],
        }
        for timestamp_us, day, hour, delta, dedup_key, project in scan["events"]:
            if dedup_key is None:
                hourly_totals[(day, hour)] += delta
                project_daily_totals[(day, project)] += delta
                continue

            previous_event = deduped_events.get(dedup_key)
            if (
                previous_event is None
                or timestamp_us < previous_event[0]
                or (timestamp_us == previous_event[0] and delta > previous_event[3])
            ):
                deduped_events[dedup_key] = (timestamp_us, day, hour, delta, project)

    for _timestamp_us, day, hour, delta, project in deduped_events.values():
        hourly_totals[(day, hour)] += delta
        project_daily_totals[(day, project)] += delta

    return {
        "fingerprint": build_fingerprint(file_records),
        "hourly_totals": dict(hourly_totals),
        "project_daily_totals": dict(project_daily_totals),
        "deduped_events": deduped_events,
        "file_states": file_states,
    }
