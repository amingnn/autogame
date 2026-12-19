import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import type { FocusState } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";

export type IconName =
  | "phone"
  | "nas"
  | "pc"
  | "agent"
  | "lock"
  | "shield"
  | "volumeMute"
  | "power"
  | "radar"
  | "log"
  | "clock"
  | "patch"
  | "check"
  | "bolt"
  | "window"
  | "layers"
  | "bell";

interface IconGlyphProps {
  name: IconName;
  color: string;
  size?: number;
}

export const IconGlyph: React.FC<IconGlyphProps> = ({ name, color, size = 22 }) => {
  const common = {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: color,
    strokeWidth: 2,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
  };

  switch (name) {
    case "phone":
      return (
        <svg {...common}>
          <rect x="6" y="2" width="12" height="20" rx="2.5" />
          <circle cx="12" cy="18" r="0.8" fill={color} />
        </svg>
      );
    case "nas":
      return (
        <svg {...common}>
          <rect x="3" y="4" width="18" height="7" rx="1.5" />
          <rect x="3" y="13" width="18" height="7" rx="1.5" />
          <circle cx="7" cy="7.5" r="0.8" fill={color} />
          <circle cx="7" cy="16.5" r="0.8" fill={color} />
        </svg>
      );
    case "pc":
      return (
        <svg {...common}>
          <rect x="2" y="3" width="20" height="14" rx="2" />
          <line x1="8" y1="21" x2="16" y2="21" />
          <line x1="12" y1="17" x2="12" y2="21" />
        </svg>
      );
    case "agent":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1L7 17M17 7l2.1-2.1" />
        </svg>
      );
    case "lock":
      return (
        <svg {...common}>
          <rect x="4" y="11" width="16" height="10" rx="2" />
          <path d="M8 11V7a4 4 0 0 1 8 0v4" />
        </svg>
      );
    case "shield":
      return (
        <svg {...common}>
          <path d="M12 2l8 4v6c0 5-3.5 9-8 10-4.5-1-8-5-8-10V6l8-4z" />
          <path d="M9 12l2 2 4-4" />
        </svg>
      );
    case "volumeMute":
      return (
        <svg {...common}>
          <path d="M11 5L6 9H2v6h4l5 4V5z" />
          <line x1="22" y1="9" x2="16" y2="15" />
          <line x1="16" y1="9" x2="22" y2="15" />
        </svg>
      );
    case "power":
      return (
        <svg {...common}>
          <path d="M12 2v10" />
          <path d="M18.4 6.6a9 9 0 1 1-12.8 0" />
        </svg>
      );
    case "radar":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="9" />
          <circle cx="12" cy="12" r="5" />
          <path d="M12 12l6.2-6.2" />
        </svg>
      );
    case "log":
      return (
        <svg {...common}>
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
          <path d="M14 2v6h6M8 13h8M8 17h5" />
        </svg>
      );
    case "clock":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="9" />
          <path d="M12 7v5l3 2" />
        </svg>
      );
    case "patch":
      return (
        <svg {...common}>
          <path d="M12 3v12m0 0l-4-4m4 4l4-4" />
          <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
        </svg>
      );
    case "check":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="9" />
          <path d="M8.5 12.5l2.5 2.5 4.5-5" />
        </svg>
      );
    case "bolt":
      return (
        <svg {...common}>
          <path d="M13 2L4 14h7l-1 8 9-12h-7l1-8z" />
        </svg>
      );
    case "window":
      return (
        <svg {...common}>
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <line x1="3" y1="9" x2="21" y2="9" />
          <circle cx="6.5" cy="6.5" r="0.7" fill={color} />
          <circle cx="9.5" cy="6.5" r="0.7" fill={color} />
        </svg>
      );
    case "layers":
      return (
        <svg {...common}>
          <path d="M12 2L2 7l10 5 10-5-10-5z" />
          <path d="M2 12l10 5 10-5" />
          <path d="M2 17l10 5 10-5" />
        </svg>
      );
    case "bell":
      return (
        <svg {...common}>
          <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
          <path d="M13.7 21a2 2 0 0 1-3.4 0" />
        </svg>
      );
  }
};

