const stateLabels = {
  disabled: "已禁用",
  cooldown: "冷却中",
  pending: "等待执行",
  starting: "启动中",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  timed_out: "已超时",
};

const taskDisplayNames = {
  skyland_sign: "森空岛签到",
  maa: "MAA",
  maaend: "MaaEnd",
};

const taskIconSources = {
  skyland_sign: "assets/skland-task-icon.svg",
  maa: "assets/maa-logo.png",
  maaend: "assets/maaend-logo.png",
};

const previewState = {
  status: "idle",
  generated_at: new Date().toISOString(),
  config_revision: "preview",
  progress: { completed: 1, total: 3, percent: 33.3 },
  system: {
    log_level: "INFO",
    automation_start_delay_seconds: 10,
    completion_action_delay_seconds: 60,
    automation_timeout_minutes: 40,
    stop_processes_after_completion: true,
    completion_action: "hibernate",
    mute_during_automation: true,
    server_chan_enabled: false,
    server_chan_key_configured: true,
  },
  tasks: [
    {
      name: "skyland_sign",
      state: "completed",
      enabled: true,
      daily_success_count: 1,
      daily_success_limit: 1,
      daily_reset_at: null,
      start_delay_seconds: 0,
      script_path: "",
      requires_script: false,
      completion_description: "执行森空岛多账号签到并汇总结果。",
      waiting_for_completion: false,
      elapsed_seconds: 8.4,
      last_success_at: new Date(Date.now() - 3600000).toISOString(),
      last_error: null,
    },
    {
      name: "maa",
      state: "pending",
      enabled: true,
      daily_success_count: 0,
      daily_success_limit: 2,
      daily_reset_at: null,
      start_delay_seconds: 0,
      script_path: "D:\\game\\MAA\\MAA.exe",
      requires_script: true,
      completion_description: "启动 MAA，监听任务日志并等待脚本完成。",
      waiting_for_completion: false,
      elapsed_seconds: null,
      last_success_at: null,
      last_error: null,
    },
    {
      name: "maaend",
      state: "cooldown",
      enabled: true,
      daily_success_count: 2,
      daily_success_limit: 2,
      daily_reset_at: null,
      start_delay_seconds: 0,
      script_path: "D:\\game\\MaaEnd\\MaaEnd.exe",
      failure_timeout_minutes: 15,
      requires_script: true,
      completion_description: "启动 MaaEnd 并监听终末地任务日志。",
      waiting_for_completion: false,
      elapsed_seconds: null,
      last_success_at: new Date(Date.now() - 7200000).toISOString(),
      last_error: null,
    },
  ],
};

const previewLogs = [
  "2026-11-15 20:18:19.920 | INFO     | skyland_sign | 任务开始，任务类型：skyland_sign",
  "2026-11-15 20:18:20.120 | INFO     | skyland_sign | 多账号签到完成",
  "2026-11-15 20:17:41.980 | INFO     | maa | 任务开始，任务类型：maa",
  "2026-11-15 20:17:42.138 | INFO     | maa | 已进入运行中，等待任务完成",
  "2026-11-15 20:16:21.142 | DEBUG    | maaend | 当期成功次数已达上限，跳过执行",
];

const previewConfigOptions = [
  { path: "system.log_level", label: "日志级别", value: "INFO", type: "string" },
  { path: "system.automation_timeout_minutes", label: "自动化超时（分钟）", value: 40, type: "number" },
  { path: "system.automation_start_delay_seconds", label: "启动前等待（秒）", value: 10, type: "number" },
  { path: "system.task_execution_mode", label: "任务执行方式", value: "parallel", type: "string" },
  { path: "system.completion_action", label: "完成后动作", value: "hibernate", type: "string" },
  { path: "system.stop_processes_after_completion", label: "完成后停止进程", value: true, type: "boolean" },
  { path: "system.completion_action_delay_seconds", label: "完成后动作延时（秒）", value: 60, type: "number" },
  { path: "system.mute_during_automation", label: "运行时静音", value: true, type: "boolean" },
  { path: "system.server_chan_enabled", label: "Server 酱通知", value: false, type: "boolean" },
  { path: "system.server_chan_key", label: "Server 酱 Key", value: "********", type: "string", sensitive: true },
];

const previewScheduleConfig = {
  enabled: true,
  times: ["08:00"],
  program: "D:\\project\\autogame\\main.py",
  arguments: "-a -f -s",
  working_directory: "D:\\project\\autogame",
  wake_to_run: true,
  run_on_battery: true,
  execution_limit_hours: 2,
  multiple_instances: "IgnoreNew",
  config_overrides: [],
  current_config_options: previewConfigOptions,
  wol_sync: {
    enabled: false,
    url: "",
    lead_minutes: 5,
    token: "",
    token_configured: false,
  },
};

let currentState = null;
let currentTaskName = null;
let scheduledTimesCache = null;
let scheduledTimesPromise = null;
let previewMode = false;
let refreshTimer = null;
let batchRunActive = false;
let logsCleared = false;
let settingsDirty = false;
let taskConfigDirty = false;
let scheduleDirty = false;
const autosaveTimers = new Map();
const autosaveInFlight = new Map();
let systemEditVersion = 0;
let taskEditVersion = 0;
let scheduleEditVersion = 0;
let completionActionBeforeOnce = null;
const taskConfigOpenByName = {};
let taskLogHistory = {};
const lastRunScrollPositions = {};
const detailScrollPositions = {};
let currentConfigOptions = [];
let draggedTaskName = null;
let renderedTaskTableKey = null;
let renderedTaskDetailKey = null;
let taskDragPointerId = null;
let taskDragOriginY = 0;
let taskDragActive = false;
let renderedBatchButtonKey = null;

function hasDesktopApi() {
  return Boolean(window.pywebview?.api);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>\"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[char]));
}

function parseStatusDate(value) {
  if (!value) return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  const text = String(value).trim();
  const local = text.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2}(?:\.\d+)?)(.*)$/);
  const normalized = local
    ? `${local[1]}T${local[2]}${local[3] || "+08:00"}`
    : text;
  const date = new Date(normalized);
  return Number.isNaN(date.getTime()) ? null : date;
}

const beijingFormatter = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
});

function beijingDateParts(value = new Date()) {
  const date = value instanceof Date ? value : parseStatusDate(value);
  if (!date) return null;
  const parts = beijingFormatter.formatToParts(date);
  return Object.fromEntries(parts.filter((part) => part.type !== "literal").map((part) => [part.type, Number(part.value)]));
}

function beijingDayNumber(parts) {
  return Math.floor(Date.UTC(parts.year, parts.month - 1, parts.day) / 86400000);
}

function formatStatusDateTime(value) {
  const date = parseStatusDate(value);
  const parts = beijingDateParts(date);
  if (!parts) return "—";
  const now = beijingDateParts(new Date());
  const daysAgo = beijingDayNumber(now) - beijingDayNumber(parts);
  const clock = `${String(parts.hour).padStart(2, "0")}:${String(parts.minute).padStart(2, "0")}`;
  if (daysAgo === 0) return `今天 ${clock}`;
  if (daysAgo === 1) return `昨天 ${clock}`;
  if (daysAgo === 2) return `前天 ${clock}`;
  return `${parts.month}月${parts.day}日 ${clock}`;
}

