# Auto Game

轻量级、配置驱动的游戏自动化框架，采用 **「NAS/Linux 中枢调度 + WOL 唤醒 + Windows 防打扰状态机」** 架构。

- **中枢端（NAS / Docker）**：唯一时间源、在线探测、WOL 唤醒；检测到电脑已在线时**不强行夺权**，推送移动端确认页让你自由选择「立即执行（不关机）/ 空闲后执行（不关机）/ 跳过」。
- **PC 端（Windows）**：交互桌面常驻轻量代理接收指令，启动前同步代码/配置，运行期使用 Windows `GetLastInputInfo` 监控键鼠空闲与人工介入；**关机锁**与**异常熔断**保证绝不误关正在使用的电脑，遇到更新/报错自动取消关机并推送手机告警。

## 免责声明

本工具仅供学习交流使用，请勿用于商业用途或违反游戏服务条款的行为。使用本工具导致的任何后果由使用者自行承担，作者不承担任何责任。

---

## 整体架构

```text
[NAS Docker 中枢 (hub/)]                                  [Windows PC (pc/ + main.py)]
  Cron 到点 / CLI 手动触发
        │
        ▼
  在线状态探测 (HTTP /status → TCP → Ping)
   ├── 已在线 ──► 推送确认通知 (移动端点击选择)
   │               ├─ 立即执行 (auto_shutdown=false, skip_idle_wait=true)
   │               ├─ 空闲后执行 (auto_shutdown=false, 走 10min 退避)
   │               └─ 跳过本次
   └── 离线 ────► 发送 WOL 魔术包 (UDP:9, host 网络)
                     │
                     ▼
                轮询等待就绪 ──► POST :8001/run ───────► [pc/agent.py 登录自启交互进程]
                (Bearer Token)   {auto_shutdown: true}        │ 1. Token 鉴权 & 互斥防重入
                                                              │ 2. git pull / 外部配置同步
                                                              ▼ 3. 启动全新子进程 main.py
                                                         [防打扰状态机]
                                                           IDLE_WAIT → PRE_CHECK → RUNNING
                                                            ├─ 正常完成 + --auto-shutdown + 全程无键鼠介入
                                                            │    └─► 汇总推送 → shutdown /s /t 60 (60s内动键鼠自动 shutdown /a)
                                                            ├─ 人工开机 / 中途有键鼠介入
                                                            │    └─► 汇总推送 → 仅退出脚本，绝不关机
                                                            └─ 异常 / 超时 / 识别到需手动更新
                                                                 └─► 立即熔断(保持开机或延迟30min) + 手机即时告警
```

---

## 快速部署

### 1. 准备共享环境变量（两端均适用）

```bash
cp .env.example .env
```

重点填写：
- `AUTOGAME_API_TOKEN`：中枢 ↔ PC Agent 通信鉴权随机密钥（两端需一致）
- `PC_MAC` / `PC_IP` / `PC_BROADCAST` / `PC_AGENT_URL`：Windows PC 网络参数
- `HUB_PUBLIC_BASE_URL`：手机可访问到 NAS 中枢的地址（如 `http://192.168.1.10:8090` 或 Tailscale/反代地址，用于打开在线确认页）
- `SERVER_CHAN_KEY` / `NOTIFY_WEBHOOK_URL`：通知渠道密钥（支持多渠道同时启用）

---

### 2. NAS / 飞牛 fnOS 中枢端部署（Docker）

> [!IMPORTANT]
> `docker-compose.hub.yml` 必须保留 `network_mode: host`：Linux 内核默认关闭子网广播转发（`net.ipv4.conf.*.bc_forwarding=0`），在 Docker `bridge` 模式下无论是 `255.255.255.255` 还是 `192.168.x.255` 都无法稳定穿透到物理局域网，单播到关机后的 PC IP 也会因 ARP 表过期而丢包。
>
> 由于 Docker 在 `host` 模式下不会生成 `PortBindings`，飞牛 Docker 面板列表可能不显示可点击跳转端口（尽管镜像已声明 `EXPOSE 8090`），推荐直接把 `http://<飞牛IP>:8090` 保存为浏览器书签 / 手机主屏幕快捷方式，或配合飞牛反向代理 / 导航页一键打开。

