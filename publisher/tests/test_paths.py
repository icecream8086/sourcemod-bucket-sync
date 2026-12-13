"""One path layer: source tree, wheel, frozen exe and scratch dirs."""

from __future__ import annotations

from pathlib import Path

from bucket_publisher.foundation import paths
from bucket_publisher.infrastructure.packaging import paths as infra_paths


def test_resources_resolve_in_source_tree() -> None:
    root = paths.resource_root()
    assert root.is_dir()
    assert paths.qss_template_path().is_file()
    assert (paths.locales_dir() / "zh-CN.json").is_file()
    assert paths.resource_path("geo", "ne_110m_land.geojson").is_file()
    assert infra_paths.resource_root() == root


def test_data_dir_override_is_absolute(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BSP_DATA_DIR", str(tmp_path / "portable"))
    assert paths.data_dir() == (tmp_path / "portable").resolve()
    assert paths.ensure_data_dir().is_dir()


def test_installed_wheel_uses_platform_data_dir(monkeypatch) -> None:
    monkeypatch.delenv("BSP_DATA_DIR", raising=False)
    monkeypatch.setattr(paths, "_find_checkout", lambda: None)
    install_dir = paths.data_dir()
    assert install_dir.name == "Publisher"
    assert not str(install_dir).endswith("bucket_publisher")


def test_resource_override(monkeypatch, tmp_path) -> None:
    custom = tmp_path / "res"
    (custom / "locales").mkdir(parents=True)
    monkeypatch.setenv("BSP_RESOURCE_DIR", str(custom))
    assert paths.resource_root() == custom.resolve()
    assert paths.locales_dir() == custom.resolve() / "locales"


def test_scratch_dir_for_is_always_cleaned(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("BSP_SCRATCH_DIR", str(tmp_path / "scratch"))
    with paths.scratch_dir_for("bsp-test-") as scratch:
        assert scratch.is_dir()
        (scratch / "frame.json").write_text("{}", encoding="utf-8")
        kept = scratch
    assert not kept.exists()
    assert paths.scratch_dir().is_dir()


def test_unc_detection() -> None:
    assert paths.is_unc(Path(r"\\server\share\db"))
    assert paths.is_unc("//server/share/db")
    assert not paths.is_unc(r"C:\data\workspace.sqlite")


def test_ui_no_longer_does_resource_path_math() -> None:
    """UI must use the shared path layer, not ``Path(__file__).parents[n]``."""
    ui = Path(paths.project_root()) / "src" / "bucket_publisher" / "ui"
    offenders = []
    for path in ui.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "Path(__file__).resolve().parents" in text or "sys._MEIPASS" in text:
            offenders.append(path.name)
    assert not offenders, offenders
