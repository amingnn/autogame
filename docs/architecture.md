# AutoGame 项目架构说明

本文档按照当前代码实现编写。代码标识符使用英文，中文用于页面、日志、注释和文档。文档只说明主要类和公共函数，不展开模块内部辅助函数。

`autogame/` 是应用内部 Python 包，用于建立清晰的模块边界，不表示项目必须发布为第三方软件包。日常使用以桌面应用「游伴」与轻量后台常驻 Agent 为主，底层统一经由根目录的 `main.py` 启动（默认打开桌面窗口，`--agent` 进入后台常驻模式，`-a` 进入无界面单次自动化模式）。

## 1. 目录结构

```text
autogame-repo/
├── main.py                         # 统一启动入口（桌面端 / 后台 Agent / 无界面自动化）
├── config.yaml                     # 本机正式配置（不提交）
├── examples/
│   └── config.example.yaml         # 完整配置模板（含 hub 配置段，默认端口 28864）
├── autogame/
│   ├── config.py                   # 用户配置模型（含 HubConfig 迁移）与 AppPaths 路径定义
│   ├── config_store.py             # config.yaml 注释保留、掩码保护与原子保存
│   ├── models.py                   # 任务运行状态模型
│   ├── registry.py                 # 受信任任务注册表与集中元信息
│   ├── task_policy.py              # 每日成功额度与北京时间重置周期
│   ├── report_time.py              # 北京时间时区与报告时间格式化
│   ├── report_builder.py           # 共享批量报告构建器与游戏大版本失败归因
│   ├── batch_executor.py           # 共享串行/并行批量任务编排引擎
│   ├── task_manager.py             # 共享任务生命周期核心
│   ├── logger.py                   # Loguru 配置与 7 日清理
│   ├── notify.py                   # SessionReport 与 Server 酱推送
│   ├── agent/                      # PC 轻量后台常驻 Agent（不导入 pywebview）
│   │   ├── client.py               # 出站 HTTP 客户端（心跳、长轮询、回执、截图上传）
│   │   ├── runner.py               # Agent 主事件循环、指令消费、断线与休眠唤醒重连
│   │   ├── local_ipc.py            # 本机回环 IPC 服务（127.0.0.1 + X-Agent-Token）
│   │   ├── tray.py                 # Windows 纯 ctypes 系统托盘（非 Windows 优雅降级）
│   │   ├── screenshot.py           # 按需低体积 JPEG 桌面截图（不留存历史文件）
│   │   └── config_sync.py          # 游伴与 MAA/MaaEnd 配置影子快照上报与补丁应用
│   ├── automation/
│   │   ├── runner.py               # 无界面自动化会话（含大版本更新跳过策略）
│   │   ├── scheduler.py            # NAS 中枢调度 / 本机 Windows 计划任务双模式管理
│   │   └── wol_sync.py             # 物理网卡探测、中枢计划同步、连通测试与事件上报
│   ├── desktop/
│   │   ├── app.py                  # pywebview 窗口、后台事件循环与 Agent 协同生命周期
│   │   ├── bridge.py               # 页面受控接口、本机 Agent IPC 转发与自启脚本调用
│   │   └── ui/
│   │       ├── index.html          # 页面结构（概览 / 任务 / 计划 / 设置）
│   │       ├── status_utils.js     # 纯状态着色、中枢/Agent 状态与调度模式工具（浏览器/Node 共用）
│   │       ├── app.js              # 状态展示与页面交互
│   │       ├── app.css             # 页面样式
│   │       └── assets/             # 应用与任务图标
│   ├── runtime/
│   │   ├── process.py              # Windows 进程启动、跟踪与树清理
│   │   ├── completion.py           # 完成后目标进程清理
│   │   ├── log_reader.py           # 基于字节偏移的完整行增量日志读取
│   │   ├── state_store.py          # 状态文件加锁与原子保存
│   │   ├── execution_lock.py       # 跨进程执行锁
│   │   ├── volume.py               # Windows Core Audio 运行时静音控制
│   │   └── power.py                # Windows 电源操作（睡眠/休眠/关机）
│   └── tasks/
│       ├── maa.py                  # MAA 任务与更新/错误特征检测
│       ├── maa_config.py           # MAA gui.new.json 解析、脱敏与安全原子补丁器
│       ├── maaend.py               # MaaEnd 任务与维护/更新特征检测
│       ├── maaend_config.py        # MaaEnd mxu-MaaEnd.json 解析、脱敏与安全原子补丁器
│       ├── core/
│       │   ├── base.py             # 任务协议和公共结果模型
│       │   └── process_script.py   # 通用外部脚本任务适配器
│       └── skyland_sign/           # 森空岛签到任务
│           ├── adapter.py          # 生命周期适配
│           ├── service.py          # 多账号签到与 Token 刷新
│           ├── client.py           # 森空岛 HTTP 客户端
│           ├── token_store.py      # Token 读取和保存
│           └── security_sm.py      # 设备标识签名实现
├── wol/                            # 独立 NAS 中枢 Docker 服务（纯标准库，默认端口 28864）
│   ├── Dockerfile                  # 镜像定义
│   ├── docker-compose.yml          # host 网络部署模板
│   ├── wake.py                     # 魔术包构造、多广播发送与时间偏移
│   ├── probe.py                    # 二层 ARP / ICMP / TCP 在线探测
│   ├── store.py                    # wol-config.json 持久化与轻量调度视图
│   ├── shadow_store.py             # hub-shadow.json 配置影子与待执行指令队列
│   ├── update_radar.py             # 四方游戏/脚本版本巡检与活动关候选解析
│   ├── hub_notify.py               # notify.log 写入与可选 Server 酱推送
│   ├── service.py                  # 设备状态机、长轮询唤醒、中枢定时调度与聚合快照
│   ├── http_api.py                 # 多线程 HTTP JSON API 与静态页托管
│   ├── server.py                   # CLI 入口与兼容导出
│   └── static/                     # 响应式手机端 PWA（index.html / app.js / app.css / hub_utils.js / manifest.json）
├── data/                           # 本地运行数据（含 agent-ipc.json），不提交版本库
├── logs/                           # 主日志与通知日志，不提交版本库
├── scripts/                        # Windows 快捷方式、静默启动、Agent 自启与计划任务脚本
│   ├── create-shortcut.ps1         # 生成桌面「游伴」快捷方式
│   ├── launch-desktop.vbs          # 无黑框启动桌面端
│   ├── launch-agent.vbs            # 无黑框启动后台 Agent
│   ├── register-agent-startup.ps1  # 注册/取消/查询后台 Agent 登录自启
│   └── register-autogame-task.ps1  # 管理本机 Windows 计划任务
└── tests/                          # 单元测试、回归与端到端测试
```

