const endpoint = "http://127.0.0.1:18765/capture";
const downloadEndpoint = "http://127.0.0.1:18765/download-complete";
const statusNode = document.getElementById("status");
const buttons = Array.from(document.querySelectorAll("button"));
const loginStatusEndpoint = "http://127.0.0.1:18765/login-status";

function setStatus(text) {
  statusNode.textContent = text;
}

async function sendToPage(tab, message) {
  try {
    return await chrome.tabs.sendMessage(tab.id, message);
  } catch (error) {
    const detail = String(error?.message || error || "");
    if (!/Receiving end does not exist|Could not establish connection|message channel closed|asynchronous response/i.test(detail)) throw error;
    // An unpacked extension reload does not reinject content scripts into an
    // already-open tab. Inject once and retry so the user need not refresh.
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["content.js"] });
    return await chrome.tabs.sendMessage(tab.id, message);
  }
}

async function reportDownload(captureId, mediaKind, state, filename = "", error = "", downloadId = 0) {
  await fetch(downloadEndpoint, {
    method: "POST",
    credentials: "omit",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      capture_id: captureId,
      download_id: downloadId,
      media_kind: mediaKind,
      state,
      filename,
      error
    })
  });
}

async function capture(captureKind) {
  buttons.forEach((button) => { button.disabled = true; });
    setStatus(captureKind === "creator" ? "正在滚动主页并筛选最近 60 天视频…" : "正在读取当前页面…");
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id) throw new Error("未找到当前标签页。");
    const page = await sendToPage(tab, { type: "workbench_capture", captureKind });
    if (!page?.ok) throw new Error(page?.error || "无法读取当前页面。");
    if (captureKind === "video") {
      const network = await chrome.runtime.sendMessage({ type: "workbench_media_candidates", tabId: tab.id });
      if (network?.ok) {
        page.video_media_urls = [...(network.videoUrls || []), ...(page.video_media_urls || [])]
          .filter((url, index, all) => all.indexOf(url) === index).slice(0, 12);
        page.audio_media_urls = [...(network.audioUrls || []), ...(page.audio_media_urls || [])]
          .filter((url, index, all) => all.indexOf(url) === index).slice(0, 12);
      }
    }
    const videoMediaUrl = captureKind === "video" && Array.isArray(page.video_media_urls) ? page.video_media_urls[0] : "";
    const audioMediaUrl = captureKind === "video" && Array.isArray(page.audio_media_urls) ? page.audio_media_urls[0] : "";
    page.browser_download_available = Boolean(videoMediaUrl);
    page.browser_audio_download_available = Boolean(audioMediaUrl);
    setStatus("正在发送到本地工作台…");
    const response = await fetch(endpoint, {
      method: "POST",
      credentials: "omit",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(page)
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.ok) throw new Error(result.error || "工作台未接受采集请求。");
    if (captureKind === "video" && videoMediaUrl && result.capture_id) {
      setStatus(audioMediaUrl ? "正在由专用 Chrome 下载视频与音频…" : "正在由专用 Chrome 下载视频…");
      for (const [mediaKind, mediaUrl] of [["video", videoMediaUrl], ["audio", audioMediaUrl]]) {
        if (!mediaUrl) continue;
        const started = await chrome.runtime.sendMessage({
          type: "workbench_browser_download",
          captureId: result.capture_id,
          mediaKind,
          mediaUrl,
          pageUrl: page.page_url || tab.url || "https://www.douyin.com/"
        });
        if (!started?.ok) {
          await reportDownload(result.capture_id, mediaKind, "interrupted", "", started?.error || "Chrome 未能启动下载。");
          throw new Error(started?.error || "Chrome 未能启动下载。");
        }
      }
      setStatus("Chrome 正在下载；完成后工作台会自动合并并继续分析。");
      return;
    }
    if (captureKind === "video" && !result.direct_video_url) {
      setStatus("已保存当前页，但未识别到视频详情链接。请打开视频详情页后再采集。");
    } else {
      const count = Array.isArray(page.creator_videos) ? page.creator_videos.length : 0;
      setStatus(captureKind === "video" ? "已加入单条视频采集队列。" : `已保存最近 60 天 Top ${count} 博主采集计划。`);
    }
  } catch (error) {
    setStatus(`采集失败：${error.message}\n请确认工作台正在运行。`);
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

document.getElementById("capture-video").addEventListener("click", () => capture("video"));
document.getElementById("capture-creator").addEventListener("click", () => capture("creator"));

document.getElementById("check-login").addEventListener("click", async () => {
  buttons.forEach((button) => { button.disabled = true; });
  setStatus("正在检查当前页面登录状态…");
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const page = await sendToPage(tab, { type: "workbench_login_status" });
    if (!page?.ok) throw new Error(page?.error || "无法读取当前页面状态。");
    const response = await fetch(loginStatusEndpoint, { method: "POST", credentials: "omit", headers: { "Content-Type": "application/json" }, body: JSON.stringify(page) });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.ok) throw new Error(result.error || "蒸馏未接受登录状态。");
    setStatus(result.status === "logged_in" ? "检测结果：已登录" : result.status === "logged_out" ? "检测结果：未登录" : "检测结果：待确认");
  } catch (error) { setStatus(`检测失败：${error.message}`); }
  finally { buttons.forEach((button) => { button.disabled = false; }); }
});
