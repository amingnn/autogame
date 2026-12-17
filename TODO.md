# AutoGame 待办规划

## NAS 中枢化、PC 轻量 Agent 与手机端远程控制（`feat/remote-control`）

目标：将现有 `wol/` Docker 服务平滑升级为常开 NAS 中枢（默认端口 `28864`，零第三方依赖），PC 端新增开机静默自启的轻量常驻 Agent，在手机浏览器 PWA 实现「开机并全部启动 → 实时控制与日志 → 游伴与 MAA/MaaEnd 配置导航修改 → 游戏大版本更新雷达与失败归因」完整闭环，同时保留无 NAS 环境下的本机计划任务兜底。

协议与数据结构见 [中枢通信与配置契约](docs/hub-protocol.md)。

### 实施清单

- [x] 轨道 A：NAS 中枢后端（`wol/`，端口 `28864`）
  - 出站 HTTP 长轮询通道、指令队列、离线「开机并全部启动」与 NAS 端统一触发定时调度。
  - 游伴与 MAA/MaaEnd 配置影子存储（PC 离线可改、上线执行前自动同步）。
  - 四方更新雷达（明日方舟官服/B服 `clientVersion`/`resVersion` + PRTS 活动候选、终末地启动器版本、MAA 资源更新、MaaEnd 版本），统一写入 `notify.log`，默认开启 Server 酱、开发期配置关闭。
- [x] 轨道 B：PC 轻量 Agent、配置补丁器与失败归因（`autogame/`）
  - `main.py --agent` 轻量常驻、Win32 原生托盘、开机静默自启脚本与本机回环协同（开桌面端共享状态、关窗口不杀后台）。
  - `maa_config.py` & `maaend_config.py`：解析真实 `gui.new.json` / `mxu-MaaEnd.json` 为统一导航+详情结构，严格脱敏、仅空闲时 `.bak` 备份原子写回。
  - 按需低体积桌面截图（不留存历史、不推流）。
  - 结合日志特征与更新雷达的游戏大版本失败归因上报与可选跳过开关。
- [x] 轨道 C：手机端 PWA 升级（`wol/static/`）
  - 4 标签移动端界面：控制（开机并全部启动、电源动作选择、单任务启停、取消关机、按需截图、大版本提醒条）、日志、配置（游伴与计划 + MAA 导航/详情 + MaaEnd 导航/详情）、更新（版本状态、手动检查、已处理标记、`notify.log` 回看）。
- [x] 轨道 D：桌面端设置与计划重构（`autogame/desktop/`、`autogame/config.py`、`autogame/automation/`）
  - 将中枢服务（地址、密钥、连通测试、开机自启）统一移入「设置」页，自动兼容迁移旧 `schedule.json` 的 `wol_sync`。
  - 「计划」页支持 NAS 中枢调度（默认）与本机 Windows 计划任务（无中枢兜底）双模式切换。
- [x] 集成验收与文档同步
  - 全量单测、本地回环端到端联调、`notify.log` 与失败归因预览输出、确认开发期零 Server 酱外发并更新全部文档。

### 后续实机验证

- [ ] 在有 Node 的环境补跑 `node tests/test_desktop_status.js` 与 `node tests/test_mobile_pwa.js`；在 Windows 实机验证托盘、开机自启、截图与真实 MAA/MaaEnd 写回。

### 明确边界

- 继续托管现有 `MAA.exe` / `MaaEnd.exe`，不强迁 CLI，不接入 MAA 自带远程任务端点。
- 不做实时画面推流与远程键鼠控制；游戏大版本手动安装更新与复杂桌面干预仍交由现成远程桌面工具处理。
