"use strict";

const assert = require("node:assert/strict");
const U = require("../wol/static/hub_utils.js");

async function runAllTests() {
  const previewLines = [];

  // 1. XSS escaping & URL safety
  assert.equal(
    U.escapeHtml('<img src=x onerror="alert(\'xss\')">&'),
    "&lt;img src=x onerror=&quot;alert(&#39;xss&#39;)&quot;&gt;&amp;",
  );
  assert.equal(U.safeHttpUrl("https://github.com/MaaAssistantArknights/MaaAssistantArknights"), "https://github.com/MaaAssistantArknights/MaaAssistantArknights");
  assert.equal(U.safeHttpUrl("javascript:alert(1)"), "");
  assert.equal(U.safeHttpUrl("data:text/html,<script>"), "");

  // 2. Time & WOL schedule calculation
  assert.equal(U.normalizeTimeEntry("8:5"), "08:05");
  assert.equal(U.normalizeTimeEntry("24:00"), "");
  assert.equal(U.computeWolWakeTime("08:00", 5), "07:55");
  assert.equal(U.computeWolWakeTime("00:02", 5), "23:57");
  assert.deepEqual(U.addUniqueTime(["20:00", "08:00"], "8:0"), ["08:00", "20:00"]);
  assert.deepEqual(U.addUniqueTime(["20:00"], "07:30"), ["07:30", "20:00"]);
  assert.deepEqual(U.removeTime(["07:30", "20:00"], "07:30"), ["20:00"]);
  assert.equal(U.formatCountdown(42), "42 秒");
  assert.equal(U.formatCountdown(125), "02:05");

  // 3. Device state presentation across all 6 states
  const offline = U.getDevicePresentation({ state: "offline", agent_connected: false, last_probe_at: "2026-12-18T08:05:12+08:00" }, {}, { ip: "192.168.1.10" });
  assert.equal(offline.title, "已离线");
  assert.equal(offline.agentOnline, false);
  assert.ok(offline.detail.includes("探测 08:05"));

  const waking = U.getDevicePresentation({ state: "waking", agent_connected: false }, {}, {});
  assert.equal(waking.title, "唤醒中");
  assert.equal(waking.cssClass, "state-waking");

  const onlineNoAgent = U.getDevicePresentation({ state: "online", agent_connected: false }, {}, {});
  assert.equal(onlineNoAgent.title, "在线 · 未连 Agent");
  assert.equal(onlineNoAgent.agentOnline, false);

  const ready = U.getDevicePresentation({ state: "agent_ready", agent_connected: true, agent_last_seen: "2026-12-18T08:01:02+08:00" }, {}, {});
  assert.equal(ready.title, "在线 · 就绪");
  assert.equal(ready.agentOnline, true);

  const running = U.getDevicePresentation({ state: "running", agent_connected: true }, { running: true }, {});
  assert.equal(running.title, "运行中");
  assert.equal(running.isRunning, true);

  const countdown = U.getDevicePresentation(
    { state: "shutting_down", agent_connected: true },
    { running: false, power_countdown: { action: "sleep", remaining_seconds: 48 } },
    {},
  );
  assert.equal(countdown.title, "睡眠倒计时 48 秒");
  assert.equal(countdown.hasCountdown, true);
  assert.equal(countdown.agentOnline, true);
  previewLines.push(`设备态演示: ${ready.title} | ${running.title} | ${countdown.title}`);

  // 4. Task presentation with failure attribution
  const failedMaa = U.getTaskPresentation({
    name: "maa",
    display_name: "MAA",
    enabled: true,
    state: "failed",
    today_success_count: 1,
    daily_limit: 2,
    last_error: "启动后长时间未进入主界面",
    attribution: "[原因归纳] 检测到明日方舟大版本更新 2.4.01，疑似客户端未更新",
  });
  assert.equal(failedMaa.label, "失败");
  assert.equal(failedMaa.badgeClass, "status-red");
  assert.equal(failedMaa.quotaText, "今日 1/2");
  assert.ok(failedMaa.attribution.includes("2.4.01"));

  // 5. Log parsing, filtering & report attribution blocks
  const logsPayload = {
    session_logs: [
      "2026-12-18 08:00:01 | INFO | 批次任务开始",
      "2026-12-18 08:02:10 | WARNING | MAA 响应较慢",
    ],
    task_logs: {
      skyland_sign: ["2026-12-18 08:00:05 | INFO | 森空岛签到成功"],
      maa: ["2026-12-18 08:03:00 | ERROR | 客户端版本过旧"],
      maaend: ["2026-12-18 08:01:20 | DEBUG | 调试信息"],
    },
    last_report: {
      generated_at: "2026-12-18T08:04:00+08:00",
      sections: [
        "【任务汇总】\n森空岛：成功\nMAA：失败",
        "[原因归纳]\n明日方舟检测到新大版本 2.4.01，请更新游戏客户端后重试。",
      ],
    },
  };
  assert.equal(U.filterHubLogs(logsPayload, "all", "ALL").length, 5);
  assert.equal(U.filterHubLogs(logsPayload, "all", "INFO").length, 4);
  assert.equal(U.filterHubLogs(logsPayload, "all", "WARNING").length, 2);
  assert.equal(U.filterHubLogs(logsPayload, "all", "ERROR").length, 1);
  assert.equal(U.filterHubLogs(logsPayload, "maa", "ERROR")[0].message, "客户端版本过旧");

  // Mixed space-separated and ISO-T timestamps sort accurately
  const mixedLogs = U.filterHubLogs({
    session_logs: ["2026-12-18 08:05:00 | INFO | 后发生"],
    task_logs: { maa: ["2026-12-18T08:01:00+08:00 | INFO | 先发生"] },
  }, "all", "ALL");
  assert.equal(mixedLogs[0].message, "先发生");
  assert.equal(mixedLogs[1].message, "后发生");

  // 4-part Loguru parsing extracts source/clean message & deduplicates session_logs vs task_logs
  const loguruEntries = U.filterHubLogs({
    session_logs: [
      "2026-12-17 18:00:02 | WARNING | maa | 模拟器启动较慢",
      "2026-12-17 18:00:05 | INFO | skyland_sign | 森空岛签到完成",
    ],
    task_logs: {
      maa: ["2026-12-17 18:00:02 | WARNING | maa | 模拟器启动较慢"],
    },
  }, "all", "ALL");
  assert.equal(loguruEntries.length, 2);
  assert.equal(loguruEntries[0].source, "maa");
  assert.equal(loguruEntries[0].message, "模拟器启动较慢");
  assert.equal(loguruEntries[1].source, "skyland_sign");
  assert.equal(loguruEntries[1].message, "森空岛签到完成");

  const report = U.parseReportSections(logsPayload.last_report);
  assert.equal(report.available, true);
  assert.equal(report.blocks.length, 2);
  assert.equal(report.blocks[0].isAttribution, false);
  assert.equal(report.blocks[1].isAttribution, true);

  // 6. Shadow normalization, offline desired overlay & MAA/MaaEnd shared script helpers
  const rawShadow = {
    autogame: {
      reported: {
        revision: "rev-ag-1",
        data: {
          task_order: ["skyland_sign", "maa", "maaend"],
          system: { task_execution_mode: "parallel", completion_action: "sleep", stop_processes_after_completion: true },
          tasks: { maa: { enabled: true, daily_success_limit: 2 } },
          hub: { skip_on_major_game_update: false },
        },
      },
      desired: {
        patch: {
          system: { completion_action: "shutdown" },
          hub: { skip_on_major_game_update: true },
        },
      },
      pending: true,
    },
    maa: {
      reported: {
        script: "maa",
        available: true,
        revision: "rev-maa-1",
        version: "v6.23.4",
        client_type: "Official",
        profile_label: "配置方案",
        active_profile: "Default",
        profiles: [{ id: "Default", name: "Default" }, { id: "Activity", name: "活动方案" }],
        tasks: [
          {
            id: "5:Fight:活动关",
            task_type: "Fight",
            name: "活动关",
            enabled: true,
            category: "task",
            summary: "1-7 · 吃理智药",
            editable: true,
            fields: [
              { key: "StagePlan", label: "关卡名称", control: "stage_list", value: ["1-7"], options: [], readonly: false },
              { key: "UseMedicine", label: "吃理智药", control: "switch", value: true, options: [], readonly: false },
            ],
          },
        ],
      },
      desired: {
        active_profile: "Activity",
        tasks: [{ id: "5:Fight:活动关", enabled: true, fields: { StagePlan: ["DS-6"] } }],
      },
      pending: true,
    },
    maaend: {
      reported: {
        script: "maaend",
        available: true,
        revision: "rev-me-1",
        profile_label: "运行实例",
        active_profile: "inst-1",
        profiles: [{ id: "inst-1", name: "国服默认" }],
        tasks: [
          { id: "t1", name: "日常领取", enabled: true, category: "task", fields: [] },
          { id: "c1", name: "启动器检查", enabled: true, category: "control", fields: [] },
        ],
      },
      desired: null,
      pending: false,
    },
    summary: { autogame_pending: 2, maa_pending: 2, maaend_pending: 0, total_pending: 4 },
  };

  const normShadow = U.normalizeShadowResponse(rawShadow);
  assert.equal(normShadow.autogame.merged.system.completion_action, "shutdown");
  assert.equal(normShadow.autogame.merged.hub.skip_on_major_game_update, true);
  assert.equal(normShadow.maa.merged.active_profile, "Activity");
  assert.deepEqual(normShadow.maa.merged.tasks[0].fields[0].value, ["DS-6"]);
  assert.equal(normShadow.maa.merged.tasks[0].hasPendingPatch, true);

  const syncSummary = U.getPendingSyncSummary(rawShadow.summary, normShadow);
  assert.equal(syncSummary.hasPending, true);
  assert.equal(syncSummary.hasError, false);
  assert.equal(syncSummary.text, "有 4 项修改待 PC 上线自动同步");
  previewLines.push(`配置同步态: ${syncSummary.text}`);

  const errShadow = U.normalizeShadowResponse({
    autogame: { reported: { revision: "r1", data: {} }, desired: { patch: { system: { log_level: "DEBUG" } }, last_error: "权限不足" } },
    summary: { autogame_pending: 1, maa_pending: 0, maaend_pending: 0, total_pending: 1 },
  });
  const errSummary = U.getPendingSyncSummary({ autogame_pending: 1, total_pending: 1 }, errShadow);
  assert.equal(errSummary.hasError, true);
  assert.ok(errSummary.text.includes("权限不足"));

  const split = U.splitScriptTasks(normShadow.maaend.merged.tasks);
  assert.equal(split.primaryTasks.length, 1);
  assert.equal(split.controlTasks.length, 1);

  assert.deepEqual(U.addStageCandidate(["1-7"], "DS-6", true), ["DS-6"]);
  assert.deepEqual(U.addStageCandidate(["1-7"], "DS-6", false), ["1-7", "DS-6"]);
  assert.equal(U.formatActivityCandidateLabel({ stage: "DS-6", label: "DS-6 · 孤星复刻" }), "DS-6 · 孤星复刻");
  assert.equal(U.formatActivityCandidateLabel({ stage: "CW-8", label: "孤星复刻" }), "CW-8 · 孤星复刻");
  assert.equal(U.formatActivityCandidateLabel({ stage: "DS-7", label: "DS-7" }), "DS-7");

  // skyland_sign must NOT emit daily_success_limit or script_path; maa/maaend emit extended fields
  assert.equal(U.taskAllowsCustomDailyLimit("skyland_sign"), false);
  assert.equal(U.taskAllowsCustomDailyLimit("maa"), true);
  assert.equal(U.taskAllowsCustomDailyLimit("maa", { allow_custom_daily_limit: false }), false);
  assert.equal(U.taskAllowsFailureTimeout("maa"), false);
  assert.equal(U.taskAllowsFailureTimeout("maaend"), true);
  const agTasksPatch = U.buildAutogameTasksPatch(["skyland_sign", "maa", "maaend"], {
    skyland_sign: { enabled: true, daily_success_limit: 1, start_delay_seconds: 5, script_path: "ignore" },
    maa: { enabled: true, daily_success_limit: 3, start_delay_seconds: 10, script_path: "D:\\MAA\\MAA.exe" },
    maaend: { enabled: true, daily_success_limit: 2, start_delay_seconds: 0, failure_timeout_minutes: 20, allow_failure_timeout: true },
  });
  assert.deepEqual(agTasksPatch, {
    skyland_sign: { enabled: true, start_delay_seconds: 5 },
    maa: { enabled: true, daily_success_limit: 3, start_delay_seconds: 10, script_path: "D:\\MAA\\MAA.exe" },
    maaend: { enabled: true, daily_success_limit: 2, start_delay_seconds: 0, failure_timeout_minutes: 20 },
  });
  assert.deepEqual(
    U.serializePlanListValue(U.normalizePlanListValue([{ name: "固源岩", count: 50 }, { name: "", count: 3 }])),
    [{ name: "固源岩", count: 50 }],
  );
  assert.deepEqual(U.moveItemInOrder(["skyland_sign", "maa", "maaend"], "maa", -1), ["maa", "skyland_sign", "maaend"]);

  const patchBody = U.buildScriptTaskPatch(
    "maa",
    "Default",
    { id: "5:Fight:活动关", enabled: true, name: "活动关" },
    { StagePlan: ["DS-6"], UseMedicine: true },
    "rev-maa-1",
  );
  assert.deepEqual(patchBody, {
    script: "maa",
    active_profile: "Default",
    base_revision: "rev-maa-1",
    tasks: [{ id: "5:Fight:活动关", enabled: true, name: "活动关", fields: { StagePlan: ["DS-6"], UseMedicine: true } }],
  });

  // 7. Update Radar normalization (3 targets: arknights, endfield, maa_resource; MaaEnd excluded)
  const rawUpdates = {
    last_checked_at: "2026-12-18T08:30:00+08:00",
    targets: {
      arknights: {
        target: "arknights",
        name: "明日方舟",
        latest_version: "2.4.01",
        client_version: "2.4.01",
        res_version: "26-12-18-10-00",
        local_version: "2.3.80",
        has_update: true,
        major_pending: true,
        status: "major_update",
        checked_at: "2026-12-18T08:30:00+08:00",
        summary: "大版本强更，需更新客户端",
      },
      endfield: {
        target: "endfield",
        name: "明日方舟：终末地",
        latest_version: "1.1.0",
        local_version: "",
        pre_download_version: "1.2.0",
        has_update: false,
        major_pending: false,
        status: "up_to_date",
        checked_at: "2026-12-18T08:30:00+08:00",
      },
      maa_resource: {
        target: "maa_resource",
        name: "MAA 资源",
        latest_version: "2026-12-18 10:00:00",
        local_version: "2026-12-17 08:00:00",
        has_update: true,
        major_pending: false,
        status: "update_available",
        checked_at: "2026-12-18T08:30:00+08:00",
      },
      maaend: {
        target: "maaend",
        name: "MaaEnd",
        latest_version: "v1.2.0",
      },
    },
    pending_major_updates: {
      arknights: {
        target: "arknights",
        task_name: "maa",
        display_name: "明日方舟",
        old_version: "2.3.80",
        new_version: "2.4.01",
        detected_at: "2026-12-18T08:30:00+08:00",
        summary: "明日方舟检测到新大版本 2.4.01",
      },
    },
    activity_candidates: [
      { stage: "DS-6", activity: "孤星复刻", label: "DS-6" },
      { stage: "DS-7", activity: "孤星复刻", label: "DS-7" },
    ],
    notify_log_tail: [
      "[2026-12-18 08:00:00] [热更新] 旧事件",
      "渠道：official",
      "------------------------------------------------",
      "[2026-12-18 08:30:00] [大版本更新] 明日方舟大版本更新 2.3.80 -> 2.4.01",
      "版本：2.3.80 → 2.4.01",
      "------------------------------------------------",
    ],
  };

  const normUpdates = U.normalizeUpdatesResponse(rawUpdates);
  assert.equal(normUpdates.cards.length, 3);
  assert.equal(normUpdates.cards[0].canAck, true);
  assert.equal(normUpdates.cards[0].statusLabel, "大版本更新");
  assert.equal(normUpdates.cards[0].resVersion, "26-12-18-10-00");
  assert.equal(normUpdates.cards[0].localVersion, "2.3.80");
  assert.equal(normUpdates.cards[1].localVersion, "待同步");
  assert.equal(normUpdates.cards[1].localSynced, false);
  assert.ok(normUpdates.cards[1].note.includes("预下载：1.2.0"));
  assert.equal(normUpdates.cards[2].statusLabel, "有新版本");
  assert.equal(normUpdates.cards[2].canAck, true);
  assert.equal(normUpdates.pendingMajorUpdates.length, 1);
  assert.equal(normUpdates.activityCandidates[0].stage, "DS-6");

  // Grouped notify.log parsing: newest entry first, lines inside entry remain in normal order
  const notifyEntries = U.parseNotifyLogEntries(normUpdates.notifyLogTail);
  assert.equal(notifyEntries.length, 2);
  assert.equal(notifyEntries[0].category, "大版本更新");
  assert.equal(notifyEntries[0].title, "明日方舟大版本更新 2.3.80 -> 2.4.01");
  assert.deepEqual(notifyEntries[0].details, ["版本：2.3.80 → 2.4.01"]);
  assert.equal(notifyEntries[1].category, "热更新");
  assert.deepEqual(notifyEntries[1].details, ["渠道：official"]);
  previewLines.push(`更新记录倒序分组: ${notifyEntries.map((e) => `[${e.category}] ${e.title}`).join(" | ")}`);

  // Arknights hot_update status from wol/update_radar.py
  const hotUpdateNorm = U.normalizeUpdatesResponse({
    targets: {
      arknights: {
        target: "arknights",
        name: "明日方舟",
        latest_version: "2.4.01",
        local_version: "2.4.01",
        res_version: "26-12-18-12-00",
        status: "hot_update",
        has_update: false,
        major_pending: false,
      },
    },
  });
  assert.equal(hotUpdateNorm.cards[0].status, "hotfix");
  assert.equal(hotUpdateNorm.cards[0].statusLabel, "热更");
  assert.equal(hotUpdateNorm.cards[0].badgeClass, "status-amber");
  assert.equal(hotUpdateNorm.cards[0].hasUpdate, true);
  previewLines.push(`更新雷达卡片: ${normUpdates.cards.map((c) => `${c.title}[${c.statusLabel}]`).join(" / ")}`);

  // Explicit backend status "ok" must NOT be overridden by string versionDiff, and redundant summaries are cleaned
  const explicitOkNorm = U.normalizeUpdatesResponse({
    targets: {
      endfield: {
        target: "endfield",
        name: "明日方舟：终末地",
        latest_version: "1.7.2",
        local_version: "1.6.9",
        status: "ok",
        has_update: false,
        major_pending: false,
        summary: "当前版本 1.7.2",
      },
      arknights: {
        target: "arknights",
        name: "明日方舟",
        latest_version: "2.7.01",
        local_version: "2.7.01",
        res_version: "26-12-18-10-00",
        status: "ok",
        has_update: false,
        summary: "客户端 2.7.01 · 资源 26-12-18-10-00",
      },
    },
  });
  assert.equal(explicitOkNorm.cards[1].status, "up_to_date");
  assert.equal(explicitOkNorm.cards[1].hasUpdate, false);
  assert.equal(explicitOkNorm.cards[1].statusLabel, "最新");
  assert.equal(explicitOkNorm.cards[1].note, "");
  assert.equal(explicitOkNorm.cards[0].note, "资源版本 26-12-18-10-00");

  const ackedNorm = U.normalizeUpdatesResponse({
    targets: {
      endfield: {
        target: "endfield",
        latest_version: "1.7.2",
        local_version: "1.6.9",
        acked_version: "1.7.2",
        pre_download_version: "1.8.0",
        status: "ok",
        has_update: false,
        summary: "开放预下载 1.8.0",
      },
    },
  });
  assert.equal(ackedNorm.cards[1].note, "预下载：1.8.0 · 已标记更新");

  const labelNorm = U.normalizeUpdatesResponse({
    targets: {
      maa_resource: {
        target: "maa_resource",
        name: "MAA 资源",
        latest_version: "2026-12-23 20:25:03.000",
        display_version: "跨年欢庆·中坚#1224",
        local_version: "2026-12-18 13:01:48.000",
        local_display_version: "未许之地·复刻#1216",
        status: "update_available",
        has_update: true,
        summary: "适配活动：未许之地·复刻",
      },
    },
  });
  assert.equal(labelNorm.cards[2].remoteDisplayVersion, "跨年欢庆·中坚#1224");
  assert.equal(labelNorm.cards[2].localDisplayVersion, "未许之地·复刻#1216");
  assert.ok(labelNorm.cards[2].note.includes("更新 12-23 20:25"));

  // 8. Non-reentrant serial poller guarantees zero overlapping runs
  let activeConcurrent = 0;
  let maxConcurrent = 0;
  let runCount = 0;
  const poller = U.createSerialPoller(async () => {
    activeConcurrent += 1;
    maxConcurrent = Math.max(maxConcurrent, activeConcurrent);
    runCount += 1;
    await new Promise((resolve) => setTimeout(resolve, 25));
    activeConcurrent -= 1;
  }, () => 5000);

  const p1 = poller.start();
  const p2 = poller.triggerNow(false); // called while p1 is still in flight
  assert.equal(poller.isInFlight(), true);
  await Promise.all([p1, p2]);
  await new Promise((resolve) => setTimeout(resolve, 40));
  poller.stop();
  assert.equal(maxConcurrent, 1);
  assert.equal(runCount, 2);
  previewLines.push(`串行轮询并发峰值: ${maxConcurrent} (总执行 ${runCount} 次，零重入)`);

  process.stdout.write("=== Mobile PWA Hub Utils Verification Preview ===\n");
  for (const line of previewLines) {
    process.stdout.write(`- ${line}\n`);
  }
  process.stdout.write("mobile pwa hub_utils checks passed\n");
}

runAllTests().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