function formatElapsedHours(value) {
  const date = parseStatusDate(value);
  if (!date) return "—";
  return `${Math.max(0, (Date.now() - date.getTime()) / 3600000).toFixed(1)} 小时`;
}

function taskTimeStatusClass(task, value, now = new Date()) {
  const timestamp = parseStatusDate(value);
  if (!timestamp) return "status-gray";
  const parts = beijingDateParts(timestamp);
  const nowParts = beijingDateParts(now);
  const daysAgo = beijingDayNumber(nowParts) - beijingDayNumber(parts);
  if (task.name === "skyland_sign") {
    if (daysAgo <= 0) return "status-green";
    if (daysAgo === 1) return "status-blue";
    if (daysAgo === 2) return "status-yellow";
    return "status-red";
  }
  if (now - timestamp < 12 * 3600000) return "status-green";
  const resets = daysAgo - Number(nowParts.hour < 4) + Number(parts.hour < 4);
  if (resets < 3) return "status-blue";
  if (resets < 5) return "status-yellow";
  return "status-red";
}

function taskStatusPresentation(task, now = new Date()) {
  const state = task.state || "pending";
  const limit = Number(task.daily_success_limit || 0);
  const count = Number(task.daily_success_count || 0);
  const quotaFull = limit > 0 && count >= limit;

  if (!task.enabled || state === "disabled") {
    return { label: "已禁用", className: "status-gray" };
  }
  if (["failed", "timed_out"].includes(state)) {
    return { label: stateLabels[state], className: "status-red" };
  }
  if (state === "starting") {
    return { label: stateLabels.starting, className: "status-yellow" };
  }
  if (state === "running") {
    return { label: stateLabels.running, className: "status-blue" };
  }
  if (quotaFull) {
    return { label: "已完成", className: "status-green" };
  }

  const ageClass = taskTimeStatusClass(task, task.last_success_at, now);
  if (ageClass === "status-green") return { label: "已运行", className: ageClass };
  return {
    label: "等待执行",
    className: ageClass === "status-gray" ? "status-blue" : ageClass,
  };
}

function taskStatusTooltip(task) {
  return "次数已满显示绿色“已完成”。次数未满时，最近成功时间为绿色显示“已运行”，蓝、黄、红均显示“等待执行”。没有成功记录时为蓝色。\n"
    + taskTimeTooltip(task, "最近成功时间")
    + "\n启动中黄色，运行中蓝色，失败或超时红色，已禁用灰色。";
}

function taskTimeTooltip(task, fieldLabel) {
  if (task.name === "skyland_sign") {
    return `${fieldLabel}按北京时间：今天绿、昨天蓝、前天黄、更早红。无记录为灰色。`;
  }
  return `${fieldLabel}距今不足 12 小时为绿，满 12 小时转蓝。自记录时间起，经过第 3 个北京 04:00 转黄，第 5 个转红。无记录为灰色。`;
}

function taskRunDetailsTooltip() {
  return "子任务开始或进行中为蓝色，成功为绿色，失败为红色，部分失败的阶段汇总为黄色，跳过或未执行为灰色。";
}

function subtaskStatusClass(message) {
  const text = String(message || "");
  if (/业务阶段完成.*(?:包含\s*[1-9]\d*\s*个子任务错误|子任务错误)/.test(text)) return "status-yellow";
  if (/^\[ERR\]|(?:任务出错|任务失败|运行失败)/.test(text)) return "status-red";
  if (/任务完成:|完成任务:|任务已全部完成/.test(text)) return "status-green";
  if (/任务开始:|已进入运行中|等待任务完成/.test(text)) return "status-blue";
  if (/跳过|未执行|次数已满/.test(text)) return "status-gray";
  return "";
}

function taskQuotaTooltip(task) {
  if (!task.daily_success_limit) return "";
  const reset = task.name === "skyland_sign" ? "北京时间 00:00" : "北京时间 04:00";
  return `每日成功次数；${reset} 刷新`;
}

function showToast(message, error = false) {
  const box = document.getElementById("toast");
  box.textContent = message;
  box.style.borderColor = error ? "#b66c67" : "#8d7769";
  box.classList.add("visible");
  setTimeout(() => box.classList.remove("visible"), 2600);
}

async function callDesktop(method, ...args) {
  if (!hasDesktopApi()) throw new Error("当前为预览模式，桌面通信接口尚未连接");
  const result = await window.pywebview.api[method](...args);
  if (!result?.ok) throw new Error(result?.error || "桌面操作失败");
  return result;
}

function taskDisplayName(name) {
  return taskDisplayNames[name] || name;
}

function renderTaskIcon(name) {
  const source = taskIconSources[name];
  if (!source) return `<span>${escapeHtml(String(name).slice(0, 1).toUpperCase())}</span>`;
  return `<img class="task-icon-image" src="${source}" alt="">`;
}

function renderHelpIcon(message, className = "inline-help") {
  return `<span class="${className}" tabindex="0" title="${escapeHtml(message)}" aria-label="${escapeHtml(message)}">?</span>`;
}

function renderStatusBadgeContent(task) {
  const status = taskStatusPresentation(task);
  const hint = taskStatusTooltip(task);
  return `${escapeHtml(status.label)}${renderHelpIcon(hint, "status-help")}`;
}

function renderStatusBadge(task) {
  const status = taskStatusPresentation(task);
  return `<span class="status-badge ${status.className}">${renderStatusBadgeContent(task)}</span>`;
}

function renderSummary() {
  const tasks = currentState?.tasks || [];
  const running = tasks.filter((task) => ["starting", "running"].includes(task.state)).length;
  if (currentState?.batch_running) batchRunActive = true;
  else if (running === 0 && currentState?.status !== "running") batchRunActive = false;
  renderBatchButton();
}

function renderBatchButton() {
  const button = document.getElementById("topRunButton");
  if (!button) return;
  const stopping = batchRunActive;
  const label = stopping ? "■ 全部停止" : "▶ 全部运行";
  button.classList.toggle("primary-button", !stopping);
  button.classList.toggle("stop-button", stopping);
  const hint = stopping
    ? "停止全部运行中的任务。"
    : "只启动次数未达标的任务";
  const renderKey = `${stopping}:${label}:${hint}`;
  if (renderedBatchButtonKey === renderKey) return;
  renderedBatchButtonKey = renderKey;
  button.innerHTML = `<span>${label}</span>${renderHelpIcon(hint)}`;
  button.querySelector(".inline-help")?.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
  });
  button.title = hint;
  button.setAttribute("aria-label", `${label}。${hint}`);
}

