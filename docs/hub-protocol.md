# AutoGame 中枢通信与配置契约

本文档定义 NAS 中枢（`wol/`）、PC 轻量后台 Agent（`autogame/agent/`）、PC 桌面端（`autogame/desktop/`）与手机端 PWA（`wol/static/`）之间的接口、数据结构与安全边界。

## 1. 服务端口与环境变量（NAS 中枢）

- 默认监听端口：`28864`（手机九宫格 `A-U-T-O-G`，可通过 `WOL_LISTEN_PORT` 覆盖）。
- `wol/` 保持零第三方依赖（纯 Python 标准库），兼容原有 `network_mode: host` 部署与 `/api/*` 路由。
- 新增环境变量：
  - `WOL_SERVER_CHAN_ENABLED`：更新雷达 Server 酱推送开关，代码默认值 `"true"`；开发/测试环境显式设为 `"false"`，仅写入 `notify.log`。
  - `WOL_SERVER_CHAN_KEY`：Server 酱 Key（可选，也可由网页配置或 PC 同步；读取接口脱敏为 `********`）。
  - `WOL_AUTO_PROBE`：是否启用 NAS 后台轻量定时探测 PC 状态，默认 `"true"`。
  - `WOL_PROBE_INTERVAL_SECONDS`：定时探测间隔秒数，默认 `30`；填 `0` 关闭，启用时范围 `10..3600`。稳态零写盘，在线转离线需二次确认防抖。
  - `WOL_RADAR_INTERVAL_MINUTES`：更新雷达巡检间隔分钟数，默认 `30`。
  - `WOL_ARKNIGHTS_CHANNEL`：明日方舟渠道，`official`（默认）或 `bilibili`。
  - `WOL_ENDFIELD_CHANNEL` / `WOL_ENDFIELD_SUB_CHANNEL`：终末地渠道，默认 `1` / `1`。
  - `WOL_HTTP_PROXY`：可选 HTTP 代理地址（用于 GitHub / MAA OTA 加速）。
  - `WOL_GITHUB_PROXY_PREFIX`：可选 GitHub 镜像前缀（如 `https://ghproxy.net/`）。
- 持久化文件（位于 `WOL_DATA_DIR`，默认 `/app/data`）：
  - `wol-config.json`：WOL 配置、调度计划、设备在线态与历史记录。
  - `hub-shadow.json`：PC 上报的配置快照（Reported）、双游戏与 MAA 资源本地版本（`local_versions`）、手机端待同步补丁（Desired）与待执行指令队列。
  - `update-radar.json`：三方版本快照（明日方舟、终末地、MAA 资源）、未处理大版本标记、活动关候选、已确认版本（`acked_version`）与推送去重记录。
  - `notify.log`：纯文本更新与中枢通知日志（无论 Server 酱是否开启，均完整写入）。

## 2. NAS 中枢 HTTP API

除 `GET /api/health` 外，设置 `WOL_TOKEN` 时所有 `/api/*` 均须校验 `X-WOL-Token` 或 `Authorization: Bearer <token>`。响应格式统一为 `{"ok": true, "data": ..., "message": ...}` 或 `{"ok": false, "error": ...}`。

### 2.1 兼容保留接口

- `GET /api/health`：返回 `{ ok, service: "autogame-hub", port, auth_required, now }`。
- `GET /api/config` / `PUT /api/config`：读写 WOL、中枢定时调度、定时探测间隔（`probe_interval_seconds`）、Server 酱开关/Key、更新雷达渠道与代理参数。非 PC 来源修改定时计划字段时自动写入影子队列同步回 PC `hub` 配置与 `data/schedule.json`；`shutdown_verify_seconds`（`0..86400`）自动跟随 PC `system.completion_action_delay_seconds` 同步（PWA 不再单独展示）。
- `POST|PUT /api/schedule`：接收 PC 同步的计划时间、调度模式、默认完成动作与物理网卡信息；`nas` 模式下 `lead_minutes == 0`（默认）时到达 `schedule_times` 直接入队 `run_all` 并在 Agent 离线时立即发送 WOL 开机（设为 `> 0` 时可在 `wol_times` 提前发 WOL 预唤醒，到点再入队执行；Agent 已在线则直接派发），`local` 模式仍按 `wol_times` 提前发送 WOL。
- `POST /api/wake`：立即发送 WOL 魔术包（仅唤醒不执行任务）。
- `POST /api/event`：接收 PC 生命周期事件（`session_started`、`power_scheduled`、`power_canceled`、`session_completed`、`agent_online`、`agent_offline`）。`power_scheduled` 显式传入 `delay_seconds` 时直接以此作为离线校验等待秒数，省略时回退至已同步的 `completion_action_delay_seconds` / `shutdown_verify_seconds`。
- `POST /api/probe`：立即主动探测 PC 在线状态（Agent 存活时不会因无 raw socket 权限误覆写为离线）。

