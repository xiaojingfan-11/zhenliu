from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


MARKER_NAME = ".workbench-test-job.json"
CONFIRMATION = "DELETE-TEST-JOB"


class UnsafeCleanupError(RuntimeError):
    """Raised when a requested cleanup target lacks the required safety marker."""


@dataclass(frozen=True)
class CleanupPlan:
    job_dir: Path
    file_count: int
    total_bytes: int

    def as_dict(self) -> dict[str, int | str]:
        return {
            "job_dir": str(self.job_dir),
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
        }


def create_test_job_marker(job_dir: str | Path, *, source: str) -> Path:
    target = Path(job_dir)
    target.mkdir(parents=True, exist_ok=True)
    marker = target / MARKER_NAME
    if marker.exists():
        raise FileExistsError(f"test job marker already exists: {marker}")
    marker.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "kind": "stage0b_test_job",
                "source": source,
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return marker


def inspect_test_job(job_dir: str | Path) -> CleanupPlan:
    target = Path(job_dir).resolve(strict=True)
    marker = target / MARKER_NAME
    if not marker.is_file():
        raise UnsafeCleanupError(f"cleanup marker is missing: {marker}")
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise UnsafeCleanupError(f"cleanup marker is invalid: {marker}") from exc
    if payload.get("kind") != "stage0b_test_job":
        raise UnsafeCleanupError(f"unexpected cleanup marker kind: {marker}")
    if target.parent == target or len(target.parts) < 3:
        raise UnsafeCleanupError(f"cleanup target is too broad: {target}")

    files = [path for path in target.rglob("*") if path.is_file()]
    return CleanupPlan(
        job_dir=target,
        file_count=len(files),
        total_bytes=sum(path.stat().st_size for path in files),
    )


def delete_test_job(
    job_dir: str | Path,
    *,
    apply: bool = False,
    confirmation: str | None = None,
) -> CleanupPlan:
    plan = inspect_test_job(job_dir)
    if not apply:
        return plan
    if confirmation != CONFIRMATION:
        raise UnsafeCleanupError(
            f"explicit confirmation must equal {CONFIRMATION!r}"
        )
    shutil.rmtree(plan.job_dir)
    return plan
