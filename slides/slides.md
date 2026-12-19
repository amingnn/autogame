---
theme: default
title: AutoGame（游伴）架构交互演示
colorSchema: dark
highlighter: shiki
transition: slide-left
mdc: true
---

# AutoGame（游伴）架构解析

代码动画交互演示文稿 · 支持方向键自主控速与页内点击演练

<div class="mt-10 flex gap-3 text-sm opacity-80">
  <span class="px-3 py-1 rounded-full bg-sky-500/20 text-sky-300 border border-sky-400/40">两处部署：NAS Docker + Windows PC</span>
  <span class="px-3 py-1 rounded-full bg-emerald-500/20 text-emerald-300 border border-emerald-400/40">Shiki Magic Move 代码过渡</span>
  <span class="px-3 py-1 rounded-full bg-amber-500/20 text-amber-300 border border-amber-400/40">可点击流转演示</span>
</div>

<div class="abs-br m-8 text-xs opacity-50">
  按 → 键或点击右下角翻页 · 按 S 打开演讲者备注视图
</div>

<!--
这一份是 Slidev 轻量原型：改完 slides.md 保存即可热更新，不用重新生成 TTS 和渲染大体积 MP4。
-->

---

# 1. 两处部署（而非三套独立服务）

手机 PWA 本身就是 **NAS 上 `wol/` Docker 服务（端口 28864）同源托管的静态网页**，浏览器直接打开即可。

```mermaid {scale: 0.92}
flowchart LR
  Phone["📱 手机浏览器\n(访问 PWA)"] <-->|"同源 HTTPS / JSON"| NAS["🗄️ NAS Docker · wol/\n(:28864 纯标准库)"]
  NAS -->|"WOL 102B 魔术包 / ARP"| PC["🖥️ Windows PC\n(后台 Agent + 可选桌面端)"]
  PC <-->|"出站心跳 + 长轮询 /poll"| NAS
  style NAS fill:#0f2b22,stroke:#34d399,color:#f8fafc
  style PC fill:#0f1f38,stroke:#38bdf8,color:#f8fafc
  style Phone fill:#2b220f,stroke:#fbbf24,color:#f8fafc
```

<div v-click class="mt-6 text-sm text-emerald-300 bg-emerald-500/10 border border-emerald-400/30 rounded-lg px-4 py-3">
  所有上下行数据（指令、进度、日志、无落盘 JPEG 截图）都经由 <strong>NAS 中枢</strong> 中转，手机与电脑不直连。
</div>

---

# 2. `main.py` 统一入口与延迟导入

按 `→` 观察 **Shiki Magic Move** 如何平滑展开三种启动模式：

````md magic-move {lines: true}
```python
def main(argv=None):
    arguments = _parse_args(argv)
    config = Config.load()
```
```python
def main(argv=None):
    arguments = _parse_args(argv)
    config = Config.load()

    if arguments.automation:    # -a 单次无界面自动化
        ...
    elif arguments.agent:       # --agent 后台常驻
        ...
    else:                       # 默认桌面窗口
        ...
```
```python
def main(argv=None):
    arguments = _parse_args(argv)
    config = Config.load()

    if arguments.automation:    # 延迟导入，不加载 pywebview
        from autogame.automation import run_automation
        asyncio.run(run_automation(config))
    elif arguments.agent:       # 延迟导入，开机常驻极轻量
        from autogame.agent.runner import run_agent
        asyncio.run(run_agent(config))
    else:                       # 仅桌面模式加载 pywebview
        from autogame.desktop import run_desktop_app
        run_desktop_app(config)
```
````

<div v-click class="mt-5 text-sm opacity-80">
  核心层 <code>TaskManager</code> 与 <code>batch_executor</code> 保持单向依赖，不反向导入上层 UI。
</div>

---

# 3. 手机到电脑真实流转（可点击演练）

直接点下面 4 个步骤按钮，也可以切换到「离线改配演练」：

<FlowDemo />

---

# 4. 本机协同：关掉桌面窗口也不中断

按 `→` 逐步点亮四张卡片：

<div class="grid grid-cols-2 gap-4 mt-6">
  <div v-click class="p-4 rounded-xl bg-rose-500/10 border border-rose-400/40">
    <div class="font-bold text-rose-300">① 冲突痛点</div>
    <div class="text-sm mt-2 opacity-85">桌面端与后台 Agent 若各持 <code>TaskManager</code>，会抢占同一个游戏脚本。</div>
  </div>
  <div v-click class="p-4 rounded-xl bg-emerald-500/10 border border-emerald-400/40">
    <div class="font-bold text-emerald-300">② 回环 IPC 握手</div>
    <div class="text-sm mt-2 opacity-85">Agent 仅监听 <code>127.0.0.1</code> 随机端口，端口与 <code>X-Agent-Token</code> 写入 <code>data/agent-ipc.json</code>。</div>
  </div>
  <div v-click class="p-4 rounded-xl bg-sky-500/10 border border-sky-400/40">
    <div class="font-bold text-sky-300">③ 协同模式（推荐）</div>
    <div class="text-sm mt-2 opacity-85">桌面端探测后直连并绕过代理，退化为控制面板——<strong>关窗只退出界面，任务继续跑</strong>。</div>
  </div>
  <div v-click class="p-4 rounded-xl bg-amber-500/10 border border-amber-400/40">
    <div class="font-bold text-amber-300">④ 独立模式兜底</div>
    <div class="text-sm mt-2 opacity-85">Agent 未运行时自动回退为本地独立模式，一套前端 UI 无缝兼容双模式。</div>
  </div>
</div>

---

# 5. 离线配置影子 & 更新雷达

<div class="grid grid-cols-2 gap-6 mt-6">
  <div v-click class="p-5 rounded-xl bg-violet-500/10 border border-violet-400/40">
    <div class="text-lg font-bold text-violet-300">配置影子（hub-shadow.json）</div>
    <ul class="text-sm mt-3 space-y-2 opacity-90">
      <li>PC 关机时，手机在 PWA 改 MAA / MaaEnd 参数</li>
      <li>暂存 Desired 视图，版本号校验防并发 <code>409</code></li>
      <li>严格排除 Token / CDK 等敏感字段</li>
      <li>脚本未运行时先 <code>.bak</code> 备份再原子写回</li>
    </ul>
  </div>

  <div v-click class="p-5 rounded-xl bg-rose-500/10 border border-rose-400/40">
    <div class="text-lg font-bold text-rose-300">更新雷达（update_radar.py）</div>
    <ul class="text-sm mt-3 space-y-2 opacity-90">
      <li>定时巡检方舟强更热更、PRTS 活动关候选</li>
      <li>同步跟踪终末地预下载与 MAA / MaaEnd 新版</li>
      <li>强更时置位 <code>pending_major_updates</code></li>
      <li>战报自动附 <code>[原因归纳]</code>，支持策略跳过</li>
    </ul>
  </div>
</div>

---

# 6. 搭配 `.tours/` 源码导览深入读代码

在 VS Code / Cursor 中安装 <strong>CodeTour</strong> 扩展，打开侧边栏即可按路线跳转真实源码：

- `01-startup-and-ipc.tour` — `main.py` 到本机 IPC 协同（6 步）
- `02-phone-to-pc-flow.tour` — 手机 PWA → NAS → PC 完整链路（8 步）
- `03-shadow-and-radar.tour` — 离线改配、脱敏原子写回与更新雷达（6 步）

<div class="mt-8 text-sm opacity-70">
  修改演示内容只需编辑 <code>slides/slides.md</code>，无需重跑配音或重新渲染视频。
</div>
