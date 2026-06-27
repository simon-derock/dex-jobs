"""
DEX Logging — rock-solid, pure signal.

Every log line answers: what happened, to what, why, how long.
No noise, no "entering function X", no spam.

Usage:
    from dex.utils.logger import get_logger
    log = get_logger("llm")          # writes to logs/llm.log + logs/dex.log
    log.info("call", provider="cerebras", model="llama3.1-8b", latency_ms=210)
"""

import json
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)

MAX_BYTES = 10 * 1024 * 1024  # 10MB per file
BACKUP_COUNT = 30              # 30 rotations = ~300MB ceiling
LOG_LEVEL = os.getenv("DEX_LOG_LEVEL", "INFO").upper()


class JSONFormatter(logging.Formatter):
    """One JSON object per line. Parseable by any log viewer."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S.") + f"{record.msecs:03.0f}Z",
            "level": record.levelname,
            "component": getattr(record, "component", record.name),
            "event": record.getMessage(),
        }
        # Merge extra fields passed via log.info("event", key=val)
        extras = getattr(record, "_extras", {})
        if extras:
            entry.update(extras)
        return json.dumps(entry, default=str, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    """Human-readable single-line for terminal. Color-coded by level."""

    COLORS = {
        "DEBUG": "\033[90m",     # gray
        "INFO": "\033[36m",      # cyan
        "WARNING": "\033[33m",   # yellow
        "ERROR": "\033[31m",     # red
        "CRITICAL": "\033[1;31m",  # bold red
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelname, "")
        component = getattr(record, "component", record.name)
        ts = self.formatTime(record, "%H:%M:%S")
        msg = record.getMessage()
        extras = getattr(record, "_extras", {})
        extra_str = ""
        if extras:
            parts = [f"{k}={v}" for k, v in extras.items()]
            extra_str = " | " + " ".join(parts)
        return f"{color}{ts} [{record.levelname[0]}] {component}: {msg}{extra_str}{self.RESET}"


class DexLogger(logging.Logger):
    """Logger that accepts keyword extras inline: log.info("event", key=val)"""

    def _log(self, level, msg, args, exc_info=None, extra=None, stack_info=False, stacklevel=1, **kwargs):
        if extra is None:
            extra = {}
        extra["_extras"] = kwargs
        extra["component"] = self.name
        super()._log(level, msg, args, exc_info=exc_info, extra=extra,
                      stack_info=stack_info, stacklevel=stacklevel + 1)


logging.setLoggerClass(DexLogger)

# Track which handlers we've already set up to avoid duplicates
_initialized_loggers: set[str] = set()


def get_logger(component: str) -> DexLogger:
    """Get a logger for a component. Writes to both component log and main dex.log."""
    logger = logging.getLogger(f"dex.{component}")

    if component in _initialized_loggers:
        return logger

    logger.setLevel(LOG_LEVEL)
    logger.propagate = False

    json_fmt = JSONFormatter()
    console_fmt = ConsoleFormatter()

    # Component-specific log file (e.g., logs/llm.log)
    component_handler = RotatingFileHandler(
        LOG_DIR / f"{component}.log",
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    component_handler.setFormatter(json_fmt)
    component_handler.setLevel(LOG_LEVEL)
    logger.addHandler(component_handler)

    # Main log file (logs/dex.log) — everything goes here
    main_handler = RotatingFileHandler(
        LOG_DIR / "dex.log",
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    main_handler.setFormatter(json_fmt)
    main_handler.setLevel(LOG_LEVEL)
    logger.addHandler(main_handler)

    # Console output — human-readable
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(console_fmt)
    console_handler.setLevel(LOG_LEVEL)
    logger.addHandler(console_handler)

    _initialized_loggers.add(component)
    return logger


class Timer:
    """Context manager for timing operations. Returns latency_ms."""

    def __init__(self):
        self.latency_ms: float = 0

    def __enter__(self):
        self._start = time.monotonic()
        return self

    def __exit__(self, *exc):
        self.latency_ms = round((time.monotonic() - self._start) * 1000, 1)
        return False
