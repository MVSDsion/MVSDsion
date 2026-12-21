"""Interactive light for every glass surface (buttons, cards, previews, toasts, tabs).

One shared implementation: a surface's light follows the cursor with a little
lag, brightens while hovered, a click squishes it on a spring and sends a soft
light pulse from the click point. One ticker drives all lights once per monitor
frame (capped), and only while a surface is hovered or still settling, so idle
glass costs nothing.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QElapsedTimer, QObject, QPointF, QRectF, QTimer
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QRadialGradient
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

_FOLLOW_MS = 55.0  # how quickly the light catches up with the cursor
_HOVER_MS = 120.0  # brighten / fade
_RIPPLE_MS = 520.0
_MAX_HZ = 240.0  # enough for smooth motion, cheap on very fast monitors


class Light:
    """Light state of one glass surface; read it while painting."""

    def __init__(self, widget: QWidget, repaint: QWidget) -> None:
        self.widget = widget
        self.repaint = repaint
        self.hover = 0.0
        self.x = 0.5  # 0..1 across the surface
        self.y = 0.0
        self.press = 0.0  # squish amount, spring driven
        self._velocity = 0.0
        self._press_target = 0.0
        self.ripples: list[list[float]] = []  # [x, y, age 0..1]

    def wake(self, *, jump: bool = False) -> None:
        if jump:
            self.x, self.y = self._cursor()
        _TICKER.add(self)

    def click(self) -> None:
        x, y = self._cursor()
        self.ripples.append([x, y, 0.0])
        self._press_target = 1.0
        _TICKER.add(self)

    def release(self) -> None:
        self._press_target = 0.0
        _TICKER.add(self)

    def _cursor(self) -> tuple[float, float]:
        pos = self.widget.mapFromGlobal(QCursor.pos())
        width = max(1, self.widget.width())
        height = max(1, self.widget.height())
        return min(1.0, max(0.0, pos.x() / width)), min(1.0, max(0.0, pos.y() / height))

    def step(self, dt_ms: float) -> bool:
        """Advance by ``dt_ms``; True while something is still moving."""
        under = self.widget.underMouse()
        if under:
            tx, ty = self._cursor()
            follow = 1.0 - math.exp(-dt_ms / _FOLLOW_MS)
            self.x += (tx - self.x) * follow
            self.y += (ty - self.y) * follow
        self.hover += ((1.0 if under else 0.0) - self.hover) * (1.0 - math.exp(-dt_ms / _HOVER_MS))
        # Underdamped spring: a press squishes, a release springs back with a little bounce
        dt = min(dt_ms, 32.0) / 1000.0
        acceleration = 900.0 * (self._press_target - self.press) - 26.0 * self._velocity
        self._velocity += acceleration * dt
        self.press += self._velocity * dt
        for ripple in self.ripples:
            ripple[2] += dt_ms / _RIPPLE_MS
        self.ripples = [r for r in self.ripples if r[2] < 1.0]
        resting = (
            not under
            and self.hover < 0.004
            and not self.ripples
            and abs(self.press - self._press_target) < 0.002
            and abs(self._velocity) < 0.01
        )
        if resting:
            self.hover = 0.0
        return not resting

    def paint_pulses(self, painter: QPainter, path: QPainterPath, rect: QRectF, strength: float = 1.0) -> None:
        """Soft light pulses spreading from recent click points."""
        if not self.ripples:
            return
        painter.save()
        painter.setClipPath(path)
        size = max(rect.width(), rect.height())
        for x, y, age in self.ripples:
            radius = size * (0.12 + 0.85 * age)
            center = QPointF(rect.left() + rect.width() * x, rect.top() + rect.height() * y)
            pulse = QRadialGradient(center, radius)
            alpha = round(80 * strength * (1.0 - age) ** 2)
            pulse.setColorAt(0.0, QColor(255, 255, 255, alpha))
            pulse.setColorAt(0.7, QColor(255, 255, 255, alpha // 3))
            pulse.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillPath(path, pulse)
        painter.restore()

    def paint_specular(self, painter: QPainter, path: QPainterPath, rect: QRectF, strength: float = 1.0) -> None:
        """The cursor light alone (for surfaces with their own body, e.g. previews)."""
        if self.hover > 0.01:
            spot = QRadialGradient(
                QPointF(rect.left() + rect.width() * self.x, rect.top() + rect.height() * self.y),
                max(rect.width(), rect.height()) * 0.55,
            )
            spot.setColorAt(0.0, QColor(255, 255, 255, round(38 * strength * self.hover)))
            spot.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillPath(path, spot)
        self.paint_pulses(painter, path, rect, strength)


def light_of(widget: QObject) -> Light | None:
    """The light of a glass widget (created on first use), else None."""
    light = getattr(widget, '_glass_light', None)
    if light is None and isinstance(widget, QWidget):
        repaint = getattr(widget, '_glass_repaint', None) or widget
        light = Light(widget, repaint)
        widget._glass_light = light  # type: ignore[attr-defined]  # noqa: SLF001
    return light


def existing_light(widget: QObject) -> Light | None:
    """The light if the widget was ever touched (painting must not create one)."""
    return getattr(widget, '_glass_light', None)


class _Ticker:
    """One zero-interval timer for all moving lights (Qt's Windows timers tick every ~15 ms)."""

    def __init__(self) -> None:
        self._lights: list[Light] = []
        self._timer: QTimer | None = None
        self._clock = QElapsedTimer()
        self._last = 0

    def add(self, light: Light) -> None:
        if light not in self._lights:
            self._lights.append(light)
        if self._timer is None:
            self._timer = QTimer()
            self._timer.setInterval(0)
            self._timer.timeout.connect(self._tick)  # pyright: ignore[reportUnknownMemberType]
        if not self._timer.isActive():
            self._clock.start()
            self._last = 0
            self._timer.start()

    def _tick(self) -> None:
        now = self._clock.nsecsElapsed()
        hz = _MAX_HZ
        if self._lights and isValid(self._lights[0].widget):
            screen = self._lights[0].widget.screen()
            if screen is not None:
                hz = min(_MAX_HZ, max(30.0, screen.refreshRate()))
        if now - self._last < 1e9 / hz:
            return
        dt_ms = (now - self._last) / 1e6 if self._last else 1000.0 / hz
        self._last = now
        alive: list[Light] = []
        for light in self._lights:
            if not isValid(light.widget) or not isValid(light.repaint):
                continue
            moving = light.step(dt_ms)
            light.repaint.update()
            if moving:
                alive.append(light)
        self._lights = alive
        if not alive and self._timer is not None:
            self._timer.stop()


_TICKER = _Ticker()


def is_glass_surface(widget: QObject) -> bool:
    return bool(getattr(widget, '_glass_surface', False))
