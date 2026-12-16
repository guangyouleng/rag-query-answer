import os
import sys
import tempfile
import traceback
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path

SMOKE_READY_TIMEOUT_MS = 90_000


def main():
    smoke = "--smoke-test" in sys.argv
    startup_log = os.environ.get("AITRAIN_STARTUP_LOG") if smoke else None
    if not startup_log:
        return launch(smoke)

    with Path(startup_log).open("w", encoding="utf-8", buffering=1) as log, redirect_stdout(log), redirect_stderr(log):
        print("Startup test reached Python. Loading desktop dependencies.")
        try:
            return launch(smoke, log)
        except Exception:
            traceback.print_exc()
            return 1


def launch(smoke, log=None):
    with ExitStack() as stack:
        from PySide6.QtCore import qInstallMessageHandler

        if log is not None:
            def write_qt_message(level, context, message):
                print(f"Qt [{level.name}] {message}", file=log)

            previous_handler = qInstallMessageHandler(write_qt_message)
            stack.callback(qInstallMessageHandler, previous_handler)
        return launch_window(smoke)


def launch_window(smoke):
    from PySide6.QtCore import QStandardPaths
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    if smoke:
        print("Creating Qt application.", file=sys.stderr)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("AITrain")
    icon = Path(__file__).resolve().parent / "packaging" / "windows" / "aitrain.ico"
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    if smoke:
        with tempfile.TemporaryDirectory(prefix="aitrain-smoke-") as directory:
            return run_window(app, Path(directory), None, smoke=True)
    override = os.environ.get("AITRAIN_DATA_DIR")
    data_dir = Path(override or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    explicit = os.environ.get("AITRAIN_STANDALONE_CONFIG")
    legacy = Path(__file__).resolve().with_name("server.toml")
    config = Path(explicit).expanduser() if explicit else None
    if config is None and not override and not getattr(sys, "frozen", False) and legacy.is_file():
        config = legacy
    return run_window(app, data_dir, config)


def run_window(app, data_dir, config, smoke=False):
    from PySide6.QtCore import QTimer

    from aitrain.desktop.local_runtime import LocalRuntime
    from aitrain.desktop.window import Window

    runtime = LocalRuntime(data_dir, config, diagnose_startup=smoke)
    app.aboutToQuit.connect(runtime.close)
    window = Window(runtime=runtime)
    window.show()
    if smoke:
        print("Waiting for the window to load the knowledge bases from the local API.", file=sys.stderr)

        def log_status(message):
            if message:
                print(f"Window status: {message}", file=sys.stderr)

        def check_startup():
            if runtime.error:
                app.exit(1)
            elif window.initialized:
                print("Startup test passed. The window loaded the knowledge bases.", file=sys.stderr)
                app.quit()

        def startup_timed_out():
            stage = "waiting for the knowledge base response" if runtime.ready else "starting the local API"
            print(f"Startup test timed out while {stage}.", file=sys.stderr)
            app.exit(2)

        window.statusBar().messageChanged.connect(log_status)
        check = QTimer(window, interval=50)
        check.timeout.connect(check_startup)
        check.start()
        QTimer.singleShot(SMOKE_READY_TIMEOUT_MS, window, startup_timed_out)
    result = app.exec()
    if smoke and result == 0 and not window.initialized:
        print("The window closed before the startup test finished.", file=sys.stderr)
        return 1
    return result


if __name__ == "__main__":
    sys.exit(main())
