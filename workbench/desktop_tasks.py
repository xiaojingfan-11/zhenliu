from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .acquisition import VIDEO_SUFFIXES, download_public_video, identify_platform
from .analysis import (
    ANALYSIS_ENGINES,
    LOCAL_CODEX_ENGINE,
    OPENAI_API_ENGINE,
    find_local_codex_cli,
    prepare_analysis_packet,
    run_local_codex_analysis,
)
from .knowledge import KnowledgeResult, add_review_to_knowledge, load_approved_knowledge_methods
from .creator_learning import (
    record_confirmed_creative_brief,
)
from .media import probe_media
from .processes import hidden_process_options
from .review import ReviewPackage
from .stage0b import process_local_media
from .writing import (
    WritingPreparation,
    export_chatgpt_writing_package,
    import_chatgpt_draft,
    prepare_writing_packet,
    run_local_codex_writing,
)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _slug(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_-]+", "-", value.strip())
    return normalized.strip("-_")[:48] or "local-video"


AUDIO_SUFFIXES = {".m4a", ".aac", ".mp3", ".ogg", ".opus", ".wav", ".webm", ".mp4"}


def _require_audio_stream(path: Path, *, ffprobe: Path, label: str) -> None:
    """Fail early with an actionable message when a browser resource has no audio."""

    probe = probe_media(path, ffprobe=ffprobe)
    if not probe.get("has_audio"):
        raise RuntimeError(
            f"{label}不含音频流。抖音/小红书可能把画面和声音拆分为两个资源；"
            "请确认浏览器助手已更新并重新加载，然后重新点击采集。"
        )


