"""MVSDsion's Accounts tab: one card per account; clicking a card uses that account.

Built on Fleasion's account manager: its list, switch, menu and launch logic stay
in RandoStuffTab; this page only presents them. Avatar heads come from Roblox's
public thumbnail API (two requests per list change), with an initial as fallback.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, override

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from fleasion.widgets.text import style_text

from .collapsible_section import CollapsibleSection
from .mvsdsion_common import CardFrame

if TYPE_CHECKING:
    from .rando_stuff_tab import RandoStuffTab

_AVATAR = 44
_COLUMNS = 2
# username (lower case) -> PNG bytes of the round headshot; kept for the session
_heads: dict[str, bytes] = {}
_heads_lock = threading.Lock()


def _fetch_heads(names: list[str]) -> dict[str, bytes]:
    """Round avatar headshots by username: one ID lookup, one thumbnail call, then the images."""
    import requests

    session = requests.Session()
    session.trust_env = False
    found: dict[str, bytes] = {}
    try:
        users = session.post(
            'https://users.roblox.com/v1/usernames/users',
            json={'usernames': names, 'excludeBannedUsers': False},
            timeout=10,
        ).json().get('data', [])
        ids = {int(user['id']): str(user.get('requestedUsername') or user.get('name')).lower() for user in users}
        if not ids:
            return found
        thumbs = session.get(
            'https://thumbnails.roblox.com/v1/users/avatar-headshot',
            params={'userIds': ','.join(map(str, ids)), 'size': '60x60', 'format': 'Png', 'isCircular': 'true'},
            timeout=10,
        ).json().get('data', [])
        for thumb in thumbs:
            url, name = thumb.get('imageUrl'), ids.get(int(thumb.get('targetId', 0)))
            if url and name and thumb.get('state') == 'Completed':
                found[name] = session.get(url, timeout=10).content
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass  # the cards keep their initial
    return found


class _Avatar(QLabel):
    """A round head: the Roblox headshot, or the name's first letter on an accent circle."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.setFixedSize(_AVATAR, _AVATAR)
        self._name = name
        self._picture: QPixmap | None = None

    def set_picture(self, png: bytes) -> None:
        pixmap = QPixmap()
        if pixmap.loadFromData(png):
            self._picture = pixmap
            self.update()

    @override
    def paintEvent(self, event: object) -> None:  # type: ignore[override]
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        circle = QPainterPath()
        circle.addEllipse(QRectF(self.rect()))
        painter.setClipPath(circle)
        accent = self.palette().color(self.palette().ColorRole.Highlight)
        painter.fillPath(circle, accent.darker(140) if self._picture is None else QColor(0, 0, 0, 40))
        if self._picture is not None:
            painter.drawPixmap(self.rect(), self._picture)
        else:
            font = QFont(self.font())
            font.setBold(True)
            font.setPointSizeF(font.pointSizeF() * 1.4)
            painter.setFont(font)
            painter.setPen(QColor('white'))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, (self._name[:1] or '?').upper())
        painter.end()


class _AccountCard(CardFrame):
    hover_highlight = True

    def __init__(self, name: str, on_click: object, on_menu: object) -> None:
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._on_click, self._on_menu = on_click, on_menu
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(12)
        self.avatar = _Avatar(name)
        row.addWidget(self.avatar)
        text = QVBoxLayout()
        text.setSpacing(2)
        title = QLabel(name)
        style_text(title, point_size=11, bold=True)
        text.addWidget(title)
        self.status = QLabel()
        text.addWidget(self.status)
        row.addLayout(text, 1)
        for label in (title, self.status):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_in_use(self, in_use: bool) -> None:
        self.active = in_use  # CardFrame's accent outline
        if in_use:
            self.status.setText('● In use')
            accent = self.palette().color(self.palette().ColorRole.Highlight).lighter(120).name()
            self.status.setStyleSheet(f'color: {accent}; font-weight: 600;')
        else:
            self.status.setText('Click to use')
            self.status.setStyleSheet('')
            style_text(self.status, tone='muted', point_size=9)
        self.update()

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._on_click()  # type: ignore[operator]
        elif event.button() == Qt.MouseButton.RightButton:
            self._on_menu(event.globalPosition().toPoint())  # type: ignore[operator]
        super().mouseReleaseEvent(event)


