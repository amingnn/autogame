"use strict";

const assert = require("node:assert/strict");
const {
  escapeHtml,
  taskTimeStatusClass,
  taskStatusPresentation,
  computeWolWakeTime,
  filterLogEntries,
  formatHubConnectivity,
  formatAgentStatus,
  resolveScheduleMode,
  normalizeDesktopUpdates,
} = require("../autogame/desktop/ui/status_utils.js");

const maa = { name: "maa", state: "completed", enabled: true, daily_success_count: 1, daily_success_limit: 2 };
const success = "2026-11-24 05:00:00";
const at = (value) => new Date(`${value}+08:00`);

assert.equal(taskTimeStatusClass(maa, success, at("2026-11-24T16:59:00")), "status-green");
assert.equal(taskTimeStatusClass(maa, success, at("2026-11-24T17:00:00")), "status-blue");
assert.equal(taskTimeStatusClass(maa, success, at("2026-11-27T03:59:00")), "status-blue");
assert.equal(taskTimeStatusClass(maa, success, at("2026-11-27T04:00:00")), "status-yellow");
assert.equal(taskTimeStatusClass(maa, success, at("2026-11-28T03:59:00")), "status-yellow");
assert.equal(taskTimeStatusClass(maa, success, at("2026-11-28T04:00:00")), "status-yellow");
assert.equal(taskTimeStatusClass(maa, success, at("2026-11-29T03:59:59")), "status-yellow");
assert.equal(taskTimeStatusClass(maa, success, at("2026-11-29T04:00:00")), "status-red");

const todayRun = { ...maa, last_success_at: "2026-11-25 05:00:00" };
assert.deepEqual(
  { ...taskStatusPresentation(todayRun, at("2026-11-25T16:59:00")) },
  { label: "已运行", className: "status-green" },
);
assert.deepEqual(
  { ...taskStatusPresentation(todayRun, at("2026-11-25T17:00:00")) },
  { label: "等待执行", className: "status-blue" },
);
assert.deepEqual(
  { ...taskStatusPresentation({ ...todayRun, daily_success_count: 2 }, at("2026-11-28T12:00:00")) },
  { label: "已完成", className: "status-green" },
);

const skyland = { name: "skyland_sign", enabled: true, state: "pending", daily_success_count: 0, daily_success_limit: 1 };
assert.equal(taskTimeStatusClass(skyland, "2026-11-25 05:00:00", at("2026-11-25T17:00:00")), "status-green");
assert.equal(taskTimeStatusClass(skyland, "2026-11-24 05:00:00", at("2026-11-25T17:00:00")), "status-blue");
assert.equal(taskTimeStatusClass(skyland, "2026-11-23 05:00:00", at("2026-11-25T17:00:00")), "status-yellow");
assert.equal(taskTimeStatusClass(skyland, "2026-11-22 05:00:00", at("2026-11-25T17:00:00")), "status-red");

assert.equal(computeWolWakeTime("07:00", 5), "06:55");
assert.equal(computeWolWakeTime("00:02", 5), "23:57");
assert.equal(computeWolWakeTime("12:30", 0), "12:30");
assert.equal(computeWolWakeTime("invalid", 5), "");

const sampleLogs = [
  { level: "DEBUG", message: "d" },
  { level: "INFO", message: "i" },
  { level: "WARNING", message: "w" },
  { level: "ERROR", message: "e" },
];
assert.equal(filterLogEntries(sampleLogs, "ALL").length, 4);
assert.equal(filterLogEntries(sampleLogs, "INFO").length, 3);
assert.equal(filterLogEntries(sampleLogs, "WARNING").length, 2);
assert.equal(filterLogEntries(sampleLogs, "ERROR").length, 1);

assert.equal(escapeHtml('<script>"a&b"</script>'), "&lt;script&gt;&quot;a&amp;b&quot;&lt;/script&gt;");

const hubOnline = formatHubConnectivity({ status: "online", latency_ms: 12, url: "http://192.168.1.10:28864" });
assert.equal(hubOnline.visible, true);
assert.equal(hubOnline.className, "is-online");
assert.equal(hubOnline.text, "在线 · 12ms");

const hubOffline = formatHubConnectivity({ status: "offline", error: "timeout" });
assert.equal(hubOffline.className, "is-offline");
assert.equal(hubOffline.text, "离线");
assert.equal(hubOffline.tooltip, "timeout");

assert.equal(formatHubConnectivity({ status: "disabled" }).text, "已停用");
assert.equal(formatHubConnectivity({ status: "unconfigured" }).visible, false);

const agentConnected = formatAgentStatus({ running: true, pid: 1234, hub_connected: true });
assert.equal(agentConnected.className, "is-online");
assert.equal(agentConnected.text, "运行中 · 已连中枢");
assert.equal(formatAgentStatus({ running: true, pid: 1234, hub_connected: false }).text, "运行中");
assert.equal(formatAgentStatus({ running: false }).text, "未运行");

assert.equal(resolveScheduleMode({ schedule_mode: "nas" }), "nas");
assert.equal(resolveScheduleMode({ schedule_mode: "local" }), "local");
assert.equal(resolveScheduleMode({ hub: { enabled: true } }), "nas");
assert.equal(resolveScheduleMode({}), "nas");

const deskUpdates = normalizeDesktopUpdates({
  mode: "hub",
  last_checked_at: "2026-12-25T12:46:17+08:00",
  targets: {
    arknights: { latest_version: "2.8.01", local_version: "2.8.01", res_version: "26-12-23", status: "ok" },
    endfield: { latest_version: "1.7.2", local_version: "", status: "ok" },
    maa_resource: {
      latest_version: "2026-12-23 20:25:03.000",
      display_version: "跨年欢庆·中坚#1224",
      local_version: "2026-12-18 13:01:48.000",
      local_display_version: "未许之地·复刻#1216",
      has_update: true,
      status: "update_available",
      summary: "适配活动：未许之地·复刻",
      url: "https://github.com/MaaAssistantArknights/MaaResource",
    },
  },
});
assert.equal(deskUpdates.mode, "hub");
assert.equal(deskUpdates.hasAnyUpdate, true);
assert.equal(deskUpdates.hasMajorUpdate, false);
assert.equal(deskUpdates.cards[1].localDisplayVersion, "待同步");
assert.equal(deskUpdates.cards[2].remoteDisplayVersion, "跨年欢庆·中坚#1224");
assert.equal(deskUpdates.cards[2].localDisplayVersion, "未许之地·复刻#1216");
assert.equal(deskUpdates.cards[2].canAck, true);
assert.ok(deskUpdates.cards[2].note.includes("更新 12-23 20:25"));

process.stdout.write("desktop status boundary checks passed\n");
