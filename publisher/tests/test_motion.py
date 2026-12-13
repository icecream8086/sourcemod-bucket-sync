"""Motion helpers: reduced-motion switch and effect cleanup."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel

from bucket_publisher.ui import motion


def test_reduced_motion_env(monkeypatch) -> None:
    monkeypatch.setenv("BSP_REDUCED_MOTION", "1")
    assert motion.reduced_motion() is True
    monkeypatch.setenv("BSP_REDUCED_MOTION", "0")
    assert motion.reduced_motion() is False


def test_fade_in_removes_the_effect(qtbot, monkeypatch) -> None:
    monkeypatch.delenv("BSP_REDUCED_MOTION", raising=False)
    label = QLabel("x")
    qtbot.addWidget(label)
    motion.fade_in(label, duration_ms=40)
    assert label.graphicsEffect() is not None
    qtbot.waitUntil(lambda: label.graphicsEffect() is None, timeout=1500)


def test_reduced_motion_never_installs_an_effect(qtbot, monkeypatch) -> None:
    monkeypatch.setenv("BSP_REDUCED_MOTION", "1")
    label = QLabel("x")
    qtbot.addWidget(label)
    motion.fade_in(label, duration_ms=40)
    assert label.graphicsEffect() is None
