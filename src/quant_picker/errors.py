"""统一异常与熔断器。

对应规约 MODULE 6: EXCEPTION HANDLERS。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)


class QuantPickerError(Exception):
    """基础异常。fallback_action = RETURN_ERROR_WITH_REASON。"""

    def __init__(self, reason: str, detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {"error": self.reason, "detail": self.detail}


class AuthError(QuantPickerError):
    """MODULE 6 auth_fail: API_BASE 与 API_KEY 来源不匹配 / base 缺少 /v1。"""


class DataRateLimitError(QuantPickerError):
    """MODULE 6 data_429: 不要立即重试，切换 Baostock/Tushare 并降低并发。"""


class JsonTruncationError(QuantPickerError):
    """MODULE 6 json_truncation: 模型输出被截断，无法解析 JSON。"""


class FinancialConflictError(QuantPickerError):
    """MODULE 6 financial_conflict: 同一指标跨源差异 > 30%，置信度归零并熔断。"""


class CircuitBreaker:
    """跨源数据冲突熔断器。

    连续触发 ``threshold`` 次冲突后打开，期间直接抛错而不是继续用可疑数据下结论。
    """

    def __init__(self, threshold: int = 3) -> None:
        self.threshold = threshold
        self.count = 0
        self.tripped = False
        self.reasons: list[str] = []

    def record(self, reason: str) -> None:
        self.count += 1
        self.reasons.append(reason)
        if self.count >= self.threshold:
            self.tripped = True
            log.error("熔断触发: %s (累计 %d 次)", reason, self.count)

    def check(self) -> None:
        if self.tripped:
            raise FinancialConflictError(
                "数据交叉校验连续冲突，已熔断",
                {"reasons": self.reasons[-self.threshold:]},
            )

    def reset(self) -> None:
        self.count = 0
        self.tripped = False
        self.reasons.clear()


__all__ = [
    "QuantPickerError",
    "AuthError",
    "DataRateLimitError",
    "JsonTruncationError",
    "FinancialConflictError",
    "CircuitBreaker",
]
