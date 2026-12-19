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

  return (
    <AbsoluteFill
      style={{
        backgroundColor: COLORS.bgDeep,
        backgroundImage: `
          radial-gradient(circle at 18% 12%, ${accentColor}1f 0%, transparent 45%),
          radial-gradient(circle at 86% 84%, rgba(56, 189, 248, 0.12) 0%, transparent 42%),
          linear-gradient(to right, rgba(148, 163, 184, 0.05) 1px, transparent 1px),
          linear-gradient(to bottom, rgba(148, 163, 184, 0.05) 1px, transparent 1px)
        `,
        backgroundSize: "100% 100%, 100% 100%, 48px 48px, 48px 48px",
        fontFamily: FONTS.sans,
        color: COLORS.textPrimary,
        opacity: fadeOut,
      }}
    >
      {/* 顶部章节进度条 */}
      <div
        style={{
          position: "absolute",
          top: 32,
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
              fontSize: 18,
              fontWeight: 700,
              letterSpacing: "0.08em",
              color: COLORS.textSecondary,
            }}
          >
            AUTOGAME · ARCHITECTURE
          </span>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          {allScenes.map((item) => {
            const isActive = item.id === scene.id;
            const isPast = item.index < scene.index;
            return (
              <div
                key={item.id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "6px 14px",
                  borderRadius: 999,
                  backgroundColor: isActive
                    ? `${accentColor}26`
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
                    fontSize: 13,
                    fontWeight: 700,
                    color: isActive
                      ? accentColor
                      : isPast
                        ? COLORS.textSecondary
                        : COLORS.textMuted,
                  }}
                >
                  0{item.index}
                </span>
                <span
                  style={{
                    fontSize: 14,
                    fontWeight: isActive ? 700 : 500,
                    color: isActive ? COLORS.textPrimary : COLORS.textMuted,
                  }}
                >
                  {item.title}
                </span>
              </div>
            );
          })}
        </div>
      </div>

      {/* 场景标题栏 */}
      <div
        style={{
          position: "absolute",
          top: 96,
          left: 64,
          right: 64,
          display: "flex",
          alignItems: "baseline",
          gap: 20,
          transform: `translateY(${interpolate(headerEnter, [0, 1], [16, 0])}px)`,
          opacity: headerEnter,
        }}
      >
        <span
          style={{
            fontFamily: FONTS.mono,
            fontSize: 24,
            fontWeight: 700,
            color: accentColor,
          }}
        >
          0{scene.index} / 0{allScenes.length}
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
          top: 168,
          left: 64,
          right: 64,
          bottom: 136,
        }}
      >
        {children}
      </div>

      {/* 底部字幕条 */}
      {activeCue ? (
        <div
          style={{
            position: "absolute",
            left: 120,
            right: 120,
            bottom: 34,
            display: "flex",
            justifyContent: "center",
            pointerEvents: "none",
          }}
        >
          <div
            style={{
              backgroundColor: "rgba(7, 13, 25, 0.86)",
              border: `1px solid ${COLORS.borderSubtle}`,
              borderRadius: 14,
              padding: "14px 28px",
              fontSize: 26,
              lineHeight: 1.45,
              color: COLORS.textPrimary,
              textAlign: "center",
              boxShadow: "0 10px 30px rgba(0, 0, 0, 0.45)",
              maxWidth: 1520,
            }}
          >
            {activeCue.text}
          </div>
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
