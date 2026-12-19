import React from "react";
import { interpolate } from "remotion";
import { NasBoxMockup, PcMonitorMockup, PhoneMockup } from "../components/DeviceMockups";
import { AnimatedFlow, MonoBadge } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

const DEVICE_STATES = [
  "offline",
  "waking",
  "online",
  "agent_ready",
  "running",
  "shutting_down",
];

export const NasHubProtocolScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame, beatProgress } = useSceneBeat(scene);

  const phoneMode = activeStep === 0 ? "wakeButton" : "liveProgress";
  const pcMode =
    activeStep === 0 ? "off" : activeStep === 1 ? "booting" : "agentRunning";
  const nasAction =
    activeStep === 0
      ? "指令已入队 · 准备唤醒"
      : activeStep === 1
        ? "102B WOL + ARP 探测"
        : activeStep === 2
          ? "Condition 秒级唤醒下发"
          : "实时维护 6 态状态机";

  const liveProgress =
    activeStep === 2
      ? interpolate(beatProgress, [0, 1], [0.22, 0.88], { extrapolateLeft: "clamp", extrapolateRight: "clamp" })
      : 0.96;

  const currentFsmIdx =
    activeStep === 0
      ? 0
      : activeStep === 1
        ? 1
        : activeStep === 2
          ? 4
          : Math.min(DEVICE_STATES.length - 1, Math.floor(beatProgress * DEVICE_STATES.length));

  return (
    <div style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", height: "100%", gap: 22 }}>
      {/* 主舞台：三台实体设备完整串联远控流转 */}
      <div
        style={{
          position: "relative",
          flex: 1,
          backgroundColor: "rgba(11, 19, 36, 0.74)",
          border: `1px solid ${COLORS.borderSubtle}`,
          borderRadius: 22,
          padding: "0 68px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
        }}
      >
        <svg
          width="1792"
          height="570"
          viewBox="0 0 1792 570"
          style={{ position: "absolute", inset: 0, pointerEvents: "none" }}
        >
          {/* 1. 手机 -> NAS：一键唤醒并运行 */}
          <AnimatedFlow
            x1={368}
            y1={246}
            x2={748}
            y2={246}
            color={COLORS.amber}
            label="POST /api/wake-and-run"
            active={activeStep === 0}
            visible
          />
          {/* 2. NAS -> PC：102B 魔术包 + ARP 探测 */}
          <AnimatedFlow
            x1={1044}
            y1={212}
            x2={1326}
            y2={212}
            color={COLORS.blue}
            label="102B WOL · ARP / ICMP / TCP"
            active={activeStep === 1}
            visible
          />
          {/* 3. PC <-> NAS：出站心跳 + 长轮询 */}
          <AnimatedFlow
            x1={1326}
            y1={296}
            x2={1044}
            y2={296}
            color={COLORS.green}
            label="出站心跳 + 长轮询 /poll"
            active={activeStep === 2}
            visible={activeStep >= 2}
            bidirectional
            labelOffsetY={24}
          />
          {/* 4. PC -> 手机：进度 + 日志 + 截图回传弧线（完全绕开 NAS 底部） */}
          <AnimatedFlow
            x1={1345}
            y1={398}
            x2={368}
            y2={398}
            curveOffset={235}
            color={COLORS.green}
            label="实时进度 · 增量日志 · 无落盘 JPEG 截图"
            active={activeStep === 2}
            visible={activeStep >= 2}
            labelOffsetY={22}
          />
        </svg>

        <PhoneMockup
          mode={phoneMode}
          state={activeStep === 0 ? "active" : activeStep === 2 ? "active" : "done"}
          beatFrame={beatFrame}
          accent={activeStep === 2 ? COLORS.green : COLORS.amber}
          tapFrame={32}
          progress={liveProgress}
          statusLabel={activeStep === 0 ? "X-WOL-Token" : activeStep === 1 ? "唤醒中" : "实时回传"}
        />

        <NasBoxMockup
          state={activeStep === 1 ? "active" : activeStep === 0 ? "done" : activeStep === 2 ? "done" : "active"}
          beatFrame={beatFrame}
          accent={activeStep === 1 ? COLORS.blue : COLORS.amber}
          actionLabel={nasAction}
          tags={["wake", "probe", "service"]}
          style={{ width: 300, marginBottom: 44 }}
        />

        <PcMonitorMockup
          mode={pcMode}
          state={activeStep === 2 ? "active" : activeStep === 1 ? "active" : "dim"}
          beatFrame={beatFrame}
          accent={activeStep === 2 ? COLORS.green : COLORS.blue}
          progress={liveProgress}
          statusText={activeStep === 2 ? "Agent 执行并回执 /ack" : "网卡唤醒 · 探测上线"}
        />
      </div>

      {/* 底部 6 态设备状态机 */}
      <div
        style={{
          backgroundColor: activeStep === 3 ? "rgba(18, 28, 49, 0.96)" : COLORS.bgCard,
          border: `${activeStep === 3 ? 2 : 1}px solid ${activeStep === 3 ? COLORS.amber : COLORS.borderSubtle}`,
          borderRadius: 18,
          padding: "20px 28px",
          boxShadow: activeStep === 3 ? `0 0 34px ${COLORS.amber}44` : "none",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
          <span style={{ fontSize: 19, fontWeight: 700, color: COLORS.textPrimary }}>
            中枢设备状态机 · 实时同步至手机端
          </span>
          <MonoBadge text="WolService" accent={COLORS.amber} active={activeStep === 3} />
        </div>

        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
          {DEVICE_STATES.map((st, idx) => {
            const isCurrent = idx === currentFsmIdx;
            const isPast = idx < currentFsmIdx;
            return (
              <React.Fragment key={st}>
                <div
                  style={{
                    flex: 1,
                    padding: "13px 10px",
                    borderRadius: 12,
                    textAlign: "center",
                    fontFamily: FONTS.mono,
                    fontSize: 17,
                    fontWeight: 700,
                    backgroundColor: isCurrent
                      ? COLORS.amber
                      : isPast
                        ? "rgba(251, 191, 36, 0.16)"
                        : "rgba(15, 23, 42, 0.78)",
                    color: isCurrent
                      ? COLORS.bgDeep
                      : isPast
                        ? COLORS.amber
                        : COLORS.textMuted,
                    border: `1.5px solid ${isCurrent ? COLORS.amber : isPast ? `${COLORS.amber}55` : COLORS.borderSubtle}`,
                    transform: `scale(${isCurrent ? 1.07 : 1})`,
                    boxShadow: isCurrent ? `0 0 22px ${COLORS.amber}66` : "none",
                  }}
                >
                  {st}
                </div>
                {idx < DEVICE_STATES.length - 1 ? (
                  <span style={{ fontFamily: FONTS.mono, color: isPast ? COLORS.amber : COLORS.textMuted, fontSize: 18, fontWeight: 700 }}>
                    →
                  </span>
                ) : null}
              </React.Fragment>
            );
          })}
        </div>
      </div>
    </div>
  );
};
