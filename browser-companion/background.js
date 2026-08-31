const completionEndpoint = "http://127.0.0.1:18765/download-complete";
const loginStatusEndpoint = "http://127.0.0.1:18765/login-status";
const pendingDownloads = new Map();
const recentMediaByTab = new Map();
const loginCheckTabs = new Set();

function platformForUrl(value) {
  try {
    const host = new URL(String(value || "")).hostname.toLowerCase();
    if (host === "douyin.com" || host.endsWith(".douyin.com") || host === "iesdouyin.com" || host.endsWith(".iesdouyin.com")) return "douyin";
    if (host === "xiaohongshu.com" || host.endsWith(".xiaohongshu.com") || host === "xhslink.com" || host.endsWith(".xhslink.com")) return "xiaohongshu";
  } catch (_) {}
  return "";
}

async function sendLoginStatusToPage(tabId, platform) {
  try {
    return await chrome.tabs.sendMessage(tabId, { type: "workbench_login_status" });
  } catch (error) {
    const detail = String(error?.message || error || "");
    if (!/Receiving end does not exist|Could not establish connection|message channel closed|asynchronous response/i.test(detail)) throw error;
    const injected = await chrome.scripting.executeScript({
      target: { tabId },
      func: (targetPlatform) => {
        const body = (document.body?.innerText || "").replace(/\s+/g, " ").trim();
        const indicators = [];
        const selectors = targetPlatform === "douyin"
          ? ['[data-e2e*="avatar"]', '[data-e2e*="user"]', 'a[href*="/user/"]', '[class*="avatar"]']
          : ['a[href*="/user/profile"]', '[class*="avatar"]', '[class*="user"]'];
        if (selectors.some((selector) => document.querySelector(selector))) indicators.push("检测到用户头像或个人入口");
        const signedOut = targetPlatform === "douyin"
          ? /登录|手机号登录|扫码登录/.test(body.slice(0, 3000))
          : /登录|注册/.test(body.slice(0, 3000));
        const signedIn = /退出登录|个人主页|我的主页|消息|通知/.test(body);
        if (signedIn) indicators.push("页面出现登录后入口");
        if (signedOut) indicators.push("页面出现登录入口");
        return {
          ok: true,
          platform: targetPlatform,
          status: signedIn && !signedOut ? "logged_in" : signedOut && !signedIn ? "logged_out" : "unknown",
          page_url: window.location.href,
          checked_at: new Date().toISOString(),
          indicators,
        };
      },
      args: [platform],
    });
    const result = injected?.[0]?.result;
    if (!result?.ok) throw new Error("页面脚本没有返回登录状态。");
    return result;
  }
}

async function postLoginStatus(payload) {
  const response = await fetch(loginStatusEndpoint, {
    method: "POST",
    credentials: "omit",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error("蒸馏未接受登录检测结果。");
}

async function handleLoginCheck(requestTabId, platform) {
  if (loginCheckTabs.has(requestTabId)) return;
  loginCheckTabs.add(requestTabId);
  try {
    const tabs = await chrome.tabs.query({});
    const candidates = tabs
      .filter((tab) => tab.id !== requestTabId && platformForUrl(tab.url) === platform)
      .sort((a, b) => Number(b.lastAccessed || 0) - Number(a.lastAccessed || 0));
    const target = candidates[0];
    if (!target?.id) {
      await postLoginStatus({
        platform,
        status: "unknown",
        page_url: platform === "douyin" ? "https://www.douyin.com/" : "https://www.xiaohongshu.com/",
        checked_at: new Date().toISOString(),
        indicators: ["未找到已打开的平台页面"],
      });
      return;
    }
    const result = await sendLoginStatusToPage(target.id, platform);
    if (!result?.ok) throw new Error(result?.error || "页面未返回登录状态。");
    await postLoginStatus(result);
  } catch (error) {
    await postLoginStatus({
      platform,
      status: "unknown",
      page_url: platform === "douyin" ? "https://www.douyin.com/" : "https://www.xiaohongshu.com/",
      checked_at: new Date().toISOString(),
      indicators: [String(error?.message || error || "检测失败").slice(0, 120)],
    }).catch(() => {});
  } finally {
    loginCheckTabs.delete(requestTabId);
    chrome.tabs.remove(requestTabId).catch(() => {});
  }
}

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  const value = String(changeInfo.url || tab?.url || "");
  let parsed;
  try { parsed = new URL(value); } catch (_) { return; }
  if (parsed.origin !== "http://127.0.0.1:18765" || parsed.pathname !== "/login-check") return;
  const platform = parsed.searchParams.get("platform");
  if (!['douyin', 'xiaohongshu'].includes(platform)) return;
  handleLoginCheck(tabId, platform);
});

