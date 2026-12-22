"""Studio preview without OpenGL: the model, textured and lit, drawn on the CPU.

MVSDsion does not create OpenGL contexts. On some drivers that aborts the whole
app (Qt's fatal "Could not initialize GLX"), and Python cannot catch it. The
model is rasterized once per angle and size into a map of which texture spot
each pixel shows and how lit it is; a new color only re-samples the texture
through that map, so the color picker stays live. Rasterizing runs on a worker
thread and is shared by every preview of the same model, angle and size.
The widget keeps the old 3D viewer's methods, so callers need no changes.
"""

from __future__ import annotations

import hashlib
import math
import threading
from dataclasses import dataclass
from typing import override

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPaintEvent, QPolygonF
from PySide6.QtWidgets import QWidget

type Rgb = tuple[float, float, float]

# Same camera and lights as the old OpenGL studio viewer
_FOV_DEGREES = 45.0
_DISTANCE = 2.05
_AMBIENT = 0.15
_LIGHTS = (
    ((1.0, 1.0, 1.0), (0.85, 0.8, 0.75)),
    ((-1.0, 0.5, -1.0), (0.2, 0.25, 0.35)),
    ((0.0, 1.0, -2.0), (0.4, 0.4, 0.5)),
)
# Larger previews would only cost time; they are scaled up when drawn
_MAX_RENDER_SIDE = 720
_CACHE_LIMIT = 24


@dataclass(frozen=True, slots=True)
class _Mesh:
    positions: np.ndarray  # (triangles, 3, 3), centered, largest extent 1
    uvs: np.ndarray  # (triangles, 3, 2), v already flipped to image rows
    normals: np.ndarray | None  # (triangles, 3, 3) from the file, or None


@dataclass(frozen=True, slots=True)
class _Raster:
    """For each pixel the model covers: its index, texture coordinate and light."""

    width: int
    height: int
    pixels: np.ndarray  # (n,) flat indices of covered pixels
    uv: np.ndarray  # (n, 2) float32
    light: np.ndarray  # (n, 3) float32

    @property
    def coverage(self) -> float:
        return len(self.pixels) / (self.width * self.height)


def _image(rgba: np.ndarray) -> QImage:
    """RGBA floats (0..1, height x width x 4) as a QImage that owns its pixels."""
    data = np.ascontiguousarray(np.clip(rgba * 255.0 + 0.5, 0, 255).astype(np.uint8))
    height, width = data.shape[:2]
    return QImage(data.data, width, height, width * 4, QImage.Format.Format_RGBA8888).copy()


def _color(rgb: Rgb) -> QColor:
    return QColor.fromRgbF(*(min(1.0, max(0.0, channel)) for channel in rgb))


#
# Model
#


