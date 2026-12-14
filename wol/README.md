# AutoGame NAS WOL 服务

极简纯 Python 标准库实现的局域网 Wake-on-LAN（WOL）定时唤醒 Docker 服务，自带网页前端。

## 功能

- 接收 AutoGame 桌面端「计划安排」同步的每日触发时间（默认提前 5 分钟，可在前端配置），并在 NAS 未手动指定 MAC/广播地址时自动填入 PC 端物理网卡 MAC 与局域网广播地址；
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
| `WOL_BROADCAST` | `255.255.255.255` | 广播地址，支持逗号分隔多个地址 |
| `WOL_PORT` | `9` | WOL UDP 端口 |
| `WOL_LEAD_MINUTES` | `5` | 默认提前唤醒分钟数 |
| `WOL_TOKEN` | 空 | 可选访问密钥，留空表示不鉴权 |

## HTTP 接口

- `GET /api/health`：健康检查与鉴权状态
- `GET /api/config`：读取当前配置、同步时间、下次唤醒时间与最近记录
- `PUT /api/config`：更新目标 MAC、广播地址、端口、开关或提前分钟数
- `POST /api/schedule`（或 `PUT /api/schedule`）：接收 AutoGame 同步的计划时间
- `POST /api/wake`：立即手动发送 WOL 魔术包

## 本地直接运行

```bash
python3 wol/server.py --port 8090
```
