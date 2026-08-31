from __future__ import annotations

"""Local, transparent learning records for the user's own writing process.

These records improve future prompts and retrieval; they do not train a model,
read platform credentials, or scrape publication metrics.  Every important
piece is JSON/JSONL under the user-selected storage root so it can be reviewed
or removed at any time.
"""

import difflib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .content_assets import refresh_knowledge_library


PROJECT_ID = "local-short-video-workbench"
PROFILE_FIELDS = (
    "content_domains",
    "target_audience",
    "voice_and_tone",
    "preferred_structure",
    "visual_and_shooting_preferences",
    "long_term_goal",
    "default_fact_boundary",
    "default_prohibited_expressions",
)


class LearningTask(Protocol):
    task_id: str
    title: str
    job_dir: str


@dataclass(frozen=True)
class RevisionResult:
    revision_path: Path | None
    changed: bool
    summary: str


@dataclass(frozen=True)
class RetrospectiveResult:
    review_path: Path
    global_entry_path: Path


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def learning_root(storage_root: str | Path) -> Path:
    return Path(storage_root) / "knowledge" / PROJECT_ID / "creator-learning"


def profile_path(storage_root: str | Path) -> Path:
    return learning_root(storage_root) / "创作档案.json"


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 {path.name}：{exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 必须是 JSON 对象。")
    return value


def _append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def default_creator_profile() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "kind": "creator_profile",
        "project_id": PROJECT_ID,
        "updated_at": None,
        **{key: "" for key in PROFILE_FIELDS},
    }


def load_creator_profile(storage_root: str | Path) -> dict[str, Any]:
    path = profile_path(storage_root)
    if not path.is_file():
        return default_creator_profile()
    loaded = _read_json(path)
    profile = default_creator_profile()
    profile.update({key: str(loaded.get(key, "")).strip() for key in PROFILE_FIELDS})
    profile["updated_at"] = loaded.get("updated_at")
    return profile


def save_creator_profile(storage_root: str | Path, value: dict[str, Any]) -> Path:
    profile = default_creator_profile()
    profile.update({key: str(value.get(key, "")).strip() for key in PROFILE_FIELDS})
    profile["updated_at"] = _now()
    path = profile_path(storage_root)
    _write_json(path, profile)
    refresh_knowledge_library(storage_root)
    return path


def profile_summary(profile: dict[str, Any]) -> str:
    labels = {
        "content_domains": "内容领域",
        "target_audience": "目标受众",
        "voice_and_tone": "默认口吻",
        "preferred_structure": "偏好结构",
        "visual_and_shooting_preferences": "画面与拍摄偏好",
        "long_term_goal": "长期目标",
        "default_fact_boundary": "默认事实边界",
        "default_prohibited_expressions": "默认禁用表达",
    }
    lines = [f"- {labels[key]}：{profile[key]}" for key in PROFILE_FIELDS if str(profile.get(key, "")).strip()]
    return "\n".join(lines) if lines else "尚未建立创作档案；本次只使用你填写的创作简报。"


def _task_topic(task: LearningTask) -> str:
    brief_path = Path(task.job_dir) / "writing" / "input" / "writing-brief.json"
    if not brief_path.is_file():
        return ""
    try:
        return str(_read_json(brief_path).get("topic", "")).strip()
    except ValueError:
        return ""


def record_draft_revision(
    storage_root: str | Path,
    task: LearningTask,
    *,
    before: str,
    after: str,
    reason: str,
) -> RevisionResult:
    """Record a human edit and its reason, but only store the rule globally.

    Per-task files retain a unified diff for the user's own review.  The global
    learning feed stores the topic, a small count summary and the user's reason
    —not old draft wording—so future writing can use it as a preference rather
    than recycle a previous script.
    """

    if before.strip() == after.strip():
        return RevisionResult(None, False, "文案没有变化，本次未新增改稿记录。")
    clean_reason = reason.strip() or "未填写原因；下次可补充为什么这样改。"
    writing_dir = Path(task.job_dir) / "writing"
    revisions = writing_dir / "revisions"
    revisions.mkdir(parents=True, exist_ok=True)
    index = len(list(revisions.glob("revision-*.json"))) + 1
    diff = list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile="生成稿或上次保存稿",
            tofile="人工修改稿",
            lineterm="",
        )
    )
    removed = sum(line.startswith("-") and not line.startswith("---") for line in diff)
    added = sum(line.startswith("+") and not line.startswith("+++") for line in diff)
    record = {
        "schema_version": "1.0",
        "kind": "human_draft_revision",
        "revision_id": f"revision-{task.task_id}-{index:03d}",
        "task_id": task.task_id,
        "title": task.title,
        "topic": _task_topic(task),
        "created_at": _now(),
        "reason": clean_reason,
        "change_summary": f"人工新增或替换 {added} 行，删除或替换 {removed} 行。",
        "unified_diff": diff,
        "source_video_or_transcript_read": False,
    }
    revision_path = revisions / f"revision-{index:03d}.json"
    _write_json(revision_path, record)
    _append_jsonl(
        learning_root(storage_root) / "人工改稿规则.jsonl",
        {
            "schema_version": "1.0",
            "kind": "writing_revision_lesson",
            "feedback_id": str(uuid.uuid4()),
            "task_id": task.task_id,
            "topic": record["topic"],
            "created_at": record["created_at"],
            "reason": clean_reason,
            "change_summary": record["change_summary"],
            "raw_draft_stored": False,
        },
    )
    refresh_knowledge_library(storage_root)
    return RevisionResult(revision_path, True, f"已记录改稿差异与原因：{record['change_summary']}")


