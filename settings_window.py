"""Native macOS preferences for status bar layout and iCloud sync."""

import AppKit
import objc


_FIELD_ROWS = (
    ("work_hours", "今日工作时长", "3.2h"),
    ("tokens", "今日 Token 合计", "1.2K"),
    ("quota_remaining", "Codex 剩余额度百分比", "82%"),
    ("quota_reset", "额度重置倒计时与剩余时间百分比", "2d20h(40%)"),
    ("tps", "Codex 总输出 TPS", "32.0 TPS"),
    ("codex_tokens", "今日 Codex Token 用量", "800"),
    ("antigravity_tokens", "今日 Antigravity Token 用量", "400"),
)


class StatusBarSettingsWindow(AppKit.NSObject):
    @objc.python_method
    def configure(self, storage, on_change):
        self._storage = storage
        self._on_change = on_change
        self._rows = {}
        self._move_buttons = {}
        self._selected_fields = ()
        self._icloud_sync_enabled = False
        self._window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (600, 558)),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self._window.setTitle_("WorkIntensity 设置")
        self._window.setReleasedWhenClosed_(False)
        self._window.center()
        content = self._window.contentView()

        heading = self._label("状态栏显示内容", (28, 505, 544, 26), 17)
        heading.setFont_(AppKit.NSFont.boldSystemFontOfSize_(17))
        content.addSubview_(heading)
        content.addSubview_(self._label("勾选显示项目，用 ↑ ↓ 调整顺序，修改后立即生效。", (28, 477, 544, 22), 13, True))

        for field, title, example in _FIELD_ROWS:
            row = AppKit.NSView.alloc().initWithFrame_(((28, 0), (544, 28)))
            content.addSubview_(row)
            checkbox = AppKit.NSButton.checkboxWithTitle_target_action_(title, self, "toggleField:")
            checkbox.setFrame_(((0, 1), (326, 26)))
            checkbox.setFont_(AppKit.NSFont.systemFontOfSize_(13))
            row.addSubview_(checkbox)
            example_label = self._label(example, (328, 3, 126, 22), 13, True)
            example_label.setAlignment_(AppKit.NSTextAlignmentRight)
            row.addSubview_(example_label)

            buttons = []
            for shift, symbol, label, x in ((-1, "↑", "上移", 464), (1, "↓", "下移", 504)):
                button = AppKit.NSButton.buttonWithTitle_target_action_(symbol, self, "moveField:")
                button.setFrame_(((x, 1), (36, 26)))
                button.setToolTip_(f"{label}「{title}」")
                button.setAccessibilityLabel_(f"{label}{title}")
                row.addSubview_(button)
                self._move_buttons[button] = (field, shift)
                buttons.append(button)
            self._rows[field] = (row, checkbox, *buttons)

        content.addSubview_(self._label("设置自动保存在本机，全部取消时仅显示状态栏图标。", (28, 168, 464, 22), 12, True))

        sync_heading = self._label("云同步", (28, 112, 464, 26), 17)
        sync_heading.setFont_(AppKit.NSFont.boldSystemFontOfSize_(17))
        content.addSubview_(sync_heading)
        self._icloud_sync_checkbox = AppKit.NSButton.checkboxWithTitle_target_action_(
            "启用 iCloud 云同步", self, "toggleICloudSync:"
        )
        self._icloud_sync_checkbox.setFrame_(((28, 78), (464, 26)))
        self._icloud_sync_checkbox.setFont_(AppKit.NSFont.systemFontOfSize_(13))
        content.addSubview_(self._icloud_sync_checkbox)
        content.addSubview_(self._label("默认关闭。开启后自动备份，本地数据缺失时从 iCloud 恢复。", (28, 38, 464, 22), 12, True))

    @objc.python_method
    def _label(self, text, frame, size, secondary=False):
        label = AppKit.NSTextField.labelWithString_(text)
        x, y, width, height = frame
        label.setFrame_(((x, y), (width, height)))
        label.setFont_(AppKit.NSFont.systemFontOfSize_(size))
        if secondary:
            label.setTextColor_(AppKit.NSColor.secondaryLabelColor())
        return label

    @objc.python_method
    def _set_field_order(self, order):
        self._field_order = order
        for index, field in enumerate(order):
            row, _, up_button, down_button = self._rows[field]
            row.setFrameOrigin_((28, 426 - index * 38))
            up_button.setEnabled_(index > 0)
            down_button.setEnabled_(index < len(order) - 1)
        self._window.recalculateKeyViewLoop()

    @objc.python_method
    def _set_selected_fields(self, fields):
        self._selected_fields = fields
        for field, (_, checkbox, _, _) in self._rows.items():
            checkbox.setState_(AppKit.NSControlStateValueOn if field in fields else AppKit.NSControlStateValueOff)

    @objc.python_method
    def _set_icloud_sync_enabled(self, enabled):
        self._icloud_sync_enabled = enabled
        self._icloud_sync_checkbox.setState_(
            AppKit.NSControlStateValueOn if enabled else AppKit.NSControlStateValueOff
        )

    @objc.python_method
    def show(self):
        try:
            order, fields = self._storage.get_status_bar_settings()
            self._set_field_order(order)
            self._set_selected_fields(fields)
            self._set_icloud_sync_enabled(self._storage.get_icloud_sync_enabled())
        except Exception as error:
            self._show_error("无法读取设置", error)
            return
        self._window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    def toggleField_(self, sender):
        fields = tuple(
            field for field, (_, checkbox, _, _) in self._rows.items()
            if checkbox.state() == AppKit.NSControlStateValueOn
        )
        try:
            saved_fields = self._storage.set_status_bar_fields(fields)
        except Exception as error:
            self._set_selected_fields(self._selected_fields)
            self._show_error("无法保存设置", error)
            return
        self._set_selected_fields(saved_fields)
        self._on_change(saved_fields)

    def moveField_(self, sender):
        field, shift = self._move_buttons[sender]
        order = list(self._field_order)
        index = order.index(field)
        target = index + shift
        if not 0 <= target < len(order):
            return
        order[index], order[target] = order[target], field
        try:
            saved_order = self._storage.set_status_bar_order(order)
        except Exception as error:
            self._show_error("无法保存顺序", error)
            return
        self._set_field_order(saved_order)
        self._set_selected_fields(tuple(field for field in saved_order if field in self._selected_fields))
        self._on_change(self._selected_fields)

    def toggleICloudSync_(self, sender):
        enabled = sender.state() == AppKit.NSControlStateValueOn
        try:
            saved_enabled = self._storage.set_icloud_sync_enabled(enabled)
        except Exception as error:
            self._set_icloud_sync_enabled(self._icloud_sync_enabled)
            self._show_error("无法保存设置", error)
            return
        self._set_icloud_sync_enabled(saved_enabled)

    @objc.python_method
    def _show_error(self, title, error):
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(str(error))
        alert.addButtonWithTitle_("好")
        alert.runModal()
