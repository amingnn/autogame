import React from "react";
import { interpolate, spring, useVideoConfig } from "remotion";
import { FocusCard, IconGlyph, MonoBadge, Pill } from "../components/DiagramPrimitives";
import type { IconName } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

const LOOP_STEPS: Array<{
  num: string;
  title: string;
  sub: string;
  icon: IconName;
  color: string;
  beatStep: number;
}> = [
  { num: "01", title: "唤醒开机", sub: "WOL 魔术包", icon: "phone", color: COLORS.amber, beatStep: 0 },
  { num: "02", title: "Agent 上线", sub: "心跳 + 长轮询", icon: "agent", color: COLORS.blue, beatStep: 0 },
  { num: "03", title: "应用补丁", sub: "备份原子写回", icon: "patch", color: COLORS.violet, beatStep: 1 },
  { num: "04", title: "静音清日常", sub: "北京时间额度", icon: "volumeMute", color: COLORS.green, beatStep: 1 },
  { num: "05", title: "战报归因", sub: "Server 酱推送", icon: "bell", color: COLORS.rose, beatStep: 1 },
  { num: "06", title: "清理休眠", sub: "可取消倒计时", icon: "power", color: COLORS.blue, beatStep: 2 },
];

export const ClosingScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame } = useSceneBeat(scene);
  const { fps } = useVideoConfig();

  return (
    <div style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", height: "100%", gap: 26 }}>
      {/* 上半部：6 步全自动闭环 */}
      <div
        style={{
          backgroundColor: "rgba(11, 19, 36, 0.78)",
          border: `1px solid ${COLORS.borderSubtle}`,
          borderRadius: 22,
          padding: "30px 30px",
          flex: 1,
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 24 }}>
          <div style={{ fontSize: 26, fontWeight: 700, color: COLORS.textPrimary }}>
            无人值守全自动闭环
          </div>
          <Pill text="从唤醒到休眠" accent={COLORS.green} active={activeStep === 3} />
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: 18 }}>
          {LOOP_STEPS.map((item) => {
            const isHighlighted = activeStep === 3 || item.beatStep === activeStep;
            const isDone = activeStep > item.beatStep && activeStep < 3;
            const pop = spring({
              frame: isHighlighted ? beatFrame : 0,
              fps,
              config: { damping: 14, stiffness: 150 },
            });

            return (
              <div
                key={item.num}
                style={{
                  backgroundColor: isHighlighted ? "rgba(18, 28, 49, 0.96)" : COLORS.bgCardAlt,
                  border: `${isHighlighted ? 2 : 1}px solid ${isHighlighted ? item.color : isDone ? `${item.color}66` : COLORS.borderSubtle}`,
                  borderTop: `4px solid ${isHighlighted || isDone ? item.color : COLORS.borderSubtle}`,
                  borderRadius: 16,
                  padding: "24px 18px",
                  minHeight: 330,
                  display: "flex",
                  flexDirection: "column",
                  justifyContent: "space-between",
                  opacity: isHighlighted ? 1 : isDone ? 0.65 : 0.34,
                  transform: `translateY(${isHighlighted ? interpolate(pop, [0, 1], [6, -6]) : 0}px) scale(${isHighlighted ? 1.03 : 1})`,
                  boxShadow: isHighlighted ? `0 18px 36px rgba(0,0,0,0.45), 0 0 24px ${item.color}44` : "none",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontFamily: FONTS.mono, fontSize: 15, fontWeight: 700, color: item.color }}>
                    {item.num}
                  </span>
                  <div
                    style={{
                      width: 38,
                      height: 38,
                      borderRadius: 10,
                      backgroundColor: `${item.color}20`,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                    }}
                  >
                    <IconGlyph name={item.icon} color={item.color} size={20} />
                  </div>
                </div>

                <div>
                  <div style={{ fontSize: 22, fontWeight: 700, color: COLORS.textPrimary }}>
                    {item.title}
                  </div>
                  <div style={{ fontSize: 15, color: COLORS.textSecondary, marginTop: 6 }}>
                    {item.sub}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 下半部：双模式兜底 + 扩展性收尾 */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 26, height: 196 }}>
        <FocusCard
          title="双调度模式兜底"
          badge="NAS / Local"
          icon="clock"
          accent={COLORS.amber}
          state={activeStep === 2 ? "active" : activeStep === 3 ? "done" : "dim"}
          beatFrame={beatFrame}
        >
          <div style={{ fontSize: 17.5, color: COLORS.textSecondary, lineHeight: 1.65 }}>
            有 NAS 走中枢全自动远控；无 NAS 随时切回 Windows 本机计划任务。
          </div>
        </FocusCard>

        <FocusCard
          title="极简任务扩展"
          badge="registry.py"
          icon="layers"
          accent={COLORS.green}
          state={activeStep === 3 ? "active" : "dim"}
          beatFrame={beatFrame}
        >
          <div style={{ fontSize: 17.5, color: COLORS.textSecondary, lineHeight: 1.65 }}>
            新增日常只需实现适配器并注册 TaskDefinition，即刻接入全链路。
          </div>
        </FocusCard>

        <FocusCard
          title="AutoGame（游伴）"
          badge="感谢观看"
          icon="check"
          accent={COLORS.blue}
          state={activeStep === 3 ? "active" : "dim"}
          beatFrame={beatFrame}
          style={{ display: "flex", flexDirection: "column", justifyContent: "space-between" }}
        >
          <div style={{ fontSize: 17.5, color: COLORS.textSecondary }}>
            分层克制 · 协议清晰 · 稳定省心
          </div>
          <div style={{ display: "flex", gap: 10 }}>
            <MonoBadge text="autogame/" accent={COLORS.blue} active={activeStep === 3} />
            <MonoBadge text="wol/" accent={COLORS.amber} active={activeStep === 3} />
            <MonoBadge text="v0.4.0" accent={COLORS.green} />
          </div>
        </FocusCard>
      </div>
    </div>
  );
};
