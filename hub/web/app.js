(() => {
  const TOKEN_KEY = "autogame_hub_api_token";
  let authRequired = true;
  let refreshTimer = null;

  const $ = (id) => document.getElementById(id);

  const POLICY_LABELS = {
    ask: "询问确认 (ask)",
    notify_and_retry: "通知并延迟重试",
    notify_only: "仅通知跳过",
    run_when_idle: "等待空闲执行(不关机)",
  };

  const STATUS_LABELS = {
    pending: "待确认",
    approved_now: "已立即执行(不关机)",
    approved_idle: "已空闲后执行(不关机)",
    skipped: "已跳过",
    expired: "已超时",
  };

  function getToken() {
    return localStorage.getItem(TOKEN_KEY) || "";
  }

  function setToken(val) {
    if (val) {
      localStorage.setItem(TOKEN_KEY, val);
    } else {
      localStorage.removeItem(TOKEN_KEY);
    }
  }

  let toastTimer = null;
  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.toggle("error", Boolean(isError));
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 3600);
  }

  function formatIdle(seconds) {
    if (seconds === null || seconds === undefined) return "不可用";
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return `${s} 秒`;
    const m = Math.floor(s / 60);
    const rem = s % 60;
    if (m < 60) return `${m} 分 ${rem} 秒`;
    const h = Math.floor(m / 60);
    return `${h} 小时 ${m % 60} 分`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  async function apiFetch(path, options = {}) {
    const headers = { Accept: "application/json", ...(options.headers || {}) };
    const token = getToken();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, { ...options, headers });
    let data = {};
    try {
      data = await resp.json();
    } catch {
      data = {};
    }
    return { ok: resp.ok, status: resp.status, data };
  }

  function showAuthGate(errorMsg = "") {
    $("dashboard-root").classList.add("hidden");
    $("auth-section").classList.remove("hidden");
    $("btn-logout").classList.add("hidden");
    $("header-meta").textContent = "等待令牌认证";
    const errEl = $("auth-error");
    if (errorMsg) {
      errEl.textContent = errorMsg;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }
    stopAutoRefresh();
  }

  function showDashboard() {
    $("auth-section").classList.add("hidden");
    $("dashboard-root").classList.remove("hidden");
    if (authRequired) {
      $("btn-logout").classList.remove("hidden");
    } else {
      $("btn-logout").classList.add("hidden");
    }
    startAutoRefresh();
  }

  function renderOverview(data) {
    const pc = data.pc || {};
    $("header-meta").textContent = `${data.server_time || ""} (${data.timezone || ""})`;
    $("pc-title").textContent = `${pc.name || "Windows PC"} 实时状态`;

    const badge = $("pc-online-badge");
    if (!pc.online) {
      badge.className = "badge badge-neutral";
      badge.innerHTML = '<span class="badge-dot"></span>离线（可 WOL 唤醒）';
    } else if (pc.busy) {
      badge.className = "badge badge-warn";
      badge.innerHTML = '<span class="badge-dot"></span>在线 · 任务执行中';
    } else if (pc.agent_ready) {
      badge.className = "badge badge-ok";
      badge.innerHTML = '<span class="badge-dot"></span>在线 · Agent 就绪';
    } else {
      badge.className = "badge badge-warn";
      badge.innerHTML = '<span class="badge-dot"></span>在线 · Agent 未就绪';
    }

    $("metric-agent").textContent = !pc.online
      ? "未开机"
      : pc.busy
        ? "执行中"
        : pc.agent_ready
          ? "空闲就绪"
          : "未响应";
    $("metric-idle").textContent = pc.online ? formatIdle(pc.idle_seconds) : "-";
    const policy = data.online_policy || {};
    $("metric-policy").textContent = POLICY_LABELS[policy.mode] || policy.mode || "-";
    $("metric-net").textContent = `${pc.ip || "-"} / ${pc.mac || "-"}`;
    $("pc-detail").textContent = `探测方式：${pc.method || "-"} ｜ ${pc.detail || ""} ｜ 传输：${pc.transport || "http"}`;

    $("btn-cancel").disabled = !pc.online || !pc.agent_ready;

    renderPendingDecisions(data.pending_decisions || []);
    renderJobs(data.jobs || [], pc.online);
    renderHistory(data.recent_decisions || [], data.pending_retries || []);
  }

  function renderPendingDecisions(items) {
    const section = $("pending-section");
    const list = $("pending-list");
    if (!items.length) {
      section.classList.add("hidden");
      list.innerHTML = "";
      return;
    }
    section.classList.remove("hidden");
    list.innerHTML = items
      .map((dec) => {
        const exp = (dec.expires_at || "").slice(0, 19).replace("T", " ");
        const idle = formatIdle(dec.pc_idle_seconds);
        return `
          <div class="decision-item" data-decision-id="${escapeHtml(dec.decision_id)}">
            <div class="decision-top">
              <span class="decision-title">任务计划：${escapeHtml(dec.job_name)}</span>
              <span class="badge badge-warn">截止 ${escapeHtml(exp)}</span>
            </div>
            <div class="decision-meta">
              触发时键鼠空闲：${escapeHtml(idle)} ｜ ${escapeHtml(dec.probe_detail || "PC 在线")}
            </div>
            <div class="btn-row">
              <button class="btn-primary btn-sm" data-decide-action="run_now" data-id="${escapeHtml(dec.decision_id)}">立即执行（不关机）</button>
              <button class="btn-teal btn-sm" data-decide-action="run_when_idle" data-id="${escapeHtml(dec.decision_id)}">等空闲后执行（不关机）</button>
              <button class="btn-ghost btn-sm" data-decide-action="skip" data-id="${escapeHtml(dec.decision_id)}">跳过本次</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderJobs(jobs, pcOnline) {
    const list = $("jobs-list");
    if (!jobs.length) {
      list.innerHTML = '<p class="empty-hint" style="padding-top:12px;">尚未在 hub/config.yaml 中配置任何定时计划。</p>';
      return;
    }
    list.innerHTML = jobs
      .map((job) => {
        const tasksText = Array.isArray(job.tasks) && job.tasks.length ? job.tasks.join(", ") : "全部已启用任务";
        const statusBadge = job.enabled
          ? '<span class="badge badge-ok">已启用</span>'
          : '<span class="badge badge-neutral">已禁用</span>';
        const lastText = job.last_fired ? `上次匹配：${job.last_fired}` : "尚无触发记录";
        return `
          <div class="job-row">
            <div class="job-info">
              <div class="job-title-line">
                <span class="job-name">${escapeHtml(job.name)}</span>
                <code class="cron-code">${escapeHtml(job.cron || "manual")}</code>
                ${statusBadge}
              </div>
              <div class="job-sub">
                任务范围：${escapeHtml(tasksText)} ｜ 在线策略：${escapeHtml(POLICY_LABELS[job.on_online_mode] || job.on_online_mode)} ｜ ${escapeHtml(lastText)}
              </div>
            </div>
            <div class="job-actions">
              <button class="btn-primary btn-sm" data-run-job="${escapeHtml(job.name)}" data-allow-online="false">
                ${pcOnline ? "按策略执行" : "WOL 唤醒执行"}
              </button>
              ${
                pcOnline
                  ? `<button class="btn-ghost btn-sm" data-run-job="${escapeHtml(job.name)}" data-allow-online="true">在线直跑（不关机）</button>`
                  : ""
              }
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderHistory(items, retries) {
    $("retry-hint").textContent = retries.length ? `队列中有 ${retries.length} 项延迟重试` : "";
    const list = $("history-list");
    if (!items.length) {
      list.innerHTML = '<p class="empty-hint">暂无历史在线决策记录。</p>';
      return;
    }
    list.innerHTML = items
      .map((dec) => {
        const ts = (dec.resolved_at || dec.created_at || "").slice(0, 19).replace("T", " ");
        const label = STATUS_LABELS[dec.status] || dec.status;
        return `
          <div class="history-row">
            <div class="history-main">
              <strong>${escapeHtml(dec.job_name)}</strong> · ${escapeHtml(label)}
              <div style="color: var(--ink-muted); margin-top: 2px;">${escapeHtml(dec.result_message || "")}</div>
            </div>
            <div class="history-time">${escapeHtml(ts)}</div>
          </div>
        `;
      })
      .join("");
  }

  async function loadOverview(silent = false) {
    const btn = $("btn-refresh");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/overview");
      if (res.status === 401 || res.status === 403) {
        showAuthGate(getToken() ? "令牌无效，请重新输入 HUB_API_TOKEN" : "");
        return false;
      }
      if (!res.ok) {
        if (!silent) showToast(res.data.message || `加载失败 (HTTP ${res.status})`, true);
        return false;
      }
      showDashboard();
      renderOverview(res.data);
      return true;
    } catch (e) {
      if (!silent) showToast(`无法连接中枢服务: ${e}`, true);
      return false;
    } finally {
      btn.disabled = false;
    }
  }

  function startAutoRefresh() {
    if (refreshTimer) return;
    refreshTimer = setInterval(() => loadOverview(true), 15000);
  }

  function stopAutoRefresh() {
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
  }

  async function init() {
    try {
      const resp = await fetch("/health");
      const health = await resp.json();
      authRequired = Boolean(health.auth_required);
    } catch {
      authRequired = true;
    }

    if (authRequired && !getToken()) {
      showAuthGate();
      return;
    }
    await loadOverview(false);
  }

  // ── Event Listeners ────────────────────────────────────

  $("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = $("token-input").value.trim();
    if (!val) return;
    setToken(val);
    $("btn-login").disabled = true;
    const ok = await loadOverview(false);
    $("btn-login").disabled = false;
    if (ok) {
      $("token-input").value = "";
      showToast("认证成功");
    }
  });

  $("btn-logout").addEventListener("click", () => {
    setToken("");
    showAuthGate();
    showToast("已清除本地令牌");
  });

  $("btn-refresh").addEventListener("click", () => loadOverview(false));

  $("btn-wake").addEventListener("click", async () => {
    $("btn-wake").disabled = true;
    try {
      const res = await apiFetch("/api/wake", { method: "POST", body: "{}" });
      showToast(res.data.message || (res.ok ? "已发送 WOL 魔术包" : "发送失败"), !res.ok);
    } finally {
      $("btn-wake").disabled = false;
    }
  });

  $("btn-cancel").addEventListener("click", async () => {
    if (!confirm("确认终止 PC 当前正在运行的任务会话并尝试执行 shutdown /a 撤回关机吗？")) return;
    $("btn-cancel").disabled = true;
    try {
      const res = await apiFetch("/api/cancel", { method: "POST", body: "{}" });
      showToast(res.data.message || (res.ok ? "已发送取消指令" : "取消失败"), !res.ok);
      await loadOverview(true);
    } finally {
      $("btn-cancel").disabled = false;
    }
  });

  document.addEventListener("click", async (e) => {
    const decideBtn = e.target.closest("[data-decide-action]");
    if (decideBtn) {
      const id = decideBtn.dataset.id;
      const action = decideBtn.dataset.decideAction;
      decideBtn.disabled = true;
      try {
        const res = await apiFetch(`/api/decisions/${encodeURIComponent(id)}`, {
          method: "POST",
          body: JSON.stringify({ action }),
        });
        showToast(res.data.message || (res.ok ? "已提交决策" : "操作失败"), !res.ok);
        await loadOverview(true);
      } finally {
        decideBtn.disabled = false;
      }
      return;
    }

    const runBtn = e.target.closest("[data-run-job]");
    if (runBtn) {
      const jobName = runBtn.dataset.runJob;
      const allowOnline = runBtn.dataset.allowOnline === "true";
      if (allowOnline && !confirm(`确认在电脑在线状态下立即执行 [${jobName}]？（跑完绝不关机）`)) {
        return;
      }
      runBtn.disabled = true;
      try {
        const res = await apiFetch(`/api/jobs/${encodeURIComponent(jobName)}/run`, {
          method: "POST",
          body: JSON.stringify({
            allow_online: allowOnline,
            skip_idle_wait: allowOnline,
            background_wol: true,
          }),
        });
        showToast(res.data.message || `状态: ${res.data.status || "ok"}`, !res.ok);
        await loadOverview(true);
      } finally {
        runBtn.disabled = false;
      }
    }
  });

  init();
})();
