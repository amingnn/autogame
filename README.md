# AutoGame（游伴）

AutoGame（应用名「游伴」）面向 Windows 平台集中管理森空岛签到、MAA、MaaEnd 等游戏日常任务，由三部分组成：

- Windows 桌面端「游伴」：一屏查看今日进度与日志、单跑或全量运行、配置任务、调度计划与中枢连接。
- PC 轻量后台 Agent（`main.py --agent`）：无界面开机静默常驻，维持与 NAS 中枢的长轮询连接，桌面窗口打开时通过本机 IPC 共享状态，关闭窗口不中断后台任务。
- NAS 中枢服务与手机端 PWA（`wol/`，默认端口 `28864`）：常开局域网中枢，提供 WOL 唤醒开机、远程控制、实时日志、离线配置同步（游伴与 MAA/MaaEnd）以及游戏/脚本更新雷达。

## 界面预览

<table>
  <tr>
    <td width="72%" align="center">
      <img src="docs/images/desktop-overview.png" alt="桌面端概览页" />
      <br />
      <sub>Windows 桌面端「概览」</sub>
    </td>
    <td width="28%" align="center">
      <img src="docs/images/wol-home.jpg" alt="NAS WOL 移动端首页" />
      <br />
      <sub>NAS WOL 唤醒首页</sub>
    </td>
  </tr>
</table>

## 快速开始

### 1. 准备环境与配置

使用 `uv` 安装依赖，并复制一份初始配置：

```powershell
uv sync
Copy-Item examples\config.example.yaml config.yaml
```

### 2. 创建桌面快捷方式并启动「游伴」

推荐在 Windows 上一键生成带图标、无黑框且源码更新即生效的快捷方式：

```powershell
.\scripts\create-shortcut.ps1
```

之后直接双击桌面「游伴」图标即可启动（也可以在终端运行 `uv run python main.py` 打开桌面窗口）。

### 3. 在桌面端完成日常配置

打开「游伴」后，全部日常配置与操作均可在界面完成：

- 概览：一屏查看今日进度与日志，手动全部运行、单独补跑、取消倒计时或配置完成后动作。
- 任务：拖拽调整执行顺序、启停任务、填写脚本路径与每日次数。
- 计划：在 NAS 中枢调度（默认）与本机 Windows 计划任务（无 NAS 兜底）之间切换并设置每日触发时间。
- 设置：配置外观、中枢服务（地址示例 `http://192.168.1.10:28864`、访问密钥、连通测试、大版本更新跳过与后台 Agent 开机静默自启）、执行策略及 Server 酱 Key。

> 命令行模式：`uv run python main.py --agent` 启动后台常驻 Agent；`uv run python main.py -a`（可选 `-s`）用于无界面单次自动化。日常使用均可在桌面端或手机端 PWA 完成。

## 无人值守全自动

配合 NAS 中枢（端口 `28864`）与 PC 后台常驻 Agent，可实现「定时唤醒或手机一键开机并全部启动 → 应用离线配置补丁 → 自动清日常 → 推送战报与更新雷达 → 自动关机/休眠」闭环；无 NAS 环境也可使用本机 Windows 计划任务兜底。配置步骤见：

- [无人值守全自动配置指南](docs/automation-guide.md)

## 目录约定

```text
├── main.py                # 统一入口（默认桌面端，--agent 后台常驻，-a 无界面自动化）
├── config.yaml            # 本机正式配置（不提交）
├── autogame/              # 核心应用包
│   ├── agent/             # PC 轻量后台常驻 Agent、本机 IPC、托盘、按需截图与配置同步
│   ├── automation/        # 无界面自动化会话、双模式计划调度与中枢同步
│   ├── desktop/           # pywebview 桌面端后端、桥接与前端资源
│   ├── runtime/           # 进程、锁、状态存储、日志增量读取、静音与电源控制
│   └── tasks/             # 森空岛、MAA/MaaEnd 任务适配与脚本配置补丁器
├── wol/                   # 独立 NAS 中枢 Docker 服务与手机端 PWA（纯标准库，默认端口 28864）
├── examples/              # 配置模板（config.example.yaml）
├── scripts/               # Windows 快捷方式、静默启动、Agent 自启与计划任务脚本
├── tests/                 # 单元、回归与前端测试
├── video/                 # Remotion 架构解析视频工程与中文配音脚本
└── docs/                  # 架构、通信契约、自动化指南与设计说明
```

运行数据默认保存在仓库根目录 `data/` 与 `logs/`（均不入库）。

## 文档索引

- [中枢通信与配置契约](docs/hub-protocol.md)
- [无人值守全自动配置指南](docs/automation-guide.md)
- [项目架构说明](docs/architecture.md)
- [桌面端 UI 复盘与设计原则](docs/ui-design-notes.md)
- [NAS 中枢服务部署与 API 说明](wol/README.md)
- [待办规划](TODO.md)

## 免责声明

本项目仅供学习和个人自动化研究使用。请遵守相关游戏服务条款与法律法规，因使用本工具产生的后果由使用者自行承担。