interface MonoBadgeProps {
  text: string;
  accent?: string;
  active?: boolean;
  style?: React.CSSProperties;
}

export const MonoBadge: React.FC<MonoBadgeProps> = ({
  text,
  accent = COLORS.blue,
  active = false,
  style,
}) => (
  <span
    style={{
      display: "inline-flex",
      alignItems: "center",
      padding: "4px 11px",
      borderRadius: 8,
      fontFamily: FONTS.mono,
      fontSize: 14,
      fontWeight: 600,
      color: active ? COLORS.bgDeep : accent,
      backgroundColor: active ? accent : `${accent}1c`,
      border: `1px solid ${active ? accent : `${accent}50`}`,
      whiteSpace: "nowrap",
      ...style,
    }}
  >
    {text}
  </span>
);

interface PillProps {
  text: string;
  accent?: string;
  active?: boolean;
}

export const Pill: React.FC<PillProps> = ({
  text,
  accent = COLORS.blue,
  active = false,
}) => (
  <span
    style={{
      display: "inline-flex",
      alignItems: "center",
      padding: "5px 13px",
      borderRadius: 999,
      fontSize: 15,
      fontWeight: 600,
      color: active ? COLORS.bgDeep : accent,
      backgroundColor: active ? accent : `${accent}1c`,
      border: `1px solid ${active ? accent : `${accent}48`}`,
      whiteSpace: "nowrap",
    }}
  >
    {text}
  </span>
);

interface FocusCardProps {
  title: string;
  badge?: string;
  icon?: IconName;
  accent?: string;
  state: FocusState;
  beatFrame?: number;
  style?: React.CSSProperties;
  children: React.ReactNode;
}

/**
 * 讲到哪张卡片就放大、上浮、呼吸发光并触发扫光；其余卡片柔和降暗。
 */
export const FocusCard: React.FC<FocusCardProps> = ({
  title,
  badge,
  icon,
  accent = COLORS.blue,
  state,
  beatFrame = 0,
  style,
  children,
}) => {
  const { fps } = useVideoConfig();

  const isActive = state === "active";
  const isHidden = state === "hidden";
  const isDim = state === "dim";

  const activeSpring = spring({
    frame: isActive ? beatFrame : 0,
    fps,
    config: { damping: 14, stiffness: 150 },
  });

  const pulse = 0.5 + 0.5 * Math.sin(beatFrame * 0.14);
  const scale = isActive
    ? interpolate(activeSpring, [0, 1], [0.992, 1.018])
    : isHidden
      ? 0.965
      : 1;
  const translateY = isActive
    ? interpolate(activeSpring, [0, 1], [3, -3])
    : isHidden
      ? 12
      : 0;
  const opacity = isHidden ? 0 : isActive ? 1 : isDim ? 0.34 : 0.52;

  const sweepProgress = isActive
    ? interpolate(beatFrame, [0, 26], [-35, 135], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      })
    : -40;
  const sweepOpacity = isActive
    ? interpolate(beatFrame, [0, 6, 20, 26], [0, 0.22, 0.12, 0], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      })
    : 0;

  return (
    <div
      style={{
        position: "relative",
        overflow: "hidden",
        backgroundColor: isActive ? "rgba(18, 28, 49, 0.95)" : COLORS.bgCard,
        border: `${isActive ? 2 : 1}px solid ${isActive ? accent : `${accent}30`}`,
        borderTop: `3px solid ${isActive ? accent : `${accent}55`}`,
        borderRadius: 18,
        padding: "20px 24px",
        boxShadow: isActive
          ? `0 22px 48px rgba(0, 0, 0, 0.5), 0 0 ${Math.round(18 + pulse * 18)}px ${accent}52`
          : "0 10px 26px rgba(0, 0, 0, 0.28)",
        opacity,
        transform: `translateY(${translateY}px) scale(${scale})`,
        zIndex: isActive ? 5 : 1,
        ...style,
      }}
    >
      {/* 入场高光扫过 */}
      {sweepOpacity > 0.005 ? (
        <div
          style={{
            position: "absolute",
            top: "-40%",
            bottom: "-40%",
            left: `${sweepProgress}%`,
            width: "26%",
            transform: "skewX(-22deg)",
            background: `linear-gradient(90deg, transparent, ${accent}66, transparent)`,
            opacity: sweepOpacity,
            pointerEvents: "none",
          }}
        />
      ) : null}

      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 14,
          gap: 12,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          {icon ? (
            <div
              style={{
                width: 38,
                height: 38,
                borderRadius: 10,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                backgroundColor: isActive ? `${accent}2b` : `${accent}14`,
                border: `1px solid ${isActive ? accent : `${accent}35`}`,
                flexShrink: 0,
              }}
            >
              <IconGlyph name={icon} color={accent} size={20} />
            </div>
          ) : null}
          <div
            style={{
              fontSize: 22,
              fontWeight: 700,
              color: isActive ? COLORS.textPrimary : COLORS.textSecondary,
            }}
          >
            {title}
          </div>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          {badge ? <MonoBadge text={badge} accent={accent} /> : null}
          {isActive ? (
            <span
              style={{
                width: 10,
                height: 10,
                borderRadius: "50%",
                backgroundColor: accent,
                boxShadow: `0 0 ${8 + pulse * 10}px ${accent}`,
                opacity: 0.75 + pulse * 0.25,
              }}
            />
          ) : null}
        </div>
      </div>

      {children}
    </div>
  );
};