### 2.2 手机端 / 控制面接口

- `GET /api/dashboard`：手机端聚合快照，返回：
  - `wol`：WOL 与定时调度配置、`next_wake_at`（`lead_minutes == 0` 时等同 `next_schedule_at`，`> 0` 时为提前唤醒时间）与 `next_schedule_at`（下次计划执行时间）；
  - `device`：`state`（`offline` / `waking` / `online` / `agent_ready` / `running` / `shutting_down`）、`detail`、`agent_connected`、`agent_last_seen`、`last_probe_at`、`probe_interval_seconds`；
  - `batch`：`running`、`started_at`、`power_countdown`（`{ action, remaining_seconds, execute_at }` 或 `null`）；
  - `tasks`：任务状态卡片数组（`name`, `display_name`, `enabled`, `state`, `today_success_count`, `daily_limit`, `last_success_at`, `last_message`, `last_error`, `attribution`）；
  - `autogame_defaults`：从 Reported + Desired 合并出的默认完成动作（`completion_action`, `stop_processes_after_completion`, `server_chan_enabled`, `task_order`, `tasks`）；
  - `pending_commands`：尚未被 PC 消费的待执行指令列表；
  - `shadow_status`：`{ autogame_pending, maa_pending, maaend_pending, total_pending }`；
  - `update_radar`：三方版本摘要、`pending_major_updates`、`activity_candidates`；
  - `server_now`。
- `POST /api/wake-and-run`：
  - 请求体：`{ task_name?: str | null, completion_action?: "none"|"sleep"|"hibernate"|"shutdown", stop_processes?: bool, server_chan_enabled?: bool, ttl_seconds?: int }`（默认 `ttl_seconds=600`）。
  - 行为：写入带有效期的 `run_all`（`task_name` 为空）或 `run_task` 指令；若 Agent 在线立即唤醒长轮询派发，否则立即发送 WOL 魔术包等待 PC 上线领取。
- `POST /api/control`：
  - 请求体：`{ action: "run_all"|"run_task"|"stop_task"|"stop_all"|"kill_processes"|"cancel_power"|"capture_screenshot", task_name?: str, completion_action?: str, completion_action_once?: bool, stop_processes?: bool, server_chan_enabled?: bool, ttl_seconds?: int }`。
  - 行为：生成唯一 `request_id` 入队并立即唤醒等待中的 Agent 长轮询。
- `GET /api/logs`：支持 `?task=all|skyland_sign|maa|maaend&level=ALL|INFO|WARNING|ERROR&limit=200`，返回 `{ session_logs, task_logs, last_report }`。
- `GET /api/screenshot`：返回内存缓存的最新单张按需截图 `{ available, captured_at, content_type, data_base64, width, height, error }`（不保存历史截图）。
- `GET /api/shadow`：返回游伴与 MAA/MaaEnd 的 Reported 快照、Desired 待同步补丁与 `local_versions`。
- `POST /api/shadow/report`：供独立运行（非 Agent 常驻）的桌面端在保存配置后上报脱敏配置快照、本地版本与物理网卡信息，不改变 `agent_connected` 状态。
- `PUT /api/shadow/autogame`：提交游伴配置补丁 `{ patch: { system?, tasks?, task_order?, hub? }, base_revision? }`；PC 在线立即下发 `apply_config`，离线暂存。PC 应用 `hub` 计划补丁时同步更新 `data/schedule.json`。
- `PUT /api/shadow/script`：提交脚本配置补丁 `{ script: "maa"|"maaend", active_profile?, tasks?: [{ id, enabled?, name?, fields?: {} }], base_revision? }`；PC 在线立即下发，离线暂存。
- `DELETE /api/shadow/pending`：支持 `?scope=all|autogame|maa|maaend`，丢弃未同步的暂存修改。
- `GET /api/updates`：返回完整三方更新雷达数据与 `notify_log_tail`。
- `POST /api/updates/check`：立即执行一次更新雷达巡检。
- `POST /api/updates/ack`：请求体 `{ target: "arknights"|"endfield"|"maa_resource" }`，记录 `acked_version` 并清除未处理更新提醒标记（MaaEnd 与 MAA 本体自动更新，不纳入手动更新控制）。

