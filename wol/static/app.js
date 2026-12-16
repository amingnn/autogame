"use strict";

const TOKEN_STORAGE_KEY = "autogame_wol_token";
let toastTimer = null;
let pollTimer = null;
let currentMac = "";
let currentDeviceState = "offline";
let configFormDirty = false;

const TRIGGER_LABELS = {
  manual: "手动唤醒",
  scheduled: "定时唤醒",
  wake_confirmed: "唤醒确认",
  wake_timeout: "唤醒超时",
  session_started: "任务启动",
  power_scheduled: "计划关机",
  power_canceled: "取消关机",
  shutdown_verified: "确认离线",
  shutdown_still_online: "未关机",
  session_completed: "任务完成",
};

const ACTION_LABELS = {
  shutdown: "关机",
  sleep: "睡眠",
  hibernate: "休眠",
};

function getStoredToken() {
  return localStorage.getItem(TOKEN_STORAGE_KEY) || "";
}

function setStoredToken(token) {
  if (token) localStorage.setItem(TOKEN_STORAGE_KEY, token);
  else localStorage.removeItem(TOKEN_STORAGE_KEY);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"]/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
  }[ch]));
}

function showToast(message, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.classList.toggle("error", Boolean(isError));
  el.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("visible"), 2800);
}

function formatDateTime(isoText) {
  if (!isoText) return "—";
  return String(isoText).replace("T", " ").replace(/([+-]\d{2}:\d{2}|Z)$/, "");
}

function formatShortDateTime(isoText) {
  const full = formatDateTime(isoText);
  if (full === "—") return full;
  return full.replace(/^\d{4}-/, "").replace(/:00$/, "");
}

function formatTimeOnly(isoText) {
  if (!isoText) return "--:--:--";
  const match = String(isoText).match(/T(\d{2}:\d{2}:\d{2})/);
  return match ? match[1] : String(isoText);
}

