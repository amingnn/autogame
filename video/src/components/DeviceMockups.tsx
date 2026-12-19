import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import type { FocusState } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import { IconGlyph } from "./DiagramPrimitives";

const useDeviceFocusStyle = (
  state: FocusState,
  beatFrame: number,
  accent: string,
): { style: React.CSSProperties; isActive: boolean; pulse: number } => {
  const { fps } = useVideoConfig();
  const isActive = state === "active";
  const isHidden = state === "hidden";
  const isDim = state === "dim";

  const enter = spring({
    frame: isActive ? beatFrame : 0,
    fps,
    config: { damping: 14, stiffness: 145 },
  });
  const pulse = 0.5 + 0.5 * Math.sin(beatFrame * 0.14);

  return {
    isActive,
    pulse,
    style: {
      opacity: isHidden ? 0 : isActive ? 1 : isDim ? 0.36 : 0.62,
      transform: `translateY(${isActive ? interpolate(enter, [0, 1], [4, -3]) : 0}px) scale(${isActive ? interpolate(enter, [0, 1], [0.992, 1.02]) : 1})`,
      boxShadow: isActive
        ? `0 24px 54px rgba(0, 0, 0, 0.55), 0 0 ${Math.round(18 + pulse * 20)}px ${accent}55`
        : "0 14px 30px rgba(0, 0, 0, 0.35)",
      borderColor: isActive ? accent : "rgba(148, 163, 184, 0.28)",
      zIndex: isActive ? 6 : 2,
    },
  };
};

export type PhoneMode = "idle" | "wakeButton" | "liveProgress" | "offlineConfig";

interface PhoneMockupProps {
  mode: PhoneMode;
  state: FocusState;
  beatFrame?: number;
  statusLabel?: string;
  accent?: string;
  tapFrame?: number;
  progress?: number;
  configSwitched?: boolean;
  style?: React.CSSProperties;
}

