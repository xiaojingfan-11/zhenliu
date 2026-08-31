from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from dataclasses import asdict
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

ROOT = Path(__file__).resolve().parent
os.environ["PATH"] = "/usr/local/bin:/opt/homebrew/bin:" + os.environ.get("PATH", "")

from export_layer import add_original_material, export_analysis, export_collection, export_writing, save_text_version, sync_initial_collection, writing_library
from workbench.browser_companion import BrowserCaptureReceiver, BrowserNativeDownload, launch_dedicated_browser, launch_login_status_check
from workbench.desktop_tasks import (
    TaskStore,
    discover_tool_paths,
    run_deep_analysis_task,
    run_original_writing_task,
    run_browser_native_download_task,
    run_local_video_task,
    run_single_video_link_task,
)
from workbench.media import probe_media
from workbench.review import load_review_package, save_review_package
from workbench.writing import sync_final_draft_production


DATA = ROOT / "data"
DOWNLOADS = Path.home() / "Downloads" / "ShortVideoWorkbench"


def _topic_from_text(text: str) -> str:
    """Extract a human-readable video topic from capture text or a transcript."""
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    duration = re.compile(r"^\d{1,2}:\d{2}(?:/\d{1,2}:\d{2})?$")
    ignored = re.compile(
        r"^(?:搜索|发送|评论|点赞|分享|倍速|智能|清屏|连播|展开|听抖音|"
        r"个人观点|章节要点|项目选择|商业模式|视频时长|原声|音乐|"
        r"[\d.万亿wWkK]+|@|#|·|\d{1,2}月\d{1,2}日)", re.IGNORECASE
    )

    def candidate_from(values: list[str]) -> str:
        for value in values:
            candidate = re.split(r"[#\n]", value, maxsplit=1)[0].strip(" -—:：")
            if len(candidate) >= 5 and not ignored.search(candidate) and not duration.fullmatch(candidate):
                return candidate[:72]
        return ""

    # On a Douyin modal the author and title are adjacent. Prefer that local
    # relationship over the first timestamp in the whole page/transcript.
    for index, line in enumerate(lines):
        if line.startswith("@"):
            topic = candidate_from(lines[index + 1:index + 8])
            if topic:
                return topic

    for index, line in enumerate(lines):
        if duration.fullmatch(line):
            topic = candidate_from(lines[index + 1:index + 6])
            if topic:
                return topic
    return ""


def _capture_topic(capture: dict[str, object]) -> str:
    direct_title = str(capture.get("video_title", "")).strip()
    if direct_title and not re.fullmatch(r"(?:抖音|Douyin|短视频)", direct_title, re.IGNORECASE):
        return re.split(r"[#\n]", direct_title, maxsplit=1)[0].strip()[:72]
    topic = _topic_from_text(str(capture.get("visible_text", "")))
    if topic:
        return topic
    source = str(capture.get("source_url", ""))
    match = re.search(r"/(?:video|explore)/([0-9]{8,})", source)
    if match:
        platform = "抖音" if str(capture.get("platform", "")) == "douyin" else "小红书"
        return f"{platform}视频 {match.group(1)}"
    return ""


def _display_task_title(task) -> str:
    """Use transcript/capture topic for generic platform page titles."""
    generic = any(value in task.title for value in ("发现更多精彩视频", "抖音搜索", "小红书搜索", "全部是什么意思"))
    if not generic:
        return task.title
    job = Path(task.job_dir)
    transcript = job / "evidence" / "transcript.txt"
    if transcript.is_file():
        try:
            topic = _topic_from_text(transcript.read_text(encoding="utf-8", errors="replace"))
            if topic:
                return topic
        except OSError:
            pass
    capture_path = Path(task.capture_path) if task.capture_path else job / "browser-capture.json"
    if capture_path.is_file():
        try:
            topic = _capture_topic(json.loads(capture_path.read_text(encoding="utf-8")))
            if topic:
                return topic
        except (OSError, json.JSONDecodeError):
            pass
    return task.title.replace(" - 抖音搜索", "").replace(" - 抖音", "").strip()


def _source_duration_seconds(task, fallback: int = 60) -> int:
    """Return a practical target duration from the collected source media."""

    job = Path(task.job_dir)
    probe_path = job / "evidence" / "media_probe.json"
    try:
        probe = json.loads(probe_path.read_text(encoding="utf-8"))
        duration_ms = probe.get("duration_ms") if isinstance(probe, dict) else None
        if isinstance(duration_ms, (int, float)) and duration_ms > 0:
            return max(15, int(round((duration_ms / 1000) / 5) * 5))
    except (OSError, json.JSONDecodeError):
        pass

    transcript = job / "evidence" / "transcript.txt"
    try:
        spoken_characters = len(re.sub(r"\s+", "", transcript.read_text(encoding="utf-8", errors="replace")))
        if spoken_characters:
            # 约每秒 3.5 个汉字；只在缺少媒体探测时作为可编辑的估算值。
            return max(15, int(round((spoken_characters / 3.5) / 5) * 5))
    except OSError:
        pass
    return fallback


def _brief_text(path: Path, fallback: str = "") -> str:
    if not path.is_file():
        return fallback
    return path.read_text(encoding="utf-8", errors="replace").strip()


