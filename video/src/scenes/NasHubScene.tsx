import React from "react";
import { spring, useCurrentFrame, useVideoConfig } from "remotion";
import { ArchCard, FlowLine, Pill } from "../components/DiagramPrimitives";
import { COLORS, FONTS } from "../theme";

export const NasHubScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const states = ["offline", "waking", "online", "agent_ready", "running", "shutting_down"];
  const activeStateIdx = Math.floor((frame / 45) % states.length);

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1.05fr 0.95fr", gap: 28, height: "100%" }}>
      {/* 左：wol/ 中枢通信架构与设备状态机 */}
      <div
        style={{
          position: "relative",
          backgroundColor: "rgba(11, 19, 36, 0.78)",
          border: `1px solid ${COLORS.amber}55`,
          borderRadius: 18,
          padding: 24,
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div style={{ fontSize: 24, fontWeight: 700, color: COLORS.amber }}>
            wol/ NAS 中枢（纯标准库 · :28864）
          </div>
          <Pill text="Zero 3rd-Party Deps" accent={COLORS.amber} />
        </div>

        {/* 中枢通信链路图 */}
        <div style={{ position: "relative", height: 390, marginTop: 14 }}>
          <svg
            width="860"
            height="390"
            viewBox="0 0 860 390"
            style={{ position: "absolute", inset: 0, pointerEvents: "none" }}
          >
            <FlowLine x1={270} y1={85} x2={560} y2={85} color={COLORS.blue} label="WOL 102B 魔术包 / ARP" />
            <FlowLine x1={560} y1={195} x2={270} y2={195} color={COLORS.green} label="POST /api/agent/heartbeat" />
            <FlowLine
              x1={270}
              y1={305}
              x2={560}
              y2={305}
              color={COLORS.amber}
              label="POST /api/agent/poll (长轮询)"
              bidirectional
            />
          </svg>

          <ArchCard
            title="WolService"
            badge="wol/service.py"
            accent={COLORS.amber}
            delay={10}
            style={{ position: "absolute", left: 0, top: 20, width: 268, height: 350 }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 15, color: COLORS.textSecondary }}>
              <div>• wake.py：多广播地址容错发送</div>
              <div>• probe.py：二层 ARP / ICMP / TCP 在线探测</div>
              <div>• threading.Condition 挂起长轮询，新指令秒级唤醒</div>
              <div>• http_api.py：X-WOL-Token 鉴权 + 托管 PWA</div>
            </div>
          </ArchCard>

          <ArchCard
            title="PC Agent"
            badge="autogame/agent/"
            accent={COLORS.green}
            delay={22}
            style={{ position: "absolute", right: 0, top: 20, width: 278, height: 350 }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 15, color: COLORS.textSecondary }}>
              <div>• 心跳上报状态、增量日志、配置快照与网卡信息</div>
              <div>• 消费指令后回执 /api/agent/ack</div>
              <div>• screenshot.py 按需上传低体积 JPEG，不落盘</div>
              <div>• 休眠唤醒后自动重连</div>
            </div>
          </ArchCard>
        </div>

        {/* 底部动态设备状态机 */}
        <div
          style={{
            backgroundColor: COLORS.bgCardAlt,
            border: `1px solid ${COLORS.borderSubtle}`,
            borderRadius: 12,
            padding: "14px 16px",
          }}
        >
          <div style={{ fontSize: 14, color: COLORS.textMuted, marginBottom: 10 }}>
            设备在线状态机（WolService 实时维护）
          </div>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
            {states.map((st, idx) => {
              const isCurrent = idx === activeStateIdx;
              return (
                <React.Fragment key={st}>
                  <span
                    style={{
                      fontFamily: FONTS.mono,
                      fontSize: 13,
                      fontWeight: 700,
                      padding: "6px 10px",
                      borderRadius: 8,
                      backgroundColor: isCurrent ? COLORS.amberDim : "rgba(15, 23, 42, 0.7)",
                      color: isCurrent ? COLORS.amber : COLORS.textMuted,
                      border: `1px solid ${isCurrent ? COLORS.amber : COLORS.borderSubtle}`,
                    }}
                  >
                    {st}
                  </span>
                  {idx < states.length - 1 ? (
                    <span style={{ color: COLORS.textMuted, fontSize: 13 }}>→</span>
                  ) : null}
                </React.Fragment>
              );
            })}
          </div>
        </div>
      </div>

      {/* 右：两大特色子系统——配置影子 & 更新雷达 */}
      <div style={{ display: "flex", flexDirection: "column", gap: 22 }}>
        <ArchCard
          title="配置影子（Reported / Desired）"
          badge="shadow_store.py + config_sync.py"
          accent={COLORS.violet}
          delay={28}
          style={{ flex: 1 }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 16, color: COLORS.textSecondary }}>
            <div>
              • <span style={{ color: COLORS.textPrimary, fontWeight: 600 }}>离线改配：</span>
              PC 关机时，手机端即可修改游伴与 MAA / MaaEnd 任务参数，暂存在 `hub-shadow.json`（含版本号 409 冲突校验）。
            </div>
            <div>
              • <span style={{ color: COLORS.textPrimary, fontWeight: 600 }}>同构视图：</span>
              `maa_config.py` / `maaend_config.py` 统一映射为「方案切换 → 任务列表 → 参数控件」。
            </div>
            <div
              style={{
                padding: "10px 14px",
                borderRadius: 10,
                backgroundColor: COLORS.violetDim,
                color: COLORS.violet,
                fontSize: 15,
              }}
            >
              安全红线：严格排除 Token/CDK 等敏感字段；仅在脚本未运行时先做 `.bak` 备份再原子写回。
            </div>
          </div>
        </ArchCard>

        <ArchCard
          title="更新雷达与大版本失败归因"
          badge="wol/update_radar.py"
          accent={COLORS.rose}
          delay={44}
          style={{ flex: 1 }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 16, color: COLORS.textSecondary }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {["明日方舟强更/热更", "PRTS 活动关候选", "终末地版本/预下载", "MAA & MaaEnd"].map((tag, i) => (
                <span
                  key={tag}
                  style={{
                    opacity: spring({ frame: Math.max(0, frame - (50 + i * 6)), fps }),
                  }}
                >
                  <Pill text={tag} accent={COLORS.rose} />
                </span>
              ))}
            </div>
            <div>
              • 定时巡检四方来源并写入 `notify.log`（可选推送 Server 酱）。
            </div>
            <div>
              • 检测到游戏大版本强更时置位 `pending_major_updates`：PC 端战报自动生成 `[原因归纳]`，开启策略后可自动跳过对应任务。
            </div>
          </div>
        </ArchCard>
      </div>
    </div>
  );
};