function mediaKindFromUrl(url) {
  let parsed;
  try {
    parsed = new URL(String(url || ""));
  } catch (_) {
    return "";
  }
  if (!/^https?:$/.test(parsed.protocol)) return "";
  const host = parsed.hostname.toLowerCase();
  const path = parsed.pathname.toLowerCase();
  const value = `${host}${path}${parsed.search}`.toLowerCase();
  const knownMediaHost = /(?:^|\.)(?:[^.]*douyinvod\.com|[^.]*douyincdn\.com|[^.]*ibytedtos\.com|[^.]*bytecdn\.cn|[^.]*bytecdn\.com|[^.]*amemv\.com|[^.]*snssdk\.com)$/.test(host);
  const explicitMediaPath = /\.(?:mp4|m4s|m3u8|m4a|mp3|aac)$/.test(path)
    || /\/video\/tos\/|\/audio\/tos\/|\/aweme\/v1\/play\//.test(path);
  if (!knownMediaHost && !explicitMediaPath) return "";
  // Ordinary /aweme/ JSON APIs (danmaku, settings, comments, etc.) are not
  // downloadable media. Treat only the dedicated play endpoint as media.
  if (/(?:^|\.)douyin\.com$/.test(host) && !/\/aweme\/v1\/play\//.test(path)) return "";
  if (/(?:audio|music|sound|\.m4a$|\.mp3$|\.aac$|\/audio(?:\/|$)|audio_id=|mime_type=audio)/.test(value)) return "audio";
  return "video";
}

chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    const kind = mediaKindFromUrl(details.url);
    if (!kind || !Number.isInteger(details.tabId) || details.tabId < 0) return;
    const list = recentMediaByTab.get(details.tabId) || [];
    list.push({ kind, url: details.url, timestamp: Date.now() });
    recentMediaByTab.set(details.tabId, list.slice(-30));
  },
  // Keep the request filter broad because Douyin rotates CDN hostnames. The
  // mediaKindFromUrl predicate above still rejects normal page/API traffic.
  { urls: ["https://*/*"] }
);

chrome.tabs.onRemoved.addListener((tabId) => recentMediaByTab.delete(tabId));

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type !== "workbench_media_candidates") return;
  const tabId = Number(message.tabId);
  const list = Number.isInteger(tabId) ? (recentMediaByTab.get(tabId) || []) : [];
  const result = { videoUrls: [], audioUrls: [] };
  const cutoff = Date.now() - 5 * 60 * 1000;
  for (const item of [...list].reverse()) {
    if (item.timestamp < cutoff) continue;
    const key = item.kind === "audio" ? "audioUrls" : "videoUrls";
    if (!result[key].includes(item.url)) result[key].push(item.url);
  }
  sendResponse({ ok: true, ...result });
  return true;
});

function downloadIdentityFromFilename(filename) {
  const normalized = String(filename || "").replaceAll("\\", "/");
  const match = normalized.match(/(?:^|\/)ShortVideoWorkbench\/([a-f0-9-]{16,64})-(video|audio)\.(mp4|m4a|html|htm|json|txt)$/i);
  return match ? { captureId: match[1], mediaKind: match[2].toLowerCase() } : null;
}

async function reportCompletion({ captureId, downloadId, mediaKind, state, filename = "", error = "" }) {
  const response = await fetch(completionEndpoint, {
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
  if (!response.ok) throw new Error("工作台未接受浏览器下载结果。");
}

async function verifyMediaResponse(mediaUrl, mediaKind) {
  // Do not HEAD signed Douyin CDN URLs. Their signature may be valid for the
  // browser download but rejected for a service-worker preflight (403).
  // Chrome performs the real request; the local workbench validates the
  // resulting file with ffprobe before archiving it.
  const parsed = new URL(mediaUrl);
  if (/\/jingxuan|\/search|\/video\/\d/.test(parsed.pathname)) {
    throw new Error(`${mediaKind === "video" ? "视频" : "音频"}地址仍然是抖音网页，不是媒体地址。`);
  }
  return true;
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type !== "workbench_browser_download") return;
  (async () => {
    const captureId = String(message.captureId || "");
    const mediaKind = String(message.mediaKind || "");
    const mediaUrl = String(message.mediaUrl || "");
    const pageUrl = String(message.pageUrl || "");
    if (!/^[a-f0-9-]{16,64}$/i.test(captureId) || !["video", "audio"].includes(mediaKind) || !/^https?:/i.test(mediaUrl)) {
      throw new Error("浏览器下载参数无效。");
    }
    await verifyMediaResponse(mediaUrl, mediaKind);
    const downloadId = await chrome.downloads.download({
      url: mediaUrl,
      filename: `ShortVideoWorkbench/${captureId}-${mediaKind}.${mediaKind === "video" ? "mp4" : "m4a"}`,
      conflictAction: "overwrite",
      saveAs: false
    });
    pendingDownloads.set(downloadId, { captureId, mediaKind });
    sendResponse({ ok: true, downloadId });
  })().catch((error) => sendResponse({ ok: false, error: error.message || String(error) }));
  return true;
});

chrome.downloads.onChanged.addListener(async (delta) => {
  const state = delta.state?.current;
  if (state !== "complete" && state !== "interrupted") return;
  try {
    const [item] = await chrome.downloads.search({ id: delta.id });
    const identity = pendingDownloads.get(delta.id) || downloadIdentityFromFilename(item?.filename);
    if (!identity) return;
    const extension = String(item?.filename || "").split(".").pop()?.toLowerCase() || "";
    const expectedExtensions = identity.mediaKind === "video" ? ["mp4"] : ["m4a", "mp4"];
    const isMediaFile = expectedExtensions.includes(extension);
    await reportCompletion({
      captureId: identity.captureId,
      downloadId: delta.id,
      mediaKind: identity.mediaKind,
      state: state === "complete" && !isMediaFile ? "interrupted" : state,
      filename: item?.filename || "",
      error: delta.error?.current || (!isMediaFile ? "浏览器下载结果不是媒体文件，已拒绝归档。" : "")
    });
    pendingDownloads.delete(delta.id);
  } catch (_) {
    // The workbench UI keeps a waiting task. It will expose a retryable state
    // instead of attempting to read browser cookies or retry silently.
  }
});
