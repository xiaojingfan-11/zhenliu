from __future__ import annotations

import hashlib
import json
import math
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable

from .runner import run_checked


def sha256_file(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _number(value: object) -> float | None:
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _frame_rate(value: object) -> float | None:
    if not isinstance(value, str) or value in {"", "0/0"}:
        return None
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return _number(value)


def probe_media(
    input_path: str | Path,
    *,
    ffprobe: str | Path = "ffprobe",
) -> dict[str, Any]:
    source = Path(input_path)
    result = run_checked(
        [
            ffprobe,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            source,
        ],
        timeout_seconds=120,
    )
    payload = json.loads(result.stdout)
    streams = payload.get("streams", [])
    if not isinstance(streams, list):
        streams = []
    video = next(
        (item for item in streams if isinstance(item, dict) and item.get("codec_type") == "video"),
        {},
    )
    audio = next(
        (item for item in streams if isinstance(item, dict) and item.get("codec_type") == "audio"),
        {},
    )
    format_record = payload.get("format")
    if not isinstance(format_record, dict):
        format_record = {}

    duration_seconds = _number(format_record.get("duration"))
    if duration_seconds is None:
        candidates = [
            _number(stream.get("duration"))
            for stream in streams
            if isinstance(stream, dict)
        ]
        duration_seconds = max((value for value in candidates if value is not None), default=None)
    if duration_seconds is None or duration_seconds <= 0:
        raise ValueError(f"ffprobe did not report a positive duration for {source}")

    width = video.get("width")
    height = video.get("height")
    size_bytes = source.stat().st_size
    return {
        "schema_version": "1.0",
        "duration_ms": int(round(duration_seconds * 1000)),
        "width": width if isinstance(width, int) else None,
        "height": height if isinstance(height, int) else None,
        "fps": _frame_rate(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
        "audio_sample_rate_hz": (
            int(audio["sample_rate"])
            if isinstance(audio.get("sample_rate"), str)
            and audio["sample_rate"].isdigit()
            else None
        ),
        "has_audio": bool(audio),
        "size_bytes": size_bytes,
        "sha256": sha256_file(source),
        "source_status": "local_media",
    }


def create_proxy(
    input_path: str | Path,
    output_path: str | Path,
    *,
    ffmpeg: str | Path = "ffmpeg",
    max_height: int = 720,
    crf: int = 26,
    preset: str = "medium",
) -> Path:
    if max_height < 144:
        raise ValueError("max_height is unexpectedly small")
    if not 0 <= crf <= 51:
        raise ValueError("crf must be between 0 and 51")
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    run_checked(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-i",
            input_path,
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-vf",
            f"scale=-2:min({max_height}\\,ih)",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            destination,
        ],
        timeout_seconds=60 * 60,
    )
    return destination


def extract_audio(
    input_path: str | Path,
    output_path: str | Path,
    *,
    ffmpeg: str | Path = "ffmpeg",
    sample_rate_hz: int = 16000,
) -> Path:
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    run_checked(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-i",
            input_path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate_hz),
            "-c:a",
            "pcm_s16le",
            destination,
        ],
        timeout_seconds=60 * 60,
    )
    return destination


