"""Bottom-left glass popup that offers to install a new MVSDsion release."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..utils.logging import log_buffer
from .mvsdsion_common import CardFrame

if TYPE_CHECKING:
    from ..utils.updates.resolver import ReleaseCandidate

_MARGIN = 16


def _installed_program() -> str:
    """The MVSDsion program file to replace, or '' when running from source."""
    if sys.platform.startswith('linux'):
        return sys.executable if getattr(sys, 'frozen', False) else ''
    launcher = os.environ.get('MVSDSION_LAUNCHER', '')
    return launcher if launcher.lower().endswith('.exe') and Path(launcher).is_file() else ''


def _download_program(url: str, target: Path) -> bool:
    """Download the release program; keep it only if complete and built for this system."""
    import requests

    magic = b'\x7fELF' if sys.platform.startswith('linux') else b'MZ'
    try:
        with requests.get(url, stream=True, timeout=(10, 120)) as response:
            response.raise_for_status()
            with target.open('wb') as handle:
                for chunk in response.iter_content(1 << 16):
                    handle.write(chunk)
            expected = int(response.headers.get('Content-Length') or 0)
        size = target.stat().st_size
        with target.open('rb') as handle:
            start = handle.read(len(magic))
    except (requests.RequestException, OSError) as exc:
        log_buffer.log('Update', f'Download failed: {exc}')
        target.unlink(missing_ok=True)
        return False
    if size < 1_000_000 or (expected and size != expected) or start != magic:
        log_buffer.log('Update', 'Downloaded file is incomplete or not a program for this system')
        target.unlink(missing_ok=True)
        return False
    return True


def _install_update(url: str, program: str) -> bool:
    """Put the new release in place of *program* and get it started."""
    if not sys.platform.startswith('linux'):
        new_exe = Path(tempfile.gettempdir()) / 'MVSDsion-update.exe'
        return _download_program(url, new_exe) and _swap_and_restart(new_exe, program)

    # Linux lets a running program be replaced; the rename needs the same folder
    new_file = Path(f'{program}.update')
    try:
        if not _download_program(url, new_file):
            return False
        new_file.chmod(0o755)
        new_file.replace(program)
    except OSError as exc:
        log_buffer.log('Update', f'Could not replace {program}: {exc}')
        return False
    from ..app.restart import restart_fleasion_normally

    return restart_fleasion_normally()


def _swap_and_restart(new_exe: Path, target_exe: str) -> bool:
    """Replace the running .exe after this process exits, then start it again."""
    helper = Path(tempfile.gettempdir()) / 'mvsdsion-update.cmd'
    pid = os.getpid()
    # The .exe is locked while running: wait for our PID to exit, then swap and relaunch
    script = (
        '@echo off\r\n'
        ':wait\r\n'
        f'tasklist /FI "PID eq {pid}" | find "{pid}" >nul && (timeout /t 1 /nobreak >nul & goto wait)\r\n'
        f'move /y "{new_exe}" "{target_exe}" >nul\r\n'
        f'start "" "{target_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    try:
        helper.write_text(script, encoding='ascii')
    except OSError as exc:
        log_buffer.log('Update', f'Could not write the update helper: {exc}')
        return False
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0)
    try:
        subprocess.Popen(['cmd', '/c', str(helper)], creationflags=creationflags, close_fds=True)  # noqa: S603,S607
    except OSError as exc:
        log_buffer.log('Update', f'Could not start the update helper: {exc}')
        return False
    return True


class UpdateToast(CardFrame):
    """Glass card at the bottom-left: a new version or beta, with Install and Later."""

    _progress = Signal(str)
    _installed = Signal()

    def __init__(self, parent: QWidget, release: ReleaseCandidate) -> None:
        super().__init__(parent)
        self.expressive = True
        self._html_url = release.html_url
        self._asset_url = release.asset_url
        self.setFixedWidth(320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        beta = release.is_prerelease
        kind = 'Beta release: ' if beta else ''
        title = QLabel(f'{kind}MVSDsion {release.version} is available')
        title.setWordWrap(True)
        title.setStyleSheet('font-weight: 600;')
        layout.addWidget(title)
        note = 'Install it now and MVSDsion restarts.'
        self._note = QLabel(f'A beta can still have bugs. {note}' if beta else note)
        self._note.setWordWrap(True)
        self._note.setStyleSheet('color: palette(placeholder-text);')
        layout.addWidget(self._note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._later = QPushButton('Later')
        self._later.clicked.connect(self.close)  # pyright: ignore[reportUnknownMemberType]
        buttons.addWidget(self._later)
        self._install = QPushButton('Install')
        self._install.clicked.connect(self._on_install)  # pyright: ignore[reportUnknownMemberType]
        buttons.addWidget(self._install)
        layout.addLayout(buttons)
        self._progress.connect(self._note.setText)  # pyright: ignore[reportUnknownMemberType]
        self._installed.connect(self._quit)  # pyright: ignore[reportUnknownMemberType]
        parent.installEventFilter(self)
        self._reposition()
        self.show()
        self.raise_()

    def eventFilter(self, a0: object, a1: object) -> bool:  # noqa: N802
        if a0 is self.parent() and a1 is not None and int(a1.type()) == 14:  # QEvent.Resize
            self._reposition()
        return False

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.adjustSize()
            self.move(_MARGIN, parent.height() - self.height() - _MARGIN)

    def _on_install(self) -> None:
        target = _installed_program()
        if not target or not self._asset_url:
            # Running from source (or no file for this system): just open the download page
            webbrowser.open(self._html_url)
            self.close()
            return
        self._install.setEnabled(False)
        self._later.setEnabled(False)
        self._progress.emit('Downloading the update...')
        threading.Thread(target=self._install_worker, args=(target,), name='MVSDsionUpdate', daemon=True).start()

    def _install_worker(self, target: str) -> None:
        if not _install_update(self._asset_url, target):
            self._progress.emit('Update failed. Opening the download page instead.')
            webbrowser.open(self._html_url)
            return
        self._progress.emit('Restarting MVSDsion...')
        # A signal reaches the GUI thread; a timer started in this thread never fires
        self._installed.emit()

    @staticmethod
    def _quit() -> None:
        app = QApplication.instance()
        if app is not None:
            app.quit()
