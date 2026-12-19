import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { ArchCard, Pill } from "../components/DiagramPrimitives";
import { COLORS, FONTS } from "../theme";

const LOOP_STEPS = [
  {
    step: "01",
    title: "唤醒开机",
    detail: "NAS 定时调度或手机一键发送 WOL 魔术包",
    color: COLORS.amber,
  },
  {
    step: "02",
    title: "Agent 上线",
    detail: "Windows 无界面静默自启，建立心跳与长轮询",
    color: COLORS.blue,
  },
  {
    step: "03",
    title: "应用补丁",
    detail: "消费配置影子，备份并原子更新游伴与脚本配置",
    color: COLORS.violet,
  },
  {
    step: "04",
    title: "静音清日常",
    detail: "按北京时间额度编排森空岛 / MAA / MaaEnd",
    color: COLORS.green,
  },
  {
    step: "05",
    title: "战报与归因",
    detail: "汇总日志与更新雷达，推送 Server 酱战报",
    color: COLORS.rose,
  },
  {
    step: "06",
    title: "清理与休眠",
    detail: "清理外部进程树、恢复音量、倒计时睡眠或关机",
    color: COLORS.blue,
  },
];

export const ClosingScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  return (
    <div style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", height: "100%" }}>
      {/* 上半部：6 步无人值守全自动闭环 */}
      <div
        style={{
          backgroundColor: "rgba(11, 19, 36, 0.78)",
          border: `1px solid ${COLORS.borderSubtle}`,
          borderRadius: 20,
          padding: "28px 30px",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 24 }}>
          <div style={{ fontSize: 26, fontWeight: 700 }}>无人值守全自动闭环</div>
          <Pill text="End-to-End Automation" accent={COLORS.green} />
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: 16 }}>
          {LOOP_STEPS.map((item, idx) => {
            const enter = spring({
              frame: Math.max(0, frame - (10 + idx * 14)),
              fps,
              config: { damping: 16, stiffness: 120 },
            });
            return (
              <div
                key={item.step}
                style={{
                  backgroundColor: COLORS.bgCardAlt,
                  border: `1px solid ${item.color}55`,
                  borderTop: `4px solid ${item.color}`,
                  borderRadius: 14,
                  padding: "18px 16px",
                  minHeight: 200,
                  display: "flex",
                  flexDirection: "column",
                  justifyContent: "space-between",
                  opacity: enter,
                  transform: `translateY(${interpolate(enter, [0, 1], [22, 0])}px)`,
                }}
              >
                <div>
                  <div style={{ fontFamily: FONTS.mono, fontSize: 16, fontWeight: 700, color: item.color }}>
                    STEP {item.step}
                  </div>
                  <div style={{ fontSize: 22, fontWeight: 700, color: COLORS.textPrimary, marginTop: 8 }}>
                    {item.title}
                  </div>
                </div>
                <div style={{ fontSize: 15, color: COLORS.textSecondary, lineHeight: 1.5 }}>
                  {item.detail}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 下半部：架构总结三张卡片 */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 24, marginTop: 24 }}>
        <ArchCard title="清晰的分层与契约" badge="Maintainable" accent={COLORS.blue} delay={75}>
          <div style={{ fontSize: 17, color: COLORS.textSecondary, lineHeight: 1.6 }}>
            `main.py` 统一入口、`autogame/` 单向依赖、`wol/` 纯标准库零依赖，桌面与后台靠本机 IPC 无缝协同。
          </div>
        </ArchCard>

        <ArchCard title="极简的任务扩展方式" badge="Extensible" accent={COLORS.green} delay={88}>
          <div style={{ fontSize: 17, color: COLORS.textSecondary, lineHeight: 1.6 }}>
            新增游戏日常只需复用 `ProcessScriptAdapter` 或实现 `TaskAdapter`，再在 `registry.py` 注册即可接入全链路。
          </div>
        </ArchCard>

        <ArchCard title="AutoGame（游伴）" badge="v0.4.0" accent={COLORS.amber} delay={100}>
          <div style={{ fontSize: 17, color: COLORS.textSecondary, lineHeight: 1.6 }}>
            兼顾「有 NAS 全自动远控」与「无 NAS 本机计划任务兜底」，让游戏日常稳定省心。感谢观看！
          </div>
        </ArchCard>
      </div>
    </div>
  );
};
