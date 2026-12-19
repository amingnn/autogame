# AutoGame 架构解析视频工程（Remotion）

本目录用于通过代码渲染 **AutoGame（游伴）2–3 分钟架构图解视频**（1080p / 30fps / 中文配音 + 同步字幕）。

## 目录结构

```text
video/
├── scripts/
│   ├── storyboard.json      # 6 个场景的分镜旁白与字幕文本
│   └── generate_tts.py      # 使用 Edge-TTS 生成中文配音并回写精确时间轴
├── src/
│   ├── generated/timing.json # 自动生成的场景时长与字幕帧区间
│   ├── components/          # 画布外壳、代码卡片、SVG 流动连线等组件
│   ├── scenes/              # 6 个架构解析场景
│   └── Composition.tsx      # 总编排入口
└── out/                     # 渲染成品 MP4（已加入 .gitignore）
```

## 渲染步骤（推荐在 Mac M5 或 Windows 3080 上执行）

### 前置依赖

- Node.js 20+（自带 `npm`）
- `uv`（用于运行 Edge-TTS 配音脚本，无需另行安装 Python 环境）
- 可选：`ffmpeg` / `ffprobe`（用于精确读取 MP3 时长；未安装时脚本会自动使用 TTS 时间戳兜底）

### Mac（M5，推荐主力渲染）

```bash
# 1. 拉取最新代码并进入视频目录
git pull
cd video

# 2. 生成中文配音与精确时间轴（首次执行会自动缓存 edge-tts）
uv run --with edge-tts python scripts/generate_tts.py

# 3. 安装前端与 Remotion 依赖（首次渲染会自动下载 Chromium）
npm install

# 4. 可选：打开可视化 Studio 预览与微调
npm run dev

# 5. 渲染 1080p 正式 MP4（输出到 video/out/autogame-architecture.mp4）
npm run render:fast
```

### Windows（R5 3600X + 32G + RTX 3080）

在 PowerShell 中执行：

```powershell
# 1. 拉取最新代码并进入视频目录
git pull
cd video

# 2. 生成中文配音与精确时间轴
uv run --with edge-tts python scripts/generate_tts.py

# 3. 安装前端与 Remotion 依赖
npm install

# 4. 可选：打开 Studio 实时预览
npm run dev

# 5. 渲染 1080p 正式 MP4（输出到 video\out\autogame-architecture.mp4）
npm run render:fast
```

## 常用定制

- 更换中文配音音色（如改用女声 `zh-CN-XiaoxiaoNeural` 或调语速）：
  ```bash
  uv run --with edge-tts python scripts/generate_tts.py --voice zh-CN-XiaoxiaoNeural --rate "+6%"
  ```
- 修改旁白或字幕：编辑 `scripts/storyboard.json` 后重新运行 `generate_tts.py` 即可自动同步所有场景时长。
- 快速渲染 720p 小样检查节奏：`npm run render:preview`。
