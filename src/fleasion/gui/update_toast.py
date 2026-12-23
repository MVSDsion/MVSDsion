"""Bottom-left glass popup that offers to install a new MVSDsion release."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..utils.integration.windows_app import start_helper
from ..utils.logging import log_buffer
from ..utils.paths import program_executable
from .toast import FrostedCard

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..utils.updates.resolver import ReleaseCandidate

_MARGIN = 16


# Windows locks a running .exe, and a one-file program reads itself until it has closed,
# so a small script swaps the file afterwards. The paths come from the environment:
# they may hold any character.
_WINDOWS_HELPER = r"""@echo off
set tries=0
:swap
move /y "%MVSDSION_UPDATE_NEW%" "%MVSDSION_UPDATE_TARGET%" >nul 2>&1 && goto run
set /a tries+=1
if %tries% geq 120 goto run
ping -n 2 127.0.0.1 >nul
goto swap
:run
if exist "%MVSDSION_UPDATE_NEW%" del "%MVSDSION_UPDATE_NEW%"
for %%I in ("%MVSDSION_UPDATE_TARGET%") do start "" /d "%%~dpI." "%%~I"
del "%~f0"
"""
_LINUX_HELPER = """tries=0
while kill -0 "$MVSDSION_UPDATE_PID" 2>/dev/null && [ $tries -lt 120 ]; do
    sleep 1
    tries=$((tries + 1))
