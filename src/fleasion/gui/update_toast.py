"""Bottom-left glass popup that offers to install a new MVSDsion release."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import webbrowser
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..utils.logging import log_buffer
from .mvsdsion_common import CardFrame

_MARGIN = 16


def _launcher_exe() -> str:
    """The MVSDsion .exe to replace, or '' when running from source."""
    launcher = os.environ.get('MVSDSION_LAUNCHER', '')
    return launcher if launcher.lower().endswith('.exe') and Path(launcher).is_file() else ''


def _download_exe(url: str) -> Path | None:
    """Download the release .exe to a temp file; return it only if it looks like a PE binary."""
    import requests

    target = Path(tempfile.gettempdir()) / 'MVSDsion-update.exe'
    try:
        with requests.get(url, stream=True, timeout=(10, 120)) as response:
            response.raise_for_status()
            with target.open('wb') as handle:
                for chunk in response.iter_content(1 << 16):
                    handle.write(chunk)
    except (requests.RequestException, OSError) as exc:
        log_buffer.log('Update', f'Download failed: {exc}')
        return None
    if target.stat().st_size < 1_000_000 or target.read_bytes()[:2] != b'MZ':
        log_buffer.log('Update', 'Downloaded file is not a valid Windows program')
        return None
    return target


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
    """Glass card at the bottom-left: 'A new version is ready' with Install and Later."""

    _progress = Signal(str)

    def __init__(self, parent: QWidget, tag: str, html_url: str, asset_url: str) -> None:
        super().__init__(parent)
        self.expressive = True
        self._html_url = html_url
        self._asset_url = asset_url
        self.setFixedWidth(320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        title = QLabel(f'MVSDsion {tag} is available')
        title.setStyleSheet('font-weight: 600;')
        layout.addWidget(title)
        self._note = QLabel('Install it now and MVSDsion restarts.')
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
        target = _launcher_exe()
        if not target or not self._asset_url:
            # Running from source (or no .exe asset): just open the download page
            webbrowser.open(self._html_url)
            self.close()
            return
        self._install.setEnabled(False)
        self._later.setEnabled(False)
        self._progress.emit('Downloading the update...')
        threading.Thread(target=self._install_worker, args=(target,), name='MVSDsionUpdate', daemon=True).start()

    def _install_worker(self, target: str) -> None:
        new_exe = _download_exe(self._asset_url)
        if new_exe is None or not _swap_and_restart(new_exe, target):
            self._progress.emit('Update failed. Opening the download page instead.')
            webbrowser.open(self._html_url)
            return
        self._progress.emit('Restarting MVSDsion...')
        QTimer.singleShot(400, self._quit)

    @staticmethod
    def _quit() -> None:
        app = QApplication.instance()
        if app is not None:
            app.quit()
