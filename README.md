# AutoGame

AutoGame 是一个配置驱动的 Windows 游戏自动化任务管理器，提供 pywebview 桌面管理和无界面计划任务模式。

## 安装

安装全部运行依赖：

```powershell
uv sync
```

## 启动

桌面模式：

```powershell
uv run python main.py
```

桌面模式只打开管理窗口，不扫描或自动启动任务。任务必须由页面手动运行。

无界面自动化模式：

```powershell
uv run python main.py -a
```

尝试运行所有启用且每日次数尚未用完的任务：

```powershell
uv run python main.py -a -f
```

`-f` 也可以写成 `--force`；禁用的任务和每日次数已用完的任务仍会跳过。桌面任务详情中的单任务“运行”无论今日次数是否用完都会执行，成功才计数。

使用 `-s` 或 `--server-chan` 可强制推送本次自动化报告到 Server 酱；需要先在 `config.yaml` 配置 `system.server_chan_key`。

自动化模式只扫描本次启动时仍有每日成功次数的任务，按配置顺序启动并等待任务结束。并行模式按顺序累计启动偏移，计时从整批开始；串行模式则在上一个任务完成后等待下一个任务配置的延迟。森空岛额度在北京时间 00:00 重置，MAA 和 MaaEnd 在 04:00 重置。有任务运行时，完成动作会按配置执行；没有可运行任务时跳过进程清理和电源动作，电源配置为 `none` 时只跳过电源步骤。它不会导入 pywebview、读取页面、启动本地服务或占用端口。

## 配置

正式配置为根目录的 `config.yaml`，完整模板为 `examples/config.example.yaml`，MAA 专用示例为 `examples/maa-config.example.yaml`。桌面保存配置时会保留 YAML 注释、创建 `.bak`、检查版本冲突并原子替换文件。

任务配置示例（完整内容可直接参考 `examples/config.example.yaml`）：

```yaml
task_order:
  - skyland_sign
  - maa
  - maaend

tasks:
  skyland_sign:
    enabled: true
    start_delay_seconds: 0

  maa:
    enabled: true
    daily_success_limit: 2
    start_delay_seconds: 0
    script_path: "D:\\game\\MAA-v6.13.0-win-x64\\MAA.exe"

  maaend:
    enabled: true
    daily_success_limit: 2
    start_delay_seconds: 30
    script_path: "D:\\game\\MaaEnd-win-x86_64-v2.18.0\\MaaEnd.exe"
```

森空岛每日固定 1 次；MAA 和 MaaEnd 的次数可在各自任务配置中调整。首页拖拽顺序同时决定批量运行顺序；每个任务的延迟从前一任务启动或完成后计时，取决于并行或串行模式。

MAA 和 MaaEnd 只需配置脚本 exe。两者都只启动、监控和重启配置的脚本进程，不负责启动游戏；MAA 读取 `debug/gui.log`，MaaEnd 读取任务列表日志和当前的 `debug/maafw.log`（部分版本位于 `debug/cpp-algo/debug/maafw.log`），不会把轮转备份日志重复读入本次任务。当前版本对应的 MAA 配置也单独放在 `examples/maa-config.example.yaml` 中。

自动化模式启动后会先按全局配置 `automation_start_delay_seconds` 等待（默认 10 秒），再扫描并启动任务；这段时间内关闭 AutoGame 进程即可取消本次执行。可在图形化页面的“全局设置”中调整。

自动化策略示例：

```yaml
system:
  automation_timeout_minutes: 30
  automation_start_delay_seconds: 10 # 启动任务前等待秒数
  task_execution_mode: "parallel" # parallel 并行 / sequential 串行（节省内存）
  stop_processes_after_completion: true # 任务完成后停止 MAA、MaaEnd、MuMu 和终末地
  completion_action: "hibernate"
  completion_action_delay_seconds: 60
  mute_during_automation: true
  server_chan_enabled: true
```

`completion_action: "none"` 表示跳过电源动作。
`stop_processes_after_completion: false` 表示完成后不停止目标进程。桌面端可点击“停止全部进程”右侧的“立即”按钮取消当前桌面批次并关闭目标进程。
`server_chan_enabled: false` 表示不发送 Server 酱通知。
`mute_during_automation: true` 表示自动化运行期间静音系统音量，任务全部完成或全局超时后恢复原状态。