function renderTaskTable() {
  if (draggedTaskName) return;
  const body = document.getElementById("taskTable");
  const tasks = currentState?.tasks || [];
  const renderKey = JSON.stringify([
    currentTaskName,
    tasks.map((task) => [
      task.name,
      task.state,
      task.enabled,
      task.daily_success_count,
      task.daily_success_limit,
      task.last_success_at,
      taskStatusPresentation(task).label,
      taskStatusPresentation(task).className,
    ]),
  ]);
  if (renderKey === renderedTaskTableKey) return;
  renderedTaskTableKey = renderKey;
  body.innerHTML = tasks.map((task) => {
    const selected = task.name === currentTaskName ? "selected" : "";
    const dailyCount = task.daily_success_limit
      ? `<small class="task-daily-count ${task.daily_success_count >= task.daily_success_limit ? "status-green" : "status-yellow"}" title="${escapeHtml(taskQuotaTooltip(task))}">每日 ${task.daily_success_count}/${task.daily_success_limit} 次</small>`
      : "";
    return `<div class="task-item ${selected}" data-action="select" data-task="${escapeHtml(task.name)}" role="button" tabindex="0">
      <span class="task-drag-handle" title="拖动调整任务顺序" aria-hidden="true">⠿</span>
      <div class="task-item-main">
        <span class="task-icon">${renderTaskIcon(task.name)}</span>
        <div class="task-item-copy"><strong>${escapeHtml(taskDisplayName(task.name))}</strong>${dailyCount}</div>
      </div>
      <div class="task-item-side">
        ${renderStatusBadge(task)}
      </div>
    </div>`;
  }).join("") || `<div class="detail-empty">暂无任务</div>`;
}

async function persistTaskOrder(order) {
  if (previewMode) {
    showToast("预览模式不会保存任务顺序");
    renderTaskTable();
    return;
  }
  try {
    const result = await callDesktop("update_task_order", order, currentState?.config_revision);
    currentState = { ...currentState, ...result.data };
    renderAll();
    showToast("任务顺序已保存");
  } catch (error) {
    showToast(error.message, true);
    await refreshStatus();
  }
}

function renderScriptForm(task) {
  if (!task.requires_script) {
    return "";
  }
  return `<div class="detail-field"><label>脚本 exe 路径</label><input id="scriptPath" value="${escapeHtml(task.script_path)}"></div>`;
}

function renderSkylandAccountForm(task) {
  if (task.name !== "skyland_sign") return "";
  return `<div class="detail-field"><label>森空岛手机号</label><input id="skylandPhone" inputmode="tel" value="${escapeHtml(task.account_phone || "")}"></div>
    <div class="detail-field"><label>森空岛密码</label><input id="skylandPassword" type="password" autocomplete="new-password" placeholder="${task.account_password_configured ? "已配置" : ""}"></div>`;
}

function renderDailyQuotaForm(task) {
  if (!["maa", "maaend"].includes(task.name)) return "";
  const hint = "只有成功完成才计入每日次数；失败或超时不计数。";
  return `<div class="detail-field"><label for="taskDailyLimit">每日次数 ${renderHelpIcon(hint, "field-help")}</label><input id="taskDailyLimit" type="number" min="1" step="1" value="${task.daily_success_limit ?? 2}"></div>`;
}

function renderStartDelayForm(task) {
  const help = "并行模式按任务顺序累计偏移，以整批开始时间为基准；串行模式等上一个任务完成后再计时。批次首个可运行任务立即启动。";
  return `<div class="detail-field"><label for="taskStartDelay">距上一个任务延迟（秒） <span class="field-help" tabindex="0" title="${help}" aria-label="启动延迟说明">?</span></label><input id="taskStartDelay" type="number" min="0" max="86400" step="1" value="${task.start_delay_seconds ?? 0}"></div>`;
}

