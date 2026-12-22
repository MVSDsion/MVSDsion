"""MVSDsion's Accounts tab: who you play as and where on top, all accounts below.

Built on Fleasion's account manager: its list, switch, menu and launch logic stay
in RandoStuffTab; this page only presents them. Names, avatars and counts come from
Roblox's public APIs (no cookie is sent), with the name's initial as fallback.
"""

from __future__ import annotations

import contextlib
import threading
from typing import TYPE_CHECKING, override

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QFont,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from fleasion.widgets.text import style_text

from .mvsdsion_common import CardFrame, muted_label, panel, title_label
from .preview_frame import paint_glass_backdrop
from .roblox_profiles import COUNTS, load_details, load_profiles, open_session, profiles
from .toast import show_toast

if TYPE_CHECKING:
    from collections.abc import Callable

    from .rando_stuff_tab import RandoStuffTab

_COLUMNS = 2


def _short(count: int) -> str:
    """1234 -> 1.2K, so big follower counts fit their tile."""
    for limit, unit in ((1_000_000_000, 'B'), (1_000_000, 'M'), (1_000, 'K')):
        if count >= limit:
            return f'{count / limit:.1f}'.removesuffix('.0') + unit
    return str(count)


class _Avatar(QWidget):
    """Rounded Roblox picture on the skin previews' glass, or the name's first letter."""

    def __init__(self, size: int) -> None:
        super().__init__()
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._name, self._png, self._picture = '', b'', QPixmap()

    def show_account(self, name: str, png: bytes) -> None:
        if (name, png) == (self._name, self._png):
            return
        self._name, self._png, self._picture = name, png, QPixmap()
        if png:
            self._picture.loadFromData(png)
        self.update()

    @override
    def paintEvent(self, event: object) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        shape = QPainterPath()
        shape.addRoundedRect(rect, 10, 10)
        painter.setClipPath(shape)
        paint_glass_backdrop(painter, rect, self.palette())
        if not self._picture.isNull():
            painter.drawPixmap(self.rect(), self._picture)
        else:
            font = QFont(self.font())
            font.setBold(True)
            font.setPixelSize(round(self.height() * 0.42))
            painter.setFont(font)
            painter.setPen(self.palette().color(self.palette().ColorRole.WindowText))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, (self._name[:1] or '?').upper())
        painter.end()


def _button(text: str, on_click: Callable[[], object]) -> QPushButton:
    button = QPushButton(text)
    button.clicked.connect(lambda: on_click())
    return button


class _Tile(CardFrame):
    """A number with its caption, e.g. Friends."""

    def __init__(self, caption: str) -> None:
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(10, 6, 10, 6)
        column.setSpacing(0)
        self.value = QLabel('–')
        style_text(self.value, point_size=11, bold=True)
        label = QLabel(caption)
        style_text(label, tone='muted', point_size=8)
        column.addWidget(self.value)
        column.addWidget(label)


class _AccountCard(CardFrame):
    """One account: a click (or Use) switches to it, Launch also starts Roblox."""

    hover_highlight = True
    expressive = True

    def __init__(self, view: _AccountsView, index: int, name: str, *, expired: bool) -> None:
        super().__init__()
        self.name, self._expired = name, expired
        self._view, self._index = view, index
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(8)
        self.avatar = _Avatar(44)
        row.addWidget(self.avatar)
        row.addSpacing(4)
        text = QVBoxLayout()
        text.setSpacing(1)
        self.title, self.status = QLabel(name), QLabel()
        style_text(self.title, point_size=11, bold=True)
        for label in (self.title, self.status):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            # A long name gives way to the buttons instead of widening the page
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text.addWidget(label)
        row.addLayout(text, 1)
        self.use = self.launch = None
        if expired:
            row.addWidget(_button('Update cookie', lambda: view.tab.change_cookie(index)))
        else:
            self.use = _button('Use', self._use)
            self.launch = _button('Launch', lambda: view.launch(index))
            row.addWidget(self.use)
            row.addWidget(self.launch)
        self.more = _button('•••', lambda: self._menu(self.more.mapToGlobal(QPoint(0, self.more.height()))))
        self.more.setToolTip('Change cookie or remove')
        self.more.setAccessibleName('More')
        self.more.setFixedWidth(40)
        row.addWidget(self.more)

    def refresh(self, active: str) -> None:
        profile = profiles.get(self.name.lower())
        in_use = bool(active) and self.name.lower() == active.lower()
        self.set_active(in_use)
        self.avatar.show_account(self.name, profile.head if profile else b'')
        self.title.setText(profile.display if profile else self.name)
        self.setToolTip(f'@{self.name}')
        if self._expired:
            self.status.setText('Login expired')
            style_text(self.status, tone='error', point_size=9)
        elif in_use:
            self.status.setText('● In use')
            style_text(self.status, tone='success', point_size=9)
        else:
            self.status.setText(f'@{self.name}')
            style_text(self.status, tone='muted', point_size=9)
        if self.use is not None:
            self.use.setVisible(not in_use)

    def matches(self, text: str) -> bool:
        return text in self.name.lower() or text in self.title.text().lower()

    def _use(self) -> None:
        if not self.active and not self._expired:
            self.flash()
            self._view.tab.switch_account(self._index)

    def _menu(self, pos: QPoint) -> None:
        self._view.tab.show_account_menu(self._index, pos)

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        # The menu can delete this card, so nothing may touch it afterwards
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._use()
        elif event.button() == Qt.MouseButton.RightButton:
            self._menu(event.globalPosition().toPoint())


