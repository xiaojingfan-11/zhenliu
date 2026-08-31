(() => {
  const supportedPlatform = () => {
    const host = window.location.hostname.toLowerCase();
    if (host === "douyin.com" || host.endsWith(".douyin.com") || host.endsWith("iesdouyin.com")) return "douyin";
    if (host === "xiaohongshu.com" || host.endsWith(".xiaohongshu.com") || host.endsWith("xhslink.com")) return "xiaohongshu";
    return "";
  };

  const absoluteUrl = (value) => {
    try { return new URL(value, window.location.href).href; } catch (_) { return ""; }
  };

  const isDirectVideoUrl = (value, platform) => {
    try {
      const parsed = new URL(value);
      const host = parsed.hostname.toLowerCase();
      const path = parsed.pathname.toLowerCase();
      if (platform === "douyin") return host === "v.douyin.com" || path.includes("/video/");
      return host.endsWith("xhslink.com") || path.includes("/explore/") || path.includes("/discovery/item/");
    } catch (_) { return false; }
  };

  const modalVideoUrl = (platform) => {
    if (platform !== "douyin") return "";
    try {
      const modalId = new URL(window.location.href).searchParams.get("modal_id") || "";
      return /^\d{10,25}$/.test(modalId) ? `https://www.douyin.com/video/${modalId}` : "";
    } catch (_) { return ""; }
  };

  const activeVideoElement = () => {
    const visibleArea = (element) => {
      const rect = element.getBoundingClientRect();
      const width = Math.max(0, Math.min(rect.right, window.innerWidth) - Math.max(rect.left, 0));
      const height = Math.max(0, Math.min(rect.bottom, window.innerHeight) - Math.max(rect.top, 0));
      return width * height;
    };
    const videos = [...document.querySelectorAll("video")]
      .filter((video) => video.currentSrc || video.src || video.getAttribute("src"))
      .map((video) => ({
        video,
        area: visibleArea(video),
        // The modal player is normally the largest visible player. Give
        // geometry priority over autoplay state so a background search-card
        // video cannot win merely because it is playing.
        score: visibleArea(video) * 100000
          + (video.paused ? 0 : 1000000)
          + (video.currentTime > 0 ? 100000 : 0)
          + (video.readyState >= 2 ? 10000 : 0)
      }))
      .sort((left, right) => right.score - left.score);
    return videos.find((item) => item.area > 10000)?.video
      || videos.find((item) => !item.video.paused && item.video.currentSrc)?.video
      || videos[0]?.video
      || null;
  };

  const videoUrlFromNearbyAnchor = (video, platform) => {
    if (!video) return "";
    const videoRect = video.getBoundingClientRect();
    const candidates = [];
    let node = video;
    for (let depth = 0; node && depth < 10; depth += 1, node = node.parentElement) {
      if (node.matches?.("a[href]")) candidates.push(node);
      node.querySelectorAll?.("a[href]").forEach((anchor) => candidates.push(anchor));
    }
    return candidates
      .map((anchor) => {
        const href = absoluteUrl(anchor.href);
        if (!isDirectVideoUrl(href, platform)) return null;
        const rect = anchor.getBoundingClientRect();
        const overlap = Math.max(0, Math.min(videoRect.right, rect.right) - Math.max(videoRect.left, rect.left))
          * Math.max(0, Math.min(videoRect.bottom, rect.bottom) - Math.max(videoRect.top, rect.top));
        return { href, overlap, distance: Math.abs(rect.top - videoRect.top) + Math.abs(rect.left - videoRect.left) };
      })
      .filter(Boolean)
      .sort((left, right) => right.overlap - left.overlap || left.distance - right.distance)[0]?.href || "";
  };

  const findVideoUrl = (platform, activeVideo) => {
    // A modal URL is the strongest identity signal. Never fall back to the
    // first video anchor on a search page: that is usually another result.
    return modalVideoUrl(platform)
      || (isDirectVideoUrl(window.location.href, platform) ? window.location.href : "")
      || videoUrlFromNearbyAnchor(activeVideo, platform);
  };

  const collectMediaUrls = (activeVideo = activeVideoElement()) => {
    const videoRaw = [];
    const audioRaw = [];
    if (activeVideo) {
      videoRaw.push(activeVideo.currentSrc, activeVideo.src, activeVideo.getAttribute("src"));
    }
    document.querySelectorAll("audio").forEach((audio) => {
      audioRaw.push(audio.currentSrc, audio.src, audio.getAttribute("src"));
    });
    const resourceEntries = [];
    try {
      performance.getEntriesByType("resource").forEach((entry) => {
        resourceEntries.push({
          name: entry.name,
          initiatorType: entry.initiatorType || "",
          startTime: Number(entry.startTime || 0)
        });
      });
    } catch (_) { /* Browser resource timing is best-effort evidence only. */ }
    const matchesAudio = (value) => {
      const fingerprint = String(value || "").toLowerCase();
      return /(?:audio|music|sound|media[_-]?type=audio|mime[_-]?type=audio|mime=audio|\.m4a(?:$|\?)|\.mp3(?:$|\?)|\.aac(?:$|\?)|\/audio(?:\/|\?|$)|audio_id=)/.test(fingerprint);
    };
    const matchesVideo = (value) => {
      const fingerprint = String(value || "").toLowerCase();
      return /(?:\.mp4(?:$|\?)|\.m3u8(?:$|\?)|\.m4s(?:$|\?)|\/play\/|\/video\/|\/aweme\/|video_id=|aweme\/v\d+\/play|douyinvod|douyincdn|ibytedtos|bytecdn|byteimg|pstatp|bytegecko|amemv|snssdk|media[_-]?id=|video_id=|play_addr|download_addr)/.test(fingerprint);
    };
    const isPlatformPageUrl = (parsed) => {
      const host = parsed.hostname.toLowerCase();
      return platform === "douyin"
        ? (host === "douyin.com" || host.endsWith(".douyin.com") || host.endsWith("iesdouyin.com"))
        : (host === "xiaohongshu.com" || host.endsWith(".xiaohongshu.com") || host.endsWith("xhslink.com"));
    };
    const normalize = (raw, kind, requireSignature = true) => {
      const seen = new Set();
      return raw.filter((value) => {
        if (typeof value !== "string" || !value || value.startsWith("blob:")) return false;
        try {
          const parsed = new URL(value, window.location.href);
          if (!/^https?:$/.test(parsed.protocol)) return false;
          // A platform detail/search page can contain /video/ in its path,
          // but it is HTML, not a downloadable media stream.
          if ((kind === "video" || kind === "audio") && isPlatformPageUrl(parsed)) return false;
          const fingerprint = `${parsed.hostname}${parsed.pathname}${parsed.search}`;
          const looksLikeMedia = kind === "audio" ? matchesAudio(fingerprint) : matchesVideo(fingerprint);
          if ((requireSignature && !looksLikeMedia) || seen.has(parsed.href)) return false;
          seen.add(parsed.href);
          return true;
        } catch (_) { return false; }
      }).slice(0, 12);
    };
    const classifiedAudio = resourceEntries
      .filter((entry) => entry.initiatorType === "audio" || matchesAudio(entry.name))
      .sort((left, right) => right.startTime - left.startTime)
      .map((entry) => entry.name);
    const classifiedVideo = resourceEntries
      // A signed Douyin CDN URL frequently has no .mp4/.m3u8 suffix. Keep
      // browser-labelled video resources even when the URL is opaque.
      .filter((entry) => (entry.initiatorType === "video" || matchesVideo(entry.name)) && !matchesAudio(entry.name))
      .sort((left, right) => right.startTime - left.startTime)
      .map((entry) => entry.name);
    const merge = (...lists) => {
      const seen = new Set();
      return lists.flat().filter((value) => {
        if (seen.has(value)) return false;
        seen.add(value);
        return true;
      }).slice(0, 12);
    };
    // Douyin can expose the separately fetched audio URL as a video element's
    // currentSrc while the player is backed by MSE. Never let media-audio
    // resources enter the video candidate list.
    // The player may expose a signed CDN URL without a filename-like suffix.
    // The active DOM video is still authoritative, so do not reject it solely
    // because its URL does not match our resource-name heuristic.
    const activeVideoUrls = normalize(videoRaw, "video", false).filter((value) => !matchesAudio(value));
    return {
      // A DOM media element already identifies its own resource, so it does
      // not need a filename-shaped URL. Timing entries still need a strict
      // signature to avoid downloading scripts, images, or documents.
      // When a visible player exists, its currentSrc is authoritative. Search
      // pages keep many unrelated media resources in Performance entries.
      videoUrls: activeVideoUrls.length
        ? activeVideoUrls
        : merge(normalize(videoRaw, "video", false), normalize(classifiedVideo, "video", false)),
      audioUrls: merge(normalize(classifiedAudio, "audio", false), normalize(audioRaw, "audio", false))
    };
  };

  const currentVideoContainer = (activeVideo) => {
    if (!activeVideo) return null;
    let node = activeVideo.parentElement;
    for (let depth = 0; node && depth < 9; depth += 1, node = node.parentElement) {
      const text = (node.innerText || "").replace(/\s+\n/g, "\n").trim();
      // Return the first suitable ancestor. Continuing upward reaches the
      // search results page and mixes unrelated cards into the capture.
      if (text.length >= 20 && text.length <= 5000 && (/@|#|章节|个人观点|展开/.test(text))) return node;
    }
    return activeVideo.parentElement;
  };

  const collectCurrentVideoText = (activeVideo) => {
    const container = currentVideoContainer(activeVideo);
    const text = (container?.innerText || "").replace(/\s+\n/g, "\n").trim();
    return text.slice(0, 5000);
  };

  const collectVideoTitle = (platform, activeVideo, detailUrl) => {
    const container = currentVideoContainer(activeVideo);
    const modalText = (() => {
      if (platform !== "douyin") return "";
      try {
        const modalId = new URL(window.location.href).searchParams.get("modal_id") || "";
        if (!/^\d{10,25}$/.test(modalId)) return "";
        const anchor = [...document.querySelectorAll("a[href]")].find((item) => item.href.includes(`/video/${modalId}`));
        let node = anchor;
        for (let depth = 0; node && depth < 8; depth += 1, node = node.parentElement) {
          const text = (node.innerText || "").replace(/\s+\n/g, "\n").trim();
          if (text.length >= 10 && text.length <= 1200) return text;
        }
      } catch (_) { /* The modal card is optional evidence. */ }
      return "";
    })();
    const ignored = /^(搜索|发送|倍速|智能|清屏|连播|展开|听抖音|个人观点，仅供参考|章节要点|项目选择|商业模式|\d{1,2}:\d{2}(?:\s*\/\s*\d{1,2}:\d{2})?|[\d.万亿wWkK]+|@|·|\d{1,2}月\d{1,2}日)/i;
    const good = (line) => line.length >= 5 && !ignored.test(line) && !/^#/.test(line);
    // Modal captions usually put the title after the author; search-card
    // metadata puts the title immediately before the author. Support both.
    const extract = (source) => {
      const lines = String(source || "").split(/\n+/)
        .map((value) => value.replace(/\s+/g, " ").trim())
        .filter(Boolean);
      const authorIndex = lines.findIndex((line) => line.startsWith("@"));
      const afterAuthor = authorIndex >= 0 ? lines.slice(authorIndex + 1) : [];
      const beforeAuthor = authorIndex >= 0 ? lines.slice(Math.max(0, authorIndex - 5), authorIndex).reverse() : lines;
      return [...afterAuthor, ...beforeAuthor].find(good) || "";
    };
    const local = extract(modalText) || extract(container?.innerText);
    if (local) return local.slice(0, 512);
    if (isDirectVideoUrl(detailUrl, platform) && !/\/jingxuan|\/search/.test(window.location.pathname)) {
      const cleanPageTitle = (value) => String(value || "")
        .replace(/\s*[-–—_|｜]\s*抖音(?:.*)?$/i, "")
        .replace(/\s*[-–—_|｜]\s*Douyin(?:.*)?$/i, "")
        .replace(/\s+/g, " ")
        .trim();
      const meta = [
        document.querySelector('[data-e2e="video-desc"]')?.innerText,
        document.querySelector('[data-e2e*="video-desc"]')?.innerText,
        document.querySelector("h1")?.innerText,
        document.querySelector('meta[property="og:title"]')?.content,
        document.querySelector('meta[name="description"]')?.content,
        document.querySelector('meta[name="twitter:title"]')?.content,
        document.title
      ].map(cleanPageTitle)
        .find((value) => good(value) && !/^(抖音|Douyin)$/i.test(value));
      if (meta) return meta.slice(0, 512);
    }
    return "";
  };

  const detectLoginStatus = (platform) => {
    const body = (document.body?.innerText || "").replace(/\s+/g, " ").trim();
    const indicators = [];
    const selectors = platform === "douyin"
      ? ['[data-e2e*="avatar"]', '[data-e2e*="user"]', 'a[href*="/user/"]', '[class*="avatar"]']
      : ['a[href*="/user/profile"]', '[class*="avatar"]', '[class*="user"]'];
    if (selectors.some((selector) => document.querySelector(selector))) indicators.push("检测到用户头像或个人入口");
    const signedOut = platform === "douyin"
      ? /登录|手机号登录|扫码登录/.test(body.slice(0, 3000))
      : /登录|注册/.test(body.slice(0, 3000));
    const signedIn = /退出登录|个人主页|我的主页|消息|通知/.test(body);
    const status = signedIn && !signedOut ? "logged_in" : signedOut && !signedIn ? "logged_out" : "unknown";
    if (signedIn) indicators.push("页面出现登录后入口");
    if (signedOut) indicators.push("页面出现登录入口");
    return { status, indicators };
  };

  const creatorPageSupported = (platform) => {
    const path = window.location.pathname.toLowerCase();
    if (platform === "douyin") return path.includes("/user/");
    return path.includes("/user/profile/") || path.includes("/user/");
  };

  const videoPublishedAt = (url, platform) => {
    const now = Date.now();
    if (platform === "douyin") {
      const match = new URL(url).pathname.match(/\/video\/(\d{10,25})/);
      if (match) {
        try {
          const seconds = Number(BigInt(match[1]) >> 32n);
          const timestamp = seconds * 1000;
          if (timestamp >= Date.UTC(2016, 0, 1) && timestamp <= now + 86400000) return timestamp;
        } catch (_) { /* Ignore malformed IDs and try visible dates. */ }
      }
    }
    return 0;
  };

  const compactMetric = (text) => {
    const values = [];
    const pattern = /(\d+(?:\.\d+)?)\s*([万亿wWkK]?)/g;
    for (const match of String(text || "").matchAll(pattern)) {
      const raw = Number(match[1]);
      const unit = match[2].toLowerCase();
      if (!Number.isFinite(raw)) continue;
      if (!unit && raw >= 1900 && raw <= 2100) continue;
      const multiplier = unit === "万" || unit === "w" ? 10000 : unit === "亿" ? 100000000 : unit === "k" ? 1000 : 1;
      const value = raw * multiplier;
      if (value >= 0 && value <= 10000000000) values.push({ value, label: match[0].trim() });
    }
    values.sort((left, right) => right.value - left.value);
    return values[0] || { value: 0, label: "" };
  };

  const cardForAnchor = (anchor) => {
    let node = anchor;
    for (let depth = 0; node && depth < 6; depth += 1, node = node.parentElement) {
      const text = (node.innerText || "").trim();
      if (text.length >= 2 && text.length <= 800) return node;
    }
    return anchor;
  };

  const creatorNameFromPage = (platform) => {
    const title = document.title || "";
    if (platform === "douyin") return title.split("的抖音")[0].trim();
    return title.split("-")[0].trim();
  };

  const creatorGridRoot = () => {
    const preferred = [
      '[data-e2e="user-post-list"]',
      '[data-e2e*="user-post"]',
      '[data-e2e*="user-video"]',
      '[class*="user-post-list"]',
      '[class*="userPostList"]'
    ].map((selector) => document.querySelector(selector)).find((node) => node?.querySelector('a[href*="/video/"]'));
    if (preferred) return preferred;

    const anchors = [...document.querySelectorAll('a[href*="/video/"]')];
    const groups = new Map();
    anchors.forEach((anchor) => {
      let node = anchor.parentElement;
      for (let depth = 0; node && depth < 7; depth += 1, node = node.parentElement) {
        if (["BODY", "HTML"].includes(node.tagName)) break;
        if (!groups.has(node)) groups.set(node, new Set());
        groups.get(node).add(anchor.href.split("?")[0]);
      }
    });
    return [...groups.entries()]
      .filter(([, urls]) => urls.size >= 2)
      .sort((left, right) => right[1].size - left[1].size || left[0].querySelectorAll("*").length - right[0].querySelectorAll("*").length)[0]?.[0] || document;
  };

  const collectCreatorCards = (platform) => {
    const cards = [];
    const seen = new Set();
    const root = creatorGridRoot();
    root.querySelectorAll("a[href]").forEach((anchor) => {
      const url = absoluteUrl(anchor.href);
      if (!url || !isDirectVideoUrl(url, platform)) return;
      const normalized = url.split("?")[0];
      if (seen.has(normalized)) return;
      seen.add(normalized);
      const card = cardForAnchor(anchor);
      const text = (card.innerText || anchor.innerText || "").replace(/\s+/g, " ").trim();
      const image = card.querySelector("img") || anchor.querySelector("img");
      const title = (image?.alt || anchor.getAttribute("aria-label") || text || document.title).trim().slice(0, 512);
      const metric = compactMetric(text);
      const publishedTs = videoPublishedAt(normalized, platform);
      cards.push({
        url: normalized,
        title,
        published_at: publishedTs ? new Date(publishedTs).toISOString() : "",
        published_ts: publishedTs,
        metric_label: metric.label,
        metric_value: metric.value
      });
    });
    return cards;
  };

  const collectCreatorTop15 = async (platform) => {
    if (!creatorPageSupported(platform)) throw new Error("请先进入博主主页的作品列表，再点击采集当前博主。");
    const byUrl = new Map();
    let stableRounds = 0;
    let previousSize = 0;
    for (let step = 0; step < 40 && stableRounds < 7; step += 1) {
      collectCreatorCards(platform).forEach((video) => byUrl.set(video.url, video));
      stableRounds = byUrl.size === previousSize ? stableRounds + 1 : 0;
      previousSize = byUrl.size;
      const dated = [...byUrl.values()].filter((video) => video.published_ts > 0);
      const oldest = dated.length ? Math.min(...dated.map((video) => video.published_ts)) : 0;
      if (dated.length >= 15 && oldest && oldest < Date.now() - 60 * 86400000) break;
      const root = creatorGridRoot();
      const lastVideo = [...root.querySelectorAll('a[href*="/video/"]')].at(-1);
      if (lastVideo) lastVideo.scrollIntoView({ block: "end", behavior: "smooth" });
      window.scrollBy({ top: Math.max(window.innerHeight * 1.2, 900), behavior: "smooth" });
      await new Promise((resolve) => setTimeout(resolve, 900));
    }
    const cutoff = Date.now() - 60 * 86400000;
    let candidates = [...byUrl.values()].filter((video) => video.published_ts >= cutoff);
    const creatorName = creatorNameFromPage(platform);
    const owned = creatorName ? candidates.filter((video) => video.title.includes(creatorName)) : [];
    if (owned.length >= 2) candidates = owned;
    return candidates
      .sort((left, right) => right.metric_value - left.metric_value || right.published_ts - left.published_ts)
      .slice(0, 15);
  };

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type !== "workbench_capture") return;
    (async () => {
      const platform = supportedPlatform();
      if (!platform) throw new Error("当前页面不是抖音或小红书。");
      const captureKind = message.captureKind === "creator" ? "creator" : "video";
      const activeVideo = captureKind === "video" ? activeVideoElement() : null;
      const directVideo = captureKind === "video" ? findVideoUrl(platform, activeVideo) : "";
      const media = captureKind === "video" ? collectMediaUrls(activeVideo) : { videoUrls: [], audioUrls: [] };
      const creatorVideos = captureKind === "creator" ? await collectCreatorTop15(platform) : [];
      if (captureKind === "video" && !directVideo) {
        throw new Error("无法确认当前弹窗视频，请先打开视频详情或等待视频播放后再采集。");
      }
      sendResponse({
        ok: true,
        capture_kind: captureKind,
        platform,
        page_url: window.location.href,
        source_url: directVideo || window.location.href,
        page_title: document.title || "",
        video_title: captureKind === "video" ? collectVideoTitle(platform, activeVideo, directVideo) : "",
        visible_text: captureKind === "video" ? collectCurrentVideoText(activeVideo) : (document.body?.innerText || "").slice(0, 8000),
        captured_at: new Date().toISOString(),
        direct_video_url: Boolean(directVideo),
        browser_download_available: media.videoUrls.length > 0,
        browser_audio_download_available: media.audioUrls.length > 0,
        video_media_urls: media.videoUrls,
        audio_media_urls: media.audioUrls,
        creator_videos: creatorVideos
      });
    })().catch((error) => sendResponse({ ok: false, error: error.message || String(error) }));
    return true;
  });

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type !== "workbench_login_status") return;
    const platform = supportedPlatform();
    if (!platform) { sendResponse({ ok: false, error: "当前页面不是抖音或小红书。" }); return; }
    const result = detectLoginStatus(platform);
    sendResponse({ ok: true, platform, page_url: window.location.href, checked_at: new Date().toISOString(), ...result });
    return true;
  });
})();