源码只存在于 `autogame/` 与 `wol/`。配置、状态、Token、锁和日志均不放入源码包。

## 2. 依赖关系

```mermaid
flowchart TD
    A["main.py"] --> B{"启动参数"}
    B -->|"默认"| C["desktop/app.py"]
    B -->|"--agent"| M["agent/runner.py"]
    B -->|"-a / --automation"| D["automation/runner.py"]
    C --> E["DesktopBridge"]
    E -->|"本机 IPC（Agent 存活时）"| N["agent/local_ipc.py"]
    E -->|"独立模式"| F["TaskManager"]
    N --> M
    M --> F
    M --> O["agent/client.py / config_sync.py"]
    M --> K["batch_executor / report_builder"]
    C --> K
    D --> K
    D --> F
    F --> G["registry.py"]
    G --> H["tasks/"]
    H --> I["runtime/"]
    F --> J["StateStore / ExecutionLock"]
    O -->|"HTTP 心跳 + 长轮询"| P["wol/ NAS 中枢（28864）"]
    Q["手机端 PWA（wol/static/）"] --> P
```

依赖方向保持单向：

- 桌面批量运行、后台 Agent 与无界面自动化共用 `batch_executor.py`、`report_builder.py` 与 `TaskManager`；
- `TaskManager` 不导入桌面、Agent 或自动化层；
- 后台 Agent（`--agent`）与自动化模式（`-a`）均延迟导入，不创建桌面窗口或加载 `pywebview`；
- 任务模块通过 `runtime/` 使用进程、日志和锁能力；
- `wol/` 与 PC 端完全通过 HTTP JSON 契约通信（详见 [docs/hub-protocol.md](hub-protocol.md)），保持零第三方依赖。

## 3. 启动流程

### 3.1 `main.py`

- `main()`：根据启动参数路由至三种模式：
  - 默认：加载 `config.yaml` 并启动桌面应用「游伴」；
  - `--agent`（可选 `--no-tray`）：延迟导入 `autogame.agent.runner.run_agent`，启动轻量后台常驻进程（不加载 `pywebview`）；
  - `-a` / `--automation`（可选 `-s`、`--completion-action-once`、`--config-override`）：延迟导入并运行单次无界面自动化会话。

