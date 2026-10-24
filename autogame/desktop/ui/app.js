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

const stateClasses = {
  disabled: "status-gray",
  cooldown: "status-yellow",
  pending: "status-blue",
  starting: "status-yellow",
  running: "status-blue",
  completed: "status-green",
  failed: "status-red",
  timed_out: "status-red",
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
      interval_hours: 20,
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
      interval_hours: 3,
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
      interval_hours: 20,
      script_path: "D:\\game\\MaaEnd\\MaaEnd.exe",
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
  "2026-08-16 20:49:21.120 | INFO     | autogame | AutoGame 桌面控制台已启动",
  "2026-08-16 20:49:21.138 | INFO     | autogame | 正在等待任务操作……",
  "2026-08-16 20:49:21.142 | DEBUG    | autogame | 预览模式：这里会显示实时任务日志",
];

let currentState = null;
let currentTaskName = null;
let previewMode = false;
let refreshTimer = null;
let batchRunActive = false;
let logsCleared = false;
let settingsDirty = false;
const taskConfigOpenByName = {};

function hasDesktopApi() {
  return Boolean(window.pywebview?.api);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>\"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[char]));
}

function formatTime(value) {
  if (!value) return "—";
  return new Date(value).toLocaleString("zh-CN", { hour12: false });
}

