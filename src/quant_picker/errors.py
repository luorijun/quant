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


__all__ = [
    "QuantPickerError",
    "AuthError",
    "DataRateLimitError",
    "JsonTruncationError",
    "FinancialConflictError",
]
