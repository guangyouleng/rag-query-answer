from uuid import uuid4

from html import escape

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy,
    QScrollArea, QSplitter, QStackedWidget, QStyledItemDelegate, QTextBrowser, QToolButton, QTreeWidget, QTreeWidgetItem, QWidget,
)

from .config import client_config_path, load_connection
from .document_preview import DocumentPreview
from .input_widgets import ConversationView, SendEditor
from .net import Api
from .theme import (
    ACCENT, INK, MUTED, RAIL_ICON, STYLE, TINT, LibrarySelector, brand_mark, column, heading,
    label, message_html, panel, paragraphs, source_cards, symbol,
)


def button(text, action=None, variant="secondary", icon=None):
    widget = QPushButton(text)
    widget.setProperty("variant", variant)
    if icon:
        widget.setIcon(symbol(icon, RAIL_ICON if variant == "rail" else "#ffffff"))
        widget.setIconSize(QSize(18, 18))
    if action:
        widget.clicked.connect(action)
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def selected(view):
    item = view.currentItem()
    return item.data(Qt.ItemDataRole.UserRole) if item else None


def add_item(view, text, data):
    item = QListWidgetItem(text)
    item.setData(Qt.ItemDataRole.UserRole, data)
    view.addItem(item)
    return item


def reading():
    widget = QTextBrowser()
    widget.setObjectName("reading")
    widget.setOpenLinks(False)
    widget.document().setDocumentMargin(5)
    return widget


def composer(editor, status, primary, *actions):
    frame = panel("composer")
    layout = column(frame, (12, 9, 12, 10), 4)
    layout.addWidget(editor)
    toolbar = row(status, *actions, primary)
    toolbar.setStretch(0, 1)
    layout.addLayout(toolbar)
    return frame


def two_pane(side, main):
    split = QSplitter()
    split.setChildrenCollapsible(False)
    split.setHandleWidth(14)
    split.addWidget(side)
    split.addWidget(main)
    split.setStretchFactor(1, 1)
    split.setSizes([215, 700])
    return split


