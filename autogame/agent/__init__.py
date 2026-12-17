"""PC 端轻量后台常驻 Agent 包（不依赖 pywebview）。"""

from autogame.agent.client import HubClient, HubClientError, fetch_hub_update_radar, resolve_hub_settings
from autogame.agent.config_sync import ConfigSyncManager, build_safe_autogame_config
from autogame.agent.local_ipc import (
    DEFAULT_IPC_FILENAME,
    LocalIpcClient,
    LocalIpcServer,
    default_ipc_file,
    probe_local_agent,
    read_ipc_info,
)
from autogame.agent.runner import AgentRunner, run_agent
from autogame.agent.screenshot import capture_desktop_screenshot
from autogame.agent.tray import AgentTray

__all__ = [
    "AgentRunner",
    "AgentTray",
    "ConfigSyncManager",
    "DEFAULT_IPC_FILENAME",
    "HubClient",
    "HubClientError",
    "LocalIpcClient",
    "LocalIpcServer",
    "build_safe_autogame_config",
    "capture_desktop_screenshot",
    "default_ipc_file",
    "fetch_hub_update_radar",
    "probe_local_agent",
    "read_ipc_info",
    "resolve_hub_settings",
    "run_agent",
]
