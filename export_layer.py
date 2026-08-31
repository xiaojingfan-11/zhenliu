from __future__ import annotations

"""Stable, non-destructive exports for the standalone Zhenliu workflow."""

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any


def slug(value: str) -> str:
    result = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff_-]+", "-", value.strip())
    return result.strip("-_")[:80] or "untitled"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _copy_tree(source: Path, destination: Path) -> Path:
    if not source.exists():
        raise FileNotFoundError(f"找不到要导出的目录：{source}")
    destination.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        for item in source.iterdir():
            target = destination / item.name
            if item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)
    else:
        shutil.copy2(source, destination / source.name)
    return destination


def export_collection(task: Any, root: str | Path) -> Path:
    destination = Path(root) / "collection" / task.task_id
    _copy_tree(Path(task.job_dir), destination)
    (destination / "export-manifest.json").write_text(
        json.dumps({"kind": "zhenliu_collection", "task_id": task.task_id, "exported_at": _now()}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def export_analysis(task: Any, root: str | Path) -> Path:
    source = Path(task.analysis_path or Path(task.job_dir) / "analysis")
    destination = Path(root) / "analysis" / task.task_id
    _copy_tree(source, destination)
    (destination / "export-manifest.json").write_text(
        json.dumps({"kind": "zhenliu_analysis", "task_id": task.task_id, "exported_at": _now()}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def export_writing(task: Any, root: str | Path, version_name: str, *, approved: bool = False) -> Path:
    source = Path(task.writing_path or Path(task.job_dir) / "writing")
    if not source.is_dir():
        raise FileNotFoundError("当前任务还没有仿写目录。")
    bucket = "approved" if approved else "versions"
    destination = Path(root) / "writing" / task.task_id / bucket / slug(version_name)
    if destination.exists():
        raise FileExistsError(f"版本已存在，请换一个人工版本名：{destination.name}")
    _copy_tree(source, destination)
    (destination / "export-manifest.json").write_text(
        json.dumps({"kind": "zhenliu_approved_script" if approved else "zhenliu_writing_version", "task_id": task.task_id, "version_name": version_name, "exported_at": _now()}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def save_text_version(task: Any, root: str | Path, version_name: str, draft: str, *, approved: bool = False) -> Path:
    bucket = "approved" if approved else "versions"
    destination = Path(root) / "writing" / task.task_id / bucket / slug(version_name)
    if destination.exists():
        raise FileExistsError(f"版本已存在，请换一个人工版本名：{destination.name}")
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "draft.md").write_text(draft.rstrip() + "\n", encoding="utf-8")
    (destination / "export-manifest.json").write_text(
        json.dumps({"kind": "zhenliu_approved_script" if approved else "zhenliu_writing_version", "task_id": task.task_id, "version_name": version_name, "exported_at": _now()}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def add_original_material(task: Any, root: str | Path) -> Path:
    """Put an approved analysis/review package in the standalone reference library."""
    source = Path(task.analysis_path or Path(task.job_dir) / "analysis")
    library_root = Path(root)
    destination = None
    for candidate in library_root.iterdir() if library_root.is_dir() else ():
        manifest = candidate / "collection-manifest.json"
        if candidate.is_dir() and manifest.is_file():
            try:
                if json.loads(manifest.read_text(encoding="utf-8")).get("task_id") == task.task_id:
                    destination = candidate
                    break
            except (OSError, json.JSONDecodeError):
                pass
    if destination is None:
        destination = library_root / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{slug(task.title)}-{slug(task.platform or 'local')}"
    analysis_destination = destination / "analysis"
    if analysis_destination.exists():
        raise FileExistsError("这条素材的分析已经加入原始资料库。")
    _copy_tree(source, analysis_destination)
    (destination / "library-manifest.json").write_text(
        json.dumps({"kind": "zhenliu_original_material", "task_id": task.task_id, "title": task.title, "added_at": _now(), "analysis_path": "analysis"}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def writing_library(root: str | Path) -> Path:
    path = Path(root) / "writing-drafts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def sync_initial_collection(task: Any, root: str | Path) -> Path:
    """Keep the first collected media package in one stable, named location."""
    capture_id = str(getattr(task, "browser_capture_id", None) or task.task_id)
    try:
        timestamp = datetime.fromisoformat(str(task.created_at)).strftime("%Y%m%d-%H%M%S")
    except ValueError:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = Path(root) / f"{timestamp}-{slug(task.title)}-{slug(task.platform or 'local')}"
    if destination.exists():
        manifest_path = destination / "collection-manifest.json"
        same_task = False
        if manifest_path.is_file():
            try:
                same_task = json.loads(manifest_path.read_text(encoding="utf-8")).get("task_id") == task.task_id
            except (OSError, json.JSONDecodeError):
                pass
        if not same_task:
            destination = destination.with_name(f"{destination.name}-{slug(task.task_id)[-12:]}")
    destination.mkdir(parents=True, exist_ok=True)
    job = Path(task.job_dir)
    raw = destination / "raw"
    evidence = destination / "evidence"
    raw.mkdir(exist_ok=True)
    evidence.mkdir(exist_ok=True)
    candidates = []
    components = job / "_incoming" / "browser-components"
    candidates.extend(sorted(components.glob("video.*")))
    candidates.extend(sorted(components.glob("audio.*")))
    original = job / "original"
    candidates.extend(sorted(original.glob("source.*")))
    if task.source_path:
        source = Path(task.source_path)
        if source.is_file(): candidates.append(source)
    for path in candidates:
        if path.name.startswith("video."):
            target = raw / f"01-video{path.suffix.lower()}"
        elif path.name.startswith("audio."):
            target = raw / f"02-audio{path.suffix.lower()}"
        elif path.name.startswith("source."):
            target = raw / f"01-video{path.suffix.lower()}"
        else:
            target = destination / path.name
        if path.is_file() and not target.exists(): shutil.copy2(path, target)
    capture = job / "browser-capture.json"
    if capture.is_file() and not (raw / "03-source.json").exists():
        shutil.copy2(capture, raw / "03-source.json")
    report = job / "report.md"
    if report.is_file() and not (destination / "04-capture-report.md").exists():
        shutil.copy2(report, destination / "04-capture-report.md")
    job_evidence = job / "evidence"
    if job_evidence.is_dir():
        shutil.copytree(job_evidence, evidence, dirs_exist_ok=True)
    (destination / "collection-manifest.json").write_text(
        json.dumps({"kind": "zhenliu_initial_collection", "capture_id": capture_id, "task_id": task.task_id, "title": task.title, "platform": task.platform, "source_job": str(job), "saved_at": _now(), "raw_dir": "raw", "evidence_dir": "evidence"}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination
