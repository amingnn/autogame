import React from "react";
import { spring, useCurrentFrame, useVideoConfig } from "remotion";
import { ArchCard, CodeCard, Pill } from "../components/DiagramPrimitives";
import { COLORS, FONTS } from "../theme";

const MAIN_PY_LINES = [
  "def main(argv: list[str] | None = None) -> None:",
  "    arguments = _parse_args(argv)",
  "    config = Config.load_with_override(...) or Config.load()",
  "",
  "    if arguments.automation:        # -a / --automation",
  "        from autogame.automation import run_automation",
  "        asyncio.run(run_automation(config, ...))",
  "    elif arguments.agent:           # --agent 后台常驻",
  "        from autogame.agent.runner import run_agent",
  "        asyncio.run(run_agent(config, enable_tray=...))",
  "    else:                           # 默认桌面窗口",
  "        from autogame.desktop import run_desktop_app",
  "        run_desktop_app(config)",
];

export const EntryDepsScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // 根据播放进度动态切换高亮的代码分支
  const highlightLines =
    frame < 240
      ? [1, 2, 3]
      : frame < 420
        ? [5, 6, 7, 8, 9, 10]
        : [8, 9, 11, 12, 13];

  const layers = [
    {
      name: "入口路由层",
      path: "main.py",
      desc: "解析参数，按需延迟导入对应模式",
      color: COLORS.blue,
      tags: ["默认桌面", "--agent", "-a 自动化"],
    },
    {
      name: "表现与控制层",
      path: "desktop/ · agent/ · automation/",
      desc: "桌面前端 / 常驻 Agent / 单次无界面会话各自独立",
      color: COLORS.violet,
      tags: ["DesktopBridge", "AgentRunner", "Scheduler"],
    },
    {
      name: "共享编排与核心层",
      path: "task_manager.py · batch_executor.py · report_builder.py",
      desc: "三端共用同一套任务状态机、批量编排与战报构建",
      color: COLORS.green,
      tags: ["单向依赖", "不导入上层 UI"],
    },
    {
      name: "任务适配层",
      path: "registry.py → tasks/",
      desc: "通过 TaskDefinition 工厂延迟加载各游戏适配器",
      color: COLORS.amber,
      tags: ["skyland_sign", "maa", "maaend"],
    },
    {
      name: "系统运行时底座",
      path: "runtime/",
      desc: "进程树、增量日志、状态锁、静音与电源控制",
      color: COLORS.rose,
      tags: ["Process", "LogReader", "Lock", "Power"],
    },
  ];

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "1.02fr 1.18fr",
        gap: 32,
        height: "100%",
      }}
    >
      {/* 左侧：真实代码与两条红线 */}
      <div style={{ display: "flex", flexDirection: "column", gap: 22 }}>
        <CodeCard
          filename="main.py — 统一入口与延迟导入"
          lines={MAIN_PY_LINES}
          highlightLines={highlightLines}
          accent={COLORS.blue}
          delay={6}
        />

        <ArchCard
          title="架构设计约束"
          badge="单向依赖"
          accent={COLORS.green}
          delay={34}
          style={{ flex: 1 }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 14, fontSize: 18, color: COLORS.textSecondary }}>
            <div>
              <span style={{ color: COLORS.green, fontWeight: 700 }}>1. 延迟导入隔离重依赖：</span>
              `--agent` 与 `-a` 均在分支内按需 `import`，绝不加载 `pywebview`，后台常驻内存占用极低。
            </div>
            <div>
              <span style={{ color: COLORS.blue, fontWeight: 700 }}>2. 核心层零回指：</span>
              `TaskManager` 与 `batch_executor` 不反向依赖桌面、Agent 或自动化层，单测可独立运行。
            </div>
            <div>
              <span style={{ color: COLORS.amber, fontWeight: 700 }}>3. 中枢完全解耦：</span>
              `wol/` 与 PC 端只通过 HTTP JSON 契约通信，不共享第三方依赖包。
            </div>
          </div>
        </ArchCard>
      </div>

      {/* 右侧：五层单向依赖金字塔 */}
      <div
        style={{
          backgroundColor: "rgba(11, 19, 36, 0.72)",
          border: `1px solid ${COLORS.borderSubtle}`,
          borderRadius: 18,
          padding: "24px 28px",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 8,
          }}
        >
          <span style={{ fontSize: 22, fontWeight: 700 }}>PC 端五层单向依赖流</span>
          <span style={{ fontFamily: FONTS.mono, fontSize: 15, color: COLORS.textMuted }}>
            Top-Down Only ↓
          </span>
        </div>

        {layers.map((layer, idx) => {
          const enter = spring({
            frame: Math.max(0, frame - (16 + idx * 14)),
            fps,
            config: { damping: 16, stiffness: 120 },
          });
          return (
            <React.Fragment key={layer.name}>
              <div
                style={{
                  backgroundColor: COLORS.bgCardAlt,
                  border: `1px solid ${layer.color}55`,
                  borderLeft: `5px solid ${layer.color}`,
                  borderRadius: 12,
                  padding: "14px 18px",
                  opacity: enter,
                  transform: `translateX(${(1 - enter) * 24}px)`,
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
                  <div style={{ display: "flex", alignItems: "baseline", gap: 12 }}>
                    <span style={{ fontSize: 20, fontWeight: 700, color: COLORS.textPrimary }}>
                      {layer.name}
                    </span>
                    <span style={{ fontFamily: FONTS.mono, fontSize: 14, color: layer.color }}>
                      {layer.path}
                    </span>
                  </div>
                  <div style={{ display: "flex", gap: 8 }}>
                    {layer.tags.map((tag) => (
                      <Pill key={tag} text={tag} accent={layer.color} />
                    ))}
                  </div>
                </div>
                <div style={{ fontSize: 16, color: COLORS.textSecondary, marginTop: 6 }}>
                  {layer.desc}
                </div>
              </div>
              {idx < layers.length - 1 ? (
                <div
                  style={{
                    textAlign: "center",
                    fontFamily: FONTS.mono,
                    fontSize: 16,
                    color: COLORS.textMuted,
                    lineHeight: 0.9,
                  }}
                >
                  ↓
                </div>
              ) : null}
            </React.Fragment>
          );
        })}
      </div>
    </div>
  );
};
