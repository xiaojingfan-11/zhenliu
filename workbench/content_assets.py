from __future__ import annotations

"""Human-facing content asset folders.

The workbench keeps its machine-readable runtime files in the existing task
directories.  This module creates a small, stable and Chinese-named view for
people.  Large media files are exposed through hard links whenever possible,
so the friendly view normally does not consume a second copy of the video.
"""

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol


class ContentAssetTask(Protocol):
    task_id: str
    title: str
    job_dir: str


CONTENT_ASSETS_NAME = "内容资产"
KNOWLEDGE_LIBRARY_NAME = "01-知识与方法库"
PRODUCTION_LIBRARY_NAME = "03-视频制作项目"


def _safe_filename(value: str, *, fallback: str = "未命名项目", limit: int = 48) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", str(value)).strip(" .-")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned or fallback)[:limit].rstrip(" .-")


def storage_root_from_job(task: ContentAssetTask) -> Path:
    job_dir = Path(task.job_dir).resolve()
    for parent in job_dir.parents:
        if parent.name.lower() == "runtime":
            return parent.parent
    # Non-standard development fixtures still get a local human-facing view.
    return job_dir


def content_assets_root(storage_root: str | Path) -> Path:
    return Path(storage_root) / CONTENT_ASSETS_NAME


def knowledge_library_dir(storage_root: str | Path) -> Path:
    return content_assets_root(storage_root) / KNOWLEDGE_LIBRARY_NAME


def _task_date(task_id: str) -> str:
    raw = str(task_id)[:8]
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return datetime.now().strftime("%Y-%m-%d")


def production_project_dir(task: ContentAssetTask) -> Path:
    root = content_assets_root(storage_root_from_job(task)) / PRODUCTION_LIBRARY_NAME
    suffix = str(task.task_id)[-6:] or "任务"
    name = f"{_task_date(task.task_id)}-{_safe_filename(task.title)}-{suffix}"
    return root / name


def _copy_text(source: Path, target: Path) -> bool:
    if not source.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    text = source.read_text(encoding="utf-8", errors="replace")
    target.write_text(text, encoding="utf-8")
    return True


def _link_media(source: Path, target: Path) -> bool:
    if not source.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        try:
            if target.samefile(source):
                return True
        except OSError:
            pass
        target.unlink()
    try:
        os.link(source, target)
        return True
    except OSError:
        # Avoid silently doubling large videos.  Leave a clear location note.
        pointer = target.with_suffix(target.suffix + ".位置.txt")
        pointer.write_text(
            "该文件系统不支持无额外占用的硬链接。原文件位置：\n"
            + str(source)
            + "\n",
            encoding="utf-8",
        )
        return False


def _read_json(path: Path, fallback: Any) -> Any:
    if not path.is_file():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def ensure_content_assets_overview(storage_root: str | Path) -> Path:
    root = content_assets_root(storage_root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "00-内容资产使用说明.md").write_text(
        """# 内容资产使用说明

这里是工作台专门给用户查看和管理的内容资产目录。

- `01-知识与方法库`：长期反复使用的审核方法、创作档案、改稿经验和发布后复盘。
- `03-视频制作项目`：每条原创视频对应一个中文项目文件夹，按制作流程排列。
- 工作台底层日志、JSON、缓存和执行回执仍保存在 `runtime`，正常使用不需要打开。
- 视频优先使用硬链接显示在这里，通常不会重复占用一份磁盘空间。
- 修改创作档案、审核状态或复盘内容时，优先从工作台界面操作，避免破坏索引。
""",
        encoding="utf-8",
    )
    return root


