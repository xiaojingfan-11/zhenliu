from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from export_layer import add_original_material, save_text_version, slug, sync_initial_collection
from tools.build_shooting_workbook import build_workbook
from workbench.browser_companion import (
    BrowserCaptureReceiver,
    CaptureValidationError,
    launch_dedicated_browser,
    normalize_browser_capture,
    normalize_browser_native_download,
)
from workbench.desktop_tasks import TaskStore
from workbench.review import ReviewPackage, save_review_package
from workbench.writing import normalize_writing_brief, prepare_writing_packet, validate_writing_output
from zhenliu_app import _capture_topic, _human_complete_brief, _save_human_library_draft, _source_duration_seconds, _topic_from_text


class TopicTests(unittest.TestCase):
    def test_modal_title_is_taken_after_author(self) -> None:
        text = "00:02 / 00:37\n发送\n9496\n@嘉瑜聊AI\n· 5天前\n怎样把图做简约高级？#Codex\n作者声明"
        self.assertEqual(_topic_from_text(text), "怎样把图做简约高级？")

    def test_direct_video_title_wins(self) -> None:
        capture = {"video_title": "当前视频标题 #AI", "visible_text": "其他内容"}
        self.assertEqual(_capture_topic(capture), "当前视频标题")

    def test_source_duration_prefers_media_probe(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp) / "job"
            evidence = job / "evidence"
            evidence.mkdir(parents=True)
            (evidence / "media_probe.json").write_text('{"duration_ms": 128000}', encoding="utf-8")
            task = SimpleNamespace(job_dir=str(job))
            self.assertEqual(_source_duration_seconds(task), 130)


