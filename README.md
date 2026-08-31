# 蒸馏（zhenliu）｜采集 · 分析 · 仿写

一个本地优先的短视频工作台：从抖音/小红书或本地视频采集证据，做转写和结构分析，人工复核后生成原创仿写稿，并在人工改稿后重新同步分镜、制作要求和拍摄执行表。

本项目不是抖音、小红书、OpenAI、Codex、Remotion 或 HyperFrames 的官方工具。项目按 MIT License 发布，详见 [LICENSE](LICENSE) 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

这是蒸馏的第一阶段工具，只负责：

1. 采集抖音、小红书、本地视频和单条链接；
2. 生成给 AI 的媒体证据与深度分析；
3. 人工复核后生成仿写输入包、人工版本和确认成稿。

分析和仿写默认调用本机已经登录的 Codex 命令行。采集、下载和浏览器登录由蒸馏自己的专用 Chrome 完成；Codex 不读取浏览器 Cookie、密码或登录资料。

生产、剪辑、学习和中控台没有放进这个前端。未来中控台只需要读取 `data/exports/` 下的标准包。

## 启动

推荐双击 `启动蒸馏.app`，这样不会打开终端窗口。`Start.command` 仍保留给排错使用。

如果 macOS 阻止首次打开，可在终端执行：

```bash
cd /path/to/zhenliu
chmod +x Start.command
./Start.command
```

### 新用户安装清单

1. 安装 Google Chrome、Python 3.11+ 和本机 Codex CLI。采集本身不需要 Codex，但分析和仿写需要用户自己的 Codex 登录与额度。
2. 克隆仓库后，在项目目录运行 `./Start.command`。启动器会创建项目自己的 `runtime/venv` 并安装 `requirements-stage0b.txt`。
3. 在蒸馏第一页点击“打开抖音（专用浏览器）”或“打开小红书（专用浏览器）”。程序会自动加载 `browser-companion/` 扩展，不需要手动把扩展发布到商店。
4. 在弹出的专用浏览器中登录用户自己的平台账号。登录状态只保存在本机 `data/browser-profile/`，不会上传到仓库，也不会传给项目作者。
5. 打开视频详情页并播放视频，在扩展弹窗点击采集。下载完成后，再在第二页开始分析；人工审核通过后，去第三页仿写。

如果 Chrome 不在默认位置，可设置 `SHORT_VIDEO_WORKBENCH_CHROME` 指向 Chrome 可执行文件。Windows/Linux 用户可以直接运行 `Start.command` 对应的 Python 启动命令，或自行写一个等价的启动脚本。

### 给使用者自己的 Agent 配置说明

使用者不需要让项目作者的 Agent 配置账号，也不能复制作者的浏览器资料。每位使用者都应在自己的电脑上完成：

- 安装并登录自己的 Codex CLI；蒸馏只调用本机 `codex exec`，不读取 API Key、Cookie 或密码。
- 用蒸馏按钮启动项目专用 Chrome，并在其中登录自己的抖音/小红书账号。
- 如需让自己的 Agent 修改项目，先让 Agent 阅读本 README，再确认当前工作目录是 zhenliu；Agent 应只配置本机依赖和用户自己的登录，不要索取、复制或提交 `data/browser-profile/`、`data/models/`、采集视频、字幕、分析稿或运行记录。
- 如果只想采集，不想使用 AI，可以不安装 Codex；采集和本地媒体处理仍可运行，但分析、仿写和制作资料同步会提示缺少本机 Codex。

推荐给使用者的 Agent 提示词：

> 请在 zhenliu 项目中完成本机依赖检查。只使用我自己的 Chrome 登录状态和本机 Codex CLI，不读取或复制 Cookie、密码、API Key，不访问项目外目录。先运行 README 中的测试；如需配置，只修改本机依赖或项目内安全配置，不要提交 data/、runtime/、模型、视频和运行日志。

### 隐私、版权和平台边界

不要把采集到的视频、音频、字幕、截图、账号信息或浏览器配置提交到公开仓库。只采集你有权处理的内容，并遵守所在地区法律以及抖音/小红书的服务条款。仿写功能用于抽象结构和方法，不应复制原作者的逐字表达、受版权保护的素材或冒充他人。

第一次启动会在 `runtime/venv` 创建蒸馏自己的 Python 环境并安装 `requirements-stage0b.txt`。`data/browser-profile` 和 `data/models` 都是蒸馏自己的本地目录，浏览器登录状态和 Whisper 模型不会提交到 Git。

## 专用浏览器与扩展

请始终从蒸馏第一页点击“打开抖音（专用浏览器）”或“打开小红书（专用浏览器）”。启动器只会重启 `data/browser-profile/<平台>` 对应的项目专用 Chrome，并从本项目的 `browser-companion/` 重新加载扩展，不会调用其他项目目录。

主界面的“抖音/小红书登录状态”按钮会自动打开一个短暂检测页，由扩展检查最近使用的平台页面并把结果回传到蒸馏；不再使用人工“是/否”确认。扩展只读取当前页有限可见状态，不读取 Cookie 或密码。

若要人工检查扩展版本，在专用 Chrome 打开 `chrome://extensions`。当前源码版本以 `browser-companion/manifest.json` 为准。

## 目录约定

- `data/runtime/jobs/`：每条任务的原始任务与完整证据
- `data/libraries/original-materials/<时间>-<标题>-<平台>/`：首次采集资料唯一入口；包内分为 `raw/`、`evidence/`，并带有 `03-source.json`、`04-capture-report.md` 和 `collection-manifest.json`
- `data/exports/collection/`：原始采集包
- `data/exports/analysis/`：分析包，供人工查看和修改
- `data/exports/writing/<task_id>/versions/`：人工命名的仿写版本
- `data/exports/writing/<task_id>/approved/`：确认后给后续制作模块消费的成稿包
- `data/libraries/original-materials/`：采集包与人工确认后分析资料的统一原始资料库，供后续仿写选择参照
- `data/libraries/writing-drafts/`：仿写成稿库，以及带“（已人工定稿）”后缀的最终稿
- `data/runtime/jobs/<任务>/writing-history/`：同一任务再次仿写前自动归档的旧稿；新稿不会覆盖旧稿

## 验收与测试

```bash
cd /path/to/zhenliu
runtime/venv/bin/python -m unittest discover -v
node tests/test_browser_companion.mjs
find browser-companion tools -type f \( -name '*.js' -o -name '*.mjs' \) -print0 | xargs -0 -n1 node --check
```

GitHub 只保存源码、扩展、模板、Schema、测试和启动器。`.gitignore` 明确排除了浏览器登录资料、Cookie、采集素材、分析/仿写稿、模型、运行记录、下载文件和本地安装包。