### 2.3 PC Agent 出站接口（PC → NAS）

请求体上限提升至 `2 MiB`（兼容单张压缩截图上传）。

- `POST /api/agent/heartbeat`：上报 `{ agent_id, hostname, version, started_at, batch_running, power_countdown, tasks, logs_delta, task_logs_delta, last_report?, autogame_config?: { revision, data }, script_configs?: { maa?, maaend? }, tool_versions?: { maa?, maaend? }, local_versions?: { arknights?, endfield?, endfield_source?, endfield_launcher?, endfield_launcher_source?, maa_resource?, maa_resource_label? }, detected_network?: { mac, ip, broadcast } }`。
  - PC 端 `autogame/agent/local_versions.py` 只读探测并缓存本地版本至 `data/local-versions.json`（MAA 资源读取 `resource/version.json`；明日方舟仅在模拟器端口监听时本机通过 ADB 查询 `versionName` 或读取 MAA 日志尾部，绝不上报 ADB 路径/地址；终末地优先读取运行中 `Endfield.exe` 目录及上两级启动器配置中的显式游戏版本字段，未命中时兜底读取 `HKCU\Software\Hypergryph\Endfield` 的 `hg_warm_up_once_h*` PlayerPrefs 标记，并同步探测 `Launcher.exe` PE 文件版本/版本子目录作为 `endfield_launcher` 对照字段，不再读取 `Endfield.exe` 的 Unity 引擎 PE 版本号，中枢与雷达同步过滤 `20xx.*` 引擎版本）。
  - NAS 中枢（`wol/update_radar.py`）与桌面端直检（`autogame/desktop/updates.py`）在检查终末地游戏版本时同步记录 `client_version`、`pre_patch_version`，并旁路探测鹰角启动器接口（`api/launcher/get_latest?appcode=abYeZZ16BPluCFyT`）记录 `launcher_latest_version` / `launcher_latest_build`；启动器字段仅作观测展示，不触发 `major_pending`。
  - 检测到 `config.yaml` 磁盘修订变化且当前空闲时，Agent 先重载配置再生成快照，避免旧内存数据配新 hash；PC 端 `hub` 计划发生变更且无待下发补丁时自动反向同步到 `wol-config.json`。
- `POST /api/agent/poll`：长轮询 `{ agent_id, timeout_seconds?: 1..30, ack_ids?: [str] }`，服务端通过 `threading.Condition` 挂起，有新指令或待同步配置补丁时立即返回 `{ commands, pending_config, update_radar_summary }`。
- `POST /api/agent/ack`：回执 `{ request_id, status: "accepted"|"completed"|"failed", message?, applied_revision?, script_applied? }`。
- `POST /api/agent/screenshot`：上传 `{ request_id, captured_at, width, height, data_base64, error? }`。

## 3. PC 端配置模型扩展（`autogame/config.py`）

`Config` 顶层新增 `hub: HubConfig`：

```yaml
hub:
  enabled: false
  url: ""                         # 如 http://192.168.1.10:28864
  token: ""                       # SecretStr，日志和接口脱敏
  lead_minutes: 0                 # 提前唤醒分钟数（0 为到点直接开机并运行，>0 时提前发送 WOL）
  schedule_mode: "nas"            # nas（中枢调度，默认） / local（无中枢本机计划任务兜底）
  scheduled_times: []             # 如 ["08:00", "20:00"]
  scheduled_completion_action: "sleep"
  skip_on_major_game_update: false
```

当 `hub.url` 为空且旧 `data/schedule.json` 存在 `wol_sync.url` 时，自动兼容迁移。

## 4. 统一脚本配置视图契约（MAA & MaaEnd）

