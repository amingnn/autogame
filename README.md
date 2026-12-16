# AutoGame（游伴）

AutoGame（应用名「游伴」）是一款面向 Windows 的桌面游戏日常管理应用，集中管理森空岛签到、MAA、MaaEnd 等任务：在桌面端一屏查看今日进度与日志、随时单跑或全量运行、配置定时计划与完成后自动关机，并可联动 NAS 端定时网络唤醒（WOL）网页面板。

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

- **概览**：一屏查看所有任务的今日进度与最近日志，点击「全部运行」或卡片右上角按钮单独补跑，并配置完成后依次执行的动作（停止进程 / 发送 Server 酱 / 关机或休眠）。
- **任务**：拖拽调整顺序、开关启用状态、点击卡片原地填写脚本路径与每日次数。
- **计划**：设置每日定时触发时间与 NAS WOL 同步。
- **设置**：切换跟随系统/浅色/深色外观、执行策略与 Server 酱推送 Key。

> 无界面模式仅用于 Windows 计划任务或脚本定时拉起（`uv run python main.py -a`，按需加 `-s` 推送报告），日常使用无需通过命令行操作。

## 无人值守全自动

配合 Windows 计划任务与可选的 NAS 端 WOL 容器，可实现「定时唤醒开机 → 无界面自动清日常 → 推送战报 → 自动关机 → 离线校验」全自动闭环。配置步骤见：

- [无人值守全自动配置指南](docs/automation-guide.md)

## 目录约定

```text
├── main.py                # 应用入口（默认启动桌面端，-a 进入无界面自动化模式）
├── config.yaml            # 本机正式配置（不提交）
├── autogame/              # 核心应用包（桌面 UI、调度、配置、任务适配）
├── wol/                   # 独立 NAS 端 Docker WOL 服务（纯 Python 标准库）
├── examples/              # 配置模板（config.example.yaml）
├── scripts/               # Windows 快捷方式、静默启动与计划任务脚本
├── tests/                 # 单元与回归测试
└── docs/                  # 架构、自动化指南、UI 设计复盘与截图资源
```

运行数据默认保存在仓库根目录 `data/` 与 `logs/`（均不入库）。

## 文档索引

- [无人值守全自动配置指南](docs/automation-guide.md)
- [项目架构说明](docs/architecture.md)
- [桌面端 UI 复盘与设计原则](docs/ui-design-notes.md)
- [NAS WOL 服务部署与 API 说明](wol/README.md)
- [待办规划](TODO.md)

## 免责声明

本项目仅供学习和个人自动化研究使用。请遵守相关游戏服务条款与法律法规，因使用本工具产生的后果由使用者自行承担。
