import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

ROOT = Path(__file__).resolve().parents[2]


def publish(staged, destination):
    if not destination.exists():
        staged.rename(destination)
        return

    client_config = destination / "client.toml"
    if client_config.is_file():
        shutil.copy2(client_config, staged / client_config.name)

    backup = Path(mkdtemp(prefix="aitrain-previous-", dir=destination.parent))
    previous = backup / destination.name
    try:
        destination.rename(previous)
    except OSError:
        backup.rmdir()
        raise
    try:
        staged.rename(destination)
    except OSError:
        try:
            previous.rename(destination)
        except OSError as restore_error:
            raise OSError(f"The previous bundle is preserved at: {previous}") from restore_error
        backup.rmdir()
        raise
    shutil.rmtree(backup, ignore_errors=True)


def main():
    if sysconfig.get_platform() != "win-amd64":
        raise SystemExit("AITrain must be built using x64 Python on Windows.")

    output = ROOT / "dist" / "windows"
    work = ROOT / "build" / "windows"
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    with (TemporaryDirectory(prefix="aitrain-", dir=output, ignore_cleanup_errors=True) as temp,
          TemporaryDirectory(prefix="aitrain-", dir=work) as work_dir):
        temporary = Path(temp)
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm",
            "--distpath", str(temporary), "--workpath", work_dir, str(ROOT / "AITrain.spec"),
        ], cwd=ROOT, check=True)

        bundle = temporary / "AITrain"
        executable = bundle / "AITrain.exe"
        icon = bundle / "_internal" / "packaging" / "windows" / "aitrain.ico"
        if not executable.is_file() or not icon.is_file():
            raise SystemExit("PyInstaller output is incomplete.")
        subprocess.run([str(executable), "--smoke-test"], cwd=bundle,
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, check=True, timeout=30)
        publish(bundle, output / "AITrain")

    print(f"Windows app built and smoke-tested: {output / 'AITrain' / 'AITrain.exe'}")


if __name__ == "__main__":
    main()