def _mux_browser_components(
    *,
    ffmpeg: Path,
    video: Path,
    audio: Path,
    destination: Path,
) -> None:
    """Mux browser-delivered streams, with an AAC fallback for non-MP4 audio."""

    base = [
        str(ffmpeg),
        "-y",
        "-i",
        str(video),
        "-i",
        str(audio),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
    ]
    attempts = (
        ("copy", ["-c:a", "copy"]),
        ("aac", ["-c:a", "aac", "-b:a", "128k"]),
    )
    errors: list[str] = []
    for _name, codec_args in attempts:
        completed = subprocess.run(
            [*base, *codec_args, str(destination)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            **hidden_process_options(),
        )
        if completed.returncode == 0 and destination.is_file():
            return
        errors.append(completed.stderr[-800:])
    raise RuntimeError("浏览器视频与音频合并失败：" + "\n".join(errors))


def default_storage_root(project_root: str | Path) -> Path:
    configured = os.environ.get("SHORT_VIDEO_WORKBENCH_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        return Path(r"D:\ShortVideoWorkbench")
    return Path(project_root) / "local-workbench-data"


def load_desktop_settings(project_root: str | Path) -> dict[str, str]:
    settings_path = Path(project_root) / "config" / "local-workbench.json"
    if not settings_path.is_file():
        return {}
    try:
        payload = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {
        key: str(value)
        for key, value in payload.items()
        if key == "storage_root" and isinstance(value, str) and value.strip()
    }


def save_desktop_settings(project_root: str | Path, *, storage_root: str | Path) -> Path:
    settings_path = Path(project_root) / "config" / "local-workbench.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"storage_root": str(Path(storage_root))}
    temporary = settings_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(settings_path)
    return settings_path


def _first_executable(directory: Path, name: str) -> Path | None:
    if not directory.is_dir():
        return None
    found = sorted(directory.rglob(name))
    return found[0] if found else None


@dataclass(frozen=True)
class ToolPaths:
    ffmpeg: Path
    ffprobe: Path
    whisper_cli: Path
    whisper_model: Path
    backend: str


def discover_tool_paths(storage_root: str | Path, *, backend: str = "cpu") -> ToolPaths:
    root = Path(storage_root)
    ffmpeg_bin = root / "tools" / "ffmpeg" / "current"
    executable_suffix = ".exe" if os.name == "nt" else ""
    ffmpeg = _first_executable(ffmpeg_bin, f"ffmpeg{executable_suffix}")
    ffprobe = _first_executable(ffmpeg_bin, f"ffprobe{executable_suffix}")
    if ffmpeg is None:
        candidate = shutil.which("ffmpeg")
        if not candidate and sys.platform == "darwin":
            homebrew = Path("/opt/homebrew/bin/ffmpeg")
            candidate = str(homebrew) if homebrew.is_file() else None
        ffmpeg = Path(candidate) if candidate else None
    if ffprobe is None:
        candidate = shutil.which("ffprobe")
        if not candidate and sys.platform == "darwin":
            homebrew = Path("/opt/homebrew/bin/ffprobe")
            candidate = str(homebrew) if homebrew.is_file() else None
        ffprobe = Path(candidate) if candidate else None

    cuda = root / "tools" / "whisper.cpp" / "current-cuda11" / f"whisper-cli{executable_suffix}"
    cpu = root / "tools" / "whisper.cpp" / "current-cpu" / f"whisper-cli{executable_suffix}"
    if os.name != "nt":
        system_whisper = shutil.which("whisper-cli")
        if not system_whisper and sys.platform == "darwin":
            homebrew = Path("/opt/homebrew/bin/whisper-cli")
            system_whisper = str(homebrew) if homebrew.is_file() else None
        if system_whisper:
            cpu = Path(system_whisper)
    requested = backend.lower()
    if requested not in {"cpu", "cuda"}:
        raise ValueError("backend must be 'cpu' or 'cuda'")
    whisper_cli = cpu if requested == "cpu" else cuda
    model = root / "models" / "whisper" / "ggml-small.bin"

    missing = [
        label
        for label, path in {
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
            "whisper.cpp CLI": whisper_cli,
            "ggml-small.bin model": model,
        }.items()
        if path is None or not path.is_file()
    ]
    if missing:
        raise FileNotFoundError(
            "桌面工作台缺少已验证工具：" + "、".join(missing) + "。请先运行环境体检。"
        )
    return ToolPaths(
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        whisper_cli=whisper_cli,
        whisper_model=model,
        backend=requested,
    )


@dataclass(frozen=True)
class TaskRecord:
    task_id: str
    title: str
    source_path: str
    job_dir: str
    backend: str
    status: str
    created_at: str
    updated_at: str
    report_path: str | None = None
    error: str | None = None
    metrics: dict[str, Any] | None = None
    task_type: str = "local_video"
    source_url: str | None = None
    platform: str | None = None
    capture_path: str | None = None
    browser_capture_id: str | None = None
    browser_audio_download_expected: bool = False
    # Media processing and content analysis are deliberately separate states.
    # A completed media task must remain completed even when a later analysis
    # run cannot start or fails.
    analysis_status: str = "not_requested"
    analysis_engine: str | None = None
    analysis_path: str | None = None
    analysis_report_path: str | None = None
    analysis_error: str | None = None
    # Review, knowledge and writing are all explicit post-analysis choices.
    # Their artifacts never replace the raw analysis output or source media.
    review_status: str = "not_started"
    review_path: str | None = None
    review_error: str | None = None
    knowledge_status: str = "not_added"
    knowledge_path: str | None = None
    knowledge_error: str | None = None
    writing_status: str = "not_requested"
    writing_path: str | None = None
    writing_report_path: str | None = None
    writing_error: str | None = None
    writing_engine: str | None = None
    writing_self_check_path: str | None = None
    # Production is a separate, user-confirmed downstream workflow.  It never
    # performs a platform action and keeps review/final MP4 states separate.
    production_status: str = "not_started"
    production_path: str | None = None
    production_mode: str | None = None
    production_error: str | None = None
    production_preview_path: str | None = None
    production_video_path: str | None = None
    production_started_at: str | None = None
    editing_status: str = "not_started"
    editing_path: str | None = None
    editing_error: str | None = None
    editing_started_at: str | None = None
    retrospective_status: str = "not_started"
    retrospective_path: str | None = None
    retrospective_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TaskRecord":
        return cls(
            task_id=str(payload["task_id"]),
            title=str(payload["title"]),
            source_path=str(payload.get("source_path", "")),
            job_dir=str(payload["job_dir"]),
            backend=str(payload.get("backend", "cpu")),
            status=str(payload["status"]),
            created_at=str(payload["created_at"]),
            updated_at=str(payload["updated_at"]),
            report_path=(str(payload["report_path"]) if payload.get("report_path") else None),
            error=(str(payload["error"]) if payload.get("error") else None),
            metrics=(payload.get("metrics") if isinstance(payload.get("metrics"), dict) else None),
            task_type=str(payload.get("task_type", "local_video")),
            source_url=(str(payload["source_url"]) if payload.get("source_url") else None),
            platform=(str(payload["platform"]) if payload.get("platform") else None),
            capture_path=(str(payload["capture_path"]) if payload.get("capture_path") else None),
            browser_capture_id=(str(payload["browser_capture_id"]) if payload.get("browser_capture_id") else None),
            browser_audio_download_expected=bool(payload.get("browser_audio_download_expected")),
            analysis_status=str(payload.get("analysis_status", "not_requested")),
            analysis_engine=(str(payload["analysis_engine"]) if payload.get("analysis_engine") else None),
            analysis_path=(str(payload["analysis_path"]) if payload.get("analysis_path") else None),
            analysis_report_path=(
                str(payload["analysis_report_path"])
                if payload.get("analysis_report_path")
                else None
            ),
            analysis_error=(str(payload["analysis_error"]) if payload.get("analysis_error") else None),
            review_status=str(payload.get("review_status", "not_started")),
            review_path=(str(payload["review_path"]) if payload.get("review_path") else None),
            review_error=(str(payload["review_error"]) if payload.get("review_error") else None),
            knowledge_status=str(payload.get("knowledge_status", "not_added")),
            knowledge_path=(str(payload["knowledge_path"]) if payload.get("knowledge_path") else None),
            knowledge_error=(str(payload["knowledge_error"]) if payload.get("knowledge_error") else None),
            writing_status=str(payload.get("writing_status", "not_requested")),
            writing_path=(str(payload["writing_path"]) if payload.get("writing_path") else None),
            writing_report_path=(
                str(payload["writing_report_path"])
                if payload.get("writing_report_path")
                else None
            ),
            writing_error=(str(payload["writing_error"]) if payload.get("writing_error") else None),
            writing_engine=(str(payload["writing_engine"]) if payload.get("writing_engine") else None),
            writing_self_check_path=(
                str(payload["writing_self_check_path"])
                if payload.get("writing_self_check_path")
                else None
            ),
            production_status=str(payload.get("production_status", "not_started")),
            production_path=(str(payload["production_path"]) if payload.get("production_path") else None),
            production_mode=(str(payload["production_mode"]) if payload.get("production_mode") else None),
            production_error=(str(payload["production_error"]) if payload.get("production_error") else None),
            production_preview_path=(
                str(payload["production_preview_path"])
                if payload.get("production_preview_path")
                else None
            ),
            production_video_path=(
                str(payload["production_video_path"])
                if payload.get("production_video_path")
                else None
            ),
            production_started_at=(
                str(payload["production_started_at"])
                if payload.get("production_started_at")
                else None
            ),
            editing_status=str(payload.get("editing_status", "not_started")),
            editing_path=(str(payload["editing_path"]) if payload.get("editing_path") else None),
            editing_error=(str(payload["editing_error"]) if payload.get("editing_error") else None),
            editing_started_at=(
                str(payload["editing_started_at"])
                if payload.get("editing_started_at")
                else None
            ),
            retrospective_status=str(payload.get("retrospective_status", "not_started")),
            retrospective_path=(
                str(payload["retrospective_path"]) if payload.get("retrospective_path") else None
            ),
            retrospective_error=(
                str(payload["retrospective_error"]) if payload.get("retrospective_error") else None
            ),
        )


class TaskStore:
    """Small local task ledger. Media remains in the storage root, never in the project folder."""

    def __init__(self, storage_root: str | Path) -> None:
        self.storage_root = Path(storage_root)
        self.runtime_dir = self.storage_root / "runtime"
        self.jobs_dir = self.runtime_dir / "jobs"
        self.ledger_path = self.runtime_dir / "workbench-tasks.json"
        self._ledger_lock = threading.RLock()

    def list(self) -> list[TaskRecord]:
        with self._ledger_lock:
            if not self.ledger_path.is_file():
                return []
            try:
                payload = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return []
            if not isinstance(payload, list):
                return []
            records = [TaskRecord.from_dict(item) for item in payload if isinstance(item, dict)]
            return sorted(records, key=lambda record: record.created_at, reverse=True)

    def _write(self, records: list[TaskRecord]) -> None:
        with self._ledger_lock:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            payload = [record.as_dict() for record in records]
            temporary = self.ledger_path.with_name(
                f"{self.ledger_path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
            )
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            try:
                for attempt in range(7):
                    try:
                        temporary.replace(self.ledger_path)
                        return
                    except PermissionError:
                        if attempt == 6:
                            raise
                        time.sleep(0.05 * (2**attempt))
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def _append_record(self, record: TaskRecord) -> TaskRecord:
        with self._ledger_lock:
            records = self.list()
            records.append(record)
            self._write(records)
        return record

    @staticmethod
    def _write_browser_capture(job_dir: Path, capture: dict[str, Any] | None) -> Path | None:
        if capture is None:
            return None
        allowed_keys = {
            "capture_kind",
            "platform",
            "page_url",
            "source_url",
            "page_title",
            "video_title",
            "visible_text",
            "captured_at",
            "direct_video_url",
            "browser_download_available",
            "browser_audio_download_available",
            "creator_videos",
        }
        safe_capture = {key: capture[key] for key in allowed_keys if key in capture}
        job_dir.mkdir(parents=True, exist_ok=False)
        path = job_dir / "browser-capture.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "explicit_browser_capture",
                    "credential_access": "none",
                    "browser_cookie_access": "none",
                    **safe_capture,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return path

    def create(self, *, title: str, source_path: str | Path, backend: str) -> TaskRecord:
        source = Path(source_path).expanduser().resolve(strict=True)
        if not source.is_file():
            raise FileNotFoundError(f"找不到本地视频：{source}")
        if source.suffix.lower() not in {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}:
            raise ValueError("请选择常见的视频文件，例如 MP4、MOV、MKV 或 WEBM。")
        now = _now()
        task_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        task_title = title.strip() or source.stem
        job_dir = self.jobs_dir / f"{task_id}-{_slug(task_title)}"
        record = TaskRecord(
            task_id=task_id,
            title=task_title,
            source_path=str(source),
            job_dir=str(job_dir),
            backend=backend,
            status="queued",
            created_at=now,
            updated_at=now,
            task_type="local_video",
        )
        return self._append_record(record)

    def create_video_link(
        self,
        *,
        title: str,
        source_url: str,
        backend: str,
        capture: dict[str, Any] | None = None,
    ) -> TaskRecord:
        platform = identify_platform(source_url)
        now = _now()
        task_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        task_title = title.strip() or f"{platform}-single-video"
        job_dir = self.jobs_dir / f"{task_id}-{_slug(task_title)}"
        capture_path = self._write_browser_capture(job_dir, capture)
        record = TaskRecord(
            task_id=task_id,
            title=task_title,
            source_path="",
            source_url=source_url.strip(),
            platform=platform,
            task_type="single_video_link",
            job_dir=str(job_dir),
            backend=backend,
            status="queued",
            created_at=now,
            updated_at=now,
            capture_path=str(capture_path) if capture_path else None,
        )
        return self._append_record(record)

    def create_browser_native_download(
        self,
        *,
        title: str,
        source_url: str,
        backend: str,
        browser_capture_id: str,
        browser_audio_download_expected: bool,
        capture: dict[str, Any],
    ) -> TaskRecord:
        """Create a task that waits for an explicit Chrome-native download.

        The Chrome extension receives the media through the user's dedicated
        browser profile.  Cookie values never enter this task record, capture
        file, or Python process.
        """

        platform = identify_platform(source_url)
        now = _now()
        task_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        task_title = title.strip() or f"{platform}-browser-native-download"
        job_dir = self.jobs_dir / f"{task_id}-{_slug(task_title)}"
        capture_path = self._write_browser_capture(job_dir, capture)
        (job_dir / "browser-native-download.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "explicit_browser_native_download",
                    "capture_id": browser_capture_id,
                    "source_url": source_url.strip(),
                    "session_handling": "browser_internal_only",
                    "browser_cookie_values_read": False,
                    "browser_cookie_values_saved": False,
                    "audio_download_expected": browser_audio_download_expected,
                    "created_at": now,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        record = TaskRecord(
            task_id=task_id,
            title=task_title,
            source_path="",
            source_url=source_url.strip(),
            platform=platform,
            task_type="browser_native_download",
            job_dir=str(job_dir),
            backend=backend,
            status="waiting_browser_download",
            created_at=now,
            updated_at=now,
            capture_path=str(capture_path) if capture_path else None,
            browser_capture_id=browser_capture_id,
            browser_audio_download_expected=browser_audio_download_expected,
        )
        return self._append_record(record)

    def create_creator_top15_plan(
        self,
        *,
        title: str,
        creator_url: str,
        backend: str,
        capture: dict[str, Any] | None = None,
        videos: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    ) -> TaskRecord:
        platform = identify_platform(creator_url)
        now = _now()
        task_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        task_title = title.strip() or f"{platform}-recent-60-days-top-15"
        job_dir = self.jobs_dir / f"{task_id}-{_slug(task_title)}"
        selected_videos = [dict(video) for video in videos[:15]]
        status = "creator_top15_ready" if selected_videos else "creator_top15_empty"
        record = TaskRecord(
            task_id=task_id,
            title=task_title,
            source_path="",
            source_url=creator_url.strip(),
            platform=platform,
            task_type="creator_recent_60_top15",
            job_dir=str(job_dir),
            backend=backend,
            status=status,
            created_at=now,
            updated_at=now,
            metrics={
                "recent_days": 60,
                "target_video_count": 15,
                "selected_video_count": len(selected_videos),
                "videos": selected_videos,
            },
        )
        if capture is None:
            job_dir.mkdir(parents=True, exist_ok=False)
            capture_path = None
        else:
            capture_path = self._write_browser_capture(job_dir, capture)
        (job_dir / "creator-top15-plan.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "creator_recent_60_top15_plan",
                    "platform": platform,
                    "creator_url": creator_url.strip(),
                    "recent_days": 60,
                    "target_video_count": 15,
                    "backend": backend,
                    "status": status,
                    "selected_video_count": len(selected_videos),
                    "videos": selected_videos,
                    "credential_access": "none",
                    "browser_cookie_access": "none",
                    "created_at": now,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        record = TaskRecord(
            **{**record.as_dict(), "capture_path": str(capture_path) if capture_path else None}
        )
        return self._append_record(record)

    def create_video_capture_review(
        self,
        *,
        title: str,
        page_url: str,
        backend: str,
        capture: dict[str, Any],
    ) -> TaskRecord:
        platform = identify_platform(page_url)
        now = _now()
        task_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        task_title = title.strip() or f"{platform}-captured-page-needs-video-detail"
        job_dir = self.jobs_dir / f"{task_id}-{_slug(task_title)}"
        capture_path = self._write_browser_capture(job_dir, capture)
        record = TaskRecord(
            task_id=task_id,
            title=task_title,
            source_path="",
            source_url=page_url.strip(),
            platform=platform,
            task_type="browser_video_needs_detail",
            job_dir=str(job_dir),
            backend=backend,
            status="needs_direct_video_url",
            created_at=now,
            updated_at=now,
            capture_path=str(capture_path) if capture_path else None,
            error="当前页面没有可用于下载的单条视频详情链接；请打开视频详情页后再次点击采集。",
        )
        return self._append_record(record)

    def update(self, task_id: str, **changes: Any) -> TaskRecord:
        with self._ledger_lock:
            records = self.list()
            replacement: TaskRecord | None = None
            updated_records: list[TaskRecord] = []
            for record in records:
                if record.task_id == task_id:
                    values = record.as_dict()
                    values.update(changes)
                    values["updated_at"] = _now()
                    replacement = TaskRecord.from_dict(values)
                    updated_records.append(replacement)
                else:
                    updated_records.append(record)
            if replacement is None:
                raise KeyError(f"unknown task_id: {task_id}")
            self._write(updated_records)
            return replacement

    def delete(self, task_id: str) -> TaskRecord:
        """Remove one task from the local ledger; filesystem cleanup is explicit in the UI."""
        with self._ledger_lock:
            records = self.list()
            removed = next((record for record in records if record.task_id == task_id), None)
            if removed is None:
                raise KeyError(f"unknown task_id: {task_id}")
            self._write([record for record in records if record.task_id != task_id])
            return removed


def write_media_report(task: TaskRecord, manifest: dict[str, Any]) -> Path:
    job_dir = Path(task.job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    report_path = job_dir / "report.md"
    metrics = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
    transcription = manifest.get("transcription") if isinstance(manifest.get("transcription"), dict) else {}
    lines = [
        f"# {task.title}｜本地媒体处理报告",
        "",
        "> 这是桌面工作台 MVP 生成的媒体证据报告，不是深度内容分析报告。",
        "",
        "## 任务信息",
        "",
        f"- 任务编号：`{task.task_id}`",
        f"- 任务类型：`{task.task_type}`",
        f"- 平台：`{task.platform or '本地文件'}`",
        f"- 来源链接：`{task.source_url or '无'}`",
        f"- 浏览器显式采集证据：`{task.capture_path or '无'}`",
        f"- 本地原文件：`{task.source_path}`",
        f"- 转写后端：`{task.backend}`",
        f"- 任务目录：`{task.job_dir}`",
        "",
        "## 已生成的证据",
        "",
        f"- 原视频副本：`{artifacts.get('original', '未记录')}`",
        f"- 720p 代理视频：`{artifacts.get('proxy', '未记录')}`",
        f"- 16kHz 转写音频：`{artifacts.get('audio', '未记录')}`",
        f"- 镜头数：{metrics.get('scene_count', '未记录')}",
        f"- 平均镜头时长：{metrics.get('average_shot_duration_ms', '未记录')} ms",
        f"- 关键帧数量：{metrics.get('keyframe_count', '未记录')}",
        f"- 前 3 秒密集帧数量：{artifacts.get('hook_frame_count', '未记录')}",
        f"- 转写状态：`{transcription.get('status', '未记录')}`",
        "",
        "## 建议的人工复核",
        "",
        "1. 打开 `evidence/assets/hook-contact-sheet.jpg`，复核前 3 秒的画面钩子。",
        "2. 打开 `evidence/transcript.txt`、`words.jsonl` 和 `segments.json`，复核前 3 秒、低置信和缺失时间戳内容。",
        "3. 深度文案、视觉插入和评论分析将在后续分析 Skill 接入后生成。",
        "",
    ]
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def run_local_video_task(store: TaskStore, task: TaskRecord) -> TaskRecord:
    store.update(task.task_id, status="running", error=None)
    try:
        tools = discover_tool_paths(store.storage_root, backend=task.backend)
        manifest = process_local_media(
            task.source_path,
            task.job_dir,
            ffmpeg=tools.ffmpeg,
            ffprobe=tools.ffprobe,
            whisper_cli=tools.whisper_cli,
            whisper_model=tools.whisper_model,
            whisper_use_gpu=(tools.backend == "cuda"),
            reserve_gb=2.0,
        )
        report = write_media_report(task, manifest)
        return store.update(
            task.task_id,
            status="completed",
            report_path=str(report),
            metrics=(manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}),
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )


def run_single_video_link_task(store: TaskStore, task: TaskRecord) -> TaskRecord:
    if task.task_type != "single_video_link" or not task.source_url:
        raise ValueError("task must be a single_video_link task with a source URL")
    store.update(task.task_id, status="downloading", error=None)
    try:
        tools = discover_tool_paths(store.storage_root, backend=task.backend)
        incoming = Path(task.job_dir) / "_incoming"
        acquired = download_public_video(
            source_url=task.source_url,
            destination=incoming,
            ffmpeg_directory=tools.ffmpeg.parent,
        )
        active_task = store.update(
            task.task_id,
            status="processing",
            source_path=str(acquired.video_path),
            platform=acquired.platform,
        )
        manifest = process_local_media(
            active_task.source_path,
            active_task.job_dir,
            ffmpeg=tools.ffmpeg,
            ffprobe=tools.ffprobe,
            whisper_cli=tools.whisper_cli,
            whisper_model=tools.whisper_model,
            whisper_use_gpu=(tools.backend == "cuda"),
            reserve_gb=2.0,
            source_is_job_staged=True,
        )
        artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
        final_source = Path(active_task.job_dir) / str(artifacts.get("original", ""))
        report_task = store.update(
            task.task_id,
            source_path=str(final_source) if final_source.is_file() else active_task.source_path,
        )
        report = write_media_report(report_task, manifest)
        return store.update(
            task.task_id,
            status="completed",
            report_path=str(report),
            metrics=(manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}),
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )


def run_browser_native_download_task(
    store: TaskStore,
    task: TaskRecord,
    downloaded_video_file: str | Path,
    downloaded_audio_file: str | Path | None = None,
) -> TaskRecord:
    """Move the completed Chrome file into the job and run the standard pipeline."""

    if task.task_type != "browser_native_download":
        raise ValueError("task must be a browser_native_download task")
    try:
        source = Path(downloaded_video_file).expanduser().resolve(strict=True)
        if not source.is_file() or source.suffix.lower() not in VIDEO_SUFFIXES:
            raise ValueError("浏览器下载完成，但未得到可处理的视频文件。")
        incoming = Path(task.job_dir) / "_incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        processing_source = source
        tools = discover_tool_paths(store.storage_root, backend=task.backend)
        if downloaded_audio_file is not None:
            audio = Path(downloaded_audio_file).expanduser().resolve(strict=True)
            if not audio.is_file() or audio.suffix.lower() not in AUDIO_SUFFIXES:
                raise ValueError("浏览器下载完成，但未得到可处理的音频文件。")
            components = incoming / "browser-components"
            components.mkdir(parents=True, exist_ok=True)
            staged_video = components / f"video{source.suffix.lower()}"
            staged_audio = components / f"audio{audio.suffix.lower()}"
            for original, staged_component in ((source, staged_video), (audio, staged_audio)):
                if original != staged_component:
                    if staged_component.exists():
                        raise FileExistsError(f"浏览器媒体暂存文件已存在：{staged_component}")
                    shutil.move(str(original), str(staged_component))
            _require_audio_stream(staged_audio, ffprobe=tools.ffprobe, label="浏览器下载的音频资源")
            processing_source = incoming / f"browser-{task.task_id}-muxed.mp4"
            _mux_browser_components(
                ffmpeg=tools.ffmpeg,
                video=staged_video,
                audio=staged_audio,
                destination=processing_source,
            )
            _require_audio_stream(processing_source, ffprobe=tools.ffprobe, label="合并后的浏览器媒体")
        else:
            staged = incoming / f"browser-{task.task_id}{source.suffix.lower()}"
            if source != staged:
                if staged.exists():
                    raise FileExistsError(f"任务暂存文件已存在：{staged}")
                shutil.move(str(source), str(staged))
            processing_source = staged
            _require_audio_stream(processing_source, ffprobe=tools.ffprobe, label="浏览器下载的媒体")
        active_task = store.update(task.task_id, status="processing", source_path=str(processing_source), error=None)
        manifest = process_local_media(
            active_task.source_path,
            active_task.job_dir,
            ffmpeg=tools.ffmpeg,
            ffprobe=tools.ffprobe,
            whisper_cli=tools.whisper_cli,
            whisper_model=tools.whisper_model,
            whisper_use_gpu=(tools.backend == "cuda"),
            reserve_gb=2.0,
            source_is_job_staged=True,
        )
        artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), dict) else {}
        final_source = Path(active_task.job_dir) / str(artifacts.get("original", ""))
        report_task = store.update(
            task.task_id,
            source_path=str(final_source) if final_source.is_file() else active_task.source_path,
        )
        report = write_media_report(report_task, manifest)
        return store.update(
            task.task_id,
            status="completed",
            report_path=str(report),
            metrics=(manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}),
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )


