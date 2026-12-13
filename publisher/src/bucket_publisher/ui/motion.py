"""Small Qt motion helpers mirroring the prototype's CSS choreography.

Qt style sheets cannot animate, so the few meaningful motions are implemented
with ``QPropertyAnimation`` + ``QGraphicsOpacityEffect``:

* ``rise`` / ``stagger`` -- the 9px/opacity "sheet rises" entrance used by the
  prototype (380-460 ms, 40-120 ms stagger);
* ``pulse`` -- the 3.2 s LED pulse for live status dots.

Motion is optional: set ``BSP_REDUCED_MOTION=1`` (or ``true``/``yes``) to render
the final state immediately. Effects are removed after the animation so normal
widget painting/performance is unaffected.
"""

from __future__ import annotations

import os
from typing import Iterable

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QTimer
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

_TRUE = {"1", "true", "yes", "on"}


def reduced_motion() -> bool:
    """Honour the explicit reduced-motion switch (environment is enough here)."""
    return os.environ.get("BSP_REDUCED_MOTION", "").strip().lower() in _TRUE


def fade_in(widget: QWidget, *, duration_ms: int = 300, delay_ms: int = 0) -> None:
    """Fade one widget in; a no-op under reduced motion or when already gone."""
    if reduced_motion() or widget is None:
        return

    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    animation = QPropertyAnimation(effect, b"opacity", widget)
    animation.setDuration(max(1, int(duration_ms)))
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def finish() -> None:
        widget.setGraphicsEffect(None)

    animation.finished.connect(finish)
    # Keep the animation alive on the widget; replacing an old one is safe.
    widget.setProperty("_bsp_rise_animation", animation)

    if delay_ms > 0:
        QTimer.singleShot(int(delay_ms), animation.start)
    else:
        animation.start()


def stagger(
    widgets: Iterable[QWidget],
    *,
    duration_ms: int = 320,
    step_ms: int = 40,
) -> None:
    """Fade a sequence of widgets with the prototype's 40 ms cadence."""
    for index, widget in enumerate(widgets):
        fade_in(widget, duration_ms=duration_ms, delay_ms=index * step_ms)


def pulse(widget: QWidget, *, period_ms: int = 3200, low: float = 0.35) -> QPropertyAnimation | None:
    """Start the LED pulse (1.0 -> ``low`` -> 1.0); returns the animation or None."""
    if reduced_motion() or widget is None:
        return None
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    animation = QPropertyAnimation(effect, b"opacity", widget)
    animation.setDuration(max(200, int(period_ms)))
    animation.setStartValue(1.0)
    animation.setKeyValueAt(0.5, float(low))
    animation.setEndValue(1.0)
    animation.setLoopCount(-1)
    animation.setEasingCurve(QEasingCurve.Type.InOutSine)
    widget.setProperty("_bsp_pulse_animation", animation)
    animation.start()
    return animation


__all__ = ["fade_in", "pulse", "reduced_motion", "stagger"]
