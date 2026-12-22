"""Quick start instructions that name the dashboard's real, translated controls."""

from __future__ import annotations

from html import escape
from typing import Final, override

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QLabel

from fleasion.localization import verbatim
from fleasion.utils import APP_NAME

from .page import SetupPage, card, paragraph

BADGE_SIZE: Final = 28
"""Diameter of the numbered circle beside each step."""

STEP_SPACING: Final = 24
"""Gap between steps, and between a badge and its text."""


def _badge(number: int) -> QLabel:
    """A filled accent circle showing a step number."""
    badge = QLabel(str(number))
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setFixedSize(BADGE_SIZE, BADGE_SIZE)
    badge.setStyleSheet(
        'background: palette(highlight); color: palette(highlighted-text);'
        f'border-radius: {BADGE_SIZE // 2}px; font-weight: bold;'
    )
    return badge


def _control(text: str) -> str:
    """A control's label, bold so it stands out inside a sentence."""
    return f'<b>{escape(text)}</b>'


class GuidePage(SetupPage):
    def __init__(self) -> None:
        super().__init__()
        self.find_asset = paragraph()
        self.replace_asset = paragraph()
        self.clear_cache = paragraph()

        steps = QGridLayout()
        steps.setSpacing(STEP_SPACING)
        steps.setColumnStretch(1, 1)
        for row, step in enumerate((self.find_asset, self.replace_asset, self.clear_cache)):
            steps.addWidget(_badge(row + 1), row, 0)
            steps.addWidget(step, row, 1)
        self.body.addWidget(card(steps))

    @override
    def translate(self) -> None:
        # MVSDsion's own workflow (Fleasion's Replacer steps name tabs MVSDsion hides);
        # English like the rest of MVSDsion's own pages
        self.set_heading(
            verbatim(f'Welcome to {APP_NAME}'),
            verbatim('New looks for your weapons in MVSD. Only you see them; other players see the normal weapons.'),
        )
        self.find_asset.setText(
            verbatim(f'Press {_control("Sync")} at the bottom to load the newest skins from the website.')
        )
        self.replace_asset.setText(
            verbatim(
                f'In {_control("Skins")}, click {_control("Enable")} on the skins you want. '
                'The small picture on a skin chooses which version of the weapon it replaces.'
            )
        )
        self.clear_cache.setText(
            verbatim(
                f'Close Roblox, press {_control("Clear Cache")}, then join MVSD. '
                f'Keep {APP_NAME} open while you play.'
            )
        )
