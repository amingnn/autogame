import React from "react";
import { ArchCard, CodeCard, FlowLine, Pill } from "../components/DiagramPrimitives";
import { COLORS, FONTS } from "../theme";

const IPC_JSON_LINES = [
  "// data/agent-ipc.json（Agent 启动时写入，退出时自动清理）",
  "{",
  '  "pid": 18432,',
  '  "port": 54321,',
  '  "token": "a9f3...随机密钥...",',
  '  "started_at": "2026-12-19T08:00:02Z"',
  "}",
];

export const LocalIpcScene: React.FC = () => {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 24, height: "100%" }}>
      {/* 上半部：双模式对比架构图 */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1.28fr 0.72fr",
          gap: 28,
          flex: 1,
        }}
      >
        {/* 左：协同模式 */}
        <div
          style={{
            position: "relative",
            backgroundColor: "rgba(11, 19, 36, 0.78)",
            border: `1px solid ${COLORS.green}55`,
            borderRadius: 18,
            padding: 24,
            overflow: "hidden",
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 18 }}>
            <div style={{ fontSize: 24, fontWeight: 700, color: COLORS.green }}>
              模式 A：本机 IPC 协同模式（推荐，Agent 存活时自动启用）
            </div>
            <Pill text="关窗不中断任务" accent={COLORS.green} />
          </div>

          <svg
            width="1020"
            height="360"
            viewBox="0 0 1020 360"
            style={{ position: "absolute", left: 24, top: 76, pointerEvents: "none" }}
          >
            <FlowLine
              x1={350}
              y1={165}
              x2={630}
              y2={165}
              color={COLORS.green}
              label="127.0.0.1:<port> + X-Agent-Token"
              bidirectional
            />
          </svg>

          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "stretch",
              marginTop: 18,
              height: 310,
            }}
          >
            <ArchCard
              title="桌面端 DesktopBridge"
              badge="desktop/bridge.py"
              accent={COLORS.blue}
              delay={12}
              style={{ width: 350 }}
            >
              <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 16, color: COLORS.textSecondary }}>
                <div>1. 启动时探测 `data/agent-ipc.json`</div>
                <div>2. 内置 `LocalAgentClient`（禁用代理劫持）</div>
                <div>3. 转发状态查询、运行/停止、取消倒计时与配置重载</div>
                <div style={{ color: COLORS.blue, fontWeight: 600 }}>
                  关闭窗口仅退出 UI，后台脚本继续执行
                </div>
              </div>
            </ArchCard>

            <ArchCard
              title="后台 Agent + LocalIpcServer"
              badge="agent/local_ipc.py"
              accent={COLORS.green}
              delay={26}
              style={{ width: 365 }}
            >
              <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 16, color: COLORS.textSecondary }}>
                <div>• 仅绑定 `127.0.0.1` 随机端口，拒绝外部访问</div>
                <div>• 校验 `X-Agent-Token` 防未授权调用</div>
                <div>• 统一持有 `TaskManager` 与中枢长轮询状态</div>
                <div style={{ color: COLORS.green, fontWeight: 600 }}>
                  托盘常驻（Win32 纯 ctypes 实现）
                </div>
              </div>
            </ArchCard>
          </div>
        </div>

        {/* 右：独立回退模式 */}
        <ArchCard
          title="模式 B：本地独立模式"
          badge="无 Agent 自动回退"
          accent={COLORS.amber}
          delay={38}
          style={{
            display: "flex",
            flexDirection: "column",
            justifyContent: "space-between",
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 14, fontSize: 17, color: COLORS.textSecondary }}>
            <div>当未开启后台 Agent 或 IPC 探测失败时：</div>
            <div
              style={{
                padding: "14px 16px",
                borderRadius: 12,
                backgroundColor: COLORS.bgCardAlt,
                border: `1px solid ${COLORS.borderSubtle}`,
                fontFamily: FONTS.mono,
                fontSize: 15,
                color: COLORS.amber,
                lineHeight: 1.7,
              }}
            >
              DesktopBackend
              <br />
              &nbsp;&nbsp;├─ 本地监控事件循环
              <br />
              &nbsp;&nbsp;├─ 直接驱动 TaskManager
              <br />
              &nbsp;&nbsp;└─ 复用 execute_task_batch()
            </div>
            <div>• 适合临时手动开窗跑任务</div>
            <div>• 关闭桌面窗口时自动停止本次活动脚本并清理状态</div>
          </div>

          <div
            style={{
              padding: "10px 14px",
              borderRadius: 10,
              backgroundColor: COLORS.amberDim,
              fontSize: 15,
              color: COLORS.amber,
            }}
          >
            一套前端 UI 无缝兼容「协同」与「独立」双模式
          </div>
        </ArchCard>
      </div>

      {/* 下半部：IPC 凭证结构 + 关键优势 */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 28, height: 220 }}>
        <CodeCard
          filename="data/agent-ipc.json — 本机握手契约"
          lines={IPC_JSON_LINES}
          highlightLines={[4, 5]}
          accent={COLORS.green}
          delay={44}
        />

        <ArchCard
          title="为什么这样设计？"
          badge="工程取舍"
          accent={COLORS.violet}
          delay={52}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 11, fontSize: 17, color: COLORS.textSecondary }}>
            <div>• 避免多进程同时操作同一份 `TaskManager` 与外部脚本冲突</div>
            <div>• 开机后台静默跑任务，随时打开「游伴」即可接管实时进度与日志</div>
            <div>• 仅监听回环地址 + 随机端口 + Token，零端口冲突、安全边界清晰</div>
          </div>
        </ArchCard>
      </div>
    </div>
  );
};
