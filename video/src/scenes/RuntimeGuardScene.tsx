import React from "react";
import { interpolate } from "remotion";
import { FocusCard, MonoBadge, Pill } from "../components/DiagramPrimitives";
import { useSceneBeat } from "../hooks/useSceneBeat";
import { COLORS, FONTS } from "../theme";
import type { SceneTiming } from "../types";

export const RuntimeGuardScene: React.FC<{ scene: SceneTiming }> = ({ scene }) => {
  const { activeStep, beatFrame, beatProgress, getStepState } = useSceneBeat(scene);

  const countdown = Math.max(
    1,
    Math.round(interpolate(beatProgress, [0, 1], [60, 12], { extrapolateLeft: "clamp", extrapolateRight: "clamp" })),
  );

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gridTemplateRows: "1fr 1fr", gap: 28, height: "100%" }}>
      {/* 卡 1：跨进程执行锁 */}
      <FocusCard
        title="跨进程执行锁"
        badge="execution_lock.py"
        icon="lock"
        accent={COLORS.amber}
        state={getStepState(0, "spotlight")}
        beatFrame={beatFrame}
        style={{ display: "flex", flexDirection: "column", justifyContent: "space-between" }}
      >
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16, marginTop: 10 }}>
          <div
            style={{
              padding: "20px 16px",
              borderRadius: 14,
              backgroundColor: COLORS.bgCardAlt,
              border: `1px solid ${COLORS.amber}55`,
              textAlign: "center",
            }}
          >
            <div style={{ fontFamily: FONTS.mono, fontSize: 15, color: COLORS.amber, fontWeight: 700 }}>
              automation-instance
            </div>
            <div style={{ fontSize: 16, color: COLORS.textSecondary, marginTop: 8 }}>
              全局自动化会话互斥
            </div>
          </div>

          <div
            style={{
              padding: "20px 16px",
              borderRadius: 14,
              backgroundColor: COLORS.bgCardAlt,
              border: `1px solid ${COLORS.amber}55`,
              textAlign: "center",
            }}
          >
            <div style={{ fontFamily: FONTS.mono, fontSize: 15, color: COLORS.amber, fontWeight: 700 }}>
              task-{"{name}"}
            </div>
            <div style={{ fontSize: 16, color: COLORS.textSecondary, marginTop: 8 }}>
              单任务防并发撞车
            </div>
          </div>
        </div>

        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 10 }}>
          <span style={{ fontSize: 17, color: COLORS.textSecondary }}>
            误点两次或定时撞车，绝不重复拉起脚本
          </span>
          <Pill text="文件锁" accent={COLORS.amber} active={activeStep === 0} />
        </div>
      </FocusCard>

      {/* 卡 2：原子存储与掩码保护 */}
      <FocusCard
        title="原子存储与密钥保护"
        badge="state_store · config_store"
        icon="shield"
        accent={COLORS.violet}
        state={getStepState(1, "spotlight")}
        beatFrame={beatFrame}
        style={{ display: "flex", flexDirection: "column", justifyContent: "space-between" }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginTop: 16 }}>
          {["SHA-256 校验", ".bak 备份", "临时文件替换", "保留注释"].map((step, i) => (
            <React.Fragment key={step}>
              <div
                style={{
                  flex: 1,
                  padding: "14px 8px",
                  borderRadius: 12,
                  backgroundColor: COLORS.bgCardAlt,
                  border: `1px solid ${COLORS.violet}55`,
                  textAlign: "center",
                  fontSize: 15,
                  fontWeight: 700,
                  color: COLORS.textPrimary,
                }}
              >
                {step}
              </div>
              {i < 3 ? <span style={{ color: COLORS.violet, fontWeight: 700 }}>→</span> : null}
            </React.Fragment>
          ))}
        </div>

        <div
          style={{
            marginTop: 16,
            padding: "14px 18px",
            borderRadius: 12,
            backgroundColor: COLORS.violetDim,
            border: `1px solid ${COLORS.violet}55`,
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span style={{ fontSize: 17, color: COLORS.textPrimary, fontWeight: 600 }}>
            识别星号掩码，绝不误覆盖真实密钥
          </span>
          <MonoBadge text="********" accent={COLORS.violet} active={activeStep === 1} />
        </div>
      </FocusCard>

      {/* 卡 3：静音与进程树清理 */}
      <FocusCard
        title="运行期静音与进程清理"
        badge="volume.py · completion.py"
        icon="volumeMute"
        accent={COLORS.green}
        state={getStepState(2, "spotlight")}
        beatFrame={beatFrame}
        style={{ display: "flex", flexDirection: "column", justifyContent: "space-between" }}
      >
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16, marginTop: 10 }}>
          <div
            style={{
              padding: "18px 16px",
              borderRadius: 14,
              backgroundColor: COLORS.bgCardAlt,
              border: `1px solid ${COLORS.green}55`,
            }}
          >
            <div style={{ fontSize: 18, fontWeight: 700, color: COLORS.green }}>Core Audio 静音</div>
            <div style={{ fontSize: 15.5, color: COLORS.textSecondary, marginTop: 8 }}>
              运行期间自动静音 · 结束或异常必恢复原音量
            </div>
          </div>

          <div
            style={{
              padding: "18px 16px",
              borderRadius: 14,
              backgroundColor: COLORS.bgCardAlt,
              border: `1px solid ${COLORS.blue}55`,
            }}
          >
            <div style={{ fontSize: 18, fontWeight: 700, color: COLORS.blue }}>按树清理外部进程</div>
            <div style={{ fontSize: 15.5, color: COLORS.textSecondary, marginTop: 8 }}>
              自动回收 MAA / MaaEnd 与模拟器进程树
            </div>
          </div>
        </div>

        <div style={{ display: "flex", gap: 10 }}>
          <Pill text="无声清日常" accent={COLORS.green} active={activeStep === 2} />
          <Pill text="不留后台僵尸进程" accent={COLORS.blue} active={activeStep === 2} />
        </div>
      </FocusCard>

      {/* 卡 4：可取消电源倒计时 */}
      <FocusCard
        title="可取消电源倒计时"
        badge="power.py"
        icon="power"
        accent={COLORS.rose}
        state={getStepState(3, "spotlight")}
        beatFrame={beatFrame}
        style={{ display: "flex", flexDirection: "column", justifyContent: "space-between" }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 8 }}>
          <div style={{ display: "flex", alignItems: "baseline", gap: 10 }}>
            <span style={{ fontFamily: FONTS.mono, fontSize: 60, fontWeight: 800, color: COLORS.rose }}>
              {activeStep === 3 ? countdown : 60}s
            </span>
            <span style={{ fontSize: 20, color: COLORS.textSecondary }}>后执行电源动作</span>
          </div>

          <div
            style={{
              padding: "12px 24px",
              borderRadius: 999,
              backgroundColor: activeStep === 3 ? COLORS.rose : "rgba(251, 113, 133, 0.16)",
              color: activeStep === 3 ? COLORS.bgDeep : COLORS.rose,
              fontSize: 18,
              fontWeight: 800,
              boxShadow: activeStep === 3 ? `0 0 22px ${COLORS.rose}55` : "none",
            }}
          >
            随时一键取消
          </div>
        </div>

        <div style={{ display: "flex", gap: 12 }}>
          <Pill text="睡眠" accent={COLORS.blue} />
          <Pill text="休眠" accent={COLORS.violet} />
          <Pill text="关机" accent={COLORS.rose} />
          <span style={{ marginLeft: "auto", fontSize: 16, color: COLORS.textSecondary, alignSelf: "center" }}>
            桌面端与手机端均可拦截
          </span>
        </div>
      </FocusCard>
    </div>
  );
};
