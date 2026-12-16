import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QContextMenuEvent, QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

from aitrain.desktop.document_preview import DocumentPreview
from aitrain.desktop.input_widgets import ConversationView, SendEditor
from aitrain.desktop.net import EventReader, normalize_url
from aitrain.desktop.theme import QUESTION_BUBBLE, markdown_html, message_html
from aitrain.desktop.window import Window
from aitrain.server.config import ModelSettings


def test_fragmented_sse_frames_preserve_chinese_and_ignore_keepalives():
    reader = EventReader()
    raw = 'event: delta\ndata: {"text": "年假"}\n\n: keepalive\n\nevent: done\ndata: {}\n\n'.encode()
    results = []
    for byte in raw:
        results.extend(reader.feed(bytes([byte])))
    assert results == [("delta", {"text": "年假"}), ("done", {})]


def test_local_development_address():
    assert normalize_url(" http://127.0.0.1:8000/ ") == "http://127.0.0.1:8000"


def test_remote_generation_can_reuse_local_index():
    model = ModelSettings(provider="openai_compatible", embedding_provider="local_hash",
                          generation_url="https://api.deepseek.com/chat/completions",
                          generation_model="deepseek-flash", embedding_url="", embedding_model="",
                          embedding_dimensions=96, timeout_seconds=20)
    assert model.uses_local_embedding
    assert model.embedding_profile == "demo:::96"