class ReviewCompatibilityTests(unittest.TestCase):
    def test_structured_primary_structure_can_be_saved_and_added_to_library(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            analysis = root / "job" / "analysis"
            output = analysis / "output"
            output.mkdir(parents=True)
            (output / "report.md").write_text("# 分析", encoding="utf-8")
            package = ReviewPackage(
                task_id="task-structured-review",
                analysis_dir=analysis,
                review_dir=analysis / "review",
                report_markdown="# 分析",
                review_summary="# 人工审核稿\n",
                structure_card={
                    "structure_card_id": "structure-1",
                    "review_status": "approved",
                    "primary_structure": {
                        "name": "问题确认 → 工具揭示 → 价值证明 → 行动收束",
                        "description": "先让问题成立，再给出解决方法。",
                        "evidence_ranges": [],
                    },
                },
                value_cards=[
                    {
                        "value_card_id": "value-1",
                        "pattern_name": "双价值证明",
                        "abstract_strategy": "同时说明效率和质量收益。",
                        "review_status": "approved",
                    }
                ],
            )

            review_manifest = save_review_package(package)
            self.assertTrue(review_manifest.is_file())
            saved_structure = json.loads((analysis / "review" / "structure_card.json").read_text(encoding="utf-8"))
            self.assertIsInstance(saved_structure["primary_structure"], dict)

            task = SimpleNamespace(
                task_id=package.task_id,
                analysis_path=str(analysis),
                job_dir=str(root / "job"),
                title="结构化审核测试",
                platform="douyin",
            )
            destination = add_original_material(task, root / "original-materials")
            self.assertTrue((destination / "analysis" / "review" / "review.json").is_file())


class BrowserPayloadTests(unittest.TestCase):
    def test_douyin_modal_url_is_canonicalized(self) -> None:
        capture = normalize_browser_capture(
            {
                "capture_kind": "video",
                "platform": "douyin",
                "page_url": "https://www.douyin.com/jingxuan?modal_id=7667245460301581568",
                "source_url": "https://www.douyin.com/jingxuan?modal_id=7667245460301581568",
                "page_title": "抖音",
                "video_title": "测试视频",
                "visible_text": "@作者\n测试视频",
                "captured_at": "2026-08-09T00:00:00+08:00",
                "direct_video_url": True,
                "browser_download_available": True,
            }
        )
        self.assertEqual(capture.source_url, "https://www.douyin.com/video/7667245460301581568")
        self.assertTrue(capture.browser_download_available)

    def test_completed_download_must_stay_in_staging_folder(self) -> None:
        capture_id = "c0e41b8c-4f6c-4a19-b2de-59c8a4066973"
        valid = normalize_browser_native_download(
            {
                "capture_id": capture_id,
                "download_id": 7,
                "media_kind": "video",
                "state": "complete",
                "filename": f"/Users/test/Downloads/ShortVideoWorkbench/{capture_id}-video.mp4",
            }
        )
        self.assertEqual(valid.media_kind, "video")
        with self.assertRaises(CaptureValidationError):
            normalize_browser_native_download(
                {
                    "capture_id": capture_id,
                    "download_id": 8,
                    "media_kind": "video",
                    "state": "complete",
                    "filename": "/tmp/unrelated.mp4",
                }
            )

    def test_loopback_receiver_rejects_non_extension_origin(self) -> None:
        receiver = BrowserCaptureReceiver(lambda *_: None, port=0)
        receiver.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{receiver.port}/capture",
                data=b"{}",
                method="POST",
                headers={"Content-Type": "application/json", "Origin": "https://example.com"},
            )
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=3)
            self.assertEqual(error.exception.code, 403)
        finally:
            receiver.stop()

    def test_login_check_page_is_available_to_dedicated_browser(self) -> None:
        receiver = BrowserCaptureReceiver(lambda *_: None, port=0)
        receiver.start()
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{receiver.port}/login-check?platform=douyin",
                timeout=3,
            ) as response:
                body = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("正在通过浏览器扩展检测", body)
            with urllib.request.urlopen(
                f"http://127.0.0.1:{receiver.port}/login-status/latest?platform=douyin",
                timeout=3,
            ) as latest_response:
                latest = json.loads(latest_response.read().decode("utf-8"))
            self.assertIsNone(latest["result"])
        finally:
            receiver.stop()

    def test_dedicated_browser_restart_treats_profile_flag_as_pattern(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            extension = root / "extension"
            extension.mkdir()
            (extension / "manifest.json").write_text("{}", encoding="utf-8")
            chrome = root / "Chrome"
            chrome.write_text("binary", encoding="utf-8")
            completed = Mock(returncode=0)
            stopped = Mock(returncode=1)
            with patch("workbench.browser_companion.subprocess.run", side_effect=[completed, stopped]) as run, patch(
                "workbench.browser_companion.subprocess.Popen"
            ):
                launch = launch_dedicated_browser(
                    storage_root=root / "data",
                    extension_dir=extension,
                    platform="douyin",
                    chrome_executable=chrome,
                )
            profile_flag = f"--user-data-dir={launch.profile_dir}"
            self.assertEqual(run.call_args_list[0].args[0], ["pkill", "-TERM", "-f", "--", profile_flag])
            self.assertEqual(run.call_args_list[1].args[0], ["pgrep", "-f", "--", profile_flag])


class StorageTests(unittest.TestCase):
    def test_task_store_round_trip_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "sample.mp4"
            source.write_bytes(b"sample")
            store = TaskStore(root)
            task = store.create(title="测试素材", source_path=source, backend="cpu")
            self.assertEqual(store.list()[0].task_id, task.task_id)
            updated = store.update(task.task_id, status="completed")
            self.assertEqual(updated.status, "completed")
            self.assertEqual(store.delete(task.task_id).task_id, task.task_id)
            self.assertEqual(store.list(), [])

    def test_initial_collection_uses_stable_human_layout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            job = root / "job"
            (job / "original").mkdir(parents=True)
            (job / "evidence").mkdir()
            (job / "original" / "source.mp4").write_bytes(b"video")
            (job / "evidence" / "transcript.txt").write_text("逐字稿", encoding="utf-8")
            (job / "browser-capture.json").write_text("{}", encoding="utf-8")
            (job / "report.md").write_text("报告", encoding="utf-8")
            task = SimpleNamespace(
                browser_capture_id="capture-id",
                task_id="20260809-test",
                created_at="2026-08-09T10:00:00+08:00",
                title="测试标题",
                platform="douyin",
                job_dir=str(job),
                source_path=str(job / "original" / "source.mp4"),
            )
            output = sync_initial_collection(task, root / "library")
            self.assertTrue((output / "raw" / "01-video.mp4").is_file())
            self.assertTrue((output / "raw" / "03-source.json").is_file())
            self.assertTrue((output / "evidence" / "transcript.txt").is_file())
            self.assertEqual(json.loads((output / "collection-manifest.json").read_text())["task_id"], task.task_id)

    def test_human_versions_never_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            task = SimpleNamespace(task_id="task-1")
            first = save_text_version(task, temp, "人工定稿", "第一版", approved=True)
            self.assertTrue((first / "draft.md").is_file())
            with self.assertRaises(FileExistsError):
                save_text_version(task, temp, "人工定稿", "第二版", approved=True)


class WritingAndWorkbookTests(unittest.TestCase):
    def test_writing_brief_validation(self) -> None:
        normalized = normalize_writing_brief(
            {
                "topic": "测试选题",
                "core_position": "核心观点",
                "target_audience": "初学者",
                "desired_outcome": "完成操作",
                "approximate_duration_seconds": 60,
                "cta_requirement": "评论交流",
                "fact_boundary": "只使用已核验信息",
            }
        )
        self.assertEqual(normalized["approximate_duration_seconds"], 60)
        self.assertEqual(normalized["mode"], "single")
        overall = normalize_writing_brief(
            {
                "topic": "综合选题",
                "core_position": "核心观点",
                "target_audience": "初学者",
                "desired_outcome": "完成操作",
                "approximate_duration_seconds": 60,
                "cta_requirement": "评论交流",
                "fact_boundary": "只使用已核验信息",
                "mode": "overall",
            }
        )
        self.assertEqual(overall["mode"], "overall")
        with self.assertRaises(ValueError):
            normalize_writing_brief({"topic": "不完整"})

    def test_writing_output_validator(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            errors = validate_writing_output(temp)
            self.assertTrue(errors and "缺少原创仿写输出" in errors[0])

    def test_shooting_workbook_is_valid_xlsx_package(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plan = root / "scene-plan.json"
            plan.write_text(
                json.dumps(
                    {
                        "scenes": [
                            {
                                "start_seconds": 0,
                                "end_seconds": 3,
                                "narration_range": "开场逐字稿",
                                "visual_asset": "talking-head",
                                "on_screen_text": "核心标题",
                                "caption_emphasis": ["重点"],
                                "transition": "cut",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            output = build_workbook(plan, root / "拍摄执行表.xlsx")
            with zipfile.ZipFile(output) as archive:
                self.assertIn("xl/worksheets/sheet1.xml", archive.namelist())
                sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
                self.assertIn("开场逐字稿", sheet)
                self.assertIn("真人口播/正面镜头", sheet)

    def test_current_scene_schema_is_humanized(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "output"
            output.mkdir()
            for name in ("draft.md", "outline.md", "production-brief.md", "remotion-brief.md", "hyperframes-brief.md"):
                (output / name).write_text(f"# {name}\n正文", encoding="utf-8")
            (output / "scene-plan.json").write_text(
                json.dumps(
                    {
                        "scenes": [
                            {
                                "start_time": 1,
                                "end_time": 4,
                                "narration_range": {"text": "自然口播"},
                                "visual_asset": {"type": "text-card", "description": "解释卡片"},
                                "on_screen_text": ["第一行", "第二行"],
                                "caption_emphasis": ["重点一", "重点二"],
                                "transition": "cut",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            brief = _human_complete_brief(root)
            self.assertIn("镜头 1｜1—4 秒", brief)
            self.assertIn("口播：自然口播", brief)
            self.assertIn("画面：解释卡片", brief)
            self.assertIn("屏幕文字：第一行；第二行", brief)
            self.assertNotIn("{'text':", brief)
            workbook = build_workbook(output / "scene-plan.json", root / "拍摄执行表.xlsx")
            with zipfile.ZipFile(workbook) as archive:
                sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
                self.assertIn("1—4 秒", sheet)
                self.assertIn("自然口播", sheet)
                self.assertIn("解释卡片", sheet)

    def test_new_writing_run_archives_previous_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp) / "job"
            previous = job / "writing"
            previous.mkdir(parents=True)
            (previous / "previous.txt").write_text("旧版本", encoding="utf-8")
            task = SimpleNamespace(task_id="task-archive", job_dir=str(job))
            review = SimpleNamespace(
                structure_status="approved",
                approved_cards=[],
                structure_card={"structure_card_id": "s1", "primary_structure": "清单", "applicable_topics": [], "failure_conditions": []},
                saved_at="2026-08-10T00:00:00+08:00",
            )
            preparation = prepare_writing_packet(
                task,
                review,
                {
                    "topic": "综合选题",
                    "core_position": "核心观点",
                    "target_audience": "初学者",
                    "desired_outcome": "完成操作",
                    "approximate_duration_seconds": 60,
                    "cta_requirement": "评论交流",
                    "fact_boundary": "只使用已核验信息",
                    "mode": "overall",
                },
            )
            archived = list((job / "writing-history").glob("*/previous.txt"))
            self.assertEqual(len(archived), 1)
            self.assertTrue((preparation.input_dir / "writing-brief.json").is_file())
            skill = (job / ".agents" / "skills" / "short-video-original-scriptwriter" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("overall-analysis writing", skill)

    def test_single_reference_prompt_keeps_long_source_information(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp) / "job"
            task = SimpleNamespace(task_id="task-single", job_dir=str(job))
            review = SimpleNamespace(
                structure_status="approved",
                approved_cards=[],
                structure_card={"structure_card_id": "s1", "primary_structure": "清单", "applicable_topics": [], "failure_conditions": []},
                saved_at="2026-08-10T00:00:00+08:00",
            )
            prepare_writing_packet(
                task,
                review,
                {
                    "topic": "单条复刻",
                    "core_position": "完整保留主要信息",
                    "target_audience": "初学者",
                    "desired_outcome": "完整理解内容",
                    "approximate_duration_seconds": 180,
                    "cta_requirement": "评论交流",
                    "fact_boundary": "只使用已核验信息",
                    "mode": "single",
                },
            )
            skill = (job / ".agents" / "skills" / "short-video-original-scriptwriter" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("do not compress a long source into a short summary", skill)
            self.assertIn("roughly match it", skill)

    def test_human_library_save_preserves_assets_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ai_item = root / "AI" / "测试稿"
            ai_item.mkdir(parents=True)
            (ai_item / "完整制作简报.md").write_text("AI 原稿", encoding="utf-8")
            (ai_item / "拍摄执行表.xlsx").write_bytes(b"xlsx-placeholder")
            human_root = root / "人工"
            first = _save_human_library_draft(ai_item, human_root, "人工第一版")
            second = _save_human_library_draft(ai_item, human_root, "人工第二版")
            self.assertEqual((first / "完整制作简报.md").read_text(encoding="utf-8"), "人工第一版\n")
            self.assertTrue((first / "拍摄执行表.xlsx").is_file())
            self.assertNotEqual(first, second)
            self.assertIn("已人工定稿-2", second.name)

    def test_human_final_draft_is_saved_for_production_sync(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ai_item = root / "AI" / "测试稿"
            output = ai_item / "output"
            output.mkdir(parents=True)
            (output / "draft.md").write_text("AI 原文案", encoding="utf-8")
            target = _save_human_library_draft(
                ai_item,
                root / "人工",
                "人工最终文案",
                final_draft="人工最终文案",
            )
            self.assertEqual((target / "output" / "draft.md").read_text(encoding="utf-8"), "人工最终文案\n")
            self.assertEqual((target / "input" / "final-draft.md").read_text(encoding="utf-8"), "人工最终文案\n")
            self.assertEqual((target / "output" / "draft-before-human-edit.md").read_text(encoding="utf-8"), "AI 原文案")


class UtilityTests(unittest.TestCase):
    def test_slug_is_filesystem_safe(self) -> None:
        self.assertEqual(slug(" 主题 / 测试：01 "), "主题-测试-01")


if __name__ == "__main__":
    unittest.main()