def parse_obj(text: str) -> _Mesh | None:
    """Triangles with texture coordinates from OBJ text (polygons fan-triangulated)."""
    vertices: list[list[float]] = []
    texcoords: list[list[float]] = []
    file_normals: list[list[float]] = []
    tri_v: list[tuple[int, int, int]] = []
    tri_t: list[tuple[int, int, int] | None] = []
    tri_n: list[tuple[int, int, int] | None] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        head = parts[0]
        if head == 'v' and len(parts) >= 4:
            vertices.append([float(parts[1]), float(parts[2]), float(parts[3])])
        elif head == 'vt' and len(parts) >= 2:
            texcoords.append([float(parts[1]), float(parts[2]) if len(parts) > 2 else 0.0])
        elif head == 'vn' and len(parts) >= 4:
            file_normals.append([float(parts[1]), float(parts[2]), float(parts[3])])
        elif head == 'f':
            corners = [part.split('/') for part in parts[1:]]
            v = [int(c[0]) - 1 for c in corners]
            t = [int(c[1]) - 1 if len(c) > 1 and c[1] else -1 for c in corners]
            n = [int(c[2]) - 1 if len(c) > 2 and c[2] else -1 for c in corners]
            for i in range(1, len(v) - 1):
                pick = (0, i, i + 1)
                tri_v.append((v[0], v[i], v[i + 1]))
                tri_t.append((t[0], t[i], t[i + 1]) if min(t[k] for k in pick) >= 0 else None)
                tri_n.append((n[0], n[i], n[i + 1]) if min(n[k] for k in pick) >= 0 else None)
    if not vertices or not tri_v:
        return None
    points = np.asarray(vertices, dtype=np.float64)
    points -= (points.min(axis=0) + points.max(axis=0)) / 2  # center on the bounding box
    largest = np.abs(points).max()
    if largest > 0:
        points /= largest
    keep = [i for i, tri in enumerate(tri_v) if max(tri) < len(points) and min(tri) >= 0]
    if not keep:
        return None
    positions = points[np.asarray([tri_v[i] for i in keep])]
    uv_table = np.asarray(texcoords or [[0.0, 0.0]], dtype=np.float64)
    uvs = np.zeros((len(keep), 3, 2))
    for row, i in enumerate(keep):
        tri = tri_t[i]
        if tri is not None and max(tri) < len(uv_table):
            uvs[row] = uv_table[list(tri)]
    uvs[..., 1] = 1.0 - uvs[..., 1]  # OBJ v points up; image rows go down
    normals = None
    picks = [tri_n[i] for i in keep]
    if file_normals and all(p is not None and max(p) < len(file_normals) for p in picks):
        normals = np.asarray(file_normals, dtype=np.float64)[np.asarray(picks)]
    return _Mesh(positions, uvs, normals)


def _rotation(x: float, y: float, z: float) -> np.ndarray:
    """glRotate(y, Y) * glRotate(x, X) * glRotate(z, Z), as the OpenGL viewer applied them."""
    ax, ay, az = (math.radians(angle) for angle in (x, y, z))
    rx = np.array([[1, 0, 0], [0, math.cos(ax), -math.sin(ax)], [0, math.sin(ax), math.cos(ax)]])
    ry = np.array([[math.cos(ay), 0, math.sin(ay)], [0, 1, 0], [-math.sin(ay), 0, math.cos(ay)]])
    rz = np.array([[math.cos(az), -math.sin(az), 0], [math.sin(az), math.cos(az), 0], [0, 0, 1]])
    return ry @ rx @ rz


