import React from "react";
import { spring, useCurrentFrame, useVideoConfig } from "remotion";
import { ArchCard, CodeCard, Pill } from "../components/DiagramPrimitives";
import { COLORS, FONTS } from "../theme";

const REGISTRY_LINES = [
  'TASK_DEFINITIONS: dict[str, TaskDefinition] = {',
  '    "skyland_sign": TaskDefinition(',
  '        task_factory=_create_skyland_adapter,',
  '        default_daily_limit=1, quota_reset_hour=0,',
  '    ),',
  '    "maa": TaskDefinition(',
  '        task_factory=_create_maa_adapter,',
  '        default_daily_limit=2, quota_reset_hour=4,',
  '        completion_process_names=("MAA.exe", "MuMuNxMain.exe", ...),',
  '    ),',
  '    "maaend": TaskDefinition(',
  '        task_factory=_create_maaend_adapter,',
  '        default_failure_timeout_minutes=15,',
  '        completion_process_names=("MaaEnd.exe", "Endfield.exe"),',
  '    ),',
  '}',
];

const RUNTIME_CAPABILITIES = [
  {
    name: "process.py / completion.py",
    title: "进程树管理与清理",
    desc: "启动追踪、换 PID 接管窗口，任务结束自动清理游戏与模拟器进程树",
    color: COLORS.blue,
  },
  {
    name: "log_reader.py",
    title: "字节偏移增量日志",
    desc: "IncrementalLogReader 仅推进到完整换行符，杜绝半行与 UTF-8 截断",
    color: COLORS.green,
  },
  {
    name: "state_store.py",
    title: "原子状态持久化",
    desc: "data/state.json (v2) 加锁读写与单次快照同步，记录北京时间额度",
    color: COLORS.violet,
  },
  {
    name: "execution_lock.py",
    title: "跨进程执行锁",
    desc: "automation-instance 与 task-{name} 文件锁，防止多实例并发撞车",
    color: COLORS.amber,
  },
  {
    name: "volume.py",
    title: "运行期自动静音",
    desc: "调用 Windows Core Audio COM 接口静音，结束或异常时自动恢复原音量",
    color: COLORS.rose,
  },
  {
    name: "power.py",
    title: "可取消电源控制",
    desc: "支持延迟倒计时执行睡眠 / 休眠 / 关机，期间可从桌面或手机随时取消",
    color: COLORS.blue,
  },
];

export const TasksRuntimeScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const highlightLines =
    frame < 240 ? [1, 2, 3, 4] : frame < 450 ? [6, 7, 8, 9] : [11, 12, 13, 14];

  return (
    <div style={{ display: "grid", gridTemplateColumns: "0.95fr 1.15fr", gap: 28, height: "100%" }}>
      {/* 左：registry.py 代码 + 编排管道 */}
      <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
        <CodeCard
          filename="autogame/registry.py — 统一任务注册表"
          lines={REGISTRY_LINES}
          highlightLines={highlightLines}
          accent={COLORS.violet}
          delay={6}
        />

        <ArchCard
          title="共享编排流水线"
          badge="TaskManager + batch_executor"
          accent={COLORS.blue}
          delay={28}
          style={{ flex: 1 }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, marginTop: 8 }}>
            {[
              { title: "task_policy", sub: "北京时间额度", c: COLORS.amber },
              { title: "TaskManager", sub: "状态机 & 锁", c: COLORS.blue },
              { title: "batch_executor", sub: "串行/并行偏移", c: COLORS.green },
              { title: "report_builder", sub: "战报 & 归因", c: COLORS.violet },
            ].map((step, i) => (
              <React.Fragment key={step.title}>
                <div
                  style={{
                    flex: 1,
                    backgroundColor: COLORS.bgCardAlt,
                    border: `1px solid ${step.c}55`,
                    borderRadius: 10,
                    padding: "12px 10px",
                    textAlign: "center",
                  }}
                >
                  <div style={{ fontFamily: FONTS.mono, fontSize: 14, fontWeight: 700, color: step.c }}>
                    {step.title}
                  </div>
                  <div style={{ fontSize: 13, color: COLORS.textSecondary, marginTop: 4 }}>
                    {step.sub}
                  </div>
                </div>
                {i < 3 ? (
                  <span style={{ fontFamily: FONTS.mono, color: COLORS.textMuted, fontSize: 16 }}>→</span>
                ) : null}
              </React.Fragment>
            ))}
          </div>
          <div style={{ marginTop: 14, fontSize: 15, color: COLORS.textMuted }}>
            状态集合：disabled / cooldown / pending / starting / running / completed / failed / timed_out
          </div>
        </ArchCard>
      </div>

      {/* 右：runtime/ 六大底座能力网格 */}
      <div
        style={{
          backgroundColor: "rgba(11, 19, 36, 0.74)",
          border: `1px solid ${COLORS.borderSubtle}`,
          borderRadius: 18,
          padding: 24,
          display: "flex",
          flexDirection: "column",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 18 }}>
          <div style={{ fontSize: 23, fontWeight: 700 }}>autogame/runtime/ — 底层运行能力底座</div>
          <Pill text="隔离 OS 细节" accent={COLORS.green} />
        </div>

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: 16,
            flex: 1,
          }}
        >
          {RUNTIME_CAPABILITIES.map((cap, idx) => {
            const enter = spring({
              frame: Math.max(0, frame - (30 + idx * 10)),
              fps,
              config: { damping: 16, stiffness: 120 },
            });
            return (
              <div
                key={cap.name}
                style={{
                  backgroundColor: COLORS.bgCardAlt,
                  border: `1px solid ${cap.color}44`,
                  borderTop: `3px solid ${cap.color}`,
                  borderRadius: 12,
                  padding: "16px 18px",
                  display: "flex",
                  flexDirection: "column",
                  justifyContent: "space-between",
                  opacity: enter,
                  transform: `translateY(${(1 - enter) * 16}px)`,
                }}
              >
                <div>
                  <div style={{ fontFamily: FONTS.mono, fontSize: 14, color: cap.color, fontWeight: 600 }}>
                    {cap.name}
                  </div>
                  <div style={{ fontSize: 20, fontWeight: 700, color: COLORS.textPrimary, marginTop: 6 }}>
                    {cap.title}
                  </div>
                </div>
                <div style={{ fontSize: 15, color: COLORS.textSecondary, lineHeight: 1.5, marginTop: 10 }}>
                  {cap.desc}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
};
