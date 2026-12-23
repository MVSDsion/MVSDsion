"""``--uninstall``: what the Windows "Apps" list runs to remove MVSDsion."""

from __future__ import annotations

import ctypes
import sys

from fleasion.app.process_control import request_other_fleasion_instances_exit
from fleasion.app.repairs import run_privileged_hosts_cleanup
from fleasion.proxy.startup import proxy_certs
from fleasion.proxy.system import hosts_file, trust_store
from fleasion.utils.integration import windows_app
from fleasion.utils.logging import log_buffer
from fleasion.utils.metadata import APP_NAME
from fleasion.utils.paths import CONFIG_DIR

_MB_ICONWARNING = 0x30
_MB_ICONINFORMATION = 0x40
_MB_SETFOREGROUND = 0x10000


def uninstall_application(*, quiet: bool = False) -> int:
    """Remove the program and everything it registered; settings and accounts stay."""
    if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
        return 1

    def tell(text: str, icon: int) -> None:
        log_buffer.log('Uninstall', text)
        if not quiet:
            ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, icon | _MB_SETFOREGROUND)

    # A clean exit puts Roblox's files and the hosts file back
    if not request_other_fleasion_instances_exit(30.0):
        tell(f'{APP_NAME} is still running. Close it, then uninstall again.', _MB_ICONWARNING)
        return 1
    leftovers: list[str] = []
    if hosts_file.has_stale_hosts_entries() and not run_privileged_hosts_cleanup():
        leftovers.append('its lines in the Windows hosts file')
    if not trust_store.remove_ca_from_windows_root(proxy_certs.current_proxy_ca_dir() / 'ca.crt'):
        leftovers.append('its certificate in the Windows certificate store')
    try:
        windows_app.unregister_app()
        windows_app.delete_program_after_exit()
    except OSError as exc:
        tell(f'{APP_NAME} could not be removed completely: {exc}', _MB_ICONWARNING)
        return 1

    text = f'{APP_NAME} was uninstalled.\n\nYour settings and accounts are still in\n{CONFIG_DIR}'
    if leftovers:
        text += f'\n\nWithout administrator rights these stayed: {", ".join(leftovers)}.'
    tell(text, _MB_ICONWARNING if leftovers else _MB_ICONINFORMATION)
    return 0
