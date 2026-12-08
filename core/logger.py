import logging
import logging.config
import logging.handlers
from datetime import datetime
from pathlib import Path

_DEFAULT_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


def _build_logging_config(log_dir: Path, level: str = "INFO") -> dict:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{datetime.now().strftime('%Y-%m-%d')}.log"
    upper_level = level.upper()
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "standard": {"format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s"},
        },
        "handlers": {
            "console": {
                "level": upper_level,
                "class": "logging.StreamHandler",
                "formatter": "standard",
                "stream": "ext://sys.stdout",
            },
            "file": {
                "level": "INFO",
                "class": "logging.handlers.RotatingFileHandler",
                "formatter": "standard",
                "filename": str(log_file),
                "maxBytes": 10485760,
                "backupCount": 5,
                "encoding": "utf8",
            },
        },
        "loggers": {
            # 自定义主日志：输出到控制台 + 文件
            "AutoGame": {
                "handlers": ["console", "file"],
                "level": upper_level,
                "propagate": False,
            },
            # 以下第三方 logger 仅保留 WARNING 以上，且不传播到根 logger
            "uvicorn": {"level": "WARNING", "handlers": ["file"], "propagate": False},
            "uvicorn.error": {"level": "WARNING", "handlers": ["file"], "propagate": False},
            "uvicorn.access": {"level": "WARNING", "handlers": [], "propagate": False},
            "fastapi": {"level": "WARNING", "handlers": [], "propagate": False},
            "urllib3": {"level": "WARNING", "handlers": [], "propagate": False},
            "httpcore": {"level": "WARNING", "handlers": [], "propagate": False},
            "httpx": {"level": "WARNING", "handlers": [], "propagate": False},
            "requests": {"level": "WARNING", "handlers": [], "propagate": False},
            # 项目内部子模块 logger：跟随 AutoGame，输出到控制台 + 文件
            "skyland": {
                "handlers": ["console", "file"],
                "level": upper_level,
                "propagate": False,
            },
            # 根 logger：静默（警告以上才写文件，不打印控制台）
            "": {
                "handlers": ["file"],
                "level": "WARNING",
            },
        },
    }


def _log_header(log: logging.Logger) -> None:
    width = 40
    log.info("=" * width)
    log.info(f"{'Auto Game Report':^{width}}")
    log.info(f"{'RUNNING':^{width}}")
    log.info("=" * width)


def configure_logging(
    log_dir: Path | str | None = None,
    level: str = "INFO",
    *,
    show_header: bool = False,
) -> logging.Logger:
    target_dir = Path(log_dir) if log_dir is not None else _DEFAULT_LOG_DIR
    logging.config.dictConfig(_build_logging_config(target_dir, level))
    logger = logging.getLogger("AutoGame")
    if show_header:
        _log_header(logger)
    return logger


def init_app_logging() -> logging.Logger:
    return configure_logging(_DEFAULT_LOG_DIR, level="DEBUG", show_header=False)


mlog: logging.Logger = init_app_logging()