def load_revision_lessons(storage_root: str | Path, *, limit: int = 6) -> list[dict[str, Any]]:
    rows = _read_jsonl(learning_root(storage_root) / "人工改稿规则.jsonl")
    return list(reversed(rows))[: max(1, min(int(limit), 20))]


def record_confirmed_creative_brief(
    storage_root: str | Path,
    task: LearningTask,
    brief: dict[str, Any],
) -> Path:
    """Remember a confirmed brief, not an unreviewed AI guess or raw script.

    The per-task writing packet remains the authoritative record.  The global
    feed stores only a small approved summary so a later intake organizer can
    understand the creator's recurring topics, audiences, outcomes, and
    production preferences without copying a previous draft.
    """

    path = learning_root(storage_root) / "已确认创作需求.jsonl"
    record_id = f"brief-{task.task_id}"
    existing = _read_jsonl(path)
    if any(str(item.get("brief_id")) == record_id for item in existing):
        return path
    record = {
        "schema_version": "1.0",
        "kind": "confirmed_creative_brief_lesson",
        "brief_id": record_id,
        "task_id": task.task_id,
        "title": task.title,
        "created_at": _now(),
        "topic": str(brief.get("topic", "")).strip(),
        "core_position": str(brief.get("core_position", "")).strip(),
        "target_audience": str(brief.get("target_audience", "")).strip(),
        "desired_outcome": str(brief.get("desired_outcome", "")).strip(),
        "production_preference": str(brief.get("production_preference", "undecided")),
        "presenter_preference": str(brief.get("presenter_preference", "undecided")),
        "human_confirmed": True,
        "raw_draft_stored": False,
        "source_video_or_transcript_read": False,
    }
    _append_jsonl(path, record)
    refresh_knowledge_library(storage_root)
    return path


def load_confirmed_brief_lessons(
    storage_root: str | Path,
    *,
    limit: int = 6,
) -> list[dict[str, Any]]:
    rows = _read_jsonl(learning_root(storage_root) / "已确认创作需求.jsonl")
    return list(reversed(rows))[: max(1, min(int(limit), 20))]


def _metric(value: Any, label: str) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(str(value).replace(",", "").strip())
    except ValueError as exc:
        raise ValueError(f"{label}应填写整数；没有可留空。") from exc
    if number < 0:
        raise ValueError(f"{label}不能小于 0。")
    return number


def save_post_publish_review(
    storage_root: str | Path,
    task: LearningTask,
    value: dict[str, Any],
) -> RetrospectiveResult:
    """Save a manual post-publication review without fetching platform data."""

    next_rule = str(value.get("next_time_rule", "")).strip()
    if not next_rule:
        raise ValueError("请至少填写“下一条内容要遵守的规则”，复盘才能变成下一次写作的改进。")
    platform = str(value.get("platform", "")).strip() or "未填写"
    record = {
        "schema_version": "1.0",
        "kind": "manual_post_publish_review",
        "review_id": str(uuid.uuid4()),
        "task_id": task.task_id,
        "title": task.title,
        "topic": _task_topic(task),
        "created_at": _now(),
        "published_at": str(value.get("published_at", "")).strip(),
        "platform": platform,
        "published_url": str(value.get("published_url", "")).strip(),
        "metrics": {
            "play_count": _metric(value.get("play_count"), "播放量"),
            "like_count": _metric(value.get("like_count"), "点赞数"),
            "comment_count": _metric(value.get("comment_count"), "评论数"),
            "collect_count": _metric(value.get("collect_count"), "收藏数"),
            "share_count": _metric(value.get("share_count"), "分享数"),
            "completion_rate_percent": str(value.get("completion_rate_percent", "")).strip(),
        },
        "what_worked": str(value.get("what_worked", "")).strip(),
        "what_to_improve": str(value.get("what_to_improve", "")).strip(),
        "audience_feedback": str(value.get("audience_feedback", "")).strip(),
        "next_time_rule": next_rule,
        "metric_collection": "manual_user_input_only",
        "automatic_platform_access": False,
    }
    per_task = Path(task.job_dir) / "writing" / "post-publish-review.json"
    _write_json(per_task, record)
    global_path = learning_root(storage_root) / "发布后复盘.jsonl"
    _append_jsonl(global_path, record)
    refresh_knowledge_library(storage_root)
    return RetrospectiveResult(per_task, global_path)


def load_post_publish_lessons(storage_root: str | Path, *, limit: int = 6) -> list[dict[str, Any]]:
    rows = _read_jsonl(learning_root(storage_root) / "发布后复盘.jsonl")
    return list(reversed(rows))[: max(1, min(int(limit), 20))]


def load_task_post_publish_review(task: LearningTask) -> dict[str, Any]:
    path = Path(task.job_dir) / "writing" / "post-publish-review.json"
    return _read_json(path) if path.is_file() else {}
