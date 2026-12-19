<script setup lang="ts">
import { computed, ref } from "vue";

type Mode = "wake" | "shadow";

const mode = ref<Mode>("wake");
const step = ref(0);

const wakeSteps = [
  {
    title: "1. 手机打开 PWA 点击唤醒",
    detail: "手机浏览器访问 NAS Docker 同源托管的网页（wol/static/），发送 POST /api/wake-and-run",
    linkPhoneNas: "active-right",
    linkNasPc: "idle",
    activeNode: "phone",
    pcState: "已关机",
    nasState: "指令入队",
  },
  {
    title: "2. NAS 发送 102B 魔术包",
    detail: "wake.py 向局域网多广播发包点亮网卡，probe.py 用 ARP / ICMP / TCP 确认 PC 上线",
    linkPhoneNas: "done",
    linkNasPc: "active-right",
    activeNode: "nas",
    pcState: "唤醒启动中",
    nasState: "WOL + ARP 探测",
  },
  {
    title: "3. PC Agent 出站长轮询执行",
    detail: "PC 主动连 NAS /api/agent/poll（无需内网穿透），threading.Condition 秒级唤醒下发任务",
    linkPhoneNas: "idle",
    linkNasPc: "active-left",
    activeNode: "pc",
    pcState: "Agent 运行 MAA",
    nasState: "Condition 唤醒下发",
  },
  {
    title: "4. 经 NAS 中转回传手机",
    detail: "手机与电脑不直连：PC 上报进度/日志/无落盘 JPEG 截图给 NAS，手机 PWA 再从 NAS 拉取",
    linkPhoneNas: "active-left",
    linkNasPc: "active-left",
    activeNode: "all",
    pcState: "上报进度与截图",
    nasState: "聚合中转快照",
  },
];

const shadowSteps = [
  {
    title: "1. 电脑关机也能改参数",
    detail: "手机浏览器在 NAS 托管的 PWA 修改 MAA 关卡，作为 Desired 补丁暂存在 hub-shadow.json",
    linkPhoneNas: "active-right",
    linkNasPc: "idle",
    activeNode: "phone",
    pcState: "离线关机",
    nasState: "暂存 Desired (409 防冲突)",
  },
  {
    title: "2. 开机执行前拉取补丁",
    detail: "PC Agent 上线后经长轮询拿到补丁，config_sync.py 严格过滤 Token / CDK 敏感字段",
    linkPhoneNas: "idle",
    linkNasPc: "active-right",
    activeNode: "nas",
    pcState: "拉取补丁并校验",
    nasState: "下发待同步补丁",
  },
  {
    title: "3. 备份后原子写回本地",
    detail: "确认外部脚本未运行，先生成 .bak 备份再原子替换 gui.new.json，防止配置损坏",
    linkPhoneNas: "idle",
    linkNasPc: "done",
    activeNode: "pc",
    pcState: ".bak + 原子写回",
    nasState: "等待回执",
  },
  {
    title: "4. 回执清理中枢暂存",
    detail: "PC 发送 /api/agent/ack，NAS 清理 Desired 暂存并在手机 PWA 更新为「已同步」",
    linkPhoneNas: "active-left",
    linkNasPc: "active-left",
    activeNode: "all",
    pcState: "配置已生效",
    nasState: "清理暂存 · 通知 PWA",
  },
];

const currentSteps = computed(() => (mode.value === "wake" ? wakeSteps : shadowSteps));
const current = computed(() => currentSteps.value[step.value]);

function switchMode(next: Mode) {
  mode.value = next;
  step.value = 0;
}
</script>

<template>
  <div class="fd-root">
    <div class="fd-topbar">
      <div class="fd-badge">两处部署：NAS Docker（同源托管 PWA） + Windows PC</div>
      <div class="fd-modes">
        <button
          :class="['fd-mode-btn', { active: mode === 'wake' }]"
          @click="switchMode('wake')"
        >
          远程唤醒与回传
        </button>
        <button
          :class="['fd-mode-btn', { active: mode === 'shadow' }]"
          @click="switchMode('shadow')"
        >
          离线改配演练
        </button>
      </div>
    </div>

    <div class="fd-stage">
      <!-- 手机浏览器 -->
      <div
        :class="[
          'fd-node fd-phone',
          { focused: current.activeNode === 'phone' || current.activeNode === 'all' },
        ]"
      >
        <div class="fd-node-tag">浏览器访问（非独立后端）</div>
        <div class="fd-node-title">📱 手机 PWA</div>
        <div class="fd-node-sub">
          {{ mode === "wake" ? "一键唤醒并运行" : "主线 1-7 → 活动关 SS-8" }}
        </div>
      </div>

      <!-- 手机 <-> NAS -->
      <div class="fd-link">
        <div
          :class="[
            'fd-wire',
            {
              'is-active': current.linkPhoneNas.startsWith('active'),
              'is-done': current.linkPhoneNas === 'done',
            },
          ]"
        >
          <span
            v-if="current.linkPhoneNas === 'active-right'"
            class="fd-dot fd-move-right"
          />
          <span
            v-if="current.linkPhoneNas === 'active-left'"
            class="fd-dot fd-move-left"
          />
        </div>
        <div class="fd-link-label">同源 HTTPS / JSON</div>
      </div>

      <!-- NAS Docker -->
      <div
        :class="[
          'fd-node fd-nas',
          { focused: current.activeNode === 'nas' || current.activeNode === 'all' },
        ]"
      >
        <div class="fd-node-tag">部署 1 · 纯标准库 :28864</div>
        <div class="fd-node-title">🗄️ NAS 中枢 Docker</div>
        <div class="fd-node-sub">{{ current.nasState }}</div>
        <div class="fd-chip">托管 wol/static/ PWA</div>
      </div>

      <!-- NAS <-> PC -->
      <div class="fd-link">
        <div
          :class="[
            'fd-wire',
            {
              'is-active': current.linkNasPc.startsWith('active'),
              'is-done': current.linkNasPc === 'done',
            },
          ]"
        >
          <span
            v-if="current.linkNasPc === 'active-right'"
            class="fd-dot fd-move-right"
          />
          <span
            v-if="current.linkNasPc === 'active-left'"
            class="fd-dot fd-move-left"
          />
        </div>
        <div class="fd-link-label">WOL + 出站长轮询</div>
      </div>

      <!-- Windows PC -->
      <div
        :class="[
          'fd-node fd-pc',
          { focused: current.activeNode === 'pc' || current.activeNode === 'all' },
        ]"
      >
        <div class="fd-node-tag">部署 2 · 无需内网穿透</div>
        <div class="fd-node-title">🖥️ Windows PC</div>
        <div class="fd-node-sub">{{ current.pcState }}</div>
        <div class="fd-chip">后台 Agent + 可选桌面端</div>
      </div>
    </div>

    <div class="fd-steps">
      <button
        v-for="(item, idx) in currentSteps"
        :key="item.title"
        :class="['fd-step-btn', { active: step === idx }]"
        @click="step = idx"
      >
        {{ item.title }}
      </button>
    </div>

    <div class="fd-desc">
      {{ current.detail }}
    </div>
  </div>
</template>

<style scoped>
.fd-root {
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin-top: 8px;
}

.fd-topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.fd-badge {
  font-size: 13px;
  color: #34d399;
  background: rgba(52, 211, 153, 0.14);
  border: 1px solid rgba(52, 211, 153, 0.4);
  padding: 5px 12px;
  border-radius: 999px;
}

.fd-modes {
  display: flex;
  gap: 8px;
}

.fd-mode-btn {
  font-size: 13px;
  padding: 5px 14px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: rgba(15, 23, 42, 0.8);
  color: #cbd5e1;
  cursor: pointer;
}

.fd-mode-btn.active {
  background: #38bdf8;
  color: #070d19;
  border-color: #38bdf8;
  font-weight: 700;
}