interface CodeWindowProps {
  filename: string;
  lines: string[];
  highlightLines?: number[];
  accent?: string;
  style?: React.CSSProperties;
}

export const CodeWindow: React.FC<CodeWindowProps> = ({
  filename,
  lines,
  highlightLines = [],
  accent = COLORS.blue,
  style,
}) => {
  const hasHighlight = highlightLines.length > 0;

  return (
    <div
      style={{
        backgroundColor: "rgba(9, 14, 26, 0.96)",
        border: `1px solid ${COLORS.borderSubtle}`,
        borderRadius: 16,
        overflow: "hidden",
        boxShadow: "0 18px 40px rgba(0, 0, 0, 0.45)",
        ...style,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "11px 18px",
          backgroundColor: "rgba(30, 41, 59, 0.78)",
          borderBottom: `1px solid ${COLORS.borderSubtle}`,
        }}
      >
        <div style={{ display: "flex", gap: 8 }}>
          <span style={{ width: 10, height: 10, borderRadius: "50%", backgroundColor: "#F87171" }} />
          <span style={{ width: 10, height: 10, borderRadius: "50%", backgroundColor: "#FBBF24" }} />
          <span style={{ width: 10, height: 10, borderRadius: "50%", backgroundColor: "#34D399" }} />
        </div>
        <span
          style={{
            fontFamily: FONTS.mono,
            fontSize: 15,
            color: COLORS.textSecondary,
            fontWeight: 600,
          }}
        >
          {filename}
        </span>
        <span style={{ width: 42 }} />
      </div>

      <div style={{ padding: "16px 0", fontFamily: FONTS.mono, fontSize: 17.5, lineHeight: 1.72 }}>
        {lines.map((line, idx) => {
          const lineNum = idx + 1;
          const highlighted = highlightLines.includes(lineNum);
          return (
            <div
              key={lineNum}
              style={{
                display: "flex",
                padding: "2px 20px",
                backgroundColor: highlighted ? `${accent}26` : "transparent",
                borderLeft: highlighted ? `4px solid ${accent}` : "4px solid transparent",
                opacity: hasHighlight ? (highlighted ? 1 : 0.34) : 0.92,
              }}
            >
              <span
                style={{
                  width: 34,
                  color: highlighted ? accent : "#475569",
                  userSelect: "none",
                  flexShrink: 0,
                }}
              >
                {lineNum}
              </span>
              <span
                style={{
                  color: highlighted ? COLORS.textPrimary : "#CBD5E1",
                  whiteSpace: "pre",
                }}
              >
                {line}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
};

interface AnimatedFlowProps {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  color: string;
  label?: string;
  active?: boolean;
  visible?: boolean;
  bidirectional?: boolean;
  curveOffset?: number;
  labelOffsetY?: number;
}

/**
 * SVG 发光流动连线：激活时亮起并高速发射发光数据包，非激活时柔和淡出。
 */
export const AnimatedFlow: React.FC<AnimatedFlowProps> = ({
  x1,
  y1,
  x2,
  y2,
  color,
  label,
  active = false,
  visible = true,
  bidirectional = false,
  curveOffset = 0,
  labelOffsetY = -16,
}) => {
  const frame = useCurrentFrame();
  if (!visible) {
    return null;
  }

  const speed = active ? 2.8 : 0.9;
  const dashOffset = -(frame * speed) % 28;
  const t = ((frame * (active ? 0.026 : 0.008)) % 1 + 1) % 1;

  const mx = (x1 + x2) / 2;
  const my = (y1 + y2) / 2 + curveOffset;

  const pointOnCurve = (u: number) => {
    const inv = 1 - u;
    return {
      x: inv * inv * x1 + 2 * inv * u * mx + u * u * x2,
      y: inv * inv * y1 + 2 * inv * u * my + u * u * y2,
    };
  };

  const p1 = pointOnCurve(t);
  const p2 = pointOnCurve(1 - t);
  const d = curveOffset === 0 ? `M ${x1} ${y1} L ${x2} ${y2}` : `M ${x1} ${y1} Q ${mx} ${my} ${x2} ${y2}`;
  const labelX = mx;
  const labelY = curveOffset === 0 ? my + labelOffsetY : 0.25 * y1 + 0.5 * my + 0.25 * y2 + labelOffsetY;

  const approxCharWidth = (text: string) =>
    [...text].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 127 ? 15.2 : 9.2), 0);
  const labelW = label ? approxCharWidth(label) + 34 : 0;

  return (
    <g opacity={active ? 1 : 0.26}>
      {active ? (
        <path
          d={d}
          fill="none"
          stroke={color}
          strokeWidth={8}
          opacity={0.22}
          strokeLinecap="round"
        />
      ) : null}
      <path
        d={d}
        fill="none"
        stroke={color}
        strokeWidth={active ? 3.2 : 2}
        strokeDasharray="10 8"
        strokeDashoffset={dashOffset}
        strokeLinecap="round"
      />
      <circle cx={p1.x} cy={p1.y} r={active ? 6.5 : 4} fill={color} />
      {active ? <circle cx={p1.x} cy={p1.y} r={12} fill={color} opacity={0.22} /> : null}
      {bidirectional ? (
        <circle
          cx={p2.x}
          cy={p2.y}
          r={active ? 5.5 : 3.5}
          fill={COLORS.textPrimary}
          opacity={active ? 0.95 : 0.6}
        />
      ) : null}
      {label ? (
        <g transform={`translate(${labelX}, ${labelY})`}>
          <rect
            x={-labelW / 2}
            y={-14}
            width={labelW}
            height={28}
            rx={8}
            fill={active ? "rgba(10, 18, 34, 0.96)" : "rgba(7, 13, 25, 0.85)"}
            stroke={active ? color : `${color}55`}
            strokeWidth={active ? 1.5 : 1}
          />
          <text
            x={0}
            y={5}
            textAnchor="middle"
            fill={active ? COLORS.textPrimary : color}
            fontSize={14}
            fontFamily={FONTS.mono}
            fontWeight={700}
          >
            {label}
          </text>
        </g>
      ) : null}
    </g>
  );
};
