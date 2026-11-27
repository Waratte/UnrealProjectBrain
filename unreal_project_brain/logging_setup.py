"""Logging setup for Unreal Project Brain (M9).

One shared logger, ``unreal_project_brain``: INFO+ to the console and to
``unreal_project_brain.log`` next to the database file (or next to the
current working directory when no DB path is known). Handlers are added
only once, so creating several ProjectDB instances does not duplicate
log lines.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

LOGGER_NAME = "unreal_project_brain"
_LOG_FILE_NAME = "unreal_project_brain.log"


def setup_logging(log_path: str | os.PathLike | None = None) -> logging.Logger:
    """Return the shared logger, configured with file + console handlers."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger
    if log_path is None:
        log_path = Path.cwd() / _LOG_FILE_NAME
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    try:
        fh = logging.FileHandler(str(log_path), encoding="utf-8")
        fh.setFormatter(formatter)
        logger.addHandler(fh)
    except OSError:
        # Logging must never crash the app if the log file cannot be created
        # (e.g. a read-only folder); console logging still works.
        pass
    ch = logging.StreamHandler()
    ch.setFormatter(formatter)
    logger.addHandler(ch)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a child logger of the shared logger (configures it if needed)."""
    if not logging.getLogger(LOGGER_NAME).handlers:
        setup_logging()
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)