.fd-stage {
  display: grid;
  grid-template-columns: 1fr 0.6fr 1.15fr 0.6fr 1.05fr;
  align-items: center;
  gap: 8px;
  padding: 24px 16px;
  border-radius: 16px;
  background: rgba(11, 19, 36, 0.85);
  border: 1px solid rgba(148, 163, 184, 0.2);
}

.fd-node {
  border-radius: 14px;
  padding: 16px 14px;
  background: rgba(15, 23, 42, 0.9);
  border: 1.5px solid rgba(148, 163, 184, 0.22);
  text-align: center;
  transition: transform 0.25s ease, box-shadow 0.25s ease, border-color 0.25s ease, opacity 0.25s ease;
  opacity: 0.55;
}

.fd-node.focused {
  opacity: 1;
  transform: translateY(-4px) scale(1.03);
}

.fd-phone.focused {
  border-color: #fbbf24;
  box-shadow: 0 0 22px rgba(251, 191, 36, 0.38);
}

.fd-nas.focused {
  border-color: #34d399;
  box-shadow: 0 0 22px rgba(52, 211, 153, 0.38);
}

.fd-pc.focused {
  border-color: #38bdf8;
  box-shadow: 0 0 22px rgba(56, 189, 248, 0.38);
}

.fd-node-tag {
  font-size: 11px;
  color: #94a3b8;
  margin-bottom: 6px;
}

.fd-node-title {
  font-size: 17px;
  font-weight: 700;
  color: #f8fafc;
}

.fd-node-sub {
  font-size: 12.5px;
  color: #cbd5e1;
  margin-top: 6px;
}

.fd-chip {
  display: inline-block;
  margin-top: 8px;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 6px;
  background: rgba(30, 41, 59, 0.9);
  color: #94a3b8;
}

.fd-link {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.fd-wire {
  position: relative;
  width: 100%;
  height: 3px;
  background: rgba(148, 163, 184, 0.25);
  border-radius: 999px;
}

.fd-wire.is-done {
  background: rgba(52, 211, 153, 0.5);
}

.fd-wire.is-active {
  background: linear-gradient(90deg, #38bdf8, #34d399);
  box-shadow: 0 0 12px rgba(56, 189, 248, 0.55);
}

.fd-dot {
  position: absolute;
  top: -4.5px;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: #f8fafc;
  box-shadow: 0 0 10px #38bdf8;
}

.fd-move-right {
  animation: moveRight 1.1s linear infinite;
}

.fd-move-left {
  animation: moveLeft 1.1s linear infinite;
}

@keyframes moveRight {
  0% { left: 0%; opacity: 0.2; }
  20% { opacity: 1; }
  80% { opacity: 1; }
  100% { left: calc(100% - 12px); opacity: 0.2; }
}

@keyframes moveLeft {
  0% { left: calc(100% - 12px); opacity: 0.2; }
  20% { opacity: 1; }
  80% { opacity: 1; }
  100% { left: 0%; opacity: 0.2; }
}

.fd-link-label {
  font-size: 11px;
  color: #94a3b8;
  white-space: nowrap;
}

.fd-steps {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 8px;
}

.fd-step-btn {
  padding: 9px 10px;
  font-size: 12.5px;
  border-radius: 10px;
  border: 1px solid rgba(148, 163, 184, 0.22);
  background: rgba(15, 23, 42, 0.72);
  color: #94a3b8;
  cursor: pointer;
  transition: all 0.2s ease;
}

.fd-step-btn.active {
  color: #f8fafc;
  border-color: #38bdf8;
  background: rgba(56, 189, 248, 0.16);
  font-weight: 700;
}

.fd-desc {
  font-size: 14.5px;
  color: #e2e8f0;
  padding: 12px 16px;
  border-radius: 10px;
  background: rgba(30, 41, 59, 0.65);
  border-left: 3px solid #38bdf8;
}
</style>
