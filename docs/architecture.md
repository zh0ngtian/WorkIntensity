# Work Intensity Architecture

WorkIntensity is a macOS status bar app that estimates local activity time and visualizes it with Codex and Antigravity token usage from the Mac and `devbox_sg`. It also reads Codex plan limits through the local Codex app-server process.

## Runtime Flow

1. `main.py` checks macOS Accessibility and Input Monitoring permissions, then starts a `rumps` status bar app.
2. `record.py` listens for mouse, keyboard, and meeting-detection activity.
3. `storage.py` writes activity into SQLite as deduplicated 36-second blocks.
4. `token_usage.py` scans local Codex and Antigravity JSONL files and aggregates token usage by reporting day/hour and reporting day/project.
5. `remote_token_usage.py` runs the same collector on `devbox_sg` over SSH and caches the resulting totals on the Mac.
6. `codex_quota.py` asks `codex app-server` for the current Codex rate-limit bucket.
7. `plot.py` reads cached activity and the combined token totals, then renders `log/work_intensity.html` from `plot_template.html`.

`day_boundary.py` defines the shared reporting day: local 05:00 inclusive to next-day 05:00 exclusive, labeled with its starting date. Times before 05:00 belong to the preceding date, including for weekday/week placement. Status titles and plots use that reporting date; quota countdowns and event timestamps retain real time.

## Data Model

The local database lives at `log/work_intensity.sqlite3`.

`activity_blocks`

| Column | Meaning |
| --- | --- |
| `day` | Local date in `YYYY-MM-DD` format |
| `block_index` | 36-second block index within that day |

Activity storage and legacy logs retain calendar dates. `get_activity_seconds_for_date` joins the requested date's blocks from 05:00 onward with the next calendar date's blocks before 05:00, returning offsets in seconds from the reporting day's start. Legacy logs for both dates are imported if needed; stored activity needs no migration.

`token_usage_hourly`

| Column | Meaning |
| --- | --- |
| `day` | Reporting date in `YYYY-MM-DD` format |
| `hour` | Reporting hour index, `0` = 05:00 through `23` = next-day 04:00 |
| `total_tokens` | Combined token count for that hour |

`token_usage_project_daily`

| Column | Meaning |
| --- | --- |
| `day` | Reporting date in `YYYY-MM-DD` format |
| `project` | Codex session `cwd` basename or the `Antigravity` group |
| `total_tokens` | Token count for that project or group on that day |

`token_usage_cache_meta`

| Column | Meaning |
| --- | --- |
| `key` | Cache metadata key |
| `value` | Cache metadata value |

The token cache stores a fingerprint of the local JSONL file list (path, size, and `mtime_ns`) and an aggregation version that includes the day boundary. A missing or mismatched version forces a full rebuild of hourly totals, daily-project totals, deduplicated events, and incremental file states, even when the source files are unchanged. File states include a SHA-256 `prefix_hash` of the bytes through `processed_size`, excluding any incomplete final line. Incremental reads hash the already-processed prefix before parsing appended content; a changed prefix or truncation triggers a full rebuild, including when a rewritten file has grown. Existing file-state tables gain the hash column automatically, and the cache version forces its initialization. These cache replacements are transactional and do not modify activity records.

Date/string query arguments name a reporting date; datetime arguments are mapped to their reporting date. Token event timestamps remain unchanged for deduplication.

## Token Usage Source

The scanner recursively reads Codex logs in these directories on each source machine.

- `~/.codex/sessions`
- `~/.codex/archived_sessions`

For each Codex JSONL file, token events are `event_msg` entries whose payload has `type == "token_count"`. WorkIntensity uses the raw token totals, which include cached input as part of input usage.

Both `.jsonl` and `.jsonl.zst` files are included. Compressed history is streamed through the local `zstd` executable (PATH or the standard Homebrew locations), without extracting or changing source files. For compressed file states, `processed_size` is the on-disk compressed size; their `prefix_hash` covers the decompressed complete lines. Unchanged compressed snapshots reuse the cache, while changed snapshots trigger a full rebuild instead of attempting an incremental byte offset. Missing `zstd` or decompression failures abort refresh before replacing existing totals.

