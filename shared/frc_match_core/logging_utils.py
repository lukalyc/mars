"""Structured logging configuration and rotating log-tail helpers."""

from __future__ import annotations

import logging
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def configure_logging(
    service_name: str,
    log_dir: Path | None = None,
    level: int = logging.INFO,
) -> Path | None:
    """Configure console + optional rotating file logging without duplicating handlers."""
    root = logging.getLogger()
    root.setLevel(level)
    formatter = logging.Formatter(LOG_FORMAT)

    has_stream = any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler)
        for h in root.handlers
    )
    if not has_stream:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)

    if log_dir is None:
        return None

    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (log_dir / f"{service_name}.log").resolve()

    already_configured = any(
        isinstance(h, RotatingFileHandler) and Path(h.baseFilename).resolve() == log_file
        for h in root.handlers
    )
    if not already_configured:
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    # Silence noisy third-party per-poll chatter so real transfers & errors stand out
    for noisy in ("asyncssh", "asyncssh.sftp", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # Ensure uvicorn loggers propagate into the root console + rotating file handlers
    for uv_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(uv_name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True

    return log_file


def tail_log_file(log_path: Path | None, lines: int = 200) -> list[str]:
    """Return the last `lines` lines from `log_path` safely, or [] if absent."""
    if log_path is None or not log_path.is_file():
        return []
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
            return [line.rstrip("\r\n") for line in deque(handle, maxlen=max(1, lines))]
    except OSError:
        return []