class _AccountsView(QWidget):
    """The page: profile and play panels, toolbar, and the account cards."""

    _profiles_ready = Signal(object)

    def __init__(self, tab: RandoStuffTab) -> None:
        super().__init__()
        self.tab = tab
        self._cards: list[_AccountCard] = []
        self._loading: set[str] = set()
        controls = tab.take_account_controls()
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self._profile_panel(), 5)
        top.addWidget(self._play_panel(controls), 6)
        page.addLayout(top)
        page.addLayout(self._toolbar(controls))

        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, CardFrame.LIFT, 0, 0)  # room for the hover lift
        self._grid.setSpacing(10)
        for column in range(_COLUMNS):
            self._grid.setColumnStretch(column, 1)
        page.addLayout(self._grid)
        self._empty = muted_label()
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setContentsMargins(0, 24, 0, 24)
        page.addWidget(self._empty)

        self._profiles_ready.connect(self._loaded)  # queued from the loader thread
        self._rebuild_soon = QTimer(self)
        self._rebuild_soon.setSingleShot(True)
        self._rebuild_soon.timeout.connect(self.rebuild)
        model = controls['list'].model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset, model.dataChanged):
            signal.connect(self._schedule_rebuild)  # a bound method disconnects with this page
        tab.selected_account_changed.connect(self._refresh)
        self.rebuild()

    # Layout

    def _profile_panel(self) -> QWidget:
        frame, column = panel(14, 10)
        row = QHBoxLayout()
        row.setSpacing(14)
        self._body = _Avatar(118)
        row.addWidget(self._body)
        text = QVBoxLayout()
        text.setSpacing(2)
        self._name = title_label('', 14)
        self._name.setWordWrap(False)
        self._name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._handle = QLabel()
        style_text(self._handle, tone='muted', point_size=9)
        self._state = QLabel()
        self._joined = QLabel()
        style_text(self._joined, tone='muted', point_size=9)
        self._copy_id = _button('Copy User ID', self._copy_user_id)
        text.addWidget(self._name)
        text.addWidget(self._handle)
        text.addWidget(self._state)
        text.addWidget(self._joined)
        text.addStretch(1)
        text.addWidget(self._copy_id, 0, Qt.AlignmentFlag.AlignLeft)
        row.addLayout(text, 1)
        column.addLayout(row)
        tiles = QHBoxLayout()
        tiles.setSpacing(8)
        self._tiles = {kind: _Tile(label) for kind, label in COUNTS}
        for tile in self._tiles.values():
            tiles.addWidget(tile, 1)
        column.addLayout(tiles)
        return frame

    def _play_panel(self, controls: dict[str, QWidget]) -> QWidget:
        frame, column = panel(14, 8)
        self._play_title = title_label('Play', 11)
        column.addWidget(self._play_title)
        hint = muted_label('Leave the link empty to just open Roblox.')
        column.addWidget(hint)
        launch, follow, target = controls['launch'], controls['follow'], controls['follow_input']
        assert isinstance(launch, QPushButton)
        assert isinstance(follow, QPushButton)
        assert isinstance(target, QLineEdit)
        # Both need a switched account; the page switches to the shown one first
        launch.clicked.disconnect()
        launch.clicked.connect(lambda: self._play(self.tab.launch_account))
        follow.clicked.disconnect()
        follow.clicked.connect(lambda: self._play(self.tab.follow_user))
        target.returnPressed.disconnect()
        target.returnPressed.connect(lambda: self._play(self.tab.follow_user))
        width = max(launch.sizeHint().width(), follow.sizeHint().width()) + 20
        for button in (launch, follow):
            button.setMinimumWidth(width)
        grid = QGridLayout()
        grid.setSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.addWidget(controls['game_link'], 0, 0, 1, 2)
        grid.addWidget(launch, 0, 2)
        grid.addWidget(controls['subplace'], 1, 0)
        grid.addWidget(controls['job_id'], 1, 1)
        grid.addWidget(target, 2, 0, 1, 2)
        grid.addWidget(follow, 2, 2)
        column.addLayout(grid)
        column.addStretch(1)
        return frame

    def _toolbar(self, controls: dict[str, QWidget]) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self._heading = title_label('Accounts', 13)
        self._heading.setWordWrap(False)
        row.addWidget(self._heading)
        row.addSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText('Search accounts')
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda _text: self._arrange())
        row.addWidget(self._search, 1)
        row.addWidget(controls['import'])
        row.addWidget(controls['add'])
        return row

    # Actions

    def _play(self, action: Callable[[], object]) -> None:
        """Launch or follow as the account the profile panel shows."""
        active = self.tab.active_account.lower()
        names = [name.lower() for name in self.tab.account_names()]
        if active in names:
            self._play_as(names.index(active), action)
        elif active:
            show_toast(self, 'Account not saved', 'Add this account first, then launch with it.')
        else:
            show_toast(self, 'No account in use', 'Pick an account below first.')

    def launch(self, index: int) -> None:
        self._play_as(index, self.tab.launch_account)

    def _play_as(self, index: int, action: Callable[[], object]) -> None:
        # A failed switch reports itself; never go on with the previous account
        if self.tab.switch_account(index):
            action()

    def _copy_user_id(self) -> None:
        profile = profiles.get(self.tab.active_account.lower())
        if profile is not None:
            QGuiApplication.clipboard().setText(str(profile.user_id))
            self._copy_id.setText('Copied')
            QTimer.singleShot(1200, self._copy_id, lambda: self._copy_id.setText('Copy User ID'))

    # Content

    def _schedule_rebuild(self, *_args: object) -> None:
        self._rebuild_soon.start(0)

    def rebuild(self) -> None:
        for card in self._cards:
            self._grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self._cards = [
            _AccountCard(self, index, name, expired=self.tab.account_expired(index))
            for index, name in enumerate(self.tab.account_names())
        ]
        count = len(self._cards)
        self._heading.setText(f'Accounts ({count})' if count else 'Accounts')
        self._refresh()
        self._arrange()

    def _arrange(self) -> None:
        """Place the cards that match the search."""
        text = self._search.text().strip().lower().removeprefix('@')
        shown = 0
        for card in self._cards:
            self._grid.removeWidget(card)
            visible = card.matches(text)
            if visible:
                self._grid.addWidget(card, shown // _COLUMNS, shown % _COLUMNS)
                shown += 1
            card.setVisible(visible)
        self._empty.setText(
            'No account matches your search.' if self._cards else 'No accounts yet. Click "Add Account" to save one.'
        )
        self._empty.setVisible(shown == 0)

    def _refresh(self, *_args: object) -> None:
        """Show the account in use and load what is still missing."""
        self._show()
        self._load_missing()

    def _show(self) -> None:
        active = self.tab.active_account
        self._show_profile(active)
        for card in self._cards:
            card.refresh(active)

    def _load_missing(self) -> None:
        active = self.tab.active_account
        names = [card.name for card in self._cards]
        if active and active.lower() not in {name.lower() for name in names}:
            names.append(active)
        wanted = {name.lower() for name in names if name.lower() not in profiles}
        profile = profiles.get(active.lower())
        if active and (profile is None or not profile.complete):
            wanted.add(f'details:{active.lower()}')
        wanted -= self._loading
        if wanted:
            self._loading |= wanted
            threading.Thread(
                target=self._load, args=(names, active, wanted), name='MVSDsionProfiles', daemon=True
            ).start()

    def _load(self, names: list[str], active: str, wanted: set[str]) -> None:
        with contextlib.suppress(RuntimeError), open_session() as session:  # the window may close meanwhile
            load_profiles(session, names)
            self._profiles_ready.emit(set())  # names and heads first, the details take longer
            profile = profiles.get(active.lower())
            if profile is not None and not profile.complete:
                load_details(session, profile)
            self._profiles_ready.emit(wanted)

    def _loaded(self, done: set[str]) -> None:
        # What failed is tried again when the tab is next shown or an account is picked
        self._loading -= done
        self._show()
        self._arrange()  # display names can match the search too

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._load_missing()

    def _show_profile(self, active: str) -> None:
        profile = profiles.get(active.lower())
        self._body.show_account(active, (profile.body or profile.head) if profile else b'')
        shown = profile.display if profile else active
        self._name.setText(shown or 'No account in use')
        self._handle.setText(f'@{active}' if active else 'Pick an account below.')
        self._state.setText('● In use' if active else '')
        style_text(self._state, tone='success', point_size=9)
        self._joined.setText(f'Joined {profile.joined}' if profile and profile.joined else '')
        self._copy_id.setVisible(profile is not None)
        for kind, tile in self._tiles.items():
            count = profile.counts.get(kind) if profile else None
            tile.value.setText('–' if count is None else _short(count))
        self._play_title.setText(f'Play as {shown}' if active else 'Play')


def build_accounts_page(body: QVBoxLayout, tab: RandoStuffTab) -> None:
    """Fill MVSDsion's Accounts tab."""
    body.addWidget(_AccountsView(tab))