function renderTaskDetails() {
  if (taskConfigDirty) return;
  const content = document.getElementById("detailContent");
  if (content.dataset.taskName) {
    detailScrollPositions[content.dataset.taskName] = content.scrollTop;
  }
  const previousLastRun = document.getElementById("lastRunContent");
  if (previousLastRun) saveLastRunScroll(previousLastRun);
  const task = (currentState?.tasks || []).find((item) => item.name === currentTaskName);
  const title = document.getElementById("detailTitle");
  if (!task) {
    renderedTaskDetailKey = null;
    title.textContent = "";
    document.getElementById("detailStatus").hidden = true;
    content.className = "detail-content detail-empty";
    content.dataset.taskName = "";
    content.textContent = "";
    return;
  }

  title.textContent = taskDisplayName(task.name);
  const isRunning = ["starting", "running"].includes(task.state);
  const intervalText = formatElapsedHours(task.last_success_at);
  const intervalClass = taskTimeStatusClass(task, task.last_success_at);
  const lastSuccessText = formatStatusDateTime(task.last_success_at);
  const lastSuccessClass = taskTimeStatusClass(task, task.last_success_at);
  const latestRun = latestTaskRun(task.name);
  const lastRunTimestamp = latestRun?.startedAt?.timestamp || task.started_at || task.finished_at;
  const lastRunTime = formatStatusDateTime(lastRunTimestamp);
  const lastRunClass = taskTimeStatusClass(task, lastRunTimestamp);
  const detailKey = JSON.stringify([
    task.name, task.state, task.enabled, task.daily_success_count, task.daily_success_limit,
    task.start_delay_seconds, task.script_path, task.requires_script, task.failure_timeout_minutes,
    task.account_phone, task.account_password_configured, task.last_success_at,
    task.started_at, task.finished_at, task.completion_description,
  ]);
  const sameDetail = content.dataset.taskName === task.name && detailKey === renderedTaskDetailKey;
  if (sameDetail) {
    const interval = content.querySelector('[data-status-value="interval"]');
    const lastSuccess = content.querySelector('[data-status-value="last-success"]');
    if (interval) {
      interval.textContent = intervalText;
      interval.className = `status-value ${intervalClass}`;
    }
    if (lastSuccess) {
      lastSuccess.textContent = lastSuccessText;
      lastSuccess.className = `status-value ${lastSuccessClass}`;
    }
    const lastRun = content.querySelector("#lastRunTime");
    if (lastRun) {
      const latestRun = latestTaskRun(task.name);
      const timestamp = latestRun?.startedAt?.timestamp || task.started_at || task.finished_at;
      lastRun.textContent = formatStatusDateTime(timestamp);
      lastRun.className = `status-value ${taskTimeStatusClass(task, timestamp)}`;
    }
    const status = document.getElementById("detailStatus");
    const presentation = taskStatusPresentation(task);
    status.className = `status-badge ${presentation.className}`;
    status.innerHTML = renderStatusBadgeContent(task);
    return;
  }
  const status = document.getElementById("detailStatus");
  status.className = `status-badge ${taskStatusPresentation(task).className}`;
  status.innerHTML = renderStatusBadgeContent(task);
  status.hidden = false;
  renderedTaskDetailKey = detailKey;
  content.className = "detail-content";
  content.dataset.taskName = task.name;
  const configWasOpen = taskConfigOpenByName[task.name] === true;
  content.innerHTML = `<div class="task-overview-stats">
      <div class="overview-stat"><span>执行间隔 ${renderHelpIcon(taskTimeTooltip(task, "执行间隔"), "field-help")}</span><strong data-status-value="interval" class="status-value ${intervalClass}">${escapeHtml(intervalText)}</strong></div>
      <div class="overview-stat"><span>最近成功运行时间 ${renderHelpIcon(taskTimeTooltip(task, "最近成功运行时间"), "field-help")}</span><strong data-status-value="last-success" class="status-value ${lastSuccessClass}">${escapeHtml(lastSuccessText)}</strong></div>
      <div class="overview-stat"><span>最后运行时间 ${renderHelpIcon(taskTimeTooltip(task, "最后运行时间"), "field-help")}</span><strong id="lastRunTime" class="status-value ${lastRunClass}">${escapeHtml(lastRunTime)}</strong></div>
    </div>
    <details class="config-section">
      <summary><span>任务配置</span></summary>
      <div class="config-section-body">
        <div class="detail-field"><label>是否启用</label><select id="taskEnabled"><option value="true" ${task.enabled ? "selected" : ""}>启用</option><option value="false" ${!task.enabled ? "selected" : ""}>禁用</option></select></div>
        ${renderDailyQuotaForm(task)}
        ${renderStartDelayForm(task)}
        ${renderScriptForm(task)}
        ${renderSkylandAccountForm(task)}
      </div>
    </details>
    <section class="last-run-section"><h3>最后运行情况 ${renderHelpIcon(taskRunDetailsTooltip(), "field-help")}</h3><div id="lastRunContent" data-task-name="${escapeHtml(task.name)}" class="last-run-content">${renderLatestTaskRun(task.name)}</div></section>
    <div class="detail-actions"><div class="detail-run-actions"><button class="secondary-button" id="detailRun" title="${isRunning ? "暂停当前任务" : "无论次数是否达标均启动"}"><span>${isRunning ? "⏸ 暂停" : "▶ 运行"}</span>${isRunning ? "" : renderHelpIcon("无论次数是否达标均启动")}</button></div></div>`;
  content.scrollTop = detailScrollPositions[task.name] || 0;
  const lastRunContent = document.getElementById("lastRunContent");
  restoreLastRunScroll(lastRunContent, task.name);
  lastRunContent.addEventListener("scroll", () => saveLastRunScroll(lastRunContent), { passive: true });
  const configSection = content.querySelector(".config-section");
  if (configSection) {
    configSection.open = configWasOpen;
    configSection.addEventListener("toggle", () => {
      taskConfigOpenByName[task.name] = configSection.open;
    });
  }
  const detailRunButton = document.getElementById("detailRun");
  detailRunButton.title = isRunning
    ? "暂停当前任务"
    : "无论次数是否达标均启动";
  detailRunButton.querySelector(".inline-help")?.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
  });
  detailRunButton.onclick = () => (isRunning ? stopTask(task.name) : runTask(task.name, true));
  content.querySelectorAll(".config-section input, .config-section select").forEach((field) => {
    field.addEventListener("input", () => queueAutosave("task", saveTask));
    field.addEventListener("change", () => queueAutosave("task", saveTask, 0));
  });
}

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
  button.title = "显示 Server 酱 Key";
  button.setAttribute("aria-label", button.title);
  button.innerHTML = `<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 12s3.2-5 9.5-5 9.5 5 9.5 5-3.2 5-9.5 5-9.5-5-9.5-5Z"></path><circle cx="12" cy="12" r="2.2"></circle></svg>`;
}

function renderSystemConfig() {
  const system = currentState?.system;
  if (!system) return;
  if (settingsDirty) return;
  document.getElementById("systemLogLevel").value = system.log_level;
  document.getElementById("systemTimeout").value = system.automation_timeout_minutes;
  document.getElementById("systemStartDelay").value = system.automation_start_delay_seconds;
  document.getElementById("systemTaskExecutionMode").value = system.task_execution_mode || "parallel";
  document.getElementById("systemStopProcessesAfterCompletion").checked = Boolean(
    system.stop_processes_after_completion ?? true,
  );
  if (!document.getElementById("completionActionOnce").checked) {
    document.getElementById("systemCompletionAction").value = system.completion_action;
  }
  document.getElementById("systemDelay").value = system.completion_action_delay_seconds;
  document.getElementById("systemMuteDuringAutomation").checked = system.mute_during_automation;
  document.getElementById("systemServerChanEnabled").checked = system.server_chan_enabled;
  document.getElementById("systemSendKey").placeholder = system.server_chan_key_configured ? "已配置，留空保持原值" : "未配置";
  resetServerKeyField(system.server_chan_key_configured);
}

function renderAll() {
  renderSummary();
  renderTaskTable();
  renderTaskDetails();
  renderSystemConfig();
}

function setActivePage(page) {
  document.querySelector(".app-shell").dataset.activePage = page;
  document.querySelectorAll("[data-page-panel]").forEach((panel) => panel.classList.toggle("hidden", panel.dataset.pagePanel !== page));
  document.querySelectorAll(".nav-item").forEach((button) => button.classList.toggle("active", button.dataset.page === page));
  const taskPage = page === "tasks";
  if (page === "schedule") void loadScheduleTimes();
  if (page === "config") renderSystemConfig();
}

function applyPreviewState() {
  previewMode = true;
  currentState = previewState;
  currentTaskName = currentTaskName || "maa";
  document.getElementById("connectionText").textContent = "预览模式";
  if (!logsCleared) renderLogs([]);
  renderAll();
  updateTaskRecentLogs(previewLogs);
}

async function refreshStatus() {
  if (!hasDesktopApi()) {
    applyPreviewState();
    return;
  }
  try {
    currentState = (await callDesktop("get_status")).data;
    previewMode = false;
    document.getElementById("connectionText").textContent = "已连接";
    if (!currentTaskName || !currentState.tasks.some((task) => task.name === currentTaskName)) {
      currentTaskName = currentState.tasks[0]?.name || null;
    }
    renderAll();
    await loadLogs();
  } catch (error) {
    document.getElementById("connectionText").textContent = "连接失败";
  }
}