class Window(QMainWindow):
    def __init__(self, config_path=None, smoke=False, runtime=None):
        super().__init__()
        self.runtime = runtime
        self.initialized = False
        self.config_path = None if runtime else config_path or client_config_path()
        self.api = Api(self)
        self.setWindowTitle("AITrain · 知识库与练习")
        self.resize(1180, 760)
        self.setMinimumSize(840, 570)
        self.setStyleSheet(STYLE)
        self.kb = LibrarySelector()
        self.kb.setPlaceholderText("选择知识库")
        self.kb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.kb.currentIndexChanged.connect(self.change_kb)
        self.connection = QLabel()
        self.connection.setObjectName("connectionState")
        self.connection_button = button("模型设置", self.open_model_settings, "railAction") if runtime else (
            button("重新连接", self.connect_from_config, "railAction")
        )
        self.tabs = QStackedWidget()
        self.docs = Documents(self)
        self.chat = Chats(self)
        self.practice = Practice(self)
        for page in (self.docs, self.chat, self.practice):
            self.tabs.addWidget(page)

        rail = panel("rail")
        rail.setFixedWidth(198)
        rail_layout = column(rail, (16, 25, 16, 20), 8)
        identity = QWidget()
        identity_layout = column(identity, spacing=1)
        name = QLabel("AITrain")
        name.setObjectName("brandTitle")
        caption = QLabel("知识库工作台")
        caption.setObjectName("brandCaption")
        identity_layout.addWidget(name)
        identity_layout.addWidget(caption)
        brand = row(brand_mark(), identity)
        brand.addStretch()
        rail_layout.addLayout(brand)
        rail_layout.addSpacing(23)
        self.navigation = QButtonGroup(self)
        for index, text, icon in ((1, "知识库问答", "chat"), (0, "文档管理", "documents"),
                                  (2, "智能练习", "practice")):
            control = button(text, variant="rail", icon=icon)
            control.setCheckable(True)
            self.navigation.addButton(control, index)
            rail_layout.addWidget(control)
        self.library_controls = QWidget()
        library_layout = column(self.library_controls, (0, 15, 0, 0), 8)
        context = QLabel("文档所属知识库")
        context.setObjectName("railCaption")
        library_layout.addWidget(context)
        library_layout.addWidget(self.kb)
        library_layout.addWidget(button("新建知识库", self.create_kb, "railAction"))
        rail_layout.addWidget(self.library_controls)
        self.navigation.idToggled.connect(self.select_page)
        self.tabs.currentChanged.connect(lambda index: self.navigation.button(index).setChecked(True))
        self.navigation.button(1).setChecked(True)
        rail_layout.addStretch()
        divider = panel("railDivider")
        divider.setFixedHeight(1)
        rail_layout.addWidget(divider)
        rail_layout.addSpacing(6)
        rail_layout.addWidget(self.connection)
        rail_layout.addWidget(self.connection_button)
        self.set_connection(False)

        content = QWidget()
        content.setObjectName("workspace")
        layout = QHBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(rail)
        layout.addWidget(self.tabs, 1)
        self.setCentralWidget(content)
        status = self.statusBar()
        status.setSizeGripEnabled(False)
        status.messageChanged.connect(lambda message: status.setVisible(bool(message)))
        status.hide()
        if self.runtime:
            self.local_status = QTimer(self, interval=60)
            self.local_status.timeout.connect(self.check_local_runtime)
            QTimer.singleShot(0, self.start_local_runtime)
        elif not smoke:
            QTimer.singleShot(0, self.connect_from_config)

    def select_page(self, index, checked):
        if checked:
            self.tabs.setCurrentIndex(index)
            self.library_controls.setVisible(index == 0)

    def set_connection(self, connected, demo=False):
        if self.runtime:
            title = "本机运行 · 演示" if demo else "本机运行" if connected else "正在启动"
        else:
            title = "演示模式" if demo else "已连接服务器" if connected else "尚未连接服务器"
        self.connection.setText(f"●  {title}")
        self.connection.setProperty("connected", connected)
        self.connection.style().unpolish(self.connection)
        self.connection.style().polish(self.connection)

    def start_local_runtime(self):
        self.connection_button.setEnabled(False)
        self.set_connection(False)
        self.runtime.start()
        self.local_status.start()

    def check_local_runtime(self):
        if not self.runtime.ready:
            if self.runtime.error:
                self.local_status.stop()
                self.connection.setText("●  本机服务异常")
                self.connection_button.setText("重试启动")
                self.connection_button.setEnabled(True)
                self.warn(self.runtime.error)
            return
        address, token = self.runtime.ready
        if (address, token) == (self.api.address, self.api.token):
            return
        self.api.connect_to(address, token)
        self.set_connection(True, self.runtime.models.demo)
        self.connection_button.setText("模型设置")
        self.connection_button.setEnabled(True)
        self.statusBar().clearMessage()
        self.load_kbs()

    def open_model_settings(self):
        if not self.runtime.ready:
            self.start_local_runtime()
            return
        provider, has_key = self.runtime.model_settings()
        dialog = QDialog(self)
        dialog.setWindowTitle("模型设置")
        dialog.setMinimumWidth(430)
        form = QFormLayout(dialog)
        mode = QComboBox()
        mode.addItem("DeepSeek", "openai_compatible")
        mode.addItem("本地演示", "demo")
        mode.setCurrentIndex(mode.findData(provider))
        key = QLineEdit()
        key.setObjectName("apiKey")
        key.setEchoMode(QLineEdit.EchoMode.Password)
        key.setPlaceholderText("已保存，留空时继续使用" if has_key else "输入 DeepSeek API Key")
        clear = QCheckBox("移除已保存的 API Key")
        clear.setVisible(has_key)
        clear.setEnabled(mode.currentData() == "demo")
        mode.currentIndexChanged.connect(lambda: clear.setEnabled(mode.currentData() == "demo"))
        description = label("DeepSeek 模式会将提问和命中的原文片段发送给模型。演示模式可离线试用。", "secondary")
        description.setWordWrap(True)
        error = label("", "context")
        error.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        for title, control in (("模式", mode), ("API Key", key)):
            form.addRow(title, control)
        for control in (clear, description, error, buttons):
            form.addRow(control)

        def apply():
            entered = key.text().strip()
            new_key = "" if clear.isEnabled() and clear.isChecked() else entered or None
            try:
                self.runtime.save_model(mode.currentData(), new_key)
            except ValueError as exc:
                error.setText(str(exc))
                return
            except OSError:
                error.setText("无法保存本机模型设置，请检查数据目录权限。")
                return
            self.set_connection(True, self.runtime.models.demo)
            dialog.accept()

        buttons.accepted.connect(apply)
        buttons.rejected.connect(dialog.reject)
        dialog.exec()
        dialog.deleteLater()

    def connect_from_config(self):
        if not self.connection_button.isEnabled():
            return
        try:
            address, token = load_connection(self.config_path)
        except FileNotFoundError:
            self.warn("找不到 client.toml，文件放在客户端旁后可重新连接。")
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.warn("client.toml 无法读取或配置格式不正确。")
            return

        trial = Api(self)
        trial.connect_to(address, token)
        self.connection_button.setEnabled(False)

        def finish():
            self.connection_button.setEnabled(True)
            trial.network.deleteLater()

        def success(info):
            changed = (address, token) != (self.api.address, self.api.token)
            if changed:
                self.api.connect_to(address, token)
                self.kb.clear()
                self.change_kb()
                self.chat.reset()
                self.practice.reset()
            self.set_connection(True, info.get("demo", False))
            self.statusBar().clearMessage()
            self.load_kbs()
            finish()

        def failure(text):
            self.warn(text)
            finish()

        trial.request("GET", "/health", success, failure)

    def kb_id(self):
        return self.kb.currentData()

    def warn(self, message):
        self.statusBar().showMessage(message, 12000)

    def load_kbs(self, wanted=None):
        wanted = wanted or self.kb_id()

        def populate(data):
            self.kb.blockSignals(True)
            self.kb.clear()
            for entry in data:
                self.kb.addItem(entry["name"], entry["id"])
            index = self.kb.findData(wanted)
            self.kb.setCurrentIndex(max(0, index) if data else -1)
            self.kb.blockSignals(False)
            self.initialized = True
            self.change_kb()
            self.chat.refresh()
            self.practice.refresh()

        self.api.request("GET", "/knowledge-bases", populate, self.warn)

    def create_kb(self):
        if not self.api.address:
            if self.runtime:
                self.start_local_runtime()
            else:
                self.connect_from_config()
            return
        name, ok = QInputDialog.getText(self, "新建知识库", "知识库名称")
        if ok and name.strip():
            self.api.request("POST", "/knowledge-bases",
                             lambda result: self.load_kbs(result["id"]), self.warn, {"name": name})

    def change_kb(self):
        self.docs.refresh(clear=True)


