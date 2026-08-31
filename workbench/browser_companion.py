from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from .acquisition import identify_platform, is_direct_video_url
from .processes import hidden_process_options


CAPTURE_PORT = 18765
MAX_CAPTURE_BYTES = 96 * 1024
MAX_VISIBLE_TEXT_CHARS = 8_000
MAX_CREATOR_VIDEOS = 80
DOUYIN_MODAL_ID = re.compile(r"^\d{10,25}$")
CAPTURE_ID = re.compile(r"^[a-f0-9-]{16,64}$", re.IGNORECASE)


class CaptureValidationError(ValueError):
    """The browser companion sent an invalid local capture payload."""


@dataclass(frozen=True)
class BrowserCapture:
    capture_kind: str
    platform: str
    page_url: str
    source_url: str
    page_title: str
    video_title: str
    visible_text: str
    captured_at: str
    direct_video_url: bool
    browser_download_available: bool = False
    browser_audio_download_available: bool = False
    creator_videos: tuple[dict[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _safe_text(value: Any, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.replace("\x00", "").strip()[:limit]


def _require_http_url(value: Any, *, label: str) -> str:
    url = _safe_text(value, limit=4_096)
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise CaptureValidationError(f"{label} must be a complete HTTP(S) URL")
    return url


def _normalize_douyin_modal_video_url(*urls: str) -> str:
    """Resolve a current Douyin search-modal URL to its public video URL.

    Douyin's desktop search can keep the browser on ``/jingxuan/search`` while
    the current video is identified by a ``modal_id`` query value.  This uses
    only the visible URL received after the user's explicit click; it does not
    inspect browser sessions or cookies.
    """

    for value in urls:
        parsed = urlsplit(value)
        if identify_platform(value) != "douyin":
            continue
        modal_id = parse_qs(parsed.query).get("modal_id", [""])[0]
        if DOUYIN_MODAL_ID.fullmatch(modal_id):
            return f"https://www.douyin.com/video/{modal_id}"
    return ""


def normalize_browser_capture(payload: Any) -> BrowserCapture:
    if not isinstance(payload, dict):
        raise CaptureValidationError("capture payload must be an object")
    capture_kind = _safe_text(payload.get("capture_kind"), limit=32)
    if capture_kind not in {"video", "creator"}:
        raise CaptureValidationError("capture_kind must be 'video' or 'creator'")
    page_url = _require_http_url(payload.get("page_url"), label="page_url")
    source_url = _require_http_url(payload.get("source_url") or page_url, label="source_url")
    platform = identify_platform(source_url)
    declared_platform = _safe_text(payload.get("platform"), limit=32)
    if declared_platform and declared_platform != platform:
        raise CaptureValidationError("declared platform does not match source_url")
    if capture_kind == "video" and platform == "douyin":
        source_url = _normalize_douyin_modal_video_url(page_url, source_url) or source_url
    creator_videos: list[dict[str, Any]] = []
    if capture_kind == "creator":
        raw_videos = payload.get("creator_videos", [])
        if not isinstance(raw_videos, list):
            raise CaptureValidationError("creator_videos must be an array")
        seen_urls: set[str] = set()
        for raw_video in raw_videos[:MAX_CREATOR_VIDEOS]:
            if not isinstance(raw_video, dict):
                continue
            video_url = _require_http_url(raw_video.get("url"), label="creator video url")
            if identify_platform(video_url) != platform or not is_direct_video_url(video_url):
                continue
            if video_url in seen_urls:
                continue
            seen_urls.add(video_url)
            try:
                metric_value = max(0.0, float(raw_video.get("metric_value", 0)))
                published_ts = max(0, int(raw_video.get("published_ts", 0)))
            except (TypeError, ValueError):
                continue
            creator_videos.append(
                {
                    "url": video_url,
                    "title": _safe_text(raw_video.get("title"), limit=512),
                    "published_at": _safe_text(raw_video.get("published_at"), limit=64),
                    "published_ts": published_ts,
                    "metric_label": _safe_text(raw_video.get("metric_label"), limit=64),
                    "metric_value": metric_value,
                }
            )
        creator_videos.sort(
            key=lambda item: (item["metric_value"], item["published_ts"]), reverse=True
        )
    return BrowserCapture(
        capture_kind=capture_kind,
        platform=platform,
        page_url=page_url,
        source_url=source_url,
        page_title=_safe_text(payload.get("page_title"), limit=512),
        video_title=_safe_text(payload.get("video_title"), limit=512),
        visible_text=_safe_text(payload.get("visible_text"), limit=MAX_VISIBLE_TEXT_CHARS),
        captured_at=_safe_text(payload.get("captured_at"), limit=64),
        direct_video_url=(capture_kind == "video" and is_direct_video_url(source_url)),
        browser_download_available=(capture_kind == "video" and bool(payload.get("browser_download_available"))),
        browser_audio_download_available=(
            capture_kind == "video" and bool(payload.get("browser_audio_download_available"))
        ),
        creator_videos=tuple(creator_videos[:15]),
    )


@dataclass(frozen=True)
class BrowserNativeDownload:
    capture_id: str
    download_id: int
    media_kind: str
    state: str
    filename: str
    error: str = ""


@dataclass(frozen=True)
class BrowserLoginStatus:
    platform: str
    status: str
    page_url: str
    checked_at: str
    indicators: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_browser_login_status(payload: Any) -> BrowserLoginStatus:
    if not isinstance(payload, dict):
        raise CaptureValidationError("login status payload must be an object")
    platform = _safe_text(payload.get("platform"), limit=32)
    if platform not in {"douyin", "xiaohongshu"}:
        raise CaptureValidationError("invalid login status platform")
    status = _safe_text(payload.get("status"), limit=16)
    if status not in {"logged_in", "logged_out", "unknown"}:
        raise CaptureValidationError("invalid login status")
    page_url = _require_http_url(payload.get("page_url"), label="page_url")
    indicators = payload.get("indicators", [])
    if not isinstance(indicators, list):
        indicators = []
    return BrowserLoginStatus(
        platform=platform,
        status=status,
        page_url=page_url,
        checked_at=_safe_text(payload.get("checked_at"), limit=64),
        indicators=tuple(_safe_text(item, limit=120) for item in indicators[:8] if _safe_text(item, limit=120)),
    )


def normalize_browser_native_download(payload: Any) -> BrowserNativeDownload:
    if not isinstance(payload, dict):
        raise CaptureValidationError("browser download payload must be an object")
    capture_id = _safe_text(payload.get("capture_id"), limit=128)
    if not CAPTURE_ID.fullmatch(capture_id):
        raise CaptureValidationError("invalid capture_id")
    try:
        download_id = int(payload.get("download_id"))
    except (TypeError, ValueError) as exc:
        raise CaptureValidationError("invalid download_id") from exc
    if download_id < 0:
        raise CaptureValidationError("invalid download_id")
    media_kind = _safe_text(payload.get("media_kind"), limit=16)
    if media_kind not in {"video", "audio"}:
        raise CaptureValidationError("invalid browser media_kind")
    state = _safe_text(payload.get("state"), limit=32)
    if state not in {"complete", "interrupted"}:
        raise CaptureValidationError("invalid browser download state")
    filename = _safe_text(payload.get("filename"), limit=4_096)
    if state == "complete":
        normalized = filename.replace("\\", "/")
        extensions = {"mp4"} if media_kind == "video" else {"m4a", "mp4"}
        expected = [
            f"ShortVideoWorkbench/{capture_id}-{media_kind}.{extension}"
            for extension in extensions
        ]
        if not any(normalized.lower().endswith(value.lower()) for value in expected):
            raise CaptureValidationError("browser download filename is outside the workbench staging folder")
    return BrowserNativeDownload(
        capture_id=capture_id,
        download_id=download_id,
        media_kind=media_kind,
        state=state,
        filename=filename,
        error=_safe_text(payload.get("error"), limit=512),
    )


class BrowserCaptureReceiver:
    """A loopback-only endpoint used by the explicit-click Chrome companion."""

    def __init__(
        self,
        on_capture: Callable[[BrowserCapture, str], None],
        on_download: Callable[[BrowserNativeDownload], None] | None = None,
        on_login_status: Callable[[BrowserLoginStatus], None] | None = None,
        *,
        port: int = CAPTURE_PORT,
    ) -> None:
        self._on_capture = on_capture
        self._on_download = on_download
        self._on_login_status = on_login_status
        self._port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._latest_login_status: dict[str, BrowserLoginStatus] = {}

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int:
        return self._port

    def start(self) -> None:
        if self._server is not None:
            return
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "ShortVideoWorkbenchCapture/1.0"

            def log_message(self, _format: str, *_args: object) -> None:
                return

            def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                origin = self.headers.get("Origin", "")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                if origin.startswith("chrome-extension://"):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.end_headers()
                self.wfile.write(encoded)

            def do_OPTIONS(self) -> None:  # noqa: N802
                origin = self.headers.get("Origin", "")
                if not origin.startswith("chrome-extension://"):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "extension origin required"})
                    return
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Vary", "Origin")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                if parsed.path == "/login-check":
                    platform = parse_qs(parsed.query).get("platform", [""])[0]
                    if platform not in {"douyin", "xiaohongshu"}:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid platform"})
                        return
                    encoded = (
                        "<!doctype html><meta charset='utf-8'><title>蒸馏登录检测</title>"
                        "<p>蒸馏正在通过浏览器扩展检测当前登录状态，此页面会自动关闭。</p>"
                    ).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                if parsed.path == "/login-status/latest":
                    platform = parse_qs(parsed.query).get("platform", [""])[0]
                    latest = owner._latest_login_status.get(platform)
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "result": latest.as_dict() if latest is not None else None},
                    )
                    return
                if parsed.path != "/health":
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "kind": "browser_capture_receiver"})

            def _require_extension_origin(self) -> bool:
                origin = self.headers.get("Origin", "")
                if not origin.startswith("chrome-extension://"):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "extension origin required"})
                    return False
                return True

            def _read_payload(self) -> Any:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = 0
                if length <= 0 or length > MAX_CAPTURE_BYTES:
                    raise CaptureValidationError("invalid payload size")
                try:
                    return json.loads(self.rfile.read(length).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise CaptureValidationError(str(exc)) from exc

            def do_POST(self) -> None:  # noqa: N802
                if self.path not in {"/capture", "/download-complete", "/login-status"}:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False})
                    return
                if not self._require_extension_origin():
                    return
                try:
                    payload = self._read_payload()
                    if self.path == "/capture":
                        capture = normalize_browser_capture(payload)
                    elif self.path == "/download-complete":
                        download = normalize_browser_native_download(payload)
                    else:
                        login_status = normalize_browser_login_status(payload)
                except CaptureValidationError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                if self.path == "/capture":
                    capture_id = str(uuid.uuid4())
                    owner._on_capture(capture, capture_id)
                    self._send_json(
                        HTTPStatus.ACCEPTED,
                        {
                            "ok": True,
                            "capture_id": capture_id,
                            "capture_kind": capture.capture_kind,
                            "direct_video_url": capture.direct_video_url,
                            "browser_download_available": capture.browser_download_available,
                            "browser_audio_download_available": capture.browser_audio_download_available,
                        },
                    )
                    return
                if self.path == "/login-status":
                    owner._latest_login_status[login_status.platform] = login_status
                    if owner._on_login_status is not None:
                        owner._on_login_status(login_status)
                    self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "platform": login_status.platform, "status": login_status.status})
                    return
                if owner._on_download is not None:
                    owner._on_download(download)
                self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "capture_id": download.capture_id})

        self._server = ThreadingHTTPServer(("127.0.0.1", self._port), Handler)
        self._port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        self._server = None
        self._thread = None


