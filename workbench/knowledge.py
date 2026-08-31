from __future__ import annotations

"""Persist only explicitly approved, source-safe methods to the local knowledge base."""

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .content_assets import refresh_knowledge_library
from .database import initialize_database
from .review import ReviewPackage


class KnowledgeTask(Protocol):
    task_id: str
    job_dir: str


PROJECT_ID = "local-short-video-workbench"


@dataclass(frozen=True)
class KnowledgeResult:
    database_path: Path
    entry_path: Path
    approved_card_count: int
    structure_added: bool


def load_approved_knowledge_methods(
    storage_root: str | Path,
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Read a small local-only set of human-approved methods for UI guidance.

    This is intentionally a suggestion source, not automatic writing or a
    semantic claim about the user's topic.  It never reads raw reports,
    transcripts, browser data, or candidate/rejected cards.
    """

    database_path = Path(storage_root) / "data" / "db" / "workbench.sqlite"
    if not database_path.is_file():
        return []
    safe_limit = max(1, min(int(limit), 20))
    try:
        with sqlite3.connect(database_path) as connection:
            rows = connection.execute(
                """
                SELECT value_card_id, card_type, pattern_name, abstract_strategy,
                       applicability_json, failure_conditions_json, tags_json
                FROM value_cards
                WHERE project_id = ? AND maturity_level = 'human_approved'
                  AND review_status = 'approved'
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (PROJECT_ID, safe_limit),
            ).fetchall()
    except sqlite3.Error:
        return []

    def parse_list(value: Any) -> list[Any]:
        try:
            parsed = json.loads(str(value))
        except (TypeError, json.JSONDecodeError):
            return []
        return parsed if isinstance(parsed, list) else []

    return [
        {
            "value_card_id": row[0],
            "card_type": row[1],
            "pattern_name": row[2],
            "abstract_strategy": row[3],
            "applicable_topics": parse_list(row[4]),
            "failure_conditions": parse_list(row[5]),
            "tags": parse_list(row[6]),
            "origin": "本地知识库",
        }
        for row in rows
    ]


def _read_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 必须是 JSON 对象。")
    return value


def _source_for(task: KnowledgeTask) -> dict[str, Any]:
    source_path = Path(task.job_dir) / "analysis" / "input" / "source.json"
    if not source_path.is_file():
        raise FileNotFoundError("找不到分析来源信息；请先完成深度分析。")
    source = _read_object(source_path)
    platform = source.get("platform")
    if platform not in {"douyin", "xiaohongshu", "local_fixture"}:
        raise ValueError("来源平台不受本地知识库支持。")
    if not isinstance(source.get("content_id"), str) or not source["content_id"]:
        raise ValueError("来源信息缺少 content_id。")
    return source


def _safe_text(value: Any) -> str:
    if isinstance(value, list):
        parts = [_safe_text(item) for item in value]
        return "；".join(part for part in parts if part)
    return str(value).strip() if value is not None else ""


def _safe_knowledge_entry(source: dict[str, Any], review: ReviewPackage) -> dict[str, Any]:
    """Store abstract methods, not transcript or report wording, for later retrieval."""

    structure = review.structure_card
    cards = review.approved_cards
    return {
        "schema_version": "1.0",
        "kind": "reviewed_method_entry",
        "project_id": PROJECT_ID,
        "task_id": review.task_id,
        "source_ref": {
            "platform": source["platform"],
            "creator_id": source.get("creator_id", "unknown-manual-capture"),
            "content_id": source["content_id"],
        },
        "source_title": str(source.get("title", "")).strip(),
        "reviewed_at": review.saved_at,
        "reviewer_notes": review.reviewer_notes.strip(),
        "approved_structure": (
            {
                "structure_card_id": structure.get("structure_card_id"),
                "primary_structure": structure.get("primary_structure", ""),
                "applicable_topics": structure.get("applicable_topics", []),
                "failure_conditions": structure.get("failure_conditions", []),
                "review_status": "approved",
            }
            if review.structure_status == "approved"
            else None
        ),
        "approved_value_cards": [
            {
                "value_card_id": card.get("value_card_id"),
                "card_type": card.get("card_type", "other"),
                "pattern_name": card.get("pattern_name", ""),
                "abstract_strategy": card.get("abstract_strategy", ""),
                "applicable_topics": card.get("applicable_topics", []),
                "failure_conditions": card.get("failure_conditions", []),
                "tags": card.get("tags", []),
                "maturity_level": "human_approved",
                "review_status": "approved",
            }
            for card in cards
        ],
        "source_phrases_stored": False,
        "raw_report_copied": False,
    }


