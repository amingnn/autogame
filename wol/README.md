# AutoGame NAS 中枢服务

纯 Python 标准库（零第三方依赖）实现的常开 NAS 中枢 Docker 服务，默认监听端口 `28864`，集成了局域网 WOL 定时唤醒、PC 后台 Agent 出站长轮询调度、轻量定时在线探测、配置双向影子同步、三方更新雷达（明日方舟、终末地、MAA 资源）与手机端响应式 PWA「游伴」。

## 核心能力

- 定时调度与远程开机：支持 NAS 中枢定时调度（`lead_minutes` 默认 `0`，到点直接入队 `run_all` 并在 PC 离线时立即发送 WOL 开机；设为 `> 0` 时可按需提前发 WOL 预唤醒，到点再执行；PC 已在线时直接下发执行），也支持手机端离线一键「开机并全部启动」或「仅唤醒」；
- PC 后台 Agent 长轮询协同：通过 `POST /api/agent/heartbeat` 与基于 `threading.Condition` 的 `POST /api/agent/poll` 真长轮询维持在线通道，实时同步任务状态、增量日志、最近战报、按需低体积截图与电源倒计时；
- 在线/离线定时探测与校验状态机：后台按 `WOL_PROBE_INTERVAL_SECONDS`（默认 30 秒，稳态零写盘）结合二层 ARP/ICMP/TCP 探测、Agent 心跳与 PC 生命周期事件维护 `offline / waking / online / agent_ready / running / shutting_down` 状态；在线转离线经二次确认防抖，Agent 存活时不会被无 raw socket 权限的探测误覆盖；
- 配置影子与双向同步（`hub-shadow.json`）：支持在 PC 离线或在线时修改游伴（含任务延迟、超时、静音、日志级别与 Server 酱等完整参数）、定时计划与 MAA/MaaEnd 配置（严格脱敏、带版本号冲突校验），支持独立桌面端上报（`POST /api/shadow/report`）；
- 三方更新雷达（`update-radar.json` + `notify.log`）：定时巡检明日方舟（官服/B服 `clientVersion`/`resVersion` + PRTS 活动关候选）、终末地启动器版本与 MAA 资源（优先 `MaaResource/main/resource/version.json`），联动 PC 上报的本地版本自动对比与提醒，无条件记录到 `notify.log` 并按配置经 Server 酱推送。MaaEnd 与 MAA 本体自动更新，不再纳入手动更新控制。

## NAS Docker 部署

进入 `wol/` 目录启动：

```bash
docker compose up -d --build
```

> WOL 依赖局域网 UDP 广播，`docker-compose.yml` 已默认使用 `network_mode: host`。开发或测试环境可在 `docker-compose.yml` 中将 `WOL_SERVER_CHAN_ENABLED` 设为 `"false"`，仅写入 `notify.log` 而不外发 Server 酱。

