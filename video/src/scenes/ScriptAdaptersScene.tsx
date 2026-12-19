import React from "react";
import { FocusCard, MonoBadge, Pill } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

export const ScriptAdaptersScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame, beatProgress, getStepState } = useSceneBeat(scene);

  const atSecondBoundary = activeStep > 1 || (activeStep === 1 && beatProgress >= 0.45);
  const handoffDone = activeStep > 0 || beatProgress > 0.45;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 24, height: "100%" }}>
      {/* 上半部：左（换 PID 接管动画） + 右（字节偏移增量日志动画） */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 28, height: 390 }}>
        <FocusCard
          title="启动器换 PID 自动接管"
          badge="process_script.py"
          icon="pc"
          accent={COLORS.blue}
          state={getStepState(0, "spotlight")}
          beatFrame={beatFrame}
          style={{ display: "flex", flexDirection: "column", justifyContent: "space-between" }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, marginTop: 10 }}>
            <div
              style={{
                flex: 1,
                padding: "18px 14px",
                borderRadius: 14,
                backgroundColor: COLORS.bgCardAlt,
                border: `1.5px solid ${handoffDone ? COLORS.borderSubtle : COLORS.amber}`,
                opacity: handoffDone ? 0.55 : 1,
                textAlign: "center",
              }}
            >
              <div style={{ fontFamily: FONTS.mono, fontSize: 15, color: COLORS.amber, fontWeight: 700 }}>
                PID 1024
              </div>
              <div style={{ fontSize: 18, fontWeight: 700, marginTop: 6 }}>启动器</div>
              <div style={{ fontSize: 13, color: COLORS.textMuted, marginTop: 6 }}>
                {handoffDone ? "已退出" : "拉起子进程"}
              </div>
            </div>

            <div style={{ fontFamily: FONTS.mono, fontSize: 24, color: COLORS.blue, fontWeight: 700 }}>
              →
            </div>

            <div
              style={{
                flex: 1.15,
                padding: "18px 14px",
                borderRadius: 14,
                backgroundColor: handoffDone ? "rgba(52, 211, 153, 0.16)" : COLORS.bgCardAlt,
                border: `2px solid ${handoffDone ? COLORS.green : COLORS.borderSubtle}`,
                textAlign: "center",
                boxShadow: handoffDone && activeStep === 0 ? `0 0 24px ${COLORS.green}44` : "none",
              }}
            >
              <div style={{ fontFamily: FONTS.mono, fontSize: 15, color: COLORS.green, fontWeight: 700 }}>
                PID 8840
              </div>
              <div style={{ fontSize: 18, fontWeight: 700, marginTop: 6 }}>目标脚本进程</div>
              <div style={{ fontSize: 13, color: COLORS.green, marginTop: 6, fontWeight: 600 }}>
                {handoffDone ? "已接管追踪 ✓" : "等待接管"}
              </div>
            </div>
          </div>

          <div style={{ display: "flex", gap: 10, justifyContent: "center", marginTop: 14 }}>
            <Pill text="1. 建立日志基线" accent={COLORS.blue} active={activeStep === 0} />
            <Pill text="2. 按进程名重接管" accent={COLORS.green} active={handoffDone && activeStep === 0} />
            <Pill text="3. 异步存活检查" accent={COLORS.violet} />
          </div>
        </FocusCard>

        <FocusCard
          title="字节偏移增量读日志"
          badge="log_reader.py"
          icon="log"
          accent={COLORS.violet}
          state={getStepState(1, "spotlight")}
          beatFrame={beatFrame}
          style={{ display: "flex", flexDirection: "column", justifyContent: "space-between" }}
        >
          {/* 可视化字节流与游标 */}
          <div
            style={{
              marginTop: 8,
              padding: "18px 18px 22px",
              borderRadius: 14,
              backgroundColor: "#090E1A",
              border: `1px solid ${COLORS.borderSubtle}`,
              position: "relative",
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13, color: COLORS.textMuted, marginBottom: 12 }}>
              <span>二进制字节流</span>
              <span style={{ color: COLORS.green }}>游标停在完整 \n</span>
            </div>

            <div style={{ display: "flex", gap: 0, height: 56, alignItems: "stretch" }}>
              <div
                style={{
                  flex: 4,
                  borderRadius: 8,
                  backgroundColor: "rgba(52, 211, 153, 0.2)",
                  border: `1px solid ${COLORS.green}`,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontFamily: FONTS.mono,
                  fontSize: 15,
                  color: COLORS.green,
                  fontWeight: 700,
                }}
              >
                任务开始 \n
              </div>
              <div
                style={{
                  width: 10,
                  display: "flex",
                  justifyContent: "center",
                  alignItems: "stretch",
                }}
              >
                {!atSecondBoundary ? (
                  <div
                    style={{
                      width: 4,
                      marginTop: -6,
                      marginBottom: -6,
                      borderRadius: 999,
                      backgroundColor: COLORS.violet,
                      boxShadow: `0 0 14px ${COLORS.violet}`,
                    }}
                  />
                ) : null}
              </div>
              <div
                style={{
                  flex: 3.4,
                  borderRadius: 8,
                  backgroundColor: atSecondBoundary ? "rgba(52, 211, 153, 0.2)" : "rgba(167, 139, 250, 0.16)",
                  border: `1px solid ${atSecondBoundary ? COLORS.green : COLORS.violet}`,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontFamily: FONTS.mono,
                  fontSize: 15,
                  color: atSecondBoundary ? COLORS.green : COLORS.textPrimary,
                  fontWeight: 700,
                }}
              >
                战斗完成 \n
              </div>
              <div
                style={{
                  width: 10,
                  display: "flex",
                  justifyContent: "center",
                  alignItems: "stretch",
                }}
              >
                {atSecondBoundary ? (
                  <div
                    style={{
                      width: 4,
                      marginTop: -6,
                      marginBottom: -6,
                      borderRadius: 999,
                      backgroundColor: COLORS.violet,
                      boxShadow: `0 0 14px ${COLORS.violet}`,
                    }}
                  />
                ) : null}
              </div>
              <div
                style={{
                  flex: 2.2,
                  borderRadius: 8,
                  backgroundColor: "rgba(251, 191, 36, 0.14)",
                  border: `1.5px dashed ${COLORS.amber}`,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontFamily: FONTS.mono,
                  fontSize: 13.5,
                  color: COLORS.amber,
                }}
              >
                写入中…
              </div>
            </div>
          </div>

          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 15.5, color: COLORS.textSecondary }}>
            <span>杜绝截断半行与 UTF-8 乱码</span>
            <MonoBadge text="退出时 flush_incomplete" accent={COLORS.violet} active={activeStep === 1} />
          </div>
        </FocusCard>
      </div>

      {/* 下半部：三大任务适配器 */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 26, flex: 1 }}>
        {[
          {
            title: "MAA 适配器",
            badge: "maa.py",
            color: COLORS.blue,
            points: ["解析 debug/gui.log", "库存保持 · 活动关选关", "跨行专精信息识别"],
          },
          {
            title: "MaaEnd 适配器",
            badge: "maaend.py",
            color: COLORS.violet,
            points: ["合并双日志按时间戳排序", "维护弹窗 OCR 特征识别", "15 分钟静默超时判定"],
          },
          {
            title: "森空岛签到",
            badge: "skyland_sign/",
            color: COLORS.amber,
            points: ["优先复用缓存 Token", "认证失效自动凭账密刷新", "请求附带超时与连接池释放"],
          },
        ].map((adapter) => (
          <FocusCard
            key={adapter.title}
            title={adapter.title}
            badge={adapter.badge}
            icon="check"
            accent={adapter.color}
            state={getStepState(2, "spotlight")}
            beatFrame={beatFrame}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 17, color: COLORS.textSecondary, marginTop: 6 }}>
              {adapter.points.map((pt) => (
                <div key={pt}>• {pt}</div>
              ))}
            </div>
          </FocusCard>
        ))}
      </div>
    </div>
  );
};
