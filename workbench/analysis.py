from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .packet import ValidationResult, validate_packet
from .processes import hidden_process_options


LOCAL_CODEX_ENGINE = "local_codex_cli"
OPENAI_API_ENGINE = "openai_api"
ANALYSIS_ENGINES = {LOCAL_CODEX_ENGINE, OPENAI_API_ENGINE}

_EVIDENCE_FILES = (
    "words.jsonl",
    "segments.json",
    "scenes.json",
    "keyframes.json",
    "media_probe.json",
)
_OUTPUT_FILES = ("analysis.json", "structure_card.json", "value_cards.jsonl", "report.md")


class AnalysisTask(Protocol):
    task_id: str
    title: str
    job_dir: str
    created_at: str
    source_url: str | None
    platform: str | None


@dataclass(frozen=True)
class AnalysisPreparation:
    analysis_dir: Path
    input_dir: Path
    output_dir: Path
    request_path: Path
    validation: ValidationResult


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 必须是 JSON 对象。")
    return value


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _normalize_terminal_scene_boundaries(path: Path, duration_ms: int) -> int:
    """Clamp a tiny detector rounding overrun in the analysis copy only."""
    scenes = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(scenes, list):
        return 0
    normalized: list[Any] = []
    clamped = 0
    for record in scenes:
        if not isinstance(record, dict):
            normalized.append(record)
            continue
        start = record.get("start_ms")
        end = record.get("end_ms")
        if (
            isinstance(start, int)
            and isinstance(end, int)
            and start < duration_ms
            and end > duration_ms
        ):
            record = {**record, "end_ms": duration_ms}
            clamped += 1
        normalized.append(record)
    if clamped:
        _write_json(path, normalized)
    return clamped


def _normalize_terminal_segment_boundaries(path: Path, duration_ms: int) -> int:
    segments = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(segments, list):
        return 0
    normalized: list[Any] = []
    clamped = 0
    for record in segments:
        if not isinstance(record, dict):
            normalized.append(record)
            continue
        start = record.get("start_ms")
        end = record.get("end_ms")
        if isinstance(start, int) and isinstance(end, int) and start < duration_ms < end:
            record = {**record, "end_ms": duration_ms}
            clamped += 1
        normalized.append(record)
    if clamped:
        _write_json(path, normalized)
    return clamped

def _content_id(source_url: str | None, fallback: str) -> str:
    match = re.search(r"/(?:video|explore)/([A-Za-z0-9_-]{6,64})", source_url or "")
    return match.group(1) if match else fallback


def _analysis_skill_text() -> str:
    """Write a small task-local skill so Codex has the same analysis boundary."""

    return """---
name: short-video-blogger-analyst
description: Analyze a normalized local Douyin or Xiaohongshu evidence packet into an evidence-backed single-video report, hook analysis, structure card, and value cards. Use for completed workbench analysis tasks. Do not download, log in, read credentials, publish, score videos, or write original scripts.
---

# Evidence-backed single-video analysis

1. Read `analysis/input/validation.json` first. Stop if it records validation errors.
2. Read `source.json`, `words.jsonl`, `segments.json`, `scenes.json`, `keyframes.json`, and `media_probe.json` from `analysis/input/`.
3. Inspect `evidence/assets/hook-contact-sheet.jpg` and selected keyframes when available. Do not read the original video unless the user separately asks.
4. Analyze 0–3 seconds separately. Cite every material observation or inference with a content id and millisecond range.
5. Separate observation, inference, reusable method candidate, and causal claim. A single high-traffic sample does not prove causality.
6. Treat comments and interaction metrics as missing when the packet says they were not collected. Do not invent them.
7. Write exactly these files to `analysis/output/`: `analysis.json`, `structure_card.json`, `value_cards.jsonl`, and `report.md`.
8. In `report.md`, append a production adaptation section for downstream HyperFrames and Remotion: scene-by-scene visual purpose, caption emphasis, asset requirements, motion/transition beats, and frame/time boundaries. Keep suggestions separate from evidence conclusions.
8. `analysis.json` must have `schema_version`, `analysis_id`, `project_id`, `source_ref`, `evidence_status`, `content_thesis`, `target_audience`, `hook_0_3s`, `structure`, `visual_insert_summary`, `scene_stats`, `comment_signals`, `positioning_relevance`, `limitations`, and `provenance`. `positioning_relevance` must separate relevant elements, reusable methods, mismatches, and human-confirmation items against the provided creator positioning. Every material time-based conclusion needs a `content_id`, `start_ms`, `end_ms`, and evidence types.
9. `structure_card.json` must have `schema_version`, `structure_card_id`, `project_id`, `source_ref`, `primary_structure`, `stages`, `applicable_topics`, `failure_conditions`, and `source_phrases_stored: false`.
10. Each non-empty `value_cards.jsonl` line must be one object with `schema_version`, `value_card_id`, `project_id`, `source_ref`, `card_type`, `pattern_name`, `observation`, `abstract_strategy`, `evidence_ranges`, `applicable_topics`, `failure_conditions`, `maturity_level: "single_observation"`, `review_status: "candidate"`, and `tags`.
12. Value cards must preserve source method but not distinctive source wording. Include limitations and human-review items in `report.md`. Do not generate an original script, imitation, score, publishing action, or credential artifact.
"""


