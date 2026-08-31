from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable

from .cleanup import create_test_job_marker
from .disk import check_disk_space
from .media import (
    choose_keyframe_plan,
    create_contact_sheet,
    create_proxy,
    extract_audio,
    extract_hook_frames,
    extract_keyframes,
    probe_media,
)
from .scenes import average_shot_duration_ms, detect_scenes
from .transcribe import normalize_whisper_json, run_whisper


SceneDetector = Callable[[Path], list[dict[str, Any]]]


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def process_local_media(
    input_path: str | Path,
    job_dir: str | Path,
    *,
    ffmpeg: str | Path = "ffmpeg",
    ffprobe: str | Path = "ffprobe",
    scene_detector: SceneDetector | None = None,
    whisper_cli: str | Path | None = None,
    whisper_model: str | Path | None = None,
    whisper_dtw_model: str | None = "small",
    whisper_use_gpu: bool = True,
    reserve_gb: float = 2.0,
    source_is_job_staged: bool = False,
) -> dict[str, Any]:
    """Create a stage 0B media-evidence test job from an authorized local file."""

    source = Path(input_path).resolve(strict=True)
    target = Path(job_dir).resolve(strict=False)
    if target.exists() and any(target.iterdir()):
        if not source_is_job_staged:
            raise FileExistsError(f"job directory must be new or empty: {target}")
        try:
            relative_source = source.relative_to(target)
        except ValueError as exc:
            raise ValueError("staged source must be inside the task directory") from exc
        if relative_source.parts[:1] != ("_incoming",):
            raise ValueError("staged source must be in the task _incoming directory")
        allowed_existing = {
            "_incoming",
            "browser-capture.json",
            "browser-native-download.json",
            "account-positioning-snapshot.json",
        }
        unexpected = [path.name for path in target.iterdir() if path.name not in allowed_existing]
        if unexpected:
            raise FileExistsError(f"staged task directory contains unexpected entries: {unexpected}")

    # Proxy + WAV + frames usually remain below 3x the source size for short-form media.
    expected_write = max(source.stat().st_size * 3, 256 * 1024 * 1024)
    disk = check_disk_space(
        target,
        expected_write_bytes=expected_write,
        reserve_gb=reserve_gb,
    )
    create_test_job_marker(target, source=str(source))

    original_dir = target / "original"
    derived_dir = target / "derived"
    evidence_dir = target / "evidence"
    assets_dir = evidence_dir / "assets"
    original_dir.mkdir(parents=True, exist_ok=True)
    derived_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    suffix = source.suffix.lower() or ".mp4"
    original = original_dir / f"source{suffix}"
    if source_is_job_staged:
        shutil.move(source, original)
    else:
        shutil.copy2(source, original)
    media_probe = probe_media(original, ffprobe=ffprobe)
    _write_json(evidence_dir / "media_probe.json", media_probe)

    proxy = create_proxy(original, derived_dir / "proxy-720p.mp4", ffmpeg=ffmpeg)
    audio = extract_audio(original, derived_dir / "audio-16k-mono.wav", ffmpeg=ffmpeg)

    detector = scene_detector or (lambda path: detect_scenes(path))
    scenes = detector(original)
    if not scenes:
        scenes = [
            {
                "start_ms": 0,
                "end_ms": media_probe["duration_ms"],
                "scene_type": "other",
                "confidence": None,
                "detection_method": "single_scene_fallback",
            }
        ]
    _write_json(evidence_dir / "scenes.json", scenes)

    plan = choose_keyframe_plan(media_probe["duration_ms"], scenes)
    keyframes = extract_keyframes(
        original,
        assets_dir / "keyframes",
        plan,
        ffmpeg=ffmpeg,
        relative_to=target,
    )
    _write_json(evidence_dir / "keyframes.json", keyframes)

    hook_duration = min(3000, media_probe["duration_ms"])
    hook_frames = extract_hook_frames(
        original,
        assets_dir / "hook-0-3s",
        ffmpeg=ffmpeg,
        duration_ms=hook_duration,
    )
    contact_sheet = create_contact_sheet(
        assets_dir / "hook-0-3s",
        assets_dir / "hook-contact-sheet.jpg",
        ffmpeg=ffmpeg,
    )

    transcription_status: dict[str, Any]
    if whisper_cli is not None and whisper_model is not None:
        raw_prefix = evidence_dir / "whisper-small"
        raw_json = run_whisper(
            whisper_cli=whisper_cli,
            model_path=whisper_model,
            audio_path=audio,
            output_prefix=raw_prefix,
            dtw_model=whisper_dtw_model,
            use_gpu=whisper_use_gpu,
        )
        transcription_status = {
            "status": "completed",
            **normalize_whisper_json(raw_json, evidence_dir),
        }
    elif whisper_cli is None and whisper_model is None:
        transcription_status = {
            "status": "not_requested",
            "reason": "whisper_cli and whisper_model were not supplied",
        }
    else:
        raise ValueError("whisper_cli and whisper_model must be supplied together")

    manifest = {
        "schema_version": "1.0",
        "kind": "stage0b_media_job",
        "status": "media_ready",
        "disk_preflight": disk.as_dict(),
        "source": str(source),
        "artifacts": {
            "original": str(original.relative_to(target)),
            "proxy": str(proxy.relative_to(target)),
            "audio": str(audio.relative_to(target)),
            "media_probe": "evidence/media_probe.json",
            "scenes": "evidence/scenes.json",
            "keyframes": "evidence/keyframes.json",
            "hook_contact_sheet": str(contact_sheet.relative_to(target)),
            "hook_frame_count": len(hook_frames),
        },
        "metrics": {
            "scene_count": len(scenes),
            "average_shot_duration_ms": average_shot_duration_ms(scenes),
            "keyframe_count": len(keyframes),
        },
        "transcription": transcription_status,
        "limitations": [
            "scene_type remains 'other' until visual classification runs",
            "front-three-second transcript requires manual review",
        ],
    }
    capture = target / "browser-capture.json"
    if capture.is_file():
        manifest["artifacts"]["browser_capture"] = "browser-capture.json"
    _write_json(target / "manifest.json", manifest)
    return manifest
