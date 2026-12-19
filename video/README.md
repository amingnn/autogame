# AutoGame 架构解析视频工程（Remotion）

本目录用于通过代码渲染 **AutoGame（游伴）9 幕架构图解视频**（1080p / 30fps / 慢节奏中文分节拍配音 + 同步单行字幕 + 卡片聚焦高亮动效）。

## 目录结构

```text
video/
├── scripts/
│   ├── storyboard.json        # 9 幕分镜节拍旁白与短字幕文本（语速 -8%）
│   └── generate_tts.py        # 按节拍调用 Edge-TTS 生成中文配音并回写精确时间轴
├── src/
│   ├── generated/timing.json  # 自动生成的 9 幕节拍音频时长与字幕帧区间
│   ├── hooks/useSceneBeat.ts  # 帧 → 节拍映射钩子（驱动卡片高亮与设备流转）
│   ├── components/            # 画布外壳、聚焦卡片、代码窗、发光连线与实体设备模型
│   ├── scenes/                # 9 个架构解析场景
│   └── Composition.tsx        # 总编排入口（按节拍 Sequence 精确播放音频）
└── out/                       # 渲染成品 MP4（已加入 .gitignore）
```

## 渲染步骤（推荐在 Mac M5 或 Windows 3080 上执行）

### 前置依赖

- Node.js 20+（自带 `npm`）
- `uv`（用于运行 Edge-TTS 配音脚本，无需另行安装 Python 环境）
- 可选：`ffmpeg` / `ffprobe`（未安装时脚本会自动复用 `video/node_modules/@remotion/compositor-*` 自带的 `ffprobe`）

### Mac（推荐主力渲染）

```bash
# 1. 拉取最新代码并进入视频目录
git pull
cd video

# 2. 按节拍生成中文配音与精确时间轴（首次执行会自动缓存 edge-tts）
uv run --no-project --with edge-tts python scripts/generate_tts.py

# 3. 安装前端与 Remotion 依赖（首次渲染会自动下载 Chromium）
npm install

# 4. 可选：打开可视化 Studio 预览与微调
npm run dev

# 5. 渲染 1080p 正式 MP4（输出到 video/out/autogame-architecture.mp4）
npm run render:fast
```

### Windows

在 PowerShell 中执行：

```powershell
git pull
cd video
uv run --no-project --with edge-tts python scripts/generate_tts.py
npm install
npm run render:fast
```

## 常用定制

- 更换中文配音音色或语速：
  ```bash
  uv run --no-project --with edge-tts python scripts/generate_tts.py --voice zh-CN-XiaoxiaoNeural --rate "-4%"
  ```
- 修改旁白或字幕：编辑 `scripts/storyboard.json` 后重新运行 `generate_tts.py`，所有场景时长、字幕与卡片高亮节奏会自动同步。
- 快速渲染 720p 小样检查节奏：`npm run render:preview`。
