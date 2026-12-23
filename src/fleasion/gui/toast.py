"""Small glass notifications in the window's bottom-right corner (tips, short messages).

``show_toast`` slides one in above the bottom bar; it has an X, closes itself after
a while (paused while the mouse is over it) and can carry an extra widget (e.g. a
"Don't show again" checkbox) and buttons. Several toasts stack upwards.
The update offer (update_toast.py, bottom-left) is separate and shares the frosted glass.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEasingCurve, QElapsedTimer, QEvent, QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QPainter, QPainterPath, QPalette
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .mvsdsion_common import CardFrame, button_qss, title_label

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_WIDTH = 340
_MARGIN = 16
_BOTTOM = 66  # keep clear of the bottom bar (Sync / Clear Cache)
_GAP = 10
_IN_MS = 560  # spring settles with a little wobble
_OUT_MS = 220
_START_SCALE = 0.78  # appears small, springs to size
_END_SCALE = 0.86


def _run(owner: QWidget, duration_ms: int, step: Callable[[float], None], done: Callable[[], None]) -> None:
    """Drive ``step(0..1)`` once per monitor frame (Qt's Windows timers tick only every ~15 ms)."""
    clock = QElapsedTimer()
    screen = owner.screen()
    frame_ns = int(1e9 / max(30.0, screen.refreshRate() if screen is not None else 60.0))
    last = [-frame_ns]
    timer = QTimer(owner)
    timer.setInterval(0)

    def tick() -> None:
        now = clock.nsecsElapsed()
        progress = min(1.0, now / 1e6 / duration_ms)
        if progress < 1.0 and now - last[0] < frame_ns:
            return
        last[0] = now
        step(progress)
        if progress >= 1.0:
            timer.stop()
            timer.deleteLater()
            done()

    timer.timeout.connect(tick)  # pyright: ignore[reportUnknownMemberType]
    clock.start()
    timer.start()


class FrostedCard(CardFrame):
    """Frosted glass: the window behind, blurred, under a light glass surface."""

    veil = 0  # 0..255: how much of the window color lies over the blurred picture

    def refresh_frost(self) -> None:
        was_visible = self.isVisible()
        self.hide()
        picture = self.parentWidget().grab(self.geometry())
        if was_visible:
            self.show()
        if picture.isNull():
            self._frost = None
            return
        small = picture.scaled(
            max(1, picture.width() // 10),
            max(1, picture.height() // 10),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._frost = small.scaled(
            picture.size(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )

    def paintEvent(self, a0: object) -> None:  # noqa: N802
        frost = getattr(self, '_frost', None)
        if frost is not None:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 14.0, 14.0)
            painter.setClipPath(path)
            shade = self.palette().color(QPalette.ColorRole.Window)
            if self.veil:
                # A Glass window is see-through: without this the sharp page shows too
                shade.setAlpha(255)
                painter.fillPath(path, shade)
            painter.drawPixmap(0, 0, frost)
            if self.veil:
                shade.setAlpha(self.veil)
                painter.fillPath(path, shade)
            painter.end()
        super().paintEvent(a0)


class Toast(FrostedCard):
    """One glass notification; use ``show_toast``."""

    def __init__(
        self,
        host: QWidget,
        title: str,
        message: str,
        *,
        extra: QWidget | None = None,
        buttons: Sequence[tuple[str, Callable[[], None]]] = (),
        timeout_ms: int = 8000,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(host)
        self.expressive = True  # glass surface like the skin cards (no hover lift)
        self._host = host
        self._on_close = on_close
        self._closing = False
        self.setFixedWidth(_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 10, 14)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(title_label(title, 11.5), 1)
        close = QPushButton('✕')
        close.setFixedSize(26, 26)
        close.setToolTip('Close')
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.dismiss)  # pyright: ignore[reportUnknownMemberType]
        header.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        text = QLabel(message)
        text.setWordWrap(True)
        text.setContentsMargins(0, 0, 6, 0)
        layout.addWidget(text)
        if extra is not None or buttons:
            row = QHBoxLayout()
            row.setContentsMargins(0, 2, 6, 0)
            if extra is not None:
                row.addWidget(extra, 1)
            else:
                row.addStretch(1)
            for label, action in buttons:
                button = QPushButton(label)
                button.setObjectName('mvsdsionToastButton')
                button.setStyleSheet(button_qss(button))
                button.clicked.connect(action)  # pyright: ignore[reportUnknownMemberType]
                button.clicked.connect(self.dismiss)  # pyright: ignore[reportUnknownMemberType]
                row.addWidget(button)
            layout.addLayout(row)
        self.adjustSize()
        self.setFixedHeight(self.heightForWidth(_WIDTH) if self.hasHeightForWidth() else self.sizeHint().height())
        self._life = QTimer(self)
        self._life.setSingleShot(True)
        self._life.timeout.connect(self.dismiss)  # pyright: ignore[reportUnknownMemberType]
        self._remaining = timeout_ms
        host.installEventFilter(self)
        _stack(host).append(self)
        _relayout(host)
        self._animate(opening=True)
        if timeout_ms > 0:
            self._life.start(timeout_ms)

    # Auto-dismiss pauses while the mouse is over the toast

    def enterEvent(self, event: object) -> None:  # noqa: N802
        super().enterEvent(event)
        if self._life.isActive():
            self._remaining = self._life.remainingTime()
            self._life.stop()

    def leaveEvent(self, a0: object) -> None:  # noqa: N802
        super().leaveEvent(a0)
        if not self._closing and self._remaining > 0:
            self._life.start(max(1500, self._remaining))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self._host and event.type() == QEvent.Type.Resize:
            _relayout(self._host)
            self.refresh_frost()
        return False

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._life.stop()
        if self._on_close is not None:
            self._on_close()
        self._animate(opening=False)

    def _animate(self, *, opening: bool) -> None:
        if opening:
            self.refresh_frost()
        layer = _PopLayer(self, opening=opening)
        self.hide()

        def done() -> None:
            layer.deleteLater()
            if opening:
                if not self._closing:
                    self.show()
                    self.raise_()
                return
            stack = _stack(self._host)
            if self in stack:
                stack.remove(self)
            self.deleteLater()
            _relayout(self._host)

        _run(layer, _IN_MS if opening else _OUT_MS, layer.step, done)


class _PopLayer(QWidget):
    """Draws a still picture of the toast scaled and faded: springy in, quick shrink out."""

    def __init__(self, toast: Toast, *, opening: bool) -> None:
        host = toast.parentWidget()
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._picture = toast.grab()
        pad = 24
        self.setGeometry(toast.geometry().adjusted(-pad, -pad, pad, pad))
        self._pad = pad
        self._opening = opening
        self._scale = _START_SCALE if opening else 1.0
        self._opacity = 0.0 if opening else 1.0
        spring = QEasingCurve(QEasingCurve.Type.OutElastic)
        spring.setAmplitude(1.0)
        spring.setPeriod(0.42)
        self._spring = spring
        self._fade = QEasingCurve(QEasingCurve.Type.OutCubic)
        self._shrink = QEasingCurve(QEasingCurve.Type.InBack)
        self.show()
        self.raise_()

    def step(self, progress: float) -> None:
        if self._opening:
            self._scale = _START_SCALE + (1.0 - _START_SCALE) * self._spring.valueForProgress(progress)
            self._opacity = self._fade.valueForProgress(min(1.0, progress / 0.35))
        else:
            self._scale = 1.0 - (1.0 - _END_SCALE) * self._shrink.valueForProgress(progress)
            self._opacity = 1.0 - self._fade.valueForProgress(progress)
        self.update()

    def paintEvent(self, _event: object) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(max(0.0, min(1.0, self._opacity)))
        center = QRectF(self.rect()).center()
        painter.translate(center)
        painter.scale(self._scale, self._scale)
        painter.translate(-center)
        painter.drawPixmap(self._pad, self._pad, self._picture)
        painter.end()


_STACKS: dict[int, list[Toast]] = {}


def _stack(host: QWidget) -> list[Toast]:
    return _STACKS.setdefault(id(host), [])


def _relayout(host: QWidget) -> None:
    """Bottom-right, newest at the bottom, older ones above it."""
    bottom = host.height() - _BOTTOM
    for toast in reversed(_stack(host)):
        if toast._closing:  # noqa: SLF001
            continue
        toast.move(host.width() - _WIDTH - _MARGIN, bottom - toast.height())
        bottom -= toast.height() + _GAP


def toast_host(widget: QWidget) -> QWidget:
    """The window area toasts live in (the main window's central widget)."""
    window = widget.window()
    central = getattr(window, 'centralWidget', None)
    found = central() if callable(central) else None
    return found if isinstance(found, QWidget) else window


def show_toast(
    near: QWidget,
    title: str,
    message: str,
    *,
    extra: QWidget | None = None,
    buttons: Sequence[tuple[str, Callable[[], None]]] = (),
    timeout_ms: int = 8000,
    on_close: Callable[[], None] | None = None,
) -> Toast:
    """Show a glass notification in the bottom-right corner of ``near``'s window."""
    return Toast(
        toast_host(near), title, message, extra=extra, buttons=buttons, timeout_ms=timeout_ms, on_close=on_close
    )
