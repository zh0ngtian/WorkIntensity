import json
import multiprocessing
import os
import signal
import subprocess
import sys
from datetime import datetime
from threading import Thread

from codex_tps import format_tps
from day_boundary import reporting_date
from storage import STATUS_BAR_FIELDS

_DAEMONIZED_ENV_KEY = "WORKINTENSITY_DAEMONIZED"
_TOS_CREDENTIALS_PATH = "/Users/bytedance/WorkSpace/amd_gpu_monitor/.data/tos-credentials.json"


def _copy_tos_credentials():
    try:
        with open(_TOS_CREDENTIALS_PATH, encoding="utf-8") as credentials_file:
            credentials = json.load(credentials_file)
        if not isinstance(credentials, dict):
            raise ValueError("凭证文件必须是 JSON 对象")

        exports = []
        for key in ("AK", "SK", "TOKEN"):
            value = credentials.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"凭证字段 {key} 缺失或不是非空字符串")
            value = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
            exports.append(f'export {key}="{value}"')
        subprocess.run(["pbcopy"], input=" && ".join(exports), text=True, check=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        subprocess.run(
            ["pbcopy"],
            input=f"复制凭证失败：{type(error).__name__}: {error}",
            text=True,
            check=True,
        )


def _build_status_parts(now, storage, format_token_count, get_quota_status):
    today = reporting_date(now)
    try:
        today_seconds = storage.get_activity_seconds_for_date(today)
        work_hours_title = f"{len(today_seconds) / 100:.1f}h"
    except Exception:
        work_hours_title = "--h"

    try:
        today_tokens, today_antigravity_tokens = storage.get_daily_token_totals(today)
        token_title = format_token_count(today_tokens)
        codex_token_title = format_token_count(today_tokens - today_antigravity_tokens)
        antigravity_token_title = format_token_count(today_antigravity_tokens)
    except Exception:
        token_title = "--"
        codex_token_title = "--"
        antigravity_token_title = "--"

    try:
        quota_title = get_quota_status(now)
    except Exception:
        quota_title = "--% · --"

    quota_remaining, _, quota_reset = quota_title.partition(" · ")
    return {
        "work_hours": work_hours_title,
        "tokens": token_title,
        "quota_remaining": quota_remaining,
        "quota_reset": quota_reset,
        "tps": format_tps(None),
        "codex_tokens": codex_token_title,
        "antigravity_tokens": antigravity_token_title,
    }


def _format_status_title(parts, visible_fields, quota_reset_percent_only=False):
    if quota_reset_percent_only and "quota_reset" in parts:
        _, opening, suffix = parts["quota_reset"].rpartition("(")
        reset_percent = suffix[:-1] if opening and suffix.endswith("%)") else "--%"
        parts = {**parts, "quota_reset": reset_percent}
    return " · ".join(parts[field] for field in visible_fields if field in parts)


def _tps_menu_rows(snapshot):
    if not snapshot["connected"]:
        return [("tps_empty", "未连接桌面 Codex")]
    rows = snapshot["threads"]
    if not rows:
        return [("tps_empty", "暂无活跃对话")]
    return [
        ("tps_" + row["id"], f'{row["title"]} [{row["id"][-6:]}] · {format_tps(row["tps"])}')
        for row in rows
    ]


def _build_status_title(now, storage, format_token_count, get_quota_status, visible_fields=STATUS_BAR_FIELDS):
    return _format_status_title(
        _build_status_parts(now, storage, format_token_count, get_quota_status),
        visible_fields,
    )


def _show_error_dialog(message):
    title = "WorkIntensity 权限错误"
    apple_script = f'display alert "{title.replace(chr(34), chr(92) + chr(34))}" message "{message.replace(chr(34), chr(92) + chr(34))}" as critical'
    try:
        subprocess.run(["osascript", "-e", apple_script], check=False)
    except Exception:
        print(message, file=sys.stderr)


def _ensure_required_permissions():
    missing_permissions = []

    try:
        import Quartz
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
    except Exception as e:
        raise RuntimeError(f"无法检查 macOS 权限：{e}") from e

    accessibility_granted = bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
    input_monitoring_granted = bool(Quartz.CGPreflightListenEventAccess())

    if not input_monitoring_granted:
        input_monitoring_granted = bool(Quartz.CGRequestListenEventAccess())

    if not accessibility_granted:
        missing_permissions.append("辅助功能")
    if not input_monitoring_granted:
        missing_permissions.append("输入监控")

    if missing_permissions:
        raise RuntimeError(
            "缺少必要权限："
            f"{'、'.join(missing_permissions)}。\n"
            "请打开「系统设置 → 隐私与安全性」。\n\n"
            "若缺少「辅助功能」权限，请进入「辅助功能」并勾选当前终端应用；\n\n"
            "若缺少「输入监控」权限，请进入「输入监控」并勾选当前终端应用；\n\n"
            "授权后完全退出并重新启动程序。"
        )


def _detach_from_terminal_if_possible():
    if os.environ.get(_DAEMONIZED_ENV_KEY) == "1":
        return
    if os.environ.get("WORKINTENSITY_FOREGROUND") == "1":
        return

    os.environ[_DAEMONIZED_ENV_KEY] = "1"

    try:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    except Exception:
        pass

    script_path = os.path.abspath(__file__)
    cwd = os.path.dirname(script_path)
    env = os.environ.copy()

    try:
        with open(os.devnull, "r") as null_in, open(os.devnull, "a+") as null_out:
            subprocess.Popen(
                [sys.executable, script_path],
                cwd=cwd,
                env=env,
                stdin=null_in,
                stdout=null_out,
                stderr=null_out,
                start_new_session=True,
                close_fds=True,
            )
        os._exit(0)
    except Exception:
        os.environ.pop(_DAEMONIZED_ENV_KEY, None)
        return


def main():
    import rumps
    from PyObjCTools import AppHelper

    import codex_quota
    from codex_tps import CodexTpsMonitor
    import plot
    import record
    import storage
    from settings_window import StatusBarSettingsWindow

    STATUS_REFRESH_SECONDS = 10 * 60
    STATUS_TITLE_FONT_SIZE = 14

    class WorkIntensityStatusBarApp(rumps.App):
        def __init__(self):
            super(WorkIntensityStatusBarApp, self).__init__("WorkIntensity", title="0.0h")
            self._visible_fields = storage.get_status_bar_fields()
            self._quota_reset_percent_only = storage.get_quota_reset_percent_only()
            self._settings_window = None
            self._tps_monitor = CodexTpsMonitor()
            self._tps_snapshot = self._tps_monitor.snapshot()
            self._tps_menu_items = {}
            self._status_parts = {"work_hours": "0.0h"}
            self._status_refreshing = False
            self.menu["tps_separator"] = None
            self._set_status_bar_symbol_icon()
            self._update_status_title()
            rumps.events.before_start.register(self._update_status_title)
            self._status_refresh_timer = rumps.Timer(self._update_status_title, STATUS_REFRESH_SECONDS)
            self._status_refresh_timer.start()

            self._tps_monitor.start()
            self._tps_refresh_timer = rumps.Timer(self._update_tps, 5)
            self._tps_refresh_timer.start()
            # Keep the timer running while AppKit tracks an open status menu.
            from Foundation import NSRunLoop, NSRunLoopCommonModes
            NSRunLoop.mainRunLoop().addTimer_forMode_(self._tps_refresh_timer._nstimer, NSRunLoopCommonModes)
            rumps.events.before_quit.register(self._stop_tps)
            self._update_tps()

            self.recorder = record.InputRecorder()
            self.recorder.start()

        def __del__(self):
            self.recorder.stop()

        def _set_status_bar_symbol_icon(self):
            try:
                import AppKit
                from AppKit import NSImage
            except Exception:
                return

            symbol_candidates = [
                # "chart.bar.fill",
                "chart.bar.xaxis",
            ]

            for symbol_name in symbol_candidates:
                image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol_name, None)
                if image is None:
                    continue
                try:
                    symbol_config = AppKit.NSImageSymbolConfiguration.configurationWithPointSize_weight_scale_(
                        18, AppKit.NSFontWeightSemibold, AppKit.NSImageSymbolScaleMedium
                    )
                    image = image.imageWithSymbolConfiguration_(symbol_config)
                except Exception:
                    pass

                try:
                    thickness = float(AppKit.NSStatusBar.systemStatusBar().thickness())
                    image.setSize_((max(0.0, thickness - 2.0), max(0.0, thickness - 2.0)))
                except Exception:
                    image.setSize_((20, 20))
                image.setTemplate_(True)
                self._icon = f"sf-symbol:{symbol_name}"
                self._icon_nsimage = image
                return

        def _update_status_title(self, _=None):
            if self._status_refreshing:
                return
            self._status_refreshing = True
            Thread(target=self._refresh_status_parts, daemon=True).start()

        def _refresh_status_parts(self):
            parts = _build_status_parts(
                datetime.now(),
                storage,
                plot.format_token_count,
                codex_quota.fetch_quota_status,
            )
            AppHelper.callAfter(self._set_status_parts, parts)

        def _set_status_parts(self, parts):
            self._status_parts = parts
            self._status_refreshing = False
            self._apply_status_title()

        def _apply_status_title(self):
            self._status_parts["tps"] = format_tps(self._tps_snapshot["total_tps"])
            title = _format_status_title(self._status_parts, self._visible_fields, self._quota_reset_percent_only)
            self.title = title
            self._set_status_bar_title_font(title)

        def _update_tps(self, _=None):
            self._tps_snapshot = self._tps_monitor.snapshot()
            self._apply_status_title()
            rows = _tps_menu_rows(self._tps_snapshot) if "tps" in self._visible_fields else []
            self.menu["tps_separator"]._menuitem.setHidden_(not rows)
            if list(self._tps_menu_items) != [key for key, _ in rows]:
                for key in self._tps_menu_items:
                    del self.menu[key]
                self._tps_menu_items = {}
                for key, _ in rows:
                    item = rumps.MenuItem(key)
                    self.menu.insert_before("tps_separator", item)
                    self._tps_menu_items[key] = item
            for key, title in rows:
                self._tps_menu_items[key].title = title

        def _stop_tps(self):
            self._tps_refresh_timer.stop()
            self._tps_monitor.stop()

        def _on_status_settings_changed(self, fields, quota_reset_percent_only):
            self._visible_fields = fields
            self._quota_reset_percent_only = quota_reset_percent_only
            self._update_tps()

        def _set_status_bar_title_font(self, title):
            try:
                import AppKit

                font = AppKit.NSFont.systemFontOfSize_(STATUS_TITLE_FONT_SIZE)
                attributes = {AppKit.NSFontAttributeName: font}
                attributed_title = AppKit.NSAttributedString.alloc().initWithString_attributes_(title, attributes)
                self._nsapp.nsstatusitem.button().setAttributedTitle_(attributed_title)
            except Exception:
                pass

        @rumps.clicked("Copy")
        def copy_button(self, _):
            try:
                _copy_tos_credentials()
            except (OSError, subprocess.SubprocessError) as error:
                rumps.alert(title="复制失败", message=f"无法将报错信息写入剪贴板：{error}")

        @rumps.clicked("Plot")
        def plot_button(self, _):
            p = multiprocessing.Process(target=plot.plot_fig)
            p.start()

        @rumps.clicked("Setting")
        def settings_button(self, _):
            if self._settings_window is None:
                self._settings_window = StatusBarSettingsWindow.alloc().init()
                self._settings_window.configure(storage, self._on_status_settings_changed)
            self._settings_window.show()

    app = WorkIntensityStatusBarApp()
    app.run()


if __name__ == "__main__":
    try:
        _ensure_required_permissions()
        _detach_from_terminal_if_possible()
        main()
    except RuntimeError as e:
        _show_error_dialog(str(e))
        sys.exit(1)