def sync_production_project(
    task: ContentAssetTask,
    *,
    production_dir: str | Path | None = None,
    review_video: str | Path | None = None,
    final_video: str | Path | None = None,
) -> Path:
    """Refresh one user-facing production project from authoritative files."""

    storage_root = storage_root_from_job(task)
    ensure_content_assets_overview(storage_root)
    project = production_project_dir(task)
    project.mkdir(parents=True, exist_ok=True)
    internal = Path(production_dir) if production_dir else Path(task.job_dir) / "writing" / "production"
    writing = Path(task.job_dir) / "writing"
    plan = _read_json(internal / "production-plan.json", {})
    mode = str(plan.get("production_mode", ""))
    mode_label = "人物讲述" if mode == "presenter_led" else "无人物旁白动态画面"
    (project / "00-从这里开始.md").write_text(
        "\n".join(
            [
                f"# {task.title}",
                "",
                f"- 任务编号：`{task.task_id}`",
                f"- 制作模式：{mode_label if mode else '尚未选择'}",
                "",
                "## 按顺序查看",
                "",
                "1. `01-原创口播稿.md`：最终确认的原创文案。",
                "2. `02-制作方案.md`：画面、声音和制作流程说明。",
                "3. `03-分镜拍摄与剪辑表.csv`：逐镜头执行表，可用 Excel 打开。",
                "4. `04-素材准备清单.md`：拍摄、录屏、截图和音频准备事项。",
                "5. `05-本次素材`：本次明确选择的素材。",
                "6. `06-复核视频.mp4`：自动制作完成、等待人工检查的版本。",
                "7. `07-剪辑终稿.mp4`：本地智能精修后、仍需人工确认的终稿。",
                "",
                "没有生成到的步骤不会伪装成已完成。底层日志和工具回执不放在本目录。",
                "",
            ]
        ),
        encoding="utf-8",
    )
    _copy_text(writing / "output" / "draft.md", project / "01-原创口播稿.md")
    _copy_text(internal / "制作说明.md", project / "02-制作方案.md")
    shoot_tables = [
        internal / "人物口播拍摄与剪辑表.csv",
        internal / "无人物自动画面制作表.csv",
    ]
    for source in shoot_tables:
        if _copy_text(source, project / "03-分镜拍摄与剪辑表.csv"):
            break
    _copy_text(internal / "素材准备清单.md", project / "04-素材准备清单.md")

    public_assets = project / "05-本次素材"
    public_assets.mkdir(parents=True, exist_ok=True)
    manifest = _read_json(internal / "assets-manifest.json", {})
    for index, item in enumerate(manifest.get("assets", []) if isinstance(manifest, dict) else [], start=1):
        if not isinstance(item, dict):
            continue
        relative = str(item.get("relative_path", "")).strip()
        if not relative:
            continue
        source = internal / Path(relative)
        original = _safe_filename(str(item.get("original_name", source.name)), fallback=source.name, limit=80)
        target = public_assets / f"{index:02d}-{original}"
        _link_media(source, target)

    review = Path(review_video) if review_video else internal / "execution" / "output" / "review.mp4"
    final = Path(final_video) if final_video else internal / "editing" / "output" / "final.mp4"
    _link_media(review, project / "06-复核视频.mp4")
    _link_media(final, project / "07-剪辑终稿.mp4")
    return project


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _list_text(value: Any) -> str:
    if isinstance(value, list):
        return "；".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()