class _AccountsView(QObject):
    """Keeps the cards in step with Fleasion's account list and the account in use."""

    _heads_ready = Signal(object)

    def __init__(self, tab: RandoStuffTab, grid: QGridLayout, parent: QWidget) -> None:
        super().__init__(parent)
        self._tab, self._grid = tab, grid
        self._cards: list[_AccountCard] = []
        self._heads_ready.connect(self._apply_heads)  # queued from the fetch thread
        self._rebuild_soon = QTimer(self)
        self._rebuild_soon.setSingleShot(True)
        self._rebuild_soon.timeout.connect(self.rebuild)
        model = tab.take_account_controls()['list'].model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset, model.dataChanged):
            signal.connect(lambda *_args: self._rebuild_soon.start(0))
        tab.selected_account_changed.connect(lambda *_args: self._mark_in_use())

    def rebuild(self) -> None:
        for card in self._cards:
            self._grid.removeWidget(card)
            card.deleteLater()
        self._cards = []
        names = self._tab.account_names()
        for index, name in enumerate(names):
            card = _AccountCard(
                name,
                lambda i=index: self._tab.switch_account(i),
                lambda pos, i=index: self._tab.show_account_menu(i, QPoint(pos)),
            )
            self._grid.addWidget(card, index // _COLUMNS, index % _COLUMNS)
            self._cards.append(card)
        self._mark_in_use()
        with _heads_lock:
            known = {name: _heads[name.lower()] for name in names if name.lower() in _heads}
        self._apply_heads(known)
        missing = [name for name in names if name.lower() not in known]
        if missing:
            threading.Thread(
                target=lambda: self._heads_ready.emit(self._remember(_fetch_heads(missing))),
                name='MVSDsionAvatars',
                daemon=True,
            ).start()

    @staticmethod
    def _remember(found: dict[str, bytes]) -> dict[str, bytes]:
        with _heads_lock:
            _heads.update(found)
        return found

    def _apply_heads(self, heads: object) -> None:
        for card in self._cards:
            png = heads.get(card.avatar._name.lower()) if isinstance(heads, dict) else None  # noqa: SLF001
            if png:
                card.avatar.set_picture(png)

    def _mark_in_use(self) -> None:
        active = self._tab.active_account.lower()
        for card in self._cards:
            card.set_in_use(bool(active) and card.avatar._name.lower() == active)  # noqa: SLF001


def build_accounts_page(body: QVBoxLayout, tab: RandoStuffTab) -> None:
    """Account cards on top; the game-join tools folded away below."""
    controls = tab.take_account_controls()
    page = body.parentWidget() or QWidget()

    header = QHBoxLayout()
    title = QLabel('Accounts')
    style_text(title, point_size=13, bold=True)
    header.addWidget(title)
    hint = QLabel('Click an account to use it. Right-click for more.')
    style_text(hint, tone='muted', point_size=9)
    header.addWidget(hint, 1, Qt.AlignmentFlag.AlignBottom)
    header.addWidget(controls['import'])
    header.addWidget(controls['add'])
    body.addLayout(header)

    grid_host = QWidget()
    grid = QGridLayout(grid_host)
    grid.setContentsMargins(0, 4, 0, 4)
    grid.setHorizontalSpacing(10)
    grid.setVerticalSpacing(10)
    for column in range(_COLUMNS):
        grid.setColumnStretch(column, 1)
    body.addWidget(grid_host)
    view = _AccountsView(tab, grid, page)
    view.rebuild()

    # Joining a specific game or player: folded away, everything still there
    join = CollapsibleSection('Join a game', expanded=False)
    join_body = QWidget()
    column = QVBoxLayout(join_body)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(8)
    column.addWidget(controls['game_link'])
    ids = QHBoxLayout()
    ids.setSpacing(8)
    ids.addWidget(controls['subplace'], 1)
    ids.addWidget(controls['job_id'], 1)
    ids.addWidget(controls['launch'])
    column.addLayout(ids)
    follow = QHBoxLayout()
    follow.setSpacing(8)
    follow.addWidget(controls['follow_input'], 1)
    follow.addWidget(controls['follow'])
    column.addLayout(follow)
    join.add_widget(join_body)
    body.addWidget(join)