### 3.2 桌面模式（支持本机 IPC 协同）

```text
读取配置 -> 配置 Loguru -> 探测 data/agent-ipc.json
├─ 若后台 Agent 存活：DesktopBridge 通过 127.0.0.1:<port> + X-Agent-Token
│  复用 Agent 的状态快照与操作；关闭桌面窗口时保持后台 Agent 与任务继续运行
└─ 若后台 Agent 未运行：启动本地监控事件循环，按独立 TaskManager 模式运行
```

桌面启动时不自动启动任务。独立模式下关闭窗口会停止本次由桌面端启动的活动脚本；协同模式下关闭窗口仅退出前端界面，不中断后台 Agent。

### 3.3 后台 Agent 模式（`main.py --agent`）

```text
读取配置 -> 启动 TaskManager 与本机回环 IPC（写 data/agent-ipc.json）
-> 启动可选 Win32 系统托盘（非 Windows 优雅降级）
-> 并行运行心跳协程（上报状态/增量日志/配置影子/网卡）与长轮询协程（/api/agent/poll）
-> 收到下行指令或待同步配置补丁 -> 先应用游伴与 MAA/MaaEnd 补丁 -> 执行任务并回执 /api/agent/ack
-> 批次结束后补发最终战报心跳 -> 按需执行电源倒计时
-> 退出时清理 agent-ipc.json
```

### 3.4 自动化模式

```text
获取自动化实例锁 -> 等待可取消启动窗口（默认 10 秒）
-> 按北京时间每日额度筛选任务并按保存顺序排列（按配置跳过未处理大版本更新任务）
-> 上报中枢 session_started -> 可选静音
-> batch_executor 执行串行/并行偏移启动与超时监控
-> 恢复音量 -> report_builder 生成报告（含失败归因）-> 进程清理 -> 推送 Server 酱
-> 上报中枢 power_scheduled/session_completed 并按配置执行电源动作 -> 退出
```

## 4. 任务状态与每日额度

公开状态：`disabled` / `cooldown` / `pending` / `starting` / `running` / `completed` / `failed` / `timed_out`。

- `cooldown` 表示当期成功次数已满，下一个额度周期开始后自动恢复为 `pending`；
- `data/state.json`（v2 结构）保存最近成功时间与当期成功次数；
- 额度规则由 `registry.py` 中的 `TaskDefinition` 声明（`default_daily_limit`、`quota_reset_hour`、`allow_custom_daily_limit`），由 `task_policy.py` 统一计算周期起点与重置时刻。

## 5. 核心模块职责

### 5.1 配置与路径：`config.py` / `config_store.py`

- `AppPaths`：集中定义 `config.yaml`、`logs/`、`data/state.json`、`data/locks/`、`data/skyland_sign/token.txt`、`data/schedule.json`、`data/schedule-override.yaml`、`data/agent-ipc.json`；
- `SystemConfig`：系统级运行策略，`server_chan_key` 使用 `SecretStr` 保护原文不落日志；
- `HubConfig`：NAS 中枢连接与调度配置（`enabled`、`url`、`token: SecretStr`、`lead_minutes`、`schedule_mode`、`scheduled_times`、`scheduled_completion_action`、`skip_on_major_game_update`），在 `hub.url` 为空时自动从旧 `data/schedule.json` 的 `wol_sync` 兼容迁移；
- `TaskConfig`：单任务启用状态、每日次数、启动延迟、脚本路径、失败判定时长和可选账号配置；
- `Config.load()` / `Config.load_with_override()`：严格校验配置，单次读取基础 YAML 并剥离遗留 `interval_hours`；
- `ConfigStore`：文件锁 + SHA-256 冲突校验 + `.bak` 备份 + 保留注释的临时文件原子替换；`update_hub` 与 `update_system` 保留 `********` 掩码不覆盖真实密钥，并在首次写入 `hub` 时自动补全旧迁移字段。

### 5.2 注册表与生命周期：`registry.py` / `task_manager.py`

- `TaskDefinition`：统一声明任务适配器工厂、显示名、图标、每日额度、是否允许自定义次数/失败判定时长、是否摘要附带错误原因以及完成后需清理的外部进程名；适配器工厂采用延迟导入以隔离重型依赖；
- `TaskManager`：维护任务运行时状态、跨进程执行锁、单次加锁状态快照同步（`StateStore.load_snapshot()`）、活动任务轮询、超时处理与安全停机。