async function runTask(taskName, force) {
  if (previewMode) {
    showToast("预览模式不会真正运行任务");
    logsCleared = false;
    renderLogs(previewLogs);
    return;
  }
  try {
    const result = await callDesktop("run_task", taskName, force);
    showToast(result.message || "操作已提交");
    logsCleared = false;
    await loadLogs();
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

async function stopTask(taskName) {
  if (previewMode) {
    showToast("预览模式不会真正停止任务");
    logsCleared = false;
    renderLogs(previewLogs);
    return;
  }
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
  if (previewMode) {
    batchRunActive = false;
    renderBatchButton();
    showToast("预览模式不会真正运行任务");
    logsCleared = false;
    renderLogs(previewLogs);
    return;
  }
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
    const completionAction = document.getElementById("systemCompletionAction").value;
    const result = await callDesktop("run_all_tasks", completionAction);
    if (!result.accepted) {
      batchRunActive = false;
      renderBatchButton();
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
  if (previewMode) {
    showToast("预览模式不会真正停止任务");
    logsCleared = false;
    renderLogs(previewLogs);
    return;
  }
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
  if (previewMode) {
    showToast("预览模式不会停止目标进程");
    return;
  }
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

async function saveTask() {
  const editVersion = taskEditVersion;
  const task = (currentState?.tasks || []).find((item) => item.name === currentTaskName);
  if (!task || previewMode) {
    if (previewMode) showToast("预览模式不会保存配置");
    return;
  }
  const patch = {
    enabled: document.getElementById("taskEnabled").value === "true",
    start_delay_seconds: Number(document.getElementById("taskStartDelay").value),
    config_revision: currentState.config_revision,
  };
  if (["maa", "maaend"].includes(task.name)) {
    patch.daily_success_limit = Number(document.getElementById("taskDailyLimit").value);
  }
  if (task.requires_script) patch.script_path = document.getElementById("scriptPath").value.trim();
  if (task.name === "skyland_sign") {
    const account = { phone: document.getElementById("skylandPhone").value.trim() };
    const password = document.getElementById("skylandPassword").value;
    if (password) account.password = password;
    patch.account = account;
  }
  try {
    await callDesktop("update_task_config", task.name, patch);
    showToast("任务配置已自动更新");
    if (editVersion === taskEditVersion) taskConfigDirty = false;
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

async function saveSystemConfig() {
  const editVersion = systemEditVersion;
  if (previewMode) {
    showToast("预览模式不会保存配置");
    return;
  }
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
  if (document.getElementById("completionActionOnce").checked) delete patch.completion_action;
  if (sendKey && document.getElementById("systemSendKey").dataset.masked !== "true") {
    patch.server_chan_key = sendKey;
  }
  try {
    const result = await callDesktop("update_system_config", patch);
    showToast("设置已自动保存");
    if (editVersion === systemEditVersion) settingsDirty = false;
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

function addScheduleTimeRow(value = "08:00") {
  const row = document.createElement("div");
  row.className = "schedule-time-row";
  row.innerHTML = `<input type="time" value="${escapeHtml(value)}" aria-label="每日运行时间"><button class="icon-button" type="button" aria-label="删除时间">×</button>`;
  row.querySelector("button").onclick = () => row.remove();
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
  slot.innerHTML = `<input type="${inputType}" aria-label="参数" data-value-type="${escapeHtml(option.type)}" value="${escapeHtml(shownValue)}" placeholder="${placeholder}" ${option.type === "number" ? "step=\"any\"" : ""}>`;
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
  row.innerHTML = `<select data-role="config" aria-label="配置项"></select><div class="schedule-override-value"></div><button class="schedule-override-remove" type="button" aria-label="移除配置项">×</button>`;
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
  if (previewMode) {
    renderScheduleConfig(previewScheduleConfig);
    return;
  }
  if (scheduledTimesCache) { renderScheduleConfig(scheduledTimesCache); return; }
  container.innerHTML = '<div class="schedule-loading"><span class="loading-spinner"></span></div>';
  try {
    scheduledTimesPromise ||= callDesktop("get_schedule_config").then((result) => (scheduledTimesCache = result.data || null));
    const config = await scheduledTimesPromise;
    if (!config) throw new Error("读取计划任务失败，请重新进入此页面");
    renderScheduleConfig(config);
  } catch (error) {
    container.replaceChildren();
    showToast(error.message, true);
  }
}

function readScheduleWolConfig() {
  const tokenInput = document.getElementById("scheduleWolToken");
  const rawLead = document.getElementById("scheduleWolLeadMinutes").value;
  const leadMinutes = rawLead === "" ? 5 : Number(rawLead);
  const wol = {
    enabled: document.getElementById("scheduleWolEnabled").checked,
    url: document.getElementById("scheduleWolUrl").value.trim(),
    lead_minutes: leadMinutes,
  };
  if (tokenInput.dataset.secretMasked === "true") {
    wol.token = "********";
  } else {
    wol.token = tokenInput.value.trim();
  }
  return wol;
}

function renderScheduleConfig(config) {
  const container = document.getElementById("scheduleTimes");
  container.replaceChildren();
  (config.times?.length ? config.times : ["08:00"]).forEach(addScheduleTimeRow);
  document.getElementById("scheduleEnabled").checked = Boolean(config.enabled);
  document.getElementById("scheduleProgram").value = config.program || "";
  document.getElementById("scheduleArguments").value = config.arguments || "";
  document.getElementById("scheduleWorkingDirectory").value = config.working_directory || "";
  document.getElementById("scheduleWakeToRun").checked = Boolean(config.wake_to_run);
  document.getElementById("scheduleRunOnBattery").checked = Boolean(config.run_on_battery);
  document.getElementById("scheduleLimitHours").value = config.execution_limit_hours || 2;
  document.getElementById("scheduleMultipleInstances").value = config.multiple_instances || "IgnoreNew";
  const wol = config.wol_sync || {};
  document.getElementById("scheduleWolEnabled").checked = Boolean(wol.enabled);
  document.getElementById("scheduleWolUrl").value = wol.url || "";
  document.getElementById("scheduleWolLeadMinutes").value = wol.lead_minutes ?? 5;
  const wolToken = document.getElementById("scheduleWolToken");
  const hasToken = Boolean(wol.token_configured || wol.token === "********");
  wolToken.value = hasToken ? "********" : (wol.token || "");
  wolToken.dataset.secretMasked = String(hasToken);
  wolToken.placeholder = hasToken ? "已配置" : "可选";
  currentConfigOptions = config.current_config_options || previewConfigOptions;
  document.getElementById("scheduleOverrideList").replaceChildren();
  (config.config_overrides || []).forEach(addScheduleOverrideRow);
  refreshOverrideOptionAvailability();
}

function collectSchedulePayload() {
  return {
    times: [...document.querySelectorAll("#scheduleTimes input[type='time']")].map((input) => input.value),
    enabled: document.getElementById("scheduleEnabled").checked,
    program: document.getElementById("scheduleProgram").value.trim(),
    arguments: document.getElementById("scheduleArguments").value,
    working_directory: document.getElementById("scheduleWorkingDirectory").value.trim(),
    wake_to_run: document.getElementById("scheduleWakeToRun").checked,
    run_on_battery: document.getElementById("scheduleRunOnBattery").checked,
    execution_limit_hours: Number(document.getElementById("scheduleLimitHours").value),
    multiple_instances: document.getElementById("scheduleMultipleInstances").value,
    config_overrides: readScheduleOverrides(),
    wol_sync: readScheduleWolConfig(),
  };
}

async function saveScheduleTimes() {
  const editVersion = scheduleEditVersion;
  if (previewMode) {
    showToast("预览模式不会写入 Windows 定时任务");
    return;
  }
  const config = collectSchedulePayload();
  try {
    const result = await callDesktop("update_schedule_config", config);
    scheduledTimesCache = result.data || config;
    scheduledTimesPromise = Promise.resolve(scheduledTimesCache);
    if (editVersion === scheduleEditVersion) scheduleDirty = false;
    const wolResult = result.data?.wol_sync_result;
    if (wolResult?.error) {
      showToast(result.message || `计划安排已更新，但 WOL 同步失败：${wolResult.error}`, true);
    } else if (wolResult?.synced) {
      showToast(result.message || "计划安排已更新并同步至 NAS WOL");
    } else {
      showToast("计划安排已自动更新");
    }
  } catch (error) { showToast(error.message, true); }
}

async function syncWolNow() {
  if (previewMode) {
    showToast("预览模式不会连接 NAS WOL 服务");
    return;
  }
  const button = document.getElementById("syncWolButton");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const payload = collectSchedulePayload();
    const result = await callDesktop("sync_wol_schedule", payload);
    showToast(result.message || "已同步到 NAS WOL 服务");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function reloadConfig() {
  if (previewMode) {
    showToast("预览模式没有可重新加载的配置");
    return;
  }
  try { await callDesktop("reload_config"); showToast("配置已重新加载"); await refreshStatus(); }
  catch (error) { showToast(error.message, true); }
}

function parseLogLine(line) {
  const match = String(line).match(/^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\s*\|\s*([A-Za-z]+)\s*\|\s*([^|]+?)\s*\|\s*(.*)$/);
  if (!match) return { time: "", timestamp: "", level: "INFO", component: "", message: String(line) };
  return { time: match[1].slice(11,19), timestamp:match[1], level: match[2].toUpperCase(), component: match[3].trim(), message: match[4] };
}

function renderLogs(lines) {
  const content = document.getElementById("logsContent");
  const entries = (lines || []).map(parseLogLine);
  content.innerHTML = entries.map((entry) => {
    const levelClass = `log-${entry.level.toLowerCase().replace(/[^a-z]/g, "")}`;
    return `<div class="log-line ${levelClass}"><time class="log-time">${escapeHtml(entry.time)}</time><span class="log-message"><span class="log-component">${escapeHtml(entry.component)}</span>${escapeHtml(entry.message)}</span></div>`;
  }).join("");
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
    ? { startedAt:lastStart >= 0 ? entries[lastStart] : runEntries.at(-1), finalEntry:runEntries.at(-1), entries:runEntries }
    : null;
}

function renderLatestTaskRun(taskName) {
  const run = latestTaskRun(taskName);
  if (!run) return '<div class="last-run-empty">—</div>';
  return run.entries.map((entry) => {
    const levelClass = `log-${entry.level.toLowerCase().replace(/[^a-z]/g, "")}`;
    const statusClass = subtaskStatusClass(entry.message);
    return `<div class="last-run-entry"><time>${escapeHtml(entry.time)}</time><span class="log-message ${levelClass} subtask-status ${statusClass}" title="${escapeHtml(entry.message)}">${escapeHtml(entry.message)}</span></div>`;
  }).join("");
}

function saveLastRunScroll(element) {
  const taskName = element?.dataset.taskName;
  if (!taskName) return;
  lastRunScrollPositions[taskName] = {
    top: element.scrollTop,
    stickToBottom: element.scrollHeight - element.clientHeight - element.scrollTop <= 4,
  };
}

function restoreLastRunScroll(element, taskName) {
  if (!element) return;
  const position = lastRunScrollPositions[taskName];
  if (!position) return;
  element.scrollTop = position.stickToBottom ? element.scrollHeight : position.top;
}

async function loadLogs() {
  if (previewMode || !hasDesktopApi()) {
    updateTaskRecentLogs(previewLogs);
    if (!logsCleared) renderLogs(previewLogs);
    return;
  }
  try {
    const [sessionResult, historyResult] = await Promise.all([
      callDesktop("get_recent_logs", 100),
      callDesktop("get_recent_task_logs"),
    ]);
    updateTaskRecentLogs(historyResult.data || []);
    if (!logsCleared) renderLogs(sessionResult.data || []);
  } catch (error) { showToast(error.message, true); }
}

function updateTaskRecentLogs(lines) {
  const history = {};
  for (const line of lines || []) {
    const entry = parseLogLine(line);
    if (currentState?.tasks?.some((task) => task.name === entry.component)) {
      (history[entry.component] ||= []).push(entry);
    }
  }
  taskLogHistory = history;
  renderTaskTable();
  const currentTask = currentState?.tasks?.find((task) => task.name === currentTaskName);
  const lastRunTime = document.getElementById("lastRunTime");
  if (lastRunTime) {
    const latestRun = latestTaskRun(currentTaskName);
    const timestamp = latestRun?.startedAt?.timestamp || currentTask?.started_at || currentTask?.finished_at;
    lastRunTime.textContent = formatStatusDateTime(timestamp);
    lastRunTime.className = `status-value ${taskTimeStatusClass(currentTask, timestamp)}`;
  }
  const lastRunContent = document.getElementById("lastRunContent");
  if (lastRunContent) {
    saveLastRunScroll(lastRunContent);
    const updatedContent = renderLatestTaskRun(currentTaskName);
    if (lastRunContent.innerHTML !== updatedContent) {
      lastRunContent.innerHTML = updatedContent;
      restoreLastRunScroll(lastRunContent, currentTaskName);
    }
  }
}

function clearLogs() {
  logsCleared = true;
  document.getElementById("logsContent").replaceChildren();
}

async function openLogsFolder() {
  if (previewMode) {
    showToast("预览模式无法打开日志文件夹");
    return;
  }
  try {
    const result = await callDesktop("open_logs_folder");
    showToast(result.message || "日志文件夹已打开");
  } catch (error) { showToast(error.message, true); }
}

function setSettingsOpen(open) {
  setActivePage(open ? "config" : "tasks");
}

async function toggleServerKeyVisibility() {
  const input = document.getElementById("systemSendKey");
  const button = document.getElementById("toggleServerKey");
  if (!input || !button) return;
  settingsDirty = true;
  if (input.type === "password") {
    if (input.dataset.masked === "true" || !input.value) {
      try {
        const key = previewMode ? "SCT-preview-key" : (await callDesktop("get_server_chan_key")).data?.key || "";
        input.value = key;
        input.dataset.masked = "false";
        input.dataset.keyLoaded = "true";
      } catch (error) {
        showToast(error.message, true);
        return;
      }
    }
    input.type = "text";
    button.title = "隐藏 Server 酱 Key";
    button.setAttribute("aria-label", button.title);
    button.innerHTML = `<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m4 4 16 16"></path><path d="M10.6 6.2A10.8 10.8 0 0 1 12 6c6.3 0 9.5 6 9.5 6a17 17 0 0 1-3 3.8M6.3 6.4C3.8 8 2.5 12 2.5 12a17 17 0 0 0 5.2 4.8A10.5 10.5 0 0 0 12 18c1.1 0 2.1-.2 3-.5"></path><path d="M9.8 9.8a3 3 0 0 0 4.4 4.4"></path></svg>`;
    return;
  }
  input.type = "password";
  button.title = "显示 Server 酱 Key";
  button.setAttribute("aria-label", button.title);
  button.innerHTML = `<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 12s3.2-5 9.5-5 9.5 5 9.5 5-3.2 5-9.5 5-9.5-5-9.5-5Z"></path><circle cx="12" cy="12" r="2.2"></circle></svg>`;
}

async function runWindowAction(method) {
  if (previewMode) {
    showToast("预览模式无法控制窗口");
    return;
  }
  try {
    return await callDesktop(method);
  } catch (error) {
    showToast(error.message, true);
    return null;
  }
}

let resizeState = null;

let paneResizeState = null;

function clamp(value, minimum, maximum) {
  return Math.min(Math.max(value, minimum), maximum);
}

function paneResizeHost(pane) {
  return pane === "sidebar" ? document.querySelector(".app-shell") : document.querySelector(".workspace");
}

function paneResizeBounds(state) {
  const rect = state.host.getBoundingClientRect();
  const styles = getComputedStyle(state.host);
  const paddingLeft = Number.parseFloat(styles.paddingLeft) || 0;
  const paddingRight = Number.parseFloat(styles.paddingRight) || 0;
  const contentWidth = rect.width - paddingLeft - paddingRight;
  if (state.pane === "sidebar") {
    const minimum = 220;
    const maximum = Math.max(minimum, rect.width - 8 - 390 - 8 - 270 - 46);
    return { minimum, maximum };
  }
  const minimum = 270;
  const maximum = Math.max(minimum, contentWidth - 390 - 8);
  return { minimum, maximum };
}

function applyPaneResize(state, event) {
  const rect = state.host.getBoundingClientRect();
  const styles = getComputedStyle(state.host);
  const paddingRight = Number.parseFloat(styles.paddingRight) || 0;
  const bounds = paneResizeBounds(state);
  if (state.pane === "sidebar") {
    const width = clamp(event.clientX - rect.left, bounds.minimum, bounds.maximum);
    document.querySelector(".app-shell").style.setProperty("--sidebar-width", `${Math.round(width)}px`);
    return;
  }
  const width = clamp(rect.right - paddingRight - event.clientX, bounds.minimum, bounds.maximum);
  document.querySelector(".workspace").style.setProperty("--logs-width", `${Math.round(width)}px`);
}

function beginPaneResize(event) {
  if (event.button !== 0) return;
  const pane = event.currentTarget.dataset.paneResizer;
  const host = paneResizeHost(pane);
  if (!host) return;
  event.preventDefault();
  event.stopPropagation();
  paneResizeState = { pane, host, pointerId: event.pointerId };
  document.body.classList.add("is-pane-resizing");
  window.addEventListener("pointermove", updatePaneResize);
  window.addEventListener("pointerup", endPaneResize, { once: true });
  window.addEventListener("pointercancel", endPaneResize, { once: true });
  event.currentTarget.setPointerCapture?.(event.pointerId);
}

function updatePaneResize(event) {
  if (!paneResizeState) return;
  event.preventDefault();
  applyPaneResize(paneResizeState, event);
}

function endPaneResize(event) {
  if (!paneResizeState) return;
  event.preventDefault();
  if (event.type === "pointerup") applyPaneResize(paneResizeState, event);
  window.removeEventListener("pointermove", updatePaneResize);
  document.body.classList.remove("is-pane-resizing");
  paneResizeState = null;
}

function handlePaneResizeKeydown(event) {
  if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
  const pane = event.currentTarget.dataset.paneResizer;
  const host = paneResizeHost(pane);
  if (!host) return;
  const bounds = paneResizeBounds({ pane, host });
  const property = pane === "sidebar" ? "--sidebar-width" : "--logs-width";
  const currentElement = pane === "sidebar" ? document.querySelector(".task-sidebar") : document.querySelector(".logs-panel");
  const current = currentElement?.getBoundingClientRect().width || bounds.minimum;
  const direction = pane === "logs"
    ? (event.key === "ArrowLeft" ? 1 : -1)
    : (event.key === "ArrowRight" ? 1 : -1);
  const width = clamp(current + direction * 16, bounds.minimum, bounds.maximum);
  host.style.setProperty(property, `${Math.round(width)}px`);
  event.preventDefault();
}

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
  if (state.inFlight) {
    await state.inFlight;
    return;
  }
  state.inFlight = (async () => {
    try {
      while (resizeState === state && state.pending) {
        const dimensions = state.pending;
        state.pending = null;
        await callDesktop("resize_window", dimensions.width, dimensions.height, dimensions.edge);
      }
    } catch (error) {
      showToast(error.message, true);
    }
  })();
  await state.inFlight;
  state.inFlight = null;
}

async function beginWindowResize(event) {
  if (event.button !== 0 || previewMode || !hasDesktopApi()) return;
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
  } catch (error) {
    showToast(error.message, true);
  }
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

document.querySelectorAll(".resize-handle").forEach((handle) => {
  handle.addEventListener("pointerdown", beginWindowResize);
});

document.querySelectorAll(".pane-resizer").forEach((resizer) => {
  resizer.addEventListener("pointerdown", beginPaneResize);
  resizer.addEventListener("keydown", handlePaneResizeKeydown);
});

const taskTableElement = document.getElementById("taskTable");
taskTableElement.addEventListener("pointerdown", (event) => {
  const handle = event.target.closest(".task-drag-handle");
  const item = handle?.closest(".task-item");
  if (!item || event.button !== 0) return;
  event.preventDefault();
  draggedTaskName = item.dataset.task;
  taskDragPointerId = event.pointerId;
  taskDragOriginY = event.clientY;
  taskDragActive = false;
  try { handle.setPointerCapture(event.pointerId); } catch {}
});

function resetTaskDrag() {
  draggedTaskName = null;
  taskDragPointerId = null;
  taskDragActive = false;
  taskTableElement.querySelectorAll(".task-item").forEach((item) => item.classList.remove("dragging", "drop-target"));
}

document.addEventListener("pointermove", (event) => {
  if (taskDragPointerId !== event.pointerId || !draggedTaskName) return;
  if (!taskDragActive && Math.abs(event.clientY - taskDragOriginY) < 4) return;
  event.preventDefault();
  taskDragActive = true;
  [...taskTableElement.querySelectorAll(".task-item")]
    .find((item) => item.dataset.task === draggedTaskName)
    ?.classList.add("dragging");
  const target = document.elementFromPoint(event.clientX, event.clientY)?.closest(".task-item");
  taskTableElement.querySelectorAll(".task-item.drop-target").forEach((item) => item.classList.remove("drop-target"));
  if (target && target.dataset.task !== draggedTaskName) {
    target.classList.add("drop-target");
  }
});

document.addEventListener("pointerup", async (event) => {
  if (taskDragPointerId !== event.pointerId || !draggedTaskName) return;
  const wasDragging = taskDragActive;
  const sourceName = draggedTaskName;
  const pointedItem = document.elementFromPoint(event.clientX, event.clientY)?.closest(".task-item");
  const targetName = pointedItem?.dataset.task || null;
  let order = (currentState?.tasks || []).map((task) => task.name);
  const from = order.indexOf(sourceName);
  const to = order.indexOf(targetName);
  if (wasDragging && from >= 0 && to >= 0 && from !== to) {
    const [moved] = order.splice(from, 1);
    const target = [...taskTableElement.querySelectorAll(".task-item")]
      .find((item) => item.dataset.task === targetName);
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
    renderTaskTable();
  }
});

document.addEventListener("pointercancel", (event) => {
  if (taskDragPointerId !== event.pointerId) return;
  resetTaskDrag();
  renderTaskTable();
});

taskTableElement.addEventListener("click", (event) => {
  if (event.target.closest(".task-drag-handle")) event.stopPropagation();
});

document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-action]");
  if (target) {
    const name = target.dataset.task;
    if (target.dataset.action === "select") { currentTaskName = name; taskConfigDirty = false; renderAll(); }
  }
});

document.getElementById("reloadButton").onclick = reloadConfig;
document.getElementById("clearLogsButton").onclick = clearLogs;
document.getElementById("openLogsFolderButton").onclick = openLogsFolder;
document.getElementById("addScheduleTime").onclick = () => {
  addScheduleTimeRow();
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
document.getElementById("toggleServerKey").onclick = toggleServerKeyVisibility;
document.getElementById("systemSendKey").addEventListener("focus", (event) => {
  const input = event.currentTarget;
  if (input.dataset.masked === "true") {
    input.value = "";
    input.dataset.masked = "false";
  }
});
document.getElementById("configPage").addEventListener("input", (event) => {
  systemEditVersion += 1;
  settingsDirty = true;
  if (event.target.matches("input, select")) queueAutosave("system", saveSystemConfig);
});
document.getElementById("configPage").addEventListener("change", (event) => {
  systemEditVersion += 1;
  settingsDirty = true;
  if (event.target.matches("input, select")) queueAutosave("system", saveSystemConfig, 0);
});
document.getElementById("tasksSection").addEventListener("input", (event) => {
  if (event.target.closest(".config-section")) { taskConfigDirty = true; taskEditVersion += 1; }
  if (["systemCompletionAction", "systemServerChanEnabled"].includes(event.target.id)) settingsDirty = true;
});
document.getElementById("tasksSection").addEventListener("change", (event) => {
  if (event.target.closest(".config-section")) { taskConfigDirty = true; taskEditVersion += 1; }
  if (["systemCompletionAction", "systemServerChanEnabled"].includes(event.target.id)) settingsDirty = true;
});
document.querySelector(".task-global-config").addEventListener("input", (event) => {
  if (event.target.id === "completionActionOnce") return;
  settingsDirty = true;
  systemEditVersion += 1;
  if (event.target.matches("input, select")) queueAutosave("system", saveSystemConfig);
});
document.querySelector(".task-global-config").addEventListener("change", (event) => {
  if (event.target.id === "completionActionOnce") return;
  settingsDirty = true;
  systemEditVersion += 1;
  if (event.target.matches("input, select")) queueAutosave("system", saveSystemConfig, 0);
});
document.getElementById("syncWolButton").onclick = syncWolNow;
document.getElementById("scheduleWolToken").addEventListener("focus", (event) => {
  const input = event.currentTarget;
  if (input.dataset.secretMasked === "true") {
    input.value = "";
  }
});
document.getElementById("scheduleWolToken").addEventListener("blur", (event) => {
  const input = event.currentTarget;
  if (input.dataset.secretMasked === "true" && !input.value) {
    input.value = "********";
  }
});
document.getElementById("schedulePage").addEventListener("input", (event) => {
  const overrideRow = event.target.closest(".schedule-override-row");
  if (overrideRow && event.target.type === "password") overrideRow.dataset.secretMasked = "false";
  if (event.target.id === "scheduleWolToken") event.target.dataset.secretMasked = "false";
  if (event.target.matches("input, select, textarea")) {
    scheduleDirty = true;
    scheduleEditVersion += 1;
    queueAutosave("schedule", saveScheduleTimes, 700);
  }
});
document.getElementById("schedulePage").addEventListener("change", (event) => {
  if (event.target.matches("input, select, textarea")) {
    scheduleDirty = true;
    scheduleEditVersion += 1;
    queueAutosave("schedule", saveScheduleTimes, 0);
  }
});
document.getElementById("scheduleTimes").addEventListener("click", (event) => {
  if (event.target.closest(".schedule-time-row button")) {
    scheduleDirty = true;
    scheduleEditVersion += 1;
    queueAutosave("schedule", saveScheduleTimes, 0);
  }
});
document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", () => setActivePage(button.dataset.page)));
document.getElementById("topRunButton").onclick = () => (batchRunActive ? stopAllTasks() : runAllTasks());
document.getElementById("stopTargetProcessesButton").onclick = stopTargetProcesses;
document.getElementById("completionActionOnce").addEventListener("change", (event) => {
  if (event.target.checked) {
    completionActionBeforeOnce = document.getElementById("systemCompletionAction").value;
  } else {
    if (completionActionBeforeOnce !== null) {
      document.getElementById("systemCompletionAction").value = completionActionBeforeOnce;
      completionActionBeforeOnce = null;
    } else {
      renderSystemConfig();
    }
  }
});
document.getElementById("minimizeButton").onclick = () => runWindowAction("minimize_window");
document.getElementById("closeButton").onclick = () => runWindowAction("close_window");
document.getElementById("maximizeButton").onclick = async () => {
  const result = await runWindowAction("toggle_maximize_window");
  if (result) {
    const button = document.getElementById("maximizeButton");
    button.title = result.maximized ? "还原" : "最大化";
    button.setAttribute("aria-label", button.title);
  }
};

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") setSettingsOpen(false);
});

let desktopSyncStarted = false;
let previewFallbackTimer = null;

async function initializeDesktopSync() {
  if (desktopSyncStarted || !hasDesktopApi()) return;
  desktopSyncStarted = true;
  if (previewFallbackTimer) clearTimeout(previewFallbackTimer);
  previewMode = false;
  scheduledTimesPromise ||= callDesktop("get_schedule_config").then((result) => (scheduledTimesCache = result.data || null)).catch(() => { scheduledTimesPromise = null; });
  await refreshStatus();
  refreshTimer = refreshTimer || setInterval(refreshStatus, 2500);
}

document.addEventListener("pywebviewready", initializeDesktopSync);

const desktopReadyPoll = setInterval(() => {
  if (hasDesktopApi()) {
    clearInterval(desktopReadyPoll);
    initializeDesktopSync();
  }
}, 100);

previewFallbackTimer = setTimeout(() => {
  if (!desktopSyncStarted && !hasDesktopApi()) applyPreviewState();
}, 1000);
