from __future__ import annotations

"""Human-review records kept separate from generated analysis output.

The analysis skill produces candidate methods.  This module deliberately never
edits that raw output in place: a reviewer works on a sibling ``analysis/review``
package instead.  That keeps the original evidence-backed result auditable while
allowing the user to correct language and explicitly approve reusable methods.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol


REVIEW_STATUSES = {"candidate", "approved", "rejected"}


class ReviewTask(Protocol):
    task_id: str
    job_dir: str
    analysis_path: str | None


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 {path.name}：{exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 必须是 JSON 对象。")
    return value


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"无法读取 {path.name}：{exc}") from exc
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name} 第 {line_number} 行不是有效 JSON：{exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path.name} 第 {line_number} 行必须是 JSON 对象。")
        rows.append(row)
    return rows


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _normalize_status(value: Any) -> str:
    return str(value) if str(value) in REVIEW_STATUSES else "candidate"


def _normalize_card(card: dict[str, Any]) -> dict[str, Any]:
    result = dict(card)
    result["review_status"] = _normalize_status(result.get("review_status"))
    result["maturity_level"] = "human_approved" if result["review_status"] == "approved" else "single_observation"
    return result


def _has_primary_structure(value: Any) -> bool:
    """Accept both legacy text and current structured analysis output."""

    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        # Current analysis stores the human label and explanation separately,
        # while older tasks stored one plain string in this field.
        return any(
            bool(str(value.get(key, "")).strip())
            for key in ("name", "title", "label", "description")
        )
    return bool(str(value or "").strip())


@dataclass
class ReviewPackage:
    task_id: str
    analysis_dir: Path
    review_dir: Path
    report_markdown: str
    review_summary: str
    structure_card: dict[str, Any]
    value_cards: list[dict[str, Any]]
    reviewer_notes: str = ""
    saved_at: str | None = None

    @property
    def approved_cards(self) -> list[dict[str, Any]]:
        return [card for card in self.value_cards if card.get("review_status") == "approved"]

    @property
    def structure_status(self) -> str:
        return _normalize_status(self.structure_card.get("review_status"))


def _analysis_dir(task: ReviewTask) -> Path:
    candidate = Path(task.analysis_path) if task.analysis_path else Path(task.job_dir) / "analysis"
    if not candidate.is_dir():
        raise FileNotFoundError("尚未找到深度分析目录；请先完成深度分析。")
    return candidate


def _build_user_review_digest(raw_report: str, cards: list[dict[str, Any]]) -> str:
    """Turn the full analysis into an editable reviewer-facing version.

    The deep-analysis report remains the authoritative evidence-backed record.
    A review is not a tiny conclusion card: the reviewer still needs the full
    chain of reasoning, structure, risks, and candidate methods.  This copy
    removes source identifiers, timestamps, and evidence-system labels that
    are useful for audit but distracting during human editing.
    """

    text = raw_report.replace("\r\n", "\n")
    citation_patterns = (
        r"\s*\[证据：[^\]]*\]",
        r"\s*\[[^\]]*(?:transcript|keyframe|hook_contact_sheet|scenes|media_probe|visual_insert)[^\]]*\]",
    )
    for pattern in citation_patterns:
        text = re.sub(pattern, "", text, flags=re.IGNORECASE)
    text = re.sub(r"^表内所有时间范围的.*content_id.*$\n?", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\[证据：[^\]]*\]\s*$\n?", "", text, flags=re.MULTILINE)

    replacements = {
        "# 单视频深度分析报告": "# 单视频审核稿（可直接修改）",
        "## 结论": "## 一、先看结论",
        "## 1. 内容定位": "## 二、这条视频讲给谁、承诺什么",
        "## 2. 0–3 秒开头": "## 三、前 3 秒：它怎样让人继续看",
        "### 观察": "### 你实际看到的做法",
        "### 推断": "### 这套做法可能起到的作用",
        "### 可复用方法候选": "### 你可以判断是否采用的方法",
        "## 3. 结构拆解": "## 四、内容结构：每一段承担什么任务",
        "## 4. 教学设计": "## 五、讲解与说服：值得学习什么",
        "### 有效设计观察": "### 值得借鉴",
        "### 可能的流失风险": "### 可能需要避免",
        "## 5. 视觉表达": "## 六、画面表达：人物、界面和提示各做什么",
        "## 6. 场景节奏": "## 七、节奏：快慢如何安排",
        "## 7. 可复用价值卡摘要": "## 八、可沉淀的方法候选",
        "## 8. 评论与传播信号": "## 九、评论与传播：目前还不知道什么",
        "## 9. 局限与人工复核": "## 十、你需要确认或修正的地方",
        "### 局限": "### 当前信息的不足",
        "### 建议人工复核": "### 建议你回看确认",
        "single_observation": "单条样本候选",
        "candidate": "候选（尚未审核）",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    text = text.replace(
        "规范化数据记录 visual_insert_count: 0，因此不能计算视觉插入频率。",
        "自动识别到的独立插入素材为 0，因此本次不统计插入频率，只根据关键帧判断画面方法。",
    )
    text = re.sub(
        r"由于所有\s*scene_type\s*均为\s*other，",
        "由于镜头类别暂未自动区分人像、界面或素材，",
        text,
    )
    text = text.replace("未访问网络，未打开原视频。", "这份判断来自本地转写、镜头和关键画面；可按你的实际观察修改。")
    text = re.split(r"^## 10\. 边界声明\s*$", text, maxsplit=1, flags=re.MULTILINE)[0]
    text = re.sub(r"^>\s?", "", text, flags=re.MULTILINE)
    text = text.replace("**", "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    reviewer_prompts = [
        "## 十一、我的审核意见（请直接修改或补充）",
        "",
        "1. 我最认可、准备保留的方法：",
        "2. 我不采用、或需要改造的方法：",
        "3. 我准备把它用在哪一类选题或账号内容中：",
        "4. 我还需要回看、核验或补充的地方：",
        "",
        "## 审核操作提示",
        f"本次共有 {len(cards)} 张方法卡。请在“价值方法审核”中逐条标记：候选（暂不使用）、审核通过（可使用）或不采用。",
        "这份审核稿可以自由改写；原始含证据的深度报告仍保留在上一步“查看深度分析”。",
    ]
    return "\n".join([text, "", *reviewer_prompts]).strip() + "\n"


def load_review_package(task: ReviewTask) -> ReviewPackage:
    """Load saved human edits if present, otherwise seed a review from analysis output."""

    analysis_dir = _analysis_dir(task)
    output_dir = analysis_dir / "output"
    review_dir = analysis_dir / "review"
    manifest_path = review_dir / "review.json"
    use_review = manifest_path.is_file()
    source_dir = review_dir if use_review else output_dir
    required = ("structure_card.json", "value_cards.jsonl")
    raw_required = ("report.md", "structure_card.json", "value_cards.jsonl")
    raw_missing = [name for name in raw_required if not (output_dir / name).is_file()]
    if raw_missing:
        raise FileNotFoundError("原始深度分析缺少：" + "、".join(raw_missing))
    missing = [name for name in required if not (source_dir / name).is_file()]
    if missing:
        raise FileNotFoundError("审核包缺少：" + "、".join(missing))
    structure = _read_object(source_dir / "structure_card.json")
    structure["review_status"] = _normalize_status(structure.get("review_status"))
    cards = [_normalize_card(card) for card in _read_jsonl(source_dir / "value_cards.jsonl")]
    reviewer_notes = ""
    saved_at: str | None = None
    review_summary = ""
    legacy_summary = ""
    if use_review:
        manifest = _read_object(manifest_path)
        reviewer_notes = str(manifest.get("reviewer_notes", ""))
        saved_at = str(manifest["saved_at"]) if manifest.get("saved_at") else None
        summary_path = review_dir / "review-summary.md"
        saved_summary = (
            summary_path.read_text(encoding="utf-8")
            if summary_path.is_file()
            else str(manifest.get("review_summary", ""))
        )
        if manifest.get("review_summary_format") == "full_user_digest_v2":
            review_summary = saved_summary
        else:
            legacy_summary = saved_summary
    if not review_summary.strip():
        review_summary = _build_user_review_digest(
            (output_dir / "report.md").read_text(encoding="utf-8"), cards
        )
    if legacy_summary.strip():
        review_summary = "\n".join(
            [
                review_summary.rstrip(),
                "",
                "## 之前保存的审核补充（升级时保留，可继续修改）",
                legacy_summary.strip(),
                "",
            ]
        )
    return ReviewPackage(
        task_id=task.task_id,
        analysis_dir=analysis_dir,
        review_dir=review_dir,
        report_markdown=(output_dir / "report.md").read_text(encoding="utf-8"),
        review_summary=review_summary,
        structure_card=structure,
        value_cards=cards,
        reviewer_notes=reviewer_notes,
        saved_at=saved_at,
    )


def save_review_package(package: ReviewPackage) -> Path:
    """Persist human changes without overwriting generated analysis output."""

    structure = dict(package.structure_card)
    structure["review_status"] = _normalize_status(structure.get("review_status"))
    normalized_cards = [_normalize_card(card) for card in package.value_cards]
    if structure["review_status"] == "approved" and not _has_primary_structure(
        structure.get("primary_structure")
    ):
        raise ValueError("审核通过的结构卡必须填写“主要结构”。")
    for index, card in enumerate(normalized_cards, start=1):
        if not str(card.get("value_card_id", "")).strip():
            raise ValueError(f"第 {index} 张价值卡缺少 value_card_id。")
        if not str(card.get("pattern_name", "")).strip():
            raise ValueError(f"第 {index} 张价值卡缺少方法名称。")
        if not str(card.get("abstract_strategy", "")).strip():
            raise ValueError(f"第 {index} 张价值卡缺少抽象策略。")

    saved_at = _now()
    review_dir = package.review_dir
    review_dir.mkdir(parents=True, exist_ok=True)
    (review_dir / "review-summary.md").write_text(
        package.review_summary.rstrip() + "\n", encoding="utf-8"
    )
    _write_json(review_dir / "structure_card.json", structure)
    (review_dir / "value_cards.jsonl").write_text(
        "".join(json.dumps(card, ensure_ascii=False) + "\n" for card in normalized_cards),
        encoding="utf-8",
    )
    _write_json(
        review_dir / "review.json",
        {
            "schema_version": "1.0",
            "kind": "human_review",
            "task_id": package.task_id,
            "saved_at": saved_at,
            "raw_analysis_output": str(package.analysis_dir / "output"),
            "reviewer_notes": package.reviewer_notes.strip(),
            "review_summary": package.review_summary.strip(),
            "review_summary_format": "full_user_digest_v2",
            "structure_review_status": structure["review_status"],
            "value_card_counts": {
                status: sum(card["review_status"] == status for card in normalized_cards)
                for status in sorted(REVIEW_STATUSES)
            },
            "original_analysis_overwritten": False,
        },
    )
    package.structure_card = structure
    package.value_cards = normalized_cards
    package.saved_at = saved_at
    return review_dir / "review.json"
