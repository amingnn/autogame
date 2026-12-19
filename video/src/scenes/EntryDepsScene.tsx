import React from "react";
import { interpolate, spring, useVideoConfig } from "remotion";
import { CodeWindow, FocusCard, Pill } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

const MAIN_PY_LINES = [
  "def main(argv=None):",
  "    args = _parse_args(argv)",
  "    cfg = Config.load_with_override() or Config.load()",
  "    if args.automation:              # -a 单次自动化",
  "        from autogame.automation import run_automation",
  "    elif args.agent:                 # --agent 后台常驻",
  "        from autogame.agent.runner import run_agent",
  "    else:                            # 默认桌面窗口",
  "        from autogame.desktop import run_desktop_app",
];

const LAYERS = [
  { name: "入口路由层", path: "main.py", tags: ["桌面", "--agent", "-a"], color: COLORS.blue },
  { name: "表现与控制层", path: "desktop/ · agent/ · automation/", tags: ["三模式隔离"], color: COLORS.violet },
  { name: "共享核心编排层", path: "task_manager.py · batch_executor.py", tags: ["零回指 UI"], color: COLORS.green },
  { name: "任务适配层", path: "registry.py → tasks/", tags: ["森空岛", "MAA", "MaaEnd"], color: COLORS.amber },
  { name: "系统运行时底座", path: "runtime/", tags: ["锁", "日志", "静音", "电源"], color: COLORS.rose },
];

export const EntryDepsScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame, getStepState } = useSceneBeat(scene);
  const { fps } = useVideoConfig();

  const highlightLines =
    activeStep === 0
      ? [1, 2, 4, 6, 8]
      : activeStep === 1
        ? [5, 7, 9]
        : [];

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1.05fr 1.15fr", gap: 34, height: "100%" }}>
      {/* 左：精炼 main.py 与关键收益卡片 */}
      <div style={{ display: "flex", flexDirection: "column", gap: 24 }}>
        <div
          style={{
            opacity: activeStep === 2 ? 0.5 : 1,
            transform: `scale(${activeStep === 0 ? 1.015 : 1})`,
          }}
        >
          <CodeWindow
            filename="main.py — 单入口与延迟导入"
            lines={MAIN_PY_LINES}
            highlightLines={highlightLines}
            accent={activeStep === 1 ? COLORS.violet : COLORS.blue}
          />
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20, flex: 1 }}>
          <FocusCard
            title="三种运行模式"
            badge="CLI"
            icon="bolt"
            accent={COLORS.blue}
            state={getStepState(0, "spotlight")}
            beatFrame={beatFrame}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 17, color: COLORS.textSecondary, marginTop: 6 }}>
              <div>• 默认：桌面窗口</div>
              <div>• --agent：后台常驻</div>
              <div>• -a：单次自动化</div>
            </div>
          </FocusCard>

          <FocusCard
            title="延迟导入隔离"
            badge="轻量化"
            icon="shield"
            accent={COLORS.violet}
            state={getStepState(1, "spotlight")}
            beatFrame={beatFrame}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 17, color: COLORS.textSecondary, marginTop: 6 }}>
              <div>• 绝不加载 pywebview</div>
              <div>• 开机常驻内存极低</div>
              <div>• 启动更轻快</div>
            </div>
          </FocusCard>
        </div>
      </div>

      {/* 右：五层单向依赖栈 */}
      <FocusCard
        title="五层严格单向依赖"
        badge="Top-Down Only"
        icon="layers"
        accent={COLORS.green}
        state={getStepState(2, "spotlight")}
        beatFrame={beatFrame}
        style={{
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          height: "100%",
        }}
      >
        <div style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", flex: 1, gap: 10 }}>
          {LAYERS.map((layer, idx) => {
            const cascadeDelay = activeStep === 2 ? idx * 8 : 0;
            const pulse =
              activeStep === 2
                ? spring({
                    frame: Math.max(0, beatFrame - cascadeDelay),
                    fps,
                    config: { damping: 14, stiffness: 150 },
                  })
                : 1;
            const isHighlighted =
              activeStep === 2 && beatFrame >= cascadeDelay && beatFrame < cascadeDelay + 28;

            return (
              <React.Fragment key={layer.name}>
                <div
                  style={{
                    backgroundColor: isHighlighted ? `${layer.color}22` : COLORS.bgCardAlt,
                    border: `${isHighlighted ? 2 : 1}px solid ${isHighlighted ? layer.color : `${layer.color}48`}`,
                    borderLeft: `5px solid ${layer.color}`,
                    borderRadius: 12,
                    padding: "16px 20px",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    transform: `translateX(${interpolate(pulse, [0, 1], [16, 0])}px)`,
                    boxShadow: isHighlighted ? `0 0 22px ${layer.color}44` : "none",
                  }}
                >
                  <div>
                    <div style={{ fontSize: 21, fontWeight: 700, color: COLORS.textPrimary }}>
                      {layer.name}
                    </div>
                    <div style={{ fontFamily: FONTS.mono, fontSize: 14, color: layer.color, marginTop: 4 }}>
                      {layer.path}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 8 }}>
                    {layer.tags.map((tag) => (
                      <Pill key={tag} text={tag} accent={layer.color} active={isHighlighted} />
                    ))}
                  </div>
                </div>
                {idx < LAYERS.length - 1 ? (
                  <div style={{ textAlign: "center", fontFamily: FONTS.mono, color: COLORS.green, fontSize: 16, lineHeight: 0.7 }}>
                    ↓
                  </div>
                ) : null}
              </React.Fragment>
            );
          })}

          <div
            style={{
              marginTop: 6,
              padding: "11px 16px",
              borderRadius: 10,
              backgroundColor: COLORS.amberDim,
              border: `1px solid ${COLORS.amber}55`,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              fontSize: 16,
              color: COLORS.amber,
              fontWeight: 600,
            }}
          >
            <span>NAS 中枢 wol/ 完全独立部署</span>
            <span style={{ fontFamily: FONTS.mono, fontSize: 14 }}>仅走 HTTP JSON 契约</span>
          </div>
        </div>
      </FocusCard>
    </div>
  );
};
