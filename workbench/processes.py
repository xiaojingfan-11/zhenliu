from __future__ import annotations

"""Cross-platform subprocess options for GUI-owned background tools."""

import os
import subprocess
from typing import Any


def hidden_process_options() -> dict[str, Any]:
    """Hide Windows consoles while keeping captured logs and exit codes."""

    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        "startupinfo": startupinfo,
        "creationflags": subprocess.CREATE_NO_WINDOW,
    }
