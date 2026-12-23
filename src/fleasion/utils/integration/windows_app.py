"""MVSDsion's entry in the Windows "Apps" list, and the uninstall behind it."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from packaging.version import InvalidVersion, Version

from fleasion.utils.logging import log_buffer
from fleasion.utils.metadata import APP_NAME, APP_VERSION
from fleasion.utils.paths import CONFIG_DIR, program_executable
lazy import winreg  # pyright: ignore[reportMissingModuleSource]
lazy from fleasion.utils.integration import autostart, shortcuts

if TYPE_CHECKING:
    from collections.abc import Mapping

_UNINSTALL_KEY = rf'Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_NAME}'
_NOTIFICATION_KEY = rf'Software\Classes\AppUserModelId\{APP_NAME}.Notifications'

# The program is locked until its last process has ended
_REMOVE_HELPER = r"""@echo off
set tries=0
:remove
del /f /q "%MVSDSION_REMOVE_PROGRAM%" >nul 2>&1
if not exist "%MVSDSION_REMOVE_PROGRAM%" goto done
set /a tries+=1
if %tries% geq 120 goto done
ping -n 2 127.0.0.1 >nul
goto remove
:done
if exist "%MVSDSION_REMOVE_FOLDER%" rmdir /s /q "%MVSDSION_REMOVE_FOLDER%"
del "%~f0"
"""


def start_helper(name: str, script: str, environment: Mapping[str, str]) -> None:
    """Run a batch script that outlives this process. Raises OSError."""
    helper = Path(tempfile.gettempdir()) / name
    helper.write_text(script, encoding='ascii')
    subprocess.Popen(  # noqa: S603
        [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', f'.\\{helper.name}'],
        cwd=helper.parent,
        env={**os.environ, **environment},
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )


def _registered() -> tuple[str, str]:
    """The registered copy as (program file, version)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _UNINSTALL_KEY) as key:
            return (
                str(winreg.QueryValueEx(key, 'DisplayIcon')[0]),
                str(winreg.QueryValueEx(key, 'DisplayVersion')[0]),
            )
    except OSError:
        return '', ''


def is_main_copy() -> bool:
    """Whether this copy may stand for MVSDsion in Windows.

    Source checkouts never do, nor does an old release while a newer one is registered.
    """
    if not getattr(sys, 'frozen', False):
        return False
    program, version = _registered()
    if not program or program == program_executable() or not Path(program).is_file():
        return True
    try:
        return Version(version) <= Version(APP_VERSION)
    except InvalidVersion:
        return True


def register_app() -> None:
    """List this program under Settings > Apps, where Windows can uninstall it."""
    program = Path(program_executable())
    texts = {
        'DisplayName': APP_NAME,
        'DisplayVersion': APP_VERSION,
        'DisplayIcon': str(program),
        'Publisher': APP_NAME,
        'InstallLocation': str(program.parent),
        'UninstallString': f'"{program}" --uninstall',
        'QuietUninstallString': f'"{program}" --uninstall --quiet',
    }
    try:
        numbers = {'EstimatedSize': program.stat().st_size // 1024, 'NoModify': 1, 'NoRepair': 1}
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _UNINSTALL_KEY) as key:
            for name, text in texts.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, text)
            for name, number in numbers.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, number)
    except OSError as exc:
        log_buffer.log('DesktopIntegration', f'Could not register in the Apps list: {exc}')


def unregister_app() -> None:
    """Remove the Apps entry, the Start menu entry, autostart and the notification name."""
    for path in (_UNINSTALL_KEY, _NOTIFICATION_KEY):
        with contextlib.suppress(FileNotFoundError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    shortcuts.remove_windows_shortcut()
    autostart.remove_windows_autostart_of(program_executable())


def delete_program_after_exit() -> None:
    """Delete the program file, and what its launcher unpacked, once it has closed."""
    start_helper(
        'mvsdsion-uninstall.cmd',
        _REMOVE_HELPER,
        {
            'MVSDSION_REMOVE_PROGRAM': program_executable(),
            'MVSDSION_REMOVE_FOLDER': str(CONFIG_DIR / 'app'),
        },
    )
