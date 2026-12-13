# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onefile spec for the Windows publisher client.

Build from ``publisher/``::

    .venv\\Scripts\\pyinstaller.exe --noconfirm packaging\\bucket-publisher.spec

Resources are deliberately added twice: the UI loads package-relative
``bucket_publisher/resources`` (``Path(__file__).parents[2]``), while
``infrastructure.packaging.paths.resource_root()`` looks at ``<_MEIPASS>/resources``
when frozen. Both point at the same files; the duplication is only a few MB.
"""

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
    a.binaries,
    a.datas,
    [],
    name="BucketPublisherConsole",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