### 5.3 批量编排与报告：`batch_executor.py` / `report_builder.py` / `notify.py`

- `execute_task_batch()`：统一执行串行/并行偏移启动、全局超时判定与可取消等待；
- `build_session_report_sections()`：统一构建任务总结代码块与逐任务明细代码块（含 `[ERR]` 计数、耗时格式化、次数已满/禁用状态展示）；
- `SessionReport`：封装单次会话的通知段落收集与 Server 酱推送，模块级函数委托给默认实例以兼容调用方。

## 6. 任务实现

- `autogame/tasks/core/base.py`：定义 `TaskContext`、`AdapterResult`、`StartResult` 与 `TaskAdapter` 协议；
- `autogame/tasks/core/process_script.py`：通用外部脚本适配器，负责日志基线建立、同路径旧实例重启、启动器换 PID 接管窗口、异步进程存活检查、退出尾部日志补读以及静默/总超时进程树停止；
- `autogame/tasks/maa.py`：解析 `debug/gui.log` 中的任务完成/跳过/出错、库存保持、活动关选关与跨行专精信息；
- `autogame/tasks/maaend.py`：加载本地化 entry 显示名（支持 JSONC 注释），按时间戳整理应用日志与 `maafw.log`（含轮转备份），识别前段业务终态、维护弹窗 OCR 与锁屏/无效句柄故障，按配置的 `failure_timeout_minutes`（默认 15 分钟）判定静默失败；
- `autogame/tasks/skyland_sign/`：优先使用缓存 Token，认证失效时凭账号密码自动刷新并更新本地缓存；客户端支持 `close()` 释放 HTTP 连接池，数美接口调用附带明确超时与状态校验。

## 7. 运行能力（`autogame/runtime/`）

- `process.py`：`ProcessHandle`、`find_processes()`、`process_is_running()`、`start_process()`、`start_process_async()`、`stop_process_tree()`、`stop_processes_by_name()`；
- `completion.py`：`stop_completion_processes()`，默认从 `registry.get_completion_process_names()` 聚合目标进程名并安全清理；
- `log_reader.py`：`IncrementalLogReader` 按二进制字节偏移读取完整行（仅推进到最后一个 `\n`），避免截断正在写入的半行或多字节 UTF-8 字符，支持 `flush_incomplete=True` 在进程退出时补读尾行；
- `state_store.py`：`StateStore` 加锁读写与原子保存，提供 `load_snapshot()` 单次加锁同时返回成功时间与每日计数；
- `execution_lock.py`：`ExecutionLock` / `ExecutionLease` 提供 `automation-instance` 与 `task-{name}` 跨进程文件锁；
- `volume.py`：`RuntimeMuteController` 通过 Windows Core Audio COM 接口在自动化期间静音并在结束或异常后恢复原状；
- `power.py`：`PowerController` 支持可取消延迟后执行关机、休眠或 Windows PowrProf 睡眠，失败时明确返回 `False`。

## 8. 桌面层、NAS/本机双调度与本机 IPC 协同

- `desktop/app.py`：`run_desktop_app()` 启动时自动调用 `ensure_agent_running()` 静默拉起并附着到唯一后台 Agent；关闭窗口时由 `_handle_desktop_window_closed()` 根据 `system.close_window_action`（`tray` 默认常驻托盘 / `exit` 退出后台 Agent）处理生命周期；`DesktopBackend` 保留兼容回退路径（测试与异常降级）；
- `desktop/bridge.py`：`DesktopBridge` 为页面唯一 Python 接口，内置 `LocalAgentClient`（禁用环境代理劫持），后台 Agent 存活时自动转发状态查询、运行/停止/关进程/取消倒计时及配置重载通知；同时暴露后台 Agent 启停重启（`start_agent` / `restart_agent` / `stop_agent`）、中枢配置保存（`update_hub_config`）、密钥显隐（`get_hub_token`）与开机自启管理（`get_agent_status` / `set_agent_startup`）；
- `desktop/ui/`：`status_utils.js` 封装状态着色、中枢/Agent 状态、双调度模式解析与日志筛选逻辑；`app.js` 采用「概览 / 任务 / 计划 / 设置」四页极简架构，后台服务（Agent 启停重启、关闭窗口行为、开机自启）与中枢服务集中到「设置」页，「计划」页顶部支持 `NAS 中枢调度` 与 `本机计划任务` 切换，并在 NAS 模式未开启开机自启时显示前置校验提示；
- `automation/scheduler.py`：实现双调度模式：
  - `nas` 模式（默认）：写入 `config.yaml` 的 `hub` 配置，自动调用 `scripts/register-autogame-task.ps1 -Remove` 移除旧 Windows 本机计划任务防止双重触发（非 Windows 优雅跳过），并同步计划时间与定时完成后电源动作至 NAS 中枢（到点直接发 WOL 并入队执行；提前唤醒分钟仅用于 `local` 模式）；
  - `local` 模式（无中枢兜底）：保留原有 Windows 任务计划程序、`schedule-override.yaml` 配置复写与高级选项逻辑；
