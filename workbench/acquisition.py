from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .processes import hidden_process_options


VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv"}


class LinkValidationError(ValueError):
    """The pasted source link is not a supported public-video link."""


class DownloadError(RuntimeError):
    """yt-dlp could not acquire a video without credential access."""


@dataclass(frozen=True)
class AcquiredVideo:
    platform: str
    source_url: str
    video_path: Path
    metadata_path: Path | None


def identify_platform(source_url: str) -> str:
    parsed = urlsplit(source_url.strip())
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not hostname:
        raise LinkValidationError("请输入完整的 http 或 https 视频链接。")
    if hostname == "douyin.com" or hostname.endswith(".douyin.com") or hostname.endswith("iesdouyin.com"):
        return "douyin"
    if hostname == "xiaohongshu.com" or hostname.endswith(".xiaohongshu.com") or hostname.endswith("xhslink.com"):
        return "xiaohongshu"
    raise LinkValidationError("当前仅支持抖音或小红书链接。")


def is_direct_video_url(source_url: str) -> bool:
    """Return whether a link has the shape of one share/detail video URL.

    This avoids queueing a search result, homepage, or modal URL as if it were
    a downloadable single video. Platform-specific download support remains a
    runtime concern and is not implied by this lightweight shape check.
    """

    platform = identify_platform(source_url)
    parsed = urlsplit(source_url.strip())
    hostname = (parsed.hostname or "").lower()
    path = parsed.path.lower()
    if platform == "douyin":
        return hostname == "v.douyin.com" or "/video/" in path
    return hostname.endswith("xhslink.com") or "/explore/" in path or "/discovery/item/" in path


def discover_ytdlp() -> Path:
    executable = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if not executable:
        homebrew = Path("/opt/homebrew/bin/yt-dlp")
        executable = str(homebrew) if homebrew.is_file() else None
    if not executable:
        raise FileNotFoundError("未找到 yt-dlp。请先确认 yt-dlp 已加入当前用户 PATH。")
    return Path(executable)


def build_ytdlp_command(
    *,
    yt_dlp: str | Path,
    source_url: str,
    destination: str | Path,
    ffmpeg_directory: str | Path,
) -> list[str]:
    """Build a credential-free, single-video acquisition command.

    ``--ignore-config`` prevents a global yt-dlp config from silently enabling
    cookies or browser-cookie import. No cookies, browser profile, headers or
    storage-state arguments are present in this command.
    """

    identify_platform(source_url)
    return [
        str(yt_dlp),
        "--ignore-config",
        "--no-playlist",
        "--write-info-json",
        "--no-write-thumbnail",
        "--no-write-subs",
        "--windows-filenames",
        "--restrict-filenames",
        "--format",
        "bv*+ba/b",
        "--merge-output-format",
        "mp4",
        "--ffmpeg-location",
        str(Path(ffmpeg_directory)),
        "--paths",
        str(Path(destination)),
        "--output",
        "%(id)s.%(ext)s",
        "--print",
        "after_move:filepath",
        source_url.strip(),
    ]


def _find_downloaded_video(destination: Path, stdout: str) -> Path | None:
    printed_paths = [Path(line.strip()) for line in stdout.splitlines() if line.strip()]
    for path in reversed(printed_paths):
        if path.suffix.lower() in VIDEO_SUFFIXES and path.is_file():
            return path
    candidates = sorted(
        path
        for path in destination.rglob("*")
        if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES and not path.name.endswith(".part")
    )
    return candidates[0] if len(candidates) == 1 else None


def download_public_video(
    *,
    source_url: str,
    destination: str | Path,
    ffmpeg_directory: str | Path,
    yt_dlp: str | Path | None = None,
    timeout_seconds: int = 30 * 60,
) -> AcquiredVideo:
    """Download one public/authorized video without accessing browser credentials."""

    platform = identify_platform(source_url)
    target = Path(destination)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"下载目录必须为空：{target}")
    target.mkdir(parents=True, exist_ok=True)
    command = build_ytdlp_command(
        yt_dlp=yt_dlp or discover_ytdlp(),
        source_url=source_url,
        destination=target,
        ffmpeg_directory=ffmpeg_directory,
    )
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
            **hidden_process_options(),
        )
    except subprocess.TimeoutExpired as exc:
        raise DownloadError("下载超过 30 分钟已停止；请检查网络或换一条测试视频。") from exc

    if completed.returncode != 0:
        raise DownloadError(
            "yt-dlp 未能下载此链接。工作台没有读取 Cookie 或浏览器登录态；"
            "请换一条公开可访问的视频，或稍后重试。"
        )
    video = _find_downloaded_video(target, completed.stdout)
    if video is None:
        raise DownloadError("下载命令完成，但未找到可用于分析的视频文件。")
    metadata = video.with_suffix(".info.json")
    metadata_path = metadata if metadata.is_file() else None
    acquisition = {
        "schema_version": "1.0",
        "kind": "credential_free_single_video_acquisition",
        "platform": platform,
        "source_url": source_url.strip(),
        "video": video.name,
        "metadata": metadata_path.name if metadata_path else None,
        "credential_access": "none",
        "browser_cookie_access": "none",
        "acquired_at": datetime.now(timezone.utc).isoformat(),
    }
    (target / "acquisition.json").write_text(
        json.dumps(acquisition, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return AcquiredVideo(
        platform=platform,
        source_url=source_url.strip(),
        video_path=video,
        metadata_path=metadata_path,
    )
