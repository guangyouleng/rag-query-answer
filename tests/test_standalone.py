import json
import os
import time

import httpx
import pytest

from aitrain.desktop.local_runtime import LocalRuntime, prepare_settings


def test_prepares_local_storage_and_saves_model_outside_code(tmp_path):
    settings, url = prepare_settings(tmp_path, None)
    assert url.get_backend_name() == "sqlite"
    assert url.database == str(tmp_path / "aitrain.db")
    assert (settings.server.prompt_dir / "answer.txt").is_file()
    runtime = LocalRuntime(tmp_path)
    runtime.models = runtime.make_models(settings.model, settings.credentials, "demo", "")
    with pytest.raises(ValueError, match="API Key"):
        runtime.save_model("openai_compatible", None)
    key = "sk-example-standalone-test"
    runtime.save_model("openai_compatible", key)
    assert runtime.model_settings() == ("openai_compatible", True)
    assert runtime.models.settings.uses_local_embedding
    assert json.loads(runtime.preferences.read_text())["api_key"] == key
    assert key not in repr(runtime.models.credentials)
    if os.name != "nt":
        assert runtime.preferences.stat().st_mode & 0o077 == 0


@pytest.mark.skipif(not os.environ.get("AITRAIN_TEST_LOOPBACK"), reason="需要允许打开本地端口")
def test_embedded_app_ingests_and_reopens_with_saved_model(tmp_path):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QLineEdit

    from aitrain.desktop.window import Window

    app = QApplication.instance() or QApplication([])
    runtime = LocalRuntime(tmp_path)
    window = Window(runtime=runtime)

    def until(condition):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            app.processEvents()
            if condition():
                return
            time.sleep(0.02)
        pytest.fail(runtime.error or "等待内置服务超时")

    def connect(local):
        address, token = local.ready
        assert address.startswith("http://127.0.0.1:")
        return httpx.Client(base_url=address + "/api/v1/", headers={"Authorization": f"Bearer {token}"})

    try:
        until(lambda: window.initialized)
        with connect(runtime) as client:
            kb = client.post("knowledge-bases", json={"name": "本机资料"}).json()
            upload = client.post(f"knowledge-bases/{kb['id']}/documents", files={
                "file": ("local.txt", "单机版文档已经归档。".encode()),
            })
            assert upload.status_code == 202
            doc = upload.json()["id"]
            until(lambda: client.get(f"documents/{doc}").json()["status"] == "ready")

            window.load_kbs(kb["id"])
            window.tabs.setCurrentWidget(window.practice)
            practice = window.practice
            until(practice.next.isEnabled)
            practice.next.click()
            until(lambda: practice.question is not None)
            general_id = practice.question["id"]
            assert practice.session["topic"] == ""
            assert practice.list.count() == 1
            practice.answer.setPlainText("我的练习草稿")

            practice.topic.setText("文档归档")
            practice.next.click()
            until(lambda: practice.question and practice.question["id"] != general_id)
            assert practice.session["topic"] == "文档归档"
            assert practice.list.count() == 2
            practice.list.setCurrentRow(0)
            until(lambda: practice.question and practice.question["id"] == general_id)
            assert practice.answer.toPlainText() == "我的练习草稿"
            practice.submit_button.click()
            until(lambda: practice.question and practice.question.get("attempt"))
            practice.next.click()
            until(lambda: practice.question and practice.question["id"] != general_id)
            assert practice.list.count() == 2

            def fill_and_save():
                dialog = app.activeModalWidget()
                dialog.findChild(QComboBox).setCurrentIndex(0)
                dialog.findChild(QLineEdit, "apiKey").setText("sk-example-ui-test")
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()

            QTimer.singleShot(50, fill_and_save)
            window.open_model_settings()
            assert client.get("health").json()["demo"] is False
    finally:
        window.close()
        runtime.close()

    reopened = LocalRuntime(tmp_path)
    try:
        reopened.start()
        until(lambda: reopened.ready)
        with connect(reopened) as client:
            assert client.get("health").json()["demo"] is False
            assert client.get("knowledge-bases").json() == [kb]
            assert "已经归档" in client.get(f"documents/{doc}/preview").json()["blocks"][0]["text"]
    finally:
        reopened.close()
