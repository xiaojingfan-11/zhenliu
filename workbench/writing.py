from __future__ import annotations

"""An explicit, source-safe original-writing handoff for approved methods."""

import json
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .analysis import find_local_codex_cli
from .processes import hidden_process_options
from .review import ReviewPackage


REQUIRED_OUTPUTS = (
    "writing_recipe.json",
    "outline.md",
    "draft.md",
    "review_checklist.md",
    "self_check.md",
    "scene-plan.json",
    "production-brief.md",
    "remotion-brief.md",
    "hyperframes-brief.md",
)


class WritingTask(Protocol):
    task_id: str
    job_dir: str


@dataclass(frozen=True)
class WritingPreparation:
    writing_dir: Path
    input_dir: Path
    output_dir: Path
    request_path: Path


@dataclass(frozen=True)
class ChatGPTExport:
    directory: Path
    prompt_path: Path
    zip_path: Path


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _normalize_lines(value: Any) -> list[str]:
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def normalize_writing_brief(value: dict[str, Any]) -> dict[str, Any]:
    production_preference = str(value.get("production_preference", "undecided")).strip()
    if production_preference not in {"presenter_led", "faceless_motion", "undecided"}:
        production_preference = "undecided"
    presenter_preference = str(value.get("presenter_preference", "undecided")).strip()
    if presenter_preference not in {"real_person", "digital_human", "undecided"}:
        presenter_preference = "undecided"
    field_origins = value.get("field_origins")
    if not isinstance(field_origins, dict):
        field_origins = {}
    mode = str(value.get("mode", "single")).strip().lower()
    if mode not in {"single", "overall"}:
        mode = "single"
    result = {
        "schema_version": "1.0",
        "kind": "user_authored_writing_brief",
        "topic": str(value.get("topic", "")).strip(),
        "core_position": str(value.get("core_position", "")).strip(),
        "target_audience": str(value.get("target_audience", "")).strip(),
        "desired_outcome": str(value.get("desired_outcome", "")).strip(),
        "approximate_duration_seconds": value.get("approximate_duration_seconds"),
        "cta_requirement": str(value.get("cta_requirement", "")).strip(),
        "prohibited_claims_or_expressions": _normalize_lines(value.get("prohibited_claims_or_expressions")),
        "fact_boundary": str(value.get("fact_boundary", "")).strip(),
        "notes": str(value.get("notes", "")).strip(),
        "raw_idea": str(value.get("raw_idea", "")).strip(),
        "field_origins": {
            str(key): str(origin)
            for key, origin in field_origins.items()
            if str(key).strip() and str(origin).strip()
        },
        "production_preference": production_preference,
        "presenter_preference": presenter_preference,
        "materials_available": str(value.get("materials_available", "")).strip(),
        "mode": mode,
    }
    missing = [
        label
        for key, label in (
            ("topic", "新选题"),
            ("core_position", "核心观点"),
            ("target_audience", "目标受众"),
            ("desired_outcome", "希望达成的结果"),
            ("cta_requirement", "CTA 要求"),
            ("fact_boundary", "事实边界"),
        )
        if not result[key]
    ]
    try:
        result["approximate_duration_seconds"] = int(result["approximate_duration_seconds"])
    except (TypeError, ValueError):
        missing.append("预计时长（秒）")
    if isinstance(result["approximate_duration_seconds"], int) and result["approximate_duration_seconds"] <= 0:
        missing.append("预计时长（秒）")
    if missing:
        raise ValueError("请填写：" + "、".join(dict.fromkeys(missing)))
    return result


def _terms(value: Any) -> set[str]:
    text = str(value or "").lower()
    chinese = re.findall(r"[\u4e00-\u9fff]+", text)
    chinese_bigrams = {part[index : index + 2] for part in chinese for index in range(len(part) - 1)}
    latin = set(re.findall(r"[a-z0-9_+-]{2,}", text))
    return chinese_bigrams | latin


