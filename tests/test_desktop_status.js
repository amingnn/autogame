"use strict";

const assert = require("node:assert/strict");
const {
  taskTimeStatusClass,
  taskStatusPresentation,
  computeWolWakeTime,
  filterLogEntries,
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

process.stdout.write("desktop status boundary checks passed\n");
