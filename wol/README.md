# AutoGame NAS WOL 服务

极简纯 Python 标准库实现的局域网 Wake-on-LAN（WOL）定时唤醒 Docker 服务，自带网页前端。

## 功能

- 接收 AutoGame 桌面端「计划安排」同步的每日触发时间（默认提前 5 分钟，可在前端配置），并在 NAS 未手动指定 MAC/IP/广播地址时自动填入 PC 端物理网卡信息；
- 到达唤醒时间或手动发送 WOL 后进入「唤醒中」，结合二层 ARP/ICMP/TCP 探测与 PC 端 `session_started` 上报自动确认唤醒结果；
- 接收 PC 端任务完成时的关机/休眠/睡眠通知与取消通知，并在设定时间（默认 60 秒）后主动探测确认是否真正离线，防止手动取消导致误判；
- 到达唤醒时间时自动发送 WOL 魔术包（支持逗号分隔多个广播地址，单点失败容错）；
- 提供网页前端（默认端口 `8090`），支持一键手动发送 WOL 唤醒包、查看与修改当前配置及查看最近发送记录；
- 仅依赖 Python 标准库，配置持久化在 `/app/data/wol-config.json`。

## NAS Docker 部署

进入 `wol/` 目录启动：

```bash
docker compose up -d --build
```

> WOL 依赖局域网 UDP 广播，`docker-compose.yml` 已默认使用 `network_mode: host`。

启动后访问：`http://<NAS-IP>:8090`

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TZ` | `Asia/Shanghai` | 定时唤醒使用的时区 |
| `WOL_LISTEN_HOST` | `0.0.0.0` | HTTP 服务监听地址 |
| `WOL_LISTEN_PORT` | `8090` | HTTP 与网页端口 |
| `WOL_DATA_DIR` | `/app/data` | 配置持久化目录 |
| `WOL_MAC` | 空 | 首次启动默认目标 MAC 地址 |
| `WOL_IP` | 空 | 可选目标电脑局域网 IP（用于 ARP/在线探测，PC 同步时自动填入） |
| `WOL_BROADCAST` | `255.255.255.255` | 广播地址，支持逗号分隔多个地址 |
| `WOL_PORT` | `9` | WOL UDP 端口 |
| `WOL_LEAD_MINUTES` | `5` | 默认提前唤醒分钟数 |
| `WOL_SHUTDOWN_VERIFY_SECONDS` | `60` | 收到关机通知后验证离线前的等待秒数（默认 60 秒） |
| `WOL_TOKEN` | 空 | 可选访问密钥，留空表示不鉴权 |

## HTTP 接口

- `GET /api/health`：健康检查与鉴权状态
- `GET /api/config`：读取当前配置、设备状态、同步时间、下次唤醒时间与最近记录
- `PUT /api/config`：更新目标 MAC、IP、广播地址、端口、关机校验等待、开关或提前分钟数
- `POST /api/schedule`（或 `PUT /api/schedule`）：接收 AutoGame 同步的计划时间与物理网卡信息
- `POST /api/wake`：立即手动发送 WOL 魔术包并启动上线探测
- `POST /api/event`：接收 PC 端 `session_started`、`power_scheduled`、`power_canceled`、`session_completed` 事件
- `POST /api/probe`：立即手动探测目标主机当前在线状态

## 模块结构

- `wake.py`：MAC 规范化、102 字节魔术包构造、多广播发送与提前时间计算；
- `probe.py`：纯标准库二层 ARP、ICMP 与 TCP 主机在线探测；
- `store.py`：配置持久化、时区解析与轻量定时调度视图；
- `service.py`：设备状态机、后台上线探测与延迟离线校验；
- `http_api.py`：多线程 HTTP JSON API 与静态资源托管；
- `server.py`：命令行启动入口与兼容导出。

## 本地直接运行

```bash
python3 wol/server.py --port 8090
```
