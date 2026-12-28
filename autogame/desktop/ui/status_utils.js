"use strict";

(function attachStatusUtils(root) {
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

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"]/g, (char) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
    }[char]));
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
    return Object.fromEntries(
      parts
        .filter((part) => part.type !== "literal")
        .map((part) => [part.type, Number(part.value)]),
    );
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

  function taskResetHour(task) {
    if (typeof task?.quota_reset_hour === "number") return task.quota_reset_hour;
    return task?.name === "skyland_sign" ? 0 : 4;
  }

  function taskTimeStatusClass(task, value, now = new Date()) {
    const timestamp = parseStatusDate(value);
    if (!timestamp) return "status-gray";
    const parts = beijingDateParts(timestamp);
    const nowParts = beijingDateParts(now);
    const daysAgo = beijingDayNumber(nowParts) - beijingDayNumber(parts);
    const resetHour = taskResetHour(task);
    if (resetHour === 0) {
      if (daysAgo <= 0) return "status-green";
      if (daysAgo === 1) return "status-blue";
      if (daysAgo === 2) return "status-yellow";
      return "status-red";
    }
    if (now - timestamp < 12 * 3600000) return "status-green";
    const resets = daysAgo - Number(nowParts.hour < resetHour) + Number(parts.hour < resetHour);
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

  function taskTimeTooltip(task, fieldLabel) {
    const resetHour = taskResetHour(task);
    if (resetHour === 0) {
      return `${fieldLabel}按北京时间：今天绿、昨天蓝、前天黄、更早红。无记录为灰色。`;
    }
    const clock = `${String(resetHour).padStart(2, "0")}:00`;
    return `${fieldLabel}距今不足 12 小时为绿，满 12 小时转蓝。自记录时间起，经过第 3 个北京 ${clock} 转黄，第 5 个转红。无记录为灰色。`;
  }

  function taskStatusTooltip(task) {
    return "次数已满显示绿色“已完成”。次数未满时，最近成功时间为绿色显示“已运行”，蓝、黄、红均显示“等待执行”。没有成功记录时为蓝色。\n"
      + taskTimeTooltip(task, "最近成功时间")
      + "\n启动中黄色，运行中蓝色，失败或超时红色，已禁用灰色。";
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
    const resetHour = taskResetHour(task);
    const reset = `北京时间 ${String(resetHour).padStart(2, "0")}:00`;
    return `每日成功次数；${reset} 刷新`;
  }

  function computeWolWakeTime(timeStr, leadMinutes = 0) {
    const match = String(timeStr || "").trim().match(/^(\d{2}):(\d{2})$/);
    if (!match) return "";
    const hour = Number(match[1]);
    const minute = Number(match[2]);
    if (hour > 23 || minute > 59) return "";
    const lead = Number.isFinite(Number(leadMinutes)) ? Math.max(0, Math.round(Number(leadMinutes))) : 0;
    const total = (((hour * 60 + minute - lead) % 1440) + 1440) % 1440;
    const wakeHour = String(Math.floor(total / 60)).padStart(2, "0");
    const wakeMinute = String(total % 60).padStart(2, "0");
    return `${wakeHour}:${wakeMinute}`;
  }

  const logLevelRanks = {
    DEBUG: 10,
    INFO: 20,
    SUCCESS: 25,
    WARN: 30,
    WARNING: 30,
    ERROR: 40,
    CRITICAL: 50,
  };

  function filterLogEntries(entries, minLevel = "ALL") {
    const threshold = logLevelRanks[String(minLevel || "ALL").toUpperCase()];
    if (!threshold) return Array.isArray(entries) ? entries : [];
    return (entries || []).filter((entry) => {
      const rank = logLevelRanks[String(entry?.level || "INFO").toUpperCase()] ?? 20;
      return rank >= threshold;
    });
  }

  function formatHubConnectivity(info) {
    const status = info?.status || "unconfigured";
    if (status === "testing") {
      return {
        visible: true,
        className: "is-testing",
        text: "测试中…",
        tooltip: "",
      };
    }
    if (status === "online") {
      const latency = Number.isFinite(info?.latency_ms) ? ` · ${info.latency_ms}ms` : "";
      return {
        visible: true,
        className: "is-online",
        text: `在线${latency}`,
        tooltip: info?.url ? `NAS 中枢正常（${info.url}）` : "NAS 中枢在线",
      };
    }
    if (status === "offline") {
      return {
        visible: true,
        className: "is-offline",
        text: "离线",
        tooltip: info?.error || "无法连接 NAS 中枢服务",
      };
    }
    if (status === "disabled") {
      return {
        visible: true,
        className: "",
        text: "已停用",
        tooltip: info?.url ? `已配置但未启用（${info.url}）` : "中枢未启用",
      };
    }
    return {
      visible: false,
      className: "",
      text: "未配置",
      tooltip: "",
    };
  }

  function formatAgentStatus(info) {
    if (info?.running) {
      const pidText = info.pid ? `PID ${info.pid}` : "已连接";
      if (info.hub_connected) {
        return {
          className: "is-online",
          text: "运行中 · 已连中枢",
          tooltip: `后台常驻 Agent 正在运行（${pidText}），关闭桌面窗口不中断任务`,
        };
      }
      return {
        className: "is-online",
        text: "运行中",
        tooltip: `后台常驻 Agent 正在运行（${pidText}），关闭桌面窗口不中断任务`,
      };
    }
    return {
      className: "",
      text: "未运行",
      tooltip: "后台 Agent 当前未运行；可点击右侧「启动」或重启游伴自动拉起",
    };
  }

  function resolveScheduleMode(config) {
    const mode = String(config?.schedule_mode || "").trim().toLowerCase();
    if (mode === "nas" || mode === "local") return mode;
    if (config?.hub?.enabled) return "nas";
    return "nas";
  }

  const UPDATE_TARGETS = [
    { key: "arknights", title: "明日方舟" },
    { key: "endfield", title: "明日方舟：终末地" },
    { key: "maa_resource", title: "MAA 资源" },
  ];

  function formatCompactDateTime(raw) {
    if (!raw) return "—";
    return String(raw)
      .trim()
      .replace("T", " ")
      .replace(/\.\d+/, "")
      .replace(/([+-]\d{2}:\d{2}|Z)$/, "")
      .replace(/^\d{4}-/, "")
      .replace(/:\d{2}$/, "");
  }

  function safeExternalUrl(url) {
    const text = String(url ?? "").trim();
    return /^https?:\/\//i.test(text) ? text : "";
  }

  function normalizeDesktopUpdates(raw = {}) {
    const src = raw && typeof raw === "object" ? raw : {};
    const targetsObj = src.targets && typeof src.targets === "object" ? src.targets : {};
    const pendingObj = src.pending_major_updates && typeof src.pending_major_updates === "object"
      ? src.pending_major_updates
      : {};
    const mode = src.mode === "hub" ? "hub" : "local";
    const checkedAt = String(src.last_checked_at || src.checked_at || "");

    const cards = UPDATE_TARGETS.map((meta) => {
      const item = targetsObj[meta.key] && typeof targetsObj[meta.key] === "object"
        ? targetsObj[meta.key]
        : {};
      const remoteVersion = String(item.latest_version || item.client_version || "").trim();
      const rawRemoteDisplay = String(item.display_version || "").trim();
      const localVersion = String(item.local_version || "").trim();
      const rawLocalDisplay = String(item.local_display_version || "").trim();
      const resVersion = String(item.res_version || "").trim();
      const preDownload = String(item.pre_download_version || "").trim();
      const ackedVersion = String(item.acked_version || "").trim();
      const error = String(item.error || "").trim();
      const pendingMajor = Boolean(item.major_pending || pendingObj[meta.key]);
      const isHotfix = item.status === "hot_update";
      const hasUpdate = Boolean(item.has_update || pendingMajor || isHotfix);

      let status = "unknown";
      let statusLabel = "未检测";
      let badgeClass = "status-gray";
      if (error && !remoteVersion) {
        status = "error";
        statusLabel = "检测失败";
        badgeClass = "status-red";
      } else if (pendingMajor || item.status === "major_update") {
        status = "major_update";
        statusLabel = "大版本更新";
        badgeClass = "status-red";
      } else if (isHotfix) {
        status = "hot_update";
        statusLabel = "热更";
        badgeClass = "status-amber";
      } else if (hasUpdate) {
        status = "update_available";
        statusLabel = "有新版本";
        badgeClass = "status-amber";
      } else if (remoteVersion) {
        status = "ok";
        statusLabel = "最新";
        badgeClass = "status-green";
      }

      const formatTsIfNeeded = (val) => (
        meta.key === "maa_resource" && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(val)
          ? formatCompactDateTime(val)
          : val
      );
      const remoteDisplayVersion = rawRemoteDisplay || (remoteVersion ? formatTsIfNeeded(remoteVersion) : "—");
      const localDisplayVersion = localVersion
        ? (rawLocalDisplay || formatTsIfNeeded(localVersion))
        : "待同步";

      const noteParts = [];
      if (preDownload) noteParts.push(`预下载 ${preDownload}`);
      if (meta.key === "endfield") {
        const prePatch = String(item.pre_patch_version || "").trim();
        if (prePatch && prePatch !== preDownload) {
          noteParts.push(`预更新补丁 ${prePatch}`);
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
      const summary = String(item.summary || "").trim();
      if (summary && !(preDownload && summary.includes(preDownload))) {
        noteParts.push(summary);
      } else if (resVersion && !noteParts.some((p) => p.includes(resVersion))) {
        noteParts.push(`资源版本 ${resVersion}`);
      }
      if (
        meta.key === "maa_resource"
        && rawRemoteDisplay
        && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(remoteVersion)
      ) {
        const shortTime = formatCompactDateTime(remoteVersion);
        if (shortTime && shortTime !== "—" && !noteParts.some((p) => p.includes(shortTime))) {
          noteParts.push(`更新 ${shortTime}`);
        }
      }
      if (
        status === "ok"
        && !hasUpdate
        && ackedVersion
        && remoteVersion
        && ackedVersion === remoteVersion
        && localVersion
        && localVersion !== remoteVersion
      ) {
        noteParts.push("已标记更新");
      }
      if (error) noteParts.push(error);

      return {
        target: meta.key,
        title: String(item.name || meta.title),
        remoteVersion: remoteVersion || "—",
        remoteDisplayVersion,
        localVersion: localVersion || "待同步",
        localDisplayVersion,
        localSynced: Boolean(localVersion),
        checkedAt: String(item.checked_at || checkedAt || ""),
        status,
        statusLabel,
        badgeClass,
        hasUpdate,
        pendingMajor,
        canAck: Boolean(pendingMajor || (meta.key === "maa_resource" && hasUpdate)),
        url: safeExternalUrl(item.url),
        note: noteParts.join(" · "),
        error,
      };
    });

    const hasMajorUpdate = cards.some((card) => card.pendingMajor);
    const hasAnyUpdate = cards.some((card) => card.hasUpdate || card.pendingMajor);

    return {
      mode,
      checkedAt,
      hubError: String(src.hub_error || ""),
      cards,
      hasMajorUpdate,
      hasAnyUpdate,
    };
  }

  const exportsMap = {
    stateLabels,
    escapeHtml,
    parseStatusDate,
    beijingDateParts,
    beijingDayNumber,
    formatStatusDateTime,
    formatElapsedHours,
    taskTimeStatusClass,
    taskStatusPresentation,
    taskStatusTooltip,
    taskTimeTooltip,
    taskRunDetailsTooltip,
    subtaskStatusClass,
    taskQuotaTooltip,
    computeWolWakeTime,
    filterLogEntries,
    formatHubConnectivity,
    formatAgentStatus,
    resolveScheduleMode,
    formatCompactDateTime,
    normalizeDesktopUpdates,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exportsMap;
  } else if (root) {
    Object.assign(root, exportsMap);
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