def add_review_to_knowledge(
    task: KnowledgeTask,
    review: ReviewPackage,
    *,
    storage_root: str | Path,
    project_root: str | Path,
) -> KnowledgeResult:
    """Add reviewed structure/cards to SQLite and a portable local JSON entry.

    Candidate and rejected cards are intentionally ignored.  A review may be
    stored with only an approved structure, only approved cards, or both.
    """

    if review.structure_status != "approved" and not review.approved_cards:
        raise ValueError("请至少审核通过一张结构卡或价值卡，再加入本地知识库。")
    source = _source_for(task)
    analysis_path = Path(task.job_dir) / "analysis" / "output" / "analysis.json"
    analysis = _read_object(analysis_path)
    storage = Path(storage_root)
    database_path = storage / "data" / "db" / "workbench.sqlite"
    schema_path = Path(project_root) / "database" / "schema.sql"
    initialize_database(database_path, schema_path)

    entry = _safe_knowledge_entry(source, review)
    knowledge_dir = storage / "knowledge" / PROJECT_ID / "reviewed-methods"
    knowledge_dir.mkdir(parents=True, exist_ok=True)
    entry_path = knowledge_dir / f"{source['platform']}-{source['content_id']}-{task.task_id}.json"
    entry_path.write_text(json.dumps(entry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    platform = str(source["platform"])
    content_id = str(source["content_id"])
    creator_id = str(source.get("creator_id") or "unknown-manual-capture")
    metrics = source.get("metrics_snapshot") if isinstance(source.get("metrics_snapshot"), dict) else {}
    with sqlite3.connect(database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            """
            INSERT INTO projects(project_id, name, description, cross_project_retrieval)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(project_id) DO UPDATE SET updated_at=CURRENT_TIMESTAMP
            """,
            (PROJECT_ID, "本地短视频分析工作台", "人工审核通过的方法知识库"),
        )
        connection.execute(
            """
            INSERT INTO creators(platform, creator_id, display_name, profile_url)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(platform, creator_id) DO UPDATE SET
              display_name=excluded.display_name, profile_url=excluded.profile_url
            """,
            (platform, creator_id, None, None),
        )
        connection.execute(
            """
            INSERT INTO videos(platform, content_id, creator_id, title, description, canonical_url,
                               published_at, duration_ms, content_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, content_id) DO UPDATE SET
              title=excluded.title, canonical_url=excluded.canonical_url,
              duration_ms=excluded.duration_ms, content_sha256=excluded.content_sha256
            """,
            (
                platform,
                content_id,
                creator_id,
                source.get("title"),
                source.get("description"),
                source.get("canonical_url"),
                source.get("published_at"),
                (source.get("media") or {}).get("duration_ms") if isinstance(source.get("media"), dict) else None,
                (source.get("media") or {}).get("sha256") if isinstance(source.get("media"), dict) else None,
            ),
        )
        connection.execute(
            "INSERT OR IGNORE INTO project_sources(project_id, platform, content_id) VALUES (?, ?, ?)",
            (PROJECT_ID, platform, content_id),
        )
        connection.execute(
            """
            INSERT INTO metric_snapshots(platform, content_id, collected_at, view_count, like_count,
                                         comment_count, collect_count, share_count, ranking_basis)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                platform,
                content_id,
                source.get("collected_at"),
                metrics.get("view_count"),
                metrics.get("like_count"),
                metrics.get("comment_count"),
                metrics.get("collect_count"),
                metrics.get("share_count"),
                None,
            ),
        )
        analysis_id = str(analysis.get("analysis_id") or f"analysis-{task.task_id}")
        connection.execute(
            """
            INSERT INTO analyses(analysis_id, project_id, platform, content_id, schema_version,
                                 result_json, evidence_status, skill_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(analysis_id) DO UPDATE SET result_json=excluded.result_json,
              evidence_status=excluded.evidence_status, skill_version=excluded.skill_version
            """,
            (
                analysis_id,
                PROJECT_ID,
                platform,
                content_id,
                str(analysis.get("schema_version", "1.0")),
                json.dumps(analysis, ensure_ascii=False),
                str(analysis.get("evidence_status", "unknown")),
                str((analysis.get("provenance") or {}).get("skill_version", "unknown")),
            ),
        )
        for card in review.approved_cards:
            card_id = str(card["value_card_id"])
            connection.execute(
                """
                INSERT INTO value_cards(value_card_id, project_id, platform, creator_id, content_id,
                                        card_type, pattern_name, abstract_strategy, evidence_json,
                                        applicability_json, failure_conditions_json, maturity_level,
                                        review_status, tags_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'human_approved', 'approved', ?)
                ON CONFLICT(value_card_id) DO UPDATE SET
                  card_type=excluded.card_type, pattern_name=excluded.pattern_name,
                  abstract_strategy=excluded.abstract_strategy, evidence_json=excluded.evidence_json,
                  applicability_json=excluded.applicability_json,
                  failure_conditions_json=excluded.failure_conditions_json,
                  maturity_level='human_approved', review_status='approved', tags_json=excluded.tags_json,
                  updated_at=CURRENT_TIMESTAMP
                """,
                (
                    card_id,
                    PROJECT_ID,
                    platform,
                    creator_id,
                    content_id,
                    str(card.get("card_type", "other")),
                    str(card.get("pattern_name", "")),
                    str(card.get("abstract_strategy", "")),
                    json.dumps(card.get("evidence_ranges", []), ensure_ascii=False),
                    json.dumps(card.get("applicable_topics", []), ensure_ascii=False),
                    json.dumps(card.get("failure_conditions", []), ensure_ascii=False),
                    json.dumps(card.get("tags", []), ensure_ascii=False),
                ),
            )
            connection.execute(
                """
                INSERT INTO value_card_feedback(value_card_id, field_path, previous_value_json,
                                                corrected_value_json, reason_tag, note, review_status)
                VALUES (?, 'review_status', '"candidate"', '"approved"', 'human_review', ?, 'approved')
                """,
                (card_id, review.reviewer_notes.strip() or None),
            )

        item_prefix = f"{platform}:{content_id}:{task.task_id}"
        connection.execute("DELETE FROM knowledge_fts WHERE item_id LIKE ?", (item_prefix + ":%",))
        if review.structure_status == "approved":
            structure = review.structure_card
            structure_text = "\n".join(
                part
                for part in (
                    _safe_text(structure.get("primary_structure")),
                    _safe_text(structure.get("applicable_topics")),
                    _safe_text(structure.get("failure_conditions")),
                )
                if part
            )
            connection.execute(
                "INSERT INTO knowledge_fts(item_id, item_type, project_id, searchable_text) VALUES (?, ?, ?, ?)",
                (item_prefix + ":structure", "approved_structure", PROJECT_ID, structure_text),
            )
        for card in review.approved_cards:
            card_text = "\n".join(
                part
                for part in (
                    _safe_text(card.get("pattern_name")),
                    _safe_text(card.get("abstract_strategy")),
                    _safe_text(card.get("applicable_topics")),
                    _safe_text(card.get("failure_conditions")),
                    _safe_text(card.get("tags")),
                )
                if part
            )
            connection.execute(
                "INSERT INTO knowledge_fts(item_id, item_type, project_id, searchable_text) VALUES (?, ?, ?, ?)",
                (item_prefix + ":card:" + str(card["value_card_id"]), "approved_value_card", PROJECT_ID, card_text),
            )
        connection.commit()
    refresh_knowledge_library(storage)
    return KnowledgeResult(
        database_path=database_path,
        entry_path=entry_path,
        approved_card_count=len(review.approved_cards),
        structure_added=review.structure_status == "approved",
    )