def run_deep_analysis_task(
    store: TaskStore,
    task: TaskRecord,
    *,
    engine: str = LOCAL_CODEX_ENGINE,
    creator_positioning: dict[str, Any] | None = None,
) -> TaskRecord:
    """Create a safe evidence packet and explicitly invoke the chosen analysis engine.

    This never changes ``task.status``.  The existing media report remains the
    source of truth for downloaded/derived files, while ``analysis_*`` fields
    describe the separate, opt-in Codex step.
    """

    if task.status != "completed":
        return store.update(
            task.task_id,
            analysis_status="not_ready",
            analysis_engine=engine,
            analysis_error="请先等待媒体处理完成，再进入深度分析。",
        )
    if engine not in ANALYSIS_ENGINES:
        raise ValueError("未知分析引擎。")
    if task.analysis_status == "completed" and task.analysis_report_path:
        return store.update(
            task.task_id,
            analysis_status="completed",
            analysis_engine=engine,
            analysis_error="该任务已经完成深度分析；请查看深度报告。",
        )

    store.update(
        task.task_id,
        analysis_status="preparing",
        analysis_engine=engine,
        analysis_error=None,
    )
    try:
        preparation = prepare_analysis_packet(
            task,
            creator_positioning=creator_positioning,
        )
        store.update(
            task.task_id,
            analysis_status="prepared",
            analysis_engine=engine,
            analysis_path=str(preparation.analysis_dir),
            analysis_error=None,
        )

        # The API option is intentionally only a visible future choice in this
        # release.  No API key is requested, read, saved, or sent by the app.
        if engine == OPENAI_API_ENGINE:
            return store.update(
                task.task_id,
                analysis_status="api_not_configured",
                analysis_engine=engine,
                analysis_error=(
                    "OpenAI API 模式尚未配置。当前版本不会读取或保存 API Key；"
                    "请切回“本机 Codex（默认）”完成分析。"
                ),
            )

        codex_cli = find_local_codex_cli()
        if codex_cli is None:
            return store.update(
                task.task_id,
                analysis_status="ready_for_codex",
                analysis_engine=engine,
                analysis_error=(
                    "已生成安全分析包，但没有检测到本机 Codex 命令行。"
                    "请确认 Codex 已安装并可从当前系统环境访问，然后在工作台重新开始深度分析。"
                ),
            )

        store.update(
            task.task_id,
            analysis_status="running",
            analysis_engine=engine,
            analysis_error=None,
        )
        report = run_local_codex_analysis(preparation, codex_cli=codex_cli)
        return store.update(
            task.task_id,
            analysis_status="completed",
            analysis_engine=engine,
            analysis_report_path=str(report),
            analysis_error=None,
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            analysis_status="failed",
            analysis_engine=engine,
            analysis_error=f"{type(exc).__name__}: {exc}",
        )