完成后依次执行已选中的进程清理、通知和电源动作。进程已被脚本自行关闭时视为已结束。“全部停止”取消当前桌面批次及其待执行完成动作。“仅本次”沿用电源动作临时覆盖，两个开关自动保存。

## 任务流程

- `skyland_sign`：在项目进程内调用森空岛接口；
- `maa`：启动配置的 MAA，只读取 `debug/gui.log` 中的任务和专精信息；游戏由外部方式启动；
- `maaend`：启动配置的 MaaEnd，监听任务列表日志和当前 `debug/maafw.log`；终末地由外部方式启动。

MAA 和 MaaEnd 外部脚本已有同路径旧实例时都会先安全关闭再重新启动，没有实例时直接启动配置的 exe。如果启动器在初始化时替换 PID，监控器会按同一个 exe 路径继续跟踪。MAA 读取到“任务已全部完成”后完成；“任务出错”只作为 `【ERR】` 业务日志展示。MaaEnd 依赖启动时自动运行，以前段业务任务全部进入终态为主完成依据；手动停止不再单独判定，日志连续 5 分钟没有有效业务内容时按静默规则结束。不再使用 Webhook。

任务状态：

```text
disabled / cooldown / pending / starting
running / completed / failed / timed_out
```

## 桌面通信

页面通过 `window.pywebview.api` 直接调用 `DesktopBridge`，项目不再包含 FastAPI、Uvicorn、本地 HTTP API 或端口配置。

桌面可以执行：

- 查看任务状态和近期日志；
- 手动运行任务；
- 修改任务启用状态、间隔和脚本路径；
- 修改日志、通知和自动化完成策略；
- 重载根目录的 `config.yaml`。

## 运行数据

```text
data/maa/config/                 # 从 MAA 实际安装目录迁移的配置和自定义脚本
data/maaend/config/              # 从 MaaEnd 实际安装目录迁移的配置
data/state.json                  # 任务最近成功时间
data/skyland_sign/token.txt      # 森空岛 Token
data/locks/                      # 自动化实例锁和任务执行锁
logs/YYYY-MM-DD.log              # 项目主日志
logs/notify-YYYY-MM-DD.log       # 通知日志
```

森空岛签到优先使用 `data/skyland_sign/token.txt` 中的缓存 Token，只有 Token 失效时才使用 `tasks.skyland_sign.account.phone/password` 刷新并更新缓存；没有缓存或账号配置为空时会报告失败。手机号和密码只应填写在本机根目录 `config.yaml`，不要放入示例文件或提交版本库。首次使用时，复制 `examples/config.example.yaml` 为根目录 `config.yaml`，再填写本机路径、通知密钥和森空岛账号。

Loguru 日志按日轮转，启动时和轮转时都会清理七天以前的日志。

## Windows 计划任务

```powershell
.\scripts\register-autogame-task.ps1
```

已有 AutoGame 计划任务只更新执行入口，保留当前电脑的触发器、账户、运行级别和其他设置；新电脑默认创建 07:00 和 19:00 两个触发时间。计划任务执行 `python main.py -a -f -s`，会尝试运行所有仍有每日次数的已启用任务并推送 Server 酱。MAA 和 MaaEnd 任务都不负责启动游戏，也不改变计划任务权限。

## NAS 定时网络唤醒（WOL Docker）

`wol/` 提供极简纯 Python 标准库的 NAS 端 Docker WOL 服务，自带网页前端（默认端口 `8090`）：

- 在桌面端「计划安排 → 网络唤醒（WOL）」配置 NAS 服务地址与提前时间（默认提前 5 分钟），添加或修改计划时间时自动同步；
- NAS 服务到达唤醒时间自动广播 WOL 魔术包，并可在网页前端查看当前配置、同步时间、发送记录或手动一键唤醒；
- 详细部署与环境变量见 [wol/README.md](wol/README.md)。

## 文档

- [实施计划和结果](docs/plan.md)
- [项目架构说明](docs/architecture.md)
- [NAS WOL 服务说明](wol/README.md)

## 免责声明

本项目仅供学习和个人自动化研究使用。请遵守相关游戏服务条款和法律法规，因使用本工具产生的后果由使用者自行承担。
