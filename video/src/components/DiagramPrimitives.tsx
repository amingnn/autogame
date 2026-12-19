import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { COLORS, FONTS } from "../theme";

interface ArchCardProps {
  title: string;
  badge?: string;
  accent?: string;
  delay?: number;
  style?: React.CSSProperties;
  children: React.ReactNode;
}

export const ArchCard: React.FC<ArchCardProps> = ({
  title,
  badge,
  accent = COLORS.blue,
  delay = 0,
  style,
  children,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const progress = spring({
    frame: Math.max(0, frame - delay),
    fps,
    config: { damping: 16, stiffness: 120 },
  });

  return (
    <div
      style={{
        backgroundColor: COLORS.bgCard,
        border: `1px solid ${accent}55`,
        borderTop: `3px solid ${accent}`,
        borderRadius: 16,
        padding: "20px 24px",
        boxShadow: "0 16px 36px rgba(0, 0, 0, 0.35)",
        opacity: progress,
        transform: `translateY(${interpolate(progress, [0, 1], [18, 0])}px)`,
        ...style,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 14,
          gap: 12,
        }}
      >
        <div
          style={{
            fontSize: 22,
            fontWeight: 700,
            color: COLORS.textPrimary,
          }}
        >
          {title}
        </div>
        {badge ? (
          <span
            style={{
              fontFamily: FONTS.mono,
              fontSize: 13,
              fontWeight: 600,
              color: accent,
              backgroundColor: `${accent}1e`,
              border: `1px solid ${accent}44`,
              borderRadius: 999,
              padding: "4px 10px",
              whiteSpace: "nowrap",
            }}
          >
            {badge}
          </span>
        ) : null}
      </div>
      {children}
    </div>
  );
};

interface CodeCardProps {
  filename: string;
  lines: string[];
  highlightLines?: number[];
  accent?: string;
  delay?: number;
  style?: React.CSSProperties;
}

export const CodeCard: React.FC<CodeCardProps> = ({
  filename,
  lines,
  highlightLines = [],
  accent = COLORS.blue,
  delay = 0,
  style,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const progress = spring({
    frame: Math.max(0, frame - delay),
    fps,
    config: { damping: 18, stiffness: 110 },
  });

  return (
    <div
      style={{
        backgroundColor: "rgba(9, 14, 26, 0.94)",
        border: `1px solid ${COLORS.borderSubtle}`,
        borderRadius: 14,
        overflow: "hidden",
        boxShadow: "0 18px 40px rgba(0, 0, 0, 0.42)",
        opacity: progress,
        transform: `translateY(${interpolate(progress, [0, 1], [16, 0])}px)`,
        ...style,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "10px 18px",
          backgroundColor: "rgba(30, 41, 59, 0.72)",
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

      <div style={{ padding: "14px 0", fontFamily: FONTS.mono, fontSize: 16, lineHeight: 1.65 }}>
        {lines.map((line, idx) => {
          const lineNum = idx + 1;
          const highlighted = highlightLines.includes(lineNum);
          return (
            <div
              key={lineNum}
              style={{
                display: "flex",
                padding: "1px 18px",
                backgroundColor: highlighted ? `${accent}24` : "transparent",
                borderLeft: highlighted ? `3px solid ${accent}` : "3px solid transparent",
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

interface PillProps {
  text: string;
  accent?: string;
}

export const Pill: React.FC<PillProps> = ({ text, accent = COLORS.blue }) => (
  <span
    style={{
      display: "inline-flex",
      alignItems: "center",
      padding: "5px 12px",
      borderRadius: 8,
      fontSize: 15,
      fontWeight: 600,
      color: accent,
      backgroundColor: `${accent}1a`,
      border: `1px solid ${accent}40`,
    }}
  >
    {text}
  </span>
);

interface FlowLineProps {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  color: string;
  label?: string;
  bidirectional?: boolean;
  speed?: number;
}

export const FlowLine: React.FC<FlowLineProps> = ({
  x1,
  y1,
  x2,
  y2,
  color,
  label,
  bidirectional = false,
  speed = 1.6,
}) => {
  const frame = useCurrentFrame();
  const dashOffset = -(frame * speed) % 28;
  const t = ((frame * 0.015) % 1 + 1) % 1;
  const px = x1 + (x2 - x1) * t;
  const py = y1 + (y2 - y1) * t;
  const mx = (x1 + x2) / 2;
  const my = (y1 + y2) / 2;

  return (
    <g>
      <line
        x1={x1}
        y1={y1}
        x2={x2}
        y2={y2}
        stroke={color}
        strokeWidth={2.5}
        strokeDasharray="10 8"
        strokeDashoffset={dashOffset}
        opacity={0.85}
      />
      <circle cx={px} cy={py} r={5.5} fill={color} />
      {bidirectional ? (
        <circle
          cx={x2 + (x1 - x2) * t}
          cy={y2 + (y1 - y2) * t}
          r={4.5}
          fill={COLORS.textPrimary}
          opacity={0.85}
        />
      ) : null}
      {label ? (
        <g transform={`translate(${mx}, ${my - 14})`}>
          <rect
            x={-label.length * 5.2 - 14}
            y={-14}
            width={label.length * 10.4 + 28}
            height={26}
            rx={6}
            fill="rgba(7, 13, 25, 0.92)"
            stroke={`${color}66`}
            strokeWidth={1}
          />
          <text
            x={0}
            y={4}
            textAnchor="middle"
            fill={color}
            fontSize={14}
            fontFamily={FONTS.mono}
            fontWeight={600}
          >
            {label}
          </text>
        </g>
      ) : null}
    </g>
  );
};
