# WorkIntensity Agent Notes

## Project Shape

- macOS-only Python status bar app.
- Entry point: `main.py`.
- Activity recording: `record.py`.
- SQLite/iCloud cache layer: `storage.py`.
- Local Codex and Antigravity token aggregation: `token_usage.py`.
- SSH token summaries from `devbox_sg`: `remote_token_usage.py`.
- Shared local 05:00 reporting-day boundary: `day_boundary.py`.
- Chart data/rendering: `plot.py` + `plot_template.html`.

## Local Commands

Use the local venv for verification:

```bash
/Users/bytedance/Downloads/.venv/bin/python3 -m unittest
/Users/bytedance/Downloads/.venv/bin/python3 -c "import ast, pathlib; [ast.parse(pathlib.Path(p).read_text(encoding='utf-8')) for p in ['main.py','record.py','storage.py','plot.py','token_usage.py','remote_token_usage.py','day_boundary.py']]"
```

## Boundaries

- Read Codex session logs from `~/.codex/sessions` and `~/.codex/archived_sessions`, and Antigravity transcripts from the `~/.gemini` Antigravity directories and `~/.t3/userdata/providers/antigravity/*/antigravity-acp`. Run the same collection on `devbox_sg` over SSH and return only aggregated usage.
- For T3 Code Antigravity sessions without a transcript, use the completed turn totals in the source machine's `~/.t3/userdata/statev2.sqlite` through `storage.py` in read-only mode.
- Keep `token_usage.py` free of UI and SQLite concerns; it should only scan JSONL files and aggregate totals.
- Keep SQLite cache schema and iCloud backup behavior in `storage.py`.
- Avoid changing existing `log/` contents or user activity data during tests; tests should use temporary directories/databases.
- `.DS_Store`, `log/`, and `__pycache__/` should stay ignored.

## Delivery

- After completing requested changes and passing the required verification, commit and push the task-related changes directly. Do not wait for a separate push request or confirmation.
