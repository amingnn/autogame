# AutoGame NAS 中枢服务

纯 Python 标准库（零第三方依赖）实现的常开 NAS 中枢 Docker 服务，默认监听端口 `28864`，集成了局域网 WOL 定时唤醒、PC 后台 Agent 出站长轮询调度、配置影子同步、四方更新雷达与手机端响应式 PWA 控制面板。

## 核心能力

- 定时调度与远程开机：支持 NAS 统一触发定时计划（到达提前唤醒时间自动发 WOL 并入队执行指令），也支持手机端离线一键「开机并全部启动」或「仅唤醒」；
- PC 后台 Agent 长轮询协同：通过 `POST /api/agent/heartbeat` 与基于 `threading.Condition` 的 `POST /api/agent/poll` 真长轮询维持在线通道，实时同步任务状态、增量日志、最近战报、按需低体积截图与电源倒计时；
- 在线/离线校验状态机：结合二层 ARP/ICMP/TCP 探测、Agent 心跳与 PC 生命周期事件维护 `offline / waking / online / agent_ready / running / shutting_down` 状态；
- 配置影子存储（`hub-shadow.json`）：支持在 PC 离线时通过手机端修改游伴与 MAA/MaaEnd 配置（严格脱敏、带版本号冲突校验），PC 上线执行前自动拉取并安全写回；
- 更新雷达（`update-radar.json` + `notify.log`）：定时巡检明日方舟（官服/B服 `clientVersion`/`resVersion` + PRTS 活动关候选）、终末地启动器版本、MAA 资源更新与 MaaEnd Releases，无条件记录到 `notify.log` 并按配置经 Server 酱推送。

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
| `WOL_LEAD_MINUTES` | `5` | 默认提前唤醒分钟数 |
| `WOL_SHUTDOWN_VERIFY_SECONDS` | `60` | 收到关机通知后验证离线前的等待秒数 |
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
- 配置影子接口：`GET /api/shadow`、`PUT /api/shadow/autogame`、`PUT /api/shadow/script`、`DELETE /api/shadow/pending`
- 更新雷达接口：`GET /api/updates`、`POST /api/updates/check`、`POST /api/updates/ack`
- PC Agent 出站接口：`POST /api/agent/heartbeat`、`POST /api/agent/poll`、`POST /api/agent/ack`、`POST /api/agent/screenshot`

## 模块结构

- `wake.py`：MAC 规范化、102 字节魔术包构造、多广播容错发送与提前时间计算；
- `probe.py`：纯标准库二层 ARP、ICMP 与 TCP 主机在线探测；
- `store.py`：`wol-config.json` 原子持久化、时区解析与轻量定时调度视图；
- `shadow_store.py`：`hub-shadow.json` 持久化（Reported/Desired 配置影子、版本冲突校验与带 TTL 指令队列）；
- `update_radar.py`：纯标准库四方更新巡检、PRTS 活动关候选解析与大版本未处理标记管理；
- `hub_notify.py`：`notify.log` 中文日志记录与可选 Server 酱外发推送；
- `service.py`：设备状态机、中枢定时调度、长轮询唤醒、仪表盘聚合与后台探测校验；
- `http_api.py`：多线程 HTTP JSON API（2 MiB 请求体上限）与静态 PWA 资源托管；
- `server.py`：命令行启动入口与兼容导出；
- `static/`：手机端响应式 PWA（`index.html`、`app.js`、`app.css`、`hub_utils.js`、`manifest.json` 与图标资源）。

## 本地直接运行

```bash
python3 wol/server.py --port 28864
```
