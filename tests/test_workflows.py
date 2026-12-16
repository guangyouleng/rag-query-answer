import asyncio
import json
import os
import socket
from threading import Thread
import time
from base64 import b64decode
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from aitrain.server.api import create_app
from aitrain.server.chat import reserve, stream_turn
from aitrain.server.config import Settings
from aitrain.server.documents import process_one
from aitrain.server.models import Models
from aitrain.server.store import Attempt, Question, Turn, database


class FakeModels:
    demo = False

    def __init__(self, settings):
        self.embed_model = Models(settings)
        self.rewrites = []
        self.answer_requests = []
        self.fail = False
        self.delay = 0

    async def embed(self, texts):
        return [self.embed_model.demo_vector(text, 96) for text in texts]

    async def complete(self, messages):
        self.rewrites.append(messages)
        return "年度休假 注册年假 申请流程"

    async def stream(self, messages):
        self.answer_requests.append(messages)
        yield "请先提交"
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("simulated broken stream")
        yield "年假申请。[1]"

    async def structured(self, template, data):
        if "previous" in data:
            return {"prompt": "申请年假的第一步是什么？", "reference": "提交年假申请",
                    "rubric": ["提交年假申请", "至少提前三天"], "source": data["sources"][0]["index"]}
        return {"items": [{"status": "met", "feedback": "提到提交申请"},
                          {"status": "missing", "feedback": "未提到提前三天"}]}


@pytest.fixture
def system(tmp_path):
    root = Path(__file__).resolve().parents[1]
    import tomllib

    data = tomllib.loads((root / "server.example.toml").read_text())
    data["server"]["storage_dir"] = tmp_path / "docs"
    data["server"]["prompt_dir"] = root / "aitrain/server/prompts"
    settings = Settings.model_validate(data)
    sessions = database(f"sqlite:///{tmp_path / 'test.sqlite3'}")
    models = FakeModels(settings.model)
    app = create_app(settings, sessions, models, token="test-token")
    with TestClient(app, base_url="http://testserver/api/v1",
                    headers={"Authorization": "Bearer test-token"}) as client:
        kb_id = client.post("knowledge-bases", json={"name": "制度库"}).json()["id"]
        upload = client.post(f"knowledge-bases/{kb_id}/documents", files={
            "file": ("guide.txt", "年度休假：申请人至少提前三天提交年假申请。".encode()),
        })
        assert upload.status_code == 202
        assert asyncio.run(process_one(sessions, settings, models))
        assert client.get(f"documents/{upload.json()['id']}").json()["status"] == "ready"
        yield client, kb_id, settings, sessions, models


def create_chat(client, kb_id, name):
    response = client.post(f"knowledge-bases/{kb_id}/chats", json={"title": name})
    assert response.status_code == 201
    return response.json()["id"]


def send(client, chat_id, question, request_id=None, *, scope="library"):
    response = client.post(f"chats/{chat_id}/messages",
                           params={"scope": scope},
                           json={"request_id": request_id or str(uuid4()), "question": question})
    assert response.status_code == 200, response.text
    frames = [frame.splitlines() for frame in response.text.split("\n\n") if frame]
    return [(frame[0][7:], json.loads(frame[1][6:])) for frame in frames]


def test_multi_turn_context_is_scoped_and_replay_is_idempotent(system):
    client, kb_id, _, _, models = system
    alpha = create_chat(client, kb_id, "A")
    beta = create_chat(client, kb_id, "B")
    request_id = str(uuid4())
    first = send(client, alpha, "如何提交年假申请？", request_id)
    assert [name for name, _ in first] == ["start", "delta", "delta", "done"]
    assert first[-1][1]["turn"]["sources"][0]["document"] == "guide.txt"
    replay = send(client, alpha, "如何提交年假申请？", request_id)
    assert replay[-1][1] == first[-1][1]
    assert len(models.answer_requests) == 1
    follow = send(client, alpha, "需要提前多久？")
    assert follow[-1][1]["turn"]["status"] == "completed"
    assert models.rewrites[-1][1]["content"] == "如何提交年假申请？"
    send(client, beta, "年度休假怎么申请？")
    assert len(models.rewrites) == 1
    assert len(models.answer_requests[-1]) == 2
    chats = client.get(f"knowledge-bases/{kb_id}/chats").json()
    assert {row["id"] for row in chats} == {alpha, beta}
    assert len(client.get(f"chats/{alpha}").json()["turns"]) == 2
    assert len(client.get(f"chats/{beta}").json()["turns"]) == 1
    latest = client.get(f"chats/{alpha}", params={"limit": 1}).json()
    assert latest["has_more"] and latest["turns"][0]["question"] == "需要提前多久？"
    prior = client.get(f"chats/{alpha}", params={"before": latest["turns"][0]["id"]}).json()
    assert not prior["has_more"] and prior["turns"][0]["question"] == "如何提交年假申请？"


