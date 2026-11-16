"""席位子系统：加载 config/seats/*.md 并按 regime 状态契约校验输出。"""

from .loader import (
    REQUIRED_REGIMES,
    SEATS_DIR,
    SeatSpec,
    get,
    load_all,
    reload,
    seat_ids,
    seats_by_pack,
)

__all__ = [
    "REQUIRED_REGIMES",
    "SEATS_DIR",
    "SeatSpec",
    "load_all",
    "get",
    "reload",
    "seat_ids",
    "seats_by_pack",
]
