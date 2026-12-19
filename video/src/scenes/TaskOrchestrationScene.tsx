import React from "react";
import { interpolate } from "remotion";
import { CodeWindow, FocusCard, MonoBadge, Pill } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

const REGISTRY_LINES = [
  "TASK_DEFINITIONS = {",
  '    "skyland_sign": TaskDefinition(',
  "        default_daily_limit=1, quota_reset_hour=0,",
  "    ),",
  '    "maa": TaskDefinition(',
  "        default_daily_limit=2, quota_reset_hour=4,",
  '        completion_process_names=("MAA.exe", ...),',
  "    ),",
  '    "maaend": TaskDefinition(failure_timeout=15),',
  "}",
];

const STATES = ["disabled", "cooldown", "pending", "starting", "running", "completed", "failed", "timed_out"];

export const TaskOrchestrationScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame, beatProgress, getStepState } = useSceneBeat(scene);

  const serialP1 = activeStep === 2 ? interpolate(beatProgress, [0.0, 0.35], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" }) : 1;
  const serialP2 = activeStep === 2 ? interpolate(beatProgress, [0.35, 0.72], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" }) : 1;
  const serialP3 = activeStep === 2 ? interpolate(beatProgress, [0.72, 1.0], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" }) : 0.7;

  const parP1 = activeStep === 2 ? interpolate(beatProgress, [0.0, 0.25], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" }) : 1;
  const parP2 = activeStep === 2 ? interpolate(beatProgress, [0.1, 0.55], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" }) : 1;
  const parP3 = activeStep === 2 ? interpolate(beatProgress, [0.22, 0.65], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" }) : 1;

  const activeStateIdx = activeStep === 1 ? Math.floor(beatProgress * 6) + 1 : 4;

  return (
    <div style={{ display: "grid", gridTemplateColumns: "0.96fr 1.04fr", gap: 30, height: "100%" }}>
      {/* 左：registry.py 统一声明 */}
      <FocusCard
        title="统一任务注册表"
        badge="registry.py"
        icon="layers"
        accent={COLORS.blue}
        state={getStepState(0, "spotlight")}
        beatFrame={beatFrame}
        style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", height: "100%" }}
      >
        <CodeWindow
          filename="autogame/registry.py"
          lines={REGISTRY_LINES}
          highlightLines={activeStep === 0 ? [2, 3, 5, 6, 7, 9] : []}
          accent={COLORS.blue}
        />

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 14, marginTop: 18 }}>
          {[
            { label: "适配器工厂", sub: "按需延迟导入", c: COLORS.blue },
            { label: "每日额度", sub: "北京时间周期", c: COLORS.amber },
            { label: "清理进程名", sub: "结束后自动回收", c: COLORS.green },
          ].map((item) => (
            <div
              key={item.label}
              style={{
                padding: "14px 12px",
                borderRadius: 12,
                backgroundColor: COLORS.bgCardAlt,
                border: `1px solid ${item.c}44`,
                textAlign: "center",
              }}
            >
              <div style={{ fontSize: 17, fontWeight: 700, color: item.c }}>{item.label}</div>
              <div style={{ fontSize: 14, color: COLORS.textMuted, marginTop: 4 }}>{item.sub}</div>
            </div>
          ))}
        </div>
      </FocusCard>

      {/* 右：额度与八态 + 串并行进度条动画对比 */}
      <div style={{ display: "flex", flexDirection: "column", gap: 24, height: "100%" }}>
        <FocusCard
          title="北京时间额度与八态流转"
          badge="task_policy.py"
          icon="clock"
          accent={COLORS.amber}
          state={getStepState(1, "spotlight")}
          beatFrame={beatFrame}
          style={{ flex: 1, display: "flex", flexDirection: "column", justifyContent: "space-between" }}
        >
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>
            <div
              style={{
                padding: "16px 18px",
                borderRadius: 14,
                backgroundColor: COLORS.bgCardAlt,
                border: `1px solid ${COLORS.amber}44`,
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
              }}
            >
              <div>
                <div style={{ fontSize: 18, fontWeight: 700 }}>森空岛签到</div>
                <div style={{ fontSize: 14, color: COLORS.textMuted, marginTop: 4 }}>每日限 1 次</div>
              </div>
              <MonoBadge text="00:00 重置" accent={COLORS.amber} active={activeStep === 1} />
            </div>

            <div
              style={{
                padding: "16px 18px",
                borderRadius: 14,
                backgroundColor: COLORS.bgCardAlt,
                border: `1px solid ${COLORS.blue}44`,
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
              }}
            >
              <div>
                <div style={{ fontSize: 18, fontWeight: 700 }}>MAA</div>
                <div style={{ fontSize: 14, color: COLORS.textMuted, marginTop: 4 }}>默认每日 2 次</div>
              </div>
              <MonoBadge text="04:00 重置" accent={COLORS.blue} active={activeStep === 1} />
            </div>
          </div>

          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 14 }}>
            {STATES.map((st, idx) => (
              <Pill
                key={st}
                text={st}
                accent={
                  st === "completed" || st === "running"
                    ? COLORS.green
                    : st === "cooldown"
                      ? COLORS.amber
                      : st === "failed" || st === "timed_out"
                        ? COLORS.rose
                        : COLORS.blue
                }
                active={activeStep === 1 && idx === activeStateIdx}
              />
            ))}
          </div>
        </FocusCard>

        <FocusCard
          title="串行与错峰并行编排"
          badge="batch_executor.py"
          icon="bolt"
          accent={COLORS.green}
          state={getStepState(2, "spotlight")}
          beatFrame={beatFrame}
          style={{ flex: 1, display: "flex", flexDirection: "column", justifyContent: "space-between" }}
        >
          {/* 串行 */}
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 15 }}>
              <span style={{ fontWeight: 700, color: COLORS.textPrimary }}>串行依次执行</span>
              <span style={{ fontFamily: FONTS.mono, color: COLORS.textMuted }}>稳妥低负载</span>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "0.7fr 1.15fr 1.15fr", gap: 8, height: 28 }}>
              <div style={{ borderRadius: 8, backgroundColor: "#0B1324", overflow: "hidden" }}>
                <div style={{ width: `${Math.round(serialP1 * 100)}%`, height: "100%", backgroundColor: COLORS.amber }} />
              </div>
              <div style={{ borderRadius: 8, backgroundColor: "#0B1324", overflow: "hidden" }}>
                <div style={{ width: `${Math.round(serialP2 * 100)}%`, height: "100%", backgroundColor: COLORS.blue }} />
              </div>
              <div style={{ borderRadius: 8, backgroundColor: "#0B1324", overflow: "hidden" }}>
                <div style={{ width: `${Math.round(serialP3 * 100)}%`, height: "100%", backgroundColor: COLORS.violet }} />
              </div>
            </div>
          </div>

          {/* 错峰并行 */}
          <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 15 }}>
              <span style={{ fontWeight: 700, color: COLORS.green }}>按延迟错峰并行</span>
              <span style={{ fontFamily: FONTS.mono, color: COLORS.green }}>总耗时更短</span>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <div style={{ height: 14, borderRadius: 6, backgroundColor: "#0B1324", position: "relative" }}>
                <div style={{ position: "absolute", left: "0%", width: `${Math.round(parP1 * 34)}%`, height: "100%", borderRadius: 6, backgroundColor: COLORS.amber }} />
              </div>
              <div style={{ height: 14, borderRadius: 6, backgroundColor: "#0B1324", position: "relative" }}>
                <div style={{ position: "absolute", left: "12%", width: `${Math.round(parP2 * 52)}%`, height: "100%", borderRadius: 6, backgroundColor: COLORS.blue }} />
              </div>
              <div style={{ height: 14, borderRadius: 6, backgroundColor: "#0B1324", position: "relative" }}>
                <div style={{ position: "absolute", left: "26%", width: `${Math.round(parP3 * 52)}%`, height: "100%", borderRadius: 6, backgroundColor: COLORS.violet }} />
              </div>
            </div>
          </div>
        </FocusCard>
      </div>
    </div>
  );
};