启动后访问：`http://<NAS-IP>:28864`

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TZ` | `Asia/Shanghai` | 定时调度与日志使用的时区 |
| `WOL_LISTEN_HOST` | `0.0.0.0` | HTTP 服务监听地址 |
| `WOL_LISTEN_PORT` | `28864` | HTTP 与手机端 PWA 监听端口 |
| `WOL_DATA_DIR` | `/app/data` | 持久化目录（`wol-config.json`、`hub-shadow.json`、`update-radar.json`、`notify.log`） |
| `WOL_MAC` | 空 | 首次启动默认目标 MAC 地址（PC 同步时自动填入） |
| `WOL_IP` | 空 | 可选目标主机局域网 IP（用于 ARP/ICMP 在线探测） |
| `WOL_BROADCAST` | `255.255.255.255` | 广播地址，支持逗号分隔多个地址 |
| `WOL_PORT` | `9` | WOL UDP 端口 |
| `WOL_LEAD_MINUTES` | `0` | 默认提前唤醒分钟数（`0` 为到点直接开机并运行；`> 0` 时提前发 WOL 开机） |
| `WOL_SHUTDOWN_VERIFY_SECONDS` | `60` | 关机离线校验默认等待秒数（`0..86400`），运行时自动跟随 PC `completion_action_delay_seconds` 同步 |
| `WOL_AUTO_PROBE` | `true` | 是否启用后台轻量定时探测 PC 状态 |
| `WOL_PROBE_INTERVAL_SECONDS` | `30` | 定时探测间隔秒数（`0` 关闭，启用时 `10..3600`） |
| `WOL_TOKEN` | 空 | 可选访问密钥（`X-WOL-Token` 或 `Authorization: Bearer`），留空表示不鉴权 |
| `WOL_SERVER_CHAN_ENABLED` | `true` | 更新雷达 Server 酱推送开关；设为 `false` 时仅写 `notify.log` |
| `WOL_SERVER_CHAN_KEY` | 空 | Server 酱 Key（可选，也可由网页或 PC 同步；接口返回脱敏为 `********`） |
| `WOL_RADAR_INTERVAL_MINUTES` | `30` | 更新雷达巡检间隔（分钟） |
| `WOL_ARKNIGHTS_CHANNEL` | `official` | 明日方舟渠道：`official` 或 `bilibili` |
| `WOL_ENDFIELD_CHANNEL` | `1` | 终末地启动器渠道号 |
| `WOL_ENDFIELD_SUB_CHANNEL` | `1` | 终末地启动器子渠道号 |
| `WOL_HTTP_PROXY` | 空 | 可选 HTTP 代理地址（用于 GitHub / MAA OTA 加速） |
| `WOL_GITHUB_PROXY_PREFIX` | 空 | 可选 GitHub 镜像前缀（如 `https://ghproxy.net/`） |

## HTTP 接口

除 `GET /api/health` 外，设置 `WOL_TOKEN` 时所有 `/api/*` 均需鉴权。完整请求/响应数据结构见 [docs/hub-protocol.md](../docs/hub-protocol.md)。

- 兼容基础接口：`GET /api/health`、`GET|PUT /api/config`、`POST|PUT /api/schedule`、`POST /api/wake`、`POST /api/event`、`POST /api/probe`
- 手机端控制与日志：`GET /api/dashboard`、`POST /api/wake-and-run`、`POST /api/control`、`GET /api/logs`、`GET /api/screenshot`
- 配置影子接口：`GET /api/shadow`、`POST /api/shadow/report`、`PUT /api/shadow/autogame`、`PUT /api/shadow/script`、`DELETE /api/shadow/pending`
- 更新雷达接口：`GET /api/updates`、`POST /api/updates/check`、`POST /api/updates/ack`
- PC Agent 出站接口：`POST /api/agent/heartbeat`、`POST /api/agent/poll`、`POST /api/agent/ack`、`POST /api/agent/screenshot`

## 模块结构

- `wake.py`：MAC 规范化、102 字节魔术包构造、多广播容错发送与提前时间计算；
- `probe.py`：纯标准库二层 ARP、ICMP 与 TCP 主机在线探测；
- `store.py`：`wol-config.json` 原子持久化、时区解析与轻量定时调度视图；
- `shadow_store.py`：`hub-shadow.json` 持久化（Reported/Desired 配置影子、版本冲突校验与带 TTL 指令队列）；
- `update_radar.py`：纯标准库三方更新巡检（明日方舟、终末地、MAA 资源）、PRTS 活动关候选解析与本地版本对比提醒管理；
- `hub_notify.py`：`notify.log` 中文日志记录与可选 Server 酱外发推送；
- `service.py`：设备状态机、中枢定时调度、长轮询唤醒、仪表盘聚合与后台探测校验；
- `http_api.py`：多线程 HTTP JSON API（2 MiB 请求体上限）与静态 PWA 资源托管；
- `server.py`：命令行启动入口与兼容导出；
- `static/`：手机端响应式 PWA（`index.html`、`app.js`、`app.css`、`hub_utils.js`、`manifest.json` 与图标资源）。

## 本地直接运行

```bash
python3 wol/server.py --port 28864
```