def rank_relevant_methods(
    topic: str,
    methods: list[dict[str, Any]],
    *,
    creator_profile: dict[str, Any] | None = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Rank a small, explainable set of approved methods for a new topic."""

    query_terms = _terms(topic)
    if creator_profile:
        query_terms |= _terms(creator_profile.get("content_domains"))
        query_terms |= _terms(creator_profile.get("target_audience"))
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for index, method in enumerate(methods):
        text = " ".join(
            [
                str(method.get("pattern_name", "")),
                str(method.get("abstract_strategy", "")),
                " ".join(str(item) for item in method.get("applicable_topics", []) if item),
                " ".join(str(item) for item in method.get("tags", []) if item),
            ]
        )
        score = len(query_terms & _terms(text))
        result = dict(method)
        result["relevance_score"] = score
        result["relevance_reason"] = (
            "与当前选题、内容领域或受众存在关键词关联。"
            if score
            else "没有明显关键词关联；作为已审核通过的方法备用。"
        )
        ranked.append((score, -index, result))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in ranked[: max(1, min(int(limit), 8))]]


def build_initial_writing_guidance(
    review: ReviewPackage,
    knowledge_methods: list[dict[str, Any]],
    *,
    topic: str = "",
    selected_card_ids: list[str] | None = None,
    creator_profile: dict[str, Any] | None = None,
    revision_lessons: list[dict[str, Any]] | None = None,
    post_publish_lessons: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create editable, source-safe suggestions for the writing form.

    A topic still comes from the user.  Suggestions never pretend that a
    single analysed video proves a fact; they only turn approved methods into
    a practical first draft of the *brief*, and only fill blank form fields.
    """

    clean_topic = topic.strip() or "这个新选题"
    catalog = [
        *[{**card, "origin": "当前审核"} for card in review.approved_cards],
        *[{**card, "origin": "本地知识库"} for card in knowledge_methods],
    ]
    selected = set(selected_card_ids or [])
    if selected_card_ids is None:
        chosen = [card for card in catalog if card.get("origin") == "当前审核"][:8]
    else:
        chosen = [card for card in catalog if str(card.get("value_card_id")) in selected][:8]
    recommended = rank_relevant_methods(
        clean_topic,
        catalog,
        creator_profile=creator_profile,
        limit=8,
    )
    current = [card for card in chosen if card.get("origin") == "当前审核"]
    knowledge_selected = [card for card in chosen if card.get("origin") == "本地知识库"]
    method_lines = [
        f"- 当前审核通过｜{card.get('pattern_name', '未命名方法')}：{card.get('abstract_strategy', '')}"
        for card in current
    ]
    knowledge_lines = [
        f"- 本地知识库｜{card.get('pattern_name', '未命名方法')}：{card.get('abstract_strategy', '')}"
        for card in knowledge_selected
    ]
    structure = str(review.structure_card.get("primary_structure") or "先明确问题，再给出可执行路径，最后收束行动。")
    guidance_lines = [
        "当前建议来自你审核通过的方法、创作档案和人工复盘；你可以全部改成自己的表达。",
        "",
        "【建议的内容组织】",
        structure,
    ]
    if method_lines:
        guidance_lines.extend(["", "【当前视频中已审核通过的方法】", *method_lines])
    if knowledge_lines:
        guidance_lines.extend(["", "【本地知识库参考】", *knowledge_lines])
    if recommended:
        guidance_lines.extend(
            [
                "",
                "【按当前选题自动优先推荐（含本地知识库参考）】",
                *[
                    f"- {card.get('pattern_name', '未命名方法')}：{card.get('relevance_reason', '')}"
                    for card in recommended[:4]
                ],
            ]
        )
    if creator_profile and any(str(value).strip() for value in creator_profile.values() if isinstance(value, str)):
        profile_lines = [
            f"- {label}：{creator_profile.get(key)}"
            for key, label in (
                ("content_domains", "内容领域"),
                ("target_audience", "默认受众"),
                ("voice_and_tone", "默认口吻"),
                ("preferred_structure", "偏好结构"),
            )
            if str(creator_profile.get(key, "")).strip()
        ]
        if profile_lines:
            guidance_lines.extend(["", "【创作档案】", *profile_lines])
    revision_lines = [
        f"- 改稿经验：{item.get('reason', '')}"
        for item in (revision_lessons or [])[:3]
        if str(item.get("reason", "")).strip()
    ]
    if revision_lines:
        guidance_lines.extend(["", "【你过去主动改过的地方】", *revision_lines])
    retrospective_lines = [
        f"- 下次规则：{item.get('next_time_rule', '')}"
        for item in (post_publish_lessons or [])[:3]
        if str(item.get("next_time_rule", "")).strip()
    ]
    if retrospective_lines:
        guidance_lines.extend(["", "【发布后复盘带来的规则】", *retrospective_lines])
    guidance_lines.extend(
        [
            "",
            "【填写原则】",
            "- 新选题由你决定；系统不会替你从来源视频复制选题。",
            "- 核心观点只表达一个可讲清的判断，不要堆多个卖点。",
            "- 没有亲自验证的价格、版本、数据或效果，要么不写，要么标记“待核验”。",
        ]
    )
    profile = creator_profile or {}
    default_audience = str(profile.get("target_audience", "")).strip() or (
        f"对“{clean_topic}”感兴趣、但还没有完成第一步的人。"
    )
    default_fact_boundary = str(profile.get("default_fact_boundary", "")).strip() or (
        "只写我亲自验证过的步骤和体验；价格、版本、额度、数据和第三方功能等未核实信息不写，"
        "必要时标记为[待核验]。"
    )
    default_prohibited = str(profile.get("default_prohibited_expressions", "")).strip()
    return {
        "field_defaults": {
            "core_position": f"围绕“{clean_topic}”，先解决目标受众最常见的一个犹豫，再给出能马上执行的最小路径。",
            "target_audience": default_audience,
            "desired_outcome": "让观众理解核心方法，并知道自己看完后可以先做哪一个具体动作。",
            "duration": "60",
            "cta": "评论区说说你目前最想解决、但还没开始的那一步。",
            "fact_boundary": default_fact_boundary,
            "prohibited_expressions": default_prohibited,
        },
        "method_summary": "\n".join(guidance_lines),
        "knowledge_method_count": len(knowledge_methods),
        "current_method_count": len(current),
        "selected_method_count": len(chosen),
        "recommended_methods": recommended,
    }


def _writer_skill_text(mode: str = "single") -> str:
    single_rule = (
        "9. This is single-reference recasting: when `reference-materials/transcript.txt` exists, read it as the source content before outlining. Keep its topic, every major information point and argument order when the user did not provide replacements; do not compress a long source into a short summary. The target duration in the brief is intentional: at a natural Chinese speaking pace, make the complete read-aloud script roughly match it (within 20% unless the user's requirement says otherwise). Do not invent missing facts."
        if mode == "single" else
        "9. This is overall-analysis writing: synthesize the selected analysis packages and drafts into a new topic, structure and complete read-aloud script."
    )
    return f"""---
name: short-video-original-scriptwriter
description: Create an original short-video spoken script from the user-authored brief and human-approved local methods. Do not analyze, collect, log in, download, access the original video, or publish.
---

# Original writing from approved methods

1. Read only files in `writing/input/`: the user brief, approved structure/methods, creator profile, revision lessons, and post-publication lessons. If `writing/input/reference-materials/` exists, read its analysis notes and human-facing drafts as additional references; use only abstract structure and methods, never copy distinctive wording.
2. Use the user-selected mode below. For overall analysis, use abstract functions only: hook function, argument order, evidence role, pacing role, and CTA role. For single-reference recasting, preserve the requested topic and information order while rewriting into natural spoken Chinese; do not add unsupported facts.
3. The brief defines a new topic, audience, outcome, duration, CTA, and fact boundary. The profile and lessons are editable preferences, not facts or guarantees. Do not invent facts, prices, product behavior, quotes, or outcomes. Mark unsupported factual claims as `[待核验]`.
4. The brief may include a production preference. For `presenter_led`, write
   natural spoken lines that a real person or digital presenter can perform,
   and keep proof screens or examples as supporting inserts. For
   `faceless_motion`, write concise narration that can be divided into
   Remotion/HyperFrames visual beats. Do not generate the final production
   storyboard here; that is a later, separately confirmed step.
5. Write exactly nine files to `writing/output/`: `writing_recipe.json`, `outline.md`, `draft.md`, `review_checklist.md`, `self_check.md`, `scene-plan.json`, `production-brief.md`, `remotion-brief.md`, and `hyperframes-brief.md`.
6. `writing_recipe.json` must identify selected approved card IDs and source-safe abstract functions, with no source phrases. `outline.md` must include timing and section intent. `draft.md` must be an original oral script or narration. `review_checklist.md` must cover fact support, source-phrase leakage, audience fit, CTA fit, production fit, and final human edits. `self_check.md` must plainly list: which profile/feedback rules were applied, potential factual gaps, any methods that did not fit, and the human edits still required.
7. `scene-plan.json` is the internal machine-readable file and must include fps, width, height, total duration, scene id, start/end time or frame, narration range, on-screen text, visual asset, caption emphasis, transition, and a `remotion_component` plus `hyperframes_motion` field for every scene. `production-brief.md`, `remotion-brief.md`, and `hyperframes-brief.md` must be written for a human production reviewer: use plain Chinese, explain the scene logic and actions, and do not expose raw JSON, internal IDs, data attributes, code blocks, or machine validation fields. These are briefs for later production, not a claim that either plugin has already been called.
8. Do not use candidate or rejected cards. Do not access the original video, browser, network, credentials, cookies, or platform pages. Except for the explicitly provided single-reference transcript file, do not access unapproved source material. Do not publish or schedule anything.
{single_rule}
"""


def _production_sync_skill_text() -> str:
    """Instructions for rebuilding production documents from a human-final script."""

    return """---
name: short-video-production-sync
description: Rebuild short-video production documents from a creator's final approved script. The script is immutable.
---

# Synchronize production documents to a human-final script

1. Read `writing/input/final-draft.md` first. It is the sole source of truth for every spoken line. Do not rewrite it, shorten it, add spoken lines to it, or replace it.
2. Read only files in `writing/input/` for supporting context, fact boundaries, approved methods and production preferences. Do not access original media, browser data, network, credentials or platforms.
3. Rebuild these eight files in `writing/output/`: `writing_recipe.json`, `outline.md`, `review_checklist.md`, `self_check.md`, `scene-plan.json`, `production-brief.md`, `remotion-brief.md`, and `hyperframes-brief.md`. Do not write `draft.md`.
4. A Markdown heading at the beginning of `final-draft.md` is a title, not a spoken line. Every other `narration_range` in `scene-plan.json` must be an exact excerpt or an accurate contiguous segmentation of the final draft body. Together the scenes must cover the complete spoken draft in its original order. Do not leave old scenes or old spoken content behind.
5. Recalculate scene timing from the final draft at a natural Chinese speaking pace. Make the total scene duration agree with the final draft instead of retaining timing from the previous AI draft.
6. Keep visuals, on-screen text, transitions, production requirements, Remotion instructions and HyperFrames instructions consistent with the final draft. Where the final draft does not specify a visual, give a neutral, practical production suggestion; never introduce a factual claim as spoken content.
7. In `self_check.md`, explicitly state that this is a production-sync pass, list any final-script facts that still require verification, and identify any visual asset the creator must supply.
"""


def prepare_writing_packet(
    task: WritingTask,
    review: ReviewPackage,
    brief: dict[str, Any],
    *,
    selected_card_ids: list[str] | None = None,
    knowledge_methods: list[dict[str, Any]] | None = None,
    creator_profile: dict[str, Any] | None = None,
    revision_lessons: list[dict[str, Any]] | None = None,
    post_publish_lessons: list[dict[str, Any]] | None = None,
) -> WritingPreparation:
    if review.structure_status != "approved":
        raise ValueError("请先在人工审核台审核通过结构卡，再开始原创仿写。")
    normalized_brief = normalize_writing_brief(brief)
    approved = {
        str(card.get("value_card_id")): {**card, "origin": "当前审核"}
        for card in review.approved_cards
    }
    approved_knowledge = {
        str(card.get("value_card_id")): {**card, "origin": "本地知识库"}
        for card in (knowledge_methods or [])
        if str(card.get("value_card_id", "")).strip()
    }
    catalog = {**approved, **approved_knowledge}
    # ``None`` means the older/default behaviour (use the current review's
    # approved cards). An explicit empty list means that the creator chose to
    # write from their brief/profile only. The distinction matters because the
    # desktop UI now lets a creator deselect all methods deliberately.
    selected_ids = list(approved) if selected_card_ids is None else list(selected_card_ids)
    selected_ids = [card_id for card_id in selected_ids if card_id in catalog]
    if len(selected_ids) > 8:
        raise ValueError("一次仿写最多选择 8 张审核通过的价值卡。")
    selected_cards = [catalog[card_id] for card_id in selected_ids]

    def safe_method(card: dict[str, Any]) -> dict[str, Any]:
        return {
            "value_card_id": card.get("value_card_id"),
            "card_type": card.get("card_type", "other"),
            "pattern_name": card.get("pattern_name", ""),
            "abstract_strategy": card.get("abstract_strategy", ""),
            "applicable_topics": card.get("applicable_topics", []),
            "failure_conditions": card.get("failure_conditions", []),
            "tags": card.get("tags", []),
            "origin": card.get("origin", "本地知识库"),
            "review_status": "approved",
        }

    writing_dir = Path(task.job_dir) / "writing"
    if writing_dir.is_dir() and any(writing_dir.iterdir()):
        history_root = Path(task.job_dir) / "writing-history"
        history_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        archived = history_root / f"{stamp}-{normalized_brief['mode']}"
        writing_dir.replace(archived)
    input_dir = writing_dir / "input"
    output_dir = writing_dir / "output"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_json(input_dir / "writing-brief.json", normalized_brief)
    safe_structure = {
        "structure_card_id": review.structure_card.get("structure_card_id"),
        "primary_structure": review.structure_card.get("primary_structure", ""),
        "applicable_topics": review.structure_card.get("applicable_topics", []),
        "failure_conditions": review.structure_card.get("failure_conditions", []),
        "review_status": "approved",
    }
    _write_json(input_dir / "structure_card.json", safe_structure)
    (input_dir / "value_cards.jsonl").write_text(
        "".join(json.dumps(safe_method(card), ensure_ascii=False) + "\n" for card in selected_cards),
        encoding="utf-8",
    )
    _write_json(input_dir / "creator-profile.json", creator_profile or {})
    _write_json(input_dir / "revision-lessons.json", (revision_lessons or [])[:6])
    _write_json(input_dir / "post-publish-lessons.json", (post_publish_lessons or [])[:6])
    _write_json(
        input_dir / "source-safety.json",
        {
            "schema_version": "1.0",
            "kind": "writing_input_boundary",
            "input_contains_raw_video": False,
            "input_contains_transcript": False,
            "input_contains_browser_data": False,
            "input_contains_credentials": False,
            "input_contains_raw_revision_drafts": False,
            "input_contains_source_video_phrases": False,
            "selected_card_ids": selected_ids,
            "reviewed_at": review.saved_at,
        },
    )
    skill_dir = Path(task.job_dir) / ".agents" / "skills" / "short-video-original-scriptwriter"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(_writer_skill_text(normalized_brief["mode"]), encoding="utf-8")
    request_path = writing_dir / "writing-request.md"
    request_path.write_text(
        "\n".join(
            [
                "# 原创仿写请求",
                "",
                "该任务由用户在人工审核台明确发起。",
                "- 输入仅限 `writing/input/` 中的用户简报、审核通过的方法、创作档案与人工反馈规则。",
                "- 单条复刻模式可读取 writing/input/reference-materials/transcript.txt 作为上一条文案内容；总体分析模式只读取分析包和成稿中的结构方法。",
                "- 按用户选择的主题和内容要求组织成稿；未填写时沿用上一条素材的主题和内容主线。",
                "- 输出目录：`writing/output/`。",
                "",
                "请使用 `short-video-original-scriptwriter` Skill，生成原创稿、scene-plan.json、production-brief.md、remotion-brief.md 和 hyperframes-brief.md。",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return WritingPreparation(writing_dir, input_dir, output_dir, request_path)


def export_chatgpt_writing_package(preparation: WritingPreparation) -> ChatGPTExport:
    """Create one ready-to-upload Markdown task file for ChatGPT web.

    The creator does not need to inspect or assemble any prompt. The file
    contains only source-safe inputs from the approved writing packet.
    """

    directory = preparation.writing_dir / "chatgpt-manual"
    directory.mkdir(parents=True, exist_ok=True)

    def read_json(name: str, fallback: Any) -> Any:
        path = preparation.input_dir / name
        if not path.is_file():
            return fallback
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return fallback

    def display(value: Any, fallback: str = "未填写") -> str:
        result = str(value or "").strip()
        return result or fallback

    def string_list(value: Any) -> list[str]:
        if isinstance(value, str):
            return [item.strip() for item in value.splitlines() if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []

    brief = read_json("writing-brief.json", {})
    structure = read_json("structure_card.json", {})
    profile = read_json("creator-profile.json", {})
    revisions = read_json("revision-lessons.json", [])
    retrospectives = read_json("post-publish-lessons.json", [])
    cards_path = preparation.input_dir / "value_cards.jsonl"
    methods: list[dict[str, Any]] = []
    if cards_path.is_file():
        for line in cards_path.read_text(encoding="utf-8").splitlines():
            try:
                card = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(card, dict):
                methods.append(card)
    production_preference = str(brief.get("production_preference", "undecided"))
    presenter_preference = str(brief.get("presenter_preference", "undecided"))
    production_label = {
        "presenter_led": "人物讲述视频",
        "faceless_motion": "无人物动态视频",
    }.get(production_preference, "暂不确定，由内容适配性给出建议")
    presenter_label = {
        "real_person": "真人口播",
        "digital_human": "数字人口播",
    }.get(presenter_preference, "暂不确定")

    task_lines = [
        "# 请按以下任务生成原创短视频稿",
        "",
        "你是一名中文短视频原创口播脚本编辑。请严格依据本文件生成内容。",
        "不要联网检索、不要登录或发布内容；不要复制参考视频的原句、故事、案例或人格表达。",
        "没有被确认的价格、版本、数据、效果和第三方功能，不得编造；必要时标记为 `[待核验]`。",
        "",
        "## 本次创作简报",
        f"- 新选题：{display(brief.get('topic'))}",
        f"- 核心观点：{display(brief.get('core_position'))}",
        f"- 目标受众：{display(brief.get('target_audience'))}",
        f"- 希望达成的结果：{display(brief.get('desired_outcome'))}",
        f"- 预计时长：{display(brief.get('approximate_duration_seconds'))} 秒",
        f"- 行动引导（CTA）：{display(brief.get('cta_requirement'))}",
        f"- 生产方向：{production_label}",
        f"- 人物形式：{presenter_label}",
        f"- 已有素材情况：{display(brief.get('materials_available'), '暂不确定')}",
        "",
        "## 事实边界（必须遵守）",
        display(brief.get("fact_boundary")),
        "",
        "## 禁用主张 / 表达",
    ]
    prohibited = string_list(brief.get("prohibited_claims_or_expressions"))
    task_lines.extend([f"- {item}" for item in prohibited] or ["- 不得虚构事实、承诺播放量、涨粉或收益。"])

    task_lines.extend(["", "## 已审核通过、可借鉴的抽象方法"])
    if methods:
        for card in methods:
            task_lines.append(
                f"- {display(card.get('pattern_name'))}：{display(card.get('abstract_strategy'))}"
            )
    else:
        task_lines.append("- 本次未选具体方法；仅按创作简报和事实边界完成原创写作。")

    task_lines.extend(["", "## 建议内容结构", display(structure.get("primary_structure")), "", "## 创作档案"])
    profile_entries = (
        ("content_domains", "内容领域"),
        ("target_audience", "默认受众"),
        ("voice_and_tone", "默认口吻"),
        ("preferred_structure", "偏好结构"),
        ("visual_and_shooting_preferences", "画面与拍摄偏好"),
    )
    profile_lines = [
        f"- {label}：{display(profile.get(key), '')}"
        for key, label in profile_entries
        if str(profile.get(key, "")).strip()
    ]
    task_lines.extend(profile_lines or ["- 没有额外档案；以本次创作简报为准。"])

    task_lines.extend(["", "## 过去人工改稿经验"])
    revision_lines = [
        f"- {display(item.get('reason'), '')}"
        for item in revisions
        if isinstance(item, dict) and str(item.get("reason", "")).strip()
    ][:3]
    task_lines.extend(revision_lines or ["- 暂无。"])

    task_lines.extend(["", "## 过去发布后的复盘规则"])
    retrospective_lines = [
        f"- {display(item.get('next_time_rule'), '')}"
        for item in retrospectives
        if isinstance(item, dict) and str(item.get("next_time_rule", "")).strip()
    ][:3]
    task_lines.extend(retrospective_lines or ["- 暂无。"])

    output_format = [
        "",
        "## 请按此格式输出",
        "1. 内容结构：按时间段说明每一段的作用；",
        "2. 完整原创稿：自然、具体，可以直接口播或录制旁白；",
    ]
    if production_preference == "faceless_motion":
        output_format.extend(
            [
                "3. 无人物视觉建议：逐段说明旁白对应的录屏、截图、图形解释或动态文字；"
                "明确哪些适合 Remotion 编排，哪些适合 HyperFrames 动画；",
                "4. 素材提醒：列出必须由我提供或核验的声音、录屏、截图、图片和事实素材；",
            ]
        )
    else:
        output_format.extend(
            [
                "3. 人物讲述建议：逐段说明人物全屏、人物小窗、录屏/截图插入和 "
                "HyperFrames 文字包装；真人与数字人要求不同处要明确标注；",
                "4. 素材提醒：列出要拍摄或生成的人物口播，以及录屏、截图、图片和声音素材；",
            ]
        )
    output_format.extend(
        [
            "5. 写后自检：采用了哪些规则、哪些事实需要人工核验、哪些地方建议我最后修改；",
            "6. 不要把参考方法说成已被数据证明的爆款规律，也不要承诺播放、涨粉或收益；",
            "7. 不要自动发布、不要声称已经调用 Remotion、HyperFrames、数字人或剪辑工具。",
        ]
    )
    task_lines.extend(output_format)

    prompt_path = directory / "给ChatGPT生成原创稿.md"
    prompt_path.write_text("\n".join(task_lines) + "\n", encoding="utf-8")
    # Keep the existing dataclass shape for compatibility. This direct-file
    # workflow deliberately creates no ZIP and no extra input handoff.
    return ChatGPTExport(directory, prompt_path, prompt_path)

def import_chatgpt_draft(task: WritingTask, source_path: str | Path) -> Path:
    """Import only a file explicitly selected by the user from ChatGPT web."""

    source = Path(source_path).expanduser().resolve(strict=True)
    if source.suffix.lower() not in {".md", ".txt"}:
        raise ValueError("请导入 .md 或 .txt 格式的 ChatGPT 成稿。")
    if source.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("导入成稿过大；请只导入本次确认后的文字稿。")
    try:
        content = source.read_text(encoding="utf-8-sig").strip()
    except UnicodeDecodeError:
        content = source.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        raise ValueError("导入文件没有可用文字。")
    writing_dir = Path(task.job_dir) / "writing"
    output = writing_dir / "output"
    output.mkdir(parents=True, exist_ok=True)
    target = output / "draft.md"
    backup = output / "draft-before-chatgpt-import.md"
    if target.is_file() and not backup.is_file():
        shutil.copy2(target, backup)
    imported = output / "draft-imported-chatgpt.md"
    imported.write_text(content + "\n", encoding="utf-8")
    target.write_text(content + "\n", encoding="utf-8")
    return target


def validate_writing_output(output_dir: str | Path) -> list[str]:
    output = Path(output_dir)
    missing = [name for name in REQUIRED_OUTPUTS if not (output / name).is_file()]
    if missing:
        return ["缺少原创仿写输出：" + "、".join(missing)]
    try:
        recipe = json.loads((output / "writing_recipe.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"writing_recipe.json 不是有效 JSON：{exc}"]
    if not isinstance(recipe, dict):
        return ["writing_recipe.json 根节点必须是对象。"]
    return []


def run_local_codex_writing(preparation: WritingPreparation, *, codex_cli: Path | None = None) -> Path:
    cli = codex_cli or find_local_codex_cli()
    if cli is None:
        raise FileNotFoundError("没有检测到本机 Codex 命令行，无法开始原创仿写。")
    command = [
        str(cli),
        "exec",
        "--skip-git-repo-check",
        "--sandbox",
        "workspace-write",
        "--output-last-message",
        str(preparation.writing_dir / "codex-final-message.md"),
        (
            "Read writing/writing-request.md. Use the short-video-original-scriptwriter Skill. "
            "Read only writing/input/ and write all nine required outputs to writing/output/. "
            "Do not access original media, browser data, network, credentials, or platforms."
        ),
    ]
    log_path = preparation.writing_dir / "codex-run.log"
    with log_path.open("w", encoding="utf-8") as log_handle:
        process = subprocess.Popen(
            command,
            cwd=preparation.writing_dir.parent,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **hidden_process_options(),
        )
        try:
            returncode = process.wait(timeout=2 * 60 * 60)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait()
            raise TimeoutError("本机 Codex 原创超过 2 小时，任务已停止。") from exc
    if returncode != 0:
        try:
            detail = log_path.read_text(encoding="utf-8", errors="replace").strip()[-1200:]
        except OSError:
            detail = "未返回说明"
        raise RuntimeError(f"本机 Codex 未完成原创仿写：{detail}")
    errors = validate_writing_output(preparation.output_dir)
    if errors:
        raise RuntimeError("本机 Codex 仿写输出未通过校验：" + "；".join(errors))
    return preparation.output_dir / "draft.md"


def sync_final_draft_production(writing_dir: str | Path, *, codex_cli: Path | None = None) -> Path:
    """Rebuild production files after a human edits ``output/draft.md``.

    The final draft is copied into the input boundary so the production-sync
    task has one authoritative, immutable spoken script.  The function keeps
    a byte-for-byte copy of that script and restores it after Codex finishes:
    even if a model ignores the instruction not to edit the script, the human
    final draft remains the source of truth.
    """

    directory = Path(writing_dir)
    input_dir = directory / "input"
    output_dir = directory / "output"
    final_draft_path = input_dir / "final-draft.md"
    draft_path = output_dir / "draft.md"
    if not final_draft_path.is_file() or not draft_path.is_file():
        raise FileNotFoundError("缺少人工最终逐字稿，无法同步制作资料。")
    final_draft = final_draft_path.read_text(encoding="utf-8", errors="replace").strip()
    if not final_draft:
        raise ValueError("人工最终逐字稿不能为空。")

    skill_path = directory / ".agents" / "skills" / "short-video-production-sync" / "SKILL.md"
    skill_path.parent.mkdir(parents=True, exist_ok=True)
    skill_path.write_text(_production_sync_skill_text(), encoding="utf-8")
    request_path = directory / "production-sync-request.md"
    request_path.write_text(
        "\n".join(
            [
                "# 人工最终文案同步请求",
                "",
                "`input/final-draft.md` 是人工确认后的唯一逐字稿，不得修改。",
                "请完全根据这份逐字稿重建分镜、制作要求与拍摄执行所需文件；",
                "不要沿用与最终文案不一致的旧分镜、旧镜头时间或旧制作提示。",
                "输出目录：`output/`。",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    cli = codex_cli or find_local_codex_cli()
    if cli is None:
        raise FileNotFoundError("没有检测到本机 Codex 命令行，无法同步制作资料。")
    command = [
        str(cli),
        "exec",
        "--skip-git-repo-check",
        "--sandbox",
        "workspace-write",
        "--output-last-message",
        str(directory / "production-sync-final-message.md"),
        (
            "Read production-sync-request.md. Use the short-video-production-sync Skill. "
            "Read only input/ and write the eight production files to output/. "
            "Never edit output/draft.md. Do not access original media, browser data, network, credentials, or platforms."
        ),
    ]
    log_path = directory / "production-sync.log"
    with log_path.open("w", encoding="utf-8") as log_handle:
        process = subprocess.Popen(
            command,
            cwd=directory,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **hidden_process_options(),
        )
        try:
            returncode = process.wait(timeout=2 * 60 * 60)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait()
            raise TimeoutError("本机 Codex 同步制作资料超过 2 小时，任务已停止。") from exc
    # Never permit a production-sync pass to replace the creator's script.
    draft_path.write_text(final_draft + "\n", encoding="utf-8")
    if returncode != 0:
        try:
            detail = log_path.read_text(encoding="utf-8", errors="replace").strip()[-1200:]
        except OSError:
            detail = "未返回说明"
        raise RuntimeError(f"本机 Codex 未完成制作资料同步：{detail}")
    errors = validate_writing_output(output_dir)
    if errors:
        raise RuntimeError("同步后的制作资料未通过校验：" + "；".join(errors))
    return output_dir / "scene-plan.json"
