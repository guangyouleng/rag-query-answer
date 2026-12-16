import os
import shutil
import subprocess
import sys
import sysconfig
import time
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

ROOT = Path(__file__).resolve().parents[2]
STARTUP_PROCESS_TIMEOUT = 120
HEADER_WRITE_FAILURES = tuple(
    f"Execution of '{operation}' failed - no more attempts left!"
    for operation in ("set_exe_build_timestamp", "update_exe_pe_checksum")
)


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


def run_pyinstaller(scratch, log_path):
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm",
        "--distpath", str(scratch / "dist"), "--workpath", str(scratch / "work"), str(ROOT / "AITrain.spec"),
    ]
    header_write_failed = False
    with log_path.open("a", encoding="utf-8") as log, subprocess.Popen(
        command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    ) as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
            log.flush()
            if any(marker in line for marker in HEADER_WRITE_FAILURES):
                header_write_failed = True
        return process.wait(), header_write_failed


def verify_and_publish(bundle, output, log_path):
    executable = bundle / "AITrain.exe"
    icon = bundle / "_internal" / "packaging" / "windows" / "aitrain.ico"
    if not executable.is_file() or not icon.is_file():
        raise SystemExit(f"PyInstaller output is incomplete. See {log_path}")

    startup_log = bundle.parent / "startup.log"
    print(f"Testing the packaged EXE (up to {STARTUP_PROCESS_TIMEOUT} seconds)...", flush=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write("\n--- Packaged EXE startup test ---\n")
    failure = None
    try:
        with log_path.open("ab") as log:
            subprocess.run(
                [str(executable), "--smoke-test"], cwd=bundle, stdout=log, stderr=subprocess.STDOUT,
                env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "AITRAIN_STARTUP_LOG": str(startup_log)},
                check=True, timeout=STARTUP_PROCESS_TIMEOUT,
            )
    except subprocess.CalledProcessError as error:
        failure = f"exit code {error.returncode} (0x{error.returncode & 0xFFFFFFFF:08X})"
    except subprocess.TimeoutExpired:
        failure = f"the EXE did not exit within {STARTUP_PROCESS_TIMEOUT} seconds"
    except OSError as error:
        failure = f"could not launch the EXE: {error}"

    with log_path.open("a", encoding="utf-8") as log:
        if startup_log.is_file():
            log.write(startup_log.read_text(encoding="utf-8", errors="replace"))
        else:
            log.write("The EXE did not create its Python startup log.\n")
        log.write(f"\nStartup test failed: {failure}.\n" if failure else "\nStartup test passed.\n")
    if failure:
        raise SystemExit(f"The EXE failed its startup test ({failure}). See {log_path}")

    # The system temp directory and the project may be on different drives.
    with TemporaryDirectory(prefix="aitrain-publish-", dir=output, ignore_cleanup_errors=True) as transfer:
        staged = Path(transfer) / "AITrain"
        shutil.copytree(bundle, staged)
        publish(staged, output / "AITrain")


def main():
    if sysconfig.get_platform() != "win-amd64":
        raise SystemExit("AITrain must be built using x64 Python on Windows.")

    output = ROOT / "dist" / "windows"
    log_path = ROOT / "build" / "windows" / "build.log"
    output.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("", encoding="utf-8")
    print(f"Build log: {log_path}", flush=True)

    for attempt in (1, 2):
        with TemporaryDirectory(prefix="aitrain-build-", ignore_cleanup_errors=True) as temp:
            scratch = Path(temp)
            message = f"\nBuild attempt {attempt}: {scratch}\n"
            print(message, end="", flush=True)
            with log_path.open("a", encoding="utf-8") as log:
                log.write(message)
            result, header_write_failed = run_pyinstaller(scratch, log_path)
            if result == 0:
                verify_and_publish(scratch / "dist" / "AITrain", output, log_path)
                print(f"Windows app built and smoke-tested: {output / 'AITrain' / 'AITrain.exe'}")
                return
        if attempt == 2 or not header_write_failed:
            break
        print("The EXE header could not be written. Retrying in a fresh temporary folder in 5 seconds.", flush=True)
        time.sleep(5)

    raise SystemExit(f"PyInstaller failed (exit code {result}). See {log_path} for the original error.")


if __name__ == "__main__":
    main()
