from __future__ import annotations

from pathlib import Path
from typing import Any


class SceneDetectionUnavailable(RuntimeError):
    """Raised when PySceneDetect is not installed in the active environment."""


def average_shot_duration_ms(scenes: list[dict[str, Any]]) -> float | None:
    durations = [
        item["end_ms"] - item["start_ms"]
        for item in scenes
        if isinstance(item.get("start_ms"), int)
        and isinstance(item.get("end_ms"), int)
        and item["end_ms"] > item["start_ms"]
    ]
    return round(sum(durations) / len(durations), 3) if durations else None


def detect_scenes(
    video_path: str | Path,
    *,
    adaptive_threshold: float = 3.0,
    min_scene_len_frames: int = 15,
) -> list[dict[str, Any]]:
    try:
        from scenedetect import SceneManager, open_video
        from scenedetect.detectors import AdaptiveDetector
    except ImportError as exc:
        raise SceneDetectionUnavailable(
            "PySceneDetect is not installed; run the Windows stage 0B setup first"
        ) from exc

    video = open_video(str(video_path))
    manager = SceneManager()
    manager.add_detector(
        AdaptiveDetector(
            adaptive_threshold=adaptive_threshold,
            min_scene_len=min_scene_len_frames,
        )
    )
    manager.detect_scenes(video=video, show_progress=False)
    boundaries = manager.get_scene_list(start_in_scene=True)
    records: list[dict[str, Any]] = []
    for start, end in boundaries:
        start_ms = int(round(start.get_seconds() * 1000))
        end_ms = int(round(end.get_seconds() * 1000))
        if end_ms <= start_ms:
            continue
        records.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "scene_type": "other",
                "confidence": None,
                "detection_method": "pyscenedetect_adaptive",
            }
        )
    return records
