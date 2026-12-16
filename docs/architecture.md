# AutoGame 项目架构说明

本文档按照当前代码实现编写。代码标识符使用英文，中文用于页面、日志、注释和文档。文档只说明主要类和公共函数，不展开模块内部辅助函数。

`autogame/` 是应用内部 Python 包，用于建立清晰的模块边界，不表示项目必须发布为第三方软件包。日常使用以桌面应用「游伴」为主，底层统一经由根目录的 `main.py` 启动（默认打开桌面窗口，`-a` 进入无界面自动化模式）。

## 1. 目录结构

```text
autogame-repo/
├── main.py                         # 统一启动入口（桌面前端 / 无界面自动化）
├── config.yaml                     # 本机正式配置（不提交）
├── examples/
│   └── config.example.yaml         # 完整配置模板
├── autogame/
│   ├── config.py                   # 用户配置模型与 AppPaths 集中路径定义
│   ├── config_store.py             # config.yaml 注释保留与原子保存
│   ├── models.py                   # 任务运行状态模型
│   ├── registry.py                 # 受信任任务注册表与集中元信息
│   ├── task_policy.py              # 每日成功额度与北京时间重置周期
│   ├── report_time.py              # 北京时间时区与报告时间格式化
│   ├── report_builder.py           # 共享自动化/桌面批量报告构建器
│   ├── batch_executor.py           # 共享串行/并行批量任务编排引擎
│   ├── task_manager.py             # 共享任务生命周期核心
│   ├── logger.py                   # Loguru 配置与 7 日清理
│   ├── notify.py                   # SessionReport 与 Server 酱推送
│   ├── automation/
│   │   ├── runner.py               # 无界面自动化会话
│   │   ├── scheduler.py            # Windows 计划任务读写与配置复写
│   │   └── wol_sync.py             # 本机物理网卡探测、WOL 同步与事件上报
│   ├── desktop/
│   │   ├── app.py                  # pywebview 窗口与后台事件循环
│   │   ├── bridge.py               # JavaScript 到 Python 的受控接口
│   │   └── ui/
│   │       ├── index.html          # 页面结构
│   │       ├── status_utils.js     # 纯状态与时间着色逻辑（浏览器/Node 共用）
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
│       ├── maa.py                  # MAA 任务
│       ├── maaend.py               # MaaEnd 任务
│       ├── core/
│       │   ├── base.py             # 任务协议和公共结果模型
│       │   └── process_script.py   # 通用外部脚本任务适配器
│       └── skyland_sign/           # 森空岛签到任务
│           ├── adapter.py          # 生命周期适配
│           ├── service.py          # 多账号签到与 Token 刷新
│           ├── client.py           # 森空岛 HTTP 客户端
│           ├── token_store.py      # Token 读取和保存
│           └── security_sm.py      # 设备标识签名实现
├── wol/                            # 独立 NAS 端 Docker WOL 服务（纯标准库）
│   ├── Dockerfile                  # 镜像定义
│   ├── docker-compose.yml          # host 网络部署模板
│   ├── wake.py                     # 魔术包构造、多广播发送与时间偏移
│   ├── probe.py                    # 二层 ARP / ICMP / TCP 在线探测
│   ├── store.py                    # 配置持久化、时区解析与轻量调度视图
│   ├── service.py                  # 状态机、后台唤醒/关机离线校验
│   ├── http_api.py                 # 多线程 HTTP JSON API 与静态页托管
│   ├── server.py                   # CLI 入口与兼容导出
│   └── static/                     # 响应式 PWA 网页前端
├── data/                           # 本地运行数据，不提交版本库
├── logs/                           # 主日志与通知日志，不提交版本库
├── scripts/                        # Windows 计划任务注册与启动脚本
└── tests/                          # 单元测试与业务回归测试
```

源码只存在于 `autogame/` 与 `wol/`。配置、状态、Token、锁和日志均不放入源码包。

## 2. 依赖关系

```mermaid
flowchart TD
    A["main.py"] --> B{"启动参数"}
    B -->|"默认"| C["desktop/app.py"]
    B -->|"-a / --automation"| D["automation/runner.py"]
    C --> E["DesktopBridge"]
    E --> F["TaskManager"]
    C --> K["batch_executor / report_builder"]
    D --> K
    D --> F
    F --> G["registry.py"]
    G --> H["tasks/"]
    H --> I["runtime/"]
    F --> J["StateStore / ExecutionLock"]
```

依赖方向保持单向：

- 桌面批量运行与无界面自动化共用 `batch_executor.py`、`report_builder.py` 与 `TaskManager`；
- `TaskManager` 不导入桌面或自动化层；
- 自动化模式延迟导入，不创建桌面窗口或加载 pywebview；
- 任务模块通过 `runtime/` 使用进程、日志和锁能力；
- 全部运行数据路径集中在 `AppPaths` 中定义并向下传递。

## 3. 启动流程

### 3.1 `main.py`

- `main()`：默认加载 `config.yaml` 并直接启动桌面应用「游伴」；当传入 `-a` / `--automation`（主要用于计划任务无界面运行，可选 `-s`、`--completion-action-once`、`--config-override`）时延迟导入并运行自动化会话。

### 3.2 桌面模式

```text
读取配置 -> 配置 Loguru -> 创建 TaskManager
-> 启动后台监控事件循环 -> 加载本地 HTML
-> 页面通过 DesktopBridge 调用后台线程操作 TaskManager
```

