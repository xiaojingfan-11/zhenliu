from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .processes import hidden_process_options


class ToolExecutionError(RuntimeError):
    """Raised when an external media tool exits unsuccessfully."""


@dataclass(frozen=True)
class ToolResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


def run_checked(
    argv: Sequence[str | Path],
    *,
    cwd: str | Path | None = None,
    timeout_seconds: int | None = None,
) -> ToolResult:
    """Run one executable without a shell and return captured UTF-8 output."""

    command = tuple(str(part) for part in argv)
    if not command or not command[0].strip():
        raise ValueError("argv must contain an executable")

    try:
        completed = subprocess.run(
            command,
            cwd=None if cwd is None else str(cwd),
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            shell=False,
            timeout=timeout_seconds,
            **hidden_process_options(),
        )
    except FileNotFoundError as exc:
        raise ToolExecutionError(f"tool not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolExecutionError(
            f"tool timed out after {timeout_seconds}s: {command[0]}"
        ) from exc

    result = ToolResult(
        argv=command,
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )
    if result.returncode != 0:
        detail = result.stderr.strip()[-4000:] or result.stdout.strip()[-4000:]
        raise ToolExecutionError(
            f"{command[0]} exited with code {result.returncode}: {detail}"
        )
    return result