export const PhoneMockup: React.FC<PhoneMockupProps> = ({
  mode,
  state,
  beatFrame = 0,
  statusLabel,
  accent = COLORS.amber,
  tapFrame = 28,
  progress = 0.68,
  configSwitched = false,
  style,
}) => {
  const frame = useCurrentFrame();
  const focus = useDeviceFocusStyle(state, beatFrame, accent);

  const rippleActive = mode === "wakeButton" && beatFrame >= tapFrame;
  const rippleProgress = rippleActive
    ? interpolate(beatFrame - tapFrame, [0, 26], [0, 1], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      })
    : 0;
  const buttonPressed =
    mode === "wakeButton" && beatFrame >= tapFrame && beatFrame <= tapFrame + 10;

  return (
    <div
      style={{
        width: 288,
        height: 446,
        borderRadius: 34,
        backgroundColor: "#0B1220",
        border: "2.5px solid rgba(148, 163, 184, 0.32)",
        padding: 12,
        display: "flex",
        flexDirection: "column",
        position: "relative",
        ...focus.style,
        ...style,
      }}
    >
      {/* 顶部刘海/听筒 */}
      <div
        style={{
          display: "flex",
          justifyContent: "center",
          alignItems: "center",
          height: 22,
          marginBottom: 8,
        }}
      >
        <div
          style={{
            width: 72,
            height: 6,
            borderRadius: 999,
            backgroundColor: "rgba(148, 163, 184, 0.25)",
          }}
        />
      </div>

      {/* 屏幕内部 */}
      <div
        style={{
          flex: 1,
          borderRadius: 22,
          backgroundColor: "#0F192E",
          border: `1px solid ${COLORS.borderSubtle}`,
          padding: "16px 16px 14px",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          overflow: "hidden",
        }}
      >
        {/* PWA 顶栏 */}
        <div>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={{ fontSize: 15, fontWeight: 700, color: COLORS.textPrimary }}>
              游伴 PWA
            </span>
            <span
              style={{
                fontFamily: FONTS.mono,
                fontSize: 11,
                color: accent,
                padding: "2px 8px",
                borderRadius: 999,
                backgroundColor: `${accent}20`,
              }}
            >
              {statusLabel ?? (mode === "offlineConfig" ? "PC 离线" : mode === "liveProgress" ? "运行中" : "已就绪")}
            </span>
          </div>
          <div style={{ height: 1, backgroundColor: COLORS.borderSubtle, marginTop: 10 }} />
        </div>

        {/* 不同模式内容 */}
        {mode === "idle" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 12, flex: 1 }}>
            <div style={{ fontSize: 14, color: COLORS.textMuted }}>今日日常</div>
            {["森空岛签到", "MAA", "MaaEnd"].map((name) => (
              <div
                key={name}
                style={{
                  padding: "12px 14px",
                  borderRadius: 12,
                  backgroundColor: "rgba(30, 41, 59, 0.65)",
                  border: `1px solid ${COLORS.borderSubtle}`,
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <span style={{ fontSize: 15, color: COLORS.textPrimary, fontWeight: 600 }}>
                  {name}
                </span>
                <span style={{ fontSize: 12, color: COLORS.textMuted }}>待执行</span>
              </div>
            ))}
          </div>
        ) : null}

        {mode === "wakeButton" ? (
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              gap: 18,
              flex: 1,
            }}
          >
            <div
              style={{
                width: 68,
                height: 68,
                borderRadius: 20,
                backgroundColor: `${accent}1c`,
                border: `1.5px solid ${accent}55`,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <IconGlyph name="power" color={accent} size={32} />
            </div>
            <div style={{ textAlign: "center" }}>
              <div style={{ fontSize: 17, fontWeight: 700, color: COLORS.textPrimary }}>
                主力电脑 · 已关机
              </div>
              <div style={{ fontSize: 13, color: COLORS.textMuted, marginTop: 4 }}>
                经由 NAS 局域网唤醒
              </div>
            </div>

            <div style={{ position: "relative", width: "100%" }}>
              {rippleActive && rippleProgress < 1 ? (
                <div
                  style={{
                    position: "absolute",
                    left: "50%",
                    top: "50%",
                    width: 48,
                    height: 48,
                    borderRadius: "50%",
                    border: `2.5px solid ${COLORS.textPrimary}`,
                    transform: `translate(-50%, -50%) scale(${0.8 + rippleProgress * 3.2})`,
                    opacity: 1 - rippleProgress,
                    pointerEvents: "none",
                  }}
                />
              ) : null}
              <div
                style={{
                  width: "100%",
                  padding: "14px 12px",
                  borderRadius: 14,
                  backgroundColor: accent,
                  color: COLORS.bgDeep,
                  fontWeight: 800,
                  fontSize: 16,
                  textAlign: "center",
                  transform: `scale(${buttonPressed ? 0.94 : 1})`,
                  boxShadow: `0 8px 22px ${accent}55`,
                }}
              >
                {rippleActive ? "指令已发出 ✓" : "一键唤醒并运行"}
              </div>
            </div>
          </div>
        ) : null}

        {mode === "liveProgress" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 12, flex: 1, marginTop: 12 }}>
            <div
              style={{
                padding: "10px 12px",
                borderRadius: 10,
                backgroundColor: "rgba(52, 211, 153, 0.14)",
                border: `1px solid ${COLORS.green}55`,
                display: "flex",
                justifyContent: "space-between",
                fontSize: 13.5,
              }}
            >
              <span style={{ color: COLORS.textPrimary, fontWeight: 600 }}>森空岛签到</span>
              <span style={{ color: COLORS.green, fontWeight: 700 }}>已完成</span>
            </div>

            <div
              style={{
                padding: "10px 12px",
                borderRadius: 10,
                backgroundColor: "rgba(56, 189, 248, 0.12)",
                border: `1px solid ${COLORS.blue}55`,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13.5, marginBottom: 8 }}>
                <span style={{ color: COLORS.textPrimary, fontWeight: 600 }}>MAA 日常</span>
                <span style={{ fontFamily: FONTS.mono, color: COLORS.blue }}>
                  {Math.round(progress * 100)}%
                </span>
              </div>
              <div style={{ height: 7, borderRadius: 999, backgroundColor: "rgba(15, 23, 42, 0.9)", overflow: "hidden" }}>
                <div
                  style={{
                    width: `${Math.round(progress * 100)}%`,
                    height: "100%",
                    borderRadius: 999,
                    backgroundColor: COLORS.blue,
                  }}
                />
              </div>
            </div>

            {/* 迷你按需截图缩略预览 */}
            <div
              style={{
                marginTop: 4,
                borderRadius: 12,
                backgroundColor: "#070E1A",
                border: `1px solid ${COLORS.borderSubtle}`,
                padding: 10,
                flex: 1,
                display: "flex",
                flexDirection: "column",
                justifyContent: "space-between",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11, color: COLORS.textMuted }}>
                <span>实时截图 · JPEG</span>
                <span style={{ color: COLORS.green }}>● 无落盘</span>
              </div>
              <div
                style={{
                  flex: 1,
                  marginTop: 8,
                  borderRadius: 8,
                  background: "linear-gradient(135deg, #1E293B 0%, #0F172A 60%, #172554 100%)",
                  border: `1px solid ${COLORS.blue}33`,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontFamily: FONTS.mono,
                  fontSize: 11,
                  color: COLORS.blue,
                  opacity: 0.78 + 0.22 * Math.sin(frame * 0.12),
                }}
              >
                PC 画面预览
              </div>
            </div>
          </div>
        ) : null}

        {mode === "offlineConfig" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 12, flex: 1, marginTop: 12 }}>
            <div
              style={{
                padding: "9px 12px",
                borderRadius: 10,
                backgroundColor: "rgba(167, 139, 250, 0.12)",
                border: `1px solid ${COLORS.violet}55`,
                fontSize: 13,
                color: COLORS.violet,
                fontWeight: 600,
              }}
            >
              MAA 方案 · 离线编辑
            </div>

            <div
              style={{
                padding: "12px",
                borderRadius: 10,
                backgroundColor: "rgba(30, 41, 59, 0.7)",
                border: `1px solid ${COLORS.borderSubtle}`,
              }}
            >
              <div style={{ fontSize: 12, color: COLORS.textMuted }}>主关卡</div>
              <div
                style={{
                  marginTop: 6,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  fontSize: 15,
                  fontWeight: 700,
                  color: configSwitched ? COLORS.violet : COLORS.textPrimary,
                }}
              >
                <span>{configSwitched ? "活动关 SS-8" : "主线 1-7"}</span>
                <span style={{ fontFamily: FONTS.mono, fontSize: 11, color: COLORS.violet }}>
                  {configSwitched ? "已变更" : "原配置"}
                </span>
              </div>
            </div>

            <div
              style={{
                padding: "12px",
                borderRadius: 10,
                backgroundColor: "rgba(30, 41, 59, 0.7)",
                border: `1px solid ${COLORS.borderSubtle}`,
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
              }}
            >
              <span style={{ fontSize: 14, color: COLORS.textSecondary }}>自动吃理智药</span>
              <div
                style={{
                  width: 42,
                  height: 22,
                  borderRadius: 999,
                  backgroundColor: configSwitched ? COLORS.violet : "#334155",
                  padding: 2,
                  display: "flex",
                  justifyContent: configSwitched ? "flex-end" : "flex-start",
                }}
              >
                <div style={{ width: 18, height: 18, borderRadius: "50%", backgroundColor: COLORS.textPrimary }} />
              </div>
            </div>

            <div
              style={{
                marginTop: "auto",
                padding: "10px 12px",
                borderRadius: 10,
                backgroundColor: configSwitched ? "rgba(52, 211, 153, 0.14)" : "rgba(15, 23, 42, 0.7)",
                border: `1px solid ${configSwitched ? COLORS.green : COLORS.borderSubtle}`,
                fontSize: 13,
                fontWeight: 700,
                color: configSwitched ? COLORS.green : COLORS.textMuted,
                textAlign: "center",
              }}
            >
              {configSwitched ? "已暂存到 NAS 影子" : "等待修改..."}
            </div>
          </div>
        ) : null}

        {/* 底部导航点 */}
        <div
          style={{
            display: "flex",
            justifyContent: "center",
            gap: 8,
            paddingTop: 10,
          }}
        >
          <span style={{ width: 22, height: 4, borderRadius: 999, backgroundColor: accent }} />
          <span style={{ width: 8, height: 4, borderRadius: 999, backgroundColor: COLORS.borderSubtle }} />
          <span style={{ width: 8, height: 4, borderRadius: 999, backgroundColor: COLORS.borderSubtle }} />
        </div>
      </div>
    </div>
  );
};

