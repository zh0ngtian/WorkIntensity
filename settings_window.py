"""Native macOS preferences for status bar layout and iCloud sync."""

import AppKit
import objc


_FIELD_ROWS = (
    ("work_hours", "今日工作时长", "3.2h"),
    ("tokens", "今日 Token 合计", "1.2K"),
    ("quota_remaining", "Codex 剩余额度百分比", "82%"),
    ("quota_reset", "Codex 额度重置剩余时间", None),
    ("tps", "Codex 总输出 TPS", "32.0 TPS"),
    ("codex_tokens", "今日 Codex Token 用量", "800"),
    ("antigravity_tokens", "今日 Antigravity Token 用量", "400"),
)
_FIELD_DRAG_TYPE = "com.workintensity.status-bar-field"


class StatusBarSettingsWindow(AppKit.NSObject):
    @objc.python_method
    def configure(self, storage, on_change):
        self._storage = storage
        self._on_change = on_change
        self._rows = {}
        self._field_order = ()
        self._selected_fields = ()
        self._quota_reset_percent_only = False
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
        content.addSubview_(self._label("勾选显示项目，拖动右侧手柄调整顺序，修改后立即生效。", (28, 477, 544, 22), 13, True))

        for field, title, example in _FIELD_ROWS:
            row = AppKit.NSView.alloc().initWithFrame_(((0, 0), (544, 38)))
            checkbox = AppKit.NSButton.checkboxWithTitle_target_action_(title, self, "toggleField:")
            checkbox.setFrame_(((0, 6), (326, 26)))
            checkbox.setFont_(AppKit.NSFont.systemFontOfSize_(13))
            row.addSubview_(checkbox)
            if field == "quota_reset":
                picker = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
                    ((328, 6), (146, 26)), False,
                )
                picker.addItemsWithTitles_(("倒计时与百分比", "仅百分比"))
                picker.setFont_(AppKit.NSFont.systemFontOfSize_(13))
                picker.setTarget_(self)
                picker.setAction_("changeQuotaResetStyle:")
                picker.setAccessibilityLabel_("Codex 剩余时间显示样式")
                self._quota_reset_style_picker = picker
                row.addSubview_(picker)
            else:
                example_label = self._label(example, (328, 8, 126, 22), 13, True)
                example_label.setAlignment_(AppKit.NSTextAlignmentRight)
                row.addSubview_(example_label)
            handle = self._label("⠿", (488, 6, 44, 26), 18, True)
            handle.setAlignment_(AppKit.NSTextAlignmentCenter)
            handle.setToolTip_("拖动排序")
            row.addSubview_(handle)
            self._rows[field] = (row, checkbox)

        table_size = (544, 38 * len(_FIELD_ROWS))
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((28, 193), table_size))
        scroll.setDrawsBackground_(False)
        self._table = AppKit.NSTableView.alloc().initWithFrame_(((0, 0), table_size))
        self._table.setStyle_(AppKit.NSTableViewStylePlain)
        self._table.setHeaderView_(None)
        self._table.setRowHeight_(38)
        self._table.setIntercellSpacing_((0, 0))
        self._table.setBackgroundColor_(AppKit.NSColor.clearColor())
        self._table.setSelectionHighlightStyle_(AppKit.NSTableViewSelectionHighlightStyleNone)
        column = AppKit.NSTableColumn.alloc().initWithIdentifier_("field")
        column.setWidth_(table_size[0])
        self._table.addTableColumn_(column)
        self._table.setDelegate_(self)
        self._table.setDataSource_(self)
        self._table.registerForDraggedTypes_([_FIELD_DRAG_TYPE])
        self._table.setDraggingSourceOperationMask_forLocal_(AppKit.NSDragOperationMove, True)
        scroll.setDocumentView_(self._table)
        content.addSubview_(scroll)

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
        self._table.reloadData()
        self._window.recalculateKeyViewLoop()

    @objc.python_method
    def _set_selected_fields(self, fields):
        self._selected_fields = fields
        for field, (_, checkbox) in self._rows.items():
            checkbox.setState_(AppKit.NSControlStateValueOn if field in fields else AppKit.NSControlStateValueOff)

    @objc.python_method
    def _set_quota_reset_percent_only(self, enabled):
        self._quota_reset_percent_only = enabled
        self._quota_reset_style_picker.selectItemAtIndex_(int(enabled))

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
            self._set_quota_reset_percent_only(self._storage.get_quota_reset_percent_only())
            self._set_icloud_sync_enabled(self._storage.get_icloud_sync_enabled())
        except Exception as error:
            self._show_error("无法读取设置", error)
            return
        self._window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    def toggleField_(self, sender):
        fields = tuple(
            field for field, (_, checkbox) in self._rows.items()
            if checkbox.state() == AppKit.NSControlStateValueOn
        )
        try:
            saved_fields = self._storage.set_status_bar_fields(fields)
        except Exception as error:
            self._set_selected_fields(self._selected_fields)
            self._show_error("无法保存设置", error)
            return
        self._set_selected_fields(saved_fields)
        self._on_change(saved_fields, self._quota_reset_percent_only)

    def changeQuotaResetStyle_(self, sender):
        percent_only = sender.indexOfSelectedItem() == 1
        try:
            saved_style = self._storage.set_quota_reset_percent_only(percent_only)
        except Exception as error:
            self._set_quota_reset_percent_only(self._quota_reset_percent_only)
            self._show_error("无法保存样式", error)
            return
        self._set_quota_reset_percent_only(saved_style)
        self._on_change(self._selected_fields, saved_style)

    def numberOfRowsInTableView_(self, table):
        return len(self._field_order)

    def tableView_viewForTableColumn_row_(self, table, column, row):
        view, _ = self._rows[self._field_order[row]]
        return view

    def tableView_pasteboardWriterForRow_(self, table, row):
        item = AppKit.NSPasteboardItem.alloc().init()
        item.setString_forType_(self._field_order[row], _FIELD_DRAG_TYPE)
        return item

    def tableView_validateDrop_proposedRow_proposedDropOperation_(self, table, info, row, operation):
        if info.draggingSource() != table or not 0 <= row <= len(self._field_order):
            return AppKit.NSDragOperationNone
        if operation == AppKit.NSTableViewDropOn:
            point = table.convertPoint_fromView_(info.draggingLocation(), None)
            if row < len(self._field_order) and point.y >= AppKit.NSMidY(table.rectOfRow_(row)):
                row += 1
            table.setDropRow_dropOperation_(row, AppKit.NSTableViewDropAbove)
        return AppKit.NSDragOperationMove

    def tableView_acceptDrop_row_dropOperation_(self, table, info, row, operation):
        if info.draggingSource() != table or not 0 <= row <= len(self._field_order):
            return False
        field = info.draggingPasteboard().stringForType_(_FIELD_DRAG_TYPE)
        order = list(self._field_order)
        if field not in order:
            return False
        source = order.index(field)
        if source < row:
            row -= 1
        if source == row:
            return True
        order.insert(row, order.pop(source))
        try:
            saved_order = self._storage.set_status_bar_order(order)
        except Exception as error:
            self._show_error("无法保存顺序", error)
            return False
        self._set_field_order(saved_order)
        self._set_selected_fields(tuple(field for field in saved_order if field in self._selected_fields))
        self._on_change(self._selected_fields, self._quota_reset_percent_only)
        return True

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
