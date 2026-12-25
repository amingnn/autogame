const STORAGE_THEME_KEY = "autogame.ui.theme";

const ICONS = {
  play: '<svg class="ui-icon ui-icon-fill" viewBox="0 0 24 24" aria-hidden="true"><path d="M7.5 5.5 18.5 12 7.5 18.5Z" /></svg>',
  pause: '<svg class="ui-icon ui-icon-fill" viewBox="0 0 24 24" aria-hidden="true"><rect x="6.5" y="5.5" width="4" height="13" rx="1" /><rect x="13.5" y="5.5" width="4" height="13" rx="1" /></svg>',
  stop: '<svg class="ui-icon ui-icon-fill" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>',
  grip: '<svg class="ui-icon ui-icon-fill" viewBox="0 0 16 16" aria-hidden="true"><circle cx="5.5" cy="3.5" r="1.15" /><circle cx="10.5" cy="3.5" r="1.15" /><circle cx="5.5" cy="8" r="1.15" /><circle cx="10.5" cy="8" r="1.15" /><circle cx="5.5" cy="12.5" r="1.15" /><circle cx="10.5" cy="12.5" r="1.15" /></svg>',
  chevron: '<svg class="ui-icon tsc-expand-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg>',
  folder: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 7.5h6l1.8 2h9.2v8.2a1.8 1.8 0 0 1-1.8 1.8H5.3a1.8 1.8 0 0 1-1.8-1.8Z" /><path d="M3.5 7.5V6.8A1.8 1.8 0 0 1 5.3 5h4l1.8 2.5" /></svg>',
  close: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m7 7 10 10M17 7 7 17" /></svg>',
  eye: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 12s3.2-5 9.5-5 9.5 5 9.5 5-3.2 5-9.5 5-9.5-5-9.5-5Z" /><circle cx="12" cy="12" r="2.2" /></svg>',
  eyeOff: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m4 4 16 16" /><path d="M10.6 6.2A10.8 10.8 0 0 1 12 6c6.3 0 9.5 6 9.5 6a17 17 0 0 1-3 3.8M6.3 6.4C3.8 8 2.5 12 2.5 12a17 17 0 0 0 5.2 4.8A10.5 10.5 0 0 0 12 18c1.1 0 2.1-.2 3-.5" /><path d="M9.8 9.8a3 3 0 0 0 4.4 4.4" /></svg>',
  moon: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.2 14.5A8.2 8.2 0 1 1 9.5 3.8a6.8 6.8 0 0 0 10.7 10.7Z" /></svg>',
  sun: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4" /><path d="M12 3v2.2M12 18.8V21M3 12h2.2M18.8 12H21M5.6 5.6l1.6 1.6M16.8 16.8l1.6 1.6M18.4 5.6l-1.6 1.6M7.2 16.8l-1.6 1.6" /></svg>',
  maximize: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="1.5" /></svg>',
  restore: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="5.5" y="8.5" width="10" height="10" rx="1.2" /><path d="M8.5 8.5V6.7A1.2 1.2 0 0 1 9.7 5.5h7.6a1.2 1.2 0 0 1 1.2 1.2v7.6a1.2 1.2 0 0 1-1.2 1.2h-1.8" /></svg>',
};

let currentState = null;
let scheduledTimesCache = null;
let scheduledTimesPromise = null;
let hubTestInFlight = false;
let latestHubConnInfo = null;
let latestAgentStatus = null;
let latestUpdatesSnapshot = null;
let updatesLoading = false;
let updatesChecking = false;
let currentScheduleMode = "nas";
let themePreference = "system";
const systemDarkQuery = window.matchMedia?.("(prefers-color-scheme: dark)") || null;
let refreshTimer = null;
let refreshInFlight = false;
let disconnectToastShown = false;
let toastTimer = null;
let batchRunActive = false;

let logsCleared = false;
let logsAutoScroll = true;
let logLevelFilter = "ALL";
let activeLogTab = "session";
let userSelectedLogTab = false;
let latestSessionLogLines = [];
let taskLogHistory = {};
let renderedLogsKey = "";
let renderedOverviewKey = "";
let renderedTaskSwitchKey = "";
let renderedLogTabsKey = "";
let renderedBatchButtonKey = null;

let settingsDirty = false;
let hubDirty = false;
let scheduleDirty = false;
const dirtyTasks = new Set();
const expandedTaskNames = new Set();
const autosaveTimers = new Map();
const autosaveInFlight = new Map();
let systemEditVersion = 0;
let hubEditVersion = 0;
let scheduleEditVersion = 0;
const taskEditVersions = new Map();
let completionSettingsBeforeOnce = null;
let currentConfigOptions = [];

let draggedTaskName = null;
let taskDragPointerId = null;
let taskDragOriginY = 0;
let taskDragActive = false;

function readStorage(key) {
  try { return window.localStorage.getItem(key); } catch { return null; }
}

function writeStorage(key, value) {
  try { window.localStorage.setItem(key, String(value)); } catch {}
}

function hasDesktopApi() {
  return Boolean(window.pywebview?.api);
}

function applyConnBadge(badgeId, textId, info, showWhenUnconfigured = false) {
  const badge = document.getElementById(badgeId);
  const text = document.getElementById(textId);
  if (!badge || !text) return;
  const view = formatHubConnectivity(info);
  badge.classList.remove("is-online", "is-offline", "is-testing");
  if (!view.visible && !showWhenUnconfigured) {
    badge.hidden = true;
    text.textContent = "";
    badge.dataset.tooltip = "";
    return;
  }
  badge.hidden = false;
  if (view.className) badge.classList.add(view.className);
  text.textContent = view.text;
  badge.dataset.tooltip = view.tooltip || "";
}

function renderHubConnectivity(info) {
  latestHubConnInfo = info || { status: "unconfigured" };
  applyConnBadge("hubConnBadge", "hubConnText", latestHubConnInfo, false);
  applyConnBadge("scheduleHubBadge", "scheduleHubStatusText", latestHubConnInfo, true);
}

async function testHubConnectivity(silent = false) {
  if (!hasDesktopApi() || hubTestInFlight) return;
  const urlInput = document.getElementById("hubUrl");
  const url = (
    urlInput?.value.trim()
    || currentState?.hub?.url
    || scheduledTimesCache?.hub?.url
    || ""
  ).trim();
  if (!url) {
    renderHubConnectivity({ status: "unconfigured" });
    if (!silent) showToast("请先填写中枢服务地址", true);
    return;
  }
  const button = document.getElementById("testHubButton");
  hubTestInFlight = true;
  if (button && !silent) button.disabled = true;
  if (!silent) renderHubConnectivity({ status: "testing" });
  try {
    const result = await callDesktop("get_wol_status", { url, enabled: true });
    const info = result.data || {};
    renderHubConnectivity(info);
    if (!silent) {
      if (info.online) {
        const latency = Number.isFinite(info.latency_ms) ? `（${info.latency_ms}ms）` : "";
        showToast(`NAS 中枢在线${latency}`);
      } else {
        showToast(`无法连接 NAS 中枢${info.error ? `：${info.error}` : ""}`, true);
      }
    }
  } catch (error) {
    renderHubConnectivity({ status: "offline", url, error: error.message });
    if (!silent) showToast(error.message, true);
  } finally {
    hubTestInFlight = false;
    if (button) button.disabled = false;
  }
}

function renderScheduleStartupWarning() {
  const warning = document.getElementById("scheduleStartupWarning");
  if (!warning) return;
  const scheduleEnabled = Boolean(document.getElementById("scheduleEnabled")?.checked);
  const startupKnown = typeof latestAgentStatus?.startup_supported === "boolean";
  const startupMissing = startupKnown && latestAgentStatus.startup_supported && !latestAgentStatus.startup_enabled;
  const shouldShow = currentScheduleMode === "nas" && scheduleEnabled && startupMissing;
  warning.classList.toggle("hidden", !shouldShow);
}

function renderAgentStatus(info) {
  const badge = document.getElementById("agentStatusBadge");
  const text = document.getElementById("agentStatusText");
  const startupInput = document.getElementById("agentStartupEnabled");
  const toggleBtn = document.getElementById("toggleAgentRunButton");
  const merged = info || latestAgentStatus || currentState?.agent || { running: false };
  const view = formatAgentStatus(merged);
  if (badge && text) {
    badge.classList.remove("is-online", "is-offline", "is-testing");
    if (view.className) badge.classList.add(view.className);
    text.textContent = view.text;
    badge.dataset.tooltip = view.tooltip;
  }
  if (toggleBtn) {
    toggleBtn.textContent = merged.running ? "停止" : "启动";
  }
  if (startupInput && typeof merged.startup_enabled === "boolean") {
    startupInput.checked = merged.startup_enabled;
  }
  renderScheduleStartupWarning();
}

