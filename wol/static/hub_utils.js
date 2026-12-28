"use strict";

(function attachHubUtils(root) {
  const POWER_ACTION_OPTIONS = [
    { value: "none", label: "不执行" },
    { value: "sleep", label: "睡眠" },
    { value: "hibernate", label: "休眠" },
    { value: "shutdown", label: "关机" },
  ];

  const POWER_ACTION_LABELS = {
    none: "不执行",
    sleep: "睡眠",
    hibernate: "休眠",
    shutdown: "关机",
  };

  const DEFAULT_TASK_NAMES = {
    skyland_sign: "森空岛",
    maa: "MAA",
    maaend: "MaaEnd",
  };

  const TASK_STATE_LABELS = {
    disabled: "已禁用",
    cooldown: "冷却中",
    pending: "等待执行",
    idle: "等待执行",
    starting: "启动中",
    running: "运行中",
    completed: "已完成",
    success: "已完成",
    failed: "失败",
    timed_out: "已超时",
    skipped: "已跳过",
  };

  const TRIGGER_LABELS = {
    manual: "手动唤醒",
    scheduled: "定时唤醒",
    scheduled_run: "定时运行",
    wake_and_run: "开机并运行",
    wake_confirmed: "唤醒确认",
    wake_timeout: "唤醒超时",
    session_started: "任务启动",
    power_scheduled: "计划关机",
    power_canceled: "取消关机",
    shutdown_verified: "确认离线",
    shutdown_still_online: "未关机",
    session_completed: "任务完成",
    agent_online: "Agent 上线",
    agent_offline: "Agent 离线",
  };

  const LOG_LEVEL_RANKS = {
    DEBUG: 10,
    INFO: 20,
    SUCCESS: 25,
    WARN: 30,
    WARNING: 30,
    ERROR: 40,
    CRITICAL: 50,
  };

  const UPDATE_TARGET_META = [
    { key: "arknights", aliases: ["arknights"], title: "明日方舟", ackable: true },
    { key: "endfield", aliases: ["endfield"], title: "明日方舟：终末地", ackable: true },
    { key: "maa_resource", aliases: ["maa_resource", "maa", "maa_res"], title: "MAA 资源", ackable: true },
  ];

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[ch]));
  }

  function safeHttpUrl(url) {
    const text = String(url ?? "").trim();
    if (/^https?:\/\//i.test(text)) return text;
    return "";
  }

  function formatDateTime(isoText) {
    if (!isoText) return "—";
    return String(isoText)
      .trim()
      .replace("T", " ")
      .replace(/\.\d+/, "")
      .replace(/([+-]\d{2}:\d{2}|Z)$/, "");
  }

  function formatShortDateTime(isoText) {
    const full = formatDateTime(isoText);
    if (full === "—") return full;
    return full.replace(/^\d{4}-/, "").replace(/:\d{2}$/, "");
  }

  function formatTimeOnly(isoText) {
    if (!isoText) return "--:--:--";
    const match = String(isoText).match(/[T ](\d{2}:\d{2}:\d{2})/);
    return match ? match[1] : String(isoText);
  }

  function parseTimestampMs(raw) {
    if (!raw) return NaN;
    const text = String(raw).trim();
    const match = text.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2}(?:\.\d+)?)(.*)$/);
    const normalized = match ? `${match[1]}T${match[2]}${match[3] || "+08:00"}` : text;
    return Date.parse(normalized);
  }

  function formatCountdown(seconds) {
    const num = Number(seconds);
    if (!Number.isFinite(num) || num <= 0) return "";
    const total = Math.ceil(num);
    if (total < 60) return `${total} 秒`;
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  function normalizeTimeEntry(value) {
    const match = String(value ?? "").trim().match(/^(\d{1,2}):(\d{1,2})$/);
    if (!match) return "";
    const hour = Number(match[1]);
    const minute = Number(match[2]);
    if (!Number.isInteger(hour) || !Number.isInteger(minute) || hour < 0 || hour > 23 || minute < 0 || minute > 59) {
      return "";
    }
    return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
  }

  function computeWolWakeTime(timeStr, leadMinutes = 0) {
    const normalized = normalizeTimeEntry(timeStr);
    if (!normalized) return "";
    const [hour, minute] = normalized.split(":").map(Number);
    const lead = Number.isFinite(Number(leadMinutes)) ? Math.max(0, Math.round(Number(leadMinutes))) : 0;
    const total = (((hour * 60 + minute - lead) % 1440) + 1440) % 1440;
    return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
  }

  function addUniqueTime(list, value) {
    const normalized = normalizeTimeEntry(value);
    const base = Array.isArray(list) ? list.map(normalizeTimeEntry).filter(Boolean) : [];
    if (!normalized) return Array.from(new Set(base)).sort();
    base.push(normalized);
    return Array.from(new Set(base)).sort();
  }

  function removeTime(list, value) {
    const target = normalizeTimeEntry(value) || String(value || "").trim();
    const base = Array.isArray(list) ? list.map(normalizeTimeEntry).filter(Boolean) : [];
    return base.filter((item) => item !== target);
  }

  function getDevicePresentation(device = {}, batch = {}, wol = {}) {
    const dev = device && typeof device === "object" ? device : {};
    const bat = batch && typeof batch === "object" ? batch : {};
    const wolCfg = wol && typeof wol === "object" ? wol : {};

    let state = String(dev.state || wolCfg.device_state || "offline");
    const warning = Boolean(dev.wake_warning ?? wolCfg.wake_warning);
    const agentConnected = Boolean(dev.agent_connected);
    const countdown = bat.power_countdown && typeof bat.power_countdown === "object" ? bat.power_countdown : null;
    const countdownSec = countdown ? Number(countdown.remaining_seconds ?? 0) : 0;
    const hasCountdown = Boolean(countdown && (countdownSec > 0 || countdown.execute_at || countdown.action));
    const isRunning = Boolean(bat.running) || state === "running";

    if (agentConnected && state === "online") {
      state = isRunning ? "running" : "agent_ready";
    } else if (isRunning && state !== "shutting_down") {
      state = "running";
    }

    const agentOnline = agentConnected || state === "agent_ready" || state === "running";

    let title = "已离线";
    let cssClass = "state-offline";
    let badgeClass = "status-gray";
    let countdownText = "";

    if (hasCountdown) {
      const actLabel = POWER_ACTION_LABELS[countdown.action] || "关机";
      countdownText = countdownSec > 0 ? `${actLabel}倒计时 ${formatCountdown(countdownSec)}` : `${actLabel}已计划`;
    }

    if (state === "shutting_down" || (hasCountdown && !isRunning)) {
      const actionKey = countdown?.action || dev.pending_power_action || wolCfg.pending_power_action || "shutdown";
      const actLabel = POWER_ACTION_LABELS[actionKey] || "关机";
      title = countdownSec > 0 ? `${actLabel}倒计时 ${formatCountdown(countdownSec)}` : `${actLabel}倒计时`;
      cssClass = "state-shutting_down";
      badgeClass = "status-amber";
    } else if (state === "running") {
      title = "运行中";
      cssClass = "state-running";
      badgeClass = "status-blue";
    } else if (state === "agent_ready") {
      title = "在线 · 就绪";
      cssClass = "state-ready";
      badgeClass = "status-green";
    } else if (state === "online") {
      title = warning ? "仍在线（未关机）" : "在线 · 未连 Agent";
      cssClass = warning ? "state-warning" : "state-online";
      badgeClass = warning ? "status-red" : "status-amber";
    } else if (state === "waking") {
      title = "唤醒中";
      cssClass = "state-waking";
      badgeClass = "status-blue";
    } else if (warning) {
      title = "唤醒超时";
      cssClass = "state-warning";
      badgeClass = "status-red";
    }

    const detailParts = [];
    if (dev.detail || wolCfg.device_state_detail) {
      detailParts.push(String(dev.detail || wolCfg.device_state_detail));
    } else if (agentOnline && dev.agent_last_seen) {
      detailParts.push(`心跳 ${formatTimeOnly(dev.agent_last_seen)}`);
    } else if (wolCfg.ip) {
      detailParts.push(wolCfg.ip);
    } else if (wolCfg.mac) {
      detailParts.push(wolCfg.mac);
    } else {
      detailParts.push("等待唤醒或 PC 上报");
    }

    if (countdownText && !title.includes("倒计时")) {
      detailParts.unshift(countdownText);
    }
    if (!agentOnline && dev.last_probe_at) {
      const probeHm = formatTimeOnly(dev.last_probe_at).slice(0, 5);
      if (probeHm && probeHm !== "--:--" && !detailParts.some((p) => p.includes("探测"))) {
        detailParts.push(`探测 ${probeHm}`);
      }
    }

    return {
      state,
      title,
      detail: detailParts.join(" · "),
      cssClass,
      badgeClass,
      agentOnline,
      isRunning,
      hasCountdown,
      countdownText,
      warning,
    };
  }

  function getTaskPresentation(task = {}) {
    const name = String(task.name || "");
    const displayName = String(task.display_name || DEFAULT_TASK_NAMES[name] || name || "未命名任务");
    const enabled = task.enabled !== false;
    const rawState = String(task.state || (enabled ? "pending" : "disabled"));
    const count = Number(task.today_success_count ?? task.daily_success_count ?? 0);
    const limitRaw = task.daily_limit ?? task.daily_success_limit;
    const limit = limitRaw === null || limitRaw === undefined || limitRaw === "" ? null : Number(limitRaw);
    const quotaFull = Number.isFinite(limit) && limit > 0 && count >= limit;
    const isRunning = rawState === "running" || rawState === "starting";

    let label = TASK_STATE_LABELS[rawState] || rawState;
    let badgeClass = "status-gray";

    if (!enabled || rawState === "disabled") {
      label = "已禁用";
      badgeClass = "status-gray";
    } else if (rawState === "failed" || rawState === "timed_out") {
      badgeClass = "status-red";
    } else if (rawState === "starting") {
      badgeClass = "status-amber";
    } else if (rawState === "running") {
      badgeClass = "status-blue";
    } else if (quotaFull || rawState === "completed" || rawState === "success") {
      label = quotaFull ? "已完成" : (rawState === "completed" || rawState === "success" ? "已运行" : label);
      badgeClass = "status-green";
    } else if (rawState === "skipped") {
      badgeClass = "status-amber";
    } else {
      label = "等待执行";
      badgeClass = "status-blue";
    }

    const quotaText = Number.isFinite(limit) && limit > 0
      ? `今日 ${count}/${limit}`
      : `今日 ${count} 次`;

    return {
      name,
      displayName,
      enabled,
      state: rawState,
      label,
      badgeClass,
      quotaText,
      count,
      limit,
      isRunning,
      summary: String(task.last_message || ""),
      error: String(task.last_error || ""),
      lastSuccessAt: String(task.last_success_at || ""),
      attribution: String(task.attribution || task.failure_attribution || ""),
    };
  }

  function normalizeLogLevel(raw) {
    const upper = String(raw || "INFO").trim().toUpperCase();
    if (upper === "WARN") return "WARNING";
    if (LOG_LEVEL_RANKS[upper]) return upper;
    return "INFO";
  }

  function normalizeLogSource(component, defaultSource = "session") {
    const raw = String(component ?? "").trim();
    if (!raw) return String(defaultSource || "session");
    const lower = raw.toLowerCase();
    if (lower === "skyland_sign" || lower === "skyland" || lower.includes("skyland")) {
      return "skyland_sign";
    }
    if (lower === "maaend" || lower.endsWith(".maaend")) {
      return "maaend";
    }
    if (lower === "maa" || lower.endsWith(".maa")) {
      return "maa";
    }
    return raw;
  }

  function parseLogEntry(entry, defaultSource = "session") {
    if (entry && typeof entry === "object") {
      const source = normalizeLogSource(entry.source || entry.task || entry.task_name || entry.component, defaultSource);
      const level = normalizeLogLevel(entry.level || entry.severity || "INFO");
      const timestamp = String(entry.timestamp || entry.time || entry.ts || entry.created_at || "");
      const message = String(entry.message ?? entry.text ?? entry.msg ?? "");
      return { timestamp, level, source, message };
    }
    const text = String(entry ?? "").trim();
    if (!text) return null;

    // Pattern 1 (4-part Loguru): "2026-12-18 08:00:01 | WARNING | maa | message"
    const pipe4Match = text.match(/^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s*\|\s*([A-Za-z]+)\s*\|\s*([^|]+?)\s*\|\s*(.*)$/);
    if (pipe4Match) {
      return {
        timestamp: pipe4Match[1],
        level: normalizeLogLevel(pipe4Match[2]),
        source: normalizeLogSource(pipe4Match[3], defaultSource),
        message: pipe4Match[4],
      };
    }

    // Pattern 2 (3-part): "2026-12-18 08:00:01 | INFO | message"
    const pipeMatch = text.match(/^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s*\|\s*([A-Za-z]+)\s*\|\s*(.*)$/);
    if (pipeMatch) {
      return {
        timestamp: pipeMatch[1],
        level: normalizeLogLevel(pipeMatch[2]),
        source: normalizeLogSource("", defaultSource),
        message: pipeMatch[3],
      };
    }

    // Pattern 2: "[2026-12-18 08:00:01] [ERROR] message" or "[08:00:01] [INFO] message"
    const bracketMatch = text.match(/^\[([^\]]+)\]\s*\[([A-Za-z]+)\]\s*(.*)$/);
    if (bracketMatch) {
      return {
        timestamp: bracketMatch[1],
        level: normalizeLogLevel(bracketMatch[2]),
        source: defaultSource,
        message: bracketMatch[3],
      };
    }

    // Pattern 3: "2026-12-18 08:00:01 WARNING message"
    const spaceMatch = text.match(/^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+(DEBUG|INFO|SUCCESS|WARN|WARNING|ERROR|CRITICAL)\s+(.*)$/i);
    if (spaceMatch) {
      return {
        timestamp: spaceMatch[1],
        level: normalizeLogLevel(spaceMatch[2]),
        source: defaultSource,
        message: spaceMatch[3],
      };
    }

    let guessedLevel = "INFO";
    if (/\[(ERR|ERROR)\]|错误|失败|异常|Traceback/i.test(text)) guessedLevel = "ERROR";
    else if (/\[(WARN|WARNING)\]|警告|超时/i.test(text)) guessedLevel = "WARNING";
    return {
      timestamp: "",
      level: guessedLevel,
      source: defaultSource,
      message: text,
    };
  }

  function filterHubLogs(logsPayload = {}, source = "all", minLevel = "ALL") {
    const payload = logsPayload && typeof logsPayload === "object" ? logsPayload : {};
    const targetSource = String(source || "all");
    const entries = [];

    if (targetSource === "all") {
      if (Array.isArray(payload.session_logs)) {
        for (const item of payload.session_logs) {
          const parsed = parseLogEntry(item, "session");
          if (parsed) entries.push(parsed);
        }
      }
      if (Array.isArray(payload.task_logs)) {
        for (const item of payload.task_logs) {
          const parsed = parseLogEntry(item, "task");
          if (parsed) entries.push(parsed);
        }
      } else if (payload.task_logs && typeof payload.task_logs === "object") {
        for (const [taskKey, lines] of Object.entries(payload.task_logs)) {
          if (!Array.isArray(lines)) continue;
          for (const item of lines) {
            const parsed = parseLogEntry(item, taskKey);
            if (parsed) entries.push(parsed);
          }
        }
      }
    } else {
      if (payload.task_logs && !Array.isArray(payload.task_logs) && typeof payload.task_logs === "object") {
        const lines = payload.task_logs[targetSource] || [];
        if (Array.isArray(lines)) {
          for (const item of lines) {
            const parsed = parseLogEntry(item, targetSource);
            if (parsed) entries.push(parsed);
          }
        }
      } else if (Array.isArray(payload.task_logs)) {
        for (const item of payload.task_logs) {
          const parsed = parseLogEntry(item, targetSource);
          if (parsed && (parsed.source === targetSource || parsed.source === "task")) {
            entries.push(parsed);
          }
        }
      }
      if (!entries.length && Array.isArray(payload.session_logs)) {
        const aliasPattern = new RegExp(
          targetSource === "skyland_sign"
            ? "skyland|森空岛"
            : targetSource === "maaend"
              ? "maaend|终末地"
              : "\\bmaa\\b|明日方舟",
          "i",
        );
        for (const item of payload.session_logs) {
          const parsed = parseLogEntry(item, "session");
          if (parsed && (parsed.source === targetSource || aliasPattern.test(parsed.message))) {
            entries.push(parsed);
          }
        }
      }
    }

    const threshold = LOG_LEVEL_RANKS[String(minLevel || "ALL").toUpperCase()] || 0;
    const filtered = threshold
      ? entries.filter((entry) => (LOG_LEVEL_RANKS[entry.level] ?? 20) >= threshold)
      : entries;

    const deduped = [];
    const seen = new Set();
    for (const item of filtered) {
      const sig = `${item.timestamp}|${item.level}|${item.source}|${item.message}`;
      if (seen.has(sig)) continue;
      seen.add(sig);
      deduped.push(item);
    }

    if (targetSource === "all" && deduped.length > 1) {
      const indexed = deduped.map((item, index) => ({
        item,
        index,
        ms: parseTimestampMs(item.timestamp),
      }));
      indexed.sort((a, b) => {
        if (Number.isFinite(a.ms) && Number.isFinite(b.ms) && a.ms !== b.ms) {
          return a.ms - b.ms;
        }
        if (a.item.timestamp && b.item.timestamp && a.item.timestamp !== b.item.timestamp) {
          return a.item.timestamp.replace(" ", "T").localeCompare(b.item.timestamp.replace(" ", "T"));
        }
        return a.index - b.index;
      });
      return indexed.map((entry) => entry.item);
    }

    return deduped;
  }

  function parseReportSections(lastReport) {
    if (!lastReport) {
      return { available: false, generatedAt: "", blocks: [] };
    }
    let generatedAt = "";
    let rawBlocks = [];

    if (typeof lastReport === "string") {
      rawBlocks = lastReport.split(/\n{2,}/).map((s) => s.trim()).filter(Boolean);
    } else if (typeof lastReport === "object") {
      generatedAt = String(lastReport.generated_at || lastReport.created_at || lastReport.updated_at || "");
      if (Array.isArray(lastReport.sections) && lastReport.sections.length) {
        rawBlocks = lastReport.sections
          .map((sec) => (typeof sec === "string" ? sec : (sec?.text || sec?.content || "")))
          .map((s) => String(s).trim())
          .filter(Boolean);
      } else if (typeof lastReport.text === "string" && lastReport.text.trim()) {
        rawBlocks = lastReport.text.split(/\n{2,}/).map((s) => s.trim()).filter(Boolean);
      } else if (typeof lastReport.content === "string" && lastReport.content.trim()) {
        rawBlocks = lastReport.content.split(/\n{2,}/).map((s) => s.trim()).filter(Boolean);
      }
      if (lastReport.attribution && !rawBlocks.some((b) => b.includes("原因归纳"))) {
        rawBlocks.push(`[原因归纳]\n${String(lastReport.attribution).trim()}`);
      }
    }

    const blocks = rawBlocks.map((text) => ({
      text,
      isAttribution: /\[原因归纳\]|原因归纳|失败归因|大版本(?:强更|更新)/.test(text),
    }));

    return {
      available: blocks.length > 0,
      generatedAt,
      blocks,
    };
  }

  function deepClone(value) {
    if (value === null || value === undefined) return value;
    return JSON.parse(JSON.stringify(value));
  }

  function isPlainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function unwrapDesiredPatch(desired) {
    if (!isPlainObject(desired)) return null;
    if (isPlainObject(desired.patch)) return desired.patch;
    return desired;
  }

  function countPendingObject(desired) {
    const patch = unwrapDesiredPatch(desired);
    if (!patch) return 0;
    if (Array.isArray(patch.tasks)) {
      let count = patch.tasks.length;
      if (patch.active_profile) count += 1;
      return count;
    }
    let count = 0;
    if (isPlainObject(patch.system)) count += Object.keys(patch.system).length;
    if (isPlainObject(patch.hub)) count += Object.keys(patch.hub).length;
    if (isPlainObject(patch.tasks)) count += Object.keys(patch.tasks).length;
    if (Array.isArray(patch.task_order)) count += 1;
    if (count === 0) count = Object.keys(patch).filter((k) => !["base_revision", "updated_at", "script"].includes(k)).length;
    return count;
  }

  function mergeAutogameConfig(reported, desired) {
    const base = isPlainObject(reported) ? deepClone(reported) : {};
    const data = isPlainObject(base.data) ? deepClone(base.data) : base;
    const patch = unwrapDesiredPatch(desired);

    if (!isPlainObject(data.system)) data.system = {};
    if (!isPlainObject(data.tasks)) data.tasks = {};
    if (!Array.isArray(data.task_order)) data.task_order = Object.keys(data.tasks);
    if (!isPlainObject(data.hub)) data.hub = {};

    if (!patch) return data;

    if (isPlainObject(patch.system)) {
      data.system = { ...data.system, ...patch.system };
    }
    if (isPlainObject(patch.hub)) {
      data.hub = { ...data.hub, ...patch.hub };
    }
    if (Array.isArray(patch.task_order)) {
      data.task_order = [...patch.task_order];
    }
    if (isPlainObject(patch.tasks)) {
      for (const [taskName, taskPatch] of Object.entries(patch.tasks)) {
        if (isPlainObject(taskPatch)) {
          data.tasks[taskName] = { ...(data.tasks[taskName] || {}), ...taskPatch };
        }
      }
    }
    return data;
  }

  function mergeScriptView(reported, desired) {
    if (!isPlainObject(reported)) {
      return {
        available: false,
        revision: "",
        version: "",
        client_type: "",
        profile_label: "配置方案",
        active_profile: "",
        profiles: [],
        tasks: [],
      };
    }
    const baseView = (!Array.isArray(reported.tasks) && isPlainObject(reported.data))
      ? { revision: reported.revision || "", ...deepClone(reported.data) }
      : deepClone(reported);
    const merged = baseView;
    const patch = unwrapDesiredPatch(desired);
    if (!patch) return merged;

    if (patch.active_profile) {
      merged.active_profile = patch.active_profile;
    }
    if (Array.isArray(patch.tasks) && Array.isArray(merged.tasks)) {
      const patchById = new Map();
      for (const item of patch.tasks) {
        if (item && item.id !== undefined) patchById.set(String(item.id), item);
      }
      merged.tasks = merged.tasks.map((task) => {
        const tp = patchById.get(String(task.id));
        if (!tp) return task;
        const nextTask = { ...task, hasPendingPatch: true };
        if (typeof tp.enabled === "boolean") nextTask.enabled = tp.enabled;
        if (typeof tp.name === "string" && tp.name.trim()) nextTask.name = tp.name;
        if (isPlainObject(tp.fields) && Array.isArray(nextTask.fields)) {
          nextTask.fields = nextTask.fields.map((field) => {
            if (Object.prototype.hasOwnProperty.call(tp.fields, field.key)) {
              return { ...field, value: deepClone(tp.fields[field.key]) };
            }
            return field;
          });
        }
        return nextTask;
      });
    }
    return merged;
  }

  function normalizeShadowResponse(raw = {}) {
    const src = isPlainObject(raw) ? raw : {};

    let agReported = null;
    let agDesired = null;
    let agRevision = "";
    let maaReported = null;
    let maaDesired = null;
    let maaendReported = null;
    let maaendDesired = null;

    if (isPlainObject(src.autogame) && ("reported" in src.autogame || "desired" in src.autogame)) {
      agReported = src.autogame.reported ?? null;
      agDesired = src.autogame.desired ?? null;
      agRevision = String(src.autogame.revision || agReported?.revision || "");
    } else if (isPlainObject(src.reported) || isPlainObject(src.desired)) {
      agReported = src.reported?.autogame ?? null;
      agDesired = src.desired?.autogame ?? null;
      agRevision = String(agReported?.revision || src.reported?.autogame_revision || "");
    }

    const scriptsObj = isPlainObject(src.scripts) ? src.scripts : src;
    if (isPlainObject(scriptsObj.maa) && ("reported" in scriptsObj.maa || "desired" in scriptsObj.maa)) {
      maaReported = scriptsObj.maa.reported ?? null;
      maaDesired = scriptsObj.maa.desired ?? null;
    } else {
      maaReported = src.reported?.maa ?? src.reported?.scripts?.maa ?? null;
      maaDesired = src.desired?.maa ?? src.desired?.scripts?.maa ?? null;
    }

    if (isPlainObject(scriptsObj.maaend) && ("reported" in scriptsObj.maaend || "desired" in scriptsObj.maaend)) {
      maaendReported = scriptsObj.maaend.reported ?? null;
      maaendDesired = scriptsObj.maaend.desired ?? null;
    } else {
      maaendReported = src.reported?.maaend ?? src.reported?.scripts?.maaend ?? null;
      maaendDesired = src.desired?.maaend ?? src.desired?.scripts?.maaend ?? null;
    }

    const summary = src.shadow_status || src.status || src.summary || {};
    const agPending = Number(summary.autogame_pending ?? src.autogame?.pending_count ?? countPendingObject(agDesired));
    const maaPending = Number(summary.maa_pending ?? scriptsObj.maa?.pending_count ?? countPendingObject(maaDesired));
    const maaendPending = Number(summary.maaend_pending ?? scriptsObj.maaend?.pending_count ?? countPendingObject(maaendDesired));
    const totalPending = Number(summary.total_pending ?? (agPending + maaPending + maaendPending));

    return {
      autogame: {
        reported: agReported,
        desired: agDesired,
        merged: mergeAutogameConfig(agReported, agDesired),
        revision: agRevision,
        pendingCount: agPending,
      },
      maa: {
        reported: maaReported,
        desired: maaDesired,
        merged: mergeScriptView(maaReported, maaDesired),
        revision: String(maaReported?.revision || scriptsObj.maa?.revision || ""),
        pendingCount: maaPending,
      },
      maaend: {
        reported: maaendReported,
        desired: maaendDesired,
        merged: mergeScriptView(maaendReported, maaendDesired),
        revision: String(maaendReported?.revision || scriptsObj.maaend?.revision || ""),
        pendingCount: maaendPending,
      },
      totalPending,
    };
  }

  function getPendingSyncSummary(shadowStatus = {}, shadowNormalized = null) {
    const st = isPlainObject(shadowStatus) ? shadowStatus : {};
    const autogame = Number(st.autogame_pending ?? shadowNormalized?.autogame?.pendingCount ?? 0);
    const maa = Number(st.maa_pending ?? shadowNormalized?.maa?.pendingCount ?? 0);
    const maaend = Number(st.maaend_pending ?? shadowNormalized?.maaend?.pendingCount ?? 0);
    const total = Number(st.total_pending ?? (autogame + maa + maaend));
    const hasPending = total > 0;

    const errors = [];
    if (shadowNormalized) {
      for (const [scope, label] of [["autogame", "游伴"], ["maa", "MAA"], ["maaend", "MaaEnd"]]) {
        const err = String(shadowNormalized[scope]?.desired?.last_error || "").trim();
        if (err) errors.push(`${label}：${err}`);
      }
    }
    const hasError = errors.length > 0;
    let text = "已与 PC 同步";
    if (hasError) {
      text = `同步失败 · ${errors[0]}`;
    } else if (hasPending) {
      text = `有 ${total} 项修改待 PC 上线自动同步`;
    }

    return {
      total,
      autogame,
      maa,
      maaend,
      hasPending,
      hasError,
      errors,
      text,
    };
  }

  function splitScriptTasks(tasks) {
    const list = Array.isArray(tasks) ? tasks : [];
    const primaryTasks = [];
    const controlTasks = [];
    for (const task of list) {
      if (task && task.category === "control") controlTasks.push(task);
      else if (task) primaryTasks.push(task);
    }
    return { primaryTasks, controlTasks };
  }

  function normalizeFieldOptions(options) {
    if (!Array.isArray(options)) return [];
    return options.map((opt) => {
      if (opt && typeof opt === "object") {
        const rawValue = opt.value ?? opt.id ?? opt.name ?? "";
        const label = opt.label ?? opt.name ?? opt.title ?? String(rawValue);
        return { value: String(rawValue), rawValue, label: String(label) };
      }
      return { value: String(opt), rawValue: opt, label: String(opt) };
    });
  }

  function parseStageListValue(value) {
    if (Array.isArray(value)) {
      return value.map((item) => String(item ?? "").trim()).filter(Boolean);
    }
    if (typeof value === "string") {
      return value.split(/[,，\n]/).map((s) => s.trim()).filter(Boolean);
    }
    return [];
  }

  function addStageCandidate(currentStages, stageCode, replaceMode = false) {
    const code = String(stageCode ?? "").trim();
    const list = parseStageListValue(currentStages);
    if (!code) return list;
    if (replaceMode) return [code];
    if (list.includes(code)) return list;
    return [...list, code];
  }

  function normalizePlanListValue(value) {
    if (!Array.isArray(value)) return [];
    return value.map((item) => {
      if (isPlainObject(item)) {
        const nameKey = "Name" in item ? "Name" : ("item" in item ? "item" : "name");
        const countKey = "Count" in item ? "Count" : ("target" in item ? "target" : "count");
        return {
          name: String(item[nameKey] ?? ""),
          count: Number(item[countKey] ?? 0) || 0,
          nameKey,
          countKey,
        };
      }
      return { name: String(item ?? ""), count: 1, nameKey: "name", countKey: "count" };
    });
  }

  function serializePlanListValue(rows) {
    if (!Array.isArray(rows)) return [];
    return rows
      .filter((row) => String(row?.name ?? "").trim() !== "")
      .map((row) => {
        const nameKey = row.nameKey || "name";
        const countKey = row.countKey || "count";
        return {
          [nameKey]: String(row.name).trim(),
          [countKey]: Number.isFinite(Number(row.count)) ? Math.max(0, Math.round(Number(row.count))) : 0,
        };
      });
  }

  function normalizeRoomListValue(value) {
    if (Array.isArray(value)) {
      return value.map((item) => String(item ?? "").trim()).filter(Boolean);
    }
    if (typeof value === "string") {
      return value.split(/[,，\n]/).map((s) => s.trim()).filter(Boolean);
    }
    return [];
  }

  function taskAllowsCustomDailyLimit(taskName, taskCfg = null) {
    if (String(taskName || "").trim() === "skyland_sign") return false;
    if (taskCfg && taskCfg.allow_custom_daily_limit === false) return false;
    return true;
  }

  function taskAllowsFailureTimeout(taskName, taskCfg = null) {
    if (taskCfg && typeof taskCfg.allow_failure_timeout === "boolean") {
      return taskCfg.allow_failure_timeout;
    }
    return String(taskName || "").trim() === "maaend";
  }

  function buildAutogameTasksPatch(taskOrder, tasksMap) {
    const tasksPatch = {};
    const list = Array.isArray(taskOrder) ? taskOrder : [];
    const src = isPlainObject(tasksMap) ? tasksMap : {};
    for (const name of list) {
      const item = src[name] || {};
      const entry = { enabled: Boolean(item.enabled) };
      if (taskAllowsCustomDailyLimit(name, item)) {
        entry.daily_success_limit = Math.max(1, Math.round(Number(item.daily_success_limit) || 1));
      }
      if (item.start_delay_seconds !== undefined && item.start_delay_seconds !== null && item.start_delay_seconds !== "") {
        const delayNum = Number(item.start_delay_seconds);
        if (Number.isFinite(delayNum)) {
          entry.start_delay_seconds = Math.max(0, Math.min(86400, Math.round(delayNum)));
        }
      }
      if (taskAllowsFailureTimeout(name, item) && item.failure_timeout_minutes !== undefined && item.failure_timeout_minutes !== null && item.failure_timeout_minutes !== "") {
        const timeoutNum = Number(item.failure_timeout_minutes);
        if (Number.isFinite(timeoutNum)) {
          entry.failure_timeout_minutes = Math.max(1, Math.min(1440, Math.round(timeoutNum)));
        }
      }
      if (name !== "skyland_sign" && typeof item.script_path === "string" && item.script_path.trim() !== "") {
        entry.script_path = item.script_path.trim();
      }
      tasksPatch[name] = entry;
    }
    return tasksPatch;
  }

  function formatActivityCandidateLabel(cand) {
    const stage = String(cand?.stage ?? "").trim();
    const label = String(cand?.label ?? "").trim();
    if (!label) return stage;
    if (!stage) return label;
    if (label === stage || label.startsWith(stage) || label.includes(stage)) {
      return label;
    }
    return `${stage} · ${label}`;
  }

  function buildScriptTaskPatch(script, activeProfile, task, editedFields, baseRevision = "") {
    const taskPatch = {
      id: task.id,
      enabled: Boolean(task.enabled),
    };
    if (typeof task.name === "string" && task.name.trim()) {
      taskPatch.name = task.name.trim();
    }
    if (isPlainObject(editedFields)) {
      taskPatch.fields = deepClone(editedFields);
    }
    const body = {
      script,
      tasks: [taskPatch],
    };
    if (activeProfile) body.active_profile = activeProfile;
    if (baseRevision) body.base_revision = baseRevision;
    return body;
  }

  function moveItemInOrder(orderList, itemName, direction) {
    const list = Array.isArray(orderList) ? [...orderList] : [];
    const idx = list.indexOf(itemName);
    if (idx < 0) return list;
    const nextIdx = idx + (direction < 0 ? -1 : 1);
    if (nextIdx < 0 || nextIdx >= list.length) return list;
    const temp = list[idx];
    list[idx] = list[nextIdx];
    list[nextIdx] = temp;
    return list;
  }

  function extractTargetItem(raw, meta) {
    const containers = [raw?.targets, raw?.items, raw?.sources, raw];
    for (const container of containers) {
      if (Array.isArray(container)) {
        const found = container.find((entry) =>
          entry && meta.aliases.includes(String(entry.target || entry.id || entry.key || entry.name || "").toLowerCase()),
        );
        if (found) return found;
      } else if (isPlainObject(container)) {
        for (const alias of meta.aliases) {
          if (isPlainObject(container[alias])) return container[alias];
        }
      }
    }
    return {};
  }

  function normalizePendingMajorUpdates(rawPending) {
    const result = [];
    const mapByKey = {};

    const resolveMeta = (key) =>
      UPDATE_TARGET_META.find((m) => m.key === key || m.aliases.includes(String(key || "").toLowerCase()))
      || { key: String(key || "unknown"), title: String(key || "游戏") };

    if (Array.isArray(rawPending)) {
      for (const item of rawPending) {
        if (typeof item === "string") {
          const meta = resolveMeta(item);
          const entry = { target: meta.key, title: meta.title, version: "", message: `${meta.title}检测到游戏大版本更新` };
          result.push(entry);
          mapByKey[meta.key] = entry;
        } else if (isPlainObject(item)) {
          const meta = resolveMeta(item.target || item.key || item.id || item.name);
          const version = String(item.new_version || item.version || item.remote_version || item.client_version || item.latest_version || "");
          const title = String(item.display_name || item.title || meta.title);
          const entry = {
            target: meta.key,
            title,
            version,
            oldVersion: String(item.old_version || ""),
            message: String(item.summary || item.message || (version ? `${title}大版本更新至 ${version}` : `${title}检测到游戏大版本更新`)),
          };
          result.push(entry);
          mapByKey[meta.key] = entry;
        }
      }
    } else if (isPlainObject(rawPending)) {
      for (const [key, val] of Object.entries(rawPending)) {
        if (!val) continue;
        const meta = resolveMeta(key);
        const version = isPlainObject(val)
          ? String(val.new_version || val.version || val.remote_version || val.client_version || val.latest_version || "")
          : (typeof val === "string" ? val : "");
        const title = isPlainObject(val) && (val.display_name || val.title)
          ? String(val.display_name || val.title)
          : meta.title;
        const entry = {
          target: meta.key,
          title,
          version,
          oldVersion: isPlainObject(val) ? String(val.old_version || "") : "",
          message: isPlainObject(val) && (val.summary || val.message)
            ? String(val.summary || val.message)
            : (version ? `${title}大版本更新至 ${version}` : `${title}检测到游戏大版本更新`),
        };
        result.push(entry);
        mapByKey[meta.key] = entry;
      }
    }
    return { list: result, mapByKey };
  }

  function normalizeActivityCandidates(raw) {
    const src = raw?.activity_candidates
      ?? raw?.targets?.arknights?.activity_candidates
      ?? raw?.arknights?.activity_candidates
      ?? [];
    const results = [];
    const seen = new Set();

    const pushStage = (stage, label = "", activityName = "") => {
      const code = String(stage ?? "").trim();
      if (!code || seen.has(code)) return;
      seen.add(code);
      results.push({
        stage: code,
        label: String(label || code),
        activityName: String(activityName || ""),
      });
    };

    if (Array.isArray(src)) {
      for (const item of src) {
        if (typeof item === "string") {
          pushStage(item, item, "");
        } else if (isPlainObject(item)) {
          if (Array.isArray(item.stages)) {
            const actName = String(item.activity_name || item.activity || item.name || "");
            for (const st of item.stages) {
              if (typeof st === "string") pushStage(st, st, actName);
              else if (isPlainObject(st)) pushStage(st.stage || st.code || st.id, st.label || st.name || st.stage || st.code, actName);
            }
          } else {
            const code = item.stage || item.code || item.value || item.id || "";
            const actName = item.activity_name || item.activity || "";
            const label = item.label || item.name || code;
            pushStage(code, label, actName);
          }
        }
      }
    } else if (isPlainObject(src) && Array.isArray(src.stages)) {
      const actName = String(src.activity_name || src.activity || src.name || "");
      for (const st of src.stages) {
        if (typeof st === "string") pushStage(st, st, actName);
        else if (isPlainObject(st)) pushStage(st.stage || st.code, st.label || st.stage || st.code, actName);
      }
    }

    return results;
  }

  function normalizeUpdatesResponse(raw = {}) {
    const src = isPlainObject(raw) ? raw : {};
    const checkedAt = String(src.checked_at || src.last_checked_at || src.updated_at || "");
    const pendingInfo = normalizePendingMajorUpdates(src.pending_major_updates);
    const activityCandidates = normalizeActivityCandidates(src);

    const cards = UPDATE_TARGET_META.map((meta) => {
      const item = extractTargetItem(src, meta);
      const remoteVersion = String(
        item.remote_version
        || item.latest_version
        || item.client_version
        || item.remote?.client_version
        || item.remote?.version
        || item.version
        || item.tag_name
        || "",
      );
      const remoteDisplayVersion = String(item.display_version || "").trim();
      const resVersion = String(item.res_version || item.remote_res_version || item.remote?.res_version || "");
      const localVersion = String(
        item.local_version
        || item.pc_version
        || item.installed_version
        || item.current_version
        || item.local?.client_version
        || item.local?.version
        || "",
      );
      const localDisplayVersion = String(item.local_display_version || "").trim();
      const itemCheckedAt = String(item.checked_at || item.updated_at || checkedAt || "");
      const error = String(item.error || item.last_error || "");
      const pendingMajor = Boolean(item.major_pending || item.pending_major || pendingInfo.mapByKey[meta.key]);
      const isMajor = Boolean(item.is_major || item.major_update || pendingMajor || item.status === "major_update");
      const isHotfix = Boolean(
        item.hotfix_update
        || item.res_updated
        || item.status === "hot_update"
        || item.status === "hotfix",
      );
      const rawStatus = String(item.status || "").trim();
      const hasExplicitStatus = Boolean(rawStatus && rawStatus !== "unknown");
      const ackedVersion = String(item.acked_version || "").trim();
      const versionDiff = Boolean(remoteVersion && localVersion && remoteVersion !== localVersion);
      const hasUpdate = Boolean(
        item.has_update
        || item.update_available
        || pendingMajor
        || isMajor
        || isHotfix
        || (!hasExplicitStatus && versionDiff),
      );

      let status = "unknown";
      let statusLabel = "未检测";
      let badgeClass = "status-gray";

      if (error && !remoteVersion) {
        status = "error";
        statusLabel = "检测失败";
        badgeClass = "status-red";
      } else if (pendingMajor || isMajor) {
        status = "major_update";
        statusLabel = "大版本更新";
        badgeClass = "status-red";
      } else if (isHotfix) {
        status = "hotfix";
        statusLabel = "热更";
        badgeClass = "status-amber";
      } else if (hasUpdate) {
        status = "update_available";
        statusLabel = "有新版本";
        badgeClass = "status-amber";
      } else if (remoteVersion) {
        status = "up_to_date";
        statusLabel = "最新";
        badgeClass = "status-green";
      }

      const noteParts = [];
      if (item.activity_name) noteParts.push(`活动：${item.activity_name}`);
      const preDownload = item.pre_download_version || item.predownload_version;
      if (preDownload) noteParts.push(`预下载：${preDownload}`);
      if (meta.key === "endfield") {
        const prePatch = String(item.pre_patch_version || "").trim();
        if (prePatch && prePatch !== String(preDownload || "").trim()) {
          noteParts.push(`预更新补丁：${prePatch}`);
        }
        const localSource = String(item.local_source || "").trim();
        if (localSource) {
          noteParts.push(`来源 ${localSource}`);
        }
        const lLocal = String(item.launcher_local_version || "").trim();
        const lLatest = String(item.launcher_latest_version || "").trim();
        const lBuild = String(item.launcher_latest_build || "").trim();
        if (lLocal || lLatest) {
          const remoteLabel = lBuild && lLatest && lBuild !== lLatest
            ? `${lLatest} (${lBuild})`
            : (lBuild || lLatest);
          const lParts = [];
          if (lLocal) lParts.push(`本地 ${lLocal}`);
          if (remoteLabel) lParts.push(`线上 ${remoteLabel}`);
          noteParts.push(`启动器 ${lParts.join(" / ")}`);
        }
      }
      const rawSummary = String(item.release_name || item.summary || item.note || "").trim();
      if (rawSummary) {
        const isRedundantCurrent = status === "up_to_date"
          && remoteVersion
          && (rawSummary === `当前版本 ${remoteVersion}` || rawSummary === `当前 ${remoteVersion}`);
        const isDuplicatePre = Boolean(preDownload && rawSummary.includes(String(preDownload)));
        const isRedundantAk = status === "up_to_date"
          && meta.key === "arknights"
          && remoteVersion
          && rawSummary.startsWith(`客户端 ${remoteVersion}`);
        if (!isRedundantCurrent && !isDuplicatePre && !isRedundantAk) {
          noteParts.push(rawSummary);
        } else if (isRedundantAk && resVersion) {
          noteParts.push(`资源版本 ${resVersion}`);
        }
      }
      if (
        status === "up_to_date"
        && !hasUpdate
        && ackedVersion
        && remoteVersion
        && ackedVersion === remoteVersion
        && localVersion
        && localVersion !== remoteVersion
      ) {
        noteParts.push("已标记更新");
      }
      if (
        meta.key === "maa_resource"
        && remoteDisplayVersion
        && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(remoteVersion)
      ) {
        const shortTime = formatShortDateTime(remoteVersion);
        if (shortTime && shortTime !== "—" && !noteParts.some((p) => p.includes(shortTime))) {
          noteParts.push(`更新 ${shortTime}`);
        }
      }
      if (error) noteParts.push(error);

      return {
        target: meta.key,
        title: String(item.name || meta.title),
        remoteVersion: remoteVersion || "—",
        remoteDisplayVersion,
        resVersion,
        localVersion: localVersion || "待同步",
        localDisplayVersion,
        localSynced: Boolean(localVersion),
        checkedAt: itemCheckedAt,
        status,
        statusLabel,
        badgeClass,
        hasUpdate,
        isMajor,
        pendingMajor,
        canAck: Boolean(meta.ackable && (pendingMajor || (meta.key === "maa_resource" && hasUpdate))),
        url: safeHttpUrl(item.url),
        note: noteParts.join(" · "),
        error,
      };
    });

    let notifyLogTail = [];
    if (Array.isArray(src.notify_log_tail)) {
      notifyLogTail = src.notify_log_tail.map((line) => String(line ?? "")).filter(Boolean);
    } else if (typeof src.notify_log_tail === "string") {
      notifyLogTail = src.notify_log_tail.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    }

    return {
      checkedAt,
      cards,
      pendingMajorUpdates: pendingInfo.list,
      activityCandidates,
      notifyLogTail,
    };
  }

  function parseNotifyLogEntries(lines) {
    const rawLines = Array.isArray(lines)
      ? lines.map((line) => String(line ?? "").trim())
      : (typeof lines === "string" ? lines.split(/\r?\n/).map((line) => line.trim()) : []);

    const headerPattern = /^\[(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})\]\s*(?:\[([^\]]+)\]\s*)?(.*)$/;
    const separatorPattern = /^-{6,}$/;
    const entries = [];
    let current = null;

    function flushCurrent() {
      if (!current) return;
      if (current.title || current.details.length) {
        entries.push(current);
      }
      current = null;
    }

    for (const line of rawLines) {
      if (!line || separatorPattern.test(line)) {
        flushCurrent();
        continue;
      }
      const match = line.match(headerPattern);
      if (match) {
        flushCurrent();
        current = {
          timestamp: match[1],
          category: String(match[2] || "").trim(),
          title: String(match[3] || "").trim(),
          details: [],
        };
      } else if (current) {
        current.details.push(line);
      } else {
        current = {
          timestamp: "",
          category: "",
          title: line,
          details: [],
        };
      }
    }
    flushCurrent();
    return entries.reverse();
  }

  function createSerialPoller(taskFn, getIntervalMs, timerApi = null) {
    const setTimer = timerApi?.setTimeout || setTimeout;
    const clearTimer = timerApi?.clearTimeout || clearTimeout;
    let active = false;
    let inFlight = false;
    let rerunRequested = false;
    let timerId = null;

    function clearScheduled() {
      if (timerId !== null) {
        clearTimer(timerId);
        timerId = null;
      }
    }

    function scheduleNext() {
      clearScheduled();
      if (!active) return;
      const delay = Math.max(500, Number(getIntervalMs()) || 5000);
      timerId = setTimer(() => {
        timerId = null;
        void runOnce(true);
      }, delay);
    }

    async function runOnce(isBackground = true) {
      if (inFlight) {
        rerunRequested = true;
        return;
      }
      clearScheduled();
      inFlight = true;
      try {
        await taskFn({ silent: isBackground });
      } finally {
        inFlight = false;
        if (active) {
          if (rerunRequested) {
            rerunRequested = false;
            void runOnce(false);
          } else {
            scheduleNext();
          }
        }
      }
    }

    return {
      start() {
        active = true;
        return runOnce(false);
      },
      stop() {
        active = false;
        rerunRequested = false;
        clearScheduled();
      },
      triggerNow(silent = false) {
        active = true;
        return runOnce(silent);
      },
      isInFlight() {
        return inFlight;
      },
      isActive() {
        return active;
      },
    };
  }

  const exportsMap = {
    POWER_ACTION_OPTIONS,
    POWER_ACTION_LABELS,
    DEFAULT_TASK_NAMES,
    TASK_STATE_LABELS,
    TRIGGER_LABELS,
    LOG_LEVEL_RANKS,
    escapeHtml,
    safeHttpUrl,
    formatDateTime,
    formatShortDateTime,
    formatTimeOnly,
    parseTimestampMs,
    formatCountdown,
    normalizeTimeEntry,
    computeWolWakeTime,
    addUniqueTime,
    removeTime,
    getDevicePresentation,
    getTaskPresentation,
    normalizeLogLevel,
    normalizeLogSource,
    parseLogEntry,
    filterHubLogs,
    parseReportSections,
    mergeAutogameConfig,
    mergeScriptView,
    normalizeShadowResponse,
    getPendingSyncSummary,
    splitScriptTasks,
    normalizeFieldOptions,
    parseStageListValue,
    addStageCandidate,
    formatActivityCandidateLabel,
    normalizePlanListValue,
    serializePlanListValue,
    normalizeRoomListValue,
    taskAllowsCustomDailyLimit,
    taskAllowsFailureTimeout,
    buildAutogameTasksPatch,
    buildScriptTaskPatch,
    moveItemInOrder,
    normalizePendingMajorUpdates,
    normalizeActivityCandidates,
    normalizeUpdatesResponse,
    parseNotifyLogEntries,
    createSerialPoller,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exportsMap;
  } else if (root) {
    root.HubUtils = exportsMap;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