def _humanize_plugin_brief(text: str, plugin: str) -> str:
    """Turn internal implementation shorthand into instructions for a person."""
    text = text.replace("`", "")
    text = re.sub(r'data-motion="([^"]+)"', r"对应的场景动效：\1", text)
    replacements = {
        "Sequence": "按场景时间段播放",
        "scene-plan": "分镜表",
        "start_frame": "场景开始位置",
        "end_frame": "场景结束位置",
        "narration_range": "对应口播段落",
        "interpolate": "按时间平滑控制变化",
        "spring": "使用自然的弹性入场",
        "GSAP": "动画时间控制",
        "data-motion": "场景动效标记",
        "hook-reveal": "开场揭示",
        "pill-stagger": "重点标签依次出现",
        "context-wipe": "前后内容擦拭切换",
        "funnel-flow": "漏斗收束",
        "template-lock": "模板锁定",
        "cta-pulse": "结尾轻微强调",
        "stagger": "依次出现",
        "pulse": "轻微呼吸强调",
        "rotateY": "翻转角度",
        "scale": "缩放",
        "opacity": "透明度",
        "transform": "位置和缩放",
        "clip-path": "裁切揭示",
        "clipPath": "裁切揭示",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    text = "\n".join(re.sub(r"[ \t]+", " ", line).rstrip() for line in text.splitlines())
    text = text.replace("这里是后续制作说明，不代表已经调用 HyperFrames。", "这是给后续制作使用的要求。")
    text = text.replace("这里是后续制作说明，不代表已经调用 Remotion。", "这是给后续制作使用的要求。")
    return f"## {plugin}制作要求\n\n{text.strip()}"


def _human_visual_name(value: object) -> str:
    names = {
        "abstract_github_grid_and_token_counter": "抽象 GitHub 网格和 Token 计数器",
        "three_metric_pills": "三个测试指标标签",
        "before_after_context_panels": "上下文整理前后对照面板",
        "document_funnel_diagram": "文档筛选漏斗",
        "freeform_to_template_comparison": "自由输出和固定模板对照",
        "verification_badge_and_comment_prompt": "核验提示和评论引导",
    }
    if isinstance(value, dict):
        description = str(value.get("description", "")).strip()
        visual_type = str(value.get("type", "")).strip()
        text = description or visual_type or "根据口播制作对应画面"
    else:
        text = str(value or "根据口播制作对应画面")
    return names.get(text, text.replace("_", " "))


def _human_scene_text(value: object) -> str:
    if isinstance(value, dict):
        return str(value.get("text", "")).strip()
    if isinstance(value, list):
        return "；".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()


def _scene_time(scene: dict[str, object], edge: str) -> object:
    return scene.get(f"{edge}_seconds", scene.get(f"{edge}_time", ""))


def _human_transition(value: object) -> str:
    return {
        "quick_scale_in": "快速放大进入",
        "slide_left": "从右向左滑入",
        "wipe_horizontal": "横向擦拭切换",
        "crossfade": "柔和叠化",
        "card_flip": "卡片翻转",
        "hold_then_fade": "停留后淡出",
    }.get(str(value), str(value or "自然衔接"))


def _human_complete_brief(item: Path) -> str:
    output = item / "output" if item.is_dir() else item.parent
    draft = _brief_text(output / "draft.md")
    outline = _brief_text(output / "outline.md")
    production = _brief_text(output / "production-brief.md")
    remotion = _brief_text(output / "remotion-brief.md")
    hyperframes = _brief_text(output / "hyperframes-brief.md")
    scene_data = {}
    scene_path = output / "scene-plan.json"
    if scene_path.is_file():
        try:
            scene_data = json.loads(scene_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            scene_data = {}
    lines = ["# 完整视频仿写与制作简报", "", "## 一、逐字稿", "", draft or "（尚未生成）", "", "## 二、分镜提纲", "", outline or "（尚未生成）"]
    scenes = scene_data.get("scenes") if isinstance(scene_data, dict) else None
    if isinstance(scenes, list) and scenes:
        lines.extend(["", "## 三、逐镜头执行说明", ""])
        for number, scene in enumerate(scenes, 1):
            if not isinstance(scene, dict):
                continue
            start = _scene_time(scene, "start")
            end = _scene_time(scene, "end")
            lines.extend([
                f"### 镜头 {number}｜{start}—{end} 秒",
                f"口播：{_human_scene_text(scene.get('narration_range'))}",
                f"画面：{_human_visual_name(scene.get('visual_asset'))}",
                f"屏幕文字：{_human_scene_text(scene.get('on_screen_text'))}",
                f"字幕重点：{_human_scene_text(scene.get('caption_emphasis')).replace('；', '、')}",
                f"转场：{_human_transition(scene.get('transition'))}",
                "",
            ])
    lines.extend(["## 四、视频制作提示词", "", "### 整体制作方向", ""])
    if production:
        shared_production = production.split("## HyperFrames 实现提示", 1)[0].strip()
        clean_production = _humanize_plugin_brief(shared_production, "视频")
        clean_production = re.sub(r"^## 视频制作要求\s*", "", clean_production)
        lines.append(clean_production)
    else:
        lines.append("（尚未生成）")
    if remotion:
        lines.extend(["", _humanize_plugin_brief(remotion, "Remotion")])
    if hyperframes:
        lines.extend(["", _humanize_plugin_brief(hyperframes, "HyperFrames")])
    lines.extend([
        "",
        "## 五、人工核验事项",
        "",
        "发布前请人工确认：事实、名称、版本、链接、画面素材、字幕错字、口播时长，以及 Remotion 和 HyperFrames 的实际渲染效果。",
        "",
        "说明：内部 JSON、场景编号、组件字段和机器校验文件由 AI 与后续制作模块使用，本页面只保留人可以直接阅读和修改的内容。",
    ])
    return "\n".join(lines).strip() + "\n"


def _save_human_library_draft(item: Path, human_root: Path, text: str, *, final_draft: str | None = None) -> Path:
    """Save an immutable human version while preserving its production files."""
    content = text.strip()
    if not content:
        raise ValueError("人工定稿内容不能为空。")
    stem = item.name if item.is_dir() else item.stem
    human_root.mkdir(parents=True, exist_ok=True)
    target = human_root / f"{stem}（已人工定稿）"
    index = 2
    while target.exists():
        target = human_root / f"{stem}（已人工定稿-{index}）"
        index += 1
    if item.is_dir():
        shutil.copytree(item, target)
    else:
        target.mkdir(parents=True, exist_ok=False)
    if final_draft is None:
        (target / "完整制作简报.md").write_text(content + "\n", encoding="utf-8")
        return target

    output = target / "output"
    output.mkdir(parents=True, exist_ok=True)
    draft_path = output / "draft.md"
    if draft_path.is_file():
        (output / "draft-before-human-edit.md").write_text(
            draft_path.read_text(encoding="utf-8", errors="replace"), encoding="utf-8"
        )
    final_text = final_draft.strip()
    draft_path.write_text(final_text + "\n", encoding="utf-8")
    input_dir = target / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    (input_dir / "final-draft.md").write_text(final_text + "\n", encoding="utf-8")
    (target / "完整制作简报.md").write_text(_human_complete_brief(target), encoding="utf-8")
    return target


class ZhenliuApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("蒸馏｜采集 · 分析 · 仿写")
        self.geometry("1120x760")
        self.minsize(900, 620)
        self.store = TaskStore(DATA)
        self.receiver = BrowserCaptureReceiver(self._on_capture, self._on_download, self._on_login_status)
        self.receiver.start()
        self.capture_tasks: dict[str, object] = {}
        self.downloads: dict[str, dict[str, Path]] = {}
        self.pending_downloads: dict[str, list[BrowserNativeDownload]] = {}
        self.download_errors: dict[str, dict[str, str]] = {}
        self.finishing_downloads: set[str] = set()
        self._recover_interrupted_task_states()
        for task in self.store.list():
            if task.task_type == "browser_native_download" and task.browser_capture_id and task.status == "waiting_browser_download":
                self.capture_tasks[task.browser_capture_id] = task
        self.login_states: dict[str, str] = {"douyin": "未检测", "xiaohongshu": "未检测"}
        self._build()
        self.refresh()
        self.protocol("WM_DELETE_WINDOW", self.close)

    def _build(self) -> None:
        top = ttk.Frame(self, padding=14)
        top.pack(fill="x")
        ttk.Label(top, text="蒸馏", font=("PingFang SC", 22, "bold")).pack(side="left")
        ttk.Label(top, text=" 采集 → 分析 → 人工复核 → 仿写版本 → 导出", font=("PingFang SC", 12)).pack(side="left", pady=(7, 0))
        self.status = tk.StringVar(value="浏览器采集接口已启动：127.0.0.1:18765")
        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w").pack(side="bottom", fill="x")
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.capture_tab = ttk.Frame(self.tabs, padding=16)
        self.analysis_tab = ttk.Frame(self.tabs, padding=16)
        self.writing_tab = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(self.capture_tab, text="1 采集")
        self.tabs.add(self.analysis_tab, text="2 分析与复核")
        self.tabs.add(self.writing_tab, text="3 仿写与版本")
        self._build_capture()
        self._build_analysis()
        self._build_writing()
        self.after(700, self._recover_waiting_downloads)

    def _build_capture(self) -> None:
        ttk.Label(self.capture_tab, text="使用显式浏览器采集方式", font=("PingFang SC", 15, "bold")).pack(anchor="w")
        ttk.Label(self.capture_tab, text="首次使用请在打开的专用浏览器里登录；登录状态保存在蒸馏/data/browser-profile，不会读取或保存 Cookie。", wraplength=850).pack(anchor="w", pady=(8, 18))
        row = ttk.Frame(self.capture_tab); row.pack(anchor="w")
        ttk.Button(row, text="打开抖音（专用浏览器）", command=lambda: self.open_browser("douyin")).pack(side="left", padx=(0, 10))
        ttk.Button(row, text="打开小红书（专用浏览器）", command=lambda: self.open_browser("xiaohongshu")).pack(side="left")
        status_row = ttk.Frame(self.capture_tab); status_row.pack(anchor="w", pady=(12, 0))
        ttk.Label(status_row, text="当前登录状态：", font=("PingFang SC", 11, "bold")).pack(side="left")
        self.douyin_login = tk.StringVar(value="抖音：未检测")
        self.xhs_login = tk.StringVar(value="小红书：未检测")
        ttk.Button(status_row, textvariable=self.douyin_login, command=lambda: self.confirm_login_status("douyin"), padding=(10, 3)).pack(side="left", padx=5)
        ttk.Button(status_row, textvariable=self.xhs_login, command=lambda: self.confirm_login_status("xiaohongshu"), padding=(10, 3)).pack(side="left", padx=5)
        ttk.Label(self.capture_tab, text="打开对应专用浏览器后，点击上方状态按钮确认当前登录状态。", foreground="#555").pack(anchor="w", pady=(6, 0))
        ttk.Label(self.capture_tab, text="打开页面后，在浏览器助手中点击“采集当前视频”；需要下载时会自动接收视频和音频。", foreground="#555").pack(anchor="w", pady=(12, 28))
        ttk.Separator(self.capture_tab).pack(fill="x", pady=8)
        ttk.Label(self.capture_tab, text="本地或链接采集", font=("PingFang SC", 13, "bold")).pack(anchor="w", pady=(10, 8))
        local = ttk.Frame(self.capture_tab); local.pack(fill="x")
        ttk.Button(local, text="选择本地视频", command=self.import_local).pack(side="left")
        ttk.Button(local, text="粘贴单条视频链接", command=self.import_link).pack(side="left", padx=10)
        ttk.Label(self.capture_tab, text="采集完成后任务会出现在“分析与复核”，分析和仿写可以分开操作。", foreground="#555").pack(anchor="w", pady=18)

    def _build_analysis(self) -> None:
        actions = ttk.Frame(self.analysis_tab); actions.pack(fill="x", pady=(0, 10))
        ttk.Button(actions, text="刷新", command=self.refresh).pack(side="left")
        ttk.Button(actions, text="开始分析", command=self.analyze_selected).pack(side="left", padx=6)
        ttk.Button(actions, text="查看分析结果", command=self.open_review).pack(side="left", padx=6)
        ttk.Button(actions, text="打开原素材下载库", command=self.open_original_materials).pack(side="left", padx=6)
        ttk.Button(actions, text="打开已分析库", command=self.open_analysis_library).pack(side="left", padx=6)
        columns = ("title", "platform", "status", "analysis", "writing", "created")
        self.task_tree = ttk.Treeview(
            self.analysis_tab,
            columns=columns,
            show="headings",
            selectmode="extended",
            takefocus=True,
        )
        headings = {"title":"标题", "platform":"平台", "status":"采集状态", "analysis":"分析", "writing":"仿写", "created":"创建时间"}
        widths = {"title":300, "platform":90, "status":130, "analysis":130, "writing":130, "created":180}
        for col in columns:
            self.task_tree.heading(col, text=headings[col]); self.task_tree.column(col, width=widths[col], anchor="w")
        self.task_tree.pack(fill="both", expand=True)
        self.task_tree.bind("<Double-1>", lambda _e: self.open_selected_job())
        self.task_tree.bind("<<TreeviewSelect>>", lambda _e: self.sync_writing_context())
        self.task_tree.bind("<FocusIn>", self._select_first_task_for_keyboard)
        self.task_tree.bind("<Button-2>", self.show_task_context_menu)
        self.task_tree.bind("<Control-Button-1>", self.show_task_context_menu)
        ttk.Label(self.analysis_tab, text="流程：采集完成后选中任务→开始分析→查看并修改分析→加入原始资料库；仿写请到第 3 页进行。", foreground="#555").pack(anchor="w", pady=(10, 0))

    def _build_writing(self) -> None:
        ttk.Label(self.writing_tab, text="仿写与成稿", font=("PingFang SC", 15, "bold")).pack(anchor="w")
        ttk.Label(self.writing_tab, text="先选择创作方式，再在下一页填写选题和内容要求。所有成稿都会生成给人看的完整简报、逐字稿、分镜提纲，以及 Remotion 和 HyperFrames 制作提示。", wraplength=900).pack(anchor="w", pady=(8, 16))
        modes = ttk.Frame(self.writing_tab); modes.pack(fill="x", pady=(6, 12))
        ttk.Button(modes, text="参照单条仿写", command=self.open_single_rewrite_page).pack(side="left", padx=(0, 10))
        ttk.Button(modes, text="全素材参考仿写", command=self.open_overall_rewrite_page).pack(side="left")
        ttk.Label(self.writing_tab, text="参照单条：围绕一条已分析素材复刻转写；总体分析：综合多条分析、成稿和知识库方法后重新定题。", foreground="#666", wraplength=900).pack(anchor="w", pady=(0, 14))
        rules = ttk.LabelFrame(self.writing_tab, text="参照单条仿写｜填写规则", padding=12)
        rules.pack(fill="x", pady=(0, 14))
        ttk.Label(
            rules,
            text=(
                "主题和内容都不填写：自动沿用上一条视频的主题、文案主线和逐字稿进行复刻。\n"
                "只填写主题：沿用上一条内容结构，按你的新主题仿写。\n"
                "只填写内容要求：沿用上一条主题，按你的要求仿写。\n"
                "两项都填写：完全按照你填写的主题和内容要求生成。\n"
                "单条仿写会读取上一条素材的转写文案，不再只看分析摘要。\n"
                "点击后会立即回到第三页并显示仿写进度，失败也会显示具体原因。"
            ),
            justify="left",
            anchor="w",
            foreground="#444",
            wraplength=900,
        ).pack(fill="x")
        buttons = ttk.Frame(self.writing_tab); buttons.pack(fill="x", pady=8)
        ttk.Button(buttons, text="查看仿写稿", command=self.view_writing_drafts).pack(side="left")
        ttk.Button(buttons, text="打开成稿库 AI", command=lambda: self._open(writing_library(DATA / "libraries") / "AI")).pack(side="left", padx=8)
        ttk.Button(buttons, text="打开成稿库人工", command=lambda: self._open(writing_library(DATA / "libraries") / "人工")).pack(side="left")
        self.writing_hint = tk.StringVar(value="等待选择创作方式。")
        ttk.Label(self.writing_tab, textvariable=self.writing_hint, foreground="#555", wraplength=900).pack(anchor="w", pady=(8, 0))
        self.writing_progress = tk.StringVar(value="当前没有运行中的仿写任务。")
        ttk.Label(self.writing_tab, textvariable=self.writing_progress, foreground="#1f5f99", wraplength=900).pack(anchor="w", pady=(8, 0))
        self.writing_reference_names: list[str] = []

    def tasks(self):
        return self.store.list()

    def _recover_interrupted_task_states(self) -> None:
        """Turn stale in-process states into explicit retryable failures."""
        for task in self.store.list():
            changes: dict[str, object] = {}
            if task.status in {"running", "processing"}:
                changes.update(status="failed", error="上次运行在媒体处理完成前中断，请重新采集。")
            if task.analysis_status in {"preparing", "prepared", "running"}:
                changes.update(analysis_status="failed", analysis_error="上次本地 Codex 分析被中断，请重新开始分析。")
            if task.writing_status in {"preparing", "running"}:
                changes.update(writing_status="failed", writing_error="上次本地 Codex 仿写被中断，请重新开始仿写。")
            if changes:
                self.store.update(task.task_id, **changes)

    def selected(self):
        ids = self.task_tree.selection()
        lookup = {task.task_id: task for task in self.tasks()}
        return [lookup[item] for item in ids if item in lookup]

    def _select_first_task_for_keyboard(self, _event=None) -> None:
        """Make the task table usable without a mouse or accessibility bridge."""
        if self.task_tree.selection():
            return
        rows = self.task_tree.get_children("")
        if rows:
            self.task_tree.focus(rows[0])
            self.task_tree.selection_set(rows[0])
            self.task_tree.see(rows[0])

    def show_task_context_menu(self, event) -> str:
        row = self.task_tree.identify_row(event.y)
        if not row:
            return "break"
        self.task_tree.selection_set(row)
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="删除任务及全部资料", command=self.delete_selected_task)
        menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _remove_task_artifacts(self, task) -> None:
        """Delete only directories/files that carry this task's explicit identity."""
        task_id = task.task_id
        data_root = DATA.resolve()
        job = Path(task.job_dir).resolve()
        if job.is_dir() and (job == data_root / "runtime" / "jobs" or data_root / "runtime" / "jobs" in job.parents):
            shutil.rmtree(job)

        def remove_tree(path: Path) -> None:
            path = path.resolve()
            if path.is_dir() and (path == data_root or data_root in path.parents):
                shutil.rmtree(path)

        for root in (
            data_root / "libraries" / "analysis",
            data_root / "libraries" / "original-materials",
            data_root / "libraries" / "writing-drafts",
            data_root / "exports" / "analysis",
            data_root / "exports" / "collection",
            data_root / "exports" / "writing",
        ):
            if not root.is_dir():
                continue
            for candidate in list(root.iterdir()):
                manifest = candidate / "export-manifest.json"
                collection_manifest = candidate / "collection-manifest.json"
                manifest_task = False
                for manifest_path in (manifest, collection_manifest):
                    if manifest_path.is_file():
                        try:
                            manifest_task = json.loads(manifest_path.read_text(encoding="utf-8")).get("task_id") == task_id
                        except (OSError, json.JSONDecodeError):
                            pass
                if candidate.name.startswith(task_id) or manifest_task:
                    remove_tree(candidate)
            for candidate in list(root.glob(f"{task_id}*")):
                if candidate.exists():
                    remove_tree(candidate)

        capture_id = str(task.browser_capture_id or "")
        if capture_id and DOWNLOADS.is_dir():
            for candidate in DOWNLOADS.glob(f"{capture_id}-*"):
                if candidate.is_file() and candidate.resolve().parent == DOWNLOADS.resolve():
                    candidate.unlink()

    def delete_selected_task(self) -> None:
        tasks = self.selected()
        if len(tasks) != 1:
            return messagebox.showinfo("请选择一条任务", "右键删除时请只选择一条任务。")
        task = tasks[0]
        if task.status in {"running", "processing"} or task.analysis_status in {"preparing", "running"} or task.writing_status in {"preparing", "running"}:
            return messagebox.showwarning("任务正在运行", "当前任务正在处理，完成或失败后再删除。")
        title = _display_task_title(task)
        if not messagebox.askyesno(
            "确认删除",
            f"确定删除这条任务及其全部关联资料吗？\n\n{title}\n\n将删除任务目录、下载文件、分析结果、AI 仿写稿和人工稿。此操作不可恢复。",
        ):
            return
        try:
            removed = self.store.delete(task.task_id)
            self._remove_task_artifacts(removed)
            self.capture_tasks.pop(removed.browser_capture_id or "", None)
            self.downloads.pop(removed.browser_capture_id or "", None)
            self.refresh()
            self.status.set(f"已删除任务及关联资料：{title}")
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc))

    def refresh(self) -> None:
        if not hasattr(self, "task_tree"): return
        self.task_tree.delete(*self.task_tree.get_children())
        status_labels = {"completed": "采集完成", "queued": "等待处理", "running": "采集中", "processing": "处理中", "waiting_browser_download": "等待下载", "download_failed": "下载失败", "failed": "采集失败"}
        analysis_labels = {
            "not_requested": "未开始",
            "preparing": "准备分析",
            "prepared": "已准备",
            "ready_for_codex": "等待本地 Codex",
            "running": "Codex 分析中",
            "completed": "分析完成",
            "failed": "分析失败",
        }
        writing_labels = {
            "not_requested": "未开始",
            "preparing": "准备仿写",
            "running": "Codex 仿写中",
            "waiting_manual_import": "等待仿写稿",
            "completed": "仿写完成",
            "failed": "仿写失败",
        }
        for task in self.tasks():
            self.task_tree.insert("", "end", iid=task.task_id, values=(_display_task_title(task), task.platform or "本地", status_labels.get(task.status, task.status), analysis_labels.get(task.analysis_status, task.analysis_status), writing_labels.get(task.writing_status, task.writing_status), task.created_at))

    def open_browser(self, platform: str) -> None:
        try:
            launch = launch_dedicated_browser(storage_root=DATA, extension_dir=ROOT / "browser-companion", platform=platform)
            self.status.set(f"已打开{platform}专用浏览器：{launch.profile_dir}")
        except Exception as exc: messagebox.showerror("打开浏览器失败", str(exc))

    def confirm_login_status(self, platform: str) -> None:
        platform_name = "抖音" if platform == "douyin" else "小红书"
        target = self.douyin_login if platform == "douyin" else self.xhs_login
        target.set(f"{platform_name}：检测中…")
        self.status.set(f"正在通过专用浏览器扩展检测{platform_name}登录状态……")

        def run_check() -> None:
            try:
                launch_login_status_check(storage_root=DATA, extension_dir=ROOT / "browser-companion", platform=platform)
            except Exception as exc:
                self.after(0, lambda: target.set(f"{platform_name}：检测失败"))
                self.after(0, lambda: self.status.set(f"{platform_name}登录检测失败：{exc}"))

        def timeout() -> None:
            if target.get() == f"{platform_name}：检测中…":
                target.set(f"{platform_name}：待确认")
                self.status.set(f"{platform_name}未返回检测结果，请确认专用浏览器已打开且扩展为最新版本。")

        threading.Thread(target=run_check, daemon=True).start()
        self.after(12_000, timeout)

    def import_local(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("视频", "*.mp4 *.mov *.mkv *.avi *.webm *.m4v")])
        if not path: return
        title = simpledialog.askstring("任务标题", "给这条素材起个名字：", initialvalue=Path(path).stem) or Path(path).stem
        task = self.store.create(title=title, source_path=path, backend="cpu")
        threading.Thread(target=self._run_media, args=(task, run_local_video_task), daemon=True).start()

    def import_link(self) -> None:
        url = simpledialog.askstring("视频链接", "粘贴公开的单条抖音/小红书视频链接：")
        if not url: return
        title = simpledialog.askstring("任务标题", "给这条素材起个名字：") or "链接素材"
        task = self.store.create_video_link(title=title, source_url=url, backend="cpu")
        threading.Thread(target=self._run_media, args=(task, run_single_video_link_task), daemon=True).start()

    def _run_media(self, task, runner) -> None:
        updated = runner(self.store, task)
        if updated.status == "completed":
            sync_initial_collection(updated, DATA / "libraries" / "original-materials")
        self.after(0, self.refresh)
        self.after(0, lambda: self.status.set(f"采集/媒体处理完成：{updated.title}（{updated.status}）"))

    def _on_capture(self, capture, capture_id: str) -> None:
        self.after(0, lambda: self._handle_capture(capture, capture_id))

    def _on_login_status(self, status) -> None:
        def update() -> None:
            label = {"logged_in": "已登录", "logged_out": "未登录", "unknown": "待确认"}.get(status.status, "未检测")
            self.login_states[status.platform] = label
            if status.platform == "douyin": self.douyin_login.set(f"抖音：{label}")
            else: self.xhs_login.set(f"小红书：{label}")
            self.status.set(f"登录状态已更新：{status.platform}｜{label}｜{status.checked_at}")
        self.after(0, update)

    def _handle_capture(self, capture, capture_id: str) -> None:
        data = capture.as_dict()
        if capture.capture_kind != "video":
            task = self.store.create_creator_top15_plan(
                title=capture.page_title,
                creator_url=capture.source_url,
                backend="cpu",
                capture=data,
                videos=capture.creator_videos,
            )
            count = len(capture.creator_videos)
            self.status.set(f"已保存博主最近 60 天 Top {count} 计划：{task.title}")
            self.refresh()
            return
        title = _capture_topic(data) or capture.page_title or f"{capture.platform}-素材"
        if capture.browser_download_available:
            task = self.store.create_browser_native_download(title=title, source_url=capture.source_url, backend="cpu", browser_capture_id=capture_id, browser_audio_download_expected=capture.browser_audio_download_available, capture=data)
            self.capture_tasks[capture_id] = task
            self.status.set("已收到浏览器采集，等待视频/音频下载完成……")
            for pending in self.pending_downloads.pop(capture_id, []):
                self._on_download(pending)
        elif capture.direct_video_url:
            task = self.store.create_video_link(title=title, source_url=capture.source_url, backend="cpu", capture=data)
            self.store.update(
                task.task_id,
                status="download_failed",
                error="浏览器未识别到当前视频媒体。请确认视频正在播放，再点击扩展采集；不会改走无登录下载链路。",
            )
            self.status.set("下载失败：没有识别到当前播放视频的媒体，请播放后重新采集。")
        else:
            task = self.store.create_video_capture_review(title=title, page_url=capture.page_url, backend="cpu", capture=data)
            self.status.set("已保存页面采集证据，但当前不是单条视频详情页。")
        self.refresh()

    def _on_download(self, download: BrowserNativeDownload) -> None:
        task = self.capture_tasks.get(download.capture_id)
        if task is None:
            self.pending_downloads.setdefault(download.capture_id, []).append(download)
            return
        if download.state != "complete":
            error = download.error or "未返回具体错误"
            self.download_errors.setdefault(download.capture_id, {})[download.media_kind] = error
            downloads = self.downloads.get(download.capture_id, {})
            video = downloads.get("video")
            # A separate audio request may be rejected even though the video
            # file itself already contains a valid audio track. Wait for the
            # video, probe it, and only fail when the completed video is truly
            # silent. A failed video request is never recoverable here.
            if download.media_kind == "video" or (video is not None and not self._video_has_audio(video)):
                updated = self._mark_browser_download_failed(task, f"浏览器{download.media_kind}下载失败：{error}")
                self.after(0, self.refresh)
                self.after(0, lambda: self.status.set(f"下载失败，已清理素材：{updated.title}｜{updated.error}"))
            elif video is not None:
                self._start_browser_finish(task, downloads)
            else:
                self.after(0, lambda: self.status.set("独立音轨下载失败，继续等待视频并检查其内置声音……"))
            return
        downloads = self.downloads.setdefault(download.capture_id, {})
        downloads[download.media_kind] = self._resolve_download(download.filename)
        if download.media_kind == "video" and self._video_has_audio(downloads["video"]):
            self._start_browser_finish(task, downloads)
        elif download.media_kind == "video" and self.download_errors.get(download.capture_id, {}).get("audio"):
            updated = self._mark_browser_download_failed(
                task,
                f"浏览器audio下载失败：{self.download_errors[download.capture_id]['audio']}；且视频不含内置音轨。",
            )
            self.after(0, self.refresh)
            self.after(0, lambda: self.status.set(f"下载失败，已清理素材：{updated.title}｜{updated.error}"))
        elif "video" in downloads and (not task.browser_audio_download_expected or "audio" in downloads):
            self._start_browser_finish(task, downloads)

    def _video_has_audio(self, path: Path) -> bool:
        try:
            tools = discover_tool_paths(DATA, backend="cpu")
            return bool(probe_media(path, ffprobe=tools.ffprobe).get("has_audio"))
        except Exception:
            return False

    def _find_staged_download(self, capture_id: str, kind: str) -> Path | None:
        suffixes = ("mp4", "m4v", "webm") if kind == "video" else ("m4a", "mp4", "aac")
        for suffix in suffixes:
            path = DOWNLOADS / f"{capture_id}-{kind}.{suffix}"
            if path.is_file():
                return path
        return None

    def _mark_browser_download_failed(self, task, error: str):
        """Keep the failed row for audit, but remove incomplete media immediately."""
        job = Path(task.job_dir)
        for name in ("_incoming", "original", "derived", "evidence", "analysis", "writing", "report.md", "manifest.json", ".workbench-test-job.json"):
            target = job / name
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.is_file():
                try: target.unlink()
                except OSError: pass
        capture_id = str(task.browser_capture_id or "")
        if capture_id and DOWNLOADS.is_dir():
            for candidate in DOWNLOADS.glob(f"{capture_id}-*"):
                if candidate.is_file():
                    try: candidate.unlink()
                    except OSError: pass
        self.downloads.pop(capture_id, None)
        self.download_errors.pop(capture_id, None)
        self.capture_tasks.pop(capture_id, None)
        self.pending_downloads.pop(capture_id, None)
        return self.store.update(task.task_id, status="download_failed", source_path="", error=error)

    def _start_browser_finish(self, task, downloads) -> None:
        if task.task_id in self.finishing_downloads:
            return
        self.finishing_downloads.add(task.task_id)
        threading.Thread(target=self._finish_browser, args=(task, dict(downloads)), daemon=True).start()

    def _resolve_download(self, filename: str) -> Path:
        path = Path(filename).expanduser()
        if path.is_file(): return path
        return DOWNLOADS / path.name

    def _recover_waiting_downloads(self) -> None:
        """Recover files that finished while the app was restarting or queuing a task."""
        for capture_id, task in list(self.capture_tasks.items()):
            video_candidates = [DOWNLOADS / f"{capture_id}-video.{suffix}" for suffix in ("mp4", "m4v", "webm")]
            audio_candidates = [DOWNLOADS / f"{capture_id}-audio.{suffix}" for suffix in ("m4a", "mp4", "aac")]
            video = next((path for path in video_candidates if path.is_file()), None)
            audio = next((path for path in audio_candidates if path.is_file()), None)
            if video is None or (task.browser_audio_download_expected and audio is None and not self._video_has_audio(video)):
                continue
            self.downloads[capture_id] = {"video": video, **({"audio": audio} if audio else {})}
            self._start_browser_finish(task, self.downloads[capture_id])

    def _finish_browser(self, task, downloads) -> None:
        try:
            # 内置音轨优先，避免把平台返回的 HTML/403 音频页当成音频素材。
            audio = downloads.get("audio")
            if audio and self._video_has_audio(downloads["video"]):
                audio = None
            updated = run_browser_native_download_task(self.store, task, downloads["video"], audio)
            if updated.status != "completed":
                updated = self._mark_browser_download_failed(task, updated.error or "浏览器素材处理失败，素材不完整。")
                self.after(0, self.refresh); self.after(0, lambda: self.status.set(f"下载失败，已清理素材：{updated.title}｜{updated.error}"))
                return
            sync_initial_collection(updated, DATA / "libraries" / "original-materials")
            self.after(0, self.refresh); self.after(0, lambda: self.status.set(f"浏览器素材处理完成：{updated.title}（{updated.status}）"))
        except Exception as exc:
            updated = self._mark_browser_download_failed(task, f"浏览器素材处理失败：{type(exc).__name__}: {exc}")
            self.after(0, self.refresh); self.after(0, lambda: self.status.set(f"浏览器素材处理失败：{updated.title}｜{updated.error}"))
        finally:
            self.finishing_downloads.discard(task.task_id)
            capture_id = str(task.browser_capture_id or "")
            self.capture_tasks.pop(capture_id, None)
            self.pending_downloads.pop(capture_id, None)
            self.downloads.pop(capture_id, None)
            self.download_errors.pop(capture_id, None)

    def analyze_selected(self) -> None:
        tasks = self.selected()
        if not tasks: return messagebox.showinfo("先选择任务", "请在任务表中选择一个已完成采集的任务。")
        tasks = [task for task in tasks if task.status == "completed"]
        if not tasks: return messagebox.showinfo("采集未完成", "请先选择采集状态为“采集完成”的任务。")
        for task in tasks:
            threading.Thread(target=self._analyze, args=(task,), daemon=True).start()

    def _analyze(self, task) -> None:
        try:
            self.store.update(task.task_id, analysis_status="preparing", analysis_engine="local_codex_cli", analysis_error=None)
            updated = run_deep_analysis_task(self.store, task, engine="local_codex_cli")
        except Exception as exc:
            updated = self.store.update(task.task_id, analysis_status="failed", analysis_engine="local_codex_cli", analysis_error=f"{type(exc).__name__}: {exc}")
        self.after(0, self.refresh)
        if updated.analysis_status == "completed":
            try:
                export_analysis(updated, DATA / "libraries")
            except Exception:
                pass
            message = f"本地 Codex 分析完成：{updated.title}；现在可以查看并人工复核。"
        elif updated.analysis_status == "ready_for_codex":
            message = f"{updated.title}：已准备分析包，但没有检测到本机 Codex。"
        else:
            message = f"本地 Codex 分析结束：{updated.title}｜{updated.analysis_error or updated.analysis_status}"
        self.after(0, lambda: self.status.set(message))

    def import_analysis(self) -> None:
        tasks = self.selected()
        if len(tasks) != 1: return messagebox.showinfo("请选择一个任务", "请只选择一个已经生成 AI 分析包的任务。")
        task = tasks[0]
        source = filedialog.askdirectory(title="选择包含 analysis.json、structure_card.json、value_cards.jsonl、report.md 的 output 目录")
        if not source: return
        source_dir = Path(source)
        required = ("analysis.json", "structure_card.json", "value_cards.jsonl", "report.md")
        missing = [name for name in required if not (source_dir / name).is_file()]
        if missing: return messagebox.showerror("分析结果不完整", "缺少：" + "、".join(missing))
        target = Path(task.analysis_path or Path(task.job_dir) / "analysis") / "output"
        target.mkdir(parents=True, exist_ok=True)
        for name in required: shutil.copy2(source_dir / name, target / name)
        updated = self.store.update(task.task_id, analysis_status="completed", analysis_report_path=str(target / "report.md"), analysis_error=None)
        try:
            export_analysis(updated, DATA / "libraries")
        except Exception:
            pass
        self.refresh(); self.status.set(f"AI 分析结果已导入：{updated.title}")

    def open_original_materials(self) -> None:
        self._open(DATA / "libraries" / "original-materials")

    def open_analysis_library(self) -> None:
        self._open(DATA / "libraries" / "analysis")

    def export_selected_collection(self) -> None: self._export(export_collection, "采集包")
    def export_selected_analysis(self) -> None: self._export(export_analysis, "分析包")
    def _export(self, fn, label: str) -> None:
        tasks = self.selected()
        if not tasks: return messagebox.showinfo("先选择任务", "请先选择任务。")
        try:
            paths = [fn(task, DATA / "exports") for task in tasks]
            self.status.set(f"{label}已导出：" + "、".join(str(p) for p in paths))
        except Exception as exc: messagebox.showerror("导出失败", str(exc))

    def open_selected_job(self) -> None:
        tasks = self.selected()
        if not tasks: return
        self._open(Path(tasks[0].job_dir))

    def open_review(self) -> None:
        tasks = self.selected()
        if len(tasks) != 1: return messagebox.showinfo("请选择一个任务", "人工审核时请只选择一个已完成分析的任务。")
        task = tasks[0]
        if task.analysis_status != "completed": return messagebox.showinfo("分析未完成", "请先完成深度分析。")
        try:
            package = load_review_package(task)
        except Exception as exc:
            return messagebox.showerror("读取分析失败", str(exc))
        window = tk.Toplevel(self); window.title(f"人工审核｜{task.title}"); window.geometry("940x700")
        ttk.Label(window, text="可直接修改下面的审核稿；原始证据和原始分析不会被覆盖。", padding=10).pack(anchor="w")
        editor = tk.Text(window, wrap="word", undo=True); editor.pack(fill="both", expand=True, padx=10)
        editor.insert("1.0", package.review_summary)
        bottom = ttk.Frame(window, padding=10); bottom.pack(fill="x")
        approve = tk.BooleanVar(value=package.structure_status == "approved")
        ttk.Checkbutton(bottom, text="审核通过此结构和方法（将现有方法卡标记为可仿写）", variable=approve).pack(side="left")
        def save(close_window: bool = True):
            package.review_summary = editor.get("1.0", "end").strip() + "\n"
            if approve.get():
                package.structure_card["review_status"] = "approved"
                package.value_cards = [{**card, "review_status": "approved", "maturity_level": "human_approved"} for card in package.value_cards]
            try:
                save_review_package(package)
                self.store.update(task.task_id, review_status="completed", review_path=str(package.review_dir), review_error=None)
                self.refresh(); self.status.set("人工审核已保存；原分析输出仍保留。")
                if close_window:
                    window.destroy()
                return True
            except Exception as exc: messagebox.showerror("保存审核失败", str(exc), parent=window)
            return False
        def add_material():
            if not save(close_window=False):
                return
            try:
                path = add_original_material(task, DATA / "libraries" / "original-materials")
                self.status.set(f"已加入原始资料库：{path}")
                messagebox.showinfo("加入成功", f"已加入原始资料库：\n{path}", parent=window)
            except FileExistsError:
                messagebox.showinfo("已经加入", "这条素材已经在原始资料库中。", parent=window)
            except Exception as exc:
                messagebox.showerror("加入资料库失败", str(exc), parent=window)
        ttk.Button(bottom, text="加入原始资料", command=add_material).pack(side="right", padx=(8, 0))
        ttk.Button(bottom, text="保存审核稿", command=save).pack(side="right")

    def add_original_library(self) -> None:
        tasks = self.selected()
        if len(tasks) != 1: return messagebox.showinfo("请选择一个任务", "请只选择一个已完成分析的任务加入原始资料库。")
        task = tasks[0]
        if task.analysis_status != "completed": return messagebox.showinfo("分析未完成", "请先开始分析并导入 AI 分析结果。")
        try:
            path = add_original_material(task, DATA / "libraries" / "original-materials")
            self.status.set(f"已加入原始资料库：{path}")
        except FileExistsError: messagebox.showinfo("已经加入", "这条素材已经在原始资料库中。")
        except Exception as exc: messagebox.showerror("加入资料库失败", str(exc))

    def sync_writing_context(self) -> None:
        """Show three topic ideas derived from analysis structure and methods."""
        if not hasattr(self, "topic"):
            return
        tasks = [task for task in self.selected() if task.analysis_status == "completed"]
        if not tasks:
            self.topic_hint.set("选题建议：请先在第二页选择一条分析完成的任务。建议只作参考，不会自动填入主题/选题。")
            return
        primary = tasks[0]
        suggestions: list[str] = []
        try:
            review = load_review_package(primary)
            structure = str(review.structure_card.get("primary_structure", "")).strip()
            cards = review.approved_cards or review.value_cards
            if structure:
                suggestions.append(f"用“{structure[:48]}”拆解一个目标用户马上会遇到的具体问题")
            for card in cards[:2]:
                pattern = str(card.get("pattern_name", "")).strip()
                topics = card.get("applicable_topics", [])
                topic = str(topics[0]).strip() if isinstance(topics, list) and topics else "一个具体应用场景"
                strategy = str(card.get("abstract_strategy", "")).strip()
                if pattern:
                    suggestions.append(f"把“{pattern}”迁移到{topic}，给出步骤、示例和结果判断标准")
                elif strategy:
                    suggestions.append(f"围绕“{strategy[:42]}”设计一条可执行的避坑或入门内容")
        except Exception:
            pass
        while len(suggestions) < 3:
            suggestions.append("把分析中验证过的结构迁移到一个新的、具体的目标用户问题")
        self.topic_hint.set("选题建议：\n" + "\n".join(f"{index}. {value}" for index, value in enumerate(suggestions[:3], 1)) + "\n（仅供参考，不会自动填入主题/选题）")

    def _analysis_tasks_for_writing(self) -> list:
        return [task for task in self.selected() if task.analysis_status == "completed"]

    def _topic_suggestions_for_tasks(self, tasks: list) -> list[str]:
        """Derive human-facing ideas from all selected analysis packages, not titles alone."""
        suggestions: list[str] = []
        structures: list[str] = []
        patterns: list[str] = []
        for task in tasks:
            try:
                review = load_review_package(task)
                structure = str(review.structure_card.get("primary_structure", "")).strip()
                if structure and structure not in structures:
                    structures.append(structure)
                for card in (review.approved_cards or review.value_cards)[:3]:
                    name = str(card.get("pattern_name", "")).strip()
                    if name and name not in patterns:
                        patterns.append(name)
            except Exception:
                continue
        if structures:
            suggestions.append(f"把“{structures[0][:42]}”迁移到一个更具体、可马上执行的用户问题")
        if patterns:
            suggestions.append(f"围绕“{patterns[0][:42]}”做一条从问题、步骤到结果判断的实操内容")
        if len(structures) > 1:
            suggestions.append(f"融合“{structures[0][:24]}”与“{structures[1][:24]}”，做一条对比拆解型内容")
        while len(suggestions) < 3:
            suggestions.append("把多条素材共同验证过的结构迁移到一个新的具体场景，给出可照着做的步骤")
        return suggestions[:3]

    def _reference_picker(self, parent: tk.Toplevel, *, default_names: list[str] | None = None):
        listing = tk.Listbox(parent, selectmode="extended", height=9)
        original_root = DATA / "libraries" / "original-materials"
        original_root.mkdir(parents=True, exist_ok=True)
        entries: list[tuple[str, Path]] = []
        for item in sorted(original_root.iterdir()):
            if item.is_dir():
                entries.append((item.name, item))
                listing.insert("end", item.name)
        for name in default_names or []:
            if name.startswith("[外部] "):
                entries.append((name, Path(name[4:])))
                listing.insert("end", name)
        return listing, entries

    def open_single_rewrite_page(self) -> None:
        tasks = [task for task in self.tasks() if task.analysis_status == "completed"]
        if not tasks:
            return messagebox.showinfo("没有可参照素材", "当前没有分析完成的素材，请先到第二页完成分析。")
        window = tk.Toplevel(self); window.title("参照单条仿写"); window.geometry("900x730")
        ttk.Label(window, text="参照单条仿写", font=("PingFang SC", 15, "bold"), padding=12).pack(anchor="w")
        form = ttk.Frame(window, padding=12); form.pack(fill="x")
        ttk.Label(form, text="主题/选题（可不填）").grid(row=0, column=0, sticky="nw", pady=5)
        topic = ttk.Entry(form); topic.grid(row=0, column=1, sticky="ew", padx=10)
        ttk.Label(form, text="文案内容与写作要求（可选）").grid(row=1, column=0, sticky="nw", pady=5)
        notes = tk.Text(form, height=8, wrap="word"); notes.grid(row=1, column=1, sticky="ew", padx=10, pady=5)
        ttk.Label(form, text="目标时长（秒）").grid(row=2, column=0, sticky="nw", pady=5)
        duration = ttk.Entry(form, width=12)
        duration.grid(row=2, column=1, sticky="w", padx=10, pady=5)
        ttk.Label(form, text="默认按所选参考视频的真实时长；可自行改短或改长。", foreground="#666").grid(row=2, column=1, sticky="w", padx=(110, 10), pady=5)
        form.columnconfigure(1, weight=1)
        rules = ttk.LabelFrame(window, text="填写规则", padding=10)
        rules.pack(fill="x", padx=12, pady=(4, 8))
        ttk.Label(rules, text=(
            "主题和内容都不填写：沿用上一条视频的主题、文案主线和逐字稿进行复刻。\n"
            "只填写主题：沿用上一条内容结构，按你的新主题仿写。\n"
            "只填写内容要求：沿用上一条主题，按你的要求仿写。\n"
            "两项都填写：完全按照你填写的主题和内容要求生成。\n"
            "单条仿写会读取上一条素材的完整转写；默认按原视频时长保留主要信息，不再压成 60 秒摘要。\n"
            "目标时长可调整；点击后返回第三页并显示进度。"
        ), justify="left", anchor="w", foreground="#444", wraplength=840).pack(fill="x")
        ttk.Label(window, text="选择一条分析完成的素材作为参照：", foreground="#555", padding=(12, 4, 12, 4)).pack(anchor="w")
        source_list = tk.Listbox(window, height=min(8, max(3, len(tasks))), exportselection=False)
        source_list.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        for item in tasks:
            source_list.insert("end", _display_task_title(item))

        def suggest_duration(_event=None) -> None:
            indexes = source_list.curselection()
            if indexes:
                duration.delete(0, "end")
                duration.insert(0, str(_source_duration_seconds(tasks[indexes[0]])))

        source_list.bind("<<ListboxSelect>>", suggest_duration)
        def start():
            indexes = source_list.curselection()
            if not indexes:
                return messagebox.showinfo("请选择参照素材", "请先在当前页面选择一条分析完成的素材。", parent=window)
            task = tasks[indexes[0]]
            try:
                target_duration = int(duration.get().strip() or _source_duration_seconds(task))
                if target_duration <= 0:
                    raise ValueError
            except ValueError:
                return messagebox.showinfo("目标时长有误", "请填写大于 0 的目标时长（秒）。", parent=window)
            value = topic.get().strip()
            instruction = notes.get("1.0", "end").strip()
            if not value and not instruction:
                value = _display_task_title(task)
                instruction = "不改变上一条素材的主题和内容主线，直接复刻上一条文案的信息、论证顺序和表达任务，整理成一份可以照读的新稿。"
            elif not value:
                value = _display_task_title(task)
                instruction = "主题沿用上一条素材；按照下面的内容要求进行仿写：\n" + instruction
            self.writing_hint.set("已提交单条复刻，正在准备仿写……")
            self.writing_progress.set("仿写进度：已选择参照素材，正在启动本地 Codex……")
            self.update_idletasks()
            window.destroy()
            self.prepare_writing(reference_names=[], task_override=task, topic_override=value, notes_override=instruction, duration_override=target_duration, mode="single")
        bar = ttk.Frame(window, padding=12); bar.pack(fill="x")
        ttk.Button(bar, text="取消", command=window.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(bar, text="复刻转写", command=start).pack(side="right")

    def open_overall_rewrite_page(self) -> None:
        tasks = self._analysis_tasks_for_writing()
        if not tasks:
            return messagebox.showinfo("先完成分析", "请在第二页选择至少一条分析完成的素材。建议选择两条或更多。")
        suggestions = self._topic_suggestions_for_tasks(tasks)
        window = tk.Toplevel(self); window.title("全素材参考仿写"); window.geometry("940x760")
        ttk.Label(window, text="全素材参考仿写", font=("PingFang SC", 15, "bold"), padding=12).pack(anchor="w")
        ttk.Label(window, text=f"本次综合分析 {len(tasks)} 条已分析素材，并参考原始资料库、已分析库、AI/人工成稿库中的可用方法。", foreground="#555", padding=(12, 0, 12, 8)).pack(anchor="w")
        suggestions_box = tk.Text(window, height=5, wrap="word", state="normal")
        suggestions_box.insert("1.0", "选题建议（仅供参考，不会自动填入）：\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(suggestions, 1)))
        suggestions_box.configure(state="disabled"); suggestions_box.pack(fill="x", padx=12, pady=(0, 10))
        form = ttk.Frame(window, padding=12); form.pack(fill="x")
        ttk.Label(form, text="主题/选题（可填写，也可留空让 AI 综合确定）").grid(row=0, column=0, sticky="nw", pady=5)
        topic = ttk.Entry(form); topic.grid(row=0, column=1, sticky="ew", padx=10)
        ttk.Label(form, text="内容结构与方向（可选）").grid(row=1, column=0, sticky="nw", pady=5)
        notes = tk.Text(form, height=8, wrap="word"); notes.grid(row=1, column=1, sticky="ew", padx=10, pady=5)
        ttk.Label(form, text="目标时长（秒）").grid(row=2, column=0, sticky="nw", pady=5)
        duration = ttk.Entry(form, width=12)
        duration.insert(0, "60")
        duration.grid(row=2, column=1, sticky="w", padx=10, pady=5)
        ttk.Label(form, text="综合仿写默认 60 秒，可按实际内容改长。", foreground="#666").grid(row=2, column=1, sticky="w", padx=(110, 10), pady=5)
        form.columnconfigure(1, weight=1)
        scope = "\n".join(f"- {_display_task_title(task)}" for task in tasks)
        notes.insert("1.0", "综合参照素材：\n" + scope + "\n\n请基于这些素材的共同结构、表达策略和已审核方法，先给出明确选题与内容结构，再生成可直接照读的原创稿。")
        ttk.Label(window, text="AI会把上面的建议、全部已选分析包和可用成稿方法一起纳入判断；你可以修改或清空主题和内容结构。", foreground="#666", padding=12, wraplength=860).pack(anchor="w")
        def start():
            try:
                target_duration = int(duration.get().strip() or "60")
                if target_duration <= 0:
                    raise ValueError
            except ValueError:
                return messagebox.showinfo("目标时长有误", "请填写大于 0 的目标时长（秒）。", parent=window)
            value = topic.get().strip() or "综合分析后确定的新选题"
            window.destroy()
            self.prepare_writing(reference_names=[], task_override=tasks[0], topic_override=value, notes_override=notes.get("1.0", "end").strip(), duration_override=target_duration, mode="overall", related_tasks=tasks)
        bar = ttk.Frame(window, padding=12); bar.pack(fill="x")
        ttk.Button(bar, text="取消", command=window.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(bar, text="开始全素材参考仿写", command=start).pack(side="right")

    def choose_writing_references(self) -> None:
        window = tk.Toplevel(self); window.title("选择仿写参照物"); window.geometry("720x520")
        ttk.Label(window, text="参照物默认只来自原始资料库；可不选，也可以临时添加本地资料。", padding=12).pack(anchor="w")
        listing = tk.Listbox(window, selectmode="extended", height=18)
        listing.pack(fill="both", expand=True, padx=12)
        original_root = DATA / "libraries" / "original-materials"
        original_root.mkdir(parents=True, exist_ok=True)
        entries: list[tuple[str, Path]] = []
        for item in sorted(original_root.iterdir()):
            if item.is_dir():
                entries.append((item.name, item))
                listing.insert("end", item.name)
        for name in self.writing_reference_names:
            if name.startswith("[外部] "):
                entries.append((name, Path(name[4:])))
                listing.insert("end", name)
        def confirm():
            selected = [listing.get(i) for i in listing.curselection()]
            self.writing_reference_names = selected
            self.writing_hint.set("已选择仿写参照物：" + ("、".join(selected) if selected else "未选择，按当前分析与选题仿写。"))
            window.destroy()
        def add_external():
            path = filedialog.askdirectory(parent=window, title="选择临时仿写参照资料")
            if path:
                listing.insert("end", f"[外部] {path}")
        bar = ttk.Frame(window, padding=12); bar.pack(fill="x")
        ttk.Button(bar, text="添加其他资料", command=add_external).pack(side="left")
        ttk.Button(bar, text="确认选择", command=confirm).pack(side="right")

    def start_writing_from_page(self) -> None:
        tasks = [task for task in self.selected() if task.analysis_status == "completed"]
        if not tasks:
            return messagebox.showinfo("先完成分析", "请先在第二页选择至少一个分析完成的任务。")
        topic = self.topic.get().strip()
        if not topic:
            return messagebox.showinfo("请填写主题/选题", "开始仿写前，必须先填写主题/选题。")
        self.prepare_writing(reference_names=self.writing_reference_names)

    def open_writing_dialog(self) -> None:
        tasks = [task for task in self.selected() if task.analysis_status == "completed"]
        if not tasks: return messagebox.showinfo("先完成分析", "请选择至少一个分析完成的任务。")
        window = tk.Toplevel(self); window.title("开始仿写"); window.geometry("820x620")
        ttk.Label(window, text="请输入一句大白话要求", font=("PingFang SC", 14, "bold"), padding=12).pack(anchor="w")
        request = tk.Text(window, height=7, wrap="word"); request.pack(fill="x", padx=12)
        ttk.Label(window, text="增加仿写参照物（默认展示原始资料库，可不选，也可以另选本地资料）", foreground="#555", padding=12).pack(anchor="w")
        library = tk.Listbox(window, selectmode="extended", height=10)
        library.pack(fill="both", expand=True, padx=12)
        original_root = DATA / "libraries" / "original-materials"
        original_root.mkdir(parents=True, exist_ok=True)
        for item in sorted(original_root.iterdir()):
            if item.is_dir(): library.insert("end", item.name)
        controls = ttk.Frame(window, padding=12); controls.pack(fill="x")
        def add_external():
            path = filedialog.askdirectory(parent=window, title="选择新的仿写参照资料")
            if path: library.insert("end", f"[外部] {path}")
        ttk.Button(controls, text="添加其他资料", command=add_external).pack(side="left")
        def start():
            refs = [library.get(i) for i in library.curselection()]
            self.brief.delete("1.0", "end"); self.brief.insert("1.0", request.get("1.0", "end").strip())
            self.topic.delete(0, "end"); self.topic.insert(0, tasks[0].title)
            window.destroy()
            self.prepare_writing(reference_names=refs)
        ttk.Button(controls, text="开始仿写", command=start).pack(side="right")

    def view_writing_drafts(self) -> None:
        root = writing_library(DATA / "libraries")
        ai_root = root / "AI"
        human_root = root / "人工"
        ai_root.mkdir(parents=True, exist_ok=True)
        human_root.mkdir(parents=True, exist_ok=True)
        window = tk.Toplevel(self); window.title("仿写成稿库"); window.geometry("920x650")
        ttk.Label(window, text="仿写成稿库｜AI 原稿可修改，另存后进入人工库", padding=12).pack(anchor="w")
        listing = tk.Listbox(window, height=12)
        listing.pack(fill="x", padx=12)
        items = []
        for bucket, directory in (("AI", ai_root), ("人工", human_root)):
            for item in sorted(directory.iterdir()):
                if item.is_dir() or item.suffix.lower() in {".md", ".txt"}:
                    items.append(item)
                    listing.insert("end", f"{bucket}｜{item.name}")
        ttk.Label(window, text=str(root), foreground="#666", padding=12).pack(anchor="w")
        controls = ttk.Frame(window, padding=12); controls.pack(fill="x")
        def chosen():
            indexes = listing.curselection()
            return items[indexes[0]] if indexes else None
        ttk.Button(controls, text="打开并修改复核", command=lambda: self.edit_library_draft(chosen(), window)).pack(side="left")
        ttk.Button(controls, text="打开资料库目录", command=lambda: self._open(root)).pack(side="left", padx=8)

    def edit_library_draft(self, item: Path | None, parent: tk.Toplevel | None = None) -> None:
        if item is None: return messagebox.showinfo("请选择成稿", "请先选择一个仿写成稿。", parent=parent)
        output_root = item / "output" if item.is_dir() else item.parent
        draft = output_root / "draft.md"
        if not draft.is_file():
            return messagebox.showinfo("没有逐字稿", "该目录没有可单独修改的逐字稿，无法同步分镜。", parent=parent)
        window = tk.Toplevel(self); window.title(f"修改复核｜{item.name}"); window.geometry("980x720")
        ttk.Label(
            window,
            text="只修改最终逐字稿。保存后会另存一份人工定稿，并按这份文案重新生成分镜、制作提示和拍摄执行表；AI 原稿不会被覆盖。",
            foreground="#555", padding=(12, 12, 12, 4), wraplength=930,
        ).pack(anchor="w")
        editor = tk.Text(window, wrap="word", undo=True)
        editor.pack(fill="both", expand=True, padx=12, pady=12)
        editor.insert("1.0", draft.read_text(encoding="utf-8", errors="replace"))
        bar = ttk.Frame(window, padding=12); bar.pack(fill="x")
        ttk.Label(bar, text="同步期间可继续使用工具；完成后会在人工成稿库留下新的完整制作简报。", foreground="#555").pack(side="left")
        def save_final():
            text = editor.get("1.0", "end").strip()
            if not text: return messagebox.showinfo("内容为空", "请先填写成稿。", parent=window)
            human_root = writing_library(DATA / "libraries") / "人工"
            target = _save_human_library_draft(item, human_root, text, final_draft=text)
            self.writing_progress.set("制作资料同步：人工最终逐字稿已保存，正在重新生成分镜和制作要求……")
            self.status.set(f"已另存人工最终逐字稿，正在同步制作资料：{target}")
            window.destroy()
            threading.Thread(target=self._sync_human_draft_production, args=(target,), daemon=True).start()
        ttk.Button(bar, text="另存并同步制作资料", command=save_final).pack(side="right")

    def _sync_human_draft_production(self, target: Path) -> None:
        try:
            sync_final_draft_production(target)
            (target / "完整制作简报.md").write_text(_human_complete_brief(target), encoding="utf-8")
            self._build_shooting_workbook(target)
        except Exception as exc:
            message = f"人工逐字稿已保存，但制作资料同步失败：{exc}"
            self.after(0, lambda: self.writing_progress.set("制作资料同步：失败（逐字稿已保留）"))
            self.after(0, lambda: self.status.set(message))
            self.after(0, lambda: messagebox.showerror("制作资料同步失败", message))
            return
        self.after(0, self.refresh)
        self.after(0, lambda: self.writing_progress.set("制作资料同步：已完成，分镜、制作提示和拍摄执行表已按人工文案更新。"))
        self.after(0, lambda: self.status.set(f"人工定稿及配套制作资料已保存：{target}"))
        self.after(0, lambda: messagebox.showinfo("同步完成", f"已按人工最终文案更新分镜、制作提示和拍摄执行表：\n{target}"))

    def prepare_writing(self, reference_names: list[str] | None = None, *, task_override=None, topic_override: str = "", notes_override: str | None = None, duration_override: int | None = None, mode: str = "single", related_tasks: list | None = None) -> None:
        tasks = [task for task in self.selected() if task.analysis_status == "completed"]
        if task_override is not None:
            tasks = [task_override]
        if not tasks: return messagebox.showinfo("先完成分析", "请选择至少一个分析已完成的任务。")
        primary = tasks[0]
        try:
            review = load_review_package(primary)
            topic = topic_override.strip() or _display_task_title(primary)
            notes = notes_override if notes_override is not None else ""
            all_tasks = related_tasks or tasks
            target_duration = duration_override if duration_override is not None else (
                _source_duration_seconds(primary) if mode == "single" else 60
            )
            brief = {
                "topic": topic,
                "core_position": notes or f"围绕{topic}讲清一个可执行的方法。",
                "target_audience": "对这个主题感兴趣、希望马上开始行动的人",
                "desired_outcome": "让观众理解核心方法，并知道下一步怎么做",
                "approximate_duration_seconds": target_duration,
                "cta_requirement": "引导观众留下自己的问题或下一步行动",
                "fact_boundary": "未核实的价格、版本、数据、效果和后台指标必须标记[待核验]，不得编造。",
                "raw_idea": notes,
                "notes": "；共同参考素材：" + "、".join(_display_task_title(t) for t in all_tasks) + "；资料库参照物：" + "、".join(reference_names or []) + f"；创作模式：{mode}",
                "production_preference": "undecided",
                "mode": mode,
            }
            original_root = DATA / "libraries" / "original-materials"
            reference_paths = []
            for reference in reference_names or []:
                source = Path(reference[4:]) if reference.startswith("[外部] ") else original_root / reference
                if source.is_dir(): reference_paths.append(str(source))
            if mode == "single":
                transcript = Path(primary.job_dir) / "evidence" / "transcript.txt"
                if transcript.is_file():
                    reference_paths.append(str(transcript))
            if mode == "overall":
                analysis_root = DATA / "libraries" / "analysis"
                for candidate in [analysis_root, writing_library(DATA / "libraries") / "AI", writing_library(DATA / "libraries") / "人工"]:
                    if candidate.is_dir():
                        reference_paths.append(str(candidate))
                for related in all_tasks:
                    related_dir = Path(related.job_dir) / "analysis"
                    if related_dir.is_dir(): reference_paths.append(str(related_dir))
            self.writing_hint.set(f"正在调用本地 Codex 仿写：{primary.title}")
            self.writing_progress.set("仿写进度：准备输入资料……")
            self.tabs.select(self.writing_tab)
            self.refresh()
            threading.Thread(target=self._run_writing, args=(primary, review, brief, reference_paths), daemon=True).start()
        except Exception as exc: messagebox.showerror("生成仿写包失败", str(exc))

    def _run_writing(self, task, review, brief, reference_paths: list[str]) -> None:
        self.after(0, lambda: self.writing_progress.set("仿写进度：Codex 正在生成原创成稿、场景计划和插件制作提示……"))
        result = run_original_writing_task(
            self.store,
            task,
            review,
            brief,
            reference_materials=reference_paths,
        )
        if result.writing_status != "completed" or not result.writing_path:
            self.after(0, self.refresh)
            self.after(0, lambda: self.writing_progress.set("仿写进度：失败"))
            self.after(0, lambda: self.status.set(f"本地 Codex 仿写失败：{result.writing_error or result.writing_status}"))
            self.after(0, lambda: messagebox.showerror("仿写失败", result.writing_error or result.writing_status))
            return
        ai_root = writing_library(DATA / "libraries") / "AI"
        ai_root.mkdir(parents=True, exist_ok=True)
        stem = f"{result.task_id}-{result.title[:40]}"
        ai_item = ai_root / stem
        index = 2
        while ai_item.exists():
            ai_item = ai_root / f"{stem}-{index}"
            index += 1
        shutil.copytree(result.writing_path, ai_item)
        try:
            (ai_item / "完整制作简报.md").write_text(_human_complete_brief(ai_item) + "\n", encoding="utf-8")
            self._build_shooting_workbook(ai_item)
        except Exception as exc:
            self.after(0, lambda: self.status.set(f"AI稿已完成，但拍摄表生成失败：{exc}"))
        self.after(0, self.refresh)
        self.after(0, lambda: self.writing_progress.set("仿写进度：已完成，AI 原稿已保存，等待人工复核。"))
        self.after(0, lambda: self.status.set(f"AI 仿写完成，已保存到：{ai_item}"))
        self.after(0, lambda: self.edit_library_draft(ai_item))

    def _build_shooting_workbook(self, ai_item: Path) -> Path:
        scene_path = ai_item / "output" / "scene-plan.json"
        output_path = ai_item / "拍摄执行表.xlsx"
        if not scene_path.is_file():
            raise FileNotFoundError(f"缺少场景计划：{scene_path}")
        script = ROOT / "tools" / "build_shooting_workbook.py"
        completed = subprocess.run([sys.executable, str(script), str(scene_path), str(output_path), "拍摄执行表"], capture_output=True, text=True, timeout=120)
        if completed.returncode != 0:
            raise RuntimeError((completed.stderr or completed.stdout or "Excel 生成失败").strip())
        return output_path

    def open_writing_dir(self) -> None:
        tasks = self.selected()
        if tasks: self._open(Path(tasks[0].writing_path or Path(tasks[0].job_dir) / "writing"))

    def save_version(self, approved: bool = False) -> None:
        tasks = self.selected()
        if len(tasks) != 1: return messagebox.showinfo("请选择一个任务", "保存人工版本时请只选择一个任务。")
        task = tasks[0]
        draft = Path(task.writing_path or Path(task.job_dir) / "writing") / "output" / "draft.md"
        if not draft.is_file():
            draft = Path(task.writing_path or Path(task.job_dir) / "writing") / "draft.md"
        if not draft.is_file(): return messagebox.showinfo("没有成稿", "请先生成或导入 draft.md。")
        name = simpledialog.askstring("人工版本名", "版本名（不会覆盖旧版本）：")
        if not name: return
        try:
            path = export_writing(task, DATA / "exports", name, approved=approved)
            self.status.set(f"已保存{'确认' if approved else '人工'}版本：{path}")
        except FileExistsError:
            messagebox.showerror("版本已存在", "请更换版本名，系统不会覆盖之前版本。")
        except Exception as exc: messagebox.showerror("保存版本失败", str(exc))

    def _open(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["open", str(path)], check=False)

    def close(self) -> None:
        self.receiver.stop(); self.destroy()


if __name__ == "__main__":
    ZhenliuApp().mainloop()
