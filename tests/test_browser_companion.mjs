import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const source = fs.readFileSync(path.join(root, "browser-companion", "background.js"), "utf8");
const event = { addListener() {} };
const context = {
  URL,
  Map,
  Date,
  console,
  fetch: async () => ({ ok: true }),
  chrome: {
    webRequest: { onBeforeRequest: event },
    tabs: { onRemoved: event, onUpdated: event, query: async () => [], remove: async () => {}, sendMessage: async () => ({ ok: true }) },
    scripting: { executeScript: async () => {} },
    runtime: { onMessage: event },
    downloads: {
      download: async () => 1,
      onChanged: event,
      search: async () => [],
    },
  },
};

vm.runInNewContext(source, context, { filename: "background.js" });
const classify = context.mediaKindFromUrl;
assert.equal(typeof classify, "function");

assert.equal(
  classify("https://www.douyin.com/aweme/v1/web/danmaku/get_v2/?aweme_id=123"),
  "",
  "弹幕接口不能被当成视频",
);
assert.equal(
  classify("https://www.douyin.com/aweme/v1/web/set/user/settings?set_type=x"),
  "",
  "设置接口不能被当成视频",
);
assert.equal(
  classify("https://v26-web.douyinvod.com/example/video/tos/cn/tos-cn-ve-15/o.mp4?mime_type=video_mp4"),
  "video",
);
assert.equal(
  classify("https://v26-web.douyinvod.com/example/audio/tos/cn/tos-cn-ve-15/o.mp4?mime_type=audio_mp4"),
  "audio",
);

console.log("browser companion media classification: OK");
