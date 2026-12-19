import React from "react";
import { interpolate } from "remotion";
import { NasBoxMockup, PcMonitorMockup, PhoneMockup } from "../components/DeviceMockups";
import { AnimatedFlow, FocusCard, Pill } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

export const OverviewScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame, beatProgress, getStepState } = useSceneBeat(scene);

  const phoneMode =
    activeStep === 0 ? "idle" : activeStep === 1 ? "wakeButton" : "liveProgress";
  const pcMode =
    activeStep === 0 ? "off" : activeStep === 1 ? "booting" : "agentRunning";
  const nasAction =
    activeStep === 0
      ? "局域网常驻待命"
      : activeStep === 1
        ? "收到指令 · 发送 WOL"
        : "实时中转进度与截图";

  const liveProgress = interpolate(beatProgress, [0, 1], [0.35, 0.92], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", justifyContent: "space-between" }}>
      {/* 上方三端实体设备拓扑 */}
      <div
        style={{
          position: "relative",
          height: 516,
          backgroundColor: "rgba(11, 19, 36, 0.68)",
          border: `1px solid ${COLORS.borderSubtle}`,
          borderRadius: 22,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "0 76px",
        }}
      >
        <svg
          width="1792"
          height="510"
          viewBox="0 0 1792 516"
          style={{ position: "absolute", inset: 0, pointerEvents: "none" }}
        >
          {/* 手机 -> NAS */}
          <AnimatedFlow
            x1={374}
            y1={232}
            x2={748}
            y2={232}
            color={COLORS.amber}
            label={activeStep >= 1 ? "一键唤醒指令" : "HTTPS / JSON"}
            active={activeStep === 1}
            visible
          />
          {/* NAS -> PC */}
          <AnimatedFlow
            x1={1044}
            y1={222}
            x2={1322}
            y2={222}
            color={COLORS.blue}
            label={activeStep === 1 ? "102B 魔术包" : "指令下发"}
            active={activeStep === 1}
            visible
          />
          {/* PC -> 手机 进度/截图回传弧线 */}
          <AnimatedFlow
            x1={1340}
            y1={360}
            x2={374}
            y2={360}
            curveOffset={205}
            color={COLORS.green}
            label="进度 · 日志 · 截图回传"
            active={activeStep === 2}
            visible={activeStep >= 2}
            labelOffsetY={24}
          />
        </svg>

        <PhoneMockup
          mode={phoneMode}
          state={activeStep === 0 ? "active" : activeStep === 1 ? "active" : "done"}
          beatFrame={beatFrame}
          accent={activeStep === 2 ? COLORS.green : COLORS.amber}
          tapFrame={36}
          progress={liveProgress}
          statusLabel={activeStep === 0 ? "3 个日常" : activeStep === 1 ? "唤醒中" : "实时同步"}
        />

        <NasBoxMockup
          state={activeStep === 1 ? "active" : activeStep === 2 ? "done" : "dim"}
          beatFrame={beatFrame}
          accent={activeStep === 1 ? COLORS.amber : COLORS.green}
          actionLabel={nasAction}
          tags={["纯标准库", "零依赖"]}
          style={{ marginBottom: 40 }}
        />

        <PcMonitorMockup
          mode={pcMode}
          state={activeStep === 2 ? "active" : activeStep === 1 ? "done" : "dim"}
          beatFrame={beatFrame}
          accent={activeStep === 2 ? COLORS.green : COLORS.blue}
          progress={liveProgress}
          statusText={activeStep === 2 ? "Agent 执行 MAA 日常" : "正在响应 WOL 唤醒"}
        />
      </div>

      {/* 下方三张极简核心卡片，与三拍严格对齐高亮 */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 26, height: 204 }}>
        <FocusCard
          title="告别重复手点"
          badge="STEP 01"
          icon="bolt"
          accent={COLORS.blue}
          state={getStepState(0, "spotlight")}
          beatFrame={beatFrame}
        >
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 10 }}>
            <Pill text="森空岛签到" accent={COLORS.blue} active={activeStep === 0} />
            <Pill text="MAA" accent={COLORS.blue} active={activeStep === 0} />
            <Pill text="MaaEnd" accent={COLORS.blue} active={activeStep === 0} />
          </div>
          <div style={{ fontSize: 18, color: COLORS.textSecondary, marginTop: 16 }}>
            统一编排 · 无人值守
          </div>
        </FocusCard>

        <FocusCard
          title="手机一键唤醒"
          badge="wol/ · :28864"
          icon="phone"
          accent={COLORS.amber}
          state={getStepState(1, "spotlight")}
          beatFrame={beatFrame}
        >
          <div style={{ fontSize: 18, color: COLORS.textSecondary, marginTop: 8 }}>
            手机 PWA 发起指令
          </div>
          <div style={{ fontFamily: FONTS.mono, fontSize: 16, color: COLORS.amber, marginTop: 12 }}>
            纯 Python 标准库 NAS 中枢
          </div>
        </FocusCard>

        <FocusCard
          title="静默执行与回传"
          badge="agent/ + desktop/"
          icon="pc"
          accent={COLORS.green}
          state={getStepState(2, "spotlight")}
          beatFrame={beatFrame}
        >
          <div style={{ fontSize: 18, color: COLORS.textSecondary, marginTop: 8 }}>
            后台 Agent 清日常 · 桌面端随时接管
          </div>
          <div style={{ fontFamily: FONTS.mono, fontSize: 16, color: COLORS.green, marginTop: 12 }}>
            实时进度 · 增量日志 · 按需截图
          </div>
        </FocusCard>
      </div>
    </div>
  );
};