#### 方式 A：飞牛 fnOS 图形化 Compose 部署（推荐，免 git clone）

1. 在飞牛 **「文件管理」** 中新建项目目录（例如 `/vol1/1000/docker/autogame-hub`）。
2. 打开飞牛 **「Docker」→「Compose」→「新增项目」**，选中刚才的目录，把 [docker-compose.hub.yml](docker-compose.hub.yml) 的内容粘贴进去，修改 `environment` 里的 `AUTOGAME_API_TOKEN`、`PC_MAC`、`PC_IP`、`PC_BROADCAST`、`HUB_PUBLIC_BASE_URL` 和通知密钥。
3. 勾选「创建项目后立即启动」点击确定。首次启动会自动在 `./data/config.yaml` 生成默认配置（默认每天 09:00 / 21:00，电脑在线策略为 `ask`），之后如需改定时计划，直接在飞牛「文件管理」编辑 `data/config.yaml` 后重启容器即可。
4. 浏览器打开 `http://<你的飞牛IP>:8090` 即可进入图形化控制台。

> - 若首次拉取 `ghcr.io/amingnn/autogame-hub:latest` 提示 `unauthorized / denied`，请到 GitHub 仓库右侧 **Packages → autogame-hub → Package settings → Change visibility** 改为 **Public**。
> - **自动更新**：仓库推送到 `main` 后会自动构建新镜像；容器已预置 `com.centurylinklabs.watchtower.enable=true` 标签，配合 Watchtower（`--label-enable`）即可定时自动拉新重建，或随时在飞牛 Docker 面板手动点击更新镜像（配置保存在 `./data` 不丢失）。

#### 方式 B：命令行本地构建部署

```bash
docker build -f Dockerfile.hub -t ghcr.io/amingnn/autogame-hub:latest .
docker compose -f docker-compose.hub.yml up -d
```

常用运维命令：

```bash
# 查看中枢实时日志
docker logs -f autogame-hub

# 手动探测 PC 在线与键鼠空闲状态
docker exec autogame-hub python -m hub --config /app/data/config.yaml status

# 手动测试 WOL 唤醒
docker exec autogame-hub python -m hub --config /app/data/config.yaml wake

# 手动触发一次计划（若 PC 在线会按策略推送确认通知；加 --allow-online 可直接执行且绝不关机）
docker exec autogame-hub python -m hub --config /app/data/config.yaml run --job daily_morning

# 未暴露 Web 端口时，也可直接用 CLI 对待确认决策表态
docker exec autogame-hub python -m hub --config /app/data/config.yaml decide <decision_id> run_now
```

中枢图形化控制台与 HTTP 接口（默认 `:8090`）：
- `GET /`：**内置 Web 图形化控制台**（手机/电脑浏览器直接打开 `http://<飞牛IP>:8090`，输入 `HUB_API_TOKEN` 即可查看 PC 在线与键鼠空闲状态、处理电脑在线待确认决策、发送 WOL 唤醒、手动触发计划或终止当前任务）
- `GET /health`：Docker 健康检查
- `GET /confirm/<id>?token=<t>`：通知推送里的移动端只读确认页（防止聊天软件链接预览误触发），通过表单 `POST` 提交「立即执行 / 空闲后执行 / 跳过」
- `GET /api/overview` / `POST /api/wake` / `POST /api/cancel` / `POST /api/decisions/<id>` / `POST /api/jobs/<name>/run`：Bearer Token 鉴权管理接口

---

### 3. Windows PC 执行端部署

#### 安装依赖与配置

