"""MVSDsion's Accounts tab: Fleasion's account manager controls in two clear cards."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from fleasion.widgets.text import style_text

from .collapsible_section import CollapsibleSection

if TYPE_CHECKING:
    from .rando_stuff_tab import RandoStuffTab


def _muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    style_text(label, tone='muted', point_size=9)
    return label


def _heading(text: str) -> QLabel:
    label = QLabel(text)
    style_text(label, point_size=10, bold=True)
    return label


def build_accounts_page(body: QVBoxLayout, tab: RandoStuffTab) -> None:
    """Lay the Account Manager out as 'Your accounts' and 'Join a game'."""
    controls = tab.take_account_controls()

    # Your accounts: the list beside what is selected and what to do with it
    accounts = CollapsibleSection('Your accounts', expanded=True)
    accounts_body = QWidget()
    row = QHBoxLayout(accounts_body)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(16)
    account_list = controls['list']
    account_list.setMinimumWidth(220)
    account_list.setMaximumWidth(280)
    account_list.setMinimumHeight(200)
    row.addWidget(account_list)

    details = QVBoxLayout()
    details.setSpacing(8)
    selected = controls['selected']
    style_text(selected, point_size=11, bold=True)
    details.addWidget(selected)
    details.addWidget(
        _muted(
            'Switch makes Roblox on this PC play with the selected account. '
            'Right-click an account to update its login or remove it.'
        )
    )
    buttons = QHBoxLayout()
    buttons.setSpacing(8)
    for key in ('switch', 'add', 'import'):
        buttons.addWidget(controls[key])
    buttons.addStretch()
    details.addLayout(buttons)
    details.addStretch()
    row.addLayout(details, 1)
    accounts.add_widget(accounts_body)
    body.addWidget(accounts)

    # Join a game as the selected account, or follow a player into theirs
    join = CollapsibleSection('Join a game', expanded=True)
    join_body = QWidget()
    column = QVBoxLayout(join_body)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(8)
    column.addWidget(_heading('Game link'))
    column.addWidget(controls['game_link'])
    ids = QHBoxLayout()
    ids.setSpacing(8)
    for key in ('subplace', 'job_id'):
        controls[key].setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        ids.addWidget(controls[key], 1)
    column.addLayout(ids)
    launch_row = QHBoxLayout()
    launch_row.addWidget(_muted('Launch starts Roblox signed in as the selected account.'), 1)
    launch_row.addWidget(controls['launch'])
    column.addLayout(launch_row)

    column.addSpacing(6)
    column.addWidget(_heading('Follow a player'))
    follow = QHBoxLayout()
    follow.setSpacing(8)
    follow.addWidget(controls['follow_input'], 1)
    follow.addWidget(controls['follow'])
    column.addLayout(follow)
    join.add_widget(join_body)
    body.addWidget(join)
