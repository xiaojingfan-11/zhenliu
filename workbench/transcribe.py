from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .runner import run_checked


def build_whisper_command(
    *,
    whisper_cli: str | Path,
    model_path: str | Path,
    audio_path: str | Path,
    output_prefix: str | Path,
    language: str = "zh",
    threads: int = 4,
    dtw_model: str | None = "small",
    use_gpu: bool = True,
) -> list[str | Path]:
    if threads <= 0:
        raise ValueError("threads must be positive")
    command: list[str | Path] = [
        whisper_cli,
        "-m",
        model_path,
        "-f",
        audio_path,
        "-l",
        language,
        "-t",
        str(threads),
        "-ojf",
        "-osrt",
        "-otxt",
        "-of",
        output_prefix,
        "-np",
    ]
    if dtw_model:
        command.extend(["-dtw", dtw_model])
    if not use_gpu:
        command.append("-ng")
    return command


def run_whisper(
    *,
    whisper_cli: str | Path,
    model_path: str | Path,
    audio_path: str | Path,
    output_prefix: str | Path,
    language: str = "zh",
    threads: int = 4,
    dtw_model: str | None = "small",
    use_gpu: bool = True,
) -> Path:
    prefix = Path(output_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    command = build_whisper_command(
        whisper_cli=whisper_cli,
        model_path=model_path,
        audio_path=audio_path,
        output_prefix=prefix,
        language=language,
        threads=threads,
        dtw_model=dtw_model,
        use_gpu=use_gpu,
    )
    run_checked(command, timeout_seconds=12 * 60 * 60)
    output_json = Path(f"{prefix}.json")
    if not output_json.is_file():
        raise FileNotFoundError(f"whisper.cpp did not create {output_json}")
    return output_json


def _offsets(record: dict[str, Any]) -> tuple[int, int] | None:
    offsets = record.get("offsets")
    if not isinstance(offsets, dict):
        return None
    start = offsets.get("from")
    end = offsets.get("to")
    if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end <= start:
        return None
    return start, end


def _probability(value: object) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    probability = float(value)
    return probability if 0 <= probability <= 1 else None


def normalize_whisper_payload(
    payload: dict[str, Any],
    *,
    review_threshold: float = 0.50,
    force_review_before_ms: int = 3000,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    transcription = payload.get("transcription")
    if not isinstance(transcription, list):
        raise ValueError("whisper.cpp JSON is missing transcription[]")

    words: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    missing_token_timestamps = 0
    for raw_segment in transcription:
        if not isinstance(raw_segment, dict):
            continue
        segment_range = _offsets(raw_segment)
        if segment_range is None:
            continue
        segment_start, segment_end = segment_range
        raw_tokens = raw_segment.get("tokens")
        tokens = raw_tokens if isinstance(raw_tokens, list) else []
        token_probabilities: list[float] = []
        segment_missing_timestamp = False
        for raw_token in tokens:
            if not isinstance(raw_token, dict):
                continue
            text = str(raw_token.get("text", "")).strip()
            if not text:
                continue
            token_range = _offsets(raw_token)
            probability = _probability(raw_token.get("p"))
            if token_range is None:
                missing_token_timestamps += 1
                segment_missing_timestamp = True
                continue
            start_ms, end_ms = token_range
            if probability is not None:
                token_probabilities.append(probability)
            needs_review = (
                start_ms < force_review_before_ms
                or probability is None
                or probability < review_threshold
            )
            words.append(
                {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "text": text,
                    "confidence": probability,
                    "needs_review": needs_review,
                }
            )

        segment_confidence = (
            round(sum(token_probabilities) / len(token_probabilities), 6)
            if token_probabilities
            else None
        )
        segments.append(
            {
                "start_ms": segment_start,
                "end_ms": segment_end,
                "text": str(raw_segment.get("text", "")).strip(),
                "confidence": segment_confidence,
                "needs_review": (
                    segment_start < force_review_before_ms
                    or segment_confidence is None
                    or segment_confidence < review_threshold
                    or segment_missing_timestamp
                ),
            }
        )

    words.sort(key=lambda item: (item["start_ms"], item["end_ms"]))
    segments.sort(key=lambda item: (item["start_ms"], item["end_ms"]))
    metadata = {
        "schema_version": "1.0",
        "engine": "whisper.cpp",
        "model": payload.get("model"),
        "params": payload.get("params"),
        "result": payload.get("result"),
        "word_unit": "whisper_token",
        "timestamps_are_approximate": True,
        "force_review_before_ms": force_review_before_ms,
        "review_threshold": review_threshold,
        "missing_token_timestamps": missing_token_timestamps,
        "word_count": len(words),
        "segment_count": len(segments),
    }
    return words, segments, metadata


def normalize_whisper_json(
    source_path: str | Path,
    output_dir: str | Path,
    *,
    review_threshold: float = 0.50,
) -> dict[str, Any]:
    source = Path(source_path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    words, segments, metadata = normalize_whisper_payload(
        payload,
        review_threshold=review_threshold,
    )
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    (target / "words.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in words),
        encoding="utf-8",
    )
    (target / "segments.json").write_text(
        json.dumps(segments, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (target / "transcription_meta.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (target / "transcript.txt").write_text(
        "\n".join(item["text"] for item in segments) + "\n",
        encoding="utf-8",
    )
    return metadata