def rasterize(mesh: _Mesh, angle: tuple[float, float, float], width: int, height: int) -> _Raster:
    """Project and z-buffer the mesh, keeping texture coordinates and light per pixel."""
    rotation = _rotation(*angle)
    eye = mesh.positions @ rotation.T
    depth = _DISTANCE - eye[..., 2]  # camera at the origin, looking down -z
    focal = 1.0 / math.tan(math.radians(_FOV_DEGREES) / 2)
    aspect = width / height
    sx = (focal / aspect * eye[..., 0] / depth + 1.0) * width / 2
    sy = (1.0 - focal * eye[..., 1] / depth) * height / 2

    if mesh.normals is not None:
        normals = mesh.normals @ rotation.T
    else:
        face = np.cross(eye[:, 1] - eye[:, 0], eye[:, 2] - eye[:, 0])
        normals = np.repeat(face[:, None, :], 3, axis=1)
    normals /= np.maximum(np.linalg.norm(normals, axis=-1, keepdims=True), 1e-12)

    # Which triangle each pixel shows: Qt fills them far to near into an ID image
    # (painter's order), so per triangle there are only two cheap Qt calls. A
    # Python z-buffer loop held the GIL long enough to stall the UI thread
    ids = QImage(width, height, QImage.Format.Format_RGB32)
    ids.fill(0)
    painter = QPainter(ids)
    painter.setPen(Qt.PenStyle.NoPen)
    visible = np.flatnonzero((depth > 0.05).all(axis=1))
    for tri in visible[np.argsort(-depth[visible].mean(axis=1))]:
        painter.setBrush(QColor.fromRgb(int(tri) + 1))
        painter.drawPolygon(QPolygonF([QPointF(sx[tri, k], sy[tri, k]) for k in range(3)]))
    painter.end()
    row_words = ids.bytesPerLine() // 4
    words = np.frombuffer(ids.constBits(), dtype=np.uint32, count=row_words * height)
    tri_of = (words.reshape(height, row_words)[:, :width] & 0xFFFFFF).astype(np.int64)
    pixels = np.flatnonzero(tri_of)
    tri = tri_of.reshape(-1)[pixels] - 1

    # Barycentric weights of every covered pixel at once, perspective-correct through 1/depth
    px = (pixels % width) + 0.5
    py = (pixels // width) + 0.5
    xs, ys, ds = sx[tri], sy[tri], depth[tri]
    area = (xs[:, 1] - xs[:, 0]) * (ys[:, 2] - ys[:, 0]) - (xs[:, 2] - xs[:, 0]) * (ys[:, 1] - ys[:, 0])
    area = np.where(np.abs(area) < 1e-9, 1e-9, area)
    w1 = ((px - xs[:, 0]) * (ys[:, 2] - ys[:, 0]) - (xs[:, 2] - xs[:, 0]) * (py - ys[:, 0])) / area
    w2 = ((xs[:, 1] - xs[:, 0]) * (py - ys[:, 0]) - (px - xs[:, 0]) * (ys[:, 1] - ys[:, 0])) / area
    # Edge pixels Qt filled may sit just outside their triangle: clamp onto it
    weights = np.clip(np.stack((1.0 - w1 - w2, w1, w2), axis=1), 0.0, None)
    weights /= np.maximum(weights.sum(axis=1, keepdims=True), 1e-12)
    weights /= ds
    weights /= weights.sum(axis=1, keepdims=True)
    uv_hit = np.einsum('nk,nkc->nc', weights, mesh.uvs[tri]).astype(np.float32)
    normals_hit = np.einsum('nk,nkc->nc', weights, normals[tri]).astype(np.float32)
    normals_hit /= np.maximum(np.linalg.norm(normals_hit, axis=-1, keepdims=True), 1e-12)
    light = np.full((len(pixels), 3), _AMBIENT, dtype=np.float32)
    for direction, diffuse in _LIGHTS:
        unit = (np.asarray(direction) / np.linalg.norm(direction)).astype(np.float32)
        # Two-sided, like the viewer: back faces are lit as if facing the light
        lambert = np.abs(normals_hit @ unit)
        light += lambert[:, None] * np.asarray(diffuse, dtype=np.float32)
    return _Raster(width, height, pixels, uv_hit, np.minimum(light, 1.0))


def shade(raster: _Raster, texture: np.ndarray) -> QImage:
    """The textured, lit model as an image: transparent where it covers nothing."""
    tex_h, tex_w = texture.shape[:2]
    cols = np.clip((raster.uv[:, 0] * (tex_w - 1)).round().astype(np.int64), 0, tex_w - 1)
    rows = np.clip((raster.uv[:, 1] * (tex_h - 1)).round().astype(np.int64), 0, tex_h - 1)
    rgba = np.zeros((raster.width * raster.height, 4), dtype=np.float32)
    rgba[raster.pixels, :3] = texture.reshape(-1, texture.shape[2])[rows * tex_w + cols, :3] * raster.light
    rgba[raster.pixels, 3] = 1.0
    return _image(rgba.reshape(raster.height, raster.width, 4))


#
# Shared, threaded rasterizing
#

_meshes: dict[str, _Mesh | None] = {}
_rasters: dict[tuple[object, ...], _Raster] = {}
_lock = threading.Lock()


def _model_key(obj_text: str) -> str:
    return hashlib.sha1(obj_text.encode(), usedforsecurity=False).hexdigest()


def _cached_raster(key: tuple[object, ...]) -> _Raster | None:
    with _lock:
        return _rasters.get(key)


def _build_raster(key: tuple[object, ...], obj_text: str) -> _Raster | None:
    model, angle, width, height = key
    with _lock:
        known = model in _meshes
        mesh = _meshes.get(model)  # type: ignore[arg-type]
    if not known:
        mesh = parse_obj(obj_text)
        with _lock:
            _meshes[model] = mesh  # type: ignore[index]
    if mesh is None:
        return None
    raster = rasterize(mesh, angle, width, height)  # type: ignore[arg-type]
    with _lock:
        if len(_rasters) >= _CACHE_LIMIT:
            _rasters.pop(next(iter(_rasters)))
        _rasters[key] = raster
    return raster


class FlatTexturePreview(QWidget):
    """Paints the studio backdrop and the textured model; turning is not animated."""

    _raster_ready = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, interactive: bool = True) -> None:
        super().__init__(parent)
        del interactive  # a still image: nothing to drag
        self._top: Rgb = (0.0, 0.0, 0.0)
        self._bottom: Rgb = (0.0, 0.0, 0.0)
        self._picture: QImage | None = None
        self._texture: np.ndarray | None = None
        self._obj_text = ''
        self._model = ''
        self._angle: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._raster: _Raster | None = None
        self._raster_key: tuple[object, ...] | None = None
        self._pending_key: tuple[object, ...] | None = None
        self._shaded: QImage | None = None
        self._raster_ready.connect(self._on_raster)  # queued: emitted from the worker

    # The 3D viewer's methods: kept so the studio code stays the same

    def load_obj_data(self, obj_content: str) -> None:
        self._obj_text = obj_content
        self._model = _model_key(obj_content)
        self._request_raster()

    def set_angle(self, x: float, y: float, z: float) -> None:
        self._angle = (float(x), float(y), float(z))
        self._request_raster()

    def set_auto_rotate(self, enabled: bool) -> None:
        del enabled  # shortcut: a still render; turning would re-rasterize every frame on the CPU

    def set_background(self, top: Rgb, bottom: Rgb, picture: np.ndarray | None = None) -> None:
        self._top, self._bottom = top, bottom
        self._picture = None if picture is None else _image(picture)
        self.update()

    def set_texture(self, rgba: np.ndarray) -> None:
        self._texture = rgba
        self._reshade()

    # Rendering

    def _render_size(self) -> tuple[int, int]:
        ratio = self.devicePixelRatioF()
        width, height = max(1, round(self.width() * ratio)), max(1, round(self.height() * ratio))
        scale = min(1.0, _MAX_RENDER_SIDE / max(width, height))
        return max(1, round(width * scale)), max(1, round(height * scale))

    def _request_raster(self) -> None:
        if not self._model or self.width() < 8 or self.height() < 8:
            return
        key = (self._model, self._angle, *self._render_size())
        if key in (self._raster_key, self._pending_key):
            return
        if (cached := _cached_raster(key)) is not None:
            self._on_raster((key, cached))
            return
        self._pending_key = key
        text = self._obj_text

        def work() -> None:
            raster = _build_raster(key, text)
            if raster is not None:
                self._raster_ready.emit((key, raster))

        threading.Thread(target=work, name='MVSDsionPreview', daemon=True).start()

    def _on_raster(self, result: object) -> None:
        key, raster = result  # type: ignore[misc]
        if key != (self._model, self._angle, *self._render_size()):
            return  # resized or changed meanwhile; a newer request follows
        self._pending_key = None
        self._raster_key, self._raster = key, raster
        self._reshade()

    def _reshade(self) -> None:
        if self._raster is not None and self._texture is not None:
            self._shaded = shade(self._raster, self._texture)
        self.update()

    @override
    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._request_raster()

    @override
    def showEvent(self, event: object) -> None:  # type: ignore[override]
        super().showEvent(event)  # type: ignore[arg-type]
        self._request_raster()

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
        if self._shaded is not None and not self._shaded.isNull():
            painter.drawImage(area, self._shaded)
        painter.end()
