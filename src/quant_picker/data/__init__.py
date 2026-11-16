"""数据层：多源 provider、降级链、股票池构建。

这里设置一次全局 socket 默认超时：
akshare 内部大量 ``requests.get`` 没有设 timeout，遇到被黑洞/慢的接口会**永久挂住**，
而且会把补全线程全部拖住（一次选股从 5 分钟变成 30 分钟）。
socket 默认超时能覆盖所有未显式设置 timeout 的 socket 调用。
"""

from __future__ import annotations

import os
import socket


def _apply_socket_timeout() -> None:
    seconds = float(os.environ.get("QUANT_SOCKET_TIMEOUT", "20"))
    try:
        socket.setdefaulttimeout(seconds)
    except Exception:  # pragma: no cover - 极端环境
        pass


_apply_socket_timeout()

from .providers import (  # noqa: E402
    ProviderRegistry,
    RealtimeQuote,
    get_realtime_price,
)
from .universe import build_universe, load_spot_snapshot  # noqa: E402

__all__ = [
    "ProviderRegistry",
    "RealtimeQuote",
    "get_realtime_price",
    "build_universe",
    "load_spot_snapshot",
]
