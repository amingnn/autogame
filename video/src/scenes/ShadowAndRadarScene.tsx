import React from "react";
import { PhoneMockup } from "../components/DeviceMockups";
import { FocusCard, MonoBadge, Pill } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

export const ShadowAndRadarScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { frame, activeStep, beatFrame, beatProgress } = useSceneBeat(scene);

  const isShadowSide = activeStep <= 1;
  const configSwitched = activeStep >= 1 || beatProgress > 0.32;
  const radarAngle = (frame * 3.8) % 360;

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1.06fr 0.94fr", gap: 30, height: "100%" }}>
      {/* 左：配置影子（离线改配 -> 安全写回） */}
      <FocusCard
        title="配置影子 · 关机也能改参数"
        badge="hub-shadow.json"
        icon="patch"
        accent={COLORS.violet}
        state={isShadowSide ? "active" : "dim"}
        beatFrame={beatFrame}
        style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", height: "100%" }}
      >
        <div style={{ display: "flex", gap: 24, alignItems: "center", flex: 1 }}>
          <PhoneMockup
            mode="offlineConfig"
            state={activeStep === 0 ? "active" : "done"}
            beatFrame={beatFrame}
            accent={COLORS.violet}
            configSwitched={configSwitched}
            statusLabel="PC 离线"
            style={{ width: 256, height: 400, flexShrink: 0 }}
          />

          <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: 16 }}>
            {/* Step 0 焦点：Desired 暂存 + 409 */}
            <div
              style={{
                padding: "16px 18px",
                borderRadius: 14,
                backgroundColor: activeStep === 0 ? "rgba(167, 139, 250, 0.18)" : COLORS.bgCardAlt,
                border: `${activeStep === 0 ? 2 : 1}px solid ${activeStep === 0 ? COLORS.violet : COLORS.borderSubtle}`,
                boxShadow: activeStep === 0 ? `0 0 20px ${COLORS.violet}44` : "none",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontSize: 18, fontWeight: 700, color: COLORS.textPrimary }}>1. 离线暂存补丁</span>
                <MonoBadge text="HTTP 409" accent={COLORS.violet} active={activeStep === 0} />
              </div>
              <div style={{ fontSize: 15, color: COLORS.textSecondary, marginTop: 8 }}>
                Reported / Desired 双视图 · 版本号防并发覆盖
              </div>
            </div>

            {/* Step 1 焦点：四步安全写回 */}
            <div
              style={{
                padding: "16px 18px",
                borderRadius: 14,
                backgroundColor: activeStep === 1 ? "rgba(52, 211, 153, 0.16)" : COLORS.bgCardAlt,
                border: `${activeStep === 1 ? 2 : 1}px solid ${activeStep === 1 ? COLORS.green : COLORS.borderSubtle}`,
                boxShadow: activeStep === 1 ? `0 0 20px ${COLORS.green}44` : "none",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontSize: 18, fontWeight: 700, color: COLORS.textPrimary }}>2. 开机安全写回</span>
                <MonoBadge text="config_sync.py" accent={COLORS.green} active={activeStep === 1} />
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginTop: 12 }}>
                {["过滤 Token / CDK", "确认脚本未运行", "先备份 .bak", "原子写回 + /ack"].map((item) => (
                  <div
                    key={item}
                    style={{
                      padding: "8px 10px",
                      borderRadius: 8,
                      backgroundColor: "rgba(9, 14, 26, 0.72)",
                      fontSize: 13.5,
                      color: activeStep === 1 ? COLORS.green : COLORS.textSecondary,
                      fontWeight: 600,
                      textAlign: "center",
                    }}
                  >
                    {item}
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>

        <div style={{ display: "flex", gap: 10, justifyContent: "center" }}>
          <Pill text="游伴配置" accent={COLORS.violet} />
          <Pill text="MAA gui.new.json" accent={COLORS.blue} />
          <Pill text="MaaEnd mxu-MaaEnd.json" accent={COLORS.green} />
        </div>
      </FocusCard>

      {/* 右：更新雷达与大版本强更归因 */}
      <FocusCard
        title="更新雷达 · 四方版本巡检"
        badge="update_radar.py"
        icon="radar"
        accent={COLORS.rose}
        state={!isShadowSide ? "active" : "dim"}
        beatFrame={beatFrame}
        style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", height: "100%" }}
      >
        {/* 旋转雷达圆盘可视化 */}
        <div style={{ display: "flex", alignItems: "center", gap: 26, marginTop: 8 }}>
          <div style={{ position: "relative", width: 210, height: 210, flexShrink: 0 }}>
            <svg width="210" height="210" viewBox="0 0 210 210">
              <circle cx="105" cy="105" r="96" fill="rgba(251, 113, 133, 0.06)" stroke={`${COLORS.rose}44`} strokeWidth="1.5" />
              <circle cx="105" cy="105" r="64" fill="none" stroke={`${COLORS.rose}33`} strokeWidth="1.2" />
              <circle cx="105" cy="105" r="32" fill="none" stroke={`${COLORS.rose}33`} strokeWidth="1.2" />
              <line x1="9" y1="105" x2="201" y2="105" stroke={`${COLORS.rose}25`} />
              <line x1="105" y1="9" x2="105" y2="201" stroke={`${COLORS.rose}25`} />

              {/* 扫描扇形 */}
              <g transform={`rotate(${radarAngle} 105 105)`}>
                <path
                  d="M 105 105 L 105 9 A 96 96 0 0 1 178 43 Z"
                  fill={`${COLORS.rose}38`}
                />
                <line x1="105" y1="105" x2="105" y2="9" stroke={COLORS.rose} strokeWidth="2.5" />
              </g>

              {/* 4 个监测点 */}
              <circle cx="145" cy="58" r="6" fill={COLORS.amber} />
              <circle cx="62" cy="70" r="5" fill={COLORS.blue} />
              <circle cx="148" cy="150" r="6" fill={COLORS.rose} />
              <circle cx="68" cy="146" r="5" fill={COLORS.green} />
            </svg>
          </div>

          <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: 11 }}>
            {[
              { name: "明日方舟 强更 / 热更", c: COLORS.rose },
              { name: "PRTS 活动关候选", c: COLORS.amber },
              { name: "终末地 版本 / 预下载", c: COLORS.blue },
              { name: "MAA & MaaEnd 新版", c: COLORS.green },
            ].map((src) => (
              <div
                key={src.name}
                style={{
                  padding: "10px 14px",
                  borderRadius: 10,
                  backgroundColor: COLORS.bgCardAlt,
                  borderLeft: `4px solid ${src.c}`,
                  fontSize: 16,
                  fontWeight: 600,
                  color: activeStep === 2 ? COLORS.textPrimary : COLORS.textSecondary,
                }}
              >
                {src.name}
              </div>
            ))}
          </div>
        </div>

        {/* 强更告警与自动策略 */}
        <div
          style={{
            padding: "18px 20px",
            borderRadius: 14,
            backgroundColor: activeStep === 3 ? "rgba(251, 113, 133, 0.18)" : COLORS.bgCardAlt,
            border: `${activeStep === 3 ? 2 : 1}px solid ${activeStep === 3 ? COLORS.rose : COLORS.borderSubtle}`,
            boxShadow: activeStep === 3 ? `0 0 24px ${COLORS.rose}44` : "none",
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
            <span style={{ fontSize: 18, fontWeight: 700, color: COLORS.rose }}>
              识别到大版本强更时
            </span>
            <MonoBadge text="pending_major_updates" accent={COLORS.rose} active={activeStep === 3} />
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <div style={{ padding: "12px 14px", borderRadius: 10, backgroundColor: "rgba(9, 14, 26, 0.72)" }}>
              <div style={{ fontSize: 16, fontWeight: 700, color: COLORS.amber }}>战报自动归因</div>
              <div style={{ fontFamily: FONTS.mono, fontSize: 13, color: COLORS.textMuted, marginTop: 4 }}>
                附带 [原因归纳] 段落
              </div>
            </div>
            <div style={{ padding: "12px 14px", borderRadius: 10, backgroundColor: "rgba(9, 14, 26, 0.72)" }}>
              <div style={{ fontSize: 16, fontWeight: 700, color: COLORS.green }}>可选自动跳过</div>
              <div style={{ fontSize: 13, color: COLORS.textMuted, marginTop: 4 }}>
                避免开机无意义空耗
              </div>
            </div>
          </div>
        </div>
      </FocusCard>
    </div>
  );
};