The scanner uses changes in `total_token_usage.total_tokens` to identify new usage. It prefers per-request `last_token_usage.total_tokens` when available and otherwise uses cumulative differences. Context-only estimates update the session baseline.

Project attribution comes from `session_meta.payload.cwd` when present, falling back to `turn_context.payload.cwd` or `unknown`.

The scanner also reads `brain/<conversation-id>/.system_generated/logs/transcript.jsonl` under `~/.gemini/antigravity`, `~/.gemini/antigravity-cli`, `~/.gemini/antigravity-ide`, and T3 Code's local `~/.t3/userdata/providers/antigravity/*/antigravity-acp` directories. It falls back to `transcript_full.jsonl` in the same directory. `PLANNER_RESPONSE` and `CHECKPOINT` rows contribute `input_tokens + cache_read_tokens + output_tokens` at `created_at`. Antigravity records uncached input in `input_tokens` and cache reads in `cache_read_tokens`. The fingerprint covers the transcript prefix through that row, so a copied history is counted once. These counts enter the same hourly totals and the `Antigravity` group in the project chart.

For T3 Code Antigravity conversations without a native transcript, `storage.py` reads complete turn usage from `~/.t3/userdata/statev2.sqlite` in read-only mode. Each turn contributes `inputTokens + outputTokens` at its completion time. The input counter already includes cache reads. A turn ID keeps repeated refreshes idempotent. If a transcript becomes available, its usage replaces the fallback for that conversation.

The SSH collector uses time zone data from the Mac and the shared 05:00 reporting boundary. It reuses the SQLite scanner cache under `~/.cache/workintensity` on `devbox_sg`. The request includes usage fingerprints from the Mac's imported `kaboo-remote/devbox` Codex mirror so the collector can subtract matching events. The response contains hourly totals, daily project totals, and daily Antigravity totals. `storage.py` adds those totals to its local queries. The last successful response is stored in `log/devbox_sg_token_usage.json` for use during SSH failures.

## Codex Plan Limit Source

Every status-title refresh starts `codex app-server`, completes its JSONL initialization handshake, and calls `account/rateLimits/read`. The app prefers the `codex` entry in `rateLimitsByLimitId` and falls back to the legacy `rateLimits` field. The default display is `<percent>% · <days>d<hours>h(<time-percent>%)`, with quota remaining computed as `100 - usedPercent` and reset time remaining measured against a seven-day window. The percentage-only style displays `<time-percent>%` in the reset time field.

This remote plan-limit lookup is separate from token aggregation. No Codex auth token is read or stored by WorkIntensity.

## Live TPS

`codex_tps.py` connects to the desktop's existing local backend using a Unix WebSocket at `~/.codex/app-server-control/app-server-control.sock`, discovers loaded threads every five seconds, and joins them through metadata-only `thread/resume` without configuration overrides or starting turns. It does not start an independent backend. A background listener processes connection work and usage events; a separate five-second UI timer reads snapshots and updates the total and each conversation's menu row. The timer uses AppKit common run-loop modes so an open menu continues updating.

`TpsTracker` keeps recent usage samples in memory using a monotonic clock. Each conversation has its own baseline from `thread/tokenUsage/updated.total.outputTokens`; subsequent positive differences enter a five-second rate window at arrival time and are divided by five. These rates receive exponential smoothing with a five-second time constant. The response to each sample's five-second pulse is evaluated analytically, including the decay after the raw window expires, so UI read frequency and listener delays do not alter the result. Insignificant expired samples are pruned; per-conversation rates below 0.05 TPS display as zero. Output includes visible replies, reasoning and generated tool calls. Reasoning is already part of `outputTokens` and is never added again. Input/cache tokens, tool results and streamed text events do not add to the count. No tokenizer is required, and text delta notifications are opted out.

The first usage update establishes a baseline, including after reconnect, so historical usage is not reported as current output. Duplicate cumulative values do not count or restart smoothing; a lower cumulative counter establishes a new baseline without producing negative output. Batch reporting and smoothing both introduce latency. Displayed rates rise and fall gradually, measuring recently reported output rather than instantaneous token generation.