def mark_review_saved(store: TaskStore, task: TaskRecord, package: ReviewPackage) -> TaskRecord:
    """Record that an explicit human review exists, while keeping media/analysis states intact."""

    return store.update(
        task.task_id,
        review_status="completed",
        review_path=str(package.review_dir),
        review_error=None,
    )


def run_add_to_knowledge_task(
    store: TaskStore,
    task: TaskRecord,
    review: ReviewPackage,
    *,
    project_root: str | Path,
) -> TaskRecord:
    if task.analysis_status != "completed":
        return store.update(
            task.task_id,
            knowledge_status="not_ready",
            knowledge_error="请先完成深度分析和人工审核。",
        )
    store.update(task.task_id, knowledge_status="adding", knowledge_error=None)
    try:
        result: KnowledgeResult = add_review_to_knowledge(
            task,
            review,
            storage_root=store.storage_root,
            project_root=project_root,
        )
        return store.update(
            task.task_id,
            knowledge_status="added",
            knowledge_path=str(result.entry_path),
            knowledge_error=None,
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            knowledge_status="failed",
            knowledge_error=f"{type(exc).__name__}: {exc}",
        )


def run_original_writing_task(
    store: TaskStore,
    task: TaskRecord,
    review: ReviewPackage,
    brief: dict[str, Any],
    *,
    selected_card_ids: list[str] | None = None,
    knowledge_methods: list[dict[str, Any]] | None = None,
    creator_profile: dict[str, Any] | None = None,
    revision_lessons: list[dict[str, Any]] | None = None,
    post_publish_lessons: list[dict[str, Any]] | None = None,
    reference_materials: list[str | Path] | None = None,
) -> TaskRecord:
    """Run a separately opted-in writing task from reviewed methods and a new brief."""

    if task.analysis_status != "completed":
        return store.update(
            task.task_id,
            writing_status="not_ready",
            writing_error="请先完成深度分析和人工审核。",
        )
    if task.writing_status in {"preparing", "running"}:
        return store.update(
            task.task_id,
            writing_error="当前任务已有仿写正在运行，请等待完成后再试。",
        )
    try:
        store.update(task.task_id, writing_status="preparing", writing_error=None)
        if knowledge_methods is None:
            knowledge_methods = load_approved_knowledge_methods(store.storage_root, limit=20)
        preparation: WritingPreparation = prepare_writing_packet(
            task,
            review,
            brief,
            selected_card_ids=selected_card_ids,
            knowledge_methods=knowledge_methods,
            creator_profile=creator_profile,
            revision_lessons=revision_lessons,
            post_publish_lessons=post_publish_lessons,
        )
        confirmed_brief = json.loads(
            (preparation.input_dir / "writing-brief.json").read_text(encoding="utf-8")
        )
        writing_mode = str(confirmed_brief.get("mode", "single"))
        reference_input = preparation.input_dir / "reference-materials"
        reference_input.mkdir(parents=True, exist_ok=True)
        allowed_reference_suffixes = {".md", ".txt", ".json", ".jsonl", ".csv"}
        for reference in reference_materials or []:
            source = Path(reference).expanduser()
            if source.is_dir():
                destination_root = reference_input / source.name
                writing_library_source = "writing-drafts" in source.parts
                analysis_source = source.name == "analysis" or "analysis" in source.parts
                copied = 0
                for candidate in sorted(source.rglob("*")):
                    if copied >= 100 or not candidate.is_file() or candidate.is_symlink():
                        continue
                    if any(part.startswith(".") for part in candidate.relative_to(source).parts):
                        continue
                    relative = candidate.relative_to(source)
                    if relative.parts and relative.parts[0] in {"input", "chatgpt-manual"}:
                        continue
                    if writing_mode == "overall" and candidate.name == "transcript.txt":
                        continue
                    if writing_library_source and candidate.name not in {"完整制作简报.md", "writing_recipe.json"}:
                        continue
                    if analysis_source and candidate.name not in {
                        "report.md", "review-summary.md", "structure_card.json",
                        "value_cards.jsonl", "review.json", "analysis.json",
                    }:
                        continue
                    if candidate.suffix.lower() not in allowed_reference_suffixes:
                        continue
                    if candidate.stat().st_size > 2 * 1024 * 1024:
                        continue
                    target = destination_root / candidate.relative_to(source)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(candidate, target)
                    copied += 1
            elif source.is_file():
                if source.suffix.lower() not in allowed_reference_suffixes:
                    continue
                if source.stat().st_size > 2 * 1024 * 1024:
                    continue
                shutil.copy2(source, reference_input / source.name)
        transcript_present = any(
            path.is_file()
            for path in reference_input.rglob("transcript.txt")
        )
        safety_path = preparation.input_dir / "source-safety.json"
        source_safety = json.loads(safety_path.read_text(encoding="utf-8"))
        source_safety["input_contains_transcript"] = transcript_present
        source_safety["input_contains_source_video_phrases"] = transcript_present
        safety_path.write_text(
            json.dumps(source_safety, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        record_confirmed_creative_brief(store.storage_root, task, confirmed_brief)
        store.update(
            task.task_id,
            writing_status="running",
            writing_path=str(preparation.writing_dir),
            writing_engine="local_codex_cli",
            writing_error=None,
        )
        draft = run_local_codex_writing(preparation)
        return store.update(
            task.task_id,
            writing_status="completed",
            writing_path=str(preparation.writing_dir),
            writing_report_path=str(draft),
            writing_engine="local_codex_cli",
            writing_self_check_path=str(preparation.output_dir / "self_check.md"),
            writing_error=None,
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            writing_status="failed",
            writing_error=f"{type(exc).__name__}: {exc}",
        )


def prepare_chatgpt_writing_task(
    store: TaskStore,
    task: TaskRecord,
    review: ReviewPackage,
    brief: dict[str, Any],
    *,
    selected_card_ids: list[str] | None = None,
    knowledge_methods: list[dict[str, Any]] | None = None,
    creator_profile: dict[str, Any] | None = None,
    revision_lessons: list[dict[str, Any]] | None = None,
    post_publish_lessons: list[dict[str, Any]] | None = None,
) -> TaskRecord:
    """Prepare, but never submit, a package for manually using ChatGPT web."""

    if task.analysis_status != "completed":
        return store.update(
            task.task_id,
            writing_status="not_ready",
            writing_error="请先完成深度分析和人工审核。",
        )
    store.update(task.task_id, writing_status="preparing", writing_error=None)
    try:
        if knowledge_methods is None:
            knowledge_methods = load_approved_knowledge_methods(store.storage_root, limit=20)
        preparation = prepare_writing_packet(
            task,
            review,
            brief,
            selected_card_ids=selected_card_ids,
            knowledge_methods=knowledge_methods,
            creator_profile=creator_profile,
            revision_lessons=revision_lessons,
            post_publish_lessons=post_publish_lessons,
        )
        confirmed_brief = json.loads(
            (preparation.input_dir / "writing-brief.json").read_text(encoding="utf-8")
        )
        record_confirmed_creative_brief(store.storage_root, task, confirmed_brief)
        exported = export_chatgpt_writing_package(preparation)
        return store.update(
            task.task_id,
            writing_status="waiting_manual_import",
            writing_path=str(preparation.writing_dir),
            writing_report_path=str(exported.prompt_path),
            writing_engine="chatgpt_web_manual",
            writing_error=None,
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            writing_status="failed",
            writing_error=f"{type(exc).__name__}: {exc}",
        )


def import_chatgpt_draft_task(
    store: TaskStore,
    task: TaskRecord,
    source_path: str | Path,
) -> TaskRecord:
    """Finish an explicitly exported manual ChatGPT-writing path."""

    try:
        draft = import_chatgpt_draft(task, source_path)
        return store.update(
            task.task_id,
            writing_status="completed",
            writing_path=str(Path(task.job_dir) / "writing"),
            writing_report_path=str(draft),
            writing_engine="chatgpt_web_manual",
            writing_self_check_path=None,
            writing_error=None,
        )
    except Exception as exc:
        return store.update(
            task.task_id,
            writing_error=f"{type(exc).__name__}: {exc}",
        )
