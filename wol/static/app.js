"use strict";

(function initYouBanHubApp() {
  const U = window.HubUtils;
  const TOKEN_STORAGE_KEY = "autogame_wol_token";

  const state = {
    activeTab: "tabControl",
    activeLogsView: "tasks",
    activeConfigView: "autogame",
    selectedPowerAction: "sleep",
    selectedStopProcesses: true,
    selectedServerChanEnabled: true,
    postRunUserTouched: false,
    logSource: "all",
    logLevel: "ALL",
    pinLogsToBottom: true,
    dashboard: null,
    config: null,
    logs: null,
    shadow: U.normalizeShadowResponse({}),
    updates: U.normalizeUpdatesResponse({}),
    autogameDraft: null,
    autogameDirty: false,
    expandedAgTasks: new Set(),
    scheduleTimesDraft: [],
    schedulePlanDirty: false,
    networkProbeDirty: false,
    radarDirty: false,
    scriptEditors: {
      maa: { selectedTaskId: null, draft: null, dirty: false, controlExpanded: false },
      maaend: { selectedTaskId: null, draft: null, dirty: false, controlExpanded: false },
    },
    screenshot: { open: false, token: 0 },
  };

  let toastTimer = null;
  let poller = null;
  let lastFocusRefreshMs = 0;
  let activeTipBtn = null;
  let killConfirmArmed = false;
  let killConfirmTimer = null;

  function escAttr(value) {
    const str = String(value ?? "");
    if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
      return CSS.escape(str);
    }
    return str.replace(/["\\]/g, "\\$&");
  }

  function $(id) {
    return document.getElementById(id);
  }

  function getStoredToken() {
    try {
      return localStorage.getItem(TOKEN_STORAGE_KEY) || "";
    } catch {
      return "";
    }
  }

  function setStoredToken(token) {
    try {
      if (token) localStorage.setItem(TOKEN_STORAGE_KEY, token);
      else localStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {}
  }

  function showToast(message, isError = false) {
    const el = $("toast");
    if (!el) return;
    el.textContent = String(message || "");
    el.classList.toggle("error", Boolean(isError));
    el.classList.add("visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("visible"), 3000);
  }

  async function apiRequest(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    const token = getStoredToken();
    if (token) headers["X-WOL-Token"] = token;
    if (options.body !== undefined) headers["Content-Type"] = "application/json";

    const response = await fetch(path, { ...options, headers });
    const data = await response.json().catch(() => ({ ok: false, error: `HTTP ${response.status}` }));

    if (response.status === 401) {
      $("authCard").classList.remove("hidden");
      if (poller) poller.stop();
      const err = new Error(data.error || "请输入有效的访问密钥");
      err.status = 401;
      throw err;
    }

    if (!response.ok || data.ok === false) {
      const err = new Error(data.error || `请求失败（${response.status}）`);
      err.status = response.status;
      err.payload = data;
      throw err;
    }

    return data;
  }

  function getCurrentDeviceInfo() {
    const dash = state.dashboard || {};
    return U.getDevicePresentation(dash.device, dash.batch, dash.wol || state.config);
  }

  function getPollIntervalMs() {
    const info = getCurrentDeviceInfo();
    const dash = state.dashboard || {};
    const pendingSyncCount = Number(dash.shadow_status?.total_pending ?? 0);
    const pendingCmdCount = Array.isArray(dash.pending_commands) ? dash.pending_commands.length : 0;

    if (info.agentOnline && (pendingSyncCount > 0 || pendingCmdCount > 0)) {
      return 1500;
    }
    if (info.state === "waking" || info.state === "running" || info.state === "shutting_down" || info.hasCountdown) {
      return 2500;
    }
    if (state.activeTab === "tabLogs" && state.activeLogsView === "tasks") {
      return info.agentOnline ? 3000 : 8000;
    }
    if (state.activeTab === "tabControl" && info.agentOnline) {
      return 5000;
    }
    return 12000;
  }

  /* ==================== Tab & Navigation ==================== */

  function switchTab(tabId) {
    closeTipPopover();
    disarmKillConfirm();
    state.activeTab = tabId;
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === tabId);
    });
    document.querySelectorAll(".nav-item").forEach((btn) => {
      const active = btn.dataset.tab === tabId;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    window.scrollTo({ top: 0, behavior: "instant" });
    void refreshCurrentTab(true);
  }

  function switchLogsView(viewKey) {
    state.activeLogsView = viewKey;
    document.querySelectorAll("#logsSegment .seg-btn").forEach((btn) => {
      const active = btn.dataset.logsView === viewKey;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("logsViewTasks").classList.toggle("active", viewKey === "tasks");
    $("logsViewDevice").classList.toggle("active", viewKey === "device");
    if (viewKey === "device") {
      renderHistory(state.dashboard?.wol?.history || state.config?.history);
    } else {
      void fetchLogs();
    }
  }

  function switchConfigView(viewKey) {
    closeTipPopover();
    state.activeConfigView = viewKey;
    document.querySelectorAll("#configSegment .seg-btn").forEach((btn) => {
      const active = btn.dataset.cfgView === viewKey;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("cfgViewAutogame").classList.toggle("active", viewKey === "autogame");
    $("cfgViewMaa").classList.toggle("active", viewKey === "maa");
    $("cfgViewMaaend").classList.toggle("active", viewKey === "maaend");

    if (viewKey === "maa" || viewKey === "maaend") {
      renderScriptEditor(viewKey);
    }
  }

  /* ==================== Data Fetching ==================== */

  async function fetchDashboard() {
    const result = await apiRequest("/api/dashboard");
    const data = result.data || {};
    state.dashboard = data;
    if (data.wol) {
      state.config = { ...(state.config || {}), ...data.wol };
    }
    if (!state.postRunUserTouched) {
      const defaults = data.autogame_defaults || {};
      if (defaults.completion_action) {
        state.selectedPowerAction = defaults.completion_action;
      } else if (data.wol?.scheduled_completion_action) {
        state.selectedPowerAction = data.wol.scheduled_completion_action;
      }
      if (typeof defaults.stop_processes_after_completion === "boolean") {
        state.selectedStopProcesses = defaults.stop_processes_after_completion;
      }
      if (typeof defaults.server_chan_enabled === "boolean") {
        state.selectedServerChanEnabled = defaults.server_chan_enabled;
      }
    }
    if (data.update_radar) {
      state.updates = U.normalizeUpdatesResponse({
        ...data.update_radar,
        notify_log_tail: data.update_radar.notify_log_tail ?? state.updates.notifyLogTail,
      });
    }
    renderTopbar();
    renderControlTab();
    renderSyncBar();
    renderNavBadges();
    if (state.activeTab === "tabLogs" && state.activeLogsView === "device") {
      renderHistory(data.wol?.history || state.config?.history);
    }
  }

  async function fetchLogs() {
    const params = new URLSearchParams({
      task: state.logSource,
      level: state.logLevel,
      limit: "200",
    });
    const result = await apiRequest(`/api/logs?${params.toString()}`);
    state.logs = result.data || { session_logs: [], task_logs: {}, last_report: null };
    renderLogsTab();
  }

  async function fetchShadowAndConfig({ forceForms = false } = {}) {
    const [shadowRes, configRes] = await Promise.all([
      apiRequest("/api/shadow"),
      apiRequest("/api/config"),
    ]);
    state.shadow = U.normalizeShadowResponse(shadowRes.data || {});
    state.config = configRes.data || state.config || {};
    renderSyncBar();
    renderNavBadges();
    renderAutogameConfigForm(forceForms);
    renderSchedulePlanForm(forceForms);
    renderNetworkProbeForm(forceForms);
    renderRadarConfigForm(forceForms);
    renderScriptEditor("maa", { preserveDetailDom: !forceForms });
    renderScriptEditor("maaend", { preserveDetailDom: !forceForms });
    renderHistory(state.config.history || state.dashboard?.wol?.history);
  }

  function closeTipPopover() {
    const pop = $("tipPopover");
    if (pop) pop.classList.add("hidden");
    if (activeTipBtn) {
      activeTipBtn.classList.remove("active");
      activeTipBtn.setAttribute("aria-expanded", "false");
      activeTipBtn = null;
    }
  }

  function positionTipPopover(btn) {
    const pop = $("tipPopover");
    if (!pop || !btn) return;
    const rect = btn.getBoundingClientRect();
    const margin = 12;
    const gap = 8;
    const popRect = pop.getBoundingClientRect();
    let top = rect.bottom + gap;
    if (top + popRect.height > window.innerHeight - margin && rect.top - popRect.height - gap >= margin) {
      top = rect.top - popRect.height - gap;
    }
    let left = rect.left + rect.width / 2 - popRect.width / 2;
    left = Math.max(margin, Math.min(left, window.innerWidth - popRect.width - margin));
    pop.style.top = `${Math.round(top)}px`;
    pop.style.left = `${Math.round(left)}px`;
  }

  function toggleTipPopover(btn) {
    const tipText = String(btn?.dataset?.tip || "").trim();
    if (!tipText) return;
    if (activeTipBtn === btn) {
      closeTipPopover();
      return;
    }
    closeTipPopover();
    const pop = $("tipPopover");
    if (!pop) return;
    pop.textContent = tipText;
    pop.classList.remove("hidden");
    activeTipBtn = btn;
    btn.classList.add("active");
    btn.setAttribute("aria-expanded", "true");
    positionTipPopover(btn);
  }

  function disarmKillConfirm() {
    clearTimeout(killConfirmTimer);
    killConfirmTimer = null;
    killConfirmArmed = false;
    const btn = $("killProcessesBtn");
    if (btn && !btn.disabled) {
      btn.classList.remove("is-confirming");
      const labelEl = btn.querySelector(".btn-label") || btn;
      labelEl.textContent = "立即关进程";
    }
  }

  function syncPinLogsButton() {
    const btn = $("pinLogsBtn");
    if (!btn) return;
    btn.classList.toggle("active", state.pinLogsToBottom);
    btn.setAttribute("aria-pressed", state.pinLogsToBottom ? "true" : "false");
  }

  async function fetchUpdates() {
    const updatesRes = await apiRequest("/api/updates");
    state.updates = U.normalizeUpdatesResponse(updatesRes.data || {});
    renderUpdatesTab();
    renderControlMajorBanner();
    renderNavBadges();
  }

  async function refreshCurrentTab(silent = false) {
    const refreshBtn = $("refreshBtn");
    if (!silent && refreshBtn) refreshBtn.classList.add("spinning");
    try {
      await fetchDashboard();
      $("authCard").classList.add("hidden");
      if (state.activeTab === "tabLogs") {
        if (state.activeLogsView === "device") {
          renderHistory(state.dashboard?.wol?.history || state.config?.history);
        } else {
          await fetchLogs();
        }
      } else if (state.activeTab === "tabConfig") {
        await fetchShadowAndConfig({ forceForms: !silent });
      } else if (state.activeTab === "tabUpdates") {
        await fetchUpdates();
      }
    } catch (error) {
      if (!silent) showToast(error.message, true);
    } finally {
      if (!silent && refreshBtn) refreshBtn.classList.remove("spinning");
    }
  }

  /* ==================== Topbar & Nav Badges ==================== */

  function renderTopbar() {
    const dash = state.dashboard || {};
    const wol = dash.wol || state.config || {};
    const info = getCurrentDeviceInfo();
    $("serverTime").textContent = U.formatTimeOnly(dash.server_now || wol.server_time);
    const badge = $("statusBadge");
    badge.className = `status-badge ${info.badgeClass}`;
    badge.textContent = info.title;
  }

  function renderNavBadges() {
    const dash = state.dashboard || {};
    const pendingSync = U.getPendingSyncSummary(dash.shadow_status, state.shadow);
    $("navConfigBadge").classList.toggle("hidden", !(pendingSync.hasPending || pendingSync.hasError));
    const hasMajor = (state.updates?.pendingMajorUpdates || []).length > 0;
    $("navUpdatesBadge").classList.toggle("hidden", !hasMajor);
  }

  /* ==================== Tab 1: Control ==================== */

  function renderControlMajorBanner() {
    const banner = $("majorUpdateBanner");
    const pending = state.updates?.pendingMajorUpdates || [];
    if (!pending.length) {
      banner.classList.add("hidden");
      return;
    }
    const titles = pending.map((item) => item.title).join("、");
    const desc = pending.map((item) => item.message).join("；");
    $("majorUpdateTitle").textContent = `${titles} 大版本更新提醒`;
    $("majorUpdateDesc").textContent = desc;
    banner.classList.remove("hidden");
  }

  function renderPostRunControls() {
    document.querySelectorAll("#powerActionGroup .pill-btn").forEach((btn) => {
      const active = btn.dataset.powerAction === state.selectedPowerAction;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });
    const stopBtn = $("toggleStopProcessesBtn");
    stopBtn.classList.toggle("active", state.selectedStopProcesses);
    stopBtn.setAttribute("aria-pressed", state.selectedStopProcesses ? "true" : "false");
    const scBtn = $("toggleServerChanBtn");
    scBtn.classList.toggle("active", state.selectedServerChanEnabled);
    scBtn.setAttribute("aria-pressed", state.selectedServerChanEnabled ? "true" : "false");
  }

  function renderControlTab() {
    const dash = state.dashboard || {};
    const wol = dash.wol || state.config || {};
    const info = getCurrentDeviceInfo();

    renderControlMajorBanner();

    const banner = $("deviceBanner");
    banner.className = `device-banner ${info.cssClass}`;
    $("deviceStateLabel").textContent = info.title;
    $("deviceStateDetail").textContent = info.detail;

    const nextTarget = wol.next_schedule_at || wol.next_wake_at;
    $("statNextWake").textContent = wol.enabled
      ? (nextTarget ? U.formatShortDateTime(nextTarget) : "未设置")
      : "未启用";

    const hostBtn = $("heroNetHint");
    if (!wol.mac) {
      hostBtn.textContent = "未配置 MAC";
      hostBtn.classList.add("is-missing");
    } else {
      const hostLabel = dash.device?.hostname || wol.ip || "已绑定设备";
      hostBtn.textContent = hostLabel;
      hostBtn.classList.remove("is-missing");
    }

    $("offlineActions").classList.toggle("hidden", info.agentOnline);
    $("onlineActions").classList.toggle("hidden", !info.agentOnline);

    const wakeRunBtn = $("wakeAndRunBtn");
    const wakeRunLabel = wakeRunBtn.querySelector(".btn-label");
    if (info.state === "online" && !info.agentOnline) {
      wakeRunLabel.textContent = "排队全部运行";
    } else {
      wakeRunLabel.textContent = "开机并全部启动";
    }

    const runStopBtn = $("runOrStopAllBtn");
    const labelSpan = runStopBtn.querySelector(".btn-label");
    if (info.isRunning) {
      runStopBtn.classList.add("btn-danger");
      labelSpan.textContent = "停止全部";
    } else {
      runStopBtn.classList.remove("btn-danger");
      labelSpan.textContent = "全部运行";
    }

    $("cancelPowerBtn").classList.toggle("aux-btn-highlight", info.hasCountdown);
    renderPostRunControls();

    const pendingCmds = Array.isArray(dash.pending_commands) ? dash.pending_commands : [];
    const pendingBar = $("pendingCommandsBar");
    if (pendingCmds.length) {
      const cmdLabels = {
        run_all: "全部运行",
        run_task: "运行任务",
        stop_task: "停止任务",
        stop_all: "停止全部",
        kill_processes: "立即关进程",
        cancel_power: "取消倒计时",
        apply_config: "同步配置",
        capture_screenshot: "截图",
      };
      pendingBar.innerHTML = pendingCmds.map((cmd) => {
        const base = cmdLabels[cmd.action] || cmd.action || "指令";
        const target = cmd.task_name ? ` · ${U.DEFAULT_TASK_NAMES[cmd.task_name] || cmd.task_name}` : "";
        return `<span class="pending-cmd-chip">待执行：${U.escapeHtml(base + target)}</span>`;
      }).join("");
      pendingBar.classList.remove("hidden");
    } else {
      pendingBar.classList.add("hidden");
      pendingBar.innerHTML = "";
    }

    renderTaskCards(dash.tasks, info.agentOnline, dash.autogame_defaults);
  }

  function renderTaskCards(tasksList, agentOnline, autogameDefaults = null) {
    let rawTasks;
    if (Array.isArray(tasksList) && tasksList.length) {
      rawTasks = tasksList;
    } else {
      const defaults = autogameDefaults || {};
      const order = Array.isArray(defaults.task_order) && defaults.task_order.length
        ? defaults.task_order
        : ["skyland_sign", "maa", "maaend"];
      const cfgMap = defaults.tasks && typeof defaults.tasks === "object" ? defaults.tasks : {};
      rawTasks = order.map((name) => {
        const cfg = cfgMap[name] || {};
        return {
          name,
          display_name: U.DEFAULT_TASK_NAMES[name] || name,
          enabled: cfg.enabled !== false,
          state: cfg.enabled === false ? "disabled" : "pending",
          today_success_count: 0,
          daily_limit: name === "skyland_sign" ? 1 : (cfg.daily_success_limit ?? 2),
        };
      });
    }

    const items = rawTasks.map((task) => U.getTaskPresentation(task));
    const enabledItems = items.filter((item) => item.enabled);
    const doneCount = enabledItems.filter((item) => item.badgeClass === "status-green").length;
    $("tasksSummaryTag").textContent = enabledItems.length
      ? `${doneCount}/${enabledItems.length} 完成`
      : "未启用任务";

    $("taskCardsList").innerHTML = items.map((item) => {
      const metaParts = [item.quotaText];
      if (item.lastSuccessAt) {
        metaParts.push(`成功 ${U.formatShortDateTime(item.lastSuccessAt)}`);
      }
      const btnText = item.isRunning ? "停止" : (agentOnline ? "运行" : "开机运行");
      const btnClass = item.isRunning ? "task-action-btn stop-btn" : "task-action-btn";
      const actionType = item.isRunning ? "stop" : "run";
      const actionBtnHtml = item.enabled
        ? `<button class="${btnClass}" type="button" data-task-action="${actionType}" data-task-name="${U.escapeHtml(item.name)}">${btnText}</button>`
        : "";

      const summaryHtml = item.summary
        ? `<div class="task-summary">${U.escapeHtml(item.summary)}</div>`
        : "";
      const errorHtml = item.error
        ? `<div class="task-error">${U.escapeHtml(item.error)}</div>`
        : "";
      const attrHtml = item.attribution
        ? `<div class="task-attribution">${U.escapeHtml(item.attribution)}</div>`
        : "";
      const progressPct = Number.isFinite(item.limit) && item.limit > 0
        ? Math.max(0, Math.min(100, Math.round((item.count / item.limit) * 100)))
        : null;
      const progressFillClass = item.badgeClass === "status-green"
        ? "is-done"
        : (item.badgeClass === "status-red" ? "is-error" : "");
      const progressHtml = progressPct !== null && item.enabled
        ? `<div class="task-progress-track" aria-hidden="true"><div class="task-progress-fill ${progressFillClass}" style="width:${progressPct}%"></div></div>`
        : "";
      const rowClasses = [
        "hairline-row",
        "task-row",
        item.enabled ? "" : "is-disabled",
        item.isRunning ? "is-running" : "",
      ].filter(Boolean).join(" ");

      return `<article class="${rowClasses}">
        <div class="task-card-top">
          <div class="task-card-info">
            <div class="task-card-title">
              <strong>${U.escapeHtml(item.displayName)}</strong>
              <span class="status-badge ${U.escapeHtml(item.badgeClass)}">${U.escapeHtml(item.label)}</span>
            </div>
            <div class="task-meta-line">${U.escapeHtml(metaParts.join(" · "))}</div>
          </div>
          ${actionBtnHtml}
        </div>
        ${progressHtml}
        ${summaryHtml}
        ${errorHtml}
        ${attrHtml}
      </article>`;
    }).join("");
  }

  /* ==================== Control Actions ==================== */

  async function withButtonBusy(btn, busyText, fn) {
    if (!btn) return fn();
    const labelEl = btn.querySelector(".btn-label") || btn;
    const prevText = labelEl.textContent;
    btn.disabled = true;
    if (busyText) labelEl.textContent = busyText;
    try {
      return await fn();
    } finally {
      btn.disabled = false;
      if (busyText) labelEl.textContent = prevText;
    }
  }

  async function handleWakeAndRun(taskName = null, btn = null) {
    const wol = state.dashboard?.wol || state.config || {};
    const info = getCurrentDeviceInfo();
    if (!info.agentOnline && !wol.mac) {
      showToast("请先在配置页填写目标 MAC 地址", true);
      switchTab("tabConfig");
      switchConfigView("autogame");
      $("networkProbeDetails").open = true;
      return;
    }
    const payload = { task_name: taskName };
    if (!taskName) {
      payload.completion_action = state.selectedPowerAction;
      payload.stop_processes = state.selectedStopProcesses;
      payload.server_chan_enabled = state.selectedServerChanEnabled;
    }
    await withButtonBusy(btn, "发送中…", async () => {
      try {
        const res = await apiRequest("/api/wake-and-run", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        showToast(res.message || "已发送开机并运行指令");
        await fetchDashboard();
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  async function handleWakeOnly() {
    const wol = state.dashboard?.wol || state.config || {};
    if (!wol.mac) {
      showToast("请先在配置页填写目标 MAC 地址", true);
      switchTab("tabConfig");
      switchConfigView("autogame");
      $("networkProbeDetails").open = true;
      return;
    }
    await withButtonBusy($("wakeOnlyBtn"), "发送中…", async () => {
      try {
        const res = await apiRequest("/api/wake", {
          method: "POST",
          body: JSON.stringify({}),
        });
        showToast(res.message || "已发送唤醒包");
        await fetchDashboard();
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  async function handleControlAction(payload, btn = null, busyText = "") {
    await withButtonBusy(btn, busyText, async () => {
      try {
        const res = await apiRequest("/api/control", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        showToast(res.message || "指令已发送");
        await fetchDashboard();
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  async function handleProbeNow() {
    await withButtonBusy($("probeNowBtn"), "探测中…", async () => {
      try {
        const res = await apiRequest("/api/probe", {
          method: "POST",
          body: JSON.stringify({}),
        });
        const probe = res.data?.probe || {};
        if (!probe.checkable) {
          showToast("尚未配置目标 IP", true);
        } else {
          showToast(probe.online ? `设备在线（${probe.method || "探测"}）` : "设备当前离线");
        }
        await fetchDashboard();
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  /* ==================== Screenshot Modal ==================== */

  function closeScreenshotModal() {
    state.screenshot.open = false;
    state.screenshot.token += 1;
    $("screenshotModal").classList.add("hidden");
  }

  async function handleCaptureScreenshot() {
    state.screenshot.open = true;
    const sessionToken = ++state.screenshot.token;
    $("screenshotModal").classList.remove("hidden");
    $("screenshotMeta").textContent = "等待 PC 截图…";
    $("screenshotBody").innerHTML = '<div class="empty-state">正在请求 PC 截图…</div>';

    let prevCapturedAt = "";
    try {
      const existing = await apiRequest("/api/screenshot");
      prevCapturedAt = existing.data?.captured_at || "";
    } catch {}

    if (!state.screenshot.open || state.screenshot.token !== sessionToken) return;

    let targetRequestId = "";
    try {
      const ctrlRes = await apiRequest("/api/control", {
        method: "POST",
        body: JSON.stringify({ action: "capture_screenshot" }),
      });
      if (ctrlRes.data && ctrlRes.data.agent_connected === false) {
        $("screenshotMeta").textContent = "PC Agent 离线";
        $("screenshotBody").innerHTML = '<div class="empty-state">PC Agent 当前离线，无法获取实时截图</div>';
        return;
      }
      targetRequestId = String(ctrlRes.data?.request_id || ctrlRes.data?.command?.request_id || "");
    } catch (error) {
      $("screenshotMeta").textContent = "请求失败";
      $("screenshotBody").innerHTML = `<div class="task-error">${U.escapeHtml(error.message)}</div>`;
      return;
    }

    const deadline = Date.now() + 18000;
    let firstPoll = true;
    while (Date.now() < deadline && state.screenshot.open && state.screenshot.token === sessionToken) {
      const delayMs = firstPoll ? 400 : 600;
      firstPoll = false;
      await new Promise((resolve) => setTimeout(resolve, delayMs));
      if (!state.screenshot.open || state.screenshot.token !== sessionToken) return;
      try {
        const res = await apiRequest("/api/screenshot");
        const shot = res.data || {};
        const isFresh = (targetRequestId && shot.request_id === targetRequestId)
          || (shot.captured_at && shot.captured_at !== prevCapturedAt);
        if (shot.error && isFresh) {
          $("screenshotMeta").textContent = "截图失败";
          $("screenshotBody").innerHTML = `<div class="task-error">${U.escapeHtml(shot.error)}</div>`;
          return;
        }
        if (shot.available && shot.data_base64 && isFresh) {
          renderScreenshotData(shot);
          return;
        }
      } catch {}
    }

    if (state.screenshot.open && state.screenshot.token === sessionToken) {
      try {
        const res = await apiRequest("/api/screenshot");
        const shot = res.data || {};
        if (shot.available && shot.data_base64) {
          renderScreenshotData(shot, true);
          return;
        }
      } catch {}
      $("screenshotMeta").textContent = "等待超时";
      $("screenshotBody").innerHTML = '<div class="empty-state">暂未收到新截图，请确认 PC Agent 在线</div>';
    }
  }

  function renderScreenshotData(shot, isFallback = false) {
    const allowedMime = ["image/jpeg", "image/png", "image/webp"];
    const mime = allowedMime.includes(shot.content_type) ? shot.content_type : "image/jpeg";
    const cleanBase64 = String(shot.data_base64 || "").replace(/\s+/g, "");
    if (!cleanBase64 || !/^[A-Za-z0-9+/=]+$/.test(cleanBase64)) {
      $("screenshotMeta").textContent = "图片数据无效";
      $("screenshotBody").innerHTML = '<div class="task-error">截图数据格式无效</div>';
      return;
    }
    const dims = shot.width && shot.height ? `${shot.width}×${shot.height}` : "";
    const timeText = U.formatShortDateTime(shot.captured_at);
    const metaParts = [timeText, dims, isFallback ? "上次缓存" : ""].filter(Boolean);
    $("screenshotMeta").textContent = metaParts.join(" · ");

    const body = $("screenshotBody");
    body.innerHTML = "";
    const img = document.createElement("img");
    img.className = "screenshot-img";
    img.alt = "PC 实时截图";
    img.src = `data:${mime};base64,${cleanBase64}`;
    body.appendChild(img);
  }

  /* ==================== Tab 2: Logs & Device History ==================== */

  function renderLogsTab() {
    const logsData = state.logs || { session_logs: [], task_logs: {}, last_report: null };

    const report = U.parseReportSections(logsData.last_report);
    const reportCard = $("lastReportCard");
    if (!report.available) {
      reportCard.classList.add("hidden");
    } else {
      reportCard.classList.remove("hidden");
      $("lastReportTime").textContent = report.generatedAt ? U.formatShortDateTime(report.generatedAt) : "—";
      $("lastReportBody").innerHTML = report.blocks.map((block) => {
        const cls = block.isAttribution ? "report-block is-attribution" : "report-block";
        return `<div class="${cls}">${U.escapeHtml(block.text)}</div>`;
      }).join("");
    }

    const entries = U.filterHubLogs(logsData, state.logSource, state.logLevel);
    $("logsCountTag").textContent = `${entries.length} 条`;
    const listEl = $("logsList");
    if (!entries.length) {
      listEl.innerHTML = '<div class="empty-state">暂无日志</div>';
      return;
    }

    const sourceNames = {
      session: "全局",
      skyland_sign: "森空岛",
      maa: "MAA",
      maaend: "MaaEnd",
    };

    listEl.innerHTML = entries.map((entry) => {
      const srcLabel = sourceNames[entry.source] || entry.source;
      const timeLabel = entry.timestamp ? U.formatTimeOnly(entry.timestamp) : "";
      return `<div class="log-row level-${U.escapeHtml(entry.level)}">
        <div class="log-row-meta">
          <span class="log-level-tag">${U.escapeHtml(entry.level)}</span>
          <span class="log-source-tag">${U.escapeHtml(srcLabel)}</span>
          ${timeLabel ? `<span>${U.escapeHtml(timeLabel)}</span>` : ""}
        </div>
        <div class="log-message">${U.escapeHtml(entry.message)}</div>
      </div>`;
    }).join("");

    if (state.pinLogsToBottom) {
      listEl.scrollTop = listEl.scrollHeight;
    }
  }

  function renderHistory(history) {
    const list = Array.isArray(history) ? history : [];
    $("historyCount").textContent = `${list.length} 条`;
    const el = $("historyList");
    if (!list.length) {
      el.innerHTML = '<div class="empty-state">暂无记录</div>';
      return;
    }
    el.innerHTML = list.map((item) => {
      const baseLabel = U.TRIGGER_LABELS[item.trigger] || item.trigger || "记录";
      const triggerLabel = item.trigger === "scheduled" && item.scheduled_time
        ? `定时 ${item.scheduled_time}`
        : baseLabel;
      const targets = Array.isArray(item.targets) ? item.targets.filter(Boolean).join(", ") : "";
      let detail = item.detail || "";
      if (!detail) {
        detail = item.ok ? (targets ? `${targets}:${item.port || 9}` : "已执行") : (item.error || "发送失败");
      }
      const dotClass = item.ok ? "dot-ok" : "dot-err";
      const detailClass = item.ok ? "history-detail-text" : "history-detail-text history-error";
      return `<article class="hairline-row history-row">
        <div class="history-top">
          <div class="history-meta">
            <span class="timeline-dot ${dotClass}" aria-hidden="true"></span>
            <strong class="history-trigger-text">${U.escapeHtml(triggerLabel)}</strong>
          </div>
          <span class="muted-tag">${U.escapeHtml(U.formatShortDateTime(item.sent_at))}</span>
        </div>
        <div class="${detailClass}">${U.escapeHtml(detail)}</div>
      </article>`;
    }).join("");
  }

  /* ==================== Tab 3: Config (Sync Bar + Autogame + Schedule + Network + Radar) ==================== */

  function renderSyncBar() {
    const summary = U.getPendingSyncSummary(state.dashboard?.shadow_status, state.shadow);
    const bar = $("syncStatusBar");
    if (summary.hasError) {
      bar.className = "sync-bar error";
    } else if (summary.hasPending) {
      bar.className = "sync-bar pending";
    } else {
      bar.className = "sync-bar synced";
    }
    $("syncStatusText").textContent = summary.text;
    $("discardPendingBtn").classList.toggle("hidden", !(summary.hasPending || summary.hasError));
  }

  async function handleDiscardPending() {
    await withButtonBusy($("discardPendingBtn"), "撤销中…", async () => {
      try {
        await apiRequest("/api/shadow/pending?scope=all", { method: "DELETE" });
        state.autogameDirty = false;
        state.scriptEditors.maa.dirty = false;
        state.scriptEditors.maaend.dirty = false;
        showToast("已撤销全部待同步修改");
        await Promise.all([fetchDashboard(), fetchShadowAndConfig({ forceForms: true })]);
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  function buildAutogameDraftFromShadow() {
    const merged = state.shadow?.autogame?.merged || {};
    const tasks = merged.tasks || {};
    const defaultKeys = ["skyland_sign", "maa", "maaend"];
    const knownKeys = Object.keys(tasks);
    const ordered = Array.isArray(merged.task_order) && merged.task_order.length
      ? merged.task_order.filter((k) => k in tasks || defaultKeys.includes(k))
      : [];
    for (const key of [...knownKeys, ...defaultKeys]) {
      if (!ordered.includes(key)) ordered.push(key);
    }

    const normalizedTasks = {};
    for (const key of ordered) {
      const src = tasks[key] || {};
      const allowLimit = U.taskAllowsCustomDailyLimit(key, src);
      const allowTimeout = U.taskAllowsFailureTimeout(key, src);
      normalizedTasks[key] = {
        enabled: src.enabled !== false,
        allow_custom_daily_limit: allowLimit,
        daily_success_limit: allowLimit ? (src.daily_success_limit ?? 2) : null,
        start_delay_seconds: src.start_delay_seconds ?? 0,
        allow_failure_timeout: allowTimeout,
        failure_timeout_minutes: allowTimeout ? (src.failure_timeout_minutes ?? 15) : null,
        script_path: typeof src.script_path === "string" ? src.script_path : "",
      };
    }

    return {
      task_order: ordered,
      tasks: normalizedTasks,
      system: {
        task_execution_mode: merged.system?.task_execution_mode || "parallel",
        completion_action: merged.system?.completion_action || "sleep",
        stop_processes_after_completion: merged.system?.stop_processes_after_completion !== false,
        server_chan_enabled: merged.system?.server_chan_enabled !== false,
        mute_during_automation: merged.system?.mute_during_automation !== false,
        completion_action_delay_seconds: merged.system?.completion_action_delay_seconds ?? 60,
        automation_start_delay_seconds: merged.system?.automation_start_delay_seconds ?? 10,
        automation_timeout_minutes: merged.system?.automation_timeout_minutes ?? 90,
        log_level: merged.system?.log_level || "INFO",
      },
      hub: {
        skip_on_major_game_update: Boolean(merged.hub?.skip_on_major_game_update),
      },
    };
  }

  function renderAutogameConfigForm(force = false) {
    const rep = state.shadow?.autogame?.reported;
    const hasReported = Boolean(
      rep && (rep.updated_at || rep.revision || (rep.data && Object.keys(rep.data).length > 0)),
    );
    const pendingCount = state.shadow?.autogame?.pendingCount || 0;
    const agError = String(state.shadow?.autogame?.desired?.last_error || "").trim();
    $("autogameSyncBadge").textContent = agError
      ? "同步异常"
      : (pendingCount > 0 ? `待同步 ${pendingCount} 项` : (hasReported ? "已同步" : "等待上报"));

    if (force || !state.autogameDirty || !state.autogameDraft) {
      state.autogameDraft = buildAutogameDraftFromShadow();
      state.autogameDirty = false;
      $("agExecutionMode").value = state.autogameDraft.system.task_execution_mode;
      $("agCompletionAction").value = state.autogameDraft.system.completion_action;
      $("agStopProcesses").checked = state.autogameDraft.system.stop_processes_after_completion;
      $("agServerChanEnabled").checked = state.autogameDraft.system.server_chan_enabled;
      $("agSkipMajorUpdate").checked = state.autogameDraft.hub.skip_on_major_game_update;
      $("agMuteDuringAutomation").checked = state.autogameDraft.system.mute_during_automation;
      $("agCompletionDelay").value = state.autogameDraft.system.completion_action_delay_seconds;
      $("agStartDelay").value = state.autogameDraft.system.automation_start_delay_seconds;
      $("agTimeoutMinutes").value = state.autogameDraft.system.automation_timeout_minutes;
      $("agLogLevel").value = state.autogameDraft.system.log_level;
      renderAutogameTasksEditor();
    }
  }

  function renderAutogameTasksEditor() {
    const draft = state.autogameDraft;
    if (!draft) return;
    const list = draft.task_order;
    $("autogameTasksEditor").innerHTML = list.map((name, idx) => {
      const cfg = draft.tasks[name] || { enabled: false, allow_custom_daily_limit: false, daily_success_limit: null };
      const label = U.DEFAULT_TASK_NAMES[name] || name;
      const expanded = state.expandedAgTasks.has(name);
      const quotaHtml = U.taskAllowsCustomDailyLimit(name, cfg)
        ? `<label class="quota-mini-wrap">
            <span>次/日</span>
            <input class="quota-mini-input" type="number" inputmode="numeric" min="1" max="99" step="1" data-ag-limit="${U.escapeHtml(name)}" value="${U.escapeHtml(cfg.daily_success_limit ?? 2)}" />
          </label>`
        : '<span class="muted-tag">1 次/日</span>';

      const extraFields = [
        `<div class="field">
          <label>启动延迟（秒）</label>
          <input type="number" inputmode="numeric" min="0" max="86400" step="1" data-ag-delay="${U.escapeHtml(name)}" value="${U.escapeHtml(cfg.start_delay_seconds ?? 0)}" />
        </div>`,
      ];
      if (U.taskAllowsFailureTimeout(name, cfg)) {
        extraFields.push(`<div class="field">
          <label>失败判定（分钟）</label>
          <input type="number" inputmode="numeric" min="1" max="1440" step="1" data-ag-timeout="${U.escapeHtml(name)}" value="${U.escapeHtml(cfg.failure_timeout_minutes ?? 15)}" />
        </div>`);
      }
      const scriptPathHtml = name !== "skyland_sign"
        ? `<div class="field">
            <label>脚本路径</label>
            <input type="text" placeholder="PC 本地路径" data-ag-script-path="${U.escapeHtml(name)}" value="${U.escapeHtml(cfg.script_path || "")}" autocorrect="off" spellcheck="false" />
          </div>`
        : "";

      const drawerHtml = expanded
        ? `<div class="task-config-drawer">
            <div class="field-row">${extraFields.join("")}</div>
            ${scriptPathHtml}
          </div>`
        : "";

      return `<div class="hairline-row task-config-item" data-ag-task="${U.escapeHtml(name)}">
        <div class="task-config-main">
          <div class="task-order-controls">
            <button class="order-btn" type="button" data-move-task="${U.escapeHtml(name)}" data-move-dir="-1" ${idx === 0 ? "disabled" : ""} aria-label="上移">↑</button>
            <button class="order-btn" type="button" data-move-task="${U.escapeHtml(name)}" data-move-dir="1" ${idx === list.length - 1 ? "disabled" : ""} aria-label="下移">↓</button>
            <span class="task-config-name">${U.escapeHtml(label)}</span>
          </div>
          <div class="task-config-right">
            ${quotaHtml}
            <button class="expand-btn${expanded ? " open" : ""}" type="button" data-expand-ag-task="${U.escapeHtml(name)}" aria-expanded="${expanded ? "true" : "false"}" aria-label="展开参数">▾</button>
            <input class="switch-input" type="checkbox" data-ag-enabled="${U.escapeHtml(name)}" ${cfg.enabled ? "checked" : ""} aria-label="启用 ${U.escapeHtml(label)}" />
          </div>
        </div>
        ${drawerHtml}
      </div>`;
    }).join("");
  }

  async function handleSaveAutogameConfig(event) {
    event.preventDefault();
    if (!state.autogameDraft) return;
    const tasksPatch = U.buildAutogameTasksPatch(state.autogameDraft.task_order, state.autogameDraft.tasks);
    const payload = {
      patch: {
        task_order: [...state.autogameDraft.task_order],
        tasks: tasksPatch,
        system: {
          task_execution_mode: $("agExecutionMode").value,
          completion_action: $("agCompletionAction").value,
          stop_processes_after_completion: $("agStopProcesses").checked,
          server_chan_enabled: $("agServerChanEnabled").checked,
          mute_during_automation: $("agMuteDuringAutomation").checked,
          completion_action_delay_seconds: Math.max(0, Number($("agCompletionDelay").value) || 0),
          automation_start_delay_seconds: Math.max(0, Number($("agStartDelay").value) || 0),
          automation_timeout_minutes: Math.max(1, Number($("agTimeoutMinutes").value) || 90),
          log_level: $("agLogLevel").value,
        },
        hub: {
          skip_on_major_game_update: $("agSkipMajorUpdate").checked,
        },
      },
    };
    if (state.shadow?.autogame?.revision) {
      payload.base_revision = state.shadow.autogame.revision;
    }

    await withButtonBusy($("saveAutogameBtn"), "保存中…", async () => {
      try {
        const res = await apiRequest("/api/shadow/autogame", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        state.autogameDirty = false;
        const info = getCurrentDeviceInfo();
        showToast(res.message || (info.agentOnline ? "游伴配置已下发至 PC" : "已暂存，PC 上线后自动同步"));
        await Promise.all([fetchDashboard(), fetchShadowAndConfig({ forceForms: true })]);
      } catch (error) {
        if (error.status === 409) {
          state.autogameDirty = false;
          showToast("PC 配置已更新，已刷新最新配置，请重新提交", true);
          await fetchShadowAndConfig({ forceForms: true });
        } else {
          showToast(error.message, true);
        }
      }
    });
  }

  function syncScheduleModeFields() {
    const isLocal = $("cfgScheduleMode").value === "local";
    $("scheduleLeadField").classList.toggle("hidden", !isLocal);
    $("scheduleActionField").classList.toggle("hidden", isLocal);
    renderScheduleTimesChips();
  }

  function renderScheduleTimesChips() {
    const isLocal = $("cfgScheduleMode").value === "local";
    const lead = Number($("cfgLeadMinutes").value);
    const el = $("scheduleTimesEditor");
    if (!state.scheduleTimesDraft.length) {
      el.innerHTML = '<span class="empty-state">暂无定时计划</span>';
      return;
    }
    el.innerHTML = state.scheduleTimesDraft.map((timeStr) => {
      const wolTime = isLocal ? U.computeWolWakeTime(timeStr, lead) : "";
      const subHtml = wolTime && wolTime !== timeStr
        ? `<span class="chip-sub">唤醒 ${U.escapeHtml(wolTime)}</span>`
        : "";
      return `<span class="chip-removable">
        <span>${U.escapeHtml(timeStr)}</span>
        ${subHtml}
        <button class="chip-remove-btn" type="button" data-remove-time="${U.escapeHtml(timeStr)}" aria-label="删除 ${U.escapeHtml(timeStr)}">×</button>
      </span>`;
    }).join("");
  }

  function renderSchedulePlanForm(force = false) {
    const cfg = state.config || {};
    if (!force && state.schedulePlanDirty) return;

    $("cfgEnabled").checked = Boolean(cfg.enabled);
    $("cfgScheduleMode").value = cfg.schedule_mode || "nas";
    $("cfgScheduledAction").value = cfg.scheduled_completion_action || "sleep";
    $("cfgLeadMinutes").value = cfg.lead_minutes ?? 5;

    const times = Array.isArray(cfg.schedule_times) ? cfg.schedule_times : [];
    state.scheduleTimesDraft = times.map(U.normalizeTimeEntry).filter(Boolean).sort();
    state.schedulePlanDirty = false;
    syncScheduleModeFields();
  }

  async function handleSaveSchedulePlan(event) {
    event.preventDefault();
    const payload = {
      enabled: $("cfgEnabled").checked,
      schedule_mode: $("cfgScheduleMode").value,
      scheduled_completion_action: $("cfgScheduledAction").value,
      schedule_times: [...state.scheduleTimesDraft],
      lead_minutes: Number($("cfgLeadMinutes").value),
      source: "web-ui",
    };

    await withButtonBusy($("saveSchedulePlanBtn"), "保存中…", async () => {
      try {
        const res = await apiRequest("/api/config", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        state.config = res.data || state.config;
        state.schedulePlanDirty = false;
        renderSchedulePlanForm(true);
        showToast(res.message || "定时计划已保存并同步");
        await Promise.all([fetchDashboard(), fetchShadowAndConfig({ forceForms: false })]);
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  function renderNetworkProbeForm(force = false) {
    const cfg = state.config || {};
    if (!force && state.networkProbeDirty) return;

    $("cfgMac").value = cfg.mac || "";
    $("cfgIp").value = cfg.ip || "";
    $("cfgBroadcast").value = cfg.broadcast || "255.255.255.255";
    $("cfgPort").value = cfg.port ?? 9;
    $("cfgProbeInterval").value = cfg.probe_interval_seconds ?? 30;
    state.networkProbeDirty = false;
  }

  async function handleSaveNetworkProbe(event) {
    event.preventDefault();
    const payload = {
      mac: $("cfgMac").value.trim(),
      ip: $("cfgIp").value.trim(),
      broadcast: $("cfgBroadcast").value.trim(),
      port: Number($("cfgPort").value),
      probe_interval_seconds: Number($("cfgProbeInterval").value),
      source: "web-ui",
    };

    await withButtonBusy($("saveNetworkProbeBtn"), "保存中…", async () => {
      try {
        const res = await apiRequest("/api/config", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        state.config = res.data || state.config;
        state.networkProbeDirty = false;
        renderNetworkProbeForm(true);
        showToast(res.message || "网络与探测配置已保存");
        await fetchDashboard();
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  function renderRadarConfigForm(force = false) {
    const cfg = state.config || {};
    if (!force && state.radarDirty) return;

    $("cfgServerChanEnabled").checked = cfg.server_chan_enabled !== false;
    const keyConfigured = Boolean(cfg.server_chan_key_configured || (cfg.server_chan_key && cfg.server_chan_key !== ""));
    $("serverChanKeyState").textContent = keyConfigured ? "已配置" : "未配置";
    $("cfgServerChanKey").value = "";
    $("cfgRadarInterval").value = cfg.radar_interval_minutes ?? 30;
    $("cfgArknightsChannel").value = cfg.arknights_channel || "official";
    $("cfgEndfieldChannel").value = cfg.endfield_channel ?? "1";
    $("cfgEndfieldSubChannel").value = cfg.endfield_sub_channel ?? "1";
    $("cfgHttpProxy").value = cfg.http_proxy || "";
    $("cfgGithubProxyPrefix").value = cfg.github_proxy_prefix || "";
    state.radarDirty = false;
  }

  async function handleSaveRadarConfig(event) {
    event.preventDefault();
    const payload = {
      server_chan_enabled: $("cfgServerChanEnabled").checked,
      radar_interval_minutes: Number($("cfgRadarInterval").value),
      arknights_channel: $("cfgArknightsChannel").value,
      endfield_channel: $("cfgEndfieldChannel").value.trim() || "1",
      endfield_sub_channel: $("cfgEndfieldSubChannel").value.trim() || "1",
      http_proxy: $("cfgHttpProxy").value.trim(),
      github_proxy_prefix: $("cfgGithubProxyPrefix").value.trim(),
      source: "web-ui",
    };
    const newKey = $("cfgServerChanKey").value.trim();
    if (newKey && newKey !== "********") {
      payload.server_chan_key = newKey;
    }

    await withButtonBusy($("saveRadarConfigBtn"), "保存中…", async () => {
      try {
        const res = await apiRequest("/api/config", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        state.config = res.data || state.config;
        state.radarDirty = false;
        renderRadarConfigForm(true);
        showToast(res.message || "通知与监测配置已保存");
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  /* ==================== Tab 3: Shared MAA & MaaEnd Script Config Editor ==================== */

  function getScriptContainer(scriptKey) {
    return $(scriptKey === "maa" ? "scriptEditorMaa" : "scriptEditorMaaend");
  }

  function renderScriptEditor(scriptKey, { preserveDetailDom = false } = {}) {
    const container = getScriptContainer(scriptKey);
    if (!container) return;

    const shadowSlot = state.shadow?.[scriptKey] || {};
    const view = shadowSlot.merged || {};
    const editor = state.scriptEditors[scriptKey];

    if (!view.available && (!Array.isArray(view.tasks) || !view.tasks.length)) {
      const label = scriptKey === "maa" ? "MAA" : "MaaEnd";
      container.innerHTML = `<section class="card">
        <div class="card-title-row">
          <h2>${label} 配置</h2>
          <span class="muted-tag">未上报</span>
        </div>
        <div class="empty-state">等待 PC 端上报 ${label} 配置快照</div>
      </section>`;
      return;
    }

    if (editor.selectedTaskId !== null) {
      const task = (view.tasks || []).find((item) => String(item.id) === String(editor.selectedTaskId));
      if (!task) {
        editor.selectedTaskId = null;
        editor.draft = null;
        editor.dirty = false;
      } else {
        if (preserveDetailDom && container.querySelector("[data-script-detail-form]")) {
          return;
        }
        if (!editor.draft || !editor.dirty) {
          editor.draft = createTaskDetailDraft(task);
        }
        renderScriptDetailPage(container, scriptKey, view, task, editor.draft);
        return;
      }
    }

    renderScriptNavListPage(container, scriptKey, view, shadowSlot.pendingCount || 0);
  }

  function createTaskDetailDraft(task) {
    const fields = {};
    for (const field of task.fields || []) {
      if (field.control === "stage_list") {
        fields[field.key] = U.parseStageListValue(field.value);
      } else if (field.control === "plan_list") {
        fields[field.key] = U.normalizePlanListValue(field.value);
      } else if (field.control === "room_list") {
        fields[field.key] = U.normalizeRoomListValue(field.value);
      } else if (field.control === "checkbox") {
        fields[field.key] = Array.isArray(field.value) ? [...field.value] : [];
      } else {
        fields[field.key] = field.value;
      }
    }
    return {
      id: task.id,
      enabled: Boolean(task.enabled),
      name: String(task.name || task.default_name || ""),
      fields,
    };
  }

  function renderScriptTaskRowHtml(scriptKey, task) {
    const title = task.name || task.default_name || task.id;
    const summary = task.summary || "";
    const pendingTag = task.hasPendingPatch
      ? '<span class="status-badge status-amber">待同步</span>'
      : "";
    return `<div class="hairline-row script-nav-row" data-script="${scriptKey}" data-open-task="${U.escapeHtml(task.id)}" role="button" tabindex="0">
      <div class="script-nav-main">
        <div class="script-nav-title-row">
          <span class="script-nav-title">${U.escapeHtml(title)}</span>
          ${pendingTag}
        </div>
        ${summary ? `<span class="script-nav-summary">${U.escapeHtml(summary)}</span>` : ""}
      </div>
      <div class="script-nav-right">
        <input class="switch-input" type="checkbox" data-script="${scriptKey}" data-quick-toggle="${U.escapeHtml(task.id)}" ${task.enabled ? "checked" : ""} aria-label="启用 ${U.escapeHtml(title)}" />
        <span class="nav-chevron" aria-hidden="true">›</span>
      </div>
    </div>`;
  }

  function renderScriptNavListPage(container, scriptKey, view, pendingCount) {
    const profileLabel = view.profile_label || (scriptKey === "maa" ? "配置方案" : "运行实例");
    const profiles = Array.isArray(view.profiles) ? view.profiles : [];
    const activeProfile = String(view.active_profile || "");
    const metaTags = [];
    if (view.version) metaTags.push(view.version);
    if (view.client_type) metaTags.push(view.client_type);
    if (pendingCount > 0) metaTags.push(`待同步 ${pendingCount} 项`);

    const profileOptionsHtml = profiles.length
      ? profiles.map((p) => {
          const pid = String(p.id ?? p.name ?? "");
          const pname = String(p.name ?? p.id ?? "");
          const selected = pid === activeProfile ? "selected" : "";
          return `<option value="${U.escapeHtml(pid)}" ${selected}>${U.escapeHtml(pname)}</option>`;
        }).join("")
      : `<option value="${U.escapeHtml(activeProfile)}">${U.escapeHtml(activeProfile || "默认")}</option>`;

    const { primaryTasks, controlTasks } = U.splitScriptTasks(view.tasks);

    const primaryHtml = primaryTasks.length
      ? primaryTasks.map((task) => renderScriptTaskRowHtml(scriptKey, task)).join("")
      : '<div class="empty-state">暂无可配置任务</div>';

    const controlOpenAttr = state.scriptEditors[scriptKey].controlExpanded ? "open" : "";
    const controlHtml = controlTasks.length
      ? `<details class="card collapsible-card" data-control-details="${scriptKey}" ${controlOpenAttr}>
          <summary class="collapsible-summary">
            <span class="summary-title-group">
              <span>底层流程控制</span>
              <span class="summary-badge">${controlTasks.length} 项</span>
            </span>
          </summary>
          <div class="hairline-list script-nav-list">
            ${controlTasks.map((task) => renderScriptTaskRowHtml(scriptKey, task)).join("")}
          </div>
        </details>`
      : "";

    container.innerHTML = `<section class="card script-profile-card">
        <div class="script-meta-row">
          <strong>${U.escapeHtml(profileLabel)}</strong>
          <span class="muted-tag">${U.escapeHtml(metaTags.join(" · ") || "已就绪")}</span>
        </div>
        <div class="field">
          <select data-script-profile="${scriptKey}" aria-label="${U.escapeHtml(profileLabel)}">
            ${profileOptionsHtml}
          </select>
        </div>
      </section>
      <section class="card list-card">
        <div class="card-title-row">
          <h2>任务列表</h2>
          <span class="muted-tag">${primaryTasks.length} 项</span>
        </div>
        <div class="hairline-list script-nav-list">${primaryHtml}</div>
      </section>
      ${controlHtml}`;
  }

  function renderScriptFieldHtml(scriptKey, field, currentValue) {
    const keyAttr = U.escapeHtml(field.key);
    const labelHtml = U.escapeHtml(field.label || field.key);
    const control = field.readonly ? "readonly" : String(field.control || "text");
    const options = U.normalizeFieldOptions(field.options);

    if (control === "readonly") {
      const display = Array.isArray(currentValue)
        ? currentValue.join(", ")
        : (currentValue && typeof currentValue === "object" ? JSON.stringify(currentValue) : String(currentValue ?? "—"));
      return `<div class="field">
        <label>${labelHtml}</label>
        <div class="readonly-value">${U.escapeHtml(display || "—")}</div>
      </div>`;
    }

    if (control === "switch") {
      return `<label class="switch-row compact">
        <div class="switch-text"><strong>${labelHtml}</strong></div>
        <input class="switch-input" type="checkbox" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" data-sf-control="switch" ${currentValue ? "checked" : ""} />
      </label>`;
    }

    if (control === "number") {
      const numVal = currentValue === null || currentValue === undefined ? "" : String(currentValue);
      return `<div class="field">
        <label>${labelHtml}</label>
        <input type="number" inputmode="decimal" step="any" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" data-sf-control="number" value="${U.escapeHtml(numVal)}" />
      </div>`;
    }

    if (control === "select") {
      const strVal = String(currentValue ?? "");
      const hasCurrent = strVal !== "" && options.some((opt) => opt.value === strVal);
      const effectiveOptions = (!hasCurrent && strVal !== "")
        ? [{ value: strVal, rawValue: currentValue, label: strVal }, ...options]
        : options;
      const optsHtml = effectiveOptions.map((opt) => {
        const selected = opt.value === strVal ? "selected" : "";
        const valType = typeof opt.rawValue === "number" ? "number" : "string";
        return `<option value="${U.escapeHtml(opt.value)}" data-val-type="${valType}" ${selected}>${U.escapeHtml(opt.label)}</option>`;
      }).join("");
      return `<div class="field">
        <label>${labelHtml}</label>
        <select data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" data-sf-control="select">
          ${optsHtml}
        </select>
      </div>`;
    }

    if (control === "checkbox") {
      const rawList = Array.isArray(currentValue) ? currentValue : [];
      const selectedSet = new Set(rawList.map(String));
      const existingValues = new Set(options.map((opt) => opt.value));
      const extraOptions = rawList
        .filter((val) => !existingValues.has(String(val)))
        .map((val) => ({ value: String(val), rawValue: val, label: String(val) }));
      const effectiveOptions = [...options, ...extraOptions];
      const chipsHtml = effectiveOptions.map((opt) => {
        const checked = selectedSet.has(opt.value);
        const valType = typeof opt.rawValue === "number" ? "number" : "string";
        return `<label class="check-chip ${checked ? "checked" : ""}">
          <input type="checkbox" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" data-sf-control="checkbox" data-val-type="${valType}" value="${U.escapeHtml(opt.value)}" ${checked ? "checked" : ""} />
          <span>${U.escapeHtml(opt.label)}</span>
        </label>`;
      }).join("");
      return `<div class="field">
        <label>${labelHtml}</label>
        <div class="checkbox-group">${chipsHtml || '<span class="empty-state">无可选项</span>'}</div>
      </div>`;
    }

    if (control === "stage_list") {
      const stages = U.parseStageListValue(currentValue);
      const chipsHtml = stages.length
        ? stages.map((stage) => `<span class="chip-removable">
            <span>${U.escapeHtml(stage)}</span>
            <button class="chip-remove-btn" type="button" data-stage-remove="${U.escapeHtml(stage)}" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" aria-label="移除 ${U.escapeHtml(stage)}">×</button>
          </span>`).join("")
        : '<span class="empty-state">暂无关卡</span>';

      const candidates = state.updates?.activityCandidates || [];
      const candidatesHtml = candidates.length
        ? `<div class="candidate-bar">
            <span class="candidate-label">活动候选</span>
            ${candidates.map((cand) => {
              const titleTip = cand.activityName ? ` title="${U.escapeHtml(cand.activityName)}"` : "";
              const text = U.formatActivityCandidateLabel(cand);
              return `<button class="candidate-chip" type="button" data-stage-candidate="${U.escapeHtml(cand.stage)}" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}"${titleTip}>${U.escapeHtml(text)}</button>`;
            }).join("")}
          </div>`
        : "";

      return `<div class="field">
        <label>${labelHtml}</label>
        <div class="editable-chips">${chipsHtml}</div>
        <div class="inline-add-row">
          <input type="text" placeholder="输入关卡名（如 DS-6、1-7）" data-stage-input="${keyAttr}" autocorrect="off" spellcheck="false" />
          <button class="secondary-button compact-btn" type="button" data-stage-add="${keyAttr}" data-sf-script="${scriptKey}">添加</button>
        </div>
        ${candidatesHtml}
      </div>`;
    }

    if (control === "plan_list") {
      const rows = Array.isArray(currentValue) ? currentValue : U.normalizePlanListValue(currentValue);
      const rowsHtml = rows.length
        ? rows.map((row, idx) => `<div class="plan-row">
            <input type="text" placeholder="材料名称" value="${U.escapeHtml(row.name)}" data-plan-name="${idx}" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" />
            <input type="number" inputmode="numeric" min="0" step="1" value="${U.escapeHtml(row.count)}" data-plan-count="${idx}" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" />
            <button class="row-delete-btn" type="button" data-plan-del="${idx}" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" aria-label="删除">×</button>
          </div>`).join("")
        : '<span class="empty-state">暂无养成计划</span>';

      return `<div class="field">
        <label>${labelHtml}</label>
        <div class="plan-rows">${rowsHtml}</div>
        <button class="secondary-button compact-btn" type="button" data-plan-add="${keyAttr}" data-sf-script="${scriptKey}">添加材料</button>
      </div>`;
    }

    if (control === "room_list") {
      const rooms = U.normalizeRoomListValue(currentValue);
      const labelMap = new Map(options.map((opt) => [opt.value, opt.label]));
      const rowsHtml = rooms.length
        ? rooms.map((room, idx) => {
            const display = labelMap.get(room) ? `${labelMap.get(room)} (${room})` : room;
            return `<div class="room-row">
              <span class="room-row-name">${U.escapeHtml(display)}</span>
              <div class="room-row-actions">
                <button class="order-btn" type="button" data-room-move="${idx}" data-room-dir="-1" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" ${idx === 0 ? "disabled" : ""} aria-label="上移">↑</button>
                <button class="order-btn" type="button" data-room-move="${idx}" data-room-dir="1" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" ${idx === rooms.length - 1 ? "disabled" : ""} aria-label="下移">↓</button>
                <button class="order-btn" type="button" data-room-del="${idx}" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" aria-label="移除">×</button>
              </div>
            </div>`;
          }).join("")
        : '<span class="empty-state">暂无设施顺序</span>';

      const unusedOptions = options.filter((opt) => !rooms.includes(opt.value));
      const addControlHtml = unusedOptions.length
        ? `<div class="inline-add-row">
            <select data-room-select="${keyAttr}">
              ${unusedOptions.map((opt) => `<option value="${U.escapeHtml(opt.value)}">${U.escapeHtml(opt.label)} (${U.escapeHtml(opt.value)})</option>`).join("")}
            </select>
            <button class="secondary-button compact-btn" type="button" data-room-add="${keyAttr}" data-sf-script="${scriptKey}">添加</button>
          </div>`
        : (options.length
            ? ""
            : `<div class="inline-add-row">
                <input type="text" placeholder="设施代码" data-room-input="${keyAttr}" />
                <button class="secondary-button compact-btn" type="button" data-room-add="${keyAttr}" data-sf-script="${scriptKey}">添加</button>
              </div>`);

      return `<div class="field">
        <label>${labelHtml}</label>
        <div class="room-rows">${rowsHtml}</div>
        ${addControlHtml}
      </div>`;
    }

    return `<div class="field">
      <label>${labelHtml}</label>
      <input type="text" data-sf-script="${scriptKey}" data-sf-key="${keyAttr}" data-sf-control="text" value="${U.escapeHtml(currentValue ?? "")}" />
    </div>`;
  }

  function renderScriptDetailPage(container, scriptKey, view, task, draft) {
    const fields = Array.isArray(task.fields) ? task.fields : [];
    const hasNameField = fields.some((f) => f.key === "Name");
    const showNameEditor = Boolean(task.editable && task.task_type === "Fight" && !hasNameField);

    const fieldsHtml = fields.length
      ? fields.map((field) => renderScriptFieldHtml(scriptKey, field, draft.fields[field.key])).join("")
      : '<div class="empty-state">该任务无额外可调参数</div>';

    container.innerHTML = `<section class="card">
      <div class="script-detail-header">
        <button class="back-btn" type="button" data-script-back="${scriptKey}">← 返回</button>
        <span class="script-detail-title">${U.escapeHtml(draft.name || task.default_name || task.id)}</span>
        <input class="switch-input" type="checkbox" data-detail-enabled="${scriptKey}" ${draft.enabled ? "checked" : ""} aria-label="启用该任务" />
      </div>
      <form class="config-form" data-script-detail-form="${scriptKey}" style="margin-top:0.9rem;">
        ${showNameEditor ? `<div class="field">
          <label>任务名称</label>
          <input type="text" data-detail-name="${scriptKey}" value="${U.escapeHtml(draft.name)}" />
        </div>` : ""}
        ${fieldsHtml}
        <button class="primary-button full-btn" type="submit" data-script-save-btn="${scriptKey}">保存任务配置</button>
      </form>
    </section>`;
  }

  async function submitScriptPatch(scriptKey, body, btn = null) {
    return withButtonBusy(btn, "保存中…", async () => {
      try {
        const res = await apiRequest("/api/shadow/script", {
          method: "PUT",
          body: JSON.stringify(body),
        });
        const info = getCurrentDeviceInfo();
        showToast(res.message || (info.agentOnline ? "配置已下发至 PC" : "已暂存，PC 上线后自动同步"));
        await Promise.all([fetchDashboard(), fetchShadowAndConfig({ forceForms: false })]);
        return true;
      } catch (error) {
        if (error.status === 409) {
          state.scriptEditors[scriptKey].dirty = false;
          showToast("PC 配置已更新，已刷新最新配置，请重试", true);
          await fetchShadowAndConfig({ forceForms: true });
        } else {
          showToast(error.message, true);
        }
        return false;
      }
    });
  }

  function handleScriptEditorClick(scriptKey, event) {
    const target = event.target;
    const editor = state.scriptEditors[scriptKey];
    const shadowSlot = state.shadow?.[scriptKey] || {};
    const view = shadowSlot.merged || {};

    const toggleInput = target.closest("[data-quick-toggle]");
    if (toggleInput) {
      event.stopPropagation();
      const taskId = toggleInput.dataset.quickToggle;
      const nextChecked = toggleInput.checked;
      const body = {
        script: scriptKey,
        active_profile: view.active_profile || undefined,
        tasks: [{ id: taskId, enabled: nextChecked }],
        base_revision: shadowSlot.revision || view.revision || undefined,
      };
      toggleInput.disabled = true;
      void submitScriptPatch(scriptKey, body).then((ok) => {
        toggleInput.disabled = false;
        if (!ok) toggleInput.checked = !nextChecked;
      });
      return;
    }

    if (target.closest("[data-script-back]")) {
      editor.selectedTaskId = null;
      editor.draft = null;
      editor.dirty = false;
      renderScriptEditor(scriptKey);
      return;
    }

    const stageRemoveBtn = target.closest("[data-stage-remove]");
    if (stageRemoveBtn && editor.draft) {
      const key = stageRemoveBtn.dataset.sfKey;
      const stage = stageRemoveBtn.dataset.stageRemove;
      editor.draft.fields[key] = U.parseStageListValue(editor.draft.fields[key]).filter((s) => s !== stage);
      editor.dirty = true;
      renderScriptEditor(scriptKey);
      return;
    }

    const stageAddBtn = target.closest("[data-stage-add]");
    if (stageAddBtn && editor.draft) {
      const key = stageAddBtn.dataset.stageAdd;
      const container = getScriptContainer(scriptKey);
      const input = container.querySelector(`[data-stage-input="${escAttr(key)}"]`);
      const val = input ? input.value.trim() : "";
      if (!val) return;
      editor.draft.fields[key] = U.addStageCandidate(editor.draft.fields[key], val, false);
      editor.dirty = true;
      renderScriptEditor(scriptKey);
      return;
    }

    const candidateBtn = target.closest("[data-stage-candidate]");
    if (candidateBtn && editor.draft) {
      const key = candidateBtn.dataset.sfKey;
      const stage = candidateBtn.dataset.stageCandidate;
      editor.draft.fields[key] = U.addStageCandidate(editor.draft.fields[key], stage, true);
      editor.dirty = true;
      showToast(`已填入活动关卡 ${stage}`);
      renderScriptEditor(scriptKey);
      return;
    }

    const planAddBtn = target.closest("[data-plan-add]");
    if (planAddBtn && editor.draft) {
      const key = planAddBtn.dataset.planAdd;
      const rows = Array.isArray(editor.draft.fields[key]) ? editor.draft.fields[key] : [];
      rows.push({ name: "", count: 1, nameKey: "name", countKey: "count" });
      editor.draft.fields[key] = rows;
      editor.dirty = true;
      renderScriptEditor(scriptKey);
      return;
    }

    const planDelBtn = target.closest("[data-plan-del]");
    if (planDelBtn && editor.draft) {
      const key = planDelBtn.dataset.sfKey;
      const idx = Number(planDelBtn.dataset.planDel);
      const rows = Array.isArray(editor.draft.fields[key]) ? [...editor.draft.fields[key]] : [];
      rows.splice(idx, 1);
      editor.draft.fields[key] = rows;
      editor.dirty = true;
      renderScriptEditor(scriptKey);
      return;
    }

    const roomMoveBtn = target.closest("[data-room-move]");
    if (roomMoveBtn && editor.draft) {
      const key = roomMoveBtn.dataset.sfKey;
      const idx = Number(roomMoveBtn.dataset.roomMove);
      const dir = Number(roomMoveBtn.dataset.roomDir);
      const rooms = U.normalizeRoomListValue(editor.draft.fields[key]);
      const nextIdx = idx + dir;
      if (nextIdx >= 0 && nextIdx < rooms.length) {
        [rooms[idx], rooms[nextIdx]] = [rooms[nextIdx], rooms[idx]];
        editor.draft.fields[key] = rooms;
        editor.dirty = true;
        renderScriptEditor(scriptKey);
      }
      return;
    }

    const roomDelBtn = target.closest("[data-room-del]");
    if (roomDelBtn && editor.draft) {
      const key = roomDelBtn.dataset.sfKey;
      const idx = Number(roomDelBtn.dataset.roomDel);
      const rooms = U.normalizeRoomListValue(editor.draft.fields[key]);
      rooms.splice(idx, 1);
      editor.draft.fields[key] = rooms;
      editor.dirty = true;
      renderScriptEditor(scriptKey);
      return;
    }

    const roomAddBtn = target.closest("[data-room-add]");
    if (roomAddBtn && editor.draft) {
      const key = roomAddBtn.dataset.roomAdd;
      const container = getScriptContainer(scriptKey);
      const sel = container.querySelector(`[data-room-select="${escAttr(key)}"]`);
      const inp = container.querySelector(`[data-room-input="${escAttr(key)}"]`);
      const val = (sel ? sel.value : (inp ? inp.value : "")).trim();
      if (!val) return;
      const rooms = U.normalizeRoomListValue(editor.draft.fields[key]);
      if (!rooms.includes(val)) rooms.push(val);
      editor.draft.fields[key] = rooms;
      editor.dirty = true;
      renderScriptEditor(scriptKey);
      return;
    }

    const navRow = target.closest("[data-open-task]");
    if (navRow) {
      const taskId = navRow.dataset.openTask;
      const task = (view.tasks || []).find((item) => String(item.id) === String(taskId));
      if (!task) return;
      editor.selectedTaskId = task.id;
      editor.draft = createTaskDetailDraft(task);
      editor.dirty = false;
      renderScriptEditor(scriptKey);
      window.scrollTo({ top: 0, behavior: "instant" });
    }
  }

  function handleScriptEditorChange(scriptKey, event) {
    const target = event.target;
    const editor = state.scriptEditors[scriptKey];
    const shadowSlot = state.shadow?.[scriptKey] || {};
    const view = shadowSlot.merged || {};

    if (target.matches("[data-script-profile]")) {
      const nextProfile = target.value;
      const body = {
        script: scriptKey,
        active_profile: nextProfile,
        base_revision: shadowSlot.revision || view.revision || undefined,
      };
      void submitScriptPatch(scriptKey, body);
      return;
    }

    if (!editor.draft) return;

    if (target.matches("[data-detail-enabled]")) {
      editor.draft.enabled = target.checked;
      editor.dirty = true;
      return;
    }

    if (target.matches("[data-detail-name]")) {
      editor.draft.name = target.value;
      editor.dirty = true;
      return;
    }

    if (target.matches("[data-plan-name]")) {
      const key = target.dataset.sfKey;
      const idx = Number(target.dataset.planName);
      if (editor.draft.fields[key]?.[idx]) {
        editor.draft.fields[key][idx].name = target.value;
        editor.dirty = true;
      }
      return;
    }

    if (target.matches("[data-plan-count]")) {
      const key = target.dataset.sfKey;
      const idx = Number(target.dataset.planCount);
      if (editor.draft.fields[key]?.[idx]) {
        editor.draft.fields[key][idx].count = Number(target.value) || 0;
        editor.dirty = true;
      }
      return;
    }

    const sfKey = target.dataset.sfKey;
    const sfControl = target.dataset.sfControl;
    if (!sfKey || !sfControl) return;

    if (sfControl === "switch") {
      editor.draft.fields[sfKey] = target.checked;
    } else if (sfControl === "number") {
      editor.draft.fields[sfKey] = target.value === "" ? 0 : Number(target.value);
    } else if (sfControl === "text") {
      editor.draft.fields[sfKey] = target.value;
    } else if (sfControl === "select") {
      const selectedOpt = target.options[target.selectedIndex];
      editor.draft.fields[sfKey] = selectedOpt?.dataset.valType === "number"
        ? Number(target.value)
        : target.value;
    } else if (sfControl === "checkbox") {
      const container = getScriptContainer(scriptKey);
      const inputs = container.querySelectorAll(`[data-sf-key="${escAttr(sfKey)}"][data-sf-control="checkbox"]`);
      const values = [];
      inputs.forEach((inp) => {
        inp.closest(".check-chip")?.classList.toggle("checked", inp.checked);
        if (inp.checked) {
          values.push(inp.dataset.valType === "number" ? Number(inp.value) : inp.value);
        }
      });
      editor.draft.fields[sfKey] = values;
    }
    editor.dirty = true;
  }

  async function handleScriptDetailSubmit(scriptKey, event) {
    if (!event.target.matches("[data-script-detail-form]")) return;
    event.preventDefault();
    const editor = state.scriptEditors[scriptKey];
    const shadowSlot = state.shadow?.[scriptKey] || {};
    const view = shadowSlot.merged || {};
    const task = (view.tasks || []).find((item) => String(item.id) === String(editor.selectedTaskId));
    if (!task || !editor.draft) return;

    const fieldsPatch = {};
    for (const field of task.fields || []) {
      if (field.readonly || field.control === "readonly") continue;
      const val = editor.draft.fields[field.key];
      if (field.control === "plan_list") {
        fieldsPatch[field.key] = U.serializePlanListValue(val);
      } else if (field.control === "stage_list") {
        fieldsPatch[field.key] = U.parseStageListValue(val);
      } else if (field.control === "room_list") {
        fieldsPatch[field.key] = U.normalizeRoomListValue(val);
      } else {
        fieldsPatch[field.key] = val;
      }
    }

    const effectiveName = (typeof fieldsPatch.Name === "string" && fieldsPatch.Name.trim())
      ? fieldsPatch.Name.trim()
      : editor.draft.name;

    const body = U.buildScriptTaskPatch(
      scriptKey,
      view.active_profile || "",
      { id: task.id, enabled: editor.draft.enabled, name: effectiveName },
      fieldsPatch,
      shadowSlot.revision || view.revision || "",
    );

    const saveBtn = event.target.querySelector("[data-script-save-btn]");
    const ok = await submitScriptPatch(scriptKey, body, saveBtn);
    if (ok) {
      editor.dirty = false;
      editor.selectedTaskId = null;
      editor.draft = null;
      renderScriptEditor(scriptKey);
    }
  }

  /* ==================== Tab 4: Updates (3 Targets + Grouped Notify Records) ==================== */

  function renderUpdatesTab() {
    const upd = state.updates || U.normalizeUpdatesResponse({});
    $("updatesCheckedAt").textContent = upd.checkedAt
      ? `检测于 ${U.formatShortDateTime(upd.checkedAt)}`
      : "未检测";

    const formatVersionDisplay = (cardKey, rawVer) => {
      if (cardKey === "maa_resource" && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(String(rawVer || ""))) {
        return U.formatShortDateTime(rawVer);
      }
      return rawVer;
    };

    $("updateCardsGrid").innerHTML = upd.cards.map((card) => {
      const remoteDisplay = formatVersionDisplay(card.target, card.remoteVersion);
      const localDisplay = formatVersionDisplay(card.target, card.localVersion);
      const ackBtnHtml = card.canAck
        ? `<button class="primary-button compact-btn" type="button" data-ack-target="${U.escapeHtml(card.target)}">标记已更新</button>`
        : "";
      const linkHtml = card.url
        ? `<a class="update-link" href="${U.escapeHtml(card.url)}" target="_blank" rel="noopener noreferrer">查看详情</a>`
        : "";
      const noteText = (card.resVersion && (!card.note || !card.note.includes(card.resVersion)))
        ? [card.note, `资源版本 ${card.resVersion}`].filter(Boolean).join(" · ")
        : card.note;
      const noteHtml = noteText
        ? `<div class="update-card-note">${U.escapeHtml(noteText)}</div>`
        : "";
      const localCls = card.localSynced ? "" : "is-pending";

      const cardStateCls = card.pendingMajor ? "is-major" : (card.hasUpdate ? "is-update" : "");

      return `<article class="update-card ${cardStateCls}">
        <div class="update-card-top">
          <strong>${U.escapeHtml(card.title)}</strong>
          <span class="status-badge ${U.escapeHtml(card.badgeClass)}">${U.escapeHtml(card.statusLabel)}</span>
        </div>
        <div class="version-grid">
          <div class="version-box">
            <span>线上最新</span>
            <strong>${U.escapeHtml(remoteDisplay)}</strong>
          </div>
          <div class="version-box">
            <span>PC 本地</span>
            <strong class="${localCls}">${U.escapeHtml(localDisplay)}</strong>
          </div>
        </div>
        ${noteHtml}
        <div class="update-card-footer">
          <span class="muted-tag">${card.checkedAt ? U.formatShortDateTime(card.checkedAt) : "—"}</span>
          <div class="update-card-actions">
            ${linkHtml}
            ${ackBtnHtml}
          </div>
        </div>
      </article>`;
    }).join("");

    const notifyEntries = U.parseNotifyLogEntries(upd.notifyLogTail);
    $("notifyLogCount").textContent = `${notifyEntries.length} 条`;
    $("notifyLogList").innerHTML = notifyEntries.length
      ? notifyEntries.map((entry) => {
          const catHtml = entry.category
            ? `<span class="log-source-tag">${U.escapeHtml(entry.category)}</span>`
            : "";
          const timeHtml = entry.timestamp
            ? `<span class="muted-tag">${U.escapeHtml(U.formatShortDateTime(entry.timestamp))}</span>`
            : "";
          const detailsHtml = entry.details.length
            ? `<div class="notify-entry-details">${entry.details.map((line) => `<div>${U.escapeHtml(line)}</div>`).join("")}</div>`
            : "";
          return `<article class="hairline-row notify-entry">
            <div class="notify-entry-head">
              <div class="notify-entry-meta">${catHtml}${timeHtml}</div>
              <strong class="notify-entry-title">${U.escapeHtml(entry.title)}</strong>
            </div>
            ${detailsHtml}
          </article>`;
        }).join("")
      : '<div class="empty-state">暂无记录</div>';
  }

  async function handleCheckUpdates() {
    await withButtonBusy($("checkUpdatesBtn"), "检查中…", async () => {
      try {
        const res = await apiRequest("/api/updates/check", {
          method: "POST",
          body: JSON.stringify({}),
        });
        if (res.data) {
          state.updates = U.normalizeUpdatesResponse(res.data);
          renderUpdatesTab();
          renderControlMajorBanner();
          renderNavBadges();
        }
        showToast(res.message || "版本检查完成");
        await fetchUpdates();
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  async function handleAckUpdate(target, btn) {
    await withButtonBusy(btn, "提交中…", async () => {
      try {
        const res = await apiRequest("/api/updates/ack", {
          method: "POST",
          body: JSON.stringify({ target }),
        });
        showToast(res.message || "已标记更新完成");
        await Promise.all([fetchDashboard(), fetchUpdates()]);
      } catch (error) {
        showToast(error.message, true);
      }
    });
  }

  /* ==================== Event Bindings ==================== */

  function triggerForegroundRefresh() {
    const now = Date.now();
    if (now - lastFocusRefreshMs < 800) return;
    lastFocusRefreshMs = now;
    if (poller && poller.isActive()) {
      void poller.triggerNow(true);
    }
  }

  function bindEvents() {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("refreshBtn").addEventListener("click", () => {
      if (poller) void poller.triggerNow(false);
      else void refreshCurrentTab(false);
    });

    $("authForm").addEventListener("submit", (event) => {
      event.preventDefault();
      setStoredToken($("tokenInput").value.trim());
      if (poller) void poller.start();
      else void refreshCurrentTab(false);
    });

    // Control tab
    $("jumpUpdatesBtn").addEventListener("click", () => switchTab("tabUpdates"));
    $("heroNetHint").addEventListener("click", () => {
      const wol = state.dashboard?.wol || state.config || {};
      if (!wol.mac) {
        switchTab("tabConfig");
        switchConfigView("autogame");
        $("networkProbeDetails").open = true;
      }
    });
    $("probeNowBtn").addEventListener("click", handleProbeNow);
    $("wakeAndRunBtn").addEventListener("click", () => handleWakeAndRun(null, $("wakeAndRunBtn")));
    $("wakeOnlyBtn").addEventListener("click", handleWakeOnly);

    $("runOrStopAllBtn").addEventListener("click", () => {
      const info = getCurrentDeviceInfo();
      if (info.isRunning) {
        void handleControlAction({ action: "stop_all" }, $("runOrStopAllBtn"), "停止中…");
      } else {
        void handleControlAction(
          {
            action: "run_all",
            completion_action: state.selectedPowerAction,
            completion_action_once: true,
            stop_processes: state.selectedStopProcesses,
            server_chan_enabled: state.selectedServerChanEnabled,
          },
          $("runOrStopAllBtn"),
          "启动中…",
        );
      }
    });

    $("cancelPowerBtn").addEventListener("click", () => {
      void handleControlAction({ action: "cancel_power" }, $("cancelPowerBtn"), "取消中…");
    });

    $("killProcessesBtn").addEventListener("click", (event) => {
      event.stopPropagation();
      const btn = $("killProcessesBtn");
      if (!killConfirmArmed) {
        killConfirmArmed = true;
        btn.classList.add("is-confirming");
        const labelEl = btn.querySelector(".btn-label") || btn;
        labelEl.textContent = "再点确认关闭";
        clearTimeout(killConfirmTimer);
        killConfirmTimer = setTimeout(disarmKillConfirm, 3500);
        return;
      }
      disarmKillConfirm();
      void handleControlAction({ action: "kill_processes" }, btn, "关闭中…");
    });

    $("captureScreenshotBtn").addEventListener("click", handleCaptureScreenshot);
    $("closeScreenshotBtn").addEventListener("click", closeScreenshotModal);
    $("retakeScreenshotBtn").addEventListener("click", handleCaptureScreenshot);
    $("screenshotModal").addEventListener("click", (event) => {
      if (event.target === $("screenshotModal")) closeScreenshotModal();
    });

    $("powerActionGroup").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-power-action]");
      if (!btn) return;
      state.selectedPowerAction = btn.dataset.powerAction;
      state.postRunUserTouched = true;
      renderPostRunControls();
    });

    $("toggleStopProcessesBtn").addEventListener("click", () => {
      state.selectedStopProcesses = !state.selectedStopProcesses;
      state.postRunUserTouched = true;
      renderPostRunControls();
    });

    $("toggleServerChanBtn").addEventListener("click", () => {
      state.selectedServerChanEnabled = !state.selectedServerChanEnabled;
      state.postRunUserTouched = true;
      renderPostRunControls();
    });

    $("taskCardsList").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-task-action]");
      if (!btn) return;
      const taskName = btn.dataset.taskName;
      const actionType = btn.dataset.taskAction;
      const info = getCurrentDeviceInfo();
      if (actionType === "stop") {
        void handleControlAction({ action: "stop_task", task_name: taskName }, btn, "停止中…");
      } else if (info.agentOnline) {
        void handleControlAction({ action: "run_task", task_name: taskName }, btn, "启动中…");
      } else {
        void handleWakeAndRun(taskName, btn);
      }
    });

    // Logs tab
    $("logsSegment").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-logs-view]");
      if (!btn) return;
      switchLogsView(btn.dataset.logsView);
    });

    $("logSourceFilter").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-log-source]");
      if (!btn) return;
      state.logSource = btn.dataset.logSource;
      document.querySelectorAll("#logSourceFilter .seg-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      void fetchLogs();
    });

    $("logLevelFilter").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-log-level]");
      if (!btn) return;
      state.logLevel = btn.dataset.logLevel;
      document.querySelectorAll("#logLevelFilter .seg-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      void fetchLogs();
    });

    $("pinLogsBtn").addEventListener("click", () => {
      state.pinLogsToBottom = !state.pinLogsToBottom;
      syncPinLogsButton();
      if (state.pinLogsToBottom) {
        const listEl = $("logsList");
        listEl.scrollTop = listEl.scrollHeight;
      }
    });

    $("logsList").addEventListener("scroll", () => {
      const listEl = $("logsList");
      const distFromBottom = listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight;
      if (distFromBottom > 32 && state.pinLogsToBottom) {
        state.pinLogsToBottom = false;
        syncPinLogsButton();
      } else if (distFromBottom <= 16 && !state.pinLogsToBottom) {
        state.pinLogsToBottom = true;
        syncPinLogsButton();
      }
    }, { passive: true });

    // Config tab segmented nav & sync discard
    $("discardPendingBtn").addEventListener("click", handleDiscardPending);
    $("configSegment").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-cfg-view]");
      if (!btn) return;
      switchConfigView(btn.dataset.cfgView);
    });

    // Autogame form
    $("autogameTasksEditor").addEventListener("click", (event) => {
      const expandBtn = event.target.closest("[data-expand-ag-task]");
      if (expandBtn) {
        const taskName = expandBtn.dataset.expandAgTask;
        if (state.expandedAgTasks.has(taskName)) state.expandedAgTasks.delete(taskName);
        else state.expandedAgTasks.add(taskName);
        renderAutogameTasksEditor();
        return;
      }
      const moveBtn = event.target.closest("[data-move-task]");
      if (!moveBtn || !state.autogameDraft) return;
      state.autogameDraft.task_order = U.moveItemInOrder(
        state.autogameDraft.task_order,
        moveBtn.dataset.moveTask,
        Number(moveBtn.dataset.moveDir),
      );
      state.autogameDirty = true;
      renderAutogameTasksEditor();
    });

    const handleAutogameTaskEdit = (event) => {
      if (!state.autogameDraft) return;
      const el = event.target;
      const enabledInput = el.closest("[data-ag-enabled]");
      if (enabledInput) {
        const name = enabledInput.dataset.agEnabled;
        if (state.autogameDraft.tasks[name]) {
          state.autogameDraft.tasks[name].enabled = enabledInput.checked;
          state.autogameDirty = true;
        }
      }
      const limitInput = el.closest("[data-ag-limit]");
      if (limitInput) {
        const name = limitInput.dataset.agLimit;
        if (state.autogameDraft.tasks[name]) {
          state.autogameDraft.tasks[name].daily_success_limit = Number(limitInput.value) || 1;
          state.autogameDirty = true;
        }
      }
      const delayInput = el.closest("[data-ag-delay]");
      if (delayInput) {
        const name = delayInput.dataset.agDelay;
        if (state.autogameDraft.tasks[name]) {
          state.autogameDraft.tasks[name].start_delay_seconds = Math.max(0, Number(delayInput.value) || 0);
          state.autogameDirty = true;
        }
      }
      const timeoutInput = el.closest("[data-ag-timeout]");
      if (timeoutInput) {
        const name = timeoutInput.dataset.agTimeout;
        if (state.autogameDraft.tasks[name]) {
          state.autogameDraft.tasks[name].failure_timeout_minutes = Math.max(1, Number(timeoutInput.value) || 15);
          state.autogameDirty = true;
        }
      }
      const pathInput = el.closest("[data-ag-script-path]");
      if (pathInput) {
        const name = pathInput.dataset.agScriptPath;
        if (state.autogameDraft.tasks[name]) {
          state.autogameDraft.tasks[name].script_path = pathInput.value;
          state.autogameDirty = true;
        }
      }
    };
    $("autogameTasksEditor").addEventListener("change", handleAutogameTaskEdit);
    $("autogameTasksEditor").addEventListener("input", handleAutogameTaskEdit);

    $("autogameForm").addEventListener("input", () => { state.autogameDirty = true; });
    $("autogameForm").addEventListener("change", () => { state.autogameDirty = true; });
    $("autogameForm").addEventListener("submit", handleSaveAutogameConfig);

    // Schedule plan form
    $("addScheduleTimeBtn").addEventListener("click", () => {
      const val = $("newScheduleTimeInput").value;
      const normalized = U.normalizeTimeEntry(val);
      if (!normalized) {
        showToast("请输入有效时间（HH:MM）", true);
        return;
      }
      state.scheduleTimesDraft = U.addUniqueTime(state.scheduleTimesDraft, normalized);
      state.schedulePlanDirty = true;
      renderScheduleTimesChips();
    });

    $("newScheduleTimeInput").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        $("addScheduleTimeBtn").click();
      }
    });

    $("scheduleTimesEditor").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-remove-time]");
      if (!btn) return;
      state.scheduleTimesDraft = U.removeTime(state.scheduleTimesDraft, btn.dataset.removeTime);
      state.schedulePlanDirty = true;
      renderScheduleTimesChips();
    });

    $("cfgScheduleMode").addEventListener("change", syncScheduleModeFields);
    $("cfgLeadMinutes").addEventListener("input", renderScheduleTimesChips);
    $("schedulePlanForm").addEventListener("input", () => { state.schedulePlanDirty = true; });
    $("schedulePlanForm").addEventListener("change", () => { state.schedulePlanDirty = true; });
    $("schedulePlanForm").addEventListener("submit", handleSaveSchedulePlan);

    // Network & probe form
    $("networkProbeForm").addEventListener("input", () => { state.networkProbeDirty = true; });
    $("networkProbeForm").addEventListener("change", () => { state.networkProbeDirty = true; });
    $("networkProbeForm").addEventListener("submit", handleSaveNetworkProbe);

    // Radar config form
    $("radarConfigForm").addEventListener("input", () => { state.radarDirty = true; });
    $("radarConfigForm").addEventListener("change", () => { state.radarDirty = true; });
    $("radarConfigForm").addEventListener("submit", handleSaveRadarConfig);

    // Shared MAA & MaaEnd Script Editors
    for (const scriptKey of ["maa", "maaend"]) {
      const container = getScriptContainer(scriptKey);
      container.addEventListener("click", (e) => handleScriptEditorClick(scriptKey, e));
      container.addEventListener("change", (e) => handleScriptEditorChange(scriptKey, e));
      container.addEventListener("input", (e) => {
        if (e.target.matches("[data-sf-control='text'], [data-sf-control='number'], [data-detail-name], [data-plan-name], [data-plan-count]")) {
          handleScriptEditorChange(scriptKey, e);
        }
      });
      container.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && e.target.matches("[data-stage-input]")) {
          e.preventDefault();
          const key = e.target.dataset.stageInput;
          container.querySelector(`[data-stage-add="${escAttr(key)}"]`)?.click();
          return;
        }
        if (e.key === "Enter" && e.target.matches("[data-room-input]")) {
          e.preventDefault();
          const key = e.target.dataset.roomInput;
          container.querySelector(`[data-room-add="${escAttr(key)}"]`)?.click();
          return;
        }
        if (e.target.closest("[data-quick-toggle]")) return;
        const navRow = e.target.closest("[data-open-task]");
        if (navRow && (e.key === "Enter" || e.key === " ")) {
          e.preventDefault();
          navRow.click();
        }
      });
      container.addEventListener("toggle", (e) => {
        const details = e.target;
        if (details && details.matches("[data-control-details]")) {
          state.scriptEditors[scriptKey].controlExpanded = Boolean(details.open);
        }
      }, true);
      container.addEventListener("submit", (e) => void handleScriptDetailSubmit(scriptKey, e));
    }

    // Updates tab
    $("checkUpdatesBtn").addEventListener("click", handleCheckUpdates);
    $("updateCardsGrid").addEventListener("click", (event) => {
      const ackBtn = event.target.closest("[data-ack-target]");
      if (!ackBtn) return;
      void handleAckUpdate(ackBtn.dataset.ackTarget, ackBtn);
    });

    document.addEventListener("click", (event) => {
      const tipBtn = event.target.closest(".tip-badge[data-tip]");
      if (tipBtn) {
        event.preventDefault();
        event.stopPropagation();
        toggleTipPopover(tipBtn);
        return;
      }
      if (activeTipBtn && !event.target.closest("#tipPopover")) {
        closeTipPopover();
      }
      if (killConfirmArmed && !event.target.closest("#killProcessesBtn")) {
        disarmKillConfirm();
      }
    });

    window.addEventListener("scroll", () => {
      if (activeTipBtn) closeTipPopover();
    }, { passive: true, capture: true });
    window.addEventListener("resize", () => {
      if (activeTipBtn) closeTipPopover();
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        if (activeTipBtn) closeTipPopover();
        if (state.screenshot.open) closeScreenshotModal();
      }
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) triggerForegroundRefresh();
    });
    window.addEventListener("focus", triggerForegroundRefresh);
    window.addEventListener("pageshow", triggerForegroundRefresh);
  }

  /* ==================== Bootstrap ==================== */

  async function init() {
    bindEvents();
    $("tokenInput").value = getStoredToken();
    poller = U.createSerialPoller(({ silent }) => refreshCurrentTab(silent), getPollIntervalMs);

    try {
      const health = await fetch("/api/health").then((res) => res.json());
      const authRequired = Boolean(health.auth_required ?? health.data?.auth_required);
      if (authRequired && !getStoredToken()) {
        $("authCard").classList.remove("hidden");
        return;
      }
    } catch {}

    await poller.start();
  }

  void init();
})();