def refresh_knowledge_library(storage_root: str | Path) -> Path:
    """Build a readable knowledge-library index without changing source data."""

    storage = Path(storage_root)
    ensure_content_assets_overview(storage)
    library = knowledge_library_dir(storage)
    methods_dir = library / "01-已审核方法"
    profile_dir = library / "02-创作档案"
    revisions_dir = library / "03-人工改稿经验"
    reviews_dir = library / "04-发布后复盘"
    for directory in (methods_dir, profile_dir, revisions_dir, reviews_dir):
        directory.mkdir(parents=True, exist_ok=True)

    legacy = storage / "knowledge" / "local-short-video-workbench"
    method_sources = sorted((legacy / "reviewed-methods").glob("*.json"))
    for source in method_sources:
        entry = _read_json(source, {})
        if not isinstance(entry, dict):
            continue
        source_ref = entry.get("source_ref") if isinstance(entry.get("source_ref"), dict) else {}
        task_id = str(entry.get("task_id", ""))
        platform = {"douyin": "抖音", "xiaohongshu": "小红书"}.get(
            str(source_ref.get("platform", "")), str(source_ref.get("platform", "未知平台"))
        )
        title = _safe_filename(str(entry.get("source_title", "")), fallback=str(source_ref.get("content_id", "方法卡")))
        target = methods_dir / f"{_task_date(task_id)}-{platform}-{title}-{task_id[-6:]}.md"
        lines = [f"# {title}", "", f"- 来源平台：{platform}", f"- 任务编号：`{task_id}`", ""]
        structure = entry.get("approved_structure")
        if isinstance(structure, dict):
            lines.extend(
                [
                    "## 审核通过的结构",
                    "",
                    str(structure.get("primary_structure", "")),
                    "",
                    f"适用主题：{_list_text(structure.get('applicable_topics')) or '未填写'}",
                    f"失效条件：{_list_text(structure.get('failure_conditions')) or '未填写'}",
                    "",
                ]
            )
        lines.extend(["## 审核通过的方法", ""])
        cards = entry.get("approved_value_cards") if isinstance(entry.get("approved_value_cards"), list) else []
        for index, card in enumerate(cards, start=1):
            if not isinstance(card, dict):
                continue
            lines.extend(
                [
                    f"### {index}. {card.get('pattern_name', '未命名方法')}",
                    "",
                    str(card.get("abstract_strategy", "")),
                    "",
                    f"适用主题：{_list_text(card.get('applicable_topics')) or '未填写'}",
                    f"失效条件：{_list_text(card.get('failure_conditions')) or '未填写'}",
                    "",
                ]
            )
        target.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

    learning = legacy / "creator-learning"
    profile = _read_json(learning / "创作档案.json", {})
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
    profile_lines = ["# 创作档案", "", "请优先在工作台的“编辑创作档案”窗口修改。", ""]
    if isinstance(profile, dict):
        for key, label in labels.items():
            profile_lines.extend([f"## {label}", "", str(profile.get(key, "")).strip() or "尚未填写", ""])
    (profile_dir / "创作档案.md").write_text("\n".join(profile_lines), encoding="utf-8")

    revisions = _jsonl(learning / "人工改稿规则.jsonl")
    revision_lines = ["# 人工改稿经验", ""]
    for index, item in enumerate(reversed(revisions), start=1):
        revision_lines.extend(
            [
                f"## {index}. {item.get('topic') or '未命名选题'}",
                "",
                f"- 修改原因：{item.get('reason') or '未填写'}",
                f"- 修改摘要：{item.get('change_summary') or '未填写'}",
                f"- 时间：{item.get('created_at') or '未填写'}",
                "",
            ]
        )
    (revisions_dir / "改稿经验汇总.md").write_text("\n".join(revision_lines), encoding="utf-8")

    reviews = _jsonl(learning / "发布后复盘.jsonl")
    review_lines = ["# 发布后复盘", ""]
    for index, item in enumerate(reversed(reviews), start=1):
        metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
        review_lines.extend(
            [
                f"## {index}. {item.get('title') or item.get('topic') or '未命名内容'}",
                "",
                f"- 平台：{item.get('platform') or '未填写'}",
                f"- 播放：{metrics.get('play_count') if metrics.get('play_count') is not None else '未填写'}",
                f"- 有效之处：{item.get('what_worked') or '未填写'}",
                f"- 下次改进：{item.get('what_to_improve') or '未填写'}",
                f"- 下一条规则：{item.get('next_time_rule') or '未填写'}",
                "",
            ]
        )
    (reviews_dir / "复盘汇总.md").write_text("\n".join(review_lines), encoding="utf-8")

    (library / "00-知识库使用说明.md").write_text(
        """# 知识与方法库

这里保存的是可反复用于后续创作的用户资产：

1. `01-已审核方法`：从分析视频中人工确认可复用的方法。
2. `02-创作档案`：长期内容方向、受众、口吻和事实边界。
3. `03-人工改稿经验`：你修改 AI 初稿的原因与经验。
4. `04-发布后复盘`：发布数据和下一条内容要遵守的规则。

这些 Markdown 文件用于查阅和备份。审核、修改、停用或新增内容时请从工作台界面操作，
让数据库索引与文件保持一致；工作台不会保存原视频台词作为仿写知识。
""",
        encoding="utf-8",
    )
    return library