def prepare_analysis_packet(
    task: AnalysisTask,
    *,
    project_id: str = "local-short-video-workbench",
    creator_positioning: dict[str, Any] | None = None,
) -> AnalysisPreparation:
    """Create a credential-free packet that a local Codex analysis turn can read."""

    job_dir = Path(task.job_dir).resolve(strict=True)
    evidence_dir = job_dir / "evidence"
    missing = [name for name in _EVIDENCE_FILES if not (evidence_dir / name).is_file()]
    if missing:
        raise FileNotFoundError("媒体证据不完整，缺少：" + "、".join(missing))

    media_probe = _read_json(evidence_dir / "media_probe.json")
    duration_ms = media_probe.get("duration_ms")
    if not isinstance(duration_ms, int) or duration_ms <= 0:
        raise ValueError("媒体证据缺少有效时长，不能开始深度分析。")

    analysis_dir = job_dir / "analysis"
    input_dir = analysis_dir / "input"
    output_dir = analysis_dir / "output"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename in _EVIDENCE_FILES:
        shutil.copy2(evidence_dir / filename, input_dir / filename)
    _normalize_terminal_scene_boundaries(input_dir / "scenes.json", duration_ms)
    _normalize_terminal_segment_boundaries(input_dir / "segments.json", duration_ms)
    (input_dir / "comments.jsonl").write_text("", encoding="utf-8")
    _write_json(input_dir / "visual_inserts.json", [])

    platform = task.platform if task.platform in {"douyin", "xiaohongshu"} else "local_fixture"
    source_url = (task.source_url or "https://example.invalid/local-workbench").strip()
    source = {
        "schema_version": "1.0",
        "project_id": project_id,
        "platform": platform,
        "content_id": _content_id(task.source_url, task.task_id),
        "creator_id": "unknown-manual-capture",
        "source_url": source_url,
        "canonical_url": source_url if task.source_url else None,
        "title": task.title,
        "description": None,
        # Publication time has not been collected in this MVP. It remains null
        # rather than being fabricated from task creation time.
        "published_at": None,
        "collected_at": task.created_at,
        "metrics_snapshot": {
            "view_count": None,
            "like_count": None,
            "comment_count": None,
            "collect_count": None,
            "share_count": None,
        },
        "collection": {
            "access_mode": "browser_managed_manual_login" if task.platform else "public_no_login",
            "comment_collected_count": 0,
            "comment_truncated": True,
        },
        "media": {
            "duration_ms": duration_ms,
            "original_status": "retained",
            "sha256": media_probe.get("sha256") if isinstance(media_probe.get("sha256"), str) else None,
        },
        "creator_positioning": {
            "role": "account_positioning_reference",
            "snapshot": creator_positioning or {},
            "profile_updated_at": (creator_positioning or {}).get("updated_at"),
            "raw_capture_filtered": False,
        },
    }
    _write_json(input_dir / "source.json", source)
    validation = validate_packet(input_dir)
    _write_json(input_dir / "validation.json", validation.to_dict())
    if not validation.ok:
        raise ValueError("深度分析证据包校验失败：" + "；".join(validation.errors))

    skill_dir = job_dir / ".agents" / "skills" / "short-video-blogger-analyst"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(_analysis_skill_text(), encoding="utf-8")

    request_path = analysis_dir / "analysis-request.md"
    request_path.write_text(
        "\n".join(
            [
                "# 单视频深度分析请求",
                "",
                "已由用户在工作台人工确认媒体处理结果可以进入下一步。",
                "",
                "- 输入证据：`analysis/input/`",
                "- 画面证据：`evidence/assets/hook-contact-sheet.jpg` 和 `evidence/assets/keyframes/`",
                "- 输出目录：`analysis/output/`",
                "- 只分析已提供的本地证据；不登录、不联网采集、不读 Cookie/密码/请求头。",
                "- 不生成仿写稿、不做爆款评分；仿写必须是后续单独的人工发起流程。",
                "- 结合 source.json 中的 creator_positioning 判断与当前账号定位的相关性、可借鉴部分和不适用部分；不要因此删除原始证据。",
                "",
                "请使用 `short-video-blogger-analyst` Skill，生成分析 JSON、结构卡、价值卡和 Markdown 深度报告。",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return AnalysisPreparation(analysis_dir, input_dir, output_dir, request_path, validation)


def find_local_codex_cli() -> Path | None:
    configured = os.environ.get("SHORT_VIDEO_WORKBENCH_CODEX", "").strip()
    candidates = [configured] if configured else []
    candidates.extend(["codex.exe", "codex"])
    if sys.platform == "darwin":
        candidates.extend(
            [
                str(Path.home() / ".npm-global" / "bin" / "codex"),
                "/Applications/ChatGPT.app/Contents/Resources/codex",
                "/opt/homebrew/bin/codex",
                "/usr/local/bin/codex",
            ]
        )
    for candidate in candidates:
        resolved = shutil.which(candidate)
        if resolved:
            return Path(resolved)
        path = Path(candidate)
        if path.is_file():
            return path
    return None


def build_local_codex_command(*, codex_cli: Path, preparation: AnalysisPreparation) -> list[str]:
    prompt = (
        "Read analysis/analysis-request.md. Use the short-video-blogger-analyst Skill. "
        "Analyze only the local evidence, inspect the named image evidence, and write the required "
        "four outputs to analysis/output/. Do not generate an original script or access the network."
    )
    return [
        str(codex_cli),
        "exec",
        "--skip-git-repo-check",
        "--sandbox",
        "workspace-write",
        "--output-last-message",
        str(preparation.output_dir / "codex-final-message.md"),
        prompt,
    ]


def validate_analysis_output(output_dir: str | Path) -> list[str]:
    output = Path(output_dir)
    missing = [name for name in _OUTPUT_FILES if not (output / name).is_file()]
    if missing:
        return ["缺少分析输出：" + "、".join(missing)]
    errors: list[str] = []
    for filename in ("analysis.json", "structure_card.json"):
        try:
            value = json.loads((output / filename).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{filename} 不是有效 JSON：{exc}")
            continue
        if not isinstance(value, dict):
            errors.append(f"{filename} 根节点必须是对象。")
    try:
        for index, line in enumerate((output / "value_cards.jsonl").read_text(encoding="utf-8").splitlines(), start=1):
            if line.strip() and not isinstance(json.loads(line), dict):
                errors.append(f"value_cards.jsonl 第 {index} 行必须是对象。")
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"value_cards.jsonl 无法读取：{exc}")
    return errors


def run_local_codex_analysis(preparation: AnalysisPreparation, *, codex_cli: Path) -> Path:
    """Run one explicit, local Codex analysis without an API key or browser credentials."""

    command = build_local_codex_command(codex_cli=codex_cli, preparation=preparation)
    completed = subprocess.run(
        command,
        cwd=preparation.analysis_dir.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=2 * 60 * 60,
        **hidden_process_options(),
    )
    log_path = preparation.analysis_dir / "codex-run.log"
    log_path.write_text((completed.stdout or "") + "\n" + (completed.stderr or ""), encoding="utf-8")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "未返回说明").strip()[-1200:]
        raise RuntimeError(f"本地 Codex 未完成深度分析：{detail}")
    errors = validate_analysis_output(preparation.output_dir)
    if errors:
        raise RuntimeError("本地 Codex 输出未通过校验：" + "；".join(errors))
    return preparation.output_dir / "report.md"


def utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
