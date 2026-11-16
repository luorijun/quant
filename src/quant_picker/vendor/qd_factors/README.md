# `quant_picker.vendor.qd_factors`

Distilled (vendored) copies of selected algorithm modules from **QuantDinger v5.8.1**
(<https://github.com/OpenByteInc/QuantDinger>), Copyright 2025-2026 Open Byte Inc. and
QuantDinger contributors, licensed under the **Apache License, Version 2.0**.

- License text: [`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt)
- Attribution notice: [`NOTICE`](NOTICE)
- Every module carries an SPDX header naming the upstream file it came from.

> **Trademark notice.** "QuantDinger" is a trademark of Open Byte Inc. and is **NOT** used
> to name this package. This package is named `quant_picker.vendor.qd_factors` and is
> distributed under this repository's own terms; only the copied source files remain under
> the upstream Apache-2.0 license.

## Provenance

Upstream paths are relative to the QuantDinger checkout root
`backend_api_python/app/services/`. "Upstream lines" is the line count of the original
file before any change.

| Upstream file | Local module | Upstream lines | Changes |
|---|---|---|---|
| `factors/registry.py` | `registry.py` | 1084 | SPDX header only; no imports to rewrite. |
| `factors/research.py` | `research.py` | 88 | SPDX header only; no imports to rewrite. |
| `factors/catalog.py` | `catalog.py` | 85 | SPDX header only; upstream relative imports (`.registry`, `.qlib_adapter`, `.talib_adapter`) kept as-is and now resolve inside this package. |
| `factors/talib_adapter.py` | `talib_adapter.py` | 243 | SPDX header only. Upstream already imports `talib` lazily inside `_load_talib()`, so the module imports cleanly without TA-Lib and raises `TalibFactorError("factor.talibUnavailable")` only when a TA-Lib factor is actually requested. |
| `factors/qlib_adapter.py` | `qlib_adapter.py` | 332 | SPDX header only; upstream relative import `.registry` kept as-is. No `qlib` package is required (the adapter reimplements Alpha158/Alpha360 in pandas). |
| `strategy_v2/factor_research.py` | `factor_research.py` | 711 | SPDX header; `from app.services.factors import (...)` split into relative imports of `.catalog`, `.registry`, `.talib_adapter`; `from app.services.custom_factors import ...` → `.custom_factors`. |
| `strategy_v2/factor_benchmark.py` | `factor_benchmark.py` | 317 | SPDX header only; no imports to rewrite. |
| `strategy_evolution/statistics.py` | `statistics.py` | 281 | SPDX header only; no imports to rewrite. |
| `strategy_evolution/walk_forward.py` | `walk_forward.py` | 186 | SPDX header only; no imports to rewrite. |
| `market/technical_indicators.py` | `technical_indicators.py` | 279 | SPDX header only; no imports to rewrite. |
| `backtest/metrics.py` | `metrics.py` | 1346 | SPDX header; `from app.services.market_schedule import ...` → relative `.market_schedule`; the local `import exchange_calendars` block in `_are_consecutive_equity_sessions` replaced by the new `market_schedule.equity_session_dates()` helper so the business-day fallback applies instead of always returning `False`. |
| `custom_factors.py` | `custom_factors.py` | 414 | SPDX header; `from app.services.factors import (...)` → relative `.catalog` / `.registry`; `from app.utils.db import get_db_connection` replaced by a local stub that raises `RuntimeError` only when called (see below). |
| `market_schedule.py` | `market_schedule.py` | 186 | SPDX header; `exchange_calendars` import moved to a module-level optional `try/except ImportError`; added a pandas-only `_BusinessDayCalendar` fallback and a public `equity_session_dates()` helper; `_calendar()` now degrades to the fallback instead of raising `MarketScheduleError("portfolio.marketCalendarUnavailable")`. |

### Mechanical changes applied to every file

1. SPDX header prepended **above** the original module docstring, so the docstring is
   still the module's first statement and remains a valid module docstring.
2. `from app.services.X import Y` → `from .X import Y` (relative, inside this package).
3. CRLF → LF line endings, to match the rest of this repository (upstream is CRLF).
4. No other reformatting; upstream code is otherwise byte-identical.

## Optional dependencies

| Dependency | Upstream behaviour | Vendored behaviour |
|---|---|---|
| `TA-Lib` (`talib`) | Optional; imported lazily by `talib_adapter._load_talib()`. | Unchanged. `is_talib_available()` returns `False`; `list_talib_factors()` / `compute_talib_factor()` / `compute_talib_indicator()` raise `TalibFactorError("factor.talibUnavailable")` when called. |
| `exchange_calendars` | Imported lazily inside `market_schedule._calendar()`; raised `MarketScheduleError("portfolio.marketCalendarUnavailable")` when missing. | Optional module-level import. When missing, a pandas **business-day calendar** is used instead (Mon-Fri sessions, 14:30-21:00 UTC session hours). Real exchange holidays are therefore *not* honoured. |
| `app.utils.db` (PostgreSQL) | Required for custom-factor CRUD. | Stubbed: `custom_factors.get_db_connection()` raises `RuntimeError` when called. The expression engine (`analyze_custom_factor`, `compute_custom_factor`) is fully functional. |

### Stubbed upstream symbols

| Symbol | Upstream origin | Why | Behaviour |
|---|---|---|---|
| `custom_factors.get_db_connection` | `app.utils.db.get_db_connection` | The upstream module is a Postgres pool factory bound to QuantDinger's own database schema (`qd_user_factors`, `qd_user_factor_versions`). Vendoring it would pull in a database driver and a schema this project does not have. | Module stays importable; the four CRUD helpers (`list_custom_factors`, `get_custom_factor`, `save_custom_factor`, `archive_custom_factor`) raise `RuntimeError` when called. |

## Usage

```python
from quant_picker.vendor.qd_factors import (
    compute_factor,
    information_coefficient,
    list_factors,
)

list_factors()                      # 63 built-in factor definitions
compute_factor("momentum", frame, {"period": 20})
information_coefficient(scores, forward_returns)
```

Note: `custom_factors.compute_custom_factor` and `factor_research.FactorResearchEngine`
accept custom expressions but never touch the database — the database-backed CRUD helpers
are the only unavailable part of that module.