class Documents(QWidget):
    STATES = {
        "queued": ("排队", "#7d5828"), "processing": ("处理中", "#3156aa"),
        "ready": ("可用", "#266347"), "failed": ("失败", "#a23943"),
        "superseded": ("历史版本", MUTED),
        "deleting": ("待清理", "#a23943"),
    }

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.list = QTreeWidget()
        self.list.setObjectName("documentTable")
        self.list.setHeaderLabels(["文件名", "类型", "入库状态"])
        self.list.setRootIsDecorated(False)
        self.list.setIndentation(0)
        self.list.setUniformRowHeights(True)
        self.list.setAlternatingRowColors(True)
        header = self.list.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.detail = label("", "context")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.preview_title = label("文档预览", "sectionTitle")
        self.preview_title.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_title.setWordWrap(True)
        self.preview = DocumentPreview()
        self.page_label = label("", "context")
        self.previous_page = button("上一页", lambda: self.fetch_preview(self.page_number - 1), "quiet")
        self.next_page = button("下一页", lambda: self.fetch_preview(self.page_number + 1), "quiet")
        self.preview_retry = button("重试预览", lambda: self.fetch_preview(self.page_number), "quiet")
        self.preview_retry.hide()
        self.summary = label("请选择知识库", "secondary")
        self.replace_button = button("替换文档", self.replace, "quiet")
        self.retry_button = button("重试入库", self.retry, "quiet")
        self.delete_button = button("删除文档", self.remove, "danger")
        self.upload_button = button("上传文件", self.upload, "primary", "add")
        self.preview_id = None
        self.preview_revision = 0
        self.preview_reply = None
        self.page_number = 1
        self.page_count = 0
        self.removing = set()
        self.list.currentItemChanged.connect(self.show_status)
        layout = column(self, (26, 24, 26, 23), 17)
        layout.addWidget(heading("文档管理", "点击文件查看内容，在预览区管理文档。"))
        table = panel()
        table.setMinimumWidth(220)
        table_layout = column(table, (13, 12, 13, 12), 9)
        tools = row(self.summary)
        tools.addStretch()
        tools.addWidget(button("刷新", self.refresh, "quiet"))
        tools.addWidget(self.upload_button)
        table_layout.addLayout(tools)
        table_layout.addWidget(self.list)
        detail = panel()
        detail.setMinimumWidth(250)
        detail_layout = column(detail, (13, 12, 13, 12), 8)
        detail_layout.addWidget(self.preview_title)
        detail_layout.addWidget(self.detail)
        detail_layout.addWidget(self.preview, 1)
        navigation = row(self.previous_page, self.page_label, self.next_page, self.preview_retry)
        navigation.addStretch()
        detail_layout.addLayout(navigation)
        detail_tools = row(self.replace_button, self.retry_button)
        detail_tools.addStretch()
        detail_tools.addWidget(self.delete_button)
        detail_layout.addLayout(detail_tools)
        split = two_pane(table, detail)
        split.setSizes([380, 600])
        layout.addWidget(split, 1)
        self.timer = QTimer(self, interval=1800)
        self.timer.timeout.connect(self.refresh)
        self.revision = 0
        self.upload_button.setEnabled(False)
        self.show_status()

    def selected_document(self):
        item = self.list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def refresh(self, clear=False):
        self.revision += 1
        revision = self.revision
        kb = self.window.kb_id()
        self.upload_button.setEnabled(bool(kb))
        if clear or not kb:
            self.list.clear()
            self.show_status()
            self.timer.stop()
        if not kb:
            self.summary.setText("请选择知识库")
            return

        def populate(documents):
            if revision != self.revision or kb != self.window.kb_id():
                return
            current = self.selected_document()
            current_id = current["id"] if current else None
            self.list.blockSignals(True)
            self.list.clear()
            active = False
            for doc in documents:
                active |= doc["status"] in {"queued", "processing"}
                state, color = self.STATES[doc["status"]]
                item = QTreeWidgetItem([doc["name"], doc["kind"].upper(), f"●  {state}"])
                item.setData(0, Qt.ItemDataRole.UserRole, doc)
                item.setToolTip(0, doc["name"])
                item.setForeground(2, QBrush(QColor(color)))
                self.list.addTopLevelItem(item)
                if doc["id"] == current_id:
                    self.list.setCurrentItem(item)
            self.list.blockSignals(False)
            ready = sum(doc["status"] == "ready" for doc in documents)
            self.summary.setText(f"{len(documents)} 份文件 · {ready} 份可用" if documents else "暂无文件，可上传资料")
            if active:
                self.timer.start()
            else:
                self.timer.stop()
            self.show_status()

        self.window.api.request("GET", f"/knowledge-bases/{kb}/documents", populate, self.window.warn)

    def show_status(self):
        doc = self.selected_document()
        removing = bool(doc and (doc["id"] in self.removing or doc["status"] == "deleting"))
        self.replace_button.setVisible(bool(doc and doc["status"] == "ready" and not removing))
        self.retry_button.setVisible(bool(doc and doc["status"] == "failed" and not removing))
        self.delete_button.setVisible(bool(doc))
        self.delete_button.setEnabled(bool(doc and doc["id"] not in self.removing))
        if not doc:
            self.preview_title.setText("文档预览")
            self.detail.hide()
            self.reset_preview("选择一个文件", "点击左侧文件，在这里查看内容。")
            return

        state, _ = self.STATES[doc["status"]]
        self.preview_title.setText(doc["name"])
        warnings = doc["warnings"]
        notices = warnings[:2]
        if len(warnings) > len(notices):
            notices.append(f"另有 {len(warnings) - len(notices)} 条解析提示")
        self.detail.setText("\n".join(filter(None, [f"{doc['kind'].upper()} · {state}", doc["error"], *notices])))
        self.detail.show()
        self.delete_button.setText("重试删除" if doc["status"] == "deleting" else "删除文档")
        if removing:
            self.reset_preview("文档正在移除", "如果清理失败，可以点击重试删除。")
        elif doc["id"] != self.preview_id:
            self.page_count = 0
            self.fetch_preview(1)

    def cancel_preview(self):
        self.preview_revision += 1
        if self.preview_reply is not None:
            self.preview_reply.abort()
            self.preview_reply = None

    def reset_preview(self, title, text):
        self.cancel_preview()
        self.preview_id, self.page_number, self.page_count = None, 1, 0
        self.preview_retry.hide()
        self.preview.message(title, text)
        self.show_pagination()

    def show_pagination(self, loading=False):
        visible = self.page_count > 1
        self.page_label.setText(f"{self.page_number} / {self.page_count}")
        for widget in (self.previous_page, self.page_label, self.next_page):
            widget.setVisible(visible)
        self.previous_page.setEnabled(not loading and self.page_number > 1)
        self.next_page.setEnabled(not loading and self.page_number < self.page_count)

    def fetch_preview(self, page_number):
        doc = self.selected_document()
        if not doc or doc["id"] in self.removing or page_number < 1:
            return
        self.cancel_preview()
        revision = self.preview_revision
        self.preview_id = doc["id"]
        self.page_number = page_number
        self.preview_retry.hide()
        self.preview.message("正在加载预览", "")
        self.show_pagination(loading=True)

        def failure(message):
            if revision != self.preview_revision:
                return
            self.preview_reply = None
            self.preview.message("预览未能打开", message)
            self.preview_retry.show()
            self.show_pagination()

        def success(data):
            if revision != self.preview_revision:
                return
            self.preview_reply = None
            try:
                self.preview.show_page(data)
            except ValueError:
                failure("预览图片无法解码，请重试。")
                return
            self.page_number, self.page_count = data["page"], data["pages"]
            self.show_pagination()

        self.preview_reply = self.window.api.request(
            "GET", f"/documents/{doc['id']}/preview?page={page_number}", success, failure,
        )

    def upload(self, replaces=None):
        kb = self.window.kb_id()
        if not kb:
            self.window.warn("请先选择或创建知识库")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择文件", "",
                                             "知识库文档 (*.pdf *.docx *.txt *.md)")
        if path:
            def uploaded(doc):
                self.window.warn(f"{doc['name']} 已提交入库")
                self.refresh()

            def progress(done, total):
                if total > 0:
                    self.window.warn(f"上传中 · {100 * done // total}%")

            target = f"/knowledge-bases/{kb}/documents"
            if replaces:
                target += f"?replaces={replaces}"
            self.window.api.request("POST", target, uploaded,
                                    self.window.warn, upload=path, progress=progress)

    def replace(self):
        doc = self.selected_document()
        if doc and doc["status"] == "ready":
            self.upload(doc["id"])
        else:
            self.window.warn("请选择一份可用的文档作为替换目标")

    def retry(self):
        doc = self.selected_document()
        if doc and doc["status"] == "failed":
            self.window.api.request("POST", f"/documents/{doc['id']}/retry",
                                    lambda _: self.refresh(), self.window.warn)

    def remove(self):
        doc = self.selected_document()
        if not doc or doc["id"] in self.removing:
            return
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle("删除文档")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"删除「{doc['name']}」？")
        dialog.setInformativeText("服务器会移除原文件和检索索引。已生成的问答和练习记录会保留。")
        confirm = dialog.addButton("删除", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is not confirm:
            return

        doc_id = doc["id"]
        self.removing.add(doc_id)
        self.show_status()

        def deleted(_):
            self.removing.discard(doc_id)
            for index in range(self.list.topLevelItemCount()):
                item = self.list.topLevelItem(index)
                if item.data(0, Qt.ItemDataRole.UserRole)["id"] == doc_id:
                    self.list.takeTopLevelItem(index)
                    break
            self.window.warn(f"已删除 {doc['name']}")
            self.refresh()

        def failed(message):
            self.removing.discard(doc_id)
            self.window.warn(message)
            self.refresh()

        self.window.api.request("DELETE", f"/documents/{doc_id}", deleted, failed)


class RecordTitleDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if option.rect.width() > 0:
            option.text = option.fontMetrics.elidedText(option.text, Qt.TextElideMode.ElideRight,
                                                        max(0, option.rect.width() - 45))


def record_list(name):
    view = QListWidget()
    view.setObjectName("chatList")
    view.setAccessibleName(name)
    view.setSpacing(2)
    view.setItemDelegate(RecordTitleDelegate(view))
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return view


def record_menu(view, title, data, description):
    item = add_item(view, title, data)
    item.setToolTip(title)
    item.setSizeHint(QSize(0, 34))
    control = QToolButton()
    control.setObjectName("chatMore")
    control.setIcon(symbol("more", RAIL_ICON))
    control.setIconSize(QSize(18, 18))
    control.setFixedSize(28, 28)
    control.setAccessibleName(f"{title}的{description}")
    control.setToolTip(description)
    control.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    control.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(control)
    menu.setObjectName("chatMenu")
    control.setMenu(menu)
    overlay = QWidget()
    layout = QHBoxLayout(overlay)
    layout.setContentsMargins(0, 0, 4, 0)
    layout.addStretch()
    layout.addWidget(control)
    view.setItemWidget(item, overlay)
    return item, menu


def confirm_removal(parent, title, name, consequence):
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(title)
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText(f"删除「{name}」？")
    dialog.setInformativeText(consequence)
    cancel = dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    confirm = dialog.addButton("删除", QMessageBox.ButtonRole.DestructiveRole)
    dialog.setDefaultButton(cancel)
    dialog.setEscapeButton(cancel)
    dialog.exec()
    confirmed = dialog.clickedButton() is confirm
    dialog.deleteLater()
    return confirmed


class Chats(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.list = record_list("会话列表")
        self.list.currentItemChanged.connect(self.select_chat)
        self.transcript = ConversationView()
        self.transcript.anchorClicked.connect(self.open_source)
        self.displayed = ("", "")
        self.displayed_chat = None
        self.scroll_positions = {}
        self.expanded_sources = {}
        self.active_source = None
        self.entry = SendEditor("输入问题，或继续追问…", "Enter 发送 · Shift+Enter 换行")
        self.entry.setObjectName("chatEntry")
        self.entry.setFixedHeight(60)
        self.entry.textChanged.connect(self.save_draft)
        self.entry.composition_changed.connect(self.update_composer)
        self.info = label("", "context")
        self.info.setWordWrap(True)
        self.title = label("知识库问答", "sectionTitle")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.send_button = button("", self.send, "primary", "send")
        self.send_button.setObjectName("chatSend")
        self.send_button.setAccessibleName("发送问题")
        self.send_button.setFixedSize(36, 36)
        self.send_button.setToolTip(self.entry.shortcuts)
        self.entry.submitted.connect(self.send_button.click)
        self.stop_button = button("停止生成", self.stop, "quiet")
        self.retry_button = button("重试发送", self.retry, "quiet")
        self.earlier_button = button("更早记录", self.load_earlier, "quiet")
        self.latest_button = button("回到底部", self.transcript.jump_to_latest, "quiet")
        self.latest_button.hide()
        self.transcript.latest_visibility_changed.connect(self.show_latest_button)
        self.sessions = {}
        self.drafts = {}
        self.live = {}
        self.deleting = set()
        self.uncertain = {}
        self.history_revisions = {}
        self.older_loaded = set()
        self.loading_earlier = set()
        self.has_earlier = {}
        self.current = None
        self.revision = 0
        self.list_loading = False
        self.creating = False
        self.draw = QTimer(self, interval=45, singleShot=True)
        self.draw.timeout.connect(self.render)
        sidebar = panel("chatSidebar")
        sidebar.setMinimumWidth(154)
        sidebar.setMaximumWidth(260)
        left = column(sidebar, (12, 17, 12, 12), 10)
        self.new_button = button("新建会话", self.create, "quiet")
        self.new_button.setIcon(symbol("add", ACCENT))
        self.new_button.setObjectName("chatNew")
        left.addWidget(self.new_button)
        left.addWidget(label("会话记录", "context"))
        left.addWidget(self.list, 1)

        pane = panel("chatPane")
        right = column(pane, (15, 9, 15, 15), 8)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(self.title, 1)
        toolbar.addWidget(label("全部知识库", "context"))
        toolbar.addWidget(self.earlier_button)
        toolbar.addWidget(self.latest_button)
        header = QWidget()
        header.setFixedHeight(40)
        header.setLayout(toolbar)
        toolbar.setContentsMargins(4, 0, 0, 0)
        right.addWidget(header)

        history = QWidget()
        history.setMaximumWidth(754)
        history_layout = column(history, spacing=8)
        self.empty = label("", "chatEmpty")
        self.empty.setTextFormat(Qt.TextFormat.PlainText)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.body = QStackedWidget()
        self.body.addWidget(self.empty)
        self.body.addWidget(self.transcript)
        history_layout.addWidget(self.body, 1)
        self.composer = composer(self.entry, self.info, self.send_button, self.retry_button, self.stop_button)
        self.composer.setObjectName("chatComposer")
        history_layout.addWidget(self.composer)
        center = QHBoxLayout()
        center.addStretch()
        center.addWidget(history, 1)
        center.addStretch()
        right.addLayout(center, 1)
        layout = column(self, (15, 15, 16, 16))
        split = two_pane(sidebar, pane)
        split.setSizes([190, 730])
        layout.addWidget(split, 1)
        self.render()

    def reset(self):
        self.revision += 1
        self.sessions.clear()
        self.drafts.clear()
        self.live.clear()
        self.deleting.clear()
        self.uncertain.clear()
        self.history_revisions.clear()
        self.older_loaded.clear()
        self.loading_earlier.clear()
        self.has_earlier.clear()
        self.scroll_positions.clear()
        self.expanded_sources.clear()
        self.active_source = None
        self.displayed_chat = None
        self.current = None
        self.list_loading = False
        self.creating = False
        self.list.clear()
        self.entry.clear()
        self.render()

    def refresh(self, wanted=None, focus_entry=False):
        self.revision += 1
        revision = self.revision
        self.list_loading = bool(self.window.kb_id())
        if not self.list_loading:
            self.select_chat()
            return
        wanted = wanted or self.current
        self.render()

        def populate(data):
            if revision != self.revision:
                return
            self.list_loading = False
            self.list.blockSignals(True)
            self.list.clear()
            first = None
            for entry in data:
                item = self.add_chat_item(entry)
                if entry["id"] == wanted:
                    first = item
            self.list.setCurrentRow(0)
            if first:
                self.list.setCurrentItem(first)
            self.list.blockSignals(False)
            self.select_chat()
            if focus_entry and self.current == wanted and self.isVisible():
                self.entry.setFocus()

        def failed(message):
            if revision == self.revision:
                self.list_loading = False
                self.render()
                self.window.warn(message)

        self.window.api.request("GET", "/chats", populate, failed)

    def add_chat_item(self, entry):
        target, title = entry["id"], entry["title"]
        item, menu = record_menu(self.list, title, target, "会话操作")
        rename = menu.addAction("重命名")
        refresh = menu.addAction("刷新记录")
        menu.addSeparator()
        remove = menu.addAction("删除会话")
        rename.triggered.connect(lambda: self.rename(target, title))
        refresh.triggered.connect(lambda: self.load_chat(target))
        remove.triggered.connect(lambda: self.remove(target, title))

        def update_actions():
            busy = target in self.deleting
            rename.setEnabled(not busy)
            refresh.setEnabled(not busy)
            remove.setEnabled(not busy and target not in self.live)

        menu.aboutToShow.connect(update_actions)
        return item

    def create(self):
        kb = self.window.kb_id()
        if not kb or self.creating or self.list_loading:
            return
        titles = {self.list.item(index).text() for index in range(self.list.count())}
        number = next(index for index in range(1, len(titles) + 2) if f"会话 {index}" not in titles)
        self.creating = True
        self.render()

        def created(data):
            self.creating = False
            self.refresh(data["id"], focus_entry=True)

        def failed(message):
            self.creating = False
            self.render()
            self.window.warn(message)

        self.window.api.request("POST", f"/knowledge-bases/{kb}/chats", created, failed,
                                {"title": f"会话 {number}"})

    def rename(self, target, title):
        if target in self.deleting:
            return
        name, ok = QInputDialog.getText(self, "重命名会话", "会话名称", text=title)
        name = name.strip()
        if not ok or not name or name == title:
            return
        if len(name) > 120:
            self.window.warn("会话名称最多 120 字符")
            return

        def renamed(_):
            self.refresh(self.current)

        self.window.api.request("PATCH", f"/chats/{target}", renamed, self.window.warn, {"name": name})

    def remove(self, target, title):
        if target in self.live or target in self.deleting:
            return
        confirmed = confirm_removal(self, "删除会话", title, "这会永久删除此会话及其问答记录。")
        if not confirmed or target in self.live or target in self.deleting:
            return

        self.deleting.add(target)
        self.update_composer()

        def removed(_):
            self.deleting.discard(target)
            self.older_loaded.discard(target)
            self.loading_earlier.discard(target)
            for cache in (self.sessions, self.drafts, self.uncertain, self.history_revisions,
                          self.has_earlier, self.expanded_sources):
                cache.pop(target, None)
            if self.active_source and self.active_source[0] == target:
                self.active_source = None
            for index in range(self.list.count()):
                if self.list.item(index).data(Qt.ItemDataRole.UserRole) == target:
                    self.list.takeItem(index)
                    self.refresh(self.current)
                    break
            self.scroll_positions.pop(target, None)

        def failed(message):
            self.deleting.discard(target)
            self.update_composer()
            self.window.warn(message)

        self.window.api.request("DELETE", f"/chats/{target}", removed, failed)

    def select_chat(self, *_):
        target = selected(self.list)
        if target != self.current:
            self.current = target
            self.entry.blockSignals(True)
            self.entry.setPlainText(self.drafts.get(target, ""))
            self.entry.blockSignals(False)
        self.render()
        self.load_chat()

    def save_draft(self):
        if self.current:
            self.drafts[self.current] = self.entry.toPlainText()
        self.update_composer()

    def update_composer(self):
        target = self.current
        streaming = any(turn["status"] == "streaming" for turn in self.sessions.get(target, []))
        question = self.entry.toPlainText().strip()
        too_long = len(question) > 4000
        busy = target in self.deleting or target in self.live or streaming
        self.send_button.setEnabled(bool(target and not busy and not self.entry.composing and question and not too_long))
        self.info.setText("正在删除会话…" if target in self.deleting else
                          "正在生成回复，可切换到其他会话" if target in self.live else
                          "回复仍在生成，稍后可从会话菜单刷新" if streaming else
                          "发送结果待确认，可重试发送或从会话菜单刷新" if target in self.uncertain else
                          "问题最多 4000 字符" if too_long else
                          self.entry.shortcuts if target and not self.entry.has_input() else "")

    def show_latest_button(self, latest_visible):
        self.latest_button.setVisible(bool(self.current and not latest_visible))

    def load_chat(self, target=None):
        target = target or self.current
        if not target:
            return
        revision = self.history_revisions.get(target, 0) + 1
        self.history_revisions[target] = revision

        def store(data):
            if self.history_revisions.get(target) != revision:
                return
            pending = self.uncertain.get(target)
            if pending and any(turn["request_id"] == pending["request_id"] and turn["status"] != "streaming"
                               for turn in data["turns"]):
                self.uncertain.pop(target, None)
            fresh = data["turns"]
            if target in self.older_loaded and fresh:
                cutoff = (fresh[0]["created_at"], fresh[0]["id"])
                older = [turn for turn in self.sessions.get(target, [])
                         if (turn["created_at"], turn["id"]) < cutoff]
                self.sessions[target] = older + fresh
            else:
                self.sessions[target] = fresh
                self.has_earlier[target] = data["has_more"]
            if self.current == target:
                self.render()

        def failed(message):
            if self.history_revisions.get(target) == revision and target not in self.deleting:
                self.window.warn(message)

        self.window.api.request("GET", f"/chats/{target}", store, failed)

    def load_earlier(self):
        target = self.current
        turns = self.sessions.get(target, [])
        if not turns or target in self.loading_earlier or target in self.deleting:
            return
        self.loading_earlier.add(target)
        self.earlier_button.setEnabled(False)

        def store(data):
            self.loading_earlier.discard(target)
            if target not in self.history_revisions:
                return
            current = self.sessions.get(target, [])
            merged = {turn["id"]: turn for turn in data["turns"] + current}
            self.sessions[target] = sorted(merged.values(), key=lambda turn: (turn["created_at"], turn["id"]))
            self.older_loaded.add(target)
            self.has_earlier[target] = data["has_more"]
            if self.current == target:
                self.render()
                self.transcript.verticalScrollBar().setValue(0)

        def failure(message):
            self.loading_earlier.discard(target)
            if target in self.history_revisions and target not in self.deleting:
                self.window.warn(message)
                self.render()

        self.window.api.request("GET", f"/chats/{target}?before={turns[0]['id']}", store, failure)

    def render(self):
        target = self.current
        pending = self.live.get(target)
        turns = self.sessions.get(target, [])
        expanded = self.expanded_sources.get(target, ())
        active_turn, active_index = None, None
        if self.active_source and self.active_source[0] == target:
            active_turn, active_index = self.active_source[1:]
        content = [message_html(turn["question"], turn["answer"], turn["status"], turn["sources"], turn["error"],
                                turn_id=turn["id"], show_sources=turn["id"] in expanded,
                                active_index=active_index if active_turn == turn["id"] else None)
                   for turn in turns if not pending or turn["request_id"] != pending["payload"]["request_id"]]
        text = f'<div style="font-size:15px;color:{INK};">' + "".join(content) + "</div>" if content else ""
        live = ""
        if pending:
            message = message_html(pending["payload"]["question"], pending["answer"], "streaming")
            live = f'<div style="font-size:15px;color:{INK};">{message}</div>'
        if target:
            empty = "想了解什么？"
        elif self.list_loading:
            empty = "正在加载会话…"
        elif self.window.kb_id():
            empty = "新建会话，开始提问"
        else:
            empty = "先在文档管理中添加资料"
        changed_chat = target != self.displayed_chat
        if changed_chat and self.displayed_chat:
            self.scroll_positions[self.displayed_chat] = self.transcript.position
        displayed = (text, live)
        if changed_chat or displayed != self.displayed:
            position = self.scroll_positions.get(target) if changed_chat else self.transcript.position
            old_text, old_live = self.displayed
            smooth = not changed_chat and bool(live and text == old_text or old_live and not live)
            self.displayed_chat = target
            self.displayed = displayed
            self.transcript.display(text, position, live=live, smooth=smooth)
        self.empty.setText(empty)
        self.body.setCurrentWidget(self.transcript if content or live else self.empty)
        item = self.list.currentItem()
        self.title.setText(item.text() if item else "知识库问答")
        self.title.setToolTip(self.title.text())
        self.new_button.setEnabled(bool(self.window.kb_id() and not self.creating and not self.list_loading))
        self.new_button.setText("正在新建…" if self.creating else "新建会话")
        self.entry.setEnabled(bool(target))
        self.composer.setVisible(bool(target))
        self.update_composer()
        self.stop_button.setVisible(bool(pending))
        self.retry_button.setVisible(bool(target in self.uncertain and not pending and target not in self.deleting))
        self.earlier_button.setVisible(self.has_earlier.get(target, False))
        self.earlier_button.setEnabled(target not in self.loading_earlier and target not in self.deleting)

    def open_source(self, url):
        if url.scheme() != "aitrain-source":
            return
        turn_id, _, action = url.path().partition("/")
        turn = next((turn for turn in self.sessions.get(self.current, []) if turn["id"] == turn_id), None)
        if not turn or not turn["sources"]:
            return
        expanded = self.expanded_sources.setdefault(self.current, set())
        if action == "toggle":
            if turn_id in expanded:
                expanded.remove(turn_id)
            else:
                expanded.add(turn_id)
            if self.active_source and self.active_source[:2] == (self.current, turn_id):
                self.active_source = None
            self.transcript.position = self.transcript.verticalScrollBar().value()
            self.render()
        elif any(str(source["index"]) == action for source in turn["sources"]):
            expanded.add(turn_id)
            self.active_source = (self.current, turn_id, action)
            self.render()
            self.transcript.scrollToAnchor(f"reference-{turn_id}-{action}")

    def send(self):
        if not self.send_button.isEnabled():
            return
        question = self.entry.toPlainText().strip()
        self.entry.clear()
        self.start_stream({"request_id": str(uuid4()), "question": question})
        self.entry.setFocus()

    def retry(self):
        if self.current in self.uncertain and self.current not in self.deleting:
            self.start_stream(self.uncertain[self.current])

    def stop(self):
        state = self.live.get(self.current)
        if state and state.get("reply"):
            state["reply"].abort()

    def start_stream(self, payload):
        target = self.current
        if target in self.live:
            return
        pending = {"payload": payload, "answer": ""}
        self.live[target] = pending
        self.render()

        def consume(kind, data):
            if kind == "delta":
                pending["answer"] += data["text"]
                if target == self.current and not self.draw.isActive():
                    self.draw.start()
            elif kind == "done":
                saved = data["turn"]
                self.history_revisions[target] = self.history_revisions.get(target, 0) + 1
                turns = self.sessions.setdefault(target, [])
                turns[:] = [turn for turn in turns if turn["id"] != saved["id"]] + [saved]
                turns.sort(key=lambda turn: (turn["created_at"], turn["id"]))
                self.uncertain.pop(target, None)
                if saved["status"] == "failed":
                    self.drafts.setdefault(target, "")
                    if not self.drafts[target]:
                        self.drafts[target] = saved["question"]
                        if self.current == target:
                            self.entry.setPlainText(saved["question"])

        def success(_):
            self.live.pop(target, None)
            if target == self.current:
                self.render()

        def failure(message):
            self.live.pop(target, None)
            self.uncertain[target] = payload
            self.window.warn(message)
            if target == self.current:
                self.render()
                QTimer.singleShot(350, self.load_chat)

        pending["reply"] = self.window.api.request(
            "POST", f"/chats/{target}/messages?scope=all", success, failure, payload, stream=consume
        )


class Practice(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.list = record_list("练习记录")
        self.prompt = label("", "body")
        self.detail = label("", "body")
        for text in (self.prompt, self.detail):
            text.setTextFormat(Qt.TextFormat.RichText)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            text.setWordWrap(True)
        self.answer = SendEditor("输入你的回答", "Enter 提交 · Shift+Enter 换行")
        self.answer.setFixedHeight(76)
        self.answer_hint = label("", "context")
        self.answer_hint.setWordWrap(True)
        self.topic = QLineEdit()
        self.topic.setPlaceholderText("练习主题（选填）")
        self.topic.setAccessibleName("练习主题")
        self.topic.setMaxLength(300)
        self.topic.setMaximumWidth(230)
        self.status = label("", "context")
        self.status.setWordWrap(True)
        self.empty_history = label("暂无练习记录", "context")
        self.empty_history.setWordWrap(True)
        self.empty_prompt = label("", "context")
        self.empty_prompt.setWordWrap(True)
        self.session = None
        self.question = None
        self.drafts = {}
        self.deleting = set()
        self.history_loading = False
        self.revision = 0
        self.view = 0
        self.busy = False
        self.next = button("开始练习", self.next_question, "primary")
        self.submit_button = button("提交评分", self.submit, "primary")
        self.submit_button.setToolTip(self.answer.shortcuts)
        self.answer.submitted.connect(self.submit_button.click)
        self.list.currentItemChanged.connect(self.open_session)
        self.topic.textChanged.connect(self.update_controls)
        self.topic.returnPressed.connect(self.next.click)
        self.answer.textChanged.connect(self.save_draft)
        self.answer.composition_changed.connect(self.update_controls)

        side = panel("chatSidebar")
        side.setMinimumWidth(154)
        side.setMaximumWidth(260)
        left = column(side, (12, 17, 12, 12), 10)
        left.addWidget(label("练习记录", "sectionTitle"))
        left.addWidget(self.empty_history)
        left.addWidget(self.list, 1)
        pane = QWidget()
        right = column(pane, spacing=10)
        question_panel = panel("chatPane")
        question_area = column(question_panel, (15, 12, 15, 15), 12)
        question_header = row(label("智能练习", "sectionTitle"))
        question_header.addStretch()
        question_header.addWidget(self.topic, 1)
        question_header.addWidget(self.next)
        question_area.addLayout(question_header)

        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("practiceScroll")
        viewport = QWidget()
        viewport.setObjectName("practiceCanvas")
        center = QHBoxLayout(viewport)
        center.setContentsMargins(4, 6, 4, 6)
        center.addStretch()
        content = QWidget()
        content.setMaximumWidth(754)
        center.addWidget(content, 1)
        center.addStretch()
        self.scroll.setWidget(viewport)
        question_area.addWidget(self.scroll, 1)
        right.addWidget(question_panel, 1)
        work = column(content, spacing=12)
        work.addWidget(self.status)
        work.addWidget(self.empty_prompt)
        self.question_box = panel("softSurface")
        question_layout = column(self.question_box, (14, 12, 14, 10), 5)
        question_layout.addWidget(label("题目", "context"))
        question_layout.addWidget(self.prompt)
        work.addWidget(self.question_box)
        self.answer_box = composer(self.answer, self.answer_hint, self.submit_button)
        self.answer_box.setObjectName("chatComposer")
        self.answer_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        right.addWidget(self.answer_box)
        work.addWidget(self.detail)
        work.addStretch()
        layout = column(self, (15, 15, 16, 16))
        split = two_pane(side, pane)
        split.setSizes([190, 730])
        layout.addWidget(split, 1)
        self.status.hide()
        self.show_question(None)

    def reset(self):
        self.revision += 1
        self.view += 1
        self.list.blockSignals(True)
        self.list.clear()
        self.list.blockSignals(False)
        self.drafts.clear()
        self.deleting.clear()
        self.history_loading = False
        self.open_session()

    def refresh(self):
        self.revision += 1
        revision = self.revision
        if not self.window.kb_id():
            self.update_controls()
            return
        self.history_loading = True
        self.update_controls()

        def populate(data):
            if revision != self.revision:
                return
            self.history_loading = False
            wanted = self.session["id"] if self.session else None
            self.list.blockSignals(True)
            self.list.clear()
            for entry in data:
                item = self.add_practice_item(entry)
                if entry["id"] == wanted:
                    self.list.setCurrentItem(item)
            if self.list.currentItem() is None:
                self.list.setCurrentRow(0)
            self.list.blockSignals(False)
            current = selected(self.list)
            if (current["id"] if current else None) != wanted:
                self.open_session()
            else:
                self.update_controls()

        def failed(message):
            if revision == self.revision:
                self.history_loading = False
                self.update_controls()
                self.window.warn(message)

        self.window.api.request("GET", "/practice-sessions", populate, failed)

    def add_practice_item(self, entry):
        title = entry["topic"] or "综合练习"
        target = entry["id"]
        item, menu = record_menu(self.list, title, entry, "练习操作")
        remove = menu.addAction("删除练习")
        remove.triggered.connect(lambda: self.remove(target, title))
        menu.aboutToShow.connect(lambda: remove.setEnabled(not self.removal_blocked(target)))
        return item

    def removal_blocked(self, target):
        return target in self.deleting or bool(self.session and self.session["id"] == target and self.busy)

    def remove(self, target, title):
        if self.removal_blocked(target):
            return
        confirmed = confirm_removal(self, "删除练习", title, "此练习的题目、作答和评分记录将永久删除。")
        if not confirmed or self.removal_blocked(target):
            return
        self.deleting.add(target)
        self.update_controls()

        def removed(_):
            self.deleting.discard(target)
            self.drafts.pop(target, None)
            for index in range(self.list.count()):
                if self.list.item(index).data(Qt.ItemDataRole.UserRole)["id"] == target:
                    self.list.takeItem(index)
                    break
            self.refresh()

        def failed(message):
            self.deleting.discard(target)
            self.update_controls()
            self.window.warn(message)

        self.window.api.request("DELETE", f"/practice-sessions/{target}", removed, failed)

    def open_session(self, *_):
        self.view += 1
        view = self.view
        self.session = selected(self.list)
        self.topic.setText(self.session["topic"] if self.session else "")
        self.set_status("正在打开练习…" if self.session else "", busy=bool(self.session))
        self.show_question(None)
        if not self.session:
            return

        def show(data):
            if view == self.view:
                self.set_status("")
                self.show_question(data["questions"][0] if data["questions"] else None)

        def failed(message):
            if view == self.view:
                self.set_status(message)

        self.window.api.request("GET", f"/practice-sessions/{self.session['id']}", show, failed)

    def save_draft(self):
        if self.session and self.question and not self.question.get("attempt"):
            drafts = self.drafts.setdefault(self.session["id"], {})
            drafts[self.question["id"]] = self.answer.toPlainText()
        self.update_controls()

    def same_topic(self):
        return bool(self.session and self.session["topic"] == self.topic.text().strip())

    def update_controls(self):
        has_kb = bool(self.window.kb_id())
        attempted = bool(self.question and self.question.get("attempt"))
        same = self.same_topic()
        deleting = bool(self.session and self.session["id"] in self.deleting)
        blocked = self.busy or deleting
        self.topic.setEnabled(has_kb and not blocked)
        self.answer.setEnabled(self.question is not None)
        self.answer.setReadOnly(blocked or attempted)
        can_answer = bool(self.question and not blocked and not attempted)
        answer = self.answer.toPlainText().strip()
        too_long = len(answer) > 6000
        self.submit_button.setEnabled(bool(can_answer and not self.answer.composing
                                           and answer and not too_long))
        self.answer_box.setVisible(self.question is not None)
        self.submit_button.setVisible(not attempted)
        self.answer_hint.setText("你的回答已提交" if attempted else
                                 "回答最多 6000 字符" if can_answer and too_long else
                                 self.answer.shortcuts if can_answer and not self.answer.has_input() else "")
        self.next.setText("按主题出题" if self.question and not same else
                          "生成下一题" if self.question else "开始练习")
        waiting = bool(same and self.question and not attempted)
        self.next.setToolTip("请先提交当前题目的答案" if waiting else "从全部知识库出题")
        self.next.setEnabled(has_kb and not blocked and not self.history_loading and not waiting)
        self.empty_history.setText("正在加载…" if self.history_loading else "暂无练习记录")
        self.empty_history.setVisible(self.list.count() == 0)
        self.empty_prompt.setText("从全部知识库出题。可填写主题，或直接开始综合练习。" if has_kb else
                                  "先在文档管理中添加资料，再开始练习。")
        self.empty_prompt.setVisible(self.question is None and not blocked)

    def set_status(self, message, busy=False):
        self.busy = busy
        self.status.setText(message)
        self.status.setVisible(bool(message))
        self.update_controls()

    def show_question(self, question):
        self.question = question
        attempt = question.get("attempt") if question else None
        drafts = self.drafts.get(self.session["id"], {}) if self.session else {}
        self.answer.blockSignals(True)
        self.answer.setPlainText(attempt["answer"] if attempt else
                                 drafts.get(question["id"], "") if question else "")
        self.answer.blockSignals(False)
        self.prompt.setText(paragraphs(question["prompt"]) if question else "")
        self.question_box.setVisible(question is not None)
        self.detail.setText(self.result_html(attempt) if attempt else "")
        self.detail.setVisible(bool(attempt))
        self.scroll.verticalScrollBar().setValue(0)
        self.update_controls()

    def next_question(self):
        if not self.next.isEnabled():
            return
        view = self.view
        self.set_status("正在从知识库出题…", busy=True)

        def generated(question):
            if view == self.view:
                self.set_status("")
                self.show_question(question)
                self.answer.setFocus()

        def started(data):
            if view != self.view:
                self.refresh()
                return
            self.session = data["practice"]
            self.list.blockSignals(True)
            for i in range(self.list.count()):
                item = self.list.item(i)
                if item.data(Qt.ItemDataRole.UserRole)["id"] == self.session["id"]:
                    break
            else:
                item = self.add_practice_item(self.session)
            self.list.setCurrentItem(item)
            self.list.blockSignals(False)
            generated(data["question"])

        def failed(message):
            if view == self.view:
                self.set_status(message)

        if self.same_topic():
            self.window.api.request("POST", f"/practice-sessions/{self.session['id']}/questions?scope=all",
                                    generated, failed)
        else:
            kb = self.window.kb_id()
            self.window.api.request("POST", f"/knowledge-bases/{kb}/practice-sessions/start?scope=all",
                                    started, failed, {"topic": self.topic.text().strip()})

    def submit(self):
        if not self.submit_button.isEnabled():
            return
        question = self.question
        target = self.session["id"] if self.session else None
        view = self.view
        answer = self.answer.toPlainText().strip()
        self.set_status("正在评分…", busy=True)

        def graded(attempt):
            self.drafts.get(target, {}).pop(question["id"], None)
            if view == self.view:
                self.set_status("")
                self.show_question({**question, "attempt": attempt})

        def failed(message):
            if view == self.view:
                self.set_status(message)

        self.window.api.request("POST", f"/questions/{question['id']}/attempts", graded, failed, {"answer": answer})

    def result_html(self, attempt):
        result = attempt["result"]
        status = {"met": "已覆盖", "missing": "未覆盖", "contradicted": "与资料冲突", "uncertain": "无法判断"}
        points = "".join(
            f'<p style="font-size:14px;"><b>{escape(item["point"])}</b> · {status[item["status"]]}'
            f'<br><span style="color:{MUTED};">{escape(item["feedback"])}</span></p>' for item in result["items"]
        )
        return ('<table width="100%" cellpadding="12" cellspacing="0">'
                f'<tr><td bgcolor="{TINT}"><b>判分结果　·　{escape(result["verdict"])}</b></td></tr></table>'
                f'{points}<p><b>参考答案</b></p>{paragraphs(result["reference"])}{source_cards(result["sources"])}')