```powershell
uv sync
Copy-Item config.example.yaml config.yaml
```

首次使用森空岛签到需录入 Token：

```powershell
uv run python tasks/skyland_sign/skyland.py
```

#### 注册“登录自启”常驻交互 Agent（替代旧版定时任务）

```powershell
# 注册登录自启任务（可选 -RemoveLegacyTimerTask 顺便清理旧版 09:00/21:00 定时任务）
powershell -ExecutionPolicy Bypass -File scripts/register-autogame-task.ps1 -RemoveLegacyTimerTask
```

> [!TIP]
> **Windows WOL 无人值守前置检查**：
> 1. 主板 BIOS 开启 `Wake on LAN / Power On By PCI-E`；Windows 网卡属性开启“允许此设备唤醒计算机”与“只允许幻数据包唤醒”。
> 2. Windows 需配置自动登录桌面（如 Sysinternals `Autologon`），或开启休眠/睡眠免密唤醒，确保 WOL 开机后进入交互桌面以拉起 `pc/agent.py` 和 MAA/MaaEnd。
> 3. Windows 防火墙放行局域网入站 TCP `8001`（PC Agent 端口）。
> 4. 智能插座保持常开，仅作为死机硬重启兜底，不再做定时通断电。

#### 手动运行 / 调试（永不关机）

```powershell
# 手动运行默认不带 --auto-shutdown，跑完仅退出脚本，绝不关机
uv run python main.py

# 跳过空闲等待并强制运行单个任务（本地调试）
uv run python main.py --no-idle-wait --force --tasks skyland_sign
```

---

## 核心安全机制说明

1. **双条件关机锁**：仅当同时满足 `由中枢 WOL 唤醒触发（--auto-shutdown）`、`运行全程无人工键鼠介入` 且 `全部任务正常完成无熔断` 时，才执行 `shutdown /s /t 60`；且 60 秒倒计时内若人工触碰键鼠，脚本会立刻调用 `shutdown /a` 撤回关机。
2. **WOL 冷启动空闲观察**：冷开机初期系统运行时长不足 10 分钟；当 `source=hub_wol` 且处于刚开机状态时，会观察 `wol_boot_observe_seconds`（默认 60 秒），期间 `GetLastInputInfo` 毫无变化即判定无人值守直接开跑；一旦有人触碰键鼠立即切入 10 分钟退避并撤销关机锁。
3. **异常熔断与更新保护**：任务报错、超时、前置更新钩子返回 `manual_required` 或 MAA/MaaEnd 回调正文命中更新/异常关键字时，立即取消自动关机（默认 `fuse.action: keep_awake` 保持开机，也可配置 `delay_shutdown` 延迟 30 分钟关机且远程介入自动撤回），并立刻推送手机告警。

---

## 接口汇总

### PC 常驻代理（`pc/agent.py`，默认 `:8001`）
| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| `GET` | `/health` | 无 | 存活探针 |
| `GET` | `/status` | Bearer Token | 查询忙闲状态、键鼠空闲秒数、会话信息 |
| `POST` | `/run` | Bearer Token | 先同步代码/配置，再拉起独立 `main.py` 执行会话 |
| `POST` | `/cancel` | Bearer Token | 终止当前运行会话并尝试 `shutdown /a` |

### PC 本地任务回调（`webhook/listener.py`，默认 `:8000`）
| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/health` | 返回当前状态机状态与任务进度 |
| `POST` | `/maa` | MAA 完成回调（自动扫描更新/失败关键字） |
| `GET` | `/maa` | 终末地完成回调（`?msg=...`，自动扫描关键字） |
| `POST` | `/done` | 通用任务自报完成/失败/需手动更新（支持可选 Bearer Token） |
| `POST` | `/trigger` | 手动触发单个任务（支持可选 Bearer Token） |

---

## 测试

```bash
uv run python -m unittest discover -s tests -v
```

## License

MIT License
