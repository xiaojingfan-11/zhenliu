from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path


GIB = 1024**3


class DiskSpaceError(RuntimeError):
    """Raised when a planned write would consume the configured safety reserve."""


@dataclass(frozen=True)
class DiskCheck:
    path: Path
    total_bytes: int
    used_bytes: int
    free_bytes: int
    expected_write_bytes: int
    reserve_bytes: int

    @property
    def remaining_after_write_bytes(self) -> int:
        return self.free_bytes - self.expected_write_bytes

    def as_dict(self) -> dict[str, int | float | str]:
        return {
            "path": str(self.path),
            "total_bytes": self.total_bytes,
            "used_bytes": self.used_bytes,
            "free_bytes": self.free_bytes,
            "free_gb": round(self.free_bytes / GIB, 3),
            "expected_write_bytes": self.expected_write_bytes,
            "reserve_bytes": self.reserve_bytes,
            "reserve_gb": round(self.reserve_bytes / GIB, 3),
            "remaining_after_write_bytes": self.remaining_after_write_bytes,
        }


def nearest_existing_path(path: str | Path) -> Path:
    current = Path(path).resolve(strict=False)
    while not current.exists():
        if current.parent == current:
            raise FileNotFoundError(f"no existing parent found for {path}")
        current = current.parent
    return current


def check_disk_space(
    path: str | Path,
    *,
    expected_write_bytes: int = 0,
    reserve_gb: float = 2.0,
) -> DiskCheck:
    if expected_write_bytes < 0:
        raise ValueError("expected_write_bytes cannot be negative")
    if reserve_gb < 0:
        raise ValueError("reserve_gb cannot be negative")

    existing = nearest_existing_path(path)
    usage = shutil.disk_usage(existing)
    reserve_bytes = int(reserve_gb * GIB)
    result = DiskCheck(
        path=existing,
        total_bytes=usage.total,
        used_bytes=usage.used,
        free_bytes=usage.free,
        expected_write_bytes=expected_write_bytes,
        reserve_bytes=reserve_bytes,
    )
    if result.remaining_after_write_bytes < reserve_bytes:
        raise DiskSpaceError(
            "planned write would cross the free-space reserve: "
            f"free={result.free_bytes / GIB:.2f}GB, "
            f"planned={expected_write_bytes / GIB:.2f}GB, "
            f"reserve={reserve_gb:.2f}GB"
        )
    return result
