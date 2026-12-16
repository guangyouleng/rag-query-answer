import json
import os
import runpy
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from aitrain.desktop.local_runtime import LocalRuntime, prepare_settings


@pytest.mark.parametrize("retryable", [True, False])
def test_windows_build_logs_failure_and_retries_exe_header_errors(tmp_path, monkeypatch, retryable):
    project = tmp_path / "project"
    fake_installer = project / "PyInstaller"
    fake_installer.mkdir(parents=True)
    fake_installer.joinpath("__init__.py").touch()
    fake_installer.joinpath("__main__.py").write_text(
        """
import sys
from pathlib import Path

marker = Path("attempts.log")
attempt = len(marker.read_text().splitlines()) + 1 if marker.is_file() else 1
output = Path(sys.argv[sys.argv.index("--distpath") + 1])
with marker.open("a") as stream:
    print(output, file=stream)
if attempt == 1:
    print("PermissionError: simulated EXE write failure", file=sys.stderr)
    if Path("retry.flag").is_file():
        print("RuntimeError: Execution of 'set_exe_build_timestamp' failed - no more attempts left!", file=sys.stderr)
    sys.exit(1)
bundle = output / "AITrain"
icon = bundle / "_internal" / "packaging" / "windows" / "aitrain.ico"
icon.parent.mkdir(parents=True)
icon.touch()
(bundle / "AITrain.exe").write_text("new executable")
""", encoding="utf-8"
    )
    if retryable:
        (project / "retry.flag").touch()

    destination = project / "dist" / "windows" / "AITrain"
    destination.mkdir(parents=True)
    (destination / "AITrain.exe").write_text("previous executable", encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "build.py"
    main = runpy.run_path(str(script))["main"]
    monkeypatch.setitem(main.__globals__, "ROOT", project)
    monkeypatch.setitem(main.__globals__, "sysconfig", SimpleNamespace(get_platform=lambda: "win-amd64"))
    waits = []
    monkeypatch.setitem(main.__globals__, "time", SimpleNamespace(sleep=waits.append))

    def start_exe(args, *, env, **_):
        assert args[1:] == ["--smoke-test"]
        assert Path(args[0]).read_text(encoding="utf-8") == "new executable"
        assert (destination / "AITrain.exe").read_text(encoding="utf-8") == "previous executable"
        Path(env["AITRAIN_STARTUP_LOG"]).write_text("Loaded the knowledge bases.\n", encoding="utf-8")

    monkeypatch.setattr(main.__globals__["subprocess"], "run", start_exe)
    if retryable:
        main()
        assert waits == [5]
        assert (destination / "AITrain.exe").read_text(encoding="utf-8") == "new executable"
    else:
        with pytest.raises(SystemExit, match=r"build\.log"):
            main()
        assert not waits
        assert (destination / "AITrain.exe").read_text(encoding="utf-8") == "previous executable"

    attempts = [Path(path) for path in (project / "attempts.log").read_text().splitlines()]
    assert len(set(attempts)) == (2 if retryable else 1)
    assert all(not path.is_relative_to(project) for path in attempts)
    log = (project / "build" / "windows" / "build.log").read_text(encoding="utf-8")
    assert "PermissionError: simulated EXE write failure" in log
    if retryable:
        assert "Loaded the knowledge bases." in log


@pytest.mark.parametrize("failure", ["exit", "timeout", "launch"])
def test_windows_build_preserves_the_startup_failure(tmp_path, monkeypatch, failure):
    bundle = tmp_path / "scratch" / "AITrain"
    icon = bundle / "_internal" / "packaging" / "windows" / "aitrain.ico"
    icon.parent.mkdir(parents=True)
    icon.touch()
    (bundle / "AITrain.exe").touch()
    output = tmp_path / "output"
    output.mkdir()
    log = tmp_path / "build.log"

    def start_exe(command, *, env, timeout, **_):
        assert env["QT_QPA_PLATFORM"] == "offscreen"
        assert timeout == 120
        if failure == "exit":
            Path(env["AITRAIN_STARTUP_LOG"]).write_text("模拟启动异常\n", encoding="utf-8")
            raise subprocess.CalledProcessError(2, command)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        raise PermissionError("launch was denied")

    monkeypatch.setattr(subprocess, "run", start_exe)
    script = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "build.py"
    with pytest.raises(SystemExit, match=r"The EXE failed its startup test.*build\.log"):
        runpy.run_path(str(script))["verify_and_publish"](bundle, output, log)
    details = log.read_text(encoding="utf-8")
    if failure == "exit":
        assert "模拟启动异常" in details
        assert "exit code 2 (0x00000002)" in details
    else:
        assert "did not create its Python startup log" in details
        assert ("did not exit within 120 seconds" if failure == "timeout" else "launch was denied") in details
    assert not (output / "AITrain").exists()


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