Snapshots group each thread's smoothed rate under its outermost ancestor using `parentThreadId`, so subagents never receive separate menu rows. Each thread retains an independent usage baseline, and its rate is added exactly once. Nested descendants are included; ordinary `forkedFromId` forks remain separate conversations. Rates are grouped before the zero threshold is applied. A group remains active while any member is active, even if the parent has completed. Ancestor metadata is retained while descendants are loaded or fading out; missing ancestors are read through metadata-only `thread/read` with `includeTurns: false`. `thread/started` notifications also supply ancestry for newly created subagents.

The total equals the sum of displayed conversation groups' smoothed rates. Executing conversations remain listed when their rates reach zero; completed conversations remain until their smoothed tails reach zero. Disconnects immediately clear samples and show `-- TPS`; reconnection rediscovers loaded threads. Closing the observer connection does not stop the desktop daemon. These windows never enter the daily token cache or activity database.

## Status Bar Preferences

The menu's “Setting” entry opens a reusable native AppKit window implemented in `settings_window.py`. Seven checkboxes control work hours, combined token usage, remaining Codex quota, time until Codex quota resets, total live TPS, Codex token usage, and Antigravity token usage. The TPS checkbox controls the title value and the conversation rows in the menu. The reset time row offers a countdown with the remaining time percentage or the percentage alone. All seven are visible by default, with Antigravity last. Drag a row by its handle to reorder it. Disabling every row leaves the status icon.

`storage.py` stores visibility as `status_bar_show_<field>` values and order as `status_bar_field_order` in `log/local_settings.sqlite3`. When a saved order predates the Codex token row, the new row appears immediately before Antigravity if it has a saved position. Other missing fields appear at the end in their default order. A failed save restores the previous checkbox selection or order and displays an error.

`main.py` applies visibility, order, and reset time style to the latest status-data snapshot after a successful save. Each ten-minute refresh reads the daily combined and Antigravity totals in one query and calculates Codex usage as their difference. The Antigravity total uses the event fingerprint prefix to identify its source independently of project names.

## Visualization

The generated HTML has two main charts:

- A 24-week heatmap of daily work hours. Hovering a day shows a combined hourly chart with activity percentage and token usage, plus a pie chart for that day's token share by project.
- A 12-week daily trend chart with work hours on the left axis and token usage on the right axis. Hovering a day also shows that day's project token share.

Heatmap cells display the estimated off-work time below work hours, with ⁺¹ marking the next calendar day and * marking a provisional estimate. Daily tooltips show the same estimate and status. `estimate_off_work_time` in `plot.py` scans rolling 30-minute windows of distinct 36-second activity blocks. A window qualifies with at least 15 active minutes (25 blocks); the last active block in the final qualifying window supplies the time, formatted to the minute. Later isolated activity that does not qualify a window cannot move the estimate or restart confirmation; a later qualifying window updates it. Input and meeting activity use the same rule.

The estimate stays provisional until 30 minutes after that block ends, including when confirmation crosses the 05:00 reporting-day boundary. Both charts use the same estimate and the plot's single time snapshot; reopening Plot recalculates the status. Days with activity but no qualifying window have no time label and show “无持续活动” in tooltips; days without activity show “暂无记录”. This inference does not change recorded blocks or daily work-hour totals.

Hourly charts run from 05:00 through next-day 05:00, with next-day labels after midnight. Today's visible curve ends at the current reporting hour. A single local time snapshot determines each rendered plot's reporting date, week boundaries, and current hour.

The HTML uses ECharts from jsDelivr, so chart rendering needs network access unless ECharts is vendored locally.

## Backup

The settings window also includes an iCloud sync checkbox, disabled by default. `storage.py` stores `icloud_sync_enabled` in the local-only preferences database. Every backup and restore attempt reads this preference, so changes apply to the recorder and plot processes without restarting them. Saving the preference does not itself trigger a backup; enabling it allows the existing activity/cache writes and shutdown backup to run, with the existing hourly interval for automatic backups.

When sync is enabled and iCloud Drive is available, `storage.py` backs up the SQLite database to:

```text
~/Library/Mobile Documents/com~apple~CloudDocs/WorkIntensity/work_intensity.sqlite3
```

When sync is enabled, the local database is missing, and the iCloud backup exists, the app restores from the backup before opening the database. Disabled sync skips backup (including forced backups) and restore without accessing iCloud paths. Existing backups are retained.