interface NasBoxMockupProps {
  state: FocusState;
  beatFrame?: number;
  accent?: string;
  actionLabel: string;
  subLabel?: string;
  tags?: string[];
  style?: React.CSSProperties;
}

export const NasBoxMockup: React.FC<NasBoxMockupProps> = ({
  state,
  beatFrame = 0,
  accent = COLORS.green,
  actionLabel,
  subLabel = "纯标准库 · :28864",
  tags = [],
  style,
}) => {
  const focus = useDeviceFocusStyle(state, beatFrame, accent);
  const ledOpacity = 0.45 + 0.55 * focus.pulse;

  return (
    <div
      style={{
        width: 280,
        borderRadius: 22,
        backgroundColor: "#0E1729",
        border: "2px solid rgba(148, 163, 184, 0.28)",
        padding: "20px 22px",
        display: "flex",
        flexDirection: "column",
        gap: 16,
        ...focus.style,
        ...style,
      }}
    >
      {/* 顶栏 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <IconGlyph name="nas" color={accent} size={24} />
          <div>
            <div style={{ fontSize: 19, fontWeight: 700, color: COLORS.textPrimary }}>NAS 中枢</div>
            <div style={{ fontFamily: FONTS.mono, fontSize: 12, color: COLORS.textMuted }}>
              {subLabel}
            </div>
          </div>
        </div>
        <span
          style={{
            width: 11,
            height: 11,
            borderRadius: "50%",
            backgroundColor: accent,
            opacity: focus.isActive ? ledOpacity : 0.6,
            boxShadow: focus.isActive ? `0 0 12px ${accent}` : "none",
          }}
        />
      </div>

      {/* 硬盘槽视觉纹理 */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
        {[0, 1].map((bay) => (
          <div
            key={bay}
            style={{
              height: 76,
              borderRadius: 10,
              backgroundColor: "#08101E",
              border: `1px solid ${COLORS.borderSubtle}`,
              padding: "10px 10px",
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span style={{ fontFamily: FONTS.mono, fontSize: 11, color: COLORS.textMuted }}>
                BAY {bay + 1}
              </span>
              <span
                style={{
                  width: 6,
                  height: 6,
                  borderRadius: "50%",
                  backgroundColor: accent,
                  opacity: bay === 0 ? ledOpacity : 0.5,
                }}
              />
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <div style={{ height: 3, borderRadius: 2, backgroundColor: "rgba(148, 163, 184, 0.16)" }} />
              <div style={{ height: 3, borderRadius: 2, backgroundColor: "rgba(148, 163, 184, 0.16)" }} />
            </div>
          </div>
        ))}
      </div>

      {/* 当前动作状态栏 */}
      <div
        style={{
          padding: "11px 14px",
          borderRadius: 12,
          backgroundColor: focus.isActive ? `${accent}22` : "rgba(15, 23, 42, 0.85)",
          border: `1px solid ${focus.isActive ? accent : COLORS.borderSubtle}`,
          fontSize: 14.5,
          fontWeight: 700,
          color: focus.isActive ? COLORS.textPrimary : accent,
          textAlign: "center",
        }}
      >
        {actionLabel}
      </div>

      {tags.length > 0 ? (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, justifyContent: "center" }}>
          {tags.map((tag) => (
            <span
              key={tag}
              style={{
                fontFamily: FONTS.mono,
                fontSize: 12,
                color: COLORS.textSecondary,
                backgroundColor: "rgba(30, 41, 59, 0.7)",
                border: `1px solid ${COLORS.borderSubtle}`,
                borderRadius: 6,
                padding: "3px 8px",
              }}
            >
              {tag}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
};

export type PcMode = "off" | "booting" | "agentRunning" | "desktopOpen" | "countdown";

interface PcMonitorMockupProps {
  mode: PcMode;
  state: FocusState;
  beatFrame?: number;
  accent?: string;
  progress?: number;
  windowClosing?: boolean;
  muted?: boolean;
  countdownSeconds?: number;
  statusText?: string;
  style?: React.CSSProperties;
}

export const PcMonitorMockup: React.FC<PcMonitorMockupProps> = ({
  mode,
  state,
  beatFrame = 0,
  accent = COLORS.blue,
  progress = 0.56,
  windowClosing = false,
  muted = true,
  countdownSeconds = 60,
  statusText,
  style,
}) => {
  const frame = useCurrentFrame();
  const focus = useDeviceFocusStyle(state, beatFrame, accent);

  const windowScale = windowClosing
    ? interpolate(beatFrame, [24, 48], [1, 0.65], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      })
    : 1;
  const windowOpacity = windowClosing
    ? interpolate(beatFrame, [24, 48], [1, 0], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      })
    : 1;
  const windowClosed = windowClosing && beatFrame > 48;

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        width: 390,
        opacity: focus.style.opacity,
        transform: focus.style.transform,
        zIndex: focus.style.zIndex,
        ...style,
      }}
    >
      {/* 显示器机身 */}
      <div
        style={{
          width: "100%",
          height: 274,
          borderRadius: 20,
          backgroundColor: "#0B1220",
          border: `2.5px solid ${focus.style.borderColor}`,
          boxShadow: focus.style.boxShadow,
          padding: 12,
          display: "flex",
          flexDirection: "column",
        }}
      >
        <div
          style={{
            flex: 1,
            borderRadius: 12,
            backgroundColor: mode === "off" ? "#05080F" : "#0F1A30",
            border: `1px solid ${mode === "off" ? "rgba(148,163,184,0.1)" : COLORS.borderSubtle}`,
            position: "relative",
            overflow: "hidden",
            display: "flex",
            flexDirection: "column",
            justifyContent: "space-between",
          }}
        >
          {mode === "off" ? (
            <div
              style={{
                flex: 1,
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                gap: 10,
                color: "#475569",
              }}
            >
              <IconGlyph name="power" color="#475569" size={34} />
              <span style={{ fontSize: 15, fontWeight: 600 }}>Windows PC · 已关机</span>
            </div>
          ) : null}

          {mode === "booting" ? (
            <div
              style={{
                flex: 1,
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                gap: 14,
              }}
            >
              <div
                style={{
                  width: 44,
                  height: 44,
                  borderRadius: "50%",
                  border: `3.5px solid ${accent}33`,
                  borderTopColor: accent,
                  transform: `rotate(${(frame * 9) % 360}deg)`,
                }}
              />
              <div style={{ fontSize: 16, fontWeight: 700, color: COLORS.textPrimary }}>
                {statusText ?? "收到魔术包 · 正在唤醒"}
              </div>
            </div>
          ) : null}

          {mode === "agentRunning" || mode === "desktopOpen" ? (
            <div style={{ flex: 1, position: "relative", padding: 14 }}>
              {/* 桌面背景常驻提示 */}
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontFamily: FONTS.mono, fontSize: 12, color: COLORS.green, fontWeight: 700 }}>
                  ● Agent 后台运行中
                </span>
                {muted ? (
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12, color: COLORS.amber }}>
                    <IconGlyph name="volumeMute" color={COLORS.amber} size={14} />
                    已静音
                  </span>
                ) : null}
              </div>

              {/* 托盘状态卡片（关窗后仍突出） */}
              <div
                style={{
                  marginTop: 14,
                  padding: "12px 14px",
                  borderRadius: 12,
                  backgroundColor: "rgba(15, 23, 42, 0.88)",
                  border: `1px solid ${windowClosed ? COLORS.green : COLORS.borderSubtle}`,
                  boxShadow: windowClosed ? `0 0 18px ${COLORS.green}40` : "none",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13.5, marginBottom: 8 }}>
                  <span style={{ color: COLORS.textPrimary, fontWeight: 700 }}>
                    {statusText ?? "正在执行 MAA 日常"}
                  </span>
                  <span style={{ fontFamily: FONTS.mono, color: COLORS.blue }}>
                    {Math.round(progress * 100)}%
                  </span>
                </div>
                <div style={{ height: 8, borderRadius: 999, backgroundColor: "#0A1220", overflow: "hidden" }}>
                  <div
                    style={{
                      width: `${Math.round(progress * 100)}%`,
                      height: "100%",
                      borderRadius: 999,
                      background: `linear-gradient(90deg, ${COLORS.blue}, ${COLORS.green})`,
                    }}
                  />
                </div>
              </div>

              {/* 可选弹出的桌面窗口「游伴」 */}
              {mode === "desktopOpen" && !windowClosed ? (
                <div
                  style={{
                    position: "absolute",
                    left: 26,
                    right: 26,
                    top: 40,
                    bottom: 42,
                    borderRadius: 12,
                    backgroundColor: "rgba(22, 33, 56, 0.98)",
                    border: `1.5px solid ${COLORS.violet}`,
                    boxShadow: "0 14px 32px rgba(0, 0, 0, 0.55)",
                    padding: "10px 14px",
                    opacity: windowOpacity,
                    transform: `scale(${windowScale})`,
                    display: "flex",
                    flexDirection: "column",
                    justifyContent: "space-between",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <span style={{ fontSize: 13, fontWeight: 700, color: COLORS.textPrimary }}>
                      游伴桌面端（控制面板）
                    </span>
                    <span
                      style={{
                        width: 18,
                        height: 18,
                        borderRadius: 4,
                        backgroundColor: windowClosing && beatFrame >= 14 ? COLORS.rose : "rgba(148,163,184,0.2)",
                        color: COLORS.textPrimary,
                        fontSize: 12,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        fontWeight: 700,
                      }}
                    >
                      ×
                    </span>
                  </div>
                  <div style={{ fontSize: 12.5, color: COLORS.textSecondary }}>
                    复用 Agent IPC 状态快照
                  </div>
                  <div style={{ height: 6, borderRadius: 999, backgroundColor: "#0A1220", overflow: "hidden" }}>
                    <div
                      style={{
                        width: `${Math.round(progress * 100)}%`,
                        height: "100%",
                        backgroundColor: COLORS.violet,
                      }}
                    />
                  </div>
                </div>
              ) : null}

              {windowClosed ? (
                <div
                  style={{
                    marginTop: 18,
                    padding: "10px 12px",
                    borderRadius: 10,
                    backgroundColor: "rgba(52, 211, 153, 0.16)",
                    border: `1px solid ${COLORS.green}`,
                    textAlign: "center",
                    fontSize: 14,
                    fontWeight: 700,
                    color: COLORS.green,
                  }}
                >
                  窗口已关闭 · 后台任务继续运行 ✓
                </div>
              ) : null}
            </div>
          ) : null}

          {mode === "countdown" ? (
            <div
              style={{
                flex: 1,
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                gap: 12,
              }}
            >
              <div style={{ fontFamily: FONTS.mono, fontSize: 40, fontWeight: 800, color: accent }}>
                {countdownSeconds}s
              </div>
              <div style={{ fontSize: 15, color: COLORS.textPrimary, fontWeight: 600 }}>
                完成后自动进入睡眠
              </div>
              <div
                style={{
                  marginTop: 4,
                  padding: "6px 18px",
                  borderRadius: 999,
                  backgroundColor: "rgba(251, 113, 133, 0.18)",
                  border: `1px solid ${COLORS.rose}`,
                  color: COLORS.rose,
                  fontSize: 13.5,
                  fontWeight: 700,
                }}
              >
                桌面 / 手机随时取消
              </div>
            </div>
          ) : null}

          {/* 底部 Windows 任务栏 + 系统托盘 */}
          {mode !== "off" ? (
            <div
              style={{
                height: 28,
                backgroundColor: "rgba(7, 13, 25, 0.92)",
                borderTop: `1px solid ${COLORS.borderSubtle}`,
                padding: "0 12px",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
              }}
            >
              <span style={{ fontFamily: FONTS.mono, fontSize: 11, color: COLORS.textMuted }}>
                Win 11
              </span>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span
                  style={{
                    width: 8,
                    height: 8,
                    borderRadius: "50%",
                    backgroundColor: mode === "booting" ? COLORS.amber : COLORS.green,
                    boxShadow: mode === "agentRunning" || windowClosed ? `0 0 8px ${COLORS.green}` : "none",
                  }}
                />
                <span style={{ fontSize: 11, color: COLORS.textSecondary, fontWeight: 600 }}>
                  托盘 Agent
                </span>
              </div>
            </div>
          ) : null}
        </div>
      </div>

      {/* 显示器支架与底座 */}
      <div style={{ width: 66, height: 18, backgroundColor: "#1E293B" }} />
      <div
        style={{
          width: 152,
          height: 10,
          borderRadius: 999,
          backgroundColor: "#334155",
        }}
      />
    </div>
  );
};