def test_retrieval_remains_in_selected_kb(system):
    client, kb_id, _, _, models = system
    other_kb = client.post("knowledge-bases", json={"name": "另一个库"}).json()["id"]
    other = create_chat(client, other_kb, "无资料")
    frames = send(client, other, "如何提交年假申请？")
    assert frames[-1][1]["turn"]["sources"] == []
    assert "没有检索到" in frames[-1][1]["turn"]["answer"]
    assert not models.answer_requests
    assert client.get(f"knowledge-bases/{kb_id}/documents").json()


def test_docx_heading_promotes_template_body_sent_to_model(system):
    from docx import Document

    client, kb_id, settings, sessions, models = system
    document = Document()
    document.add_heading("2.3.4 职位描述模板", level=3)
    document.add_paragraph("")
    table = document.add_table(rows=2, cols=2)
    for row, cells in zip(table.rows, [("字段", "示例"), ("工作地点", "办公楼三层")], strict=True):
        for cell, value in zip(row.cells, cells, strict=True):
            cell.text = value
    document.add_heading("2.3.5 入职须知", level=3)
    document.add_paragraph("报到当天携带证件。")
    file = BytesIO()
    document.save(file)
    response = client.post(f"knowledge-bases/{kb_id}/documents", files={
        "file": ("招聘指南.docx", file.getvalue()),
    })
    assert response.status_code == 202
    assert asyncio.run(process_one(sessions, settings, models))

    settings.retrieval.top_k = 1
    chat_id = create_chat(client, kb_id, "查询模板")
    turn = send(client, chat_id, "职位描述应该怎么写？")[-1][1]["turn"]
    model_input = models.answer_requests[-1][-1]["content"]
    sources = json.loads(model_input.split("资料（JSON）：", 1)[1])
    assert len(sources) == 1
    assert sources[0]["location"].endswith("第 3 段")
    assert "工作地点 | 办公楼三层" in sources[0]["excerpt"]
    assert turn["sources"] == sources


def test_all_library_chat_and_practice_include_documents_from_other_libraries(system):
    client, kb_id, _, _, _ = system
    empty = client.post("knowledge-bases", json={"name": "空知识库"}).json()["id"]
    existing = create_chat(client, kb_id, "制度库会话")
    chat_id = create_chat(client, empty, "另一个会话")
    assert {entry["id"] for entry in client.get("chats").json()} == {existing, chat_id}
    turn = send(client, chat_id, "年度休假如何申请？", scope="all")[-1][1]["turn"]
    assert turn["sources"][0]["document"] == "guide.txt"

    practice_path = f"knowledge-bases/{empty}/practice-sessions"
    legacy = client.post(practice_path, json={"topic": "年度休假"}).json()["id"]
    assert client.post(f"practice-sessions/{legacy}/questions").status_code == 422
    started = client.post(f"{practice_path}/start", params={"scope": "all"}, json={"topic": "年度休假"})
    assert started.status_code == 200
    assert started.json()["practice"]["id"] == legacy
    question = started.json()["question"]["id"]
    result = client.post(f"questions/{question}/attempts", json={"answer": "提交年假申请"}).json()
    assert result["result"]["sources"][0]["document"] == "guide.txt"
    assert [item["id"] for item in client.get("practice-sessions").json()] == [legacy]


def test_delete_chat_removes_turns_but_preserves_other_chats_and_documents(system):
    client, kb_id, _, sessions, _ = system
    target = create_chat(client, kb_id, "待删除")
    other = create_chat(client, kb_id, "另一段对话")
    turns = [send(client, target, text)[-1][1]["turn"]["id"] for text in ("申请休假", "提前几天？")]
    assert client.delete(f"chats/{target}").status_code == 204
    assert client.delete(f"chats/{target}").status_code == 204
    assert client.get(f"chats/{target}").status_code == 404
    with sessions() as session:
        assert all(session.get(Turn, turn) is None for turn in turns)
    assert [chat["id"] for chat in client.get(f"knowledge-bases/{kb_id}/chats").json()] == [other]
    assert client.get(f"knowledge-bases/{kb_id}/documents").json()[0]["status"] == "ready"