@pytest.fixture
def qt(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


def test_send_editor_shortcuts_and_input_method_composition(qt):
    editor = SendEditor("输入问题…", "Enter 发送 · Shift+Enter 换行")
    sent = []
    editor.submitted.connect(lambda: sent.append(editor.toPlainText()))
    editor.show()
    QTest.keyClicks(editor, "first")
    QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClicks(editor, "second")
    assert editor.toPlainText() == "first\nsecond"
    assert not sent
    QTest.keyClick(editor, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    assert sent == ["first\nsecond"]

    editor.clear()
    assert editor.placeholderText() == "输入问题…"
    qt.sendEvent(editor, QInputMethodEvent("zhong", []))
    assert editor.has_input()
    assert editor.placeholderText() == ""
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert len(sent) == 1
    assert editor.toPlainText() == ""
    qt.sendEvent(editor, QInputMethodEvent())
    assert not editor.has_input()
    assert editor.placeholderText() == "输入问题…"

    qt.sendEvent(editor, QInputMethodEvent("zhong", []))
    commit = QInputMethodEvent()
    commit.setCommitString("中")
    qt.sendEvent(editor, commit)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert sent[-1] == "中"
    editor.close()


def test_new_chat_opens_editor_and_keeps_hints_out_of_the_way(qt, monkeypatch):
    window = Window(smoke=True)
    requests = []
    monkeypatch.setattr(window.api, "request", lambda *args: requests.append(args))
    window.show()
    window.kb.blockSignals(True)
    window.kb.addItem("示例知识库", "library")
    window.kb.setCurrentIndex(0)
    window.kb.blockSignals(False)
    chat = window.chat
    chat.refresh()
    assert not chat.new_button.isEnabled()
    initial = [{"id": "existing", "title": "会话 1"}]
    requests.pop(0)[2](initial)
    requests.pop(0)[2]({"turns": [], "has_more": False})
    chat.new_button.click()
    chat.new_button.click()
    assert len(requests) == 1
    request = requests.pop(0)
    assert request[0] == "POST"
    assert request[4] == {"title": "会话 2"}
    created = {"id": "created", "title": "会话 2"}
    request[2](created)
    requests.pop(0)[2]([created, *initial])
    requests.pop(0)[2]({"turns": [], "has_more": False})
    assert chat.current == "created"
    assert window.focusWidget() is chat.entry
    assert chat.info.text() == chat.entry.shortcuts

    qt.sendEvent(chat.entry, QInputMethodEvent("aixs", []))
    assert chat.info.text() == ""
    assert not chat.send_button.isEnabled()
    commit = QInputMethodEvent()
    commit.setCommitString("啊显示")
    qt.sendEvent(chat.entry, commit)
    assert chat.info.text() == ""
    assert chat.send_button.isEnabled()
    chat.entry.setPlainText("问" * 4001)
    assert "4000" in chat.info.text()
    assert not chat.send_button.isEnabled()
    chat.entry.clear()
    assert chat.info.text() == chat.entry.shortcuts
    window.close()


def test_chat_markdown_and_clickable_references(qt):
    window = Window(smoke=True)
    chat = window.chat
    chat.current = "chat"
    table = "章节 | 标题 | 主要内容\n" + "\n".join(f"{i} | 制度 {i} | 操作说明" for i in range(50))
    sources = [{"index": 1, "document": "第一份制度.docx", "location": "第一节", "excerpt": table},
               {"index": 2, "document": "第二份制度.md", "location": "第二节", "excerpt": "**完整原文的末尾。**"}]
    answer = ("### 申请步骤\n\n1. **填写表单**\n2. 提交审批 [1][2]\n\n"
              "| 项目 | 要求 |\n| --- | --- |\n| 时间 | 三天 |\n\n"
              "```python\nprint([1])\n```\n\n![示例](file:///tmp/example.png)")
    chat.sessions["chat"] = [{"id": "turn", "request_id": "request", "question": "如何申请？", "answer": answer,
                              "status": "completed", "sources": sources, "error": ""}]
    window.show()
    chat.render()
    qt.processEvents()
    formatted = chat.transcript.toHtml()
    assert "<h3" in formatted and "<ol" in formatted and "<pre" in formatted
    assert "三天" in formatted and "print([1])" in formatted and "<img" not in formatted
    assert "###" not in chat.transcript.toPlainText()
    assert "查看引用" in formatted and "第二份制度" not in formatted
    assert formatted.count('href="aitrain-source:turn/1"') == 1
    assert 'href="aitrain-source:turn/2"' in formatted and "vertical-align:super" in formatted

    chat.transcript.anchorClicked.emit(QUrl("aitrain-source:turn/toggle"))
    assert "第一份制度" in chat.transcript.toPlainText()
    assert "章节 | 标题 | 主要内容" not in chat.transcript.toPlainText()
    assert "制度 49" in chat.transcript.toPlainText()
    chat.transcript.anchorClicked.emit(QUrl("aitrain-source:turn/toggle"))
    assert "第一份制度" not in chat.transcript.toPlainText()

    chat.transcript.anchorClicked.emit(QUrl("aitrain-source:turn/2"))
    qt.processEvents()
    assert chat.expanded_sources["chat"] == {"turn"}
    reference = chat.transcript.document().find("第二份制度")
    assert not reference.isNull()
    assert 0 <= chat.transcript.cursorRect(reference).top() < chat.transcript.viewport().height()
    assert "完整原文的末尾" in chat.transcript.toPlainText()
    window.close()


def test_markdown_repairs_separatorless_tables_without_changing_code(qt):
    text = ("### 漏项\n\n# | 漏项 | 后果 | 防范动作\n1 | 漏填申请 | 延迟 | 提交前核对\n"
            "2 | 人员缺失 | 待办未发出 | \n\n"
            "| 项目 | 状态 |\n| --- | --- |\n| 入职 | 完成 |\n\n"
            "```sh\ncat log | sort | uniq\ncat log | cut | tail\n```")
    rendered = markdown_html(text)
    assert rendered.count("<table") == 2
    assert "防范动作" in rendered and "待办未发出" in rendered
    assert "# | 漏项" not in rendered and "| --- | --- |" not in rendered
    assert "<pre" in rendered and "cat log | sort | uniq" in rendered and "cat log | cut | tail" in rendered


def test_chat_three_dot_menu_targets_its_row_without_selecting_it(qt, monkeypatch):
    window = Window(smoke=True)
    chat = window.chat
    window.show()
    current = chat.add_chat_item({"id": "selected", "title": "当前会话"})
    other = chat.add_chat_item({"id": "other", "title": "其他会话"})
    refreshed = []
    monkeypatch.setattr(chat, "load_chat", lambda target=None: refreshed.append(target))
    chat.list.setCurrentItem(current)
    qt.processEvents()
    control = chat.list.itemWidget(other).findChild(QToolButton)
    menu_opened = []
    menu = control.menu()
    menu.aboutToShow.connect(lambda: menu_opened.append(True))
    QTest.mouseClick(control, Qt.MouseButton.LeftButton)
    assert menu_opened == [True]
    next(action for action in menu.actions() if action.text() == "刷新记录").trigger()
    menu.close()
    assert chat.current == "selected"
    assert refreshed[-1] == "other"
    window.close()


def test_practice_only_shows_editing_hints_while_awaiting_an_answer(qt):
    window = Window(smoke=True)
    practice = window.practice
    assert practice.answer_box.isHidden()
    question = {"id": "question", "prompt": "如何申请休假？"}
    practice.show_question(question)
    assert not practice.answer_box.isHidden()
    assert practice.answer_hint.text() == practice.answer.shortcuts
    practice.answer.setPlainText("提交申请")
    assert practice.answer_hint.text() == ""
    assert practice.submit_button.isEnabled()
    practice.show_question({**question, "attempt": {"answer": "提交申请", "result": {
        "verdict": "正确", "items": [], "reference": "提交申请", "sources": [],
    }}})
    assert practice.answer_hint.text() == "你的回答已提交"
    assert practice.answer.isReadOnly()
    assert practice.submit_button.isHidden()
    window.close()


def test_practice_composer_stays_at_bottom_when_feedback_scrolls(qt):
    window = Window(smoke=True)
    practice = window.practice
    window.navigation.button(2).setChecked(True)
    window.show()
    question = {"id": "question", "prompt": "如何申请休假？"}
    practice.show_question(question)
    qt.processEvents()

    def check_position():
        footer = practice.answer_box.mapTo(practice, practice.answer_box.rect().bottomLeft())
        assert practice.height() - footer.y() <= 24

    check_position()
    window.resize(840, 570)
    practice.show_question({**question, "attempt": {"answer": "提交申请", "result": {
        "verdict": "正确", "items": [], "reference": "\n".join(["参考步骤：提交申请。"] * 60), "sources": [],
    }}})
    qt.processEvents()
    scroll = practice.scroll.verticalScrollBar()
    assert scroll.maximum() > 0
    check_position()
    scroll.setValue(scroll.maximum())
    check_position()
    window.close()


def test_document_preview_renders_word_cells_and_markdown(qt):
    preview = DocumentPreview()
    preview.show_page({"format": "docx", "blocks": [{"location": "第 1 段",
                      "rows": [["标题", "主要内容"], ["申请 | 审批", "<示例>\n下一行"]]}]})
    table = preview.text.document().rootFrame().childFrames()[0]
    assert (table.rows(), table.columns()) == (2, 2)
    assert "申请 | 审批" in preview.text.toPlainText()
    assert "<示例>" in preview.text.toPlainText()
    preview.show_page({"format": "md", "blocks": [{"location": "第 1 行", "text": "## 文档标题\n\n**重点**"}]})
    assert "<h2" in preview.text.toHtml()
    assert "**重点**" not in preview.text.toPlainText()


def test_transcript_follows_bottom_and_preserves_history_position(qt):
    view = ConversationView()
    view.resize(460, 260)
    view.show()
    qt.processEvents()

    def content(lines):
        return "<p>一段流式输出的内容。</p>" * lines

    view.display(content(50), view.position)
    qt.processEvents()
    scroll = view.verticalScrollBar()
    first_bottom = scroll.maximum()
    assert scroll.value() == first_bottom > 0

    view.display(content(80), view.position)
    qt.processEvents()
    assert scroll.value() == scroll.maximum() > first_bottom
    reading = scroll.maximum() // 3
    scroll.setValue(reading)
    assert view.position == reading
    view.display(content(120), view.position)
    qt.processEvents()
    assert scroll.value() == reading
    assert not view.is_latest_visible()

    view.jump_to_latest()
    resumed_bottom = scroll.maximum()
    assert scroll.value() == resumed_bottom
    view.display(content(150), view.position)
    qt.processEvents()
    assert scroll.value() == scroll.maximum() > resumed_bottom
    view.resize(300, 160)
    qt.processEvents()
    assert view.position is None
    assert scroll.value() == scroll.maximum()
    view.close()


def test_stream_updates_only_live_reply_and_eases_scroll_at_bottom(qt):
    view = ConversationView()
    view.resize(460, 260)
    view.show()
    history = message_html("历史问题", "保留这段历史。\n\n" * 25, "completed")
    view.display(history, None)
    qt.processEvents()
    scroll = view.verticalScrollBar()
    bottom = scroll.maximum()
    history_frame = view.document().rootFrame().childFrames()[0]

    def reply(lines):
        return message_html("新的问题", "逐步生成。\n\n" * lines, "streaming")

    view.display(history, view.position, live=reply(5), smooth=True)
    assert scroll.value() == bottom < scroll.maximum()
    view.follow.setCurrentTime(view.follow.duration() // 2)
    assert bottom < scroll.value() < scroll.maximum()
    interpolated = scroll.value()

    view.display(history, view.position, live=reply(12), smooth=True)
    assert scroll.value() == interpolated < scroll.maximum()
    assert view.document().rootFrame().childFrames()[0] is history_frame
    assert view.toPlainText().count("新的问题") == 1
    view.follow.setCurrentTime(view.follow.duration())
    assert scroll.value() == scroll.maximum()

    view.display(history, view.position, live=reply(20), smooth=True)
    reading = scroll.maximum() // 3
    scroll.setValue(reading)
    view.display(history, view.position, live=reply(30), smooth=True)
    assert scroll.value() == reading
    assert view.position == reading
    view.jump_to_latest()
    assert scroll.value() == scroll.maximum()

    finished = history + message_html("新的问题", "逐步生成。\n\n" * 30, "completed")
    view.display(finished, view.position, smooth=True)
    assert view.live_frame is None
    assert view.toPlainText().count("新的问题") == 1
    view.close()


def test_transcript_context_menu_copies_the_clicked_message_in_chinese(qt):
    view = ConversationView()
    view.resize(650, 650)
    view.show()
    first = message_html("另一条问题", "另一条回复。", "completed")
    question = "多行问题的第一句。\n继续追问。"
    answer = "第一段答复。\n\n- **中间要点**\n- 最后一条要点。"
    view.display(first + message_html(question, answer, "completed"), None)
    qt.processEvents()

    def show_menu(text):
        cursor = view.document().find(text)
        assert not cursor.isNull()
        view.setTextCursor(cursor)
        viewport = view.viewport()
        point = view.cursorRect(cursor).center()
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, viewport.mapToGlobal(point))
        qt.sendEvent(viewport, event)
        menu = qt.activePopupWidget()
        assert isinstance(menu, QMenu)
        return menu

    menu = show_menu("继续追问")
    assert [action.text() for action in menu.actions() if not action.isSeparator()] == [
        "复制整条提问", "复制所选文字", "全选",
    ]
    menu.actions()[0].trigger()
    assert qt.clipboard().text() == question
    menu.close()

    menu = show_menu("间要")
    assert menu.actions()[0].text() == "复制整条回复"
    menu.actions()[0].trigger()
    assert qt.clipboard().text() == "第一段答复。\n中间要点\n最后一条要点。"
    assert "<ul" in qt.clipboard().mimeData().html()
    menu.actions()[1].trigger()
    assert qt.clipboard().text() == "间要"
    menu.close()

    live = message_html("新一条问题", "这是正在生成的回复。", "streaming")
    view.display(first, None, live=live)
    qt.processEvents()
    menu = show_menu("正在生成的回复")
    assert menu.actions()[0].text() == "复制整条回复"
    view.display(first, None, live=message_html("新一条问题", "这是正在生成的回复。后续内容。", "streaming"))
    menu.actions()[0].trigger()
    assert qt.clipboard().text() == "这是正在生成的回复。"
    menu.close()
    view.close()
    qt.clipboard().clear()


def test_question_bubbles_fit_short_messages_and_wrap_long_ones(qt):
    view = ConversationView()
    view.resize(650, 700)
    view.show()
    history = message_html("转正流程", "示例回答。", "completed")
    live = message_html("请详细说明办理流程。" * 14, "正在回答。", "streaming")
    view.display(history, 0, live=live)
    qt.processEvents()

    def question_rects():
        return [rect for _, color, rect in view.message_bubbles() if color == QUESTION_BUBBLE]

    short, long = question_rects()
    assert short.width() < 130 and short.height() < 60
    assert long.width() <= view.viewport().width() * 0.72
    assert long.height() > short.height()
    assert abs(short.right() - long.right()) < 2

    view.resize(360, 700)
    qt.processEvents()
    narrow_short, narrow_long = question_rects()
    assert narrow_short.width() == short.width()
    assert narrow_long.width() < long.width()
    assert narrow_long.height() > long.height()
    assert abs(narrow_short.right() - narrow_long.right()) < 2
    view.close()


def test_navigation_tracks_keyboard_selection(qt):
    window = Window(smoke=True)
    assert window.tabs.currentWidget() is window.chat
    window.navigation.button(2).setChecked(True)
    assert window.tabs.currentWidget() is window.practice
    window.close()