PC 端将 MAA（`config/gui.new.json`）与 MaaEnd（`config/mxu-MaaEnd.json`）解析为同构视图供手机端复用同一套「实例/方案切换 → 任务导航列表 → 点进任务详情」页面：

```json
{
  "script": "maa",
  "available": true,
  "revision": "sha256前16位",
  "version": "v6.23.4",
  "client_type": "Official",
  "profile_label": "配置方案",
  "active_profile": "Default",
  "profiles": [{ "id": "Default", "name": "Default" }],
  "tasks": [
    {
      "id": "5:Fight:活动关",
      "task_type": "Fight",
      "name": "活动关",
      "default_name": "刷理智",
      "enabled": true,
      "category": "task",
      "summary": "DS-6 · 吃理智药",
      "editable": true,
      "fields": [
        {
          "key": "StagePlan",
          "label": "关卡名称",
          "control": "stage_list",
          "value": ["DS-6"],
          "options": [],
          "readonly": false
        }
      ]
    }
  ]
}
```

支持的 `control` 控件类型：`switch`、`number`、`text`、`select`、`checkbox`、`stage_list`、`plan_list`、`room_list`、`readonly`。

### 4.1 MAA（`config/gui.new.json`）真实映射与脱敏边界
- 顶层 `Current` 为当前方案名，`Configurations.<方案>.TaskQueue` 为有序任务列表，`Update.Name` 为本地版本，`Configurations.<方案>.Gui.RuntimeSettings.ClientType` 为区服（`Official` / `Bilibili`）。
- 完整覆盖 `StartUpTask`、`RecruitTask`、`InfrastTask`、`MallTask`、`FightTask`（支持多个同类型实例，靠索引+类型+名称定位，核心字段 `StagePlan`、`IsStageManually`、`UseMedicine`、`MedicineCount`、`UseExpireMedicineForActivity`、`UseExpiringMedicine`、`MedicineExpireDays`、`UseStone`、`StoneCount`、`EnableTimesLimit`、`TimesLimit`、`Series`）、`DepotMaintainTask`（含 `SkipDuringActivity` 与 `PlanList`）、`AwardTask`、`UserDataUpdateTask`。
- **严禁读取、上传或修改**：`Gui.ExternalNotification`、`Gui.RemoteControl`、`Gui.ConnectSettings`、`Gui.ThirdParty`、`Update.GitHubToken`、`Update.MirrorChyanCdk`。

### 4.2 MaaEnd（`config/mxu-MaaEnd.json`）真实映射与脱敏边界
- 顶层 `instances` 为实例列表，`settings.autoStartInstanceId` 为自动启动实例 ID（切换时同步更新 `lastActiveInstanceId`）。
- 每个任务含 `id`、`taskName`、`enabled`、`enabledByController`、`optionValues`（字段自带 `type`: `switch`/`select`/`checkbox`/`input`）；写回 `enabled` 时同步更新 `enabledByController[instance.controllerName]`。
- 任务中文名、选项标签与下拉/多选候选项优先从脚本目录 `tasks/*.json`、`interface.json` 与 `locales/interface/zh_cn.json` 解析；`__MXU_*` 控制步骤标记 `category: "control"` 默认折叠。
- **严禁读取、上传或修改**：`settings.mirrorChyan`。

### 4.3 安全写回红线
- 仅在对应脚本进程未运行时执行写回；
- 写回前自动创建 `.bak` 备份文件，并使用同目录临时文件原子替换；
- 路径或类型校验失败时拒绝写入并上报可读错误，不破坏原配置文件。

## 5. PC 端 Agent 与桌面端本机协同（Local IPC）

- `main.py --agent` 启动轻量后台常驻进程（无 `pywebview`），写入 `data/agent-ipc.json`（`{ pid, port, token, started_at }`），仅监听 `127.0.0.1:<随机端口>`，使用 `X-Agent-Token` 鉴权。
- 桌面端启动时默认先通过 `ensure_agent_running()` 静默拉起并附着到唯一后台 Agent；关闭窗口时依据 `system.close_window_action`（`"tray"` 默认保留后台常驻 / `"exit"` 通知退出）处理生命周期。
- 托盘右键菜单与桌面端设置页均支持重启/退出后台 Agent，对应本机 IPC 接口 `POST /ipc/restart` 与 `POST /ipc/shutdown`（重启在释放 `agent-instance` 文件锁后再拉起新进程）。