def test_stream_failure_keeps_partial_text_and_allows_next_turn(system):
    client, kb_id, _, _, models = system
    chat_id = create_chat(client, kb_id, "失败恢复")
    models.fail = True
    failed = send(client, chat_id, "如何提交年假申请？")[-1][1]["turn"]
    assert failed["answer"] == "请先提交"
    assert failed["status"] == "failed"
    models.fail = False
    next_result = send(client, chat_id, "再次查询年假申请")[-1][1]["turn"]
    assert next_result["status"] == "completed"
    assert not models.rewrites


def test_disconnect_releases_lock_without_blocking_other_chats(system):
    client, kb_id, settings, sessions, models = system
    alpha = create_chat(client, kb_id, "关闭流")
    beta = create_chat(client, kb_id, "另开会话")
    row, _, _ = reserve(sessions, alpha, str(uuid4()), "年假申请", 30)
    with pytest.raises(HTTPException) as conflict:
        reserve(sessions, alpha, str(uuid4()), "并发", 30)
    assert conflict.value.status_code == 409
    assert client.delete(f"chats/{alpha}").status_code == 409
    assert send(client, beta, "年度休假怎么申请？")[-1][1]["turn"]["status"] == "completed"

    async def disconnect():
        prompts = {name: "测试" for name in ("answer", "rewrite")}
        stream = stream_turn(sessions, settings, models, prompts, row, kb_id)
        assert b"event: start" in await anext(stream)
        assert b"event: delta" in await anext(stream)
        await stream.aclose()

    asyncio.run(disconnect())
    with sessions() as session:
        saved = session.get(Turn, row.id)
        assert saved.status == "interrupted"
        assert saved.answer == "请先提交"
    assert send(client, alpha, "再次提交年假申请")[-1][1]["turn"]["status"] == "completed"


def test_practice_keeps_rubric_private_and_marks_partial(system):
    client, kb_id, _, _, _ = system
    practice = client.post(f"knowledge-bases/{kb_id}/practice-sessions", json={"topic": "年度休假"}).json()
    path = f"practice-sessions/{practice['id']}"
    first = client.post(f"{path}/questions").json()
    assert {"reference", "rubric", "sources"}.isdisjoint(first)
    assert client.post(f"{path}/questions").json() == first
    restored = client.get(path).json()
    assert restored["questions"][0]["attempt"] is None
    url = f"questions/{first['id']}/attempts"
    submitted = client.post(url, json={"answer": "需要提交休假申请"}).json()
    assert submitted["result"]["verdict"] == "部分正确"
    assert client.post(url, json={"answer": "需要提交休假申请"}).json() == submitted
    assert client.post(url, json={"answer": "不同答案"}).status_code == 409
    assert client.get(path).json()["questions"][0]["attempt"] == submitted


def test_delete_practice_removes_questions_and_attempts_only_for_that_record(system):
    client, kb_id, _, sessions, _ = system
    topic_path = f"knowledge-bases/{kb_id}/practice-sessions"
    target = client.post(topic_path, json={"topic": "待删除"}).json()["id"]
    other = client.post(topic_path, json={"topic": "保留"}).json()["id"]
    resource = f"practice-sessions/{target}"
    question = client.post(f"{resource}/questions").json()["id"]
    attempt = client.post(f"questions/{question}/attempts", json={"answer": "提前申请"}).json()["id"]
    next_question = client.post(f"{resource}/questions").json()["id"]
    other_question = client.post(f"practice-sessions/{other}/questions").json()["id"]

    assert client.delete(resource).status_code == 204
    assert client.delete(resource).status_code == 204
    assert client.get(resource).status_code == 404
    with sessions() as session:
        assert session.get(Attempt, attempt) is None
        assert session.get(Question, question) is None
        assert session.get(Question, next_question) is None
        assert session.get(Question, other_question) is not None
    assert client.get(f"knowledge-bases/{kb_id}/documents").json()[0]["status"] == "ready"


