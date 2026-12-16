import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QStandardPaths, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from aitrain.desktop.local_runtime import LocalRuntime
from aitrain.desktop.window import Window


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("AITrain")
    icon = Path(__file__).resolve().parent / "packaging" / "windows" / "aitrain.ico"
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    smoke = "--smoke-test" in sys.argv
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
    runtime = LocalRuntime(data_dir, config)
    app.aboutToQuit.connect(runtime.close)
    window = Window(runtime=runtime)
    window.show()
    if smoke:
        check = QTimer(window, interval=50)
        check.timeout.connect(lambda: app.quit() if window.initialized else None)
        check.start()
        QTimer.singleShot(15_000, lambda: app.exit(2))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
