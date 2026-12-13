"""数据层统一缓存：原子磁盘 pickle 读写、按批刷盘记录缓存、原始报表短 TTL 去重缓存。"""

from __future__ import annotations

import atexit
import logging
import os
import pickle
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ._utils import norm_code

log = logging.getLogger(__name__)

_REGISTRY_LOCK = threading.Lock()
_RECORD_CACHES: List["VersionedRecordCache"] = []
_ACTIVE_BATCH_DEPTH = 0
_ACTIVE_BATCH_FLUSH_EVERY = 20


def atomic_pickle_dump(path: Path, payload: Any) -> None:
    """原子写入 pickle：先写进程+线程隔离的临时文件，再 replace 替换目标文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("wb") as fh:
            pickle.dump(payload, fh)
        tmp.replace(path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def load_versioned_pickle(
    path: Path,
    expected_version: int,
    max_age_hours: float,
    label: str = "",
) -> Optional[Dict[str, Any]]:
    """读取带 ``__version__`` 与 TTL 的 pickle 字典；缺失、过期、损坏或版本不匹配返回 None。"""
    if not path.exists():
        return None
    age_h = (time.time() - path.stat().st_mtime) / 3600.0
    if age_h > max_age_hours:
        return None
    tag = f"{label}缓存" if label else "缓存"
    try:
        with path.open("rb") as fh:
            payload = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("%s读取失败 %s: %s", tag, path, exc)
        return None
    if not isinstance(payload, dict):
        return None
    version = payload.get("__version__")
    if version != expected_version:
        log.info(
            "%s版本不匹配（%s != %s），忽略并重建",
            tag,
            version,
            expected_version,
        )
        return None
    return payload


def save_versioned_pickle(
    path: Path,
    version: int,
    payload_fields: Dict[str, Any],
    label: str = "",
) -> bool:
    """原子写入带 ``__version__`` 的 pickle 字典；失败只打告警不抛异常。"""
    tag = f"{label}缓存" if label else "缓存"
    try:
        atomic_pickle_dump(path, {"__version__": version, **payload_fields})
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("%s写入失败 %s: %s", tag, path, exc)
        return False


class VersionedRecordCache:
    """带版本校验、内存镜像、线程安全读写与按批原子刷盘的记录缓存。"""

    def __init__(
        self,
        path_fn: Callable[[], Path],
        version: int,
        hours_fn: Callable[[], int],
        label: str = "",
    ) -> None:
        self._path_fn = path_fn
        self.version = int(version)
        self._hours_fn = hours_fn
        self.label = label
        self._lock = threading.RLock()
        self._records: Dict[str, Any] = {}
        self._loaded_path: Optional[Path] = None
        self._loaded_at: float = 0.0
        self._dirty_count: int = 0
        with _REGISTRY_LOCK:
            self._batch_depth: int = _ACTIVE_BATCH_DEPTH
            self._batch_flush_every: int = _ACTIVE_BATCH_FLUSH_EVERY
            _RECORD_CACHES.append(self)

    def _ensure_loaded_locked(self) -> None:
        path = self._path_fn()
        max_age_h = float(self._hours_fn())
        now = time.time()

        if self._loaded_path is not None and self._loaded_path != path:
            if self._dirty_count > 0:
                self._flush_locked()
            self._records = {}
            self._loaded_path = None
            self._loaded_at = 0.0
            self._dirty_count = 0

        if self._loaded_path == path:
            if self._dirty_count > 0:
                return
            if max_age_h > 0 and (now - self._loaded_at) / 3600.0 <= max_age_h:
                return

        payload = load_versioned_pickle(path, self.version, max_age_h, label=self.label)
        records = payload.get("__records__") if isinstance(payload, dict) else None
        self._records = dict(records) if isinstance(records, dict) else {}
        self._loaded_path = path
        self._loaded_at = now
        self._dirty_count = 0

    def _flush_locked(self) -> None:
        path = self._loaded_path or self._path_fn()
        if save_versioned_pickle(
            path,
            self.version,
            {"__records__": dict(self._records)},
            label=self.label,
        ):
            self._dirty_count = 0
            self._loaded_path = path
            self._loaded_at = time.time()

    def get(self, key: str) -> Optional[Any]:
        """读取单条缓存记录（内存优先，未加载或路径切换/过期时自动从磁盘加载）。"""
        with self._lock:
            self._ensure_loaded_locked()
            return self._records.get(key)

    def set(self, key: str, value: Any) -> None:
        """写入单条缓存记录；非批处理模式立即原子落盘，批处理模式按阈值刷盘。"""
        with self._lock:
            self._ensure_loaded_locked()
            self._records[key] = value
            self._dirty_count += 1
            if self._batch_depth <= 0 or self._dirty_count >= self._batch_flush_every:
                self._flush_locked()

    def flush(self) -> None:
        """若存在未落盘修改，立即原子写入磁盘。"""
        with self._lock:
            if self._dirty_count > 0:
                self._flush_locked()

    def clear_memory(self) -> None:
        """清空进程内缓存（保留磁盘文件；若有未落盘脏数据先刷盘）。"""
        with self._lock:
            if self._dirty_count > 0:
                self._flush_locked()
            self._records.clear()
            self._loaded_path = None
            self._loaded_at = 0.0
            self._dirty_count = 0

    def load_all(self) -> Dict[str, Any]:
        """读取全部缓存记录副本（兼容旧 `_load_disk_cache` 调用方）。"""
        with self._lock:
            self._ensure_loaded_locked()
            return dict(self._records)

    def save_all(self, data: Dict[str, Any]) -> None:
        """全量替换缓存记录并原子写盘（兼容旧 `_save_disk_cache` 调用方）。"""
        with self._lock:
            path = self._path_fn()
            self._records = dict(data)
            self._loaded_path = path
            self._dirty_count = 1
            self._flush_locked()

    def begin_batch(self, flush_every: int = 20) -> None:
        """进入批写模式：延迟刷盘直至累积 flush_every 条或退出批写。"""
        with self._lock:
            self._batch_depth += 1
            self._batch_flush_every = max(1, int(flush_every))

    def end_batch(self) -> None:
        """退出批写模式：最外层退出时把残余脏数据一次性原子刷盘。"""
        with self._lock:
            if self._batch_depth > 0:
                self._batch_depth -= 1
            if self._batch_depth == 0 and self._dirty_count > 0:
                self._flush_locked()


def flush_all_record_caches() -> None:
    """刷出所有已注册记录缓存中的未落盘更改。"""
    with _REGISTRY_LOCK:
        caches = list(_RECORD_CACHES)
    for cache in caches:
        try:
            cache.flush()
        except Exception as exc:  # noqa: BLE001
            log.debug("缓存刷盘异常(%s): %s", cache.label, exc)


@contextmanager
def batch_cache_writes(flush_every: int = 20) -> Iterator[None]:
    """上下文管理器：把窗口内的多次单股缓存写入合并为批量原子刷盘。"""
    global _ACTIVE_BATCH_DEPTH, _ACTIVE_BATCH_FLUSH_EVERY

    interval = max(1, int(flush_every))
    with _REGISTRY_LOCK:
        _ACTIVE_BATCH_DEPTH += 1
        _ACTIVE_BATCH_FLUSH_EVERY = interval
        caches = list(_RECORD_CACHES)
    for cache in caches:
        cache.begin_batch(interval)
    try:
        yield
    finally:
        with _REGISTRY_LOCK:
            if _ACTIVE_BATCH_DEPTH > 0:
                _ACTIVE_BATCH_DEPTH -= 1
            caches = list(_RECORD_CACHES)
        for cache in caches:
            cache.end_batch()


atexit.register(flush_all_record_caches)


class RawStatementCache:
    """进程内原始财务报表短 TTL 去重缓存（按 ``(kind, norm)`` 粒度 single-flight）。"""

    def __init__(self, ttl_seconds: float = 600.0, max_entries: int = 2000) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = max(1, int(max_entries))
        self._meta_lock = threading.Lock()
        self._entries: Dict[Tuple[str, str], Tuple[float, Any]] = {}
        self._inflight_locks: Dict[Tuple[str, str], threading.Lock] = {}
        self._inflight_refs: Dict[Tuple[str, str], int] = {}

    def _prune_locked(self, now: float) -> None:
        expired = [
            key
            for key, (ts, _) in self._entries.items()
            if now - ts > self.ttl_seconds
        ]
        for key in expired:
            self._entries.pop(key, None)
        while len(self._entries) >= self.max_entries:
            oldest_key = min(self._entries.items(), key=lambda item: item[1][0])[0]
            self._entries.pop(oldest_key, None)

    def get_or_fetch(
        self, kind: str, code: str, fetcher: Callable[[], Any]
    ) -> Any:
        """命中短 TTL 缓存则直接返回，否则按 key 加锁执行 fetcher 并缓存非空结果。"""
        norm = norm_code(code) or str(code).strip()
        key = (str(kind), norm)
        now = time.monotonic()

        with self._meta_lock:
            hit = self._entries.get(key)
            if hit is not None:
                ts, cached_val = hit
                if now - ts <= self.ttl_seconds:
                    return cached_val
                self._entries.pop(key, None)
            key_lock = self._inflight_locks.get(key)
            if key_lock is None:
                key_lock = threading.Lock()
                self._inflight_locks[key] = key_lock
            self._inflight_refs[key] = self._inflight_refs.get(key, 0) + 1

        try:
            with key_lock:
                now = time.monotonic()
                with self._meta_lock:
                    hit = self._entries.get(key)
                    if hit is not None:
                        ts, cached_val = hit
                        if now - ts <= self.ttl_seconds:
                            return cached_val
                        self._entries.pop(key, None)

                value = fetcher()
                if value is not None and not getattr(value, "empty", False):
                    with self._meta_lock:
                        self._prune_locked(now)
                        self._entries[key] = (time.monotonic(), value)
                return value
        finally:
            with self._meta_lock:
                refs = self._inflight_refs.get(key, 1) - 1
                if refs <= 0:
                    self._inflight_refs.pop(key, None)
                    self._inflight_locks.pop(key, None)
                else:
                    self._inflight_refs[key] = refs

    def clear(self) -> None:
        """清空所有原始报表内存缓存。"""
        with self._meta_lock:
            self._entries.clear()


_RAW_STATEMENT_CACHE = RawStatementCache()


def get_or_fetch_raw(kind: str, code: str, fetcher: Callable[[], Any]) -> Any:
    """便捷入口：通过进程级原始报表去重缓存获取数据。"""
    return _RAW_STATEMENT_CACHE.get_or_fetch(kind, code, fetcher)


def clear_raw_statement_cache() -> None:
    """清空进程级原始报表去重缓存（主要供测试使用）。"""
    _RAW_STATEMENT_CACHE.clear()


__all__ = [
    "VersionedRecordCache",
    "RawStatementCache",
    "atomic_pickle_dump",
    "load_versioned_pickle",
    "save_versioned_pickle",
    "batch_cache_writes",
    "flush_all_record_caches",
    "get_or_fetch_raw",
    "clear_raw_statement_cache",
]