def test_practice_start_creates_only_after_question_and_resumes_unanswered(system):
    client, kb_id, _, _, _ = system
    empty = client.post("knowledge-bases", json={"name": "空知识库"}).json()["id"]
    empty_path = f"knowledge-bases/{empty}/practice-sessions"
    assert client.post(f"{empty_path}/start", json={}).status_code == 422
    assert client.get(empty_path).json() == []

    path = f"knowledge-bases/{kb_id}/practice-sessions"
    response = client.post(f"{path}/start", json={"topic": "年度休假"})
    assert response.status_code == 200
    first = response.json()
    assert first["practice"]["topic"] == "年度休假"
    assert first["question"]["prompt"]
    assert {"reference", "rubric", "sources"}.isdisjoint(first["question"])
    assert client.post(f"{path}/start", json={"topic": "年度休假"}).json() == first
    assert len(client.get(path).json()) == 1


def test_format_validation_and_authorization(system):
    client, kb_id, _, _, _ = system
    response = client.post(f"knowledge-bases/{kb_id}/documents", files={
        "file": ("fake.pdf", b"not a PDF"),
    })
    assert response.status_code == 422
    assert client.get("health", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_ingests_docx_markdown_and_pdf_and_reports_scans(system):
    from docx import Document
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    client, kb_id, settings, sessions, models = system
    docx = Document()
    docx.add_heading("制度说明", level=1)
    docx.add_paragraph("年度休假需要提前登记。")
    table = docx.add_table(rows=2, cols=3)
    expected_rows = [["章节", "标题", "主要内容"], ["1", "申请 | 审批", "保留单元格内\n的换行"]]
    for row, texts in zip(table.rows, expected_rows, strict=True):
        for cell, value in zip(row.cells, texts, strict=True):
            cell.text = value
    docx_bytes = BytesIO()
    docx.save(docx_bytes)
    pdf = PdfWriter()
    page = pdf.add_blank_page(width=200, height=200)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 20 100 Td (Leave policy) Tj ET")
    page[NameObject("/Contents")] = pdf._add_object(content)
    pdf_bytes = BytesIO()
    pdf.write(pdf_bytes)
    scan = PdfWriter()
    scan.add_blank_page(width=200, height=200)
    scan_bytes = BytesIO()
    scan.write(scan_bytes)
    for name, data, expected in [
        ("制度.docx", docx_bytes.getvalue(), "ready"),
        ("制度.md", "# 休假\n提前提交申请。".encode(), "ready"),
        ("制度.pdf", pdf_bytes.getvalue(), "ready"),
        ("扫描件.pdf", scan_bytes.getvalue(), "failed"),
    ]:
        upload = client.post(f"knowledge-bases/{kb_id}/documents", files={"file": (name, data)})
        assert upload.status_code == 202
        url = f"documents/{upload.json()['id']}"
        preview = client.get(f"{url}/preview")
        assert preview.status_code == 200, preview.text
        assert preview.headers["cache-control"] == "no-store"
        page = preview.json()
        assert page["page"] == page["pages"] == 1
        if name.endswith(".pdf"):
            assert b64decode(page["image"]).startswith(b"\x89PNG\r\n\x1a\n")
        else:
            text = "\n".join(block["text"] for block in page["blocks"])
            assert "休假" in text
            if name.endswith(".docx"):
                assert [block["rows"] for block in page["blocks"] if "rows" in block] == [expected_rows]
        assert client.get(f"{url}/preview", params={"page": 2}).status_code == 404
        assert asyncio.run(process_one(sessions, settings, models))
        status = client.get(url).json()
        assert status["status"] == expected, status
        if expected == "failed":
            assert "OCR" in status["error"]


def test_replacement_keeps_old_citation_until_new_index_is_ready(system):
    client, kb_id, settings, sessions, models = system
    chat_id = create_chat(client, kb_id, "版本测试")
    first = send(client, chat_id, "如何提交年假申请？")[-1][1]["turn"]
    documents_url = f"knowledge-bases/{kb_id}/documents"
    original = client.get(documents_url).json()[0]
    replacement = client.post(documents_url, params={"replaces": original["id"]}, files={
        "file": ("new-guide.txt", "年假申请请至少提前五天提交。".encode()),
    })
    assert replacement.status_code == 202
    assert client.get(f"documents/{original['id']}").json()["status"] == "ready"
    assert asyncio.run(process_one(sessions, settings, models))
    assert client.get(f"documents/{original['id']}").json()["status"] == "superseded"
    next_turn = send(client, chat_id, "新版年假申请怎么提交？")[-1][1]["turn"]
    assert next_turn["sources"][0]["document"] == "new-guide.txt"
    chunk_id = first["sources"][0]["chunk_id"]
    assert client.get(f"chunks/{chunk_id}").json()["document"] == "guide.txt"


def test_remove_deletes_file_and_index_but_keeps_conversation(system):
    client, kb_id, settings, _, _ = system
    chat_id = create_chat(client, kb_id, "历史引用")
    saved = send(client, chat_id, "年假怎么申请？")[-1][1]["turn"]
    chunk_id = saved["sources"][0]["chunk_id"]
    documents = f"knowledge-bases/{kb_id}/documents"
    doc_id = client.get(documents).json()[0]["id"]
    url = f"documents/{doc_id}"
    file = settings.server.storage_dir / doc_id
    assert file.is_file()

    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 204
    assert client.delete("documents/unknown").status_code == 404
    assert not file.exists()
    assert client.get(documents).json() == []
    assert client.get(f"{url}/preview").status_code == 404
    assert client.post(f"{url}/retry").status_code == 404
    assert client.get(f"chunks/{chunk_id}").status_code == 404
    assert client.get(f"chats/{chat_id}").json()["turns"] == [saved]
    after = send(client, chat_id, "需要提前多久？")[-1][1]["turn"]
    assert after["sources"] == []


def test_worker_cannot_publish_document_deleted_during_embedding(system):
    client, kb_id, settings, sessions, models = system
    documents = f"knowledge-bases/{kb_id}/documents"
    uploaded = client.post(documents, files={"file": ("background.txt", "稍后删除的文件".encode())})
    doc_id = uploaded.json()["id"]

    async def remove_during_processing():
        entered = asyncio.Event()
        resume = asyncio.Event()
        original = models.embed

        async def delayed_embed(texts):
            entered.set()
            await resume.wait()
            return await original(texts)

        models.embed = delayed_embed
        worker = asyncio.create_task(process_one(sessions, settings, models))
        await asyncio.wait_for(entered.wait(), timeout=2)
        try:
            assert (await asyncio.to_thread(client.delete, f"documents/{doc_id}")).status_code == 204
        finally:
            resume.set()
            await worker
            models.embed = original

    asyncio.run(remove_during_processing())
    assert doc_id not in {row["id"] for row in client.get(documents).json()}
    assert client.get(f"documents/{doc_id}/preview").status_code == 404


def test_file_cleanup_can_be_retried(system, monkeypatch):
    client, kb_id, settings, _, _ = system
    documents = f"knowledge-bases/{kb_id}/documents"
    doc_id = client.get(documents).json()[0]["id"]
    file = settings.server.storage_dir / doc_id
    original_unlink = Path.unlink

    def denied(path, *args, **kwargs):
        if path == file:
            raise PermissionError
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(Path, "unlink", denied)
        assert client.delete(f"documents/{doc_id}").status_code == 503
        assert client.get(documents).json()[0]["status"] == "deleting"
        assert client.get(f"documents/{doc_id}/preview").status_code == 404
    assert file.exists()
    assert client.delete(f"documents/{doc_id}").status_code == 204
    assert not file.exists()


@pytest.mark.skipif(not os.environ.get("AITRAIN_TEST_LOOPBACK"), reason="需要允许打开本地端口")
def test_desktop_streams_two_chats_and_can_stop_one(system, tmp_path):
    import uvicorn
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox, QToolButton

    from aitrain.desktop.window import Window

    client, kb_id, settings, sessions, models = system
    models.delay = 0.9
    alpha = create_chat(client, kb_id, "会话 A")
    beta = create_chat(client, kb_id, "会话 B")
    drill = client.post(f"knowledge-bases/{kb_id}/practice-sessions/start", json={"topic": "年度休假"}).json()
    app = QApplication.instance() or QApplication([])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    backend = uvicorn.Server(uvicorn.Config(client.app, log_level="warning", timeout_graceful_shutdown=2))
    thread = Thread(target=backend.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    config = tmp_path / "client.toml"
    config.write_text(f'[connection]\nurl = "http://127.0.0.1:{port}"\ntoken = "test-token"\n')
    window = Window(config, smoke=True)

    def until(condition):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            app.processEvents()
            if condition():
                return
            time.sleep(0.01)
        pytest.fail(f"桌面操作超时：{window.statusBar().currentMessage()}")

    def item_for(chat_id):
        for index in range(window.chat.list.count()):
            item = window.chat.list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == chat_id:
                return item
        pytest.fail("桌面没有加载会话")

    def focus(chat_id):
        window.chat.list.setCurrentItem(item_for(chat_id))

    def chat_action(chat_id, text):
        tool = window.chat.list.itemWidget(item_for(chat_id)).findChild(QToolButton)
        next(action for action in tool.menu().actions() if action.text() == text).trigger()

    def click_dialog(title):
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            next(control for control in dialog.buttons() if control.text() == title).click()

    try:
        until(lambda: backend.started)
        window.connect_from_config()
        until(lambda: window.chat.list.count() == 2)
        upload_path = tmp_path / "补充资料.md"
        upload_path.write_text("# 休假\n年度休假申请流程。", encoding="utf-8")
        uploads = []
        window.api.request("POST", f"/knowledge-bases/{kb_id}/documents", uploads.append,
                           window.warn, upload=upload_path)
        until(lambda: bool(uploads))
        assert uploads[0]["name"] == upload_path.name
        assert asyncio.run(process_one(sessions, settings, models))
        focus(alpha)
        window.chat.entry.setPlainText("年假申请怎么提交？")
        QTest.keyClick(window.chat.entry, Qt.Key.Key_Return)
        until(lambda: "请先提交" in window.chat.transcript.toPlainText())
        assert alpha in window.chat.live
        focus(beta)
        assert "请先提交" not in window.chat.transcript.toPlainText()
        window.chat.entry.setPlainText("年度休假申请流程")
        window.chat.send()
        until(lambda: bool(window.chat.live.get(beta, {}).get("answer")))
        focus(alpha)
        window.chat.stop()
        until(lambda: beta not in window.chat.live)
        until(lambda: bool(window.chat.sessions.get(alpha))
              and window.chat.sessions[alpha][-1]["status"] == "interrupted")
        assert window.chat.sessions[alpha][-1]["status"] == "interrupted"
        assert window.chat.sessions[alpha][-1]["answer"] == "请先提交"
        assert window.chat.sessions[beta][-1]["status"] == "completed"

        def enter_new_title():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QInputDialog):
                dialog.setTextValue("已重命名的会话")
                dialog.accept()

        QTimer.singleShot(50, enter_new_title)
        chat_action(beta, "重命名")
        until(lambda: item_for(beta).text() == "已重命名的会话")
        assert window.chat.current == alpha
        QTimer.singleShot(50, lambda: click_dialog("取消"))
        chat_action(beta, "删除会话")
        assert window.chat.list.count() == 2
        QTimer.singleShot(50, lambda: click_dialog("删除"))
        chat_action(beta, "删除会话")
        until(lambda: window.chat.list.count() == 1 and not window.chat.list_loading)
        assert window.chat.current == alpha
        assert client.get(f"chats/{beta}").status_code == 404

        window.tabs.setCurrentIndex(2)
        until(lambda: bool(window.practice.question))
        assert window.library_controls.isHidden()
        drill_row = window.practice.list.currentItem()
        tool = window.practice.list.itemWidget(drill_row).findChild(QToolButton)
        erase = next(action for action in tool.menu().actions() if action.text() == "删除练习")
        QTimer.singleShot(50, lambda: click_dialog("取消"))
        erase.trigger()
        assert window.practice.list.count() == 1
        QTimer.singleShot(50, lambda: click_dialog("删除"))
        erase.trigger()
        until(lambda: window.practice.list.count() == 0 and not window.practice.history_loading)
        assert window.practice.answer_box.isHidden()
        assert client.get(f"practice-sessions/{drill['practice']['id']}").status_code == 404

        window.tabs.setCurrentIndex(0)
        assert not window.library_controls.isHidden()
        window.docs.refresh()
        until(lambda: window.docs.list.topLevelItemCount() == 2)
        for index in range(2):
            item = window.docs.list.topLevelItem(index)
            if item.text(0) == upload_path.name:
                window.docs.list.setCurrentItem(item)
                break
        until(lambda: "年度休假申请流程。" in window.docs.preview.text.toPlainText())

        QTimer.singleShot(50, lambda: click_dialog("取消"))
        window.docs.remove()
        assert window.docs.list.topLevelItemCount() == 2
        QTimer.singleShot(50, lambda: click_dialog("删除"))
        window.docs.remove()
        until(lambda: window.docs.list.topLevelItemCount() == 1)
        assert client.get(f"documents/{uploads[0]['id']}/preview").status_code == 404
    finally:
        window.close()
        backend.should_exit = True
        thread.join(timeout=5)
        listener.close()
