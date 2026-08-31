from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlsplit


REQUIRED_FILES = (
    "source.json",
    "comments.jsonl",
    "words.jsonl",
    "segments.json",
    "scenes.json",
    "visual_inserts.json",
    "keyframes.json",
    "media_probe.json",
)

FORBIDDEN_KEYS = {
    "password",
    "cookie",
    "cookies",
    "authorization",
    "request_headers",
    "storage_state",
    "localstorage",
    "sessionstorage",
}

SENSITIVE_QUERY_KEYS = {
    "access_token",
    "auth",
    "authorization",
    "cookie",
    "session",
    "token",
}


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, int | float | str | None] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "stats": self.stats,
        }


def _load_json(path: Path, result: ValidationResult) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result.errors.append(f"{path.name}: invalid JSON ({exc})")
        return None


def _load_jsonl(path: Path, result: ValidationResult) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        result.errors.append(f"{path.name}: cannot read ({exc})")
        return records
    for index, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            result.errors.append(f"{path.name}:{index}: invalid JSON ({exc})")
            continue
        if not isinstance(value, dict):
            result.errors.append(f"{path.name}:{index}: record must be an object")
            continue
        records.append(value)
    return records


def _walk(value: Any, location: str = "$") -> Iterable[tuple[str, str, Any]]:
    if isinstance(value, dict):
        for key, child in value.items():
            child_location = f"{location}.{key}"
            yield child_location, str(key), child
            yield from _walk(child, child_location)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk(child, f"{location}[{index}]")


def _check_sensitive_values(
    documents: Iterable[tuple[str, Any]], result: ValidationResult
) -> None:
    for document_name, document in documents:
        for location, key, value in _walk(document):
            if key.casefold() in FORBIDDEN_KEYS:
                result.errors.append(f"{document_name}:{location}: forbidden sensitive field")
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                query_keys = {name.casefold() for name, _ in parse_qsl(urlsplit(value).query)}
                if query_keys & SENSITIVE_QUERY_KEYS:
                    result.errors.append(
                        f"{document_name}:{location}: URL contains a sensitive query parameter"
                    )


def _require_non_negative_range(
    record: dict[str, Any],
    label: str,
    result: ValidationResult,
    duration_ms: int | None,
) -> None:
    start = record.get("start_ms")
    end = record.get("end_ms")
    if not isinstance(start, int) or not isinstance(end, int):
        result.errors.append(f"{label}: start_ms and end_ms must be integers")
        return
    if start < 0 or end <= start:
        result.errors.append(f"{label}: invalid time range {start}..{end}")
    if duration_ms is not None and end > duration_ms:
        result.errors.append(f"{label}: end_ms exceeds media duration")


def _check_ordered_ranges(
    records: list[dict[str, Any]],
    label: str,
    result: ValidationResult,
    duration_ms: int | None,
) -> None:
    previous_start = -1
    for index, record in enumerate(records):
        _require_non_negative_range(record, f"{label}[{index}]", result, duration_ms)
        start = record.get("start_ms")
        if isinstance(start, int):
            if start < previous_start:
                result.errors.append(f"{label}[{index}]: records are not ordered")
            previous_start = start


def validate_packet(directory: str | Path) -> ValidationResult:
    packet_dir = Path(directory)
    result = ValidationResult()
    for filename in REQUIRED_FILES:
        if not (packet_dir / filename).is_file():
            result.errors.append(f"missing required file: {filename}")
    if result.errors:
        return result

    source = _load_json(packet_dir / "source.json", result)
    comments = _load_jsonl(packet_dir / "comments.jsonl", result)
    words = _load_jsonl(packet_dir / "words.jsonl", result)
    segments = _load_json(packet_dir / "segments.json", result)
    scenes = _load_json(packet_dir / "scenes.json", result)
    inserts = _load_json(packet_dir / "visual_inserts.json", result)
    keyframes = _load_json(packet_dir / "keyframes.json", result)
    probe = _load_json(packet_dir / "media_probe.json", result)
    if result.errors:
        return result

    documents = (
        ("source.json", source),
        ("comments.jsonl", comments),
        ("words.jsonl", words),
        ("segments.json", segments),
        ("scenes.json", scenes),
        ("visual_inserts.json", inserts),
        ("keyframes.json", keyframes),
        ("media_probe.json", probe),
    )
    _check_sensitive_values(documents, result)

    if not isinstance(source, dict):
        result.errors.append("source.json: root must be an object")
        return result
    for key in ("schema_version", "project_id", "platform", "content_id", "creator_id"):
        if not str(source.get(key, "")).strip():
            result.errors.append(f"source.json: {key} is required")
    if source.get("platform") not in {"douyin", "xiaohongshu", "local_fixture"}:
        result.errors.append("source.json: unsupported platform")

    duration_ms: int | None = None
    if isinstance(probe, dict) and isinstance(probe.get("duration_ms"), int):
        duration_ms = probe["duration_ms"]
        if duration_ms <= 0:
            result.errors.append("media_probe.json: duration_ms must be positive")
    else:
        result.errors.append("media_probe.json: duration_ms is required")

    _check_ordered_ranges(words, "words", result, duration_ms)
    for name, records in (
        ("segments", segments),
        ("scenes", scenes),
        ("visual_inserts", inserts),
    ):
        if not isinstance(records, list) or not all(isinstance(item, dict) for item in records):
            result.errors.append(f"{name}.json: root must be an array of objects")
        else:
            _check_ordered_ranges(records, name, result, duration_ms)

    if not isinstance(keyframes, list) or not all(isinstance(item, dict) for item in keyframes):
        result.errors.append("keyframes.json: root must be an array of objects")
        keyframe_count = 0
    else:
        keyframe_count = len(keyframes)
        for index, record in enumerate(keyframes):
            timestamp = record.get("timestamp_ms")
            if not isinstance(timestamp, int) or timestamp < 0:
                result.errors.append(f"keyframes[{index}]: invalid timestamp_ms")
            elif duration_ms is not None and timestamp > duration_ms:
                result.errors.append(f"keyframes[{index}]: timestamp exceeds duration")
    if keyframe_count < 10:
        result.warnings.append(
            f"only {keyframe_count} synthetic keyframe records; production target is 10–20"
        )

    if not comments:
        result.warnings.append("no comments were supplied; audience conclusions must be omitted")
    if words and words[0].get("start_ms", 0) > 1000:
        result.warnings.append("first recognized word starts after 1 second")

    result.stats = {
        "duration_ms": duration_ms,
        "comment_count": len(comments),
        "word_count": len(words),
        "segment_count": len(segments) if isinstance(segments, list) else 0,
        "scene_count": len(scenes) if isinstance(scenes, list) else 0,
        "visual_insert_count": len(inserts) if isinstance(inserts, list) else 0,
        "keyframe_count": keyframe_count,
    }
    return result
