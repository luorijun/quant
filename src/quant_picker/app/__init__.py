"""多用户策略平台应用层。

分层职责：

* :mod:`quant_picker.app.storage`  —— SQLite 持久化
* :mod:`quant_picker.app.auth`     —— 口令与 JWT
* :mod:`quant_picker.app.strategies`—— 策略注册表（用户自带策略的存取与编译校验）
* :mod:`quant_picker.app.research` —— 因子面板适配 + IC/ICIR/FDR + 回测
"""

from __future__ import annotations

__all__ = ["storage", "auth", "strategies"]
__version__ = "0.4.0"