function formatDuration(value) {
  if (value === null || value === undefined) return "—";
  if (value < 60) return `${value.toFixed(1)} 秒`;
  return `${Math.floor(value / 60)} 分 ${(value % 60).toFixed(0)} 秒`;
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

function renderStatusBadge(task) {
  const state = task.state || "pending";
  return `<span class="status-badge ${stateClasses[state] || "status-gray"}">${stateLabels[state] || state}</span>`;
}

function renderSummary() {
  const tasks = currentState?.tasks || [];
  const running = tasks.filter((task) => ["starting", "running"].includes(task.state)).length;
  if (running === 0 && currentState?.status !== "running") batchRunActive = false;
  document.getElementById("taskCount").textContent = tasks.filter((task) => task.enabled).length;
  document.getElementById("runningCount").textContent = running;
  document.getElementById("overallProgress").textContent = `${currentState?.progress?.percent || 0}%`;
  document.getElementById("updatedAt").textContent = `更新于 ${formatTime(currentState?.generated_at)}`;
  renderBatchButton();
}

function renderBatchButton() {
  const button = document.getElementById("topRunButton");
  if (!button) return;
  const stopping = batchRunActive;
  button.textContent = stopping ? "■ 全部停止" : "▶ 全部开始";
  button.classList.toggle("primary-button", !stopping);
  button.classList.toggle("stop-button", stopping);
  button.title = stopping ? "停止全部运行中的任务" : "强制开始全部启用任务（忽略冷却）";
}

function renderTaskTable() {
  const body = document.getElementById("taskTable");
  const tasks = currentState?.tasks || [];
  body.innerHTML = tasks.map((task) => {
    const selected = task.name === currentTaskName ? "selected" : "";
    return `<div class="task-item ${selected}" data-action="select" data-task="${escapeHtml(task.name)}" role="button" tabindex="0">
      <div class="task-item-main">
        <span class="task-icon">${renderTaskIcon(task.name)}</span>
        <div class="task-item-copy"><strong>${escapeHtml(taskDisplayName(task.name))}</strong></div>
      </div>
      <div class="task-item-side">
        ${renderStatusBadge(task)}
      </div>
    </div>`;
  }).join("") || `<div class="detail-empty">暂无任务</div>`;
}

function renderScriptForm(task) {
  if (!task.requires_script) {
    return "";
  }
  return `<div class="detail-field"><label>脚本 exe 路径</label><input id="scriptPath" value="${escapeHtml(task.script_path)}" placeholder="选择脚本 exe 文件"></div>`;
}

function renderSkylandAccountForm(task) {
  if (task.name !== "skyland_sign") return "";
  return `<div class="detail-field"><label>森空岛手机号</label><input id="skylandPhone" inputmode="tel" value="${escapeHtml(task.account_phone || "")}" placeholder="用于 Token 失效后重新登录"></div>
    <div class="detail-field"><label>森空岛密码</label><input id="skylandPassword" type="password" autocomplete="new-password" placeholder="${task.account_password_configured ? "已配置，留空保持原值" : "用于 Token 失效后重新登录"}"></div>`;
}

function renderTaskDetails() {
  const task = (currentState?.tasks || []).find((item) => item.name === currentTaskName);
  const title = document.getElementById("detailTitle");
  const content = document.getElementById("detailContent");
  if (!task) {
    title.textContent = "选择任务";
    content.className = "detail-content detail-empty";
    content.textContent = "请从左侧选择一个任务";
    return;
  }

  title.textContent = taskDisplayName(task.name);
  content.className = "detail-content";
  const completionDescription = task.waiting_for_completion ? "正在监听脚本进程和任务日志" : task.completion_description;
  const isRunning = ["starting", "running"].includes(task.state);
  const intervalText = `${task.interval_hours} 小时`;
  const lastSuccessText = formatTime(task.last_success_at);
  const configWasOpen = taskConfigOpenByName[task.name] === true;
  content.innerHTML = `<div class="detail-overview">
      <div><span class="eyebrow">运行状态</span><p>${escapeHtml(completionDescription)}<br>耗时：${formatDuration(task.elapsed_seconds)}<br>最近完成：${formatTime(task.last_success_at)}${task.last_error ? `<br>错误：${escapeHtml(task.last_error)}` : ""}</p></div>
      ${renderStatusBadge(task)}
    </div>
    <div class="task-overview-stats">
      <div class="overview-stat"><span>任务状态</span><strong>${escapeHtml(stateLabels[task.state] || task.state)}</strong></div>
      <div class="overview-stat"><span>执行间隔</span><strong>${escapeHtml(intervalText)}</strong></div>
      <div class="overview-stat"><span>最近完成</span><strong>${escapeHtml(lastSuccessText)}</strong></div>
    </div>
    <div class="overview-hint"><span class="status-dot"></span> 右侧日志显示当前会话的实时输出</div>
    <details class="config-section">
      <summary><span>任务配置</span><span class="config-summary">启用状态、执行间隔${task.requires_script ? "、脚本路径" : task.name === "skyland_sign" ? "、失效后重新登录" : ""}</span></summary>
      <div class="config-section-body">
        <div class="detail-field"><label>是否启用</label><select id="taskEnabled"><option value="true" ${task.enabled ? "selected" : ""}>启用</option><option value="false" ${!task.enabled ? "selected" : ""}>禁用</option></select></div>
        <div class="detail-field"><label>间隔时间（小时）</label><input id="taskInterval" type="number" min="0" step="0.1" value="${task.interval_hours}"></div>
        ${renderScriptForm(task)}
        ${renderSkylandAccountForm(task)}
        <div class="detail-save-row"><button class="primary-button" id="detailSave">保存配置</button></div>
      </div>
    </details>
    <div class="detail-actions"><div class="detail-run-actions"><button class="secondary-button force-button" id="detailForceRun" ${isRunning ? "disabled" : ""}>⚡ 强制运行</button><button class="secondary-button" id="detailRun">${isRunning ? "⏸ 暂停" : "▶ 运行"}</button></div></div>`;
  const configSection = content.querySelector(".config-section");
  if (configSection) {
    configSection.open = configWasOpen;
    configSection.addEventListener("toggle", () => {
      taskConfigOpenByName[task.name] = configSection.open;
    });
  }
  document.getElementById("detailRun").onclick = () => (isRunning ? stopTask(task.name) : runTask(task.name, false));
  document.getElementById("detailForceRun").onclick = () => runTask(task.name, true);
  document.getElementById("detailSave").onclick = saveTask;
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
  const section = document.getElementById("settingsSection");
  if (settingsDirty && !section.classList.contains("hidden")) return;
  document.getElementById("systemLogLevel").value = system.log_level;
  document.getElementById("systemTimeout").value = system.automation_timeout_minutes;
  document.getElementById("systemStartDelay").value = system.automation_start_delay_seconds;
  document.getElementById("systemTaskExecutionMode").value = system.task_execution_mode || "parallel";
  document.getElementById("systemCompletionAction").value = system.completion_action;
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

function applyPreviewState() {
  previewMode = true;
  currentState = previewState;
  currentTaskName = currentTaskName || "maa";
  document.getElementById("connectionText").textContent = "预览模式";
  if (!logsCleared) renderLogs([]);
  renderAll();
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
  let accepted = 0;
  for (const task of tasks) {
    if (!batchRunActive) break;
    try {
      const result = await callDesktop("run_task", task.name, true);
      if (result.accepted) accepted += 1;
    } catch (error) {
      showToast(`${task.name}：${error.message}`, true);
    }
  }
  showToast(`已强制提交 ${accepted}/${tasks.length} 个任务`);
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

async function saveTask() {
  const task = (currentState?.tasks || []).find((item) => item.name === currentTaskName);
  if (!task || previewMode) {
    if (previewMode) showToast("预览模式不会保存配置");
    return;
  }
  const patch = {
    enabled: document.getElementById("taskEnabled").value === "true",
    interval_hours: Number(document.getElementById("taskInterval").value),
    config_revision: currentState.config_revision,
  };
  if (task.requires_script) patch.script_path = document.getElementById("scriptPath").value.trim();
  if (task.name === "skyland_sign") {
    const account = { phone: document.getElementById("skylandPhone").value.trim() };
    const password = document.getElementById("skylandPassword").value;
    if (password) account.password = password;
    patch.account = account;
  }
  try {
    await callDesktop("update_task_config", task.name, patch);
    showToast("任务配置已保存并重新加载");
    await refreshStatus();
  } catch (error) { showToast(error.message, true); }
}

async function saveSystemConfig() {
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
    completion_action: document.getElementById("systemCompletionAction").value,
    completion_action_delay_seconds: Number(document.getElementById("systemDelay").value),
    mute_during_automation: document.getElementById("systemMuteDuringAutomation").checked,
    server_chan_enabled: document.getElementById("systemServerChanEnabled").checked,
    config_revision: currentState.config_revision,
  };
  if (sendKey && document.getElementById("systemSendKey").dataset.masked !== "true") {
    patch.server_chan_key = sendKey;
  }
  try {
    const result = await callDesktop("update_system_config", patch);
    showToast(result.message || "全局配置已保存");
    settingsDirty = false;
    setSettingsOpen(false);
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

async function loadScheduleTimes() {
  const container = document.getElementById("scheduleTimes");
  container.replaceChildren();
  if (previewMode) {
    addScheduleTimeRow("08:00");
    return;
  }
  try {
    const result = await callDesktop("get_scheduled_times");
    (result.data || []).forEach(addScheduleTimeRow);
  } catch (error) {
    showToast(error.message, true);
  }
}

async function saveScheduleTimes() {
  if (previewMode) {
    showToast("预览模式不会写入 Windows 定时任务");
    return;
  }
  const times = [...document.querySelectorAll("#scheduleTimes input[type='time']")].map((input) => input.value);
  try {
    const result = await callDesktop("update_scheduled_times", times);
    showToast(result.message || "定时任务已更新");
    await loadScheduleTimes();
  } catch (error) { showToast(error.message, true); }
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
  if (!match) return { time: "", level: "INFO", component: "", message: String(line) };
  return { time: match[1], level: match[2].toUpperCase(), component: match[3].trim(), message: match[4] };
}

function renderLogs(lines) {
  const content = document.getElementById("logsContent");
  const entries = (lines || []).map(parseLogLine);
  content.innerHTML = entries.map((entry) => {
    const levelClass = `log-${entry.level.toLowerCase().replace(/[^a-z]/g, "")}`;
    return `<div class="log-line"><time class="log-time">${escapeHtml(entry.time)}</time><span class="log-level ${levelClass}">${escapeHtml(entry.level)}</span><span class="log-message"><span class="log-component">${escapeHtml(entry.component)}</span>${escapeHtml(entry.message)}</span></div>`;
  }).join("");
}

async function loadLogs() {
  if (logsCleared) return;
  if (previewMode || !hasDesktopApi()) {
    renderLogs(previewLogs);
    return;
  }
  try {
    const result = await callDesktop("get_recent_logs", 100);
    renderLogs(result.data || []);
  } catch (error) { showToast(error.message, true); }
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
  const section = document.getElementById("settingsSection");
  if (open) {
    settingsDirty = false;
    renderSystemConfig();
  } else {
    settingsDirty = false;
    resetServerKeyField();
  }
  section.classList.toggle("hidden", !open);
  section.setAttribute("aria-hidden", String(!open));
  if (open) void loadScheduleTimes();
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

document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-action]");
  if (target) {
    const name = target.dataset.task;
    if (target.dataset.action === "select") { currentTaskName = name; renderAll(); }
  }
  if (event.target === document.querySelector(".settings-backdrop")) setSettingsOpen(false);
});

document.getElementById("reloadButton").onclick = reloadConfig;
document.getElementById("clearLogsButton").onclick = clearLogs;
document.getElementById("openLogsFolderButton").onclick = openLogsFolder;
document.getElementById("settingsButton").onclick = () => setSettingsOpen(true);
document.getElementById("addScheduleTime").onclick = () => addScheduleTimeRow();
document.getElementById("saveScheduleTimes").onclick = saveScheduleTimes;
document.getElementById("closeSettingsButton").onclick = () => setSettingsOpen(false);
document.getElementById("cancelSettingsButton").onclick = () => setSettingsOpen(false);
document.getElementById("saveSystemConfigButton").onclick = saveSystemConfig;
document.getElementById("toggleServerKey").onclick = toggleServerKeyVisibility;
document.getElementById("systemSendKey").addEventListener("focus", (event) => {
  const input = event.currentTarget;
  if (input.dataset.masked === "true") {
    input.value = "";
    input.dataset.masked = "false";
  }
});
document.getElementById("settingsSection").addEventListener("input", () => { settingsDirty = true; });
document.getElementById("settingsSection").addEventListener("change", () => { settingsDirty = true; });
document.getElementById("topRunButton").onclick = () => (batchRunActive ? stopAllTasks() : runAllTasks());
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