async function restartAgentFromUI() {
  const button = document.getElementById("restartAgentButton");
  if (!hasDesktopApi() || button?.disabled) return;
  if (button) button.disabled = true;
  try {
    const result = await callDesktop("restart_agent");
    if (result.data) {
      latestAgentStatus = result.data;
      renderAgentStatus(latestAgentStatus);
    }
    showToast(result.message || "后台 Agent 已重启");
    await refreshStatus();
  } catch (error) {
    showToast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function toggleAgentRunFromUI() {
  const button = document.getElementById("toggleAgentRunButton");
  if (!hasDesktopApi() || button?.disabled) return;
  const isRunning = Boolean((latestAgentStatus || currentState?.agent)?.running);
  if (button) button.disabled = true;
  try {
    const result = await callDesktop(isRunning ? "stop_agent" : "start_agent");
    if (result.data) {
      latestAgentStatus = result.data;
      renderAgentStatus(latestAgentStatus);
    }
    showToast(result.message || (isRunning ? "后台 Agent 已停止" : "后台 Agent 已启动"));
    await refreshStatus();
  } catch (error) {
    showToast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

function renderCloseWindowAction(action) {
  const normalized = action === "exit" ? "exit" : "tray";
  document.querySelectorAll("#closeWindowActionSegmented [data-close-window-action]").forEach((button) => {
    const active = button.dataset.closeWindowAction === normalized;
    button.classList.toggle("active", active);
    button.setAttribute("aria-checked", String(active));
  });
}

async function loadAgentStatus() {
  if (!hasDesktopApi()) return;
  try {
    const result = await callDesktop("get_agent_status");
    latestAgentStatus = result.data || null;
    renderAgentStatus(latestAgentStatus);
  } catch {
    renderAgentStatus(currentState?.agent || { running: false });
  }
}

async function toggleAgentStartup(enabled) {
  const input = document.getElementById("agentStartupEnabled");
  if (!hasDesktopApi() || !input) return;
  input.disabled = true;
  try {
    const result = await callDesktop("set_agent_startup", Boolean(enabled));
    const data = result.data || {};
    latestAgentStatus = {
      ...(latestAgentStatus || currentState?.agent || {}),
      startup_supported: data.supported ?? true,
      startup_installed: Boolean(data.installed),
      startup_enabled: Boolean(data.enabled),
      startup_message: data.message || "",
    };
    renderAgentStatus(latestAgentStatus);
    showToast(result.message || (enabled ? "已开启后台 Agent 开机静默自启" : "已关闭后台 Agent 开机静默自启"));
  } catch (error) {
    input.checked = !enabled;
    showToast(error.message, true);
  } finally {
    input.disabled = false;
  }
}

function showToast(message, error = false) {
  const box = document.getElementById("toast");
  if (!box) return;
  box.textContent = message;
  box.classList.toggle("is-error", Boolean(error));
  box.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("visible"), 2600);
}

async function callDesktop(method, ...args) {
  if (!hasDesktopApi()) throw new Error("未连接到桌面服务，请通过桌面程序启动");
  const result = await window.pywebview.api[method](...args);
  if (!result?.ok) throw new Error(result?.error || "桌面操作失败");
  return result;
}

/* ===== Theme (System / Light / Dark) ===== */

function resolveEffectiveTheme(preference) {
  if (preference === "dark" || preference === "light") return preference;
  return systemDarkQuery?.matches ? "dark" : "light";
}

function applyTheme(preference, persist = false) {
  const normalized = ["system", "light", "dark"].includes(preference) ? preference : "system";
  themePreference = normalized;
  document.documentElement.dataset.theme = resolveEffectiveTheme(normalized);
  document.querySelectorAll("[data-theme-option]").forEach((button) => {
    const active = button.dataset.themeOption === normalized;
    button.classList.toggle("active", active);
    button.setAttribute("aria-checked", String(active));
  });
  if (persist) writeStorage(STORAGE_THEME_KEY, normalized);
}

systemDarkQuery?.addEventListener?.("change", () => {
  if (themePreference === "system") {
    document.documentElement.dataset.theme = resolveEffectiveTheme("system");
  }
});

/* ===== Floating Tooltip ===== */

let activeTooltipTarget = null;
let tooltipShowTimer = null;

function positionFloatingTooltip(target, tip) {
  const rect = target.getBoundingClientRect();
  const margin = 10;
  const gap = 8;
  tip.style.left = "0px";
  tip.style.top = "0px";
  const tipRect = tip.getBoundingClientRect();

  let left = rect.left + rect.width / 2 - tipRect.width / 2;
  left = Math.max(margin, Math.min(left, window.innerWidth - tipRect.width - margin));

  let top = rect.top - tipRect.height - gap;
  if (top < margin) {
    top = Math.min(window.innerHeight - tipRect.height - margin, rect.bottom + gap);
  }
  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.round(top)}px`;
}

function hideFloatingTooltip() {
  clearTimeout(tooltipShowTimer);
  activeTooltipTarget = null;
  const tip = document.getElementById("floatingTooltip");
  if (!tip) return;
  tip.classList.remove("visible");
  tip.hidden = true;
}

function showFloatingTooltip(target, immediate = false) {
  const text = target?.dataset?.tooltip?.trim();
  if (!text) { hideFloatingTooltip(); return; }
  clearTimeout(tooltipShowTimer);
  activeTooltipTarget = target;
  const render = () => {
    if (activeTooltipTarget !== target || !target.isConnected) return;
    const tip = document.getElementById("floatingTooltip");
    if (!tip) return;
    tip.textContent = text;
    tip.hidden = false;
    positionFloatingTooltip(target, tip);
    tip.classList.add("visible");
  };
  if (immediate) render();
  else tooltipShowTimer = setTimeout(render, 70);
}

document.addEventListener("pointerover", (event) => {
  const target = event.target.closest?.("[data-tooltip]");
  if (!target) return;
  if (target !== activeTooltipTarget) showFloatingTooltip(target, false);
});
document.addEventListener("pointerout", (event) => {
  if (!activeTooltipTarget) return;
  const related = event.relatedTarget?.closest?.("[data-tooltip]");
  if (related === activeTooltipTarget) return;
  if (related) showFloatingTooltip(related, false);
  else hideFloatingTooltip();
});
document.addEventListener("focusin", (event) => {
  const target = event.target.closest?.("[data-tooltip]");
  if (target) showFloatingTooltip(target, true);
});
document.addEventListener("focusout", (event) => {
  if (activeTooltipTarget && event.target.closest?.("[data-tooltip]") === activeTooltipTarget) {
    hideFloatingTooltip();
  }
});
document.addEventListener("pointerdown", hideFloatingTooltip, true);
window.addEventListener("scroll", hideFloatingTooltip, true);
window.addEventListener("blur", hideFloatingTooltip);

/* ===== Helpers ===== */

function taskDisplayName(task) {
  if (task && typeof task === "object") return task.display_name || task.name;
  return String(task ?? "");
}

function renderTaskIcon(task) {
  const source = task?.icon || "";
  if (!source) return `<span>${escapeHtml(String(task?.name || "").slice(0, 1).toUpperCase())}</span>`;
  return `<img class="task-icon-image" src="${escapeHtml(source)}" alt="">`;
}

function renderHelpIcon(message, className = "field-help") {
  if (!message) return "";
  return `<span class="${className}" tabindex="0" data-tooltip="${escapeHtml(message)}" aria-label="${escapeHtml(message)}">?</span>`;
}

function nextScheduledLabel() {
  if (!scheduledTimesCache?.enabled || !scheduledTimesCache.times?.length) return "";
  const nowParts = beijingDateParts(new Date());
  if (!nowParts) return "";
  const nowMinutes = nowParts.hour * 60 + nowParts.minute;
  const valid = scheduledTimesCache.times
    .map((t) => String(t || "").trim())
    .filter((t) => /^\d{2}:\d{2}$/.test(t))
    .sort();
  if (!valid.length) return "";
  const upcoming = valid.find((t) => {
    const [h, m] = t.split(":").map(Number);
    return h * 60 + m > nowMinutes;
  });
  return upcoming ? `下次计划 ${upcoming}` : `明日计划 ${valid[0]}`;
}

/* ===== Page 1: Overview Rendering ===== */

function renderBatchButton() {
  const button = document.getElementById("topRunButton");
  if (!button) return;
  const stopping = batchRunActive;
  const label = stopping ? "全部停止" : "全部运行";
  const hint = stopping ? "停止全部运行中的任务" : "只启动次数未达标的任务";
  const renderKey = `${stopping}:${label}`;
  if (renderedBatchButtonKey === renderKey) return;
  renderedBatchButtonKey = renderKey;
  button.classList.toggle("primary-button", !stopping);
  button.classList.toggle("stop-button", stopping);
  button.innerHTML = `${stopping ? ICONS.stop : ICONS.play}<span>${label}</span>`;
  button.dataset.tooltip = hint;
  button.setAttribute("aria-label", `${label}，${hint}`);
}

function renderOverviewSummary() {
  const tasks = currentState?.tasks || [];
  const enabledTasks = tasks.filter((task) => task.enabled);
  const runningCount = tasks.filter((task) => ["starting", "running"].includes(task.state)).length;
  const failedCount = enabledTasks.filter((task) => ["failed", "timed_out"].includes(task.state)).length;
  const doneCount = enabledTasks.filter((task) => {
    const limit = Number(task.daily_success_limit || 0);
    return limit > 0 && Number(task.daily_success_count || 0) >= limit;
  }).length;

  if (currentState?.batch_running) batchRunActive = true;
  else if (runningCount === 0 && currentState?.status !== "running") batchRunActive = false;
  renderBatchButton();

  const cancelPowerButton = document.getElementById("cancelPowerActionButton");
  if (cancelPowerButton) {
    cancelPowerButton.classList.toggle("is-active", Boolean(currentState?.power_pending));
  }

  const titleEl = document.getElementById("overviewSummaryTitle");
  if (titleEl) {
    if (!tasks.length) {
      titleEl.textContent = "概览";
    } else if (runningCount > 0) {
      titleEl.textContent = `运行中 · ${runningCount} / ${enabledTasks.length || tasks.length}`;
    } else if (failedCount > 0) {
      titleEl.textContent = `今日 ${doneCount} / ${enabledTasks.length} · ${failedCount} 项异常`;
    } else if (enabledTasks.length === 0) {
      titleEl.textContent = "未启用任务";
    } else if (doneCount === enabledTasks.length) {
      titleEl.textContent = `今日全部完成 · ${doneCount} / ${enabledTasks.length}`;
    } else {
      titleEl.textContent = `今日进度 · ${doneCount} / ${enabledTasks.length}`;
    }
  }

  const metaEl = document.getElementById("overviewSummaryMeta");
  if (metaEl) {
    const nextText = nextScheduledLabel();
    metaEl.textContent = nextText;
    metaEl.hidden = !nextText;
  }
}

function renderOverviewTaskGrid() {
  const grid = document.getElementById("overviewTaskGrid");
  if (!grid) return;
  const tasks = currentState?.tasks || [];
  const renderKey = JSON.stringify([
    activeLogTab,
    tasks.map((task) => {
      const latestRun = latestTaskRun(task.name);
      return [
        task.name,
        task.state,
        task.enabled,
        task.daily_success_count,
        task.daily_success_limit,
        task.last_success_at,
        latestRun?.finalEntry?.message || "",
        taskStatusPresentation(task).label,
        taskStatusPresentation(task).className,
      ];
    }),
  ]);
  if (renderKey === renderedOverviewKey) return;
  renderedOverviewKey = renderKey;

  if (!tasks.length) {
    grid.innerHTML = "";
    return;
  }

  grid.innerHTML = tasks.map((task) => {
    const status = taskStatusPresentation(task);
    const isRunning = ["starting", "running"].includes(task.state);
    const isSelected = activeLogTab === task.name;
    const count = Number(task.daily_success_count || 0);
    const limit = Number(task.daily_success_limit || 0);
    const quotaText = limit > 0 ? `${count} / ${limit}` : "—";
    const quotaClass = limit > 0 ? (count >= limit ? "status-green" : "status-yellow") : "status-gray";
    const quotaPercent = limit > 0 ? Math.min(100, Math.round((count / limit) * 100)) : 0;

    const intervalText = formatElapsedHours(task.last_success_at);
    const intervalClass = taskTimeStatusClass(task, task.last_success_at);
    const lastSuccessText = formatStatusDateTime(task.last_success_at);
    const lastSuccessClass = taskTimeStatusClass(task, task.last_success_at);

    const latestRun = latestTaskRun(task.name);
    const summaryText = latestRun?.finalEntry?.message || "—";
    const summaryClass = latestRun?.finalEntry ? subtaskStatusClass(summaryText) : "";
    const runHint = isRunning ? "暂停当前任务" : "无论次数是否达标均启动";

    return `<article class="overview-task-card ${isSelected ? "is-selected" : ""} ${task.enabled ? "" : "is-disabled"}" data-select-log="${escapeHtml(task.name)}">
      <div class="otc-head">
        <div class="otc-identity">
          <span class="task-icon">${renderTaskIcon(task)}</span>
          <div class="otc-title-wrap">
            <strong class="otc-title">${escapeHtml(taskDisplayName(task))}</strong>
            <div class="otc-status-row">
              <span class="status-inline ${status.className}"><i class="semantic-dot ${status.className}"></i>${escapeHtml(status.label)}</span>
              ${renderHelpIcon(taskStatusTooltip(task))}
            </div>
          </div>
        </div>
        <button class="otc-run-button ${isRunning ? "is-running" : ""}" type="button" data-run-task="${escapeHtml(task.name)}" data-running="${isRunning}" data-tooltip="${escapeHtml(runHint)}" aria-label="${escapeHtml(taskDisplayName(task))}${isRunning ? "暂停" : "运行"}">
          ${isRunning ? ICONS.pause : ICONS.play}
        </button>
      </div>

      <div class="otc-quota">
        <div class="otc-quota-row">
          <span class="otc-quota-label">今日 ${escapeHtml(quotaText)}${renderHelpIcon(taskQuotaTooltip(task))}</span>
          <span class="otc-interval"><i class="semantic-dot ${intervalClass}"></i>${escapeHtml(intervalText)}${renderHelpIcon(taskTimeTooltip(task, "执行间隔"))}</span>
        </div>
        <div class="quota-bar"><div class="quota-bar-fill ${quotaClass}" style="width:${quotaPercent}%"></div></div>
      </div>

      <div class="otc-meta-row">
        <span>最近成功</span>
        <span class="otc-meta-value"><i class="semantic-dot ${lastSuccessClass}"></i>${escapeHtml(lastSuccessText)}${renderHelpIcon(taskTimeTooltip(task, "最近成功时间"))}</span>
      </div>

      <div class="otc-last ${summaryClass}">${escapeHtml(summaryText)}</div>
    </article>`;
  }).join("");
}

/* ===== Unified Logs Viewer ===== */

function setActiveLogTab(tab, explicit = true) {
  if (explicit) userSelectedLogTab = true;
  if (activeLogTab === tab) return;
  activeLogTab = tab;
  renderedLogsKey = "";
  renderedOverviewKey = "";
  renderOverviewTaskGrid();
  renderLogSourceTabs();
  renderActiveLogView();
}

function renderLogSourceTabs() {
  const container = document.getElementById("logSourceTabs");
  if (!container) return;
  const tasks = currentState?.tasks || [];
  const tabs = [
    { id: "session", label: "本次会话" },
    ...tasks.map((task) => ({ id: task.name, label: taskDisplayName(task) })),
  ];
  const key = JSON.stringify([activeLogTab, tabs]);
  if (key !== renderedLogTabsKey) {
    renderedLogTabsKey = key;
    container.innerHTML = tabs.map((tab) => (
      `<button class="segmented-tab ${tab.id === activeLogTab ? "active" : ""}" type="button" role="tab" aria-selected="${tab.id === activeLogTab}" data-log-tab="${escapeHtml(tab.id)}">${escapeHtml(tab.label)}</button>`
    )).join("");
  }

  const isSession = activeLogTab === "session";
  const levelFilter = document.getElementById("logLevelFilter");
  const clearBtn = document.getElementById("clearLogsButton");
  const helpIcon = document.getElementById("logSourceHelp");
  if (levelFilter) levelFilter.hidden = !isSession;
  if (clearBtn) clearBtn.hidden = !isSession;
  if (helpIcon) {
    helpIcon.hidden = isSession;
    if (!isSession) {
      const tip = taskRunDetailsTooltip();
      helpIcon.dataset.tooltip = tip;
      helpIcon.setAttribute("aria-label", tip);
    }
  }
}

function parseLogLine(line) {
  const match = String(line).match(/^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\s*\|\s*([A-Za-z]+)\s*\|\s*([^|]+?)\s*\|\s*(.*)$/);
  if (!match) return { time: "", timestamp: "", level: "INFO", component: "", message: String(line) };
  return { time: match[1].slice(11, 19), timestamp: match[1], level: match[2].toUpperCase(), component: match[3].trim(), message: match[4] };
}

function latestTaskRun(taskName) {
  const entries = taskLogHistory[taskName] || [];
  let lastStart = -1;
  entries.forEach((entry, index) => {
    if (/^任务开始[，,:：]\s*任务类型/.test(entry.message)) lastStart = index;
  });
  let runEntries = lastStart >= 0 ? entries.slice(lastStart) : entries.slice(-1);
  if (lastStart >= 0) {
    const terminalIndex = runEntries.findIndex((entry, index) => index > 0 && /^(?:任务完成，耗时 |任务失败[：:]|任务超时)/.test(entry.message));
    if (terminalIndex >= 0) runEntries = runEntries.slice(0, terminalIndex + 1);
  }
  return runEntries.length
    ? { startedAt: lastStart >= 0 ? entries[lastStart] : runEntries.at(-1), finalEntry: runEntries.at(-1), entries: runEntries }
    : null;
}

function updatePinLogsButton() {
  const button = document.getElementById("pinLogsButton");
  if (!button) return;
  button.classList.toggle("active", logsAutoScroll);
  button.setAttribute("aria-pressed", String(logsAutoScroll));
}

function renderActiveLogView() {
  const content = document.getElementById("logsContent");
  if (!content) return;
  renderLogSourceTabs();

  if (activeLogTab === "session") {
    const entries = filterLogEntries(latestSessionLogLines.map(parseLogLine), logLevelFilter);
    const key = `session:${logLevelFilter}:${entries.length}:${entries.at(-1)?.timestamp || ""}:${entries.at(-1)?.message || ""}`;
    if (key === renderedLogsKey) return;
    renderedLogsKey = key;
    if (!entries.length) {
      content.innerHTML = '<div class="log-empty">—</div>';
      return;
    }
    content.innerHTML = entries.map((entry) => {
      const levelClass = `log-${entry.level.toLowerCase().replace(/[^a-z]/g, "")}`;
      const componentTag = entry.component ? `<span class="log-component">${escapeHtml(entry.component)}</span>` : "";
      return `<div class="log-line ${levelClass}"><time class="log-time">${escapeHtml(entry.time)}</time><span class="log-message">${componentTag}${escapeHtml(entry.message)}</span></div>`;
    }).join("");
  } else {
    const run = latestTaskRun(activeLogTab);
    const entries = run?.entries || [];
    const key = `task:${activeLogTab}:${entries.length}:${entries.at(-1)?.timestamp || ""}:${entries.at(-1)?.message || ""}`;
    if (key === renderedLogsKey) return;
    renderedLogsKey = key;
    if (!entries.length) {
      content.innerHTML = '<div class="log-empty">—</div>';
      return;
    }
    content.innerHTML = entries.map((entry) => {
      const levelClass = `log-${entry.level.toLowerCase().replace(/[^a-z]/g, "")}`;
      const statusClass = subtaskStatusClass(entry.message);
      return `<div class="log-line ${levelClass}"><time class="log-time">${escapeHtml(entry.time)}</time><span class="log-message subtask-status ${statusClass}">${escapeHtml(entry.message)}</span></div>`;
    }).join("");
  }

  if (logsAutoScroll) {
    content.scrollTop = content.scrollHeight;
  }
}

/* ===== Page 2: Tasks (cc-switch Style Cards) ===== */

function buildTaskConfigSummary(task) {
  const parts = [];
  if (task.daily_success_limit) parts.push(`每日 ${task.daily_success_limit} 次`);
  if (Number(task.start_delay_seconds || 0) > 0) parts.push(`延迟 ${task.start_delay_seconds} 秒`);
  if (task.allow_failure_timeout) parts.push(`超时 ${task.failure_timeout_minutes ?? 15} 分钟`);
  if (task.requires_script) parts.push(task.script_path || "未配置脚本路径");
  if (task.name === "skyland_sign") {
    parts.push(task.account_phone || (task.account_password_configured ? "已配置账号" : "使用缓存 Token"));
  }
  return parts.join(" · ");
}

function renderTaskCardConfigFields(task) {
  const fields = [];
  if (task.allow_custom_daily_limit) {
    const hint = "只有成功完成才计入每日次数；失败或超时不计数。";
    fields.push(`<div class="detail-field"><label><span>每日次数</span>${renderHelpIcon(hint)}</label><input type="number" min="1" step="1" data-field="daily_success_limit" value="${task.daily_success_limit ?? 2}"></div>`);
  }
  const delayHelp = "并行模式按任务顺序累计偏移，以整批开始时间为基准；串行模式等上一个任务完成后再计时。批次首个可运行任务立即启动。";
  fields.push(`<div class="detail-field"><label><span>距上一个任务延迟（秒）</span>${renderHelpIcon(delayHelp)}</label><input type="number" min="0" max="86400" step="1" data-field="start_delay_seconds" value="${task.start_delay_seconds ?? 0}"></div>`);
  if (task.allow_failure_timeout) {
    const hint = "连续无有效业务日志达到该时长后，按超时失败结束本次运行。";
    fields.push(`<div class="detail-field"><label><span>失败判定时长（分钟）</span>${renderHelpIcon(hint)}</label><input type="number" min="1" max="1440" step="1" data-field="failure_timeout_minutes" value="${task.failure_timeout_minutes ?? 15}"></div>`);
  }
  if (task.requires_script) {
    const inputId = `taskScriptPath_${task.name}`;
    fields.push(`<div class="detail-field full-field">
      <label for="${escapeHtml(inputId)}">脚本 exe 路径</label>
      <div class="input-action-wrap">
        <input id="${escapeHtml(inputId)}" type="text" data-field="script_path" value="${escapeHtml(task.script_path || "")}">
        <button class="field-icon-button" type="button" data-pick-target="${escapeHtml(inputId)}" data-pick-mode="file" data-tooltip="选择文件" aria-label="选择脚本路径">${ICONS.folder}</button>
      </div>
    </div>`);
  }
  if (task.name === "skyland_sign") {
    fields.push(`<div class="detail-field"><label>森空岛手机号</label><input type="text" inputmode="tel" data-field="account_phone" value="${escapeHtml(task.account_phone || "")}"></div>`);
    fields.push(`<div class="detail-field"><label>森空岛密码</label><input type="password" autocomplete="new-password" data-field="account_password" placeholder="${task.account_password_configured ? "已配置" : ""}"></div>`);
  }
  return `<div class="task-config-grid">${fields.join("")}</div>`;
}

function renderTaskSwitchList() {
  if (draggedTaskName || dirtyTasks.size > 0) return;
  const list = document.getElementById("taskSwitchList");
  if (!list) return;
  const tasks = currentState?.tasks || [];
  const renderKey = JSON.stringify([
    [...expandedTaskNames].sort(),
    tasks.map((task) => [
      task.name,
      task.state,
      task.enabled,
      task.daily_success_limit,
      task.start_delay_seconds,
      task.failure_timeout_minutes,
      task.script_path,
      task.account_phone,
      task.account_password_configured,
    ]),
  ]);
  if (renderKey === renderedTaskSwitchKey) return;
  renderedTaskSwitchKey = renderKey;

  if (!tasks.length) {
    list.innerHTML = '<div class="log-empty">暂无任务</div>';
    return;
  }

  list.innerHTML = tasks.map((task) => {
    const expanded = expandedTaskNames.has(task.name);
    const isRunning = ["starting", "running"].includes(task.state);
    const runHint = isRunning ? "暂停当前任务" : "无论次数是否达标均启动";
    return `<article class="task-switch-card ${expanded ? "is-expanded" : ""} ${task.enabled ? "" : "is-disabled"}" data-task="${escapeHtml(task.name)}">
      <div class="tsc-header" data-toggle-expand="${escapeHtml(task.name)}">
        <span class="task-drag-handle" data-tooltip="拖动调整顺序" aria-hidden="true">${ICONS.grip}</span>
        <span class="task-icon">${renderTaskIcon(task)}</span>
        <div class="tsc-info">
          <div class="tsc-title-row">
            <strong class="tsc-title">${escapeHtml(taskDisplayName(task))}</strong>
          </div>
          <div class="tsc-summary">${escapeHtml(buildTaskConfigSummary(task))}</div>
        </div>
        <div class="tsc-actions">
          <button class="subtle-action-button ${isRunning ? "is-active" : ""}" type="button" data-run-task="${escapeHtml(task.name)}" data-running="${isRunning}" data-tooltip="${escapeHtml(runHint)}">
            ${isRunning ? "暂停" : "运行"}
          </button>
          <label class="switch-field" data-tooltip="${task.enabled ? "已启用" : "已禁用"}">
            <input type="checkbox" data-toggle-task="${escapeHtml(task.name)}" ${task.enabled ? "checked" : ""} aria-label="启用 ${escapeHtml(taskDisplayName(task))}">
          </label>
          ${ICONS.chevron}
        </div>
      </div>
      <div class="tsc-body">
        ${renderTaskCardConfigFields(task)}
      </div>
    </article>`;
  }).join("");
}

async function saveTaskEnabledToggle(taskName, enabled) {
  if (!hasDesktopApi()) return;
  try {
    await callDesktop("update_task_config", taskName, {
      enabled: Boolean(enabled),
      config_revision: currentState?.config_revision,
    });
    showToast(enabled ? "任务已启用" : "任务已禁用");
    await refreshStatus();
  } catch (error) {
    showToast(error.message, true);
    await refreshStatus();
  }
}

async function saveTaskCard(taskName) {
  const editVersion = taskEditVersions.get(taskName) || 0;
  const task = (currentState?.tasks || []).find((item) => item.name === taskName);
  const card = document.querySelector(`.task-switch-card[data-task="${CSS.escape(taskName)}"]`);
  if (!task || !card || !hasDesktopApi()) return;

  const patch = {
    enabled: Boolean(card.querySelector(`[data-toggle-task]`)?.checked),
    start_delay_seconds: Number(card.querySelector('[data-field="start_delay_seconds"]')?.value ?? 0),
    config_revision: currentState.config_revision,
  };
  if (task.allow_custom_daily_limit) {
    const el = card.querySelector('[data-field="daily_success_limit"]');
    if (el) patch.daily_success_limit = Number(el.value);
  }
  if (task.allow_failure_timeout) {
    const el = card.querySelector('[data-field="failure_timeout_minutes"]');
    if (el) patch.failure_timeout_minutes = Number(el.value);
  }
  if (task.requires_script) {
    const el = card.querySelector('[data-field="script_path"]');
    if (el) patch.script_path = el.value.trim();
  }
  if (task.name === "skyland_sign") {
    const phone = card.querySelector('[data-field="account_phone"]')?.value.trim() || "";
    const password = card.querySelector('[data-field="account_password"]')?.value || "";
    const account = { phone };
    if (password) account.password = password;
    patch.account = account;
  }

  try {
    await callDesktop("update_task_config", task.name, patch);
    showToast("任务配置已保存");
    if ((taskEditVersions.get(taskName) || 0) === editVersion) {
      dirtyTasks.delete(taskName);
    }
    await refreshStatus();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function persistTaskOrder(order) {
  if (!hasDesktopApi()) {
    showToast("未连接到桌面服务，无法保存任务顺序", true);
    renderTaskSwitchList();
    return;
  }
  try {
    const result = await callDesktop("update_task_order", order, currentState?.config_revision);
    currentState = { ...currentState, ...result.data };
    renderedOverviewKey = "";
    renderedTaskSwitchKey = "";
    renderedLogTabsKey = "";
    renderAll();
    showToast("任务顺序已保存");
  } catch (error) {
    showToast(error.message, true);
    await refreshStatus();
  }
}

/* ===== Autosave & System Config ===== */

function queueAutosave(key, save, delay = 500) {
  clearTimeout(autosaveTimers.get(key));
  autosaveTimers.set(key, setTimeout(() => {
    autosaveTimers.delete(key);
    const previous = autosaveInFlight.get(key) || Promise.resolve();
    const pending = previous.catch(() => {}).then(save).finally(() => {
      if (autosaveInFlight.get(key) === pending) autosaveInFlight.delete(key);
    });
    autosaveInFlight.set(key, pending);
  }, delay));
}

function resetServerKeyField(configured = Boolean(currentState?.system?.server_chan_key_configured)) {
  const input = document.getElementById("systemSendKey");
  const button = document.getElementById("toggleServerKey");
  if (!input || !button) return;
  input.type = "password";
  input.value = configured ? "••••••••••••" : "";
  input.dataset.masked = String(configured);
  input.dataset.keyLoaded = "false";
  button.dataset.tooltip = "显示 Server 酱 Key";
  button.setAttribute("aria-label", "显示 Server 酱 Key");
  button.innerHTML = ICONS.eye;
}

function readPostRunControls() {
  return {
    stop_processes_after_completion: document.getElementById("systemStopProcessesAfterCompletion").checked,
    server_chan_enabled: document.getElementById("systemServerChanEnabled").checked,
    completion_action: document.getElementById("systemCompletionAction").value,
  };
}

function applyPostRunControls(values) {
  if (!values) return;
  document.getElementById("systemStopProcessesAfterCompletion").checked = Boolean(
    values.stop_processes_after_completion ?? true,
  );
  document.getElementById("systemServerChanEnabled").checked = Boolean(
    values.server_chan_enabled,
  );
  if (values.completion_action) {
    document.getElementById("systemCompletionAction").value = values.completion_action;
  }
}

function renderSystemConfig() {
  const system = currentState?.system;
  if (!system || settingsDirty) return;
  document.getElementById("systemLogLevel").value = system.log_level;
  document.getElementById("systemTimeout").value = system.automation_timeout_minutes;
  document.getElementById("systemStartDelay").value = system.automation_start_delay_seconds;
  document.getElementById("systemTaskExecutionMode").value = system.task_execution_mode || "parallel";
  if (!document.getElementById("completionActionOnce").checked) {
    applyPostRunControls(system);
  }
  document.getElementById("systemDelay").value = system.completion_action_delay_seconds;
  document.getElementById("systemMuteDuringAutomation").checked = system.mute_during_automation;
  renderCloseWindowAction(system.close_window_action);
  document.getElementById("systemSendKey").placeholder = system.server_chan_key_configured ? "已配置，留空保持原值" : "未配置";
  resetServerKeyField(system.server_chan_key_configured);
}

async function saveSystemConfig() {
  const editVersion = systemEditVersion;
  if (!hasDesktopApi()) return;
  const sendKey = document.getElementById("systemSendKey").value.trim();
  const patch = {
    log_level: document.getElementById("systemLogLevel").value,
    automation_timeout_minutes: Number(document.getElementById("systemTimeout").value),
    automation_start_delay_seconds: Number(document.getElementById("systemStartDelay").value),
    task_execution_mode: document.getElementById("systemTaskExecutionMode").value,
    stop_processes_after_completion: document.getElementById("systemStopProcessesAfterCompletion").checked,
    completion_action: document.getElementById("systemCompletionAction").value,
    completion_action_delay_seconds: Number(document.getElementById("systemDelay").value),
    mute_during_automation: document.getElementById("systemMuteDuringAutomation").checked,
    server_chan_enabled: document.getElementById("systemServerChanEnabled").checked,
    config_revision: currentState.config_revision,
  };
  if (document.getElementById("completionActionOnce").checked) {
    delete patch.stop_processes_after_completion;
    delete patch.completion_action;
    delete patch.server_chan_enabled;
  }
  if (sendKey && document.getElementById("systemSendKey").dataset.masked !== "true") {
    patch.server_chan_key = sendKey;
  }
  try {
    await callDesktop("update_system_config", patch);
    showToast("设置已保存");
    if (editVersion === systemEditVersion) settingsDirty = false;
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

function resetHubTokenField(configured = Boolean(currentState?.hub?.token_configured)) {
  const input = document.getElementById("hubToken");
  const button = document.getElementById("toggleHubToken");
  if (!input || !button) return;
  input.type = "password";
  input.value = configured ? "••••••••••••" : "";
  input.dataset.masked = String(configured);
  input.dataset.edited = "false";
  input.dataset.tokenLoaded = "false";
  input.placeholder = configured ? "已配置，留空保持原值" : "可选";
  button.dataset.tooltip = "显示访问密钥";
  button.setAttribute("aria-label", "显示访问密钥");
  button.innerHTML = ICONS.eye;
}

function renderHubConfig() {
  const hub = currentState?.hub;
  if (!hub || hubDirty) return;
  const enabledEl = document.getElementById("hubEnabled");
  const urlEl = document.getElementById("hubUrl");
  const skipEl = document.getElementById("hubSkipOnMajorGameUpdate");
  if (enabledEl) enabledEl.checked = Boolean(hub.enabled);
  if (urlEl) urlEl.value = hub.url || "";
  if (skipEl) skipEl.checked = Boolean(hub.skip_on_major_game_update);
  resetHubTokenField(Boolean(hub.token_configured));
  if (!hub.url) {
    renderHubConnectivity({ status: "unconfigured" });
  } else if (!latestHubConnInfo || latestHubConnInfo.url !== hub.url) {
    void testHubConnectivity(true);
  }
}

async function saveHubConfig() {
  const editVersion = hubEditVersion;
  if (!hasDesktopApi()) return;
  const wasEnabled = Boolean(currentState?.hub?.enabled);
  const enabled = Boolean(document.getElementById("hubEnabled")?.checked);
  const url = document.getElementById("hubUrl")?.value.trim() || "";
  const skipOnMajor = Boolean(document.getElementById("hubSkipOnMajorGameUpdate")?.checked);
  const tokenInput = document.getElementById("hubToken");
  const patch = {
    enabled,
    url,
    skip_on_major_game_update: skipOnMajor,
    config_revision: currentState?.config_revision,
  };
  if (tokenInput && tokenInput.dataset.edited === "true" && tokenInput.dataset.masked !== "true") {
    const rawToken = tokenInput.value.trim();
    if (rawToken) patch.token = rawToken;
    else if (currentState?.hub?.token_configured) patch.clear_token = true;
  }
  try {
    await callDesktop("update_hub_config", patch);
    let toastMessage = "中枢设置已保存";
    if (!wasEnabled && enabled && latestAgentStatus?.startup_supported && !latestAgentStatus?.startup_enabled) {
      try {
        const startupRes = await callDesktop("set_agent_startup", true);
        if (startupRes.data) {
          latestAgentStatus = {
            ...(latestAgentStatus || currentState?.agent || {}),
            startup_supported: startupRes.data.supported ?? true,
            startup_installed: Boolean(startupRes.data.installed),
            startup_enabled: Boolean(startupRes.data.enabled),
            startup_message: startupRes.data.message || "",
          };
          renderAgentStatus(latestAgentStatus);
        }
        toastMessage = "中枢已启用，已联动开启开机静默自启";
      } catch {}
    }
    showToast(toastMessage);
    if (editVersion === hubEditVersion) hubDirty = false;
    scheduledTimesCache = null;
    scheduledTimesPromise = null;
    await refreshStatus();
    if (url) void testHubConnectivity(true);
    else renderHubConnectivity({ status: "unconfigured" });
  } catch (error) {
    showToast(error.message, true);
  }
}

async function toggleHubTokenVisibility() {
  const input = document.getElementById("hubToken");
  const button = document.getElementById("toggleHubToken");
  if (!input || !button) return;
  hubDirty = true;
  if (input.type === "password") {
    if (input.dataset.masked === "true" || !input.value) {
      try {
        const token = (await callDesktop("get_hub_token")).data?.token || "";
        input.value = token;
        input.dataset.masked = "false";
        input.dataset.tokenLoaded = "true";
      } catch (error) {
        showToast(error.message, true);
        return;
      }
    }
    input.type = "text";
    button.dataset.tooltip = "隐藏访问密钥";
    button.setAttribute("aria-label", "隐藏访问密钥");
    button.innerHTML = ICONS.eyeOff;
    return;
  }
  input.type = "password";
  button.dataset.tooltip = "显示访问密钥";
  button.setAttribute("aria-label", "显示访问密钥");
  button.innerHTML = ICONS.eye;
}

/* ===== Global Render & Navigation ===== */

function renderAll() {
  renderOverviewSummary();
  renderOverviewTaskGrid();
  renderLogSourceTabs();
  renderActiveLogView();
  renderTaskSwitchList();
  renderSystemConfig();
  renderHubConfig();
  if (currentState?.agent) {
    latestAgentStatus = { ...(latestAgentStatus || {}), ...currentState.agent };
    renderAgentStatus(latestAgentStatus);
  }
}

function setActivePage(page) {
  hideFloatingTooltip();
  document.querySelector(".app-shell").dataset.activePage = page;
  document.querySelectorAll("[data-page-panel]").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.pagePanel !== page);
  });
  document.querySelectorAll(".nav-item").forEach((button) => {
    button.classList.toggle("active", button.dataset.page === page);
  });
  if (page === "schedule") {
    void loadScheduleTimes();
    if (typeof latestAgentStatus?.startup_supported !== "boolean") {
      void loadAgentStatus();
    } else {
      renderScheduleStartupWarning();
    }
  }
  if (page === "updates") {
    renderUpdatesPage();
    void loadUpdates(true);
  }
  if (page === "config") {
    renderSystemConfig();
    renderHubConfig();
    void loadAgentStatus();
  }
  if (page === "tasks") renderTaskSwitchList();
  if (page === "overview") {
    renderOverviewSummary();
    renderOverviewTaskGrid();
    renderActiveLogView();
  }
}

function renderDisconnectedState() {
  const grid = document.getElementById("overviewTaskGrid");
  if (grid && !currentState) {
    grid.innerHTML = '<div class="log-empty">未连接桌面服务</div>';
  }
}

async function refreshStatus() {
  if (!hasDesktopApi()) {
    renderDisconnectedState();
    return;
  }
  if (refreshInFlight) return;
  refreshInFlight = true;
  try {
    currentState = (await callDesktop("get_status")).data;
    disconnectToastShown = false;
    renderAll();
    await loadLogs();
  } catch {
    if (!disconnectToastShown) {
      disconnectToastShown = true;
      showToast("桌面服务连接异常", true);
    }
  } finally {
    refreshInFlight = false;
  }
}

async function loadLogs() {
  if (!hasDesktopApi()) return;
  try {
    const [sessionResult, historyResult] = await Promise.all([
      callDesktop("get_recent_logs", 120),
      callDesktop("get_recent_task_logs"),
    ]);
    const history = {};
    for (const line of historyResult.data || []) {
      const entry = parseLogLine(line);
      if (currentState?.tasks?.some((task) => task.name === entry.component)) {
        (history[entry.component] ||= []).push(entry);
      }
    }
    taskLogHistory = history;
    if (!logsCleared) {
      latestSessionLogLines = sessionResult.data || [];
    }
    if (!userSelectedLogTab && activeLogTab === "session" && latestSessionLogLines.length === 0) {
      const firstWithHistory = (currentState?.tasks || []).find((t) => (taskLogHistory[t.name] || []).length > 0);
      if (firstWithHistory) activeLogTab = firstWithHistory.name;
    }
    renderOverviewTaskGrid();
    renderActiveLogView();
  } catch (error) { showToast(error.message, true); }
}

/* ===== Page 4: Updates ===== */

function renderUpdatesNavBadge() {
  const dot = document.getElementById("updatesNavDot");
  if (!dot) return;
  const view = normalizeDesktopUpdates(latestUpdatesSnapshot || {});
  dot.classList.toggle("hidden", !view.hasAnyUpdate);
  dot.classList.toggle("is-major", view.hasMajorUpdate);
}

function renderUpdatesPage() {
  const metaEl = document.getElementById("updatesMeta");
  const grid = document.getElementById("updatesCardGrid");
  if (!grid) return;
  const view = normalizeDesktopUpdates(latestUpdatesSnapshot || {});
  if (metaEl) {
    const parts = [view.mode === "hub" ? "NAS 中枢" : "本机直检"];
    if (view.checkedAt) parts.push(`检测于 ${formatCompactDateTime(view.checkedAt)}`);
    metaEl.textContent = parts.join(" · ");
  }
  grid.innerHTML = view.cards.map((card) => {
    const cardStateCls = card.pendingMajor ? "is-major" : (card.hasUpdate ? "is-update" : "");
    const localCls = card.localSynced ? "" : "is-pending";
    const linkBtn = card.url
      ? `<button class="subtle-action-button" type="button" data-open-url="${escapeHtml(card.url)}">查看</button>`
      : "";
    const ackBtn = card.canAck
      ? `<button class="primary-button compact-button" type="button" data-ack-update="${escapeHtml(card.target)}">标记已更新</button>`
      : "";
    const noteHtml = card.note
      ? `<div class="update-card-note">${escapeHtml(card.note)}</div>`
      : "";
    return `<article class="update-card ${cardStateCls}">
      <div class="update-card-top">
        <strong class="update-card-title">${escapeHtml(card.title)}</strong>
        <span class="update-badge ${escapeHtml(card.badgeClass)}">${escapeHtml(card.statusLabel)}</span>
      </div>
      <div class="update-version-grid">
        <div class="update-version-box">
          <span>线上最新</span>
          <strong>${escapeHtml(card.remoteDisplayVersion)}</strong>
        </div>
        <div class="update-version-box">
          <span>PC 本地</span>
          <strong class="${localCls}">${escapeHtml(card.localDisplayVersion)}</strong>
        </div>
      </div>
      ${noteHtml}
      <div class="update-card-footer">
        <span class="update-card-time">${card.checkedAt ? escapeHtml(formatCompactDateTime(card.checkedAt)) : "—"}</span>
        <div class="update-card-actions">
          ${linkBtn}
          ${ackBtn}
        </div>
      </div>
    </article>`;
  }).join("");
  renderUpdatesNavBadge();
}

async function loadUpdates(silent = true) {
  if (!hasDesktopApi() || updatesLoading) return;
  updatesLoading = true;
  try {
    const result = await callDesktop("get_updates");
    latestUpdatesSnapshot = result.data || null;
    renderUpdatesPage();
  } catch (error) {
    if (!silent) showToast(error.message, true);
  } finally {
    updatesLoading = false;
  }
}

async function checkUpdatesNow() {
  const button = document.getElementById("checkUpdatesButton");
  if (!hasDesktopApi() || updatesChecking) return;
  updatesChecking = true;
  if (button) button.disabled = true;
  try {
    const result = await callDesktop("check_updates");
    latestUpdatesSnapshot = result.data || null;
    renderUpdatesPage();
    showToast(result.message || "更新检查完成");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    updatesChecking = false;
    if (button) button.disabled = false;
  }
}

async function ackUpdateTarget(target, button = null) {
  if (!hasDesktopApi() || !target) return;
  if (button) button.disabled = true;
  try {
    const result = await callDesktop("ack_update", target);
    latestUpdatesSnapshot = result.data || null;
    renderUpdatesPage();
    showToast(result.message || "已标记为已更新");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

/* ===== Actions ===== */

async function runTask(taskName, force) {
  try {
    const result = await callDesktop("run_task", taskName, force);
    showToast(result.message || "操作已提交");
    logsCleared = false;
    setActiveLogTab("session", true);
    await loadLogs();
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

async function stopTask(taskName) {
  try {
    const result = await callDesktop("stop_task", taskName);
    showToast(result.message || "任务已暂停");
    logsCleared = false;
    await loadLogs();
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

async function runAllTasks() {
  batchRunActive = true;
  renderBatchButton();
  const tasks = (currentState?.tasks || []).filter((task) => task.enabled);
  if (!tasks.length) {
    batchRunActive = false;
    renderBatchButton();
    showToast("当前没有启用的任务");
    return;
  }
  try {
    clearTimeout(autosaveTimers.get("system"));
    await autosaveInFlight.get("system");
    if (settingsDirty) await saveSystemConfig();
    if (settingsDirty) {
      batchRunActive = false;
      renderBatchButton();
      return;
    }
    const postRun = readPostRunControls();
    const result = await callDesktop(
      "run_all_tasks",
      postRun.completion_action,
      postRun.stop_processes_after_completion,
      postRun.server_chan_enabled,
    );
    if (!result.accepted) {
      batchRunActive = false;
      renderBatchButton();
    } else {
      setActiveLogTab("session", true);
    }
    showToast(result.message || "批量任务已提交");
  } catch (error) {
    batchRunActive = false;
    renderBatchButton();
    showToast(error.message, true);
  }
  logsCleared = false;
  await loadLogs();
  await refreshStatus();
}

async function stopAllTasks() {
  batchRunActive = false;
  renderBatchButton();
  try {
    const result = await callDesktop("stop_all_tasks");
    showToast(result.message || "已停止全部运行中的任务");
    logsCleared = false;
    await loadLogs();
    await refreshStatus();
  } catch (error) {
    batchRunActive = true;
    renderBatchButton();
    showToast(error.message, true);
  }
}

async function stopTargetProcesses() {
  const button = document.getElementById("stopTargetProcessesButton");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const result = await callDesktop("stop_target_processes");
    batchRunActive = false;
    renderBatchButton();
    showToast(result.message || "目标进程停止完成", Boolean(result.remaining?.length));
    logsCleared = false;
    await loadLogs();
    await refreshStatus();
  } catch (error) {
    showToast(error.message, true);
    await refreshStatus();
  } finally {
    button.disabled = false;
  }
}

async function cancelPowerAction() {
  const button = document.getElementById("cancelPowerActionButton");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const result = await callDesktop("cancel_power_action");
    showToast(result.message || "已取消电源动作");
    logsCleared = false;
    await loadLogs();
    await refreshStatus();
  } catch (error) {
    showToast(error.message, true);
    await refreshStatus();
  } finally {
    button.disabled = false;
  }
}

async function pickPathForInput(targetId, mode) {
  const input = document.getElementById(targetId);
  if (!input) return;
  try {
    const fileTypes = mode === "file" ? ["可执行文件 (*.exe)", "全部文件 (*.*)"] : null;
    const result = await callDesktop("pick_path", mode, input.value.trim(), fileTypes);
    const chosen = result.data?.path || "";
    if (!chosen) return;
    input.value = chosen;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  } catch (error) {
    showToast(error.message, true);
  }
}

function clearLogs() {
  logsCleared = true;
  latestSessionLogLines = [];
  renderedLogsKey = "";
  renderActiveLogView();
}

async function openLogsFolder() {
  try {
    const result = await callDesktop("open_logs_folder");
    showToast(result.message || "日志文件夹已打开");
  } catch (error) { showToast(error.message, true); }
}

async function reloadConfig() {
  try {
    await callDesktop("reload_config");
    showToast("配置已重新加载");
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

async function toggleServerKeyVisibility() {
  const input = document.getElementById("systemSendKey");
  const button = document.getElementById("toggleServerKey");
  if (!input || !button) return;
  settingsDirty = true;
  if (input.type === "password") {
    if (input.dataset.masked === "true" || !input.value) {
      try {
        const key = (await callDesktop("get_server_chan_key")).data?.key || "";
        input.value = key;
        input.dataset.masked = "false";
        input.dataset.keyLoaded = "true";
      } catch (error) {
        showToast(error.message, true);
        return;
      }
    }
    input.type = "text";
    button.dataset.tooltip = "隐藏 Server 酱 Key";
    button.setAttribute("aria-label", "隐藏 Server 酱 Key");
    button.innerHTML = ICONS.eyeOff;
    return;
  }
  input.type = "password";
  button.dataset.tooltip = "显示 Server 酱 Key";
  button.setAttribute("aria-label", "显示 Server 酱 Key");
  button.innerHTML = ICONS.eye;
}

/* ===== Schedule & Dual Mode ===== */

function applyScheduleModeUI(mode) {
  const normalized = mode === "local" ? "local" : "nas";
  currentScheduleMode = normalized;
  document.querySelectorAll("#scheduleModeSegmented [data-schedule-mode]").forEach((button) => {
    const active = button.dataset.scheduleMode === normalized;
    button.classList.toggle("active", active);
    button.setAttribute("aria-checked", String(active));
  });
  const nasCard = document.getElementById("scheduleNasCard");
  const localSection = document.getElementById("scheduleLocalSection");
  if (nasCard) nasCard.classList.toggle("hidden", normalized !== "nas");
  if (localSection) localSection.classList.toggle("hidden", normalized !== "local");
  renderWolWakePreview();
  renderScheduleStartupWarning();
}

function renderWolWakePreview() {
  const preview = document.getElementById("wolWakePreview");
  if (!preview) return;
  const hubEnabled = Boolean(
    currentState?.hub?.enabled
    || scheduledTimesCache?.hub?.enabled
    || scheduledTimesCache?.wol_sync?.enabled,
  );
  const rawLead = document.getElementById("scheduleLeadMinutes")?.value;
  const lead = rawLead === "" || rawLead === undefined ? 0 : Number(rawLead);
  if ((currentScheduleMode !== "nas" && !hubEnabled) || !Number.isFinite(lead) || lead <= 0) {
    preview.hidden = true;
    preview.replaceChildren();
    return;
  }
  const times = [...document.querySelectorAll("#scheduleTimes input[type='time']")]
    .map((input) => input.value)
    .filter(Boolean);
  const pairs = times
    .map((time) => ({ trigger: time, wake: computeWolWakeTime(time, lead) }))
    .filter((item) => Boolean(item.wake));
  if (!pairs.length) {
    preview.hidden = true;
    preview.replaceChildren();
    return;
  }
  preview.hidden = false;
  preview.innerHTML = `<span>唤醒预览</span>${pairs.map((item) => `<span class="wol-wake-chip">${escapeHtml(item.trigger)} → ${escapeHtml(item.wake)}</span>`).join("")}`;
}

function addScheduleTimeRow(value = "08:00") {
  const row = document.createElement("div");
  row.className = "schedule-time-row";
  row.innerHTML = `<input type="time" value="${escapeHtml(value)}" aria-label="每日运行时间"><button class="schedule-time-remove" type="button" aria-label="删除时间">${ICONS.close}</button>`;
  row.querySelector("button").addEventListener("click", () => {
    row.remove();
    renderWolWakePreview();
    scheduleDirty = true;
    scheduleEditVersion += 1;
    queueAutosave("schedule", saveScheduleTimes, 0);
  });
  document.getElementById("scheduleTimes").append(row);
}

const overrideValueChoices = {
  "system.log_level": ["DEBUG", "INFO", "WARNING", "ERROR"],
  "system.task_execution_mode": ["parallel", "sequential"],
  "system.completion_action": ["none", "sleep", "hibernate", "shutdown"],
};

function findConfigOption(path) {
  return currentConfigOptions.find((option) => option.path === path);
}

function updateOverrideValueControl(row, option, value = option.value) {
  const slot = row.querySelector(".schedule-override-value");
  if (!slot) return;
  row.dataset.secretMasked = String(Boolean(option.sensitive && value === "********"));
  if (overrideValueChoices[option.path]) {
    const choices = overrideValueChoices[option.path];
    slot.innerHTML = `<select aria-label="参数" data-value-type="choice">${choices.map((choice) => `<option value="${escapeHtml(choice)}" ${choice === value ? "selected" : ""}>${escapeHtml(choice)}</option>`).join("")}</select>`;
    return;
  }
  if (option.type === "boolean") {
    slot.innerHTML = `<label class="schedule-override-boolean"><input type="checkbox" aria-label="参数" data-value-type="boolean" ${value ? "checked" : ""}><span></span></label>`;
    return;
  }
  const inputType = option.sensitive ? "password" : option.type === "number" ? "number" : "text";
  const shownValue = option.sensitive && value === "********" ? "" : value ?? "";
  const placeholder = option.sensitive && value === "********" ? "已配置" : "";
  slot.innerHTML = `<input type="${inputType}" aria-label="参数" data-value-type="${escapeHtml(option.type)}" value="${escapeHtml(shownValue)}" placeholder="${placeholder}" ${option.type === "number" ? 'step="any"' : ""}>`;
}

function refreshOverrideOptionAvailability() {
  const selectedPaths = [...document.querySelectorAll(".schedule-override-row select[data-role='config']")].map((select) => select.value).filter(Boolean);
  document.querySelectorAll(".schedule-override-row select[data-role='config']").forEach((select) => {
    const current = select.value;
    [...select.options].forEach((option) => {
      option.disabled = option.value !== current && selectedPaths.includes(option.value);
    });
  });
  document.getElementById("addScheduleOverride").disabled = currentConfigOptions.every((option) => selectedPaths.includes(option.path));
}

function addScheduleOverrideRow(item = {}) {
  const list = document.getElementById("scheduleOverrideList");
  const selectedPaths = new Set([...list.querySelectorAll("select[data-role='config']")].map((select) => select.value));
  let option = item.path ? findConfigOption(item.path) : null;
  if (item.path && !option) {
    const key = String(item.path).split(".").at(-1);
    const sensitive = ["password", "phone", "server_chan_key"].includes(key);
    const value = item.value;
    option = {
      path: item.path,
      label: "未知配置项",
      value,
      type: typeof value === "boolean" ? "boolean" : typeof value === "number" ? "number" : "string",
      sensitive,
    };
    currentConfigOptions.push(option);
  }
  option ||= currentConfigOptions.find((entry) => !selectedPaths.has(entry.path));
  if (!option || selectedPaths.has(option.path)) return null;

  const row = document.createElement("div");
  row.className = "schedule-override-row";
  row.innerHTML = `<select data-role="config" aria-label="配置项"></select><div class="schedule-override-value"></div><button class="schedule-override-remove" type="button" aria-label="移除配置项">${ICONS.close}</button>`;
  const select = row.querySelector("select[data-role='config']");
  select.innerHTML = `<option value="">配置项</option>${currentConfigOptions.map((entry) => `<option value="${escapeHtml(entry.path)}">${escapeHtml(entry.label)} · ${escapeHtml(entry.path)}</option>`).join("")}`;
  select.value = option.path;
  select.addEventListener("change", () => {
    const nextOption = findConfigOption(select.value);
    if (nextOption) updateOverrideValueControl(row, nextOption);
    refreshOverrideOptionAvailability();
  });
  row.querySelector("button").addEventListener("click", () => {
    row.remove();
    refreshOverrideOptionAvailability();
    scheduleDirty = true;
    scheduleEditVersion += 1;
    queueAutosave("schedule", saveScheduleTimes, 0);
  });
  updateOverrideValueControl(row, option, Object.hasOwn(item, "value") ? item.value : option.value);
  list.append(row);
  refreshOverrideOptionAvailability();
  return row;
}

function readScheduleOverrides() {
  return [...document.querySelectorAll(".schedule-override-row")].flatMap((row) => {
    const path = row.querySelector("select[data-role='config']")?.value;
    const option = findConfigOption(path);
    const input = row.querySelector(".schedule-override-value input, .schedule-override-value select");
    if (!option || !input) return [];
    let value;
    if (input.dataset.valueType === "boolean") value = input.checked;
    else if (input.dataset.valueType === "number") value = input.value === "" ? "" : Number(input.value);
    else value = input.value;
    if (option.sensitive && value === "" && row.dataset.secretMasked === "true") value = "********";
    return [{ path, value }];
  });
}

async function loadScheduleTimes() {
  if (scheduleDirty) return;
  const container = document.getElementById("scheduleTimes");
  if (!hasDesktopApi()) {
    container.replaceChildren();
    showToast("未连接到桌面服务，无法读取计划任务", true);
    return;
  }
  if (scheduledTimesCache) { renderScheduleConfig(scheduledTimesCache); return; }
  container.innerHTML = '<div class="schedule-loading"><span class="loading-spinner"></span></div>';
  try {
    scheduledTimesPromise ||= callDesktop("get_schedule_config").then((result) => (scheduledTimesCache = result.data || null));
    const config = await scheduledTimesPromise;
    if (!config) throw new Error("读取计划任务失败，请重新进入此页面");
    renderScheduleConfig(config);
    renderOverviewSummary();
  } catch (error) {
    container.replaceChildren();
    showToast(error.message, true);
  }
}

function renderScheduleConfig(config) {
  const container = document.getElementById("scheduleTimes");
  container.replaceChildren();
  (config.times?.length ? config.times : ["08:00"]).forEach(addScheduleTimeRow);
  document.getElementById("scheduleEnabled").checked = Boolean(config.enabled);
  document.getElementById("scheduleLeadMinutes").value = config.lead_minutes ?? config.hub?.lead_minutes ?? config.wol_sync?.lead_minutes ?? 0;
  document.getElementById("scheduleCompletionAction").value = config.scheduled_completion_action || config.hub?.scheduled_completion_action || "sleep";
  document.getElementById("scheduleProgram").value = config.program || "";
  document.getElementById("scheduleArguments").value = config.arguments || "";
  document.getElementById("scheduleWorkingDirectory").value = config.working_directory || "";
  document.getElementById("scheduleWakeToRun").checked = Boolean(config.wake_to_run);
  document.getElementById("scheduleRunOnBattery").checked = Boolean(config.run_on_battery);
  document.getElementById("scheduleLimitHours").value = config.execution_limit_hours || 2;
  document.getElementById("scheduleMultipleInstances").value = config.multiple_instances || "IgnoreNew";
  currentConfigOptions = config.current_config_options || [];
  document.getElementById("scheduleOverrideList").replaceChildren();
  (config.config_overrides || []).forEach(addScheduleOverrideRow);
  refreshOverrideOptionAvailability();
  applyScheduleModeUI(resolveScheduleMode(config));
  const hubUrl = config.hub?.url || config.wol_sync?.url || "";
  const hubEnabled = Boolean(config.hub?.enabled ?? config.wol_sync?.enabled);
  if (!hubUrl) {
    renderHubConnectivity({ status: "unconfigured" });
  } else if (!hubEnabled) {
    renderHubConnectivity({ status: "disabled", url: hubUrl });
  } else {
    void testHubConnectivity(true);
  }
}

function collectSchedulePayload() {
  const rawLead = document.getElementById("scheduleLeadMinutes").value;
  const leadMinutes = rawLead === "" ? 0 : Number(rawLead);
  return {
    schedule_mode: currentScheduleMode,
    times: [...document.querySelectorAll("#scheduleTimes input[type='time']")].map((input) => input.value),
    enabled: document.getElementById("scheduleEnabled").checked,
    lead_minutes: leadMinutes,
    scheduled_completion_action: document.getElementById("scheduleCompletionAction").value,
    program: document.getElementById("scheduleProgram").value.trim(),
    arguments: document.getElementById("scheduleArguments").value,
    working_directory: document.getElementById("scheduleWorkingDirectory").value.trim(),
    wake_to_run: document.getElementById("scheduleWakeToRun").checked,
    run_on_battery: document.getElementById("scheduleRunOnBattery").checked,
    execution_limit_hours: Number(document.getElementById("scheduleLimitHours").value),
    multiple_instances: document.getElementById("scheduleMultipleInstances").value,
    config_overrides: readScheduleOverrides(),
  };
}

async function saveScheduleTimes() {
  const editVersion = scheduleEditVersion;
  if (!hasDesktopApi()) return;
  const config = collectSchedulePayload();
  try {
    const result = await callDesktop("update_schedule_config", config);
    scheduledTimesCache = result.data || config;
    scheduledTimesPromise = Promise.resolve(scheduledTimesCache);
    if (editVersion === scheduleEditVersion) scheduleDirty = false;
    renderOverviewSummary();
    await refreshStatus();
    const hubUrl = scheduledTimesCache?.hub?.url || currentState?.hub?.url || "";
    const hubEnabled = Boolean(scheduledTimesCache?.hub?.enabled ?? currentState?.hub?.enabled);
    if (!hubUrl) {
      renderHubConnectivity({ status: "unconfigured" });
    } else if (!hubEnabled) {
      renderHubConnectivity({ status: "disabled", url: hubUrl });
    } else {
      void testHubConnectivity(true);
    }
    const wolResult = result.data?.wol_sync_result;
    if (wolResult?.error) {
      showToast(result.message || `计划已保存，但同步至 NAS 失败：${wolResult.error}`, true);
    } else if (wolResult?.synced) {
      showToast(result.message || "计划已保存并同步至 NAS 中枢");
    } else {
      showToast(result.message || "计划安排已保存");
    }
  } catch (error) { showToast(error.message, true); }
}

async function syncWolNow() {
  const button = document.getElementById("syncWolButton");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const payload = collectSchedulePayload();
    const result = await callDesktop("sync_wol_schedule", payload);
    showToast(result.message || "已同步到 NAS 中枢服务");
    void testHubConnectivity(true);
  } catch (error) {
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

/* ===== Frameless Window Controls & Resize ===== */

async function runWindowAction(method) {
  try { return await callDesktop(method); }
  catch (error) { showToast(error.message, true); return null; }
}

let resizeState = null;

function resizeDimensions(state, event) {
  const deltaX = event.screenX - state.startX;
  const deltaY = event.screenY - state.startY;
  let width = state.startWidth;
  let height = state.startHeight;
  if (state.edge.includes("e")) width += deltaX;
  if (state.edge.includes("w")) width -= deltaX;
  if (state.edge.includes("s")) height += deltaY;
  if (state.edge.includes("n")) height -= deltaY;
  return { width: Math.round(width), height: Math.round(height), edge: state.edge };
}

async function flushWindowResize() {
  const state = resizeState;
  if (!state) return;
  if (state.inFlight) { await state.inFlight; return; }
  state.inFlight = (async () => {
    try {
      while (resizeState === state && state.pending) {
        const dimensions = state.pending;
        state.pending = null;
        await callDesktop("resize_window", dimensions.width, dimensions.height, dimensions.edge);
      }
    } catch (error) { showToast(error.message, true); }
  })();
  await state.inFlight;
  state.inFlight = null;
}

async function beginWindowResize(event) {
  if (event.button !== 0 || !hasDesktopApi()) return;
  event.preventDefault();
  event.stopPropagation();
  const edge = event.currentTarget.dataset.resizeEdge;
  try {
    const result = await callDesktop("get_window_size");
    resizeState = {
      edge,
      startX: event.screenX,
      startY: event.screenY,
      startWidth: result.width,
      startHeight: result.height,
      pending: null,
      inFlight: null,
    };
    document.body.classList.add("is-resizing");
    window.addEventListener("pointermove", updateWindowResize);
    window.addEventListener("pointerup", endWindowResize, { once: true });
    window.addEventListener("pointercancel", endWindowResize, { once: true });
    event.currentTarget.setPointerCapture?.(event.pointerId);
  } catch (error) { showToast(error.message, true); }
}

function updateWindowResize(event) {
  if (!resizeState) return;
  event.preventDefault();
  resizeState.pending = resizeDimensions(resizeState, event);
  void flushWindowResize();
}

async function endWindowResize(event) {
  const state = resizeState;
  if (!state) return;
  event.preventDefault();
  state.pending = resizeDimensions(state, event);
  window.removeEventListener("pointermove", updateWindowResize);
  await flushWindowResize();
  if (resizeState === state) resizeState = null;
  document.body.classList.remove("is-resizing");
}

/* ===== Task Card Drag-to-Reorder ===== */

const taskSwitchListEl = document.getElementById("taskSwitchList");

taskSwitchListEl.addEventListener("pointerdown", (event) => {
  const handle = event.target.closest(".task-drag-handle");
  const card = handle?.closest(".task-switch-card");
  if (!card || event.button !== 0) return;
  event.preventDefault();
  draggedTaskName = card.dataset.task;
  taskDragPointerId = event.pointerId;
  taskDragOriginY = event.clientY;
  taskDragActive = false;
  try { handle.setPointerCapture(event.pointerId); } catch {}
});

function resetTaskDrag() {
  draggedTaskName = null;
  taskDragPointerId = null;
  taskDragActive = false;
  taskSwitchListEl.querySelectorAll(".task-switch-card").forEach((card) => card.classList.remove("dragging", "drop-target"));
}

document.addEventListener("pointermove", (event) => {
  if (taskDragPointerId !== event.pointerId || !draggedTaskName) return;
  if (!taskDragActive && Math.abs(event.clientY - taskDragOriginY) < 4) return;
  event.preventDefault();
  taskDragActive = true;
  [...taskSwitchListEl.querySelectorAll(".task-switch-card")]
    .find((card) => card.dataset.task === draggedTaskName)
    ?.classList.add("dragging");
  const target = document.elementFromPoint(event.clientX, event.clientY)?.closest(".task-switch-card");
  taskSwitchListEl.querySelectorAll(".task-switch-card.drop-target").forEach((card) => card.classList.remove("drop-target"));
  if (target && target.dataset.task !== draggedTaskName) target.classList.add("drop-target");
});

document.addEventListener("pointerup", async (event) => {
  if (taskDragPointerId !== event.pointerId || !draggedTaskName) return;
  const wasDragging = taskDragActive;
  const sourceName = draggedTaskName;
  const pointedCard = document.elementFromPoint(event.clientX, event.clientY)?.closest(".task-switch-card");
  const targetName = pointedCard?.dataset.task || null;
  const order = (currentState?.tasks || []).map((task) => task.name);
  const from = order.indexOf(sourceName);
  const to = order.indexOf(targetName);
  if (wasDragging && from >= 0 && to >= 0 && from !== to) {
    const [moved] = order.splice(from, 1);
    const target = [...taskSwitchListEl.querySelectorAll(".task-switch-card")]
      .find((card) => card.dataset.task === targetName);
    const rect = target?.getBoundingClientRect();
    let insertAt = rect
      ? to + (event.clientY > rect.top + rect.height / 2 ? 1 : 0)
      : to;
    if (from < insertAt) insertAt -= 1;
    order.splice(insertAt, 0, moved);
  }
  resetTaskDrag();
  if (wasDragging && order.some((name, index) => name !== currentState?.tasks?.[index]?.name)) {
    await persistTaskOrder(order);
  } else {
    renderTaskSwitchList();
  }
});

document.addEventListener("pointercancel", (event) => {
  if (taskDragPointerId !== event.pointerId) return;
  resetTaskDrag();
  renderTaskSwitchList();
});

/* ===== Global Event Bindings ===== */

document.querySelectorAll(".resize-handle").forEach((handle) => {
  handle.addEventListener("pointerdown", beginWindowResize);
});

document.querySelectorAll(".nav-item").forEach((button) => {
  button.addEventListener("click", () => setActivePage(button.dataset.page));
});

document.addEventListener("click", (event) => {
  const picker = event.target.closest("[data-pick-target]");
  if (picker) {
    event.stopPropagation();
    void pickPathForInput(picker.dataset.pickTarget, picker.dataset.pickMode || "file");
    return;
  }

  const openUrlBtn = event.target.closest("[data-open-url]");
  if (openUrlBtn) {
    event.stopPropagation();
    void callDesktop("open_external_url", openUrlBtn.dataset.openUrl).catch((error) => showToast(error.message, true));
    return;
  }

  const ackUpdateBtn = event.target.closest("[data-ack-update]");
  if (ackUpdateBtn) {
    event.stopPropagation();
    void ackUpdateTarget(ackUpdateBtn.dataset.ackUpdate, ackUpdateBtn);
    return;
  }

  const runButton = event.target.closest("[data-run-task]");
  if (runButton) {
    event.stopPropagation();
    const name = runButton.dataset.runTask;
    const isRunning = runButton.dataset.running === "true";
    void (isRunning ? stopTask(name) : runTask(name, true));
    return;
  }

  const logTabButton = event.target.closest("[data-log-tab]");
  if (logTabButton) {
    setActiveLogTab(logTabButton.dataset.logTab, true);
    return;
  }

  const overviewCard = event.target.closest("[data-select-log]");
  if (overviewCard && !event.target.closest("button, .field-help")) {
    setActiveLogTab(overviewCard.dataset.selectLog, true);
    return;
  }

  const expandHeader = event.target.closest("[data-toggle-expand]");
  if (expandHeader && !event.target.closest("button, label, input, .task-drag-handle")) {
    const name = expandHeader.dataset.toggleExpand;
    const card = expandHeader.closest(".task-switch-card");
    if (expandedTaskNames.has(name)) {
      expandedTaskNames.delete(name);
      card?.classList.remove("is-expanded");
    } else {
      expandedTaskNames.add(name);
      card?.classList.add("is-expanded");
    }
  }
});

taskSwitchListEl.addEventListener("change", (event) => {
  const toggle = event.target.closest("[data-toggle-task]");
  if (toggle) {
    void saveTaskEnabledToggle(toggle.dataset.toggleTask, toggle.checked);
    return;
  }
  const card = event.target.closest(".task-switch-card");
  if (card && event.target.matches("[data-field]")) {
    const name = card.dataset.task;
    dirtyTasks.add(name);
    taskEditVersions.set(name, (taskEditVersions.get(name) || 0) + 1);
    queueAutosave(`task:${name}`, () => saveTaskCard(name), 0);
  }
});

taskSwitchListEl.addEventListener("input", (event) => {
  const card = event.target.closest(".task-switch-card");
  if (card && event.target.matches("[data-field]")) {
    const name = card.dataset.task;
    dirtyTasks.add(name);
    taskEditVersions.set(name, (taskEditVersions.get(name) || 0) + 1);
    queueAutosave(`task:${name}`, () => saveTaskCard(name), 500);
  }
});

document.querySelectorAll("[data-theme-option]").forEach((button) => {
  button.addEventListener("click", () => applyTheme(button.dataset.themeOption, true));
});
document.getElementById("reloadButton").onclick = reloadConfig;
document.getElementById("checkUpdatesButton").onclick = () => void checkUpdatesNow();
document.getElementById("clearLogsButton").onclick = clearLogs;
document.getElementById("openLogsFolderButton").onclick = openLogsFolder;
document.getElementById("logLevelFilter").addEventListener("change", (event) => {
  logLevelFilter = event.target.value || "ALL";
  renderedLogsKey = "";
  renderActiveLogView();
});
document.getElementById("pinLogsButton").addEventListener("click", () => {
  logsAutoScroll = !logsAutoScroll;
  updatePinLogsButton();
  if (logsAutoScroll) {
    const content = document.getElementById("logsContent");
    if (content) content.scrollTop = content.scrollHeight;
  }
});
document.getElementById("logsContent").addEventListener("scroll", (event) => {
  const el = event.currentTarget;
  const nearBottom = el.scrollHeight - el.clientHeight - el.scrollTop <= 16;
  if (logsAutoScroll !== nearBottom) {
    logsAutoScroll = nearBottom;
    updatePinLogsButton();
  }
}, { passive: true });

document.getElementById("topRunButton").onclick = () => (batchRunActive ? stopAllTasks() : runAllTasks());
document.getElementById("stopTargetProcessesButton").onclick = stopTargetProcesses;
document.getElementById("cancelPowerActionButton").onclick = cancelPowerAction;
document.getElementById("completionActionOnce").addEventListener("change", (event) => {
  if (event.target.checked) {
    completionSettingsBeforeOnce = readPostRunControls();
  } else if (completionSettingsBeforeOnce !== null) {
    applyPostRunControls(completionSettingsBeforeOnce);
    completionSettingsBeforeOnce = null;
  } else {
    renderSystemConfig();
  }
});

document.querySelector(".task-global-config").addEventListener("input", (event) => {
  if (event.target.id === "completionActionOnce") return;
  if (document.getElementById("completionActionOnce").checked) return;
  settingsDirty = true;
  systemEditVersion += 1;
  if (event.target.matches("input, select")) queueAutosave("system", saveSystemConfig);
});
document.querySelector(".task-global-config").addEventListener("change", (event) => {
  if (event.target.id === "completionActionOnce") return;
  if (document.getElementById("completionActionOnce").checked) return;
  settingsDirty = true;
  systemEditVersion += 1;
  if (event.target.matches("input, select")) queueAutosave("system", saveSystemConfig, 0);
});

document.getElementById("toggleServerKey").onclick = toggleServerKeyVisibility;
document.getElementById("systemSendKey").addEventListener("focus", (event) => {
  const input = event.currentTarget;
  if (input.dataset.masked === "true") {
    input.value = "";
    input.dataset.masked = "false";
  }
});
document.getElementById("toggleHubToken").onclick = toggleHubTokenVisibility;
document.getElementById("testHubButton").onclick = () => void testHubConnectivity(false);
document.getElementById("hubToken").addEventListener("focus", (event) => {
  const input = event.currentTarget;
  if (input.dataset.masked === "true") {
    input.value = "";
    input.dataset.masked = "false";
  }
});
document.getElementById("hubToken").addEventListener("blur", (event) => {
  const input = event.currentTarget;
  if (input.dataset.edited !== "true" && currentState?.hub?.token_configured && !input.value) {
    resetHubTokenField(true);
  }
});
document.getElementById("agentStartupEnabled").addEventListener("change", (event) => {
  void toggleAgentStartup(event.currentTarget.checked);
});
document.getElementById("restartAgentButton").addEventListener("click", () => {
  void restartAgentFromUI();
});
document.getElementById("toggleAgentRunButton").addEventListener("click", () => {
  void toggleAgentRunFromUI();
});
document.getElementById("enableAgentStartupInlineBtn").addEventListener("click", () => {
  void toggleAgentStartup(true);
});
document.querySelectorAll("#closeWindowActionSegmented [data-close-window-action]").forEach((button) => {
  button.addEventListener("click", async () => {
    const nextAction = button.dataset.closeWindowAction === "exit" ? "exit" : "tray";
    renderCloseWindowAction(nextAction);
    if (!hasDesktopApi()) return;
    try {
      await callDesktop("update_system_config", {
        close_window_action: nextAction,
        config_revision: currentState?.config_revision,
      });
      showToast(nextAction === "exit" ? "关闭窗口时将退出后台 Agent" : "关闭窗口时将保留后台常驻托盘");
      await refreshStatus();
    } catch (error) {
      showToast(error.message, true);
      await refreshStatus();
    }
  });
});
document.getElementById("configPage").addEventListener("input", (event) => {
  if (!event.target.matches("input, select")) return;
  if (event.target.closest('[data-settings-scope="agent"]')) return;
  if (event.target.closest('[data-settings-scope="hub"]')) {
    if (event.target.id === "hubToken") event.target.dataset.edited = "true";
    if (event.target.id === "hubUrl" && !event.target.value.trim()) {
      renderHubConnectivity({ status: "unconfigured" });
    }
    hubEditVersion += 1;
    hubDirty = true;
    queueAutosave("hub", saveHubConfig);
    return;
  }
  systemEditVersion += 1;
  settingsDirty = true;
  queueAutosave("system", saveSystemConfig);
});
document.getElementById("configPage").addEventListener("change", (event) => {
  if (!event.target.matches("input, select")) return;
  if (event.target.closest('[data-settings-scope="agent"]')) return;
  if (event.target.closest('[data-settings-scope="hub"]')) {
    if (event.target.id === "hubToken") event.target.dataset.edited = "true";
    if (event.target.id === "hubUrl" && !event.target.value.trim()) {
      renderHubConnectivity({ status: "unconfigured" });
    }
    hubEditVersion += 1;
    hubDirty = true;
    queueAutosave("hub", saveHubConfig, 0);
    return;
  }
  systemEditVersion += 1;
  settingsDirty = true;
  queueAutosave("system", saveSystemConfig, 0);
});

document.querySelectorAll("#scheduleModeSegmented [data-schedule-mode]").forEach((button) => {
  button.addEventListener("click", () => {
    const nextMode = button.dataset.scheduleMode;
    if (nextMode === currentScheduleMode) return;
    applyScheduleModeUI(nextMode);
    scheduleEditVersion += 1;
    scheduleDirty = true;
    queueAutosave("schedule", saveScheduleTimes, 0);
  });
});
document.getElementById("openHubSettingsButton").onclick = () => {
  setActivePage("config");
  document.getElementById("hubUrl")?.focus();
};
document.getElementById("addScheduleTime").onclick = () => {
  addScheduleTimeRow();
  renderWolWakePreview();
  scheduleEditVersion += 1;
  scheduleDirty = true;
  queueAutosave("schedule", saveScheduleTimes, 0);
};
document.getElementById("addScheduleOverride").onclick = () => {
  if (!addScheduleOverrideRow()) return;
  scheduleDirty = true;
  scheduleEditVersion += 1;
  queueAutosave("schedule", saveScheduleTimes, 0);
};
document.getElementById("syncWolButton").onclick = syncWolNow;
document.getElementById("schedulePage").addEventListener("input", (event) => {
  const overrideRow = event.target.closest(".schedule-override-row");
  if (overrideRow && event.target.type === "password") overrideRow.dataset.secretMasked = "false";
  if (event.target.matches("#scheduleTimes input, #scheduleLeadMinutes")) {
    renderWolWakePreview();
  }
  if (event.target.matches("input, select, textarea")) {
    scheduleDirty = true;
    scheduleEditVersion += 1;
    queueAutosave("schedule", saveScheduleTimes, 700);
  }
});
document.getElementById("schedulePage").addEventListener("change", (event) => {
  if (event.target.matches("#scheduleTimes input, #scheduleLeadMinutes")) {
    renderWolWakePreview();
  }
  if (event.target.id === "scheduleEnabled") {
    renderScheduleStartupWarning();
  }
  if (event.target.matches("input, select, textarea")) {
    scheduleDirty = true;
    scheduleEditVersion += 1;
    queueAutosave("schedule", saveScheduleTimes, 0);
  }
});

async function toggleMaximizeWindow() {
  const result = await runWindowAction("toggle_maximize_window");
  if (result) {
    const button = document.getElementById("maximizeButton");
    const label = result.maximized ? "还原" : "最大化";
    button.innerHTML = result.maximized ? ICONS.restore : ICONS.maximize;
    button.setAttribute("aria-label", label);
  }
}

document.getElementById("minimizeButton").onclick = () => runWindowAction("minimize_window");
document.getElementById("closeButton").onclick = () => runWindowAction("close_window");
document.getElementById("maximizeButton").onclick = toggleMaximizeWindow;
document.querySelectorAll(".window-drag-space").forEach((el) => {
  el.addEventListener("dblclick", toggleMaximizeWindow);
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    hideFloatingTooltip();
    setActivePage("overview");
  }
});

applyTheme(readStorage(STORAGE_THEME_KEY) || "system", false);
updatePinLogsButton();

let desktopSyncStarted = false;
let connectFallbackTimer = null;

function scheduleNextRefresh() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(async () => {
    await refreshStatus();
    scheduleNextRefresh();
  }, 2500);
}

async function initializeDesktopSync() {
  if (desktopSyncStarted || !hasDesktopApi()) return;
  desktopSyncStarted = true;
  if (connectFallbackTimer) clearTimeout(connectFallbackTimer);
  scheduledTimesPromise ||= callDesktop("get_schedule_config")
    .then((result) => {
      scheduledTimesCache = result.data || null;
      renderOverviewSummary();
      return scheduledTimesCache;
    })
    .catch(() => { scheduledTimesPromise = null; });
  await refreshStatus();
  void loadUpdates(true);
  scheduleNextRefresh();
}

document.addEventListener("pywebviewready", initializeDesktopSync);

const desktopReadyPoll = setInterval(() => {
  if (hasDesktopApi()) {
    clearInterval(desktopReadyPoll);
    initializeDesktopSync();
  }
}, 100);

connectFallbackTimer = setTimeout(() => {
  if (!desktopSyncStarted && !hasDesktopApi()) renderDisconnectedState();
}, 1000);
