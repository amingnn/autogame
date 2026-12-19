import React from "react";
import { AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

interface CanvasShellProps {
  scene: SceneTiming;
  allScenes: SceneTiming[];
  accentColor: string;
  children: React.ReactNode;
}

export const CanvasShell: React.FC<CanvasShellProps> = ({
  scene,
  allScenes,
  accentColor,
  children,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const headerEnter = spring({
    frame,
    fps,
    config: { damping: 18, stiffness: 120 },
  });

  const fadeOut = interpolate(
    frame,
    [Math.max(0, scene.durationInFrames - 12), scene.durationInFrames],
    [1, 0],
    { extrapolateLeft: "clamp", extrapolateRight: "clamp" },
  );

  const activeCue = scene.cues.find(
    (cue) => frame >= cue.startFrame && frame <= cue.endFrame,
  );
  const cueOpacity = activeCue
    ? interpolate(
        frame - activeCue.startFrame,
        [0, 6],
        [0, 1],
        { extrapolateLeft: "clamp", extrapolateRight: "clamp" },
      )
    : 0;

  return (
    <AbsoluteFill
      style={{
        backgroundColor: COLORS.bgDeep,
        backgroundImage: `
          radial-gradient(circle at 18% 12%, ${accentColor}22 0%, transparent 45%),
          radial-gradient(circle at 86% 84%, rgba(56, 189, 248, 0.13) 0%, transparent 42%),
          linear-gradient(to right, rgba(148, 163, 184, 0.045) 1px, transparent 1px),
          linear-gradient(to bottom, rgba(148, 163, 184, 0.045) 1px, transparent 1px)
        `,
        backgroundSize: "100% 100%, 100% 100%, 48px 48px, 48px 48px",
        fontFamily: FONTS.sans,
        color: COLORS.textPrimary,
        opacity: fadeOut,
      }}
    >
      {/* 顶部精简章节导航 */}
      <div
        style={{
          position: "absolute",
          top: 30,
          left: 64,
          right: 64,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          zIndex: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
          <div
            style={{
              width: 10,
              height: 10,
              borderRadius: "50%",
              backgroundColor: accentColor,
              boxShadow: `0 0 12px ${accentColor}`,
            }}
          />
          <span
            style={{
              fontFamily: FONTS.mono,
              fontSize: 17,
              fontWeight: 700,
              letterSpacing: "0.08em",
              color: COLORS.textSecondary,
            }}
          >
            AUTOGAME · 架构解析
          </span>
        </div>

        {/* 9 幕紧凑进度条：仅当前幕展开显示标题 */}
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {allScenes.map((item) => {
            const isActive = item.id === scene.id;
            const isPast = item.index < scene.index;
            return (
              <div
                key={item.id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: isActive ? 8 : 0,
                  height: 30,
                  padding: isActive ? "0 14px" : "0 10px",
                  borderRadius: 999,
                  backgroundColor: isActive
                    ? `${accentColor}26`
                    : isPast
                      ? "rgba(148, 163, 184, 0.16)"
                      : "rgba(15, 23, 42, 0.72)",
                  border: `1px solid ${
                    isActive
                      ? accentColor
                      : isPast
                        ? "rgba(148, 163, 184, 0.35)"
                        : COLORS.borderSubtle
                  }`,
                }}
              >
                <span
                  style={{
                    fontFamily: FONTS.mono,
                    fontSize: 12.5,
                    fontWeight: 700,
                    color: isActive
                      ? accentColor
                      : isPast
                        ? COLORS.textSecondary
                        : COLORS.textMuted,
                  }}
                >
                  {String(item.index).padStart(2, "0")}
                </span>
                {isActive ? (
                  <span
                    style={{
                      fontSize: 14,
                      fontWeight: 700,
                      color: COLORS.textPrimary,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {item.title}
                  </span>
                ) : null}
              </div>
            );
          })}
        </div>
      </div>

      {/* 场景标题栏 */}
      <div
        style={{
          position: "absolute",
          top: 86,
          left: 64,
          right: 64,
          display: "flex",
          alignItems: "baseline",
          gap: 18,
          transform: `translateY(${interpolate(headerEnter, [0, 1], [14, 0])}px)`,
          opacity: headerEnter,
        }}
      >
        <span
          style={{
            fontFamily: FONTS.mono,
            fontSize: 23,
            fontWeight: 700,
            color: accentColor,
          }}
        >
          {String(scene.index).padStart(2, "0")} / {String(allScenes.length).padStart(2, "0")}
        </span>
        <h1
          style={{
            margin: 0,
            fontSize: 40,
            fontWeight: 700,
            letterSpacing: "0.01em",
            color: COLORS.textPrimary,
          }}
        >
          {scene.title}
        </h1>
        <span
          style={{
            fontSize: 22,
            color: COLORS.textMuted,
            fontWeight: 400,
          }}
        >
          — {scene.subtitle}
        </span>
      </div>

      {/* 主画布安全区域 */}
      <div
        style={{
          position: "absolute",
          top: 162,
          left: 64,
          right: 64,
          bottom: 128,
        }}
      >
        {children}
      </div>

      {/* 底部单行字幕条 */}
      {activeCue ? (
        <div
          style={{
            position: "absolute",
            left: 80,
            right: 80,
            bottom: 32,
            display: "flex",
            justifyContent: "center",
            pointerEvents: "none",
            opacity: cueOpacity,
          }}
        >
          <div
            style={{
              backgroundColor: "rgba(7, 13, 25, 0.9)",
              border: `1px solid ${accentColor}44`,
              borderRadius: 14,
              padding: "13px 30px",
              fontSize: 27,
              fontWeight: 500,
              lineHeight: 1.4,
              color: COLORS.textPrimary,
              textAlign: "center",
              boxShadow: "0 12px 32px rgba(0, 0, 0, 0.5)",
              whiteSpace: "nowrap",
              maxWidth: 1680,
            }}
          >
            {activeCue.text}
          </div>
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
