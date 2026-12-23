"""Bottom-left glass popup that offers to install a new MVSDsion release."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..utils.logging import log_buffer
from ..utils.paths import program_executable
from .mvsdsion_common import CardFrame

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


def _download_program(url: str, sha256: str, target: Path) -> bool:
    """Download the release program; keep it only if complete and built for this system."""
    import requests

    magic = b'\x7fELF' if sys.platform.startswith('linux') else b'MZ'
    digest = hashlib.sha256()
    size = 0
    try:
        with requests.get(url, stream=True, timeout=(10, 120)) as response:
            response.raise_for_status()
            with target.open('wb') as handle:
                for chunk in response.iter_content(1 << 16):
                    handle.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            expected = int(response.headers.get('Content-Length') or 0)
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


def _install_update(url: str, sha256: str, program: str) -> bool:
    """Download the new release and have it replace *program* once MVSDsion has closed."""
    new_file = Path(f'{program}.update')  # same folder, so the swap is a plain rename
    if not _download_program(url, sha256, new_file):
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
    helper = Path(tempfile.gettempdir()) / 'mvsdsion-update.cmd'
    helper.write_text(_WINDOWS_HELPER, encoding='ascii')
    subprocess.Popen(  # noqa: S603
        [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', f'.\\{helper.name}'],
        cwd=helper.parent,
        env=environment,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )


class UpdateToast(CardFrame):
    """Glass card at the bottom-left: a new version or beta, with Install and Later."""

    _progress = Signal(str)
    _installed = Signal()
    _failed = Signal()

    def __init__(
        self, parent: QWidget, release: ReleaseCandidate, exit_app: Callable[[], None]
    ) -> None:
        super().__init__(parent)
        self.expressive = True
        self.solid = True  # it covers the page: nothing may show through
        self._html_url = release.html_url
        self._asset_url = release.asset_url
        self._sha256 = release.sha256
        # Running from source, or no file for this system: only the page can help
        self._program = _installed_program() if release.asset_url else ''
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
        note = (
            'Install it now and MVSDsion restarts.'
            if self._program
            else 'This copy cannot update itself. Get the new version from its page.'
        )
        self._note = QLabel(f'A beta can still have bugs. {note}' if beta else note)
        self._note.setWordWrap(True)
        self._note.setStyleSheet('color: palette(placeholder-text);')
        layout.addWidget(self._note)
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
        self._installed.connect(exit_app)  # pyright: ignore[reportUnknownMemberType]
        self._failed.connect(self._on_failed)  # pyright: ignore[reportUnknownMemberType]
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
        if not self._program:
            webbrowser.open(self._html_url)
            self.close()
            return
        self._install.setEnabled(False)
        self._later.setEnabled(False)
        self._progress.emit('Downloading the update...')
        threading.Thread(target=self._install_worker, name='MVSDsionUpdate', daemon=True).start()

    def _on_failed(self) -> None:
        self._note.setText('Update failed. Opening the download page instead.')
        self._later.setText('Close')
        self._later.setEnabled(True)
        webbrowser.open(self._html_url)

    def _install_worker(self) -> None:
        if not _install_update(self._asset_url, self._sha256, self._program):
            self._failed.emit()
            return
        self._progress.emit('Restarting MVSDsion...')
        # A signal reaches the GUI thread; a timer started in this thread never fires
        self._installed.emit()
