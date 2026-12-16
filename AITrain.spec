# -*- mode: python ; coding: utf-8 -*-
import sys
from pathlib import Path

windows_icon = Path(SPECPATH) / "packaging" / "windows" / "aitrain.ico" if sys.platform == "win32" else None
root = Path(SPECPATH)
datas = [
    (str(root / "server.example.toml"), "."),
    (str(root / "aitrain" / "server" / "prompts" / "*.txt"), "aitrain/server/prompts"),
]
if windows_icon:
    datas.append((str(windows_icon), "packaging/windows"))

a = Analysis(
    ["desktop_main.py"],
    datas=datas,
    excludes=["psycopg", "psycopg_binary", "psycopg2"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="AITrain", console=False, contents_directory="_internal",
    icon=str(windows_icon) if windows_icon else None,
)
distribution = COLLECT(
    exe, a.binaries, a.datas, name="AITrain",
)
if sys.platform == "darwin":
    app = BUNDLE(distribution, name="AITrain.app", bundle_identifier="app.aitrain.desktop")