桌面启动时不自动启动任务。关闭窗口时，后台停止本次由 AutoGame 启动且仍在运行的脚本。

### 3.3 自动化模式

```text
获取自动化实例锁 -> 等待可取消启动窗口（默认 10 秒）
-> 按北京时间每日额度筛选任务并按保存顺序排列
-> 上报 WOL session_started -> 可选静音
-> batch_executor 执行串行/并行偏移启动与超时监控
-> 恢复音量 -> report_builder 生成报告 -> 进程清理 -> 推送 Server 酱
-> 上报 WOL power_scheduled/session_completed 并按配置执行电源动作 -> 退出
```

## 4. 任务状态与每日额度

公开状态：`disabled` / `cooldown` / `pending` / `starting` / `running` / `completed` / `failed` / `timed_out`。

- `cooldown` 表示当期成功次数已满，下一个额度周期开始后自动恢复为 `pending`；
- `data/state.json`（v2 结构）保存最近成功时间与当期成功次数；
- 额度规则由 `registry.py` 中的 `TaskDefinition` 声明（`default_daily_limit`、`quota_reset_hour`、`allow_custom_daily_limit`），由 `task_policy.py` 统一计算周期起点与重置时刻。

## 5. 核心模块职责

### 5.1 配置与路径：`config.py` / `config_store.py`

- `AppPaths`：集中定义 `config.yaml`、`logs/`、`data/state.json`、`data/locks/`、`data/skyland_sign/token.txt`、`data/schedule.json`、`data/schedule-override.yaml`；
- `SystemConfig`：系统级运行策略，`server_chan_key` 使用 `SecretStr` 保护原文不落日志；
- `TaskConfig`：单任务启用状态、每日次数、启动延迟、脚本路径、失败判定时长和可选账号配置；
- `Config.load()` / `Config.load_with_override()`：严格校验配置，单次读取基础 YAML 并剥离遗留 `interval_hours`；
- `ConfigStore`：文件锁 + SHA-256 冲突校验 + `.bak` 备份 + 保留注释的临时文件原子替换。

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

## 8. 桌面层与自动化调度

- `desktop/app.py`：`DesktopBackend` 在后台线程运行 asyncio 事件循环，复用 `execute_task_batch()` 与 `build_session_report_sections()` 协调桌面单任务及批量运行；
- `desktop/bridge.py`：`DesktopBridge` 为页面唯一 Python 接口，所有对 `TaskManager` 和配置的读取均经 `backend.call()` 切入后台线程保证线程安全；提供原生路径选择（`pick_path`）、电源动作立即取消（`cancel_power_action`）与 NAS WOL 探测（`get_wol_status`），任务历史日志按文件 `(mtime_ns, size)` 缓存避免高频轮询重复全量扫描；
- `desktop/ui/`：`status_utils.js` 封装可独立测试的状态着色、WOL 唤醒时间预览和日志级别筛选逻辑；`app.js` 采用「概览 / 任务 / 计划 / 设置」四页极简架构，直连真实 `pywebview` API，采用防重入串行轮询，支持跟随系统/浅色/深色外观、实时 WOL 状态指示与自定义悬浮提示；
- `scripts/create-shortcut.ps1` & `scripts/launch-desktop.vbs`：一键生成带 `autogame.ico` 图标的 Windows `.lnk` 快捷方式，经 `wscript.exe` 隐藏拉起 `.venv\Scripts\pythonw.exe main.py`，避免 `uv` 虚拟环境启动器弹出控制台黑窗，且修改源码后无需重新打包；
- `automation/scheduler.py`：调用 `scripts/register-autogame-task.ps1` 管理 Windows 计划任务，原子写入 `schedule.json` 与 `schedule-override.yaml`；
- `automation/wol_sync.py`：自动探测本机物理有线/无线网卡 MAC、IP 与子网广播地址，向 NAS WOL 服务同步计划时间并上报运行/关机/取消事件。

## 9. NAS WOL 子服务（`wol/`）

`wol/` 保持零第三方依赖以便独立构建极简 Docker 镜像：

- `wake.py`：MAC 校验、102 字节魔术包构造、多广播地址容错发送与跨日回绕时间计算；
- `probe.py`：纯标准库二层 ARP（`AF_PACKET`）、ICMP Echo 与 TCP 端口综合在线探测；
- `store.py`：`WolStateStore` 基于 `copy.deepcopy` 与原子文件替换持久化状态，并提供轻量 `read_scheduler_view()` 供每秒调度零拷贝读取；
- `service.py`：`WolService` 维护 `offline / waking / online / shutting_down` 状态机、后台上线与离线校验线程，并将单次事件的网络信息、状态变更与历史记录合并为单次原子落盘；
- `http_api.py` & `server.py`：多线程 HTTP 服务、可选 `X-WOL-Token` 鉴权与响应式 PWA 前端托管。

## 10. 新增任务规则

1. 在 `autogame/tasks/` 新增任务实现（外部脚本复用 `ProcessScriptAdapter`，复杂内置任务建立子目录）；
2. 在 `autogame/registry.py` 注册 `TaskDefinition`，声明适配器工厂、显示名、图标、每日额度、可选配置能力及完成后清理进程名；
3. 在 `examples/config.example.yaml` 补充最少必填字段；
4. 编写对应单元与回归测试。
