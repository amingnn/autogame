# AutoGame 架构交互演示（Slidev）

轻量可交互的代码动画演示文稿，支持方向键步进、Shiki Magic Move 代码过渡、Mermaid 拓扑图与可点击端到端流转组件。

## 本地预览

需要 Node.js 20+：

```bash
cd slides
npm install
npm run dev
```

浏览器打开后即可用方向键翻页；按 `S` 可打开演讲者提词视图。

## 构建静态网页

```bash
cd slides
npm run build
```

产物输出到 `slides/dist/`（已加入 `.gitignore`），可直接托管到 GitHub Pages 或内网静态服务。
