"use strict";

const TOKEN_STORAGE_KEY = "autogame_wol_token";
let toastTimer = null;
let currentMac = "";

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
    const triggerLabel = item.trigger === "scheduled"
      ? `定时${item.scheduled_time ? ` ${item.scheduled_time}` : ""}`
      : "手动";
    const targets = Array.isArray(item.targets) ? item.targets.join(", ") : "";
    const detail = item.ok ? `${targets}:${item.port || 9}` : (item.error || "发送失败");
    const badgeClass = item.ok ? "status-green" : "status-red";
    const badgeText = item.ok ? "成功" : "失败";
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

function renderConfig(data) {
  currentMac = data.mac || "";
  const badge = document.getElementById("statusBadge");
  const active = Boolean(data.enabled && data.mac && (data.wol_times || []).length);
  badge.className = `status-badge ${active ? "status-green" : "status-gray"}`;
  badge.textContent = data.enabled ? (data.mac ? "定时已启用" : "待配置 MAC") : "定时已停用";

  document.getElementById("serverTime").textContent = formatTimeOnly(data.server_time);
  document.getElementById("statNextWake").textContent = formatShortDateTime(data.next_wake_at);
  document.getElementById("heroMacHint").textContent = currentMac ? `目标 MAC：${currentMac}` : "尚未配置目标 MAC";
  document.getElementById("statLead").textContent = `${data.lead_minutes ?? 5} 分钟`;
  document.getElementById("statLastSync").textContent = formatShortDateTime(data.last_sync_at);
  document.getElementById("syncSource").textContent = data.source ? `来源：${data.source}` : "—";

  renderChips("wolTimesList", data.wol_times, false);
  renderChips("scheduleTimesList", data.schedule_times, true);

  document.getElementById("cfgEnabled").checked = Boolean(data.enabled);
  document.getElementById("cfgMac").value = currentMac;
  document.getElementById("cfgBroadcast").value = data.broadcast || "255.255.255.255";
  document.getElementById("cfgPort").value = data.port ?? 9;
  document.getElementById("cfgLeadMinutes").value = data.lead_minutes ?? 5;

  renderHistory(data.history);
}

async function loadConfig(silent = false) {
  const refreshBtn = document.getElementById("refreshBtn");
  if (!silent) refreshBtn.classList.add("spinning");
  try {
    const result = await apiRequest("/api/config");
    document.getElementById("authCard").classList.add("hidden");
    renderConfig(result.data);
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
      broadcast: document.getElementById("cfgBroadcast").value.trim(),
      port: Number(document.getElementById("cfgPort").value),
      lead_minutes: Number(document.getElementById("cfgLeadMinutes").value),
      source: "web-ui",
    };
    const result = await apiRequest("/api/config", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    renderConfig(result.data);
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

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

document.getElementById("configForm").addEventListener("submit", handleSaveConfig);
document.getElementById("wakeNowBtn").addEventListener("click", handleWakeNow);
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
  setInterval(() => loadConfig(true), 15000);
})();