done
mv -f "$MVSDSION_UPDATE_NEW" "$MVSDSION_UPDATE_TARGET"
exec "$MVSDSION_UPDATE_TARGET"
"""


def _installed_program() -> str:
    """The MVSDsion program file to replace, or '' when running from source."""
    return program_executable() if getattr(sys, 'frozen', False) else ''


def _download_program(
    url: str, sha256: str, target: Path, on_progress: Callable[[int, int], None]
) -> bool:
    """Download the release program; keep it only if complete and built for this system."""
    import requests

    magic = b'\x7fELF' if sys.platform.startswith('linux') else b'MZ'
    digest = hashlib.sha256()
    size = 0
    try:
        with requests.get(url, stream=True, timeout=(10, 120)) as response:
            response.raise_for_status()
            expected = int(response.headers.get('Content-Length') or 0)
            with target.open('wb') as handle:
                for chunk in response.iter_content(1 << 16):
                    handle.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    on_progress(size, expected)
        with target.open('rb') as handle:
            start = handle.read(len(magic))
    except (requests.RequestException, OSError) as exc:
        log_buffer.log('Update', f'Download failed: {exc}')
        target.unlink(missing_ok=True)
        return False
    damaged = (expected and size != expected) or (sha256 and digest.hexdigest() != sha256)
    if size < 1_000_000 or damaged or start != magic:
        log_buffer.log('Update', 'Downloaded file is damaged or not a program for this system')
        target.unlink(missing_ok=True)
        return False
    return True


def _install_update(
    url: str, sha256: str, program: str, on_progress: Callable[[int, int], None]
) -> bool:
    """Download the new release and have it replace *program* once MVSDsion has closed."""
    new_file = Path(f'{program}.update')  # same folder, so the swap is a plain rename
    if not _download_program(url, sha256, new_file, on_progress):
        return False
    try:
        new_file.chmod(0o755)
        _start_helper(new_file, program)
    except OSError as exc:
        log_buffer.log('Update', f'Could not start the update helper: {exc}')
        new_file.unlink(missing_ok=True)
        return False
    return True


def _start_helper(new_file: Path, program: str) -> None:
    environment = {
        **os.environ,
        'MVSDSION_UPDATE_NEW': str(new_file),
        'MVSDSION_UPDATE_TARGET': program,
        'MVSDSION_UPDATE_PID': str(os.getpid()),
        # The new program must not look for its files in this one's unpacked folder
        'PYINSTALLER_RESET_ENVIRONMENT': '1',
    }
    if sys.platform.startswith('linux'):
        library_path = environment.pop('LD_LIBRARY_PATH_ORIG', '')
        environment.pop('LD_LIBRARY_PATH', None)
        if library_path:
            environment['LD_LIBRARY_PATH'] = library_path
        subprocess.Popen(  # noqa: S603
            ['/bin/sh', '-c', _LINUX_HELPER], env=environment, start_new_session=True
        )
        return
    start_helper('mvsdsion-update.cmd', _WINDOWS_HELPER, environment)


class UpdateToast(FrostedCard):
    """Glass card at the bottom-left: a new version or beta, with Install and Later."""

    _progress = Signal(str)
    _downloaded = Signal(int, int)
    _installed = Signal()
    _failed = Signal()

    def __init__(
        self, parent: QWidget, release: ReleaseCandidate, exit_app: Callable[[], None]
    ) -> None:
        super().__init__(parent)
        self.expressive = True
        self.veil = 150  # it stays over the page: its text must be easy to read
        self._html_url = release.html_url
        self._asset_url = release.asset_url
        self._sha256 = release.sha256
        # Running from source, or no file for this system: only the page can help
        self._program = _installed_program() if release.asset_url else ''
        self.setFixedWidth(340)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        beta = release.is_prerelease
        kind = 'Beta release: ' if beta else ''
        title = QLabel(f'{kind}MVSDsion {release.version} is available')
        title.setWordWrap(True)
        title.setStyleSheet('font-weight: 600;')
        layout.addWidget(title)
        note = (
            'Install it now and MVSDsion restarts.'
            if self._program
            else 'This copy cannot update itself. Get the new version from its page.'
        )
        self._note = QLabel(f'A beta can still have bugs. {note}' if beta else note)
        self._note.setWordWrap(True)
        self._note.setStyleSheet('color: palette(placeholder-text);')
        layout.addWidget(self._note)
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        self._bar.setStyleSheet(
            'QProgressBar { background: rgba(127, 127, 127, 70); border: none; border-radius: 4px; }'
            'QProgressBar::chunk { background: palette(highlight); border-radius: 4px; }'
        )
        self._bar.hide()
        layout.addWidget(self._bar)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._later = QPushButton('Later')
        self._later.clicked.connect(self.close)  # pyright: ignore[reportUnknownMemberType]
        buttons.addWidget(self._later)
        self._install = QPushButton('Install' if self._program else 'Open page')
        self._install.clicked.connect(self._on_install)  # pyright: ignore[reportUnknownMemberType]
        buttons.addWidget(self._install)
        layout.addLayout(buttons)
        self._progress.connect(self._note.setText)  # pyright: ignore[reportUnknownMemberType]
        self._downloaded.connect(self._show_downloaded)  # pyright: ignore[reportUnknownMemberType]
        self._installed.connect(exit_app)  # pyright: ignore[reportUnknownMemberType]
        self._failed.connect(self._on_failed)  # pyright: ignore[reportUnknownMemberType]
        parent.installEventFilter(self)
        self._frost_timer = QTimer(self)
        self._frost_timer.setSingleShot(True)
        # After a new page has faded in. Never straight from a resize: taking the picture
        # can resize a hidden window, which would start the next picture
        self._frost_timer.setInterval(450)
        self._frost_timer.timeout.connect(self.refresh_frost)  # pyright: ignore[reportUnknownMemberType]
        for tabs in parent.findChildren(QTabWidget):
            tabs.currentChanged.connect(self._frost_timer.start)  # pyright: ignore[reportUnknownMemberType]
        self._reposition()
        self.refresh_frost()
        self.show()
        self.raise_()

    def eventFilter(self, a0: object, a1: object) -> bool:  # noqa: N802
        if a0 is self.parent() and a1 is not None and int(a1.type()) == 14:  # QEvent.Resize
            self._reposition()
        return False

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.resize(self.width(), self.heightForWidth(self.width()))
            self.move(_MARGIN, parent.height() - self.height() - _MARGIN)
            self._frost_timer.start()

    def _on_install(self) -> None:
        if not self._program:
            webbrowser.open(self._html_url)
            self.close()
            return
        self._install.hide()
        self._later.hide()
        self._note.setText('Downloading the update...')
        self._bar.setRange(0, 0)
        self._bar.show()
        self._reposition()
        threading.Thread(target=self._install_worker, name='MVSDsionUpdate', daemon=True).start()

    def _on_failed(self) -> None:
        self._note.setText('Update failed. Opening the download page instead.')
        self._later.setText('Close')
        self._later.show()
        self._bar.hide()
        self._reposition()
        webbrowser.open(self._html_url)

    def _show_downloaded(self, done: int, total: int) -> None:
        self._bar.setRange(0, total)  # 0 when the size is unknown: the bar just keeps moving
        self._bar.setValue(done)
        size = f'{done / 1e6:.0f} of {total / 1e6:.0f} MB' if total else f'{done / 1e6:.0f} MB'
        self._note.setText(f'Downloading the update: {size}')

    def _install_worker(self) -> None:
        if not _install_update(
            self._asset_url, self._sha256, self._program, self._downloaded.emit
        ):
            self._failed.emit()
            return
        self._progress.emit('Restarting MVSDsion...')
        # A signal reaches the GUI thread; a timer started in this thread never fires
        self._installed.emit()
