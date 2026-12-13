# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec (no onefile extraction, faster/less AV-prone)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent  # publisher/
SRC = ROOT / "src"
RESOURCES = SRC / "bucket_publisher" / "resources"

datas = [
    (str(RESOURCES), "bucket_publisher/resources"),
]
hiddenimports = (
    collect_submodules("boto3")
    + collect_submodules("botocore")
    + collect_submodules("s3transfer")
    + collect_submodules("tomlkit")
    + collect_submodules("dotenv")
    + collect_submodules("sqlalchemy")
    + ["sqlalchemy.dialects.sqlite"]
)

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "pytestqt", "PySide6.QtWebEngineCore"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BucketPublisher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="BucketPublisher",
)
