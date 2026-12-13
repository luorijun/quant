"""按需开发排错日志：默认关闭；QUANT_DEV_LOG=1 时控制台保 INFO、文件独享 quant_picker DEBUG。"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Optional, Union

from quant_picker.config import PROJECT_ROOT

DEFAULT_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_CONSOLE_MARKER = "_quant_picker_console"
_FILE_MARKER = "_quant_picker_file"
_ENABLE_TOKENS = {"1", "true", "yes", "on"}
_DISABLE_TOKENS = {"", "0", "false", "off", "none", "null"}
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
_NOISY_LOGGERS = (
    "urllib3",
    "httpx",
    "httpcore",
    "asyncio",
    "watchfiles",
    "charset_normalizer",
    "multipart",
    "PIL",
    "matplotlib",
    "aiosqlite",
)


def log_dir() -> Path:
    """返回日志目录路径（支持 QUANT_LOG_DIR 覆盖，默认项目根目录下的 logs/）。"""
    override = os.environ.get("QUANT_LOG_DIR", "").strip()
    if override:
        return Path(override)
    return PROJECT_ROOT / "logs"


def _resolve_level(level: Union[int, str], default: int = logging.INFO) -> int:
    if isinstance(level, int):
        return level
    name = str(level or "").strip().upper()
    resolved = getattr(logging, name, None)
    return resolved if isinstance(resolved, int) else default


def _resolve_log_file(app_name: str, explicit_file: Optional[Union[str, Path]]) -> Optional[Path]:
    # QUANT_LOG_FILE=""/0/false/off 显式禁用优先；显式路径次之；其余仅在 QUANT_DEV_LOG=1 时开启
    if "QUANT_LOG_FILE" in os.environ:
        env_val = os.environ["QUANT_LOG_FILE"].strip()
        if env_val.lower() in _DISABLE_TOKENS:
            return None
        return Path(env_val)
    if explicit_file is not None:
        return Path(explicit_file)
    if os.environ.get("QUANT_DEV_LOG", "").strip().lower() not in _ENABLE_TOKENS:
        return None
    safe_name = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in app_name).strip("_")
    return log_dir() / f"dev-{safe_name or 'quant'}.log"


def _ensure_console_handler(
    root: logging.Logger,
    formatter: logging.Formatter,
    console_level: int,
) -> logging.Handler:
    for handler in root.handlers:
        if getattr(handler, _CONSOLE_MARKER, False):
            handler.setLevel(console_level)
            handler.setFormatter(formatter)
            return handler
    stream = logging.StreamHandler(sys.stderr)
    setattr(stream, _CONSOLE_MARKER, True)
    stream.setLevel(console_level)
    stream.setFormatter(formatter)
    root.addHandler(stream)
    return stream


def _remove_stale_file_handlers(logger: logging.Logger, target_key: Optional[str]) -> bool:
    """移除路径已变更的旧文件 handler；若目标路径已挂载则返回 True。"""
    kept = []
    already_attached = False
    for handler in list(logger.handlers):
        existing_key = getattr(handler, _FILE_MARKER, None)
        if existing_key is None:
            kept.append(handler)
            continue
        if target_key is not None and existing_key == target_key:
            already_attached = True
            kept.append(handler)
            continue
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            pass
    if len(kept) != len(logger.handlers):
        logger.handlers[:] = kept
    return already_attached


def _sync_uvicorn_loggers(
    file_handler: Optional[logging.FileHandler],
    target_key: Optional[str],
) -> None:
    # 若 uvicorn logger 已关闭 propagate，直接挂上同一个 file_handler；
    # 否则统一冒泡到 root，避免同一条日志重复落盘两次。
    for uv_name in _UVICORN_LOGGERS:
        uv_logger = logging.getLogger(uv_name)
        if not uv_logger.propagate and file_handler is not None:
            if not _remove_stale_file_handlers(uv_logger, target_key):
                uv_logger.addHandler(file_handler)
        else:
            _remove_stale_file_handlers(uv_logger, None)


def configure_logging(
    app_name: str = "quant",
    level: Union[int, str] = "INFO",
    log_file: Optional[Union[str, Path]] = None,
    overwrite: bool = True,
) -> Optional[Path]:
    """幂等配置日志；默认仅 stderr 控制台，开启开发日志时附加单次排错文件。"""
    console_level = _resolve_level(level, default=logging.INFO)
    formatter = logging.Formatter(DEFAULT_LOG_FORMAT)

    root = logging.getLogger()
    _ensure_console_handler(root, formatter, console_level)

    target_path = _resolve_log_file(app_name, log_file)
    target_key = str(target_path.resolve()) if target_path is not None else None
    already_attached = _remove_stale_file_handlers(root, target_key)

    if target_path is None:
        root.setLevel(console_level)
        _sync_uvicorn_loggers(None, None)
        return None

    file_level = _resolve_level(os.environ.get("QUANT_DEV_LOG_LEVEL", "DEBUG"), default=logging.DEBUG)
    root.setLevel(min(console_level, file_level))

    noisy_level = max(logging.WARNING, console_level)
    for noisy_name in _NOISY_LOGGERS:
        logging.getLogger(noisy_name).setLevel(noisy_level)

    file_handler: Optional[logging.FileHandler] = None
    if not already_attached:
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if overwrite and target_path.exists() and target_path.stat().st_size > 0:
                prev_path = target_path.with_name(f"{target_path.name}.prev")
                try:
                    os.replace(target_path, prev_path)
                except OSError:
                    pass
            file_handler = logging.FileHandler(
                target_path,
                mode="w" if overwrite else "a",
                encoding="utf-8",
            )
            file_handler.setLevel(file_level)
            file_handler.setFormatter(formatter)
            setattr(file_handler, _FILE_MARKER, target_key)
            root.addHandler(file_handler)
        except OSError as exc:
            root.setLevel(console_level)
            root.warning("无法初始化开发日志文件 %s: %s", target_path, exc)
            _sync_uvicorn_loggers(None, None)
            return None
    else:
        for handler in root.handlers:
            if getattr(handler, _FILE_MARKER, None) == target_key and isinstance(handler, logging.FileHandler):
                file_handler = handler
                file_handler.setLevel(file_level)
                break

    _sync_uvicorn_loggers(file_handler, target_key)
    return target_path


__all__ = [
    "DEFAULT_LOG_FORMAT",
    "log_dir",
    "configure_logging",
]
