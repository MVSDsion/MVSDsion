"""Flat stand-in for the 3D studio preview: the backdrop with the recolored texture on top.

MVSDsion does not render 3D previews. Creating an OpenGL context aborts the whole
app on some drivers (Qt's fatal "Could not initialize GLX"), and Python cannot
catch that. This widget keeps the 3D viewer's methods so callers need no changes.
"""

from __future__ import annotations

from typing import override

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget

type Rgb = tuple[float, float, float]

# The texture fills this share of the preview's shorter side
_TEXTURE_SHARE = 0.86


def _image(rgba: np.ndarray) -> QImage:
    """RGBA floats (0..1, height x width x 4) as a QImage that owns its pixels."""
    data = np.ascontiguousarray(np.clip(rgba * 255.0 + 0.5, 0, 255).astype(np.uint8))
    height, width = data.shape[:2]
    return QImage(data.data, width, height, width * 4, QImage.Format.Format_RGBA8888).copy()


def _color(rgb: Rgb) -> QColor:
    return QColor.fromRgbF(*(min(1.0, max(0.0, channel)) for channel in rgb))


class FlatTexturePreview(QWidget):
    """Paints the studio backdrop and the texture; the model, angle and spin are ignored."""

    def __init__(self, parent: QWidget | None = None, *, interactive: bool = True) -> None:
        super().__init__(parent)
        del interactive  # nothing to drag without a 3D model
        self._top: Rgb = (0.0, 0.0, 0.0)
        self._bottom: Rgb = (0.0, 0.0, 0.0)
        self._picture: QImage | None = None
        self._texture: QImage | None = None

    # The 3D viewer's methods: kept so the studio code stays the same

    def load_obj_data(self, obj_content: str) -> None:
        del obj_content

    def set_angle(self, x: float, y: float, z: float) -> None:
        del x, y, z

    def set_auto_rotate(self, enabled: bool) -> None:
        del enabled

    def set_background(self, top: Rgb, bottom: Rgb, picture: np.ndarray | None = None) -> None:
        self._top, self._bottom = top, bottom
        self._picture = None if picture is None else _image(picture)
        self.update()

    def set_texture(self, rgba: np.ndarray) -> None:
        self._texture = _image(rgba)
        self.update()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        area = QRectF(self.rect())
        if self._picture is not None and not self._picture.isNull():
            # Cover the whole preview, cropping the picture's longer side
            scale = max(area.width() / self._picture.width(), area.height() / self._picture.height())
            width, height = self._picture.width() * scale, self._picture.height() * scale
            painter.drawImage(
                QRectF(area.center().x() - width / 2, area.center().y() - height / 2, width, height),
                self._picture,
            )
        else:
            gradient = QLinearGradient(area.topLeft(), area.bottomLeft())
            gradient.setColorAt(0, _color(self._top))
            gradient.setColorAt(1, _color(self._bottom))
            painter.fillRect(area, gradient)
        if self._texture is not None and not self._texture.isNull():
            side = min(area.width(), area.height()) * _TEXTURE_SHARE
            scaled = self._texture.size().scaled(int(side), int(side), Qt.AspectRatioMode.KeepAspectRatio)
            painter.drawImage(
                QRectF(
                    area.center().x() - scaled.width() / 2,
                    area.center().y() - scaled.height() / 2,
                    scaled.width(),
                    scaled.height(),
                ),
                self._texture,
            )
        painter.end()