- `automation/wol_sync.py`：优先从 `config.hub` 读取中枢地址与密钥，为空时自动回退旧 `data/schedule.json`，探测物理网卡 MAC/IP/广播地址并向 NAS 同步计划模式、完成动作及可选 Server 酱 Key。

## 9. NAS 中枢（`wol/`）、配置影子与更新雷达

`wol/` 保持纯 Python 标准库零第三方依赖，默认监听端口 `28864`：

### 9.1 中枢核心模块

- `wake.py`：MAC 校验、102 字节魔术包构造、多广播地址容错发送与跨日回绕时间计算；
- `probe.py`：纯标准库二层 ARP（`AF_PACKET`）、ICMP Echo 与 TCP 端口综合在线探测；
- `store.py`：`WolStateStore` 持久化 `wol-config.json`（含调度模式、Server 酱与更新雷达参数），提供轻量 `read_scheduler_view()`；
- `service.py`：`WolService` 维护 `offline / waking / online / agent_ready / running / shutting_down` 状态机，通过 `threading.Condition` 支撑 `/api/agent/poll` 真长轮询，并在 `schedule_mode == "nas"` 到点触发时发送 WOL 并自动入队定时执行指令；
- `http_api.py` & `server.py`：多线程 HTTP 服务（请求体上限 `2 MiB`）、`X-WOL-Token` 鉴权与手机端 PWA（`wol/static/`，含浏览器/Node 共用工具 `hub_utils.js`）托管。

### 9.2 配置影子（Reported / Desired）

- `wol/shadow_store.py` 将 PC 上报的配置快照（Reported）、手机端待同步补丁（Desired）与带 `request_id`/TTL 的指令队列原子持久化在 `hub-shadow.json`，支持版本号冲突校验（HTTP 409）与离线暂存；
- PC 端 `autogame/tasks/maa_config.py` 与 `maaend_config.py` 将 `config/gui.new.json` 和 `config/mxu-MaaEnd.json` 解析为同构的「方案/实例切换 → 任务导航列表 → 任务详情控件」视图，严格排除敏感字段（如 `Gui.ExternalNotification`、`RemoteControl`、`Update.GitHubToken`、`MirrorChyanCdk`、`settings.mirrorChyan`），仅在脚本未运行时创建 `.bak` 备份并原子写回；
- `autogame/agent/config_sync.py` 在每次执行任务前检查并应用待同步补丁，通过 `/api/agent/ack` 回执清理 NAS 暂存状态。

### 9.3 更新雷达与失败归因

- `wol/update_radar.py` 定时巡检四方来源（明日方舟官服/B服 `clientVersion` 大版本强更 vs `resVersion` 热更 + PRTS 活动关候选、终末地启动器版本与预下载、MAA 资源更新、MaaEnd Releases），持久化在 `update-radar.json`；
- `wol/hub_notify.py` 无条件将更新与提醒写入 `notify.log`，按 `WOL_SERVER_CHAN_ENABLED`（代码默认 `true`，开发测试期可关闭）决定是否外发 Server 酱；
- 当检测到游戏大版本强更时置位 `pending_major_updates`（手动 `/api/updates/ack` 或该任务新成功上报后自动清除）；PC 端 `maa.py`/`maaend.py` 与 `report_builder.py` 结合日志特征与更新雷达在失败/超时战报中生成 `[原因归纳]` 段落，并在 `hub.skip_on_major_game_update` 开启时自动跳过对应任务。

## 10. 新增任务规则

1. 在 `autogame/tasks/` 新增任务实现（外部脚本复用 `ProcessScriptAdapter`，复杂内置任务建立子目录）；
2. 在 `autogame/registry.py` 注册 `TaskDefinition`，声明适配器工厂、显示名、图标、每日额度、可选配置能力及完成后清理进程名；
3. 在 `examples/config.example.yaml` 补充最少必填字段；
4. 编写对应单元与回归测试。