function switchTab(tabId) {
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === tabId);
  });
  document.querySelectorAll(".nav-item").forEach((btn) => {
    const active = btn.dataset.tab === tabId;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  window.scrollTo({ top: 0, behavior: "instant" });
}

async function apiRequest(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  const token = getStoredToken();
  if (token) headers["X-WOL-Token"] = token;
  if (options.body !== undefined) headers["Content-Type"] = "application/json";

  const response = await fetch(path, { ...options, headers });
  const data = await response.json().catch(() => ({ ok: false, error: `HTTP ${response.status}` }));
  if (response.status === 401) {
    document.getElementById("authCard").classList.remove("hidden");
    throw new Error(data.error || "请输入有效的访问密钥");
  }
  if (!response.ok || !data.ok) {
    throw new Error(data.error || `请求失败（${response.status}）`);
  }
  return data;
}

function renderChips(containerId, items, secondary = false) {
  const el = document.getElementById(containerId);
  if (!items || !items.length) {
    el.innerHTML = '<span class="empty-state">暂无</span>';
    return;
  }
  const cls = secondary ? "time-chip secondary" : "time-chip";
  el.innerHTML = items.map((item) => `<span class="${cls}">${escapeHtml(item)}</span>`).join("");
}

function renderHistory(history) {
  const list = Array.isArray(history) ? history : [];
  document.getElementById("historyCount").textContent = `${list.length} 条`;
  const el = document.getElementById("historyList");
  if (!list.length) {
    el.innerHTML = '<div class="empty-state">暂无发送记录</div>';
    return;
  }
  el.innerHTML = list.map((item) => {
    const baseLabel = TRIGGER_LABELS[item.trigger] || item.trigger || "记录";
    const triggerLabel = item.trigger === "scheduled" && item.scheduled_time
      ? `定时 ${item.scheduled_time}`
      : baseLabel;
    const targets = Array.isArray(item.targets) ? item.targets.filter(Boolean).join(", ") : "";
    let detail = item.detail || "";
    if (!detail) {
      detail = item.ok ? (targets ? `${targets}:${item.port || 9}` : "已执行") : (item.error || "发送失败");
    }
    const badgeClass = item.ok ? "status-green" : "status-red";
    const badgeText = item.ok ? "正常" : "异常";
    const detailClass = item.ok ? "" : "history-error";
    return `<article class="history-item">
      <div class="history-top">
        <div class="history-meta">
          <span class="history-time">${escapeHtml(formatShortDateTime(item.sent_at))}</span>
          <span class="history-trigger">${escapeHtml(triggerLabel)}</span>
        </div>
        <span class="status-badge ${badgeClass}">${badgeText}</span>
      </div>
      <div class="history-detail">
        <span class="history-mac">${escapeHtml(item.mac || "—")}</span>
        <span class="${detailClass}">${escapeHtml(detail)}</span>
      </div>
    </article>`;
  }).join("");
}

function renderDeviceState(data) {
  const banner = document.getElementById("deviceBanner");
  const labelEl = document.getElementById("deviceStateLabel");
  const detailEl = document.getElementById("deviceStateDetail");
  const state = data.device_state || "offline";
  const warning = Boolean(data.wake_warning);
  currentDeviceState = state;

  let cssClass = `state-${state}`;
  let title = "已离线";
  if (state === "waking") {
    title = "唤醒中";
  } else if (state === "online") {
    title = warning ? "仍在线（未关机）" : "已在线";
    if (warning) cssClass = "state-warning";
  } else if (state === "shutting_down") {
    const act = ACTION_LABELS[data.pending_power_action] || "关机";
    title = `${act}校验中`;
  } else if (warning) {
    title = "唤醒超时";
    cssClass = "state-warning";
  }

  banner.className = `device-banner ${cssClass}`;
  labelEl.textContent = title;
  detailEl.textContent = data.device_state_detail || (data.ip ? `目标 IP：${data.ip}` : "等待唤醒或 PC 上报");
  scheduleNextPoll();
}

function scheduleNextPoll() {
  clearTimeout(pollTimer);
  const fast = currentDeviceState === "waking" || currentDeviceState === "shutting_down";
  pollTimer = setTimeout(() => loadConfig(true), fast ? 3000 : 15000);
}

function renderConfig(data, { forceForm = false } = {}) {
  currentMac = data.mac || "";
  const badge = document.getElementById("statusBadge");
  const active = Boolean(data.enabled && data.mac && (data.wol_times || []).length);
  badge.className = `status-badge ${active ? "status-green" : "status-gray"}`;
  badge.textContent = data.enabled ? (data.mac ? "定时已启用" : "待配置 MAC") : "定时已停用";

  document.getElementById("serverTime").textContent = formatTimeOnly(data.server_time);
  document.getElementById("statNextWake").textContent = formatShortDateTime(data.next_wake_at);
  const netParts = [];
  if (currentMac) netParts.push(currentMac);
  if (data.ip) netParts.push(data.ip);
  document.getElementById("heroMacHint").textContent = netParts.length ? netParts.join(" · ") : "尚未配置目标 MAC";
  document.getElementById("statLead").textContent = `${data.lead_minutes ?? 5} 分钟`;
  document.getElementById("statLastSync").textContent = formatShortDateTime(data.last_sync_at);
  document.getElementById("syncSource").textContent = data.source ? `来源：${data.source}` : "—";

  renderDeviceState(data);
  renderChips("wolTimesList", data.wol_times, false);
  renderChips("scheduleTimesList", data.schedule_times, true);

  if (forceForm || !configFormDirty) {
    document.getElementById("cfgEnabled").checked = Boolean(data.enabled);
    document.getElementById("cfgMac").value = currentMac;
    document.getElementById("cfgIp").value = data.ip || "";
    document.getElementById("cfgBroadcast").value = data.broadcast || "255.255.255.255";
    document.getElementById("cfgPort").value = data.port ?? 9;
    document.getElementById("cfgLeadMinutes").value = data.lead_minutes ?? 5;
    document.getElementById("cfgShutdownVerify").value = data.shutdown_verify_seconds ?? 60;
    configFormDirty = false;
  }

  renderHistory(data.history);
}

async function loadConfig(silent = false) {
  const refreshBtn = document.getElementById("refreshBtn");
  if (!silent) refreshBtn.classList.add("spinning");
  try {
    const result = await apiRequest("/api/config");
    document.getElementById("authCard").classList.add("hidden");
    renderConfig(result.data, { forceForm: !silent });
  } catch (error) {
    if (!silent) showToast(error.message, true);
  } finally {
    if (!silent) refreshBtn.classList.remove("spinning");
  }
}

async function handleSaveConfig(event) {
  event.preventDefault();
  const btn = document.getElementById("saveConfigBtn");
  btn.disabled = true;
  try {
    const payload = {
      enabled: document.getElementById("cfgEnabled").checked,
      mac: document.getElementById("cfgMac").value.trim(),
      ip: document.getElementById("cfgIp").value.trim(),
      broadcast: document.getElementById("cfgBroadcast").value.trim(),
      port: Number(document.getElementById("cfgPort").value),
      lead_minutes: Number(document.getElementById("cfgLeadMinutes").value),
      shutdown_verify_seconds: Number(document.getElementById("cfgShutdownVerify").value),
      source: "web-ui",
    };
    const result = await apiRequest("/api/config", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    renderConfig(result.data, { forceForm: true });
    showToast(result.message || "配置已保存");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function handleWakeNow() {
  if (!currentMac) {
    showToast("请先填写目标 MAC 地址", true);
    switchTab("tabConfig");
    document.getElementById("cfgMac").focus();
    return;
  }
  const btn = document.getElementById("wakeNowBtn");
  const textEl = btn.querySelector(".wake-button-text");
  const prevText = textEl.textContent;
  btn.disabled = true;
  textEl.textContent = "正在发送…";
  try {
    const result = await apiRequest("/api/wake", {
      method: "POST",
      body: JSON.stringify({}),
    });
    const targets = (result.data?.targets || []).join(", ");
    showToast(`已发送唤醒包至 ${result.data?.mac || ""}（${targets}）`);
    await loadConfig(true);
  } catch (error) {
    showToast(error.message, true);
  } finally {
    btn.disabled = false;
    textEl.textContent = prevText;
  }
}

async function handleProbeNow() {
  const btn = document.getElementById("probeNowBtn");
  const prev = btn.textContent;
  btn.disabled = true;
  btn.textContent = "检测中…";
  try {
    const result = await apiRequest("/api/probe", {
      method: "POST",
      body: JSON.stringify({}),
    });
    if (result.data?.snapshot) {
      renderConfig(result.data.snapshot);
    }
    const probe = result.data?.probe || {};
    if (!probe.checkable) {
      showToast("尚未配置目标 IP，请先在配置页填写或等待 PC 同步", true);
    } else if (probe.online) {
      showToast(`设备在线（${probe.method || "探测"}）`);
    } else {
      showToast("设备当前离线");
    }
  } catch (error) {
    showToast(error.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = prev;
  }
}

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

document.getElementById("configForm").addEventListener("input", () => {
  configFormDirty = true;
});
document.getElementById("configForm").addEventListener("change", () => {
  configFormDirty = true;
});
document.getElementById("configForm").addEventListener("submit", handleSaveConfig);
document.getElementById("wakeNowBtn").addEventListener("click", handleWakeNow);
document.getElementById("probeNowBtn").addEventListener("click", handleProbeNow);
document.getElementById("refreshBtn").addEventListener("click", () => loadConfig(false));
document.getElementById("saveTokenBtn").addEventListener("click", () => {
  setStoredToken(document.getElementById("tokenInput").value.trim());
  loadConfig(false);
});

(async function init() {
  document.getElementById("tokenInput").value = getStoredToken();
  try {
    const health = await fetch("/api/health").then((res) => res.json());
    if (health.auth_required && !getStoredToken()) {
      document.getElementById("authCard").classList.remove("hidden");
      return;
    }
  } catch {}
  await loadConfig(false);
})();
