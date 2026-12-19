import React from "react";
import { interpolate } from "remotion";
import { PcMonitorMockup } from "../components/DeviceMockups";
import { CodeWindow, FocusCard, Pill } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

const IPC_JSON_LINES = [
  "// data/agent-ipc.json（退出自动清理）",
  "{",
  '  "pid": 18432,',
  '  "port": 54321,',
  '  "token": "a9f3...随机密钥...",',
  '  "started_at": "08:00:02Z"',
  "}",
];

export const LocalIpcScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame, beatProgress, getStepState } = useSceneBeat(scene);

  const pcProgress = interpolate(beatProgress, [0, 1], [0.42, 0.85], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <div style={{ display: "grid", gridTemplateColumns: "0.95fr 1.05fr", gap: 32, height: "100%" }}>
      {/* 左：实体电脑演示「关窗不中断」 + 握手文件 */}
      <div style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", gap: 22 }}>
        <div
          style={{
            backgroundColor: "rgba(11, 19, 36, 0.72)",
            border: `1px solid ${activeStep === 2 ? COLORS.green : COLORS.borderSubtle}`,
            borderRadius: 20,
            padding: "28px 24px 22px",
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 14,
            flex: 1,
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", width: "100%", alignItems: "center" }}>
            <span style={{ fontSize: 18, fontWeight: 700, color: COLORS.textSecondary }}>
              {activeStep === 0
                ? "冲突场景：两个进程同时抢脚本"
                : activeStep === 1
                  ? "Agent 监听回环随机端口"
                  : activeStep === 2
                    ? "演示：关闭桌面窗口"
                    : "无 Agent 时自动回退独立模式"}
            </span>
            <Pill
              text={activeStep === 2 ? "关窗不中断" : activeStep === 3 ? "独立回退" : "127.0.0.1"}
              accent={activeStep === 3 ? COLORS.amber : activeStep === 0 ? COLORS.rose : COLORS.green}
              active={activeStep === 2}
            />
          </div>

          <PcMonitorMockup
            mode={activeStep === 2 ? "desktopOpen" : activeStep === 0 ? "agentRunning" : "agentRunning"}
            state={activeStep === 2 ? "active" : activeStep === 1 ? "done" : "dim"}
            beatFrame={beatFrame}
            accent={activeStep === 3 ? COLORS.amber : COLORS.green}
            progress={pcProgress}
            windowClosing={activeStep === 2}
            statusText={activeStep === 3 ? "桌面端独立运行 MAA" : "托盘 Agent 托管 MAA"}
          />
        </div>

        <div
          style={{
            opacity: activeStep === 1 ? 1 : 0.42,
            transform: `scale(${activeStep === 1 ? 1.02 : 1})`,
          }}
        >
          <CodeWindow
            filename="data/agent-ipc.json"
            lines={IPC_JSON_LINES}
            highlightLines={activeStep === 1 ? [4, 5] : []}
            accent={COLORS.green}
          />
        </div>
      </div>

      {/* 右：4 张按节拍逐张突出显示的卡片 */}
      <div style={{ display: "grid", gridTemplateRows: "repeat(4, 1fr)", gap: 18, height: "100%" }}>
        <FocusCard
          title="为什么要做本机协同？"
          badge="痛点"
          icon="bolt"
          accent={COLORS.rose}
          state={getStepState(0, "spotlight")}
          beatFrame={beatFrame}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 16, fontSize: 18, color: COLORS.textSecondary }}>
            <span>双进程各持 TaskManager</span>
            <span style={{ color: COLORS.rose, fontWeight: 700 }}>→</span>
            <span style={{ color: COLORS.rose, fontWeight: 700 }}>抢占同一脚本</span>
          </div>
        </FocusCard>

        <FocusCard
          title="回环 IPC 握手凭证"
          badge="agent/local_ipc.py"
          icon="lock"
          accent={COLORS.green}
          state={getStepState(1, "spotlight")}
          beatFrame={beatFrame}
        >
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <Pill text="仅限 127.0.0.1" accent={COLORS.green} active={activeStep === 1} />
            <Pill text="随机端口" accent={COLORS.green} active={activeStep === 1} />
            <Pill text="X-Agent-Token" accent={COLORS.green} active={activeStep === 1} />
          </div>
        </FocusCard>

        <FocusCard
          title="协同模式 · 推荐"
          badge="desktop/bridge.py"
          icon="window"
          accent={COLORS.blue}
          state={getStepState(2, "spotlight")}
          beatFrame={beatFrame}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 12, fontSize: 17.5, color: COLORS.textSecondary }}>
            <span style={{ fontFamily: FONTS.mono, color: COLORS.blue }}>直连绕过代理</span>
            <span>·</span>
            <span>桌面仅作面板</span>
            <span>·</span>
            <span style={{ color: COLORS.green, fontWeight: 700 }}>关窗继续跑</span>
          </div>
        </FocusCard>

        <FocusCard
          title="独立模式 · 自动回退"
          badge="Fallback"
          icon="pc"
          accent={COLORS.amber}
          state={getStepState(3, "spotlight")}
          beatFrame={beatFrame}
        >
          <div style={{ fontSize: 17.5, color: COLORS.textSecondary }}>
            探测不到 Agent 时由桌面端直驱 TaskManager · 关窗即停脚本
          </div>
        </FocusCard>
      </div>
    </div>
  );
};