def _evenly_sample(values: list[int], count: int) -> list[int]:
    if count <= 0 or not values:
        return []
    if len(values) <= count:
        return values
    if count == 1:
        return [values[len(values) // 2]]
    indexes = {
        round(index * (len(values) - 1) / (count - 1))
        for index in range(count)
    }
    return [values[index] for index in sorted(indexes)]


def choose_keyframe_plan(
    duration_ms: int,
    scenes: Iterable[dict[str, Any]],
    *,
    target_count: int = 15,
) -> list[dict[str, Any]]:
    """Choose 10–20 deterministic timestamps, emphasizing the first 3 seconds."""

    if duration_ms <= 0:
        raise ValueError("duration_ms must be positive")
    count = max(10, min(20, target_count))
    last_ms = max(0, duration_ms - 1)

    hooks: dict[int, str] = {}
    hook_candidates = [0, 750, 1500, 2250]
    for timestamp in hook_candidates:
        if timestamp <= last_ms and timestamp < 3000:
            hooks[timestamp] = "hook_dense"

    scene_midpoints: list[int] = []
    for scene in scenes:
        start = scene.get("start_ms")
        end = scene.get("end_ms")
        if isinstance(start, int) and isinstance(end, int) and 0 <= start < end:
            scene_midpoints.append(min(last_ms, start + (end - start) // 2))
    scene_midpoints = sorted(set(scene_midpoints))
    uniform = [
        min(last_ms, round((index + 0.5) * duration_ms / count))
        for index in range(count)
    ]
    other_candidates = sorted(
        (set(scene_midpoints) | set(uniform)) - set(hooks)
    )
    selected = dict(hooks)
    for timestamp in _evenly_sample(other_candidates, count - len(selected)):
        selected[timestamp] = "scene_representative"

    if len(selected) < count:
        step = max(1, duration_ms // (count * 4))
        for timestamp in range(0, duration_ms, step):
            if len(selected) >= count:
                break
            selected.setdefault(min(last_ms, timestamp), "scene_representative")

    ordered = sorted(selected.items())[:count]
    return [
        {
            "timestamp_ms": timestamp,
            "role": role,
            "asset_path": None,
            "visual_description": "",
        }
        for timestamp, role in ordered
    ]


def extract_keyframes(
    input_path: str | Path,
    output_dir: str | Path,
    plan: list[dict[str, Any]],
    *,
    ffmpeg: str | Path = "ffmpeg",
    relative_to: str | Path | None = None,
) -> list[dict[str, Any]]:
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    base = Path(relative_to) if relative_to is not None else target
    records: list[dict[str, Any]] = []
    for index, item in enumerate(plan, start=1):
        timestamp_ms = int(item["timestamp_ms"])
        destination = target / f"kf_{index:02d}_{timestamp_ms:08d}ms.jpg"
        run_checked(
            [
                ffmpeg,
                "-v",
                "error",
                "-y",
                "-i",
                input_path,
                "-ss",
                f"{timestamp_ms / 1000:.3f}",
                "-frames:v",
                "1",
                "-strict",
                "-1",
                "-q:v",
                "2",
                destination,
            ],
            timeout_seconds=10 * 60,
        )
        record = dict(item)
        try:
            record["asset_path"] = destination.relative_to(base).as_posix()
        except ValueError:
            record["asset_path"] = destination.as_posix()
        records.append(record)
    return records


def extract_hook_frames(
    input_path: str | Path,
    output_dir: str | Path,
    *,
    ffmpeg: str | Path = "ffmpeg",
    duration_ms: int = 3000,
    frames_per_second: int = 4,
) -> list[Path]:
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    pattern = target / "hook_%03d.jpg"
    run_checked(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-i",
            input_path,
            "-t",
            f"{max(1, duration_ms) / 1000:.3f}",
            "-vf",
            f"fps={frames_per_second}",
            "-strict",
            "-1",
            "-q:v",
            "3",
            "-start_number",
            "0",
            pattern,
        ],
        timeout_seconds=10 * 60,
    )
    return sorted(target.glob("hook_*.jpg"))


def create_contact_sheet(
    hook_frames_dir: str | Path,
    output_path: str | Path,
    *,
    ffmpeg: str | Path = "ffmpeg",
    columns: int = 4,
    rows: int = 3,
) -> Path:
    source_pattern = Path(hook_frames_dir) / "hook_%03d.jpg"
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    run_checked(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-framerate",
            "4",
            "-i",
            source_pattern,
            "-vf",
            f"scale=240:-2,tile={columns}x{rows}",
            "-frames:v",
            "1",
            destination,
        ],
        timeout_seconds=10 * 60,
    )
    return destination