@dataclass(frozen=True)
class BrowserLaunch:
    platform: str
    executable: Path
    profile_dir: Path
    extension_dir: Path
    command: list[str]


def find_chrome_executable() -> Path:
    configured = os.environ.get("SHORT_VIDEO_WORKBENCH_CHROME", "").strip()
    candidates: list[Path] = [Path(configured)] if configured else []
    if os.name == "nt":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
        )
    elif sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
                Path.home() / "Applications/Chromium.app/Contents/MacOS/Chromium",
            ]
        )
    else:
        for name in ("google-chrome", "chrome", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
    found_candidate = next((candidate for candidate in candidates if candidate.is_file()), None)
    if found_candidate is None:
        raise FileNotFoundError(
            "未找到 Google Chrome。可安装 Chrome，或设置 SHORT_VIDEO_WORKBENCH_CHROME 指向 Chrome 可执行文件。"
        )
    return found_candidate


def build_browser_launch(
    *,
    storage_root: str | Path,
    extension_dir: str | Path,
    platform: str,
    chrome_executable: str | Path | None = None,
) -> BrowserLaunch:
    if platform not in {"douyin", "xiaohongshu"}:
        raise ValueError("platform must be 'douyin' or 'xiaohongshu'")
    extension = Path(extension_dir).resolve()
    if not (extension / "manifest.json").is_file():
        raise FileNotFoundError(f"浏览器采集助手缺少 manifest.json：{extension}")
    executable = Path(chrome_executable).resolve() if chrome_executable else find_chrome_executable()
    if not executable.is_file():
        raise FileNotFoundError(f"未找到 Chrome：{executable}")
    profile_dir = Path(storage_root) / "browser-profile" / platform
    profile_dir.mkdir(parents=True, exist_ok=True)
    start_url = "https://www.douyin.com/" if platform == "douyin" else "https://www.xiaohongshu.com/"
    chrome_args = [
        f"--user-data-dir={profile_dir}",
        f"--load-extension={extension}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--new-window",
        start_url,
    ]
    # Launch the binary directly on macOS.  ``open -n`` can hand the request
    # to an already-running Chrome session and silently discard new profile /
    # extension flags, which makes the UI buttons appear to do nothing.
    command = [str(executable), *chrome_args]
    return BrowserLaunch(
        platform=platform,
        executable=executable,
        profile_dir=profile_dir,
        extension_dir=extension,
        command=command,
    )


def launch_dedicated_browser(**kwargs: Any) -> BrowserLaunch:
    launch = build_browser_launch(**kwargs)
    # Chrome reuses an existing process for the same profile and silently
    # discards new extension flags. Restart only this isolated project profile
    # so the extension on disk is actually reloaded.
    profile_flag = f"--user-data-dir={launch.profile_dir}"
    try:
        subprocess.run(["pkill", "-TERM", "-f", "--", profile_flag], check=False, capture_output=True)
        for _ in range(20):
            still_running = subprocess.run(["pgrep", "-f", "--", profile_flag], check=False, capture_output=True)
            if still_running.returncode != 0:
                break
            time.sleep(0.15)
    except OSError:
        pass
    subprocess.Popen(launch.command, close_fds=(os.name != "nt"))
    return launch


def launch_login_status_check(**kwargs: Any) -> BrowserLaunch:
    """Ask the loaded project extension to inspect the latest platform tab."""
    launch = build_browser_launch(**kwargs)
    profile_flag = f"--user-data-dir={launch.profile_dir}"
    running = subprocess.run(
        ["pgrep", "-f", "--", profile_flag],
        check=False,
        capture_output=True,
        **hidden_process_options(),
    ).returncode == 0
    if not running:
        subprocess.Popen(launch.command, close_fds=(os.name != "nt"), **hidden_process_options())
        time.sleep(1.5)
    check_url = f"http://127.0.0.1:{CAPTURE_PORT}/login-check?platform={launch.platform}"
    command = [
        str(launch.executable),
        profile_flag,
        f"--load-extension={launch.extension_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-tab",
        check_url,
    ]
    subprocess.Popen(command, close_fds=(os.name != "nt"), **hidden_process_options())
    return launch
