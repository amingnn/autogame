import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { ArchCard, FlowLine, Pill } from "../components/DiagramPrimitives";
import { COLORS, FONTS } from "../theme";

export const OverviewScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const heroEnter = spring({
    frame,
    fps,
    config: { damping: 16, stiffness: 100 },
  });

  const pulse = 0.65 + 0.35 * Math.sin(frame * 0.08);

  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
      {/* 顶部大标题简介 */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 28,
          opacity: heroEnter,
          transform: `translateY(${interpolate(heroEnter, [0, 1], [16, 0])}px)`,
        }}
      >
        <div>
          <div style={{ fontSize: 30, fontWeight: 700, color: COLORS.textPrimary }}>
            AutoGame（「游伴」）· Windows 游戏日常自动化系统
          </div>
          <div style={{ fontSize: 19, color: COLORS.textMuted, marginTop: 8 }}>
            集中管理森空岛签到、MAA、MaaEnd，支持局域网 WOL 远程唤醒与无人值守闭环
          </div>
        </div>
        <div style={{ display: "flex", gap: 10 }}>
          <Pill text="Python 3.14" accent={COLORS.blue} />
          <Pill text="pywebview" accent={COLORS.violet} />
          <Pill text="纯标准库 NAS 中枢" accent={COLORS.amber} />
          <Pill text="手机端 PWA" accent={COLORS.green} />
        </div>
      </div>

      {/* 三端拓扑画布 */}
      <div
        style={{
          position: "relative",
          width: "100%",
          height: 520,
          backgroundColor: "rgba(11, 19, 36, 0.7)",
          border: `1px solid ${COLORS.borderSubtle}`,
          borderRadius: 20,
          overflow: "hidden",
        }}
      >
        {/* SVG 动画连线层 */}
        <svg
          width="1792"
          height="520"
          viewBox="0 0 1792 520"
          style={{ position: "absolute", inset: 0, pointerEvents: "none" }}
        >
          <FlowLine
            x1={470}
            y1={250}
            x2={645}
            y2={250}
            color={COLORS.amber}
            label="HTTPS / JSON"
            bidirectional
          />
          <FlowLine
            x1={1145}
            y1={210}
            x2={1295}
            y2={175}
            color={COLORS.green}
            label="心跳 + 长轮询"
            bidirectional
          />
          <FlowLine
            x1={1145}
            y1={315}
            x2={1295}
            y2={355}
            color={COLORS.blue}
            label="WOL 魔术包 / ARP"
          />
        </svg>

        {/* 左：手机端 PWA */}
        <ArchCard
          title="手机端 PWA"
          badge="wol/static/"
          accent={COLORS.amber}
          delay={12}
          style={{
            position: "absolute",
            left: 44,
            top: 90,
            width: 420,
            height: 330,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 14, fontSize: 17, color: COLORS.textSecondary }}>
            <div>• 一键唤醒开机并全部运行</div>
            <div>• 实时查看任务进度、日志与按需截图</div>
            <div>• 离线修改游伴 / MAA / MaaEnd 配置</div>
            <div>• 查看四方更新雷达与大版本提醒</div>
            <div
              style={{
                marginTop: 10,
                padding: "10px 14px",
                borderRadius: 10,
                backgroundColor: COLORS.amberDim,
                fontFamily: FONTS.mono,
                fontSize: 14,
                color: COLORS.amber,
              }}
            >
              GET /api/dashboard · POST /api/wake-and-run
            </div>
          </div>
        </ArchCard>

        {/* 中：NAS 中枢 */}
        <ArchCard
          title="NAS 中枢服务"
          badge="wol/ · :28864"
          accent={COLORS.green}
          delay={26}
          style={{
            position: "absolute",
            left: 650,
            top: 64,
            width: 490,
            height: 386,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 13, fontSize: 17, color: COLORS.textSecondary }}>
            <div>• 零第三方依赖（纯 Python 标准库 Docker）</div>
            <div>• WOL 魔术包 + 二层 ARP / ICMP / TCP 探测</div>
            <div>• 定时调度器 &amp; threading.Condition 长轮询</div>
            <div>• 配置影子（Reported / Desired）离线暂存</div>
            <div>• 更新雷达（方舟 / 终末地 / MAA / MaaEnd）</div>
            <div
              style={{
                marginTop: 8,
                display: "flex",
                alignItems: "center",
                gap: 10,
                padding: "10px 14px",
                borderRadius: 10,
                backgroundColor: COLORS.greenDim,
                fontFamily: FONTS.mono,
                fontSize: 14,
                color: COLORS.green,
              }}
            >
              <span
                style={{
                  width: 9,
                  height: 9,
                  borderRadius: "50%",
                  backgroundColor: COLORS.green,
                  opacity: pulse,
                }}
              />
              状态机: offline → waking → agent_ready → running
            </div>
          </div>
        </ArchCard>

        {/* 右上：后台 Agent */}
        <ArchCard
          title="PC 轻量后台 Agent"
          badge="main.py --agent"
          accent={COLORS.blue}
          delay={40}
          style={{
            position: "absolute",
            right: 44,
            top: 46,
            width: 450,
            height: 205,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 16, color: COLORS.textSecondary }}>
            <div>• 无界面开机静默常驻，不加载 pywebview</div>
            <div>• 出站心跳 + 长轮询消费中枢指令</div>
            <div>• 提供本机回环 IPC 供桌面端共享状态</div>
          </div>
        </ArchCard>

        {/* 右下：Windows 桌面端 */}
        <ArchCard
          title="Windows 桌面端「游伴」"
          badge="autogame/desktop/"
          accent={COLORS.violet}
          delay={52}
          style={{
            position: "absolute",
            right: 44,
            top: 274,
            width: 450,
            height: 200,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 16, color: COLORS.textSecondary }}>
            <div>• 概览 / 任务 / 计划 / 设置 四页极简界面</div>
            <div>• 协同模式关窗不中断后台任务</div>
            <div>• 无 NAS 时可切换本机 Windows 计划任务兜底</div>
          </div>
        </ArchCard>
      </div>

      {/* 底部数据指标栏 */}
      <div
        style={{
          marginTop: 22,
          display: "grid",
          gridTemplateColumns: "repeat(4, 1fr)",
          gap: 18,
        }}
      >
        {[
          { label: "统一入口", value: "main.py (3 种运行模式)", color: COLORS.blue },
          { label: "中枢端口", value: "28864 (A-U-T-O-G)", color: COLORS.amber },
          { label: "内置任务", value: "森空岛签到 / MAA / MaaEnd", color: COLORS.violet },
          { label: "代码边界", value: "autogame/ + wol/ 单向分层", color: COLORS.green },
        ].map((stat, idx) => (
          <div
            key={stat.label}
            style={{
              backgroundColor: COLORS.bgCard,
              border: `1px solid ${COLORS.borderSubtle}`,
              borderLeft: `4px solid ${stat.color}`,
              borderRadius: 12,
              padding: "14px 20px",
              opacity: spring({
                frame: Math.max(0, frame - (60 + idx * 8)),
                fps,
                config: { damping: 18 },
              }),
            }}
          >
            <div style={{ fontSize: 14, color: COLORS.textMuted }}>{stat.label}</div>
            <div style={{ fontSize: 18, fontWeight: 700, color: COLORS.textPrimary, marginTop: 4, fontFamily: FONTS.mono }}>
              {stat.value}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};
