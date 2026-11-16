# SPDX-FileCopyrightText: 2025-2026 Open Byte Inc. and QuantDinger contributors
# SPDX-License-Identifier: Apache-2.0
#
# Distilled from QuantDinger v5.8.1 (https://github.com/OpenByteInc/QuantDinger)
# Upstream file: backend_api_python/app/services/factors/__init__.py
# Modified: import paths rewritten; intra-package imports made relative.

"""Vendored QuantDinger algorithm modules (Apache-2.0).

This package contains distilled copies of selected modules from QuantDinger
v5.8.1 (https://github.com/OpenByteInc/QuantDinger), Copyright 2025-2026 Open
Byte Inc. and QuantDinger contributors, licensed under the Apache License,
Version 2.0. The full license text is in ``LICENSES/Apache-2.0.txt`` and the
attribution notice is in ``NOTICE``.

The copies are unmodified apart from: an SPDX header, import-path rewrites to
relative intra-package imports, and optional-dependency guards so that the
package imports cleanly without ``TA-Lib`` or ``exchange_calendars`` installed.

"QuantDinger" is a trademark of Open Byte Inc. and is NOT used to name this
package.
"""

from .catalog import compute_catalog_factor, get_factor_metadata, list_factor_catalog
from .custom_factors import (
    CustomFactorAnalysis,
    CustomFactorError,
    analyze_custom_factor,
    compute_custom_factor,
)
from .factor_benchmark import FactorBenchmarkEngine
from .factor_research import FactorResearchEngine
from .market_schedule import (
    CALENDAR_BY_MARKET,
    MarketScheduleError,
    equity_bar_session_date,
    equity_daily_bar_cutoff,
    equity_daily_execution_session,
    equity_data_market,
    equity_session_dates,
    is_equity_bar_close,
    latest_completed_session,
    next_rebalance_run,
)
from .metrics import (
    DEFAULT_INFORMATION_RATIO_BANDS,
    benchmark_level_curve,
    calculate_batting_average,
    calculate_benchmark_relative_metrics,
    calculate_beta_and_alpha,
    calculate_calmar_ratio,
    calculate_capture_ratios,
    calculate_downside_risk,
    calculate_drawdown_recovery,
    calculate_dual_beta,
    calculate_information_ratio,
    calculate_m_squared,
    calculate_omega_ratio,
    calculate_tail_risk,
)
from .qlib_adapter import (
    compute_qlib_factor,
    get_qlib_factor_metadata,
    list_qlib_factors,
)
from .registry import (
    FactorDefinition,
    FactorError,
    compute_factor,
    compute_panel_factor,
    factor_warmup_bars,
    get_factor,
    list_factors,
)
from .research import information_coefficient, quantile_returns, winsorize_zscore
from .statistics import (
    composite_score,
    deflated_sharpe,
    equity_returns,
    metric_snapshot,
    monte_carlo_bootstrap,
    parameter_heatmap,
    probability_of_backtest_overfitting,
    sample_sharpe,
)
from .talib_adapter import (
    TalibFactorError,
    assert_talib_catalog_ready,
    compute_talib_factor,
    compute_talib_indicator,
    is_talib_available,
    list_talib_factors,
)
from .technical_indicators import (
    calc_atr_wilder,
    calc_bollinger,
    calc_macd,
    calc_rsi,
    calculate_indicators,
    ema_series_sma_seed,
    true_ranges,
)
from .walk_forward import WalkForwardFold, WalkForwardPlan, build_walk_forward_plan

__all__ = [
    # registry
    "FactorDefinition",
    "FactorError",
    "compute_factor",
    "compute_panel_factor",
    "factor_warmup_bars",
    "get_factor",
    "list_factors",
    # research
    "winsorize_zscore",
    "information_coefficient",
    "quantile_returns",
    # catalog
    "compute_catalog_factor",
    "get_factor_metadata",
    "list_factor_catalog",
    # talib adapter (optional dependency)
    "TalibFactorError",
    "assert_talib_catalog_ready",
    "compute_talib_factor",
    "compute_talib_indicator",
    "is_talib_available",
    "list_talib_factors",
    # qlib adapter
    "compute_qlib_factor",
    "get_qlib_factor_metadata",
    "list_qlib_factors",
    # custom factors
    "CustomFactorAnalysis",
    "CustomFactorError",
    "analyze_custom_factor",
    "compute_custom_factor",
    # factor research / benchmark
    "FactorResearchEngine",
    "FactorBenchmarkEngine",
    # strategy evolution
    "metric_snapshot",
    "composite_score",
    "deflated_sharpe",
    "probability_of_backtest_overfitting",
    "monte_carlo_bootstrap",
    "sample_sharpe",
    "parameter_heatmap",
    "equity_returns",
    "WalkForwardFold",
    "WalkForwardPlan",
    "build_walk_forward_plan",
    # technical indicators
    "calculate_indicators",
    "calc_rsi",
    "ema_series_sma_seed",
    "calc_macd",
    "true_ranges",
    "calc_atr_wilder",
    "calc_bollinger",
    # backtest metrics
    "DEFAULT_INFORMATION_RATIO_BANDS",
    "benchmark_level_curve",
    "calculate_batting_average",
    "calculate_benchmark_relative_metrics",
    "calculate_beta_and_alpha",
    "calculate_calmar_ratio",
    "calculate_capture_ratios",
    "calculate_downside_risk",
    "calculate_drawdown_recovery",
    "calculate_dual_beta",
    "calculate_information_ratio",
    "calculate_m_squared",
    "calculate_omega_ratio",
    "calculate_tail_risk",
    # market schedule
    "CALENDAR_BY_MARKET",
    "MarketScheduleError",
    "equity_data_market",
    "equity_bar_session_date",
    "equity_daily_bar_cutoff",
    "equity_daily_execution_session",
    "equity_session_dates",
    "is_equity_bar_close",
    "latest_completed_session",
    "next_rebalance_run",
]
