"""股票池构建：全市场快照 + 逐股基本面补全（含磁盘缓存）。

漏斗的实际形态（与规约 MODULE 2 对齐）：
    全市场快照（约 5000 只）
      -> 快照级硬排除（ST / ETF / 停牌 / PE 相对中位数）
      -> 对候选集做基本面补全（有限额 + 缓存）
      -> 完整硬排除 + 完整打分 -> Top 200
"""

from __future__ import annotations

import logging
import os
import pickle
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from ..config import PROJECT_ROOT, Settings, cache_dir, load_spec, spec_get
from .providers import ProviderRegistry

log = logging.getLogger(__name__)


def _cache_dir() -> Path:
    return cache_dir()

# 申万一级行业粗映射（东财行业 -> 申万一级）。未命中的直接用东财行业作为分组键。
SW_L1_MAP: Dict[str, str] = {
    "半导体": "电子",
    "元件": "电子",
    "光学光电子": "电子",
    "消费电子": "电子",
    "电子化学品": "电子",
    "软件开发": "计算机",
    "计算机设备": "计算机",
    "IT服务": "计算机",
    "互联网服务": "传媒",
    "文化传媒": "传媒",
    "通信设备": "通信",
    "通信服务": "通信",
    "电池": "电力设备",
    "光伏设备": "电力设备",
    "风电设备": "电力设备",
    "电网设备": "电力设备",
    "电机": "电力设备",
    "电源设备": "电力设备",
    "专用设备": "机械设备",
    "通用设备": "机械设备",
    "仪器仪表": "机械设备",
    "工程机械": "机械设备",
    "汽车零部件": "汽车",
    "汽车整车": "汽车",
    "商用车": "汽车",
    "乘用车": "汽车",
    "医疗器械": "医药生物",
    "生物制品": "医药生物",
    "化学制药": "医药生物",
    "中药": "医药生物",
    "化学制品": "基础化工",
    "化学原料": "基础化工",
    "钢铁": "钢铁",
    "煤炭": "煤炭",
    "有色金属": "有色金属",
    "贵金属": "有色金属",
    "小金属": "有色金属",
    "工业金属": "有色金属",
    "电力行业": "公用事业",
    "燃气": "公用事业",
    "水务": "公用事业",
    "电力": "公用事业",
    "银行": "银行",
    "保险": "非银金融",
    "证券": "非银金融",
    "多元金融": "非银金融",
    "房地产开发": "房地产",
    "房地产服务": "房地产",
    "航空机场": "交通运输",
    "航运港口": "交通运输",
    "物流": "交通运输",
    "铁路公路": "交通运输",
    "旅游酒店": "社会服务",
    "酒店餐饮": "社会服务",
    "旅游及景区": "社会服务",
    "专业服务": "社会服务",
    "教育": "社会服务",
    "农牧饲渔": "农林牧渔",
    "食品饮料": "食品饮料",
    "饮料制造": "食品饮料",
    "白酒": "食品饮料",
    "调味发酵品": "食品饮料",
    "造纸印刷": "轻工制造",
    "家用轻工": "轻工制造",
    "包装材料": "轻工制造",
    "家电行业": "家用电器",
    "白色家电": "家用电器",
    "黑色家电": "家用电器",
    "纺织服装": "纺织服饰",
    "纺织制造": "纺织服饰",
    "服装家纺": "纺织服饰",
    "美容护理": "美容护理",
    # --- 证监会行业（cninfo）-> 申万一级 ---
    "酒、饮料和精制茶制造业": "食品饮料",
    "食品制造业": "食品饮料",
    "农副食品加工业": "食品饮料",
    "烟草制品业": "食品饮料",
    "货币金融服务": "银行",
    "保险业": "非银金融",
    "资本市场服务": "非银金融",
    "其他金融业": "非银金融",
    "电气机械和器材制造业": "电力设备",
    "电池制造": "电力设备",
    "光伏设备制造": "电力设备",
    "风电设备制造": "电力设备",
    "通用设备制造业": "机械设备",
    "专用设备制造业": "机械设备",
    "仪器仪表制造业": "机械设备",
    "金属制品业": "有色金属",
    "化学原料和化学制品制造业": "基础化工",
    "化学纤维制造业": "基础化工",
    "医药制造业": "医药生物",
    "医疗仪器设备及器械制造": "医药生物",
    "生物药品制造": "医药生物",
    "纺织业": "纺织服饰",
    "纺织服装、服饰业": "纺织服饰",
    "家具制造业": "轻工制造",
    "造纸和纸制品业": "轻工制造",
    "印刷和记录媒介复制业": "轻工制造",
    "计算机、通信和其他电子设备制造业": "电子",
    "软件和信息技术服务业": "计算机",
    "互联网和相关服务": "传媒",
    "电信、广播电视和卫星传输服务": "通信",
    "汽车制造业": "汽车",
    "电力、热力生产和供应业": "公用事业",
    "燃气生产和供应业": "公用事业",
    "水的生产和供应业": "公用事业",
    "房地产业": "房地产",
    "房屋建筑业": "房地产",
    "土木工程建筑业": "建筑装饰",
    "黑色金属冶炼和压延加工业": "钢铁",
    "有色金属冶炼和压延加工业": "有色金属",
    "非金属矿物制品业": "建筑材料",
    "石油和天然气开采业": "石油石化",
    "石油、煤炭及其他燃料加工业": "石油石化",
    "煤炭开采和洗选业": "煤炭",
    "农、林、牧、渔业": "农林牧渔",
    "批发业": "商贸零售",
    "零售业": "商贸零售",
    "铁路运输业": "交通运输",
    "道路运输业": "交通运输",
    "水上运输业": "交通运输",
    "航空运输业": "交通运输",
    "邮政业": "交通运输",
    "仓储业": "交通运输",
    "住宿业": "社会服务",
    "餐饮业": "社会服务",
    "专业技术服务业": "社会服务",
    "科技推广和应用服务业": "社会服务",
    "卫生和社会工作": "社会服务",
    "文化、体育和娱乐业": "传媒",
    "租赁和商务服务业": "社会服务",
    "公共设施管理业": "环保",
    "生态保护和环境治理业": "环保",
    "废弃资源综合利用业": "环保",
    "广播、电视、电影和影视录音制作业": "传媒",
    "新闻和出版业": "传媒",
    "艺术业": "传媒",
    "娱乐业": "传媒",
    "研究和试验发展": "社会服务",
    "综合": "综合",
    # --- 证监会行业（baostock 全市场行业名录口径，去分类代码前缀后） ---
    "农业": "农林牧渔",
    "林业": "农林牧渔",
    "畜牧业": "农林牧渔",
    "渔业": "农林牧渔",
    "农、林、牧、渔专业及辅助性活动": "农林牧渔",
    "黑色金属矿采选业": "钢铁",
    "有色金属矿采选业": "有色金属",
    "非金属矿采选业": "建筑材料",
    "开采专业及辅助性活动": "综合",
    "木材加工和木、竹、藤、棕、草制品业": "轻工制造",
    "文教、工美、体育和娱乐用品制造业": "轻工制造",
    "橡胶和塑料制品业": "基础化工",
    "皮革、毛皮、羽毛及其制品和制鞋业": "纺织服饰",
    "铁路、船舶、航空航天和其他运输设备制造业": "国防军工",
    "其他制造业": "综合",
    "金属制品、机械和设备修理业": "综合",
    "机动车、电子产品和日用产品修理业": "社会服务",
    "电力、热力生产和供应业": "公用事业",
    "水利管理业": "公用事业",
    "建筑安装业": "建筑装饰",
    "建筑装饰、装修和其他建筑业": "建筑装饰",
    "装卸搬运和仓储业": "交通运输",
    "多式联运和运输代理业": "交通运输",
    "商务服务业": "社会服务",
    "租赁业": "社会服务",
    "体育": "社会服务",
    "卫生": "医药生物",
    "文化艺术业": "传媒",
    "广播、电视、电影和录音制作业": "传媒",
}


def sw_l1(industry: Optional[str]) -> str:
    """东财行业 -> 申万一级（粗粒度）。"""
    if not industry:
        return "未知"
    return SW_L1_MAP.get(str(industry).strip(), str(industry).strip())


# 仅覆盖沪深主板/科创板/创业板（数据源与连接器覆盖范围一致）
SUPPORTED_PREFIXES = ("60", "68", "00", "30")


def normalize_code(value: Any) -> Optional[str]:
    """把 sh600519 / bj920000 / 600519 等统一成 6 位数字代码。"""
    if value is None:
        return None
    text = str(value).strip().lower()
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) > 6:
        digits = digits[-6:]
    if len(digits) != 6:
        return None
    return digits


def is_supported_code(code: Optional[str]) -> bool:
    """是否为数据链路覆盖的沪深 A 股代码（北交所/基金/债券不在范围内）。"""
    if not code or len(code) != 6 or not code.isdigit():
        return False
    return code.startswith(SUPPORTED_PREFIXES)


# ==========================================
# 快照
# ==========================================
def pd_numeric(series: Any) -> Any:
    import pandas as pd

    return pd.to_numeric(series, errors="coerce")


def load_spot_snapshot(registry: Optional[ProviderRegistry] = None) -> Optional[Any]:
    """全市场实时快照，标准化列名。"""
    reg = registry or ProviderRegistry()
    raw = reg.get_spot_snapshot()
    if raw is None or raw.empty:
        return None
    df = raw.copy()
    rename = {
        "代码": "code",
        "名称": "name",
        "最新价": "price",
        "涨跌幅": "pct_change",
        "换手率": "turnover_rate",
        "成交量": "volume",
        "成交额": "amount",
        "总市值": "total_mv",
        "流通市值": "float_mv",
        "市盈率-动态": "pe_ttm",
        "市净率": "pb",
    }
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})
    if "code" not in df.columns:
        return None
    df["code"] = df["code"].map(normalize_code)
    df = df.loc[df["code"].notna() & df["code"].map(is_supported_code)].copy()
    if df.empty:
        return None
    for col in (
        "price",
        "pct_change",
        "turnover_rate",
        "volume",
        "amount",
        "total_mv",
        "float_mv",
        "pe_ttm",
        "pb",
    ):
        if col in df.columns:
            df[col] = pd_numeric(df[col])
    return df


# ==========================================
# 逐股补全
# ==========================================
# 基本面缓存版本：字段结构变化时递增，旧缓存直接忽略重建
# v2 = 增加 goodwill_to_equity（新浪资产负债表）
# v3 = 增加 dividend_yield（新浪分红明细）、fcf（财务摘要每股自由现金流 / 新浪现金流量表）
# v4 = FCF 总股本口径改为「同源总市值/现价 -> 东财总股本 -> 深市名录」，并对金融行业停用 OCF 口径
_FUNDAMENTALS_CACHE_VERSION = 4


def _cache_path(name: str) -> Path:
    directory = _cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{name}.pkl"


def _load_cache(name: str, max_age_hours: int = 24) -> Dict[str, Dict[str, Any]]:
    path = _cache_path(name)
    if not path.exists():
        return {}
    age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600.0
    if age_h > max_age_hours:
        return {}
    try:
        with path.open("rb") as fh:
            payload = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("缓存读取失败 %s: %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        return {}
    version = payload.get("__version__")
    records = payload.get("__records__")
    if version != _FUNDAMENTALS_CACHE_VERSION or not isinstance(records, dict):
        log.info("缓存 %s 版本不匹配（%s != %s），忽略并重建", name, version, _FUNDAMENTALS_CACHE_VERSION)
        return {}
    return records


def _save_cache(name: str, data: Dict[str, Dict[str, Any]]) -> None:
    path = _cache_path(name)
    try:
        with path.open("wb") as fh:
            pickle.dump({"__version__": _FUNDAMENTALS_CACHE_VERSION, "__records__": data}, fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("缓存写入失败 %s: %s", path, exc)


def enrich_fundamentals(
    codes: Iterable[str],
    registry: Optional[ProviderRegistry] = None,
    limit: int = 200,
    use_cache: bool = True,
    timeout: Optional[int] = None,
    workers: int = 4,
    market_data: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """逐股补全基本面（行业/上市时间/ROE/负债率/商誉/股息/FCF/资金流）。

    limit 控制单次请求量——全市场逐股拉取不现实，这里只对漏斗候选集补全。
    timeout/workers 防止个别数据源不可达时无限等待（单只超时即跳过该只）。
    market_data 是快照里的现价/总市值（代码 -> {"price":…, "total_mv":…}），
    用来给股息率与 FCF 提供一致的分母口径，省掉逐股重复取价。
    """
    reg = registry or ProviderRegistry()
    code_list = [str(c).zfill(6) for c in codes][:limit]
    if timeout is None:
        timeout = int(os.environ.get("QUANT_FUNDAMENTALS_TIMEOUT", "20"))

    cache = _load_cache("fundamentals") if use_cache else {}
    result: Dict[str, Dict[str, Any]] = {}
    to_fetch: List[str] = []

    for code in code_list:
        cached = cache.get(code)
        # 旧缓存（没有商誉/股息/FCF/归母权益/阶段输入字段）视为未完成，需要重新补全
        if cached is not None and all(
            key in cached
            for key in ("goodwill_to_equity", "dividend_yield", "fcf", "equity", "stage_report_period")
        ):
            result[code] = cached
        else:
            to_fetch.append(code)

    if not to_fetch:
        return result

    log.info("基本面补全：命中缓存 %d，需要拉取 %d（并发 %d，单只超时 %ss）", len(result), len(to_fetch), workers, timeout)

    def _fetch(code: str) -> Dict[str, Any]:
        try:
            data = reg.get_fundamentals(code)
        except Exception as exc:  # noqa: BLE001
            log.warning("基本面补全失败 %s: %s", code, exc)
            data = {"code": code}

        quote = (market_data or {}).get(code) or {}
        price = quote.get("price")
        total_mv = quote.get("total_mv")

        # 主力资金流：实测通道（东财 moneyflow）优先，不可用时回落到成交额方向代理。
        # 取不到就写 None（不编造数值），由上层按「数据不可得」跳过该条规则。
        try:
            flow_detail = reg.get_main_flow_detail(code)
        except Exception as exc:  # noqa: BLE001
            log.warning("资金流补全失败 %s: %s", code, exc)
            flow_detail = None
        if flow_detail is not None:
            data["main_outflow_5d_ratio"] = flow_detail.get("outflow_ratio")
            data["main_outflow_source"] = flow_detail.get("source")
            for note in flow_detail.get("notes") or []:
                log.debug("资金流口径 %s: %s", code, note)
        else:
            data["main_outflow_5d_ratio"] = None
            data["main_outflow_source"] = None

        # 股息率：近 12 个月已实施现金分红 / 现价。取不到写 None。
        try:
            dividend_detail = reg.get_dividend_detail(code, price=price, total_mv=total_mv)
        except Exception as exc:  # noqa: BLE001
            log.warning("股息率补全失败 %s: %s", code, exc)
            dividend_detail = None
        data["dividend_yield"] = (
            dividend_detail.get("dividend_yield") if dividend_detail else None
        )
        data["dividend_source"] = dividend_detail.get("source") if dividend_detail else None

        # 自由现金流（元）：每股企业自由现金流量 × 总股本；每股口径缺失时用现金流量表口径。
        try:
            cashflow_detail = reg.get_free_cash_flow_detail(code, price=price, total_mv=total_mv)
        except Exception as exc:  # noqa: BLE001
            log.warning("FCF 补全失败 %s: %s", code, exc)
            cashflow_detail = None
        data["fcf"] = cashflow_detail.get("fcf") if cashflow_detail else None
        data["fcf_source"] = cashflow_detail.get("source") if cashflow_detail else None

        # 产业阶段输入：营收 / 资本开支 / 合同负债 / 人工成本。
        # 规则引擎要这些字段才能判出 Stage1/2/3，否则永远兜底 Stage3（置信度 0.2）。
        try:
            stage_detail = reg.get_stage_inputs(code)
        except Exception as exc:  # noqa: BLE001
            log.warning("产业阶段输入补全失败 %s: %s", code, exc)
            stage_detail = None
        stage_keys = (
            "revenue",
            "rev_growth",
            "capex",
            "capex_intensity",
            "backlog_months",
            "prepaid_growth",
            "labor_cash",
            "labor_cost_growth",
            "headcount_growth",
            "staff_num",
            "staff_report_date",
            "headcount_source",
            "ocf",
            "net_profit",
            "cash_conversion",
        )
        for key in stage_keys:
            data[key] = stage_detail.get(key) if stage_detail else None
        data["stage_proxy_fields"] = list(stage_detail.get("proxy_fields") or []) if stage_detail else []
        data["stage_report_period"] = stage_detail.get("report_period") if stage_detail else None

        # 商誉/净资产：逐股接口（慢，约 1~3 秒/只），只对补全额度内的候选股调用；
        # 取不到就写 None（不编造数值），由上层按「数据不可得」跳过该条硬排除。
        # 同一个新浪资产负债表里已经拿到归母权益，顺手用它补 PB（总市值 / 归母权益）。
        try:
            goodwill_detail = reg.get_goodwill_detail(code)
        except Exception as exc:  # noqa: BLE001
            log.warning("商誉补全失败 %s: %s", code, exc)
            goodwill_detail = None
        goodwill = goodwill_detail.get("ratio") if goodwill_detail else None
        data["goodwill_to_equity"] = goodwill
        data["equity"] = goodwill_detail.get("equity") if goodwill_detail else None
        if data.get("pb") in (None, "") and goodwill_detail:
            equity = goodwill_detail.get("equity")
            if equity and total_mv:
                try:
                    data["pb"] = float(total_mv) / float(equity)
                    data["pb_source"] = "derived:total_mv/equity(sina_balance_sheet)"
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
        return data

    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(_fetch, code): code for code in to_fetch}
        for future in as_completed(futures, timeout=timeout * len(to_fetch) + 60):
            code = futures[future]
            try:
                data = future.result(timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                log.warning("基本面补全跳过 %s（超时或失败）: %s", code, exc)
                continue
            result[code] = data
            cache[code] = data
            done += 1
            if done % 20 == 0:
                log.info("  基本面补全进度 %d/%d", done, len(to_fetch))
                if use_cache:
                    _save_cache("fundamentals", cache)

    if use_cache and done:
        _save_cache("fundamentals", cache)
    return result


def _main_net_outflow_5d(code: str) -> Optional[float]:
    """近 5 日主力资金净流出占比（净流出额 / 5 日成交额）。

    已废弃：东财 moneyflow 表没有「成交额」列，这条老口径一直取不到值。
    现在由 ``ProviderRegistry.get_main_flow_detail`` 承担——东财「主力净流入-净占比」
    实测优先，不可达时回落到成交额方向代理。保留函数仅作兼容。
    """
    try:
        import akshare as ak
        import pandas as pd  # noqa: PLC0415

        market = "sh" if code.startswith(("6", "5")) else "sz"
        df = ak.stock_individual_fund_flow(stock=code, market=market)
        if df is None or df.empty:
            return None
        net_col = next((c for c in df.columns if "主力净流入-净额" in str(c)), None)
        amount_col = next((c for c in df.columns if "成交额" in str(c)), None)
        if net_col is None or amount_col is None:
            return None
        tail = df.tail(5)
        net = pd_numeric(tail[net_col]).sum()
        amount = pd_numeric(tail[amount_col]).sum()
        if not amount or pd.isna(amount) or amount <= 0:
            return None
        outflow = max(0.0, -float(net))
        return outflow / float(amount)
    except Exception as exc:  # noqa: BLE001
        log.debug("主力资金流获取失败 %s: %s", code, exc)
        return None


# ==========================================
# 合并成统一股票池
# ==========================================
CANONICAL_COLUMNS = [
    "code",
    "name",
    "price",
    "pe_ttm",
    "pb",
    "total_mv",
    "float_mv",
    "turnover_rate",
    "industry",
    "sw_l1",
    "is_st",
    "list_date",
    "list_days",
    "suspended",
    "debt_ratio",
    "goodwill_to_equity",
    "dividend_yield",
    "roe_3yr",
    "fcf",
    "rev_growth",
    "foreign_debt_ratio",
    "main_outflow_5d_ratio",
    "main_outflow_source",
    "dividend_source",
    "fcf_source",
    "pb_source",
    "equity",
    # 产业阶段判定输入
    "revenue",
    "capex",
    "capex_intensity",
    "backlog_months",
    "prepaid_growth",
    "labor_cash",
    "labor_cost_growth",
    "headcount_growth",
    "staff_num",
    "staff_report_date",
    "headcount_source",
    "ocf",
    "net_profit",
    "cash_conversion",
    "stage_report_period",
    "stage_proxy_fields",
    "pe_percentile",
]


def build_universe(
    market: str = "cn",
    enrich_limit: Optional[int] = None,
    registry: Optional[ProviderRegistry] = None,
    spec: Optional[Dict[str, Any]] = None,
    regime_state: Optional[str] = None,
) -> Optional[Any]:
    """构建统一股票池 DataFrame（含规范列）。返回 None 表示快照不可得。

    ``regime_state`` 非空时，快照级的 PE 粗筛也用攻/防两套阈值
    （``screener_engine.thresholds_by_regime``），否则补全额度仍按防守口径分配。
    """
    import pandas as pd

    reg = registry or ProviderRegistry()
    if enrich_limit is None:
        enrich_limit = int(reg.settings.enrich_limit)
    spec = spec if spec is not None else load_spec()
    snapshot = load_spot_snapshot(reg)
    if snapshot is None:
        log.error("全市场快照不可得，无法构建股票池")
        return None

    df = snapshot[[c for c in snapshot.columns if c in CANONICAL_COLUMNS]].copy()
    if "code" not in df.columns:
        return None

    df["is_st"] = (
        df["name"].astype(str).str.contains("ST", na=False)
        if "name" in df.columns
        else False
    )
    df["sw_l1"] = "未知"
    # 缺价格字段时不能判为停牌（否则会把整个市场筛空）
    df["suspended"] = df["price"].fillna(0).le(0) if "price" in df.columns else False

    # 全市场批量名录：一次调用取回上市日期 / 行业（不逐股调接口）
    listing = reg.get_listing_table()
    if listing:
        df["list_date"] = df["code"].map(lambda c: listing.get(c, {}).get("list_date"))
        df["industry"] = df["code"].map(lambda c: listing.get(c, {}).get("industry"))
        log.info(
            "名录补全：上市日期 %d/%d 只、行业 %d/%d 只",
            int(df["list_date"].notna().sum()),
            len(df),
            int(df["industry"].notna().sum()),
            len(df),
        )
    else:
        df["industry"] = None
        df["list_date"] = None
        log.warning("全市场名录不可得，上市日期与行业留空（相关规则将被跳过并记录告警）")

    # 先用快照做一次粗筛，只对候选集做逐股补全（补全成本高）
    if "pe_ttm" in df.columns and df["pe_ttm"].notna().any():
        pe_median = float(df["pe_ttm"].median())
        pe_ratio = float(spec_get(spec, "screener_engine.thresholds.pe_vs_median", 0.8))
        if regime_state:
            overlay = spec_get(
                spec, f"screener_engine.thresholds_by_regime.{regime_state}", None
            )
            if overlay and "pe_vs_median" in overlay:
                pe_ratio = float(overlay["pe_vs_median"])
        pe_cut = pe_median * pe_ratio
        pre = df[
            (~df["is_st"])
            & (~df["suspended"])
            & (df["pe_ttm"].isna() | (df["pe_ttm"] > 0) | (df["pe_ttm"] <= pe_cut))
        ].copy()
    else:
        log.warning("快照缺少 PE 字段，跳过快照级 PE 粗筛")
        pre = df[(~df["is_st"]) & (~df["suspended"])].copy()
    if "total_mv" in pre.columns and pre["total_mv"].notna().any():
        candidates = pre.sort_values("total_mv", ascending=False).head(enrich_limit)["code"].tolist()
    elif "amount" in pre.columns and pre["amount"].notna().any():
        # 没有市值时用成交额做流动性排序，保证补全额度花在主流标的上
        log.info("快照缺少市值，按成交额排序挑选 %d 只候选做基本面补全", enrich_limit)
        candidates = pre.sort_values("amount", ascending=False).head(enrich_limit)["code"].tolist()
    else:
        candidates = pre["code"].tolist()[:enrich_limit]

    enriched = enrich_fundamentals(candidates, registry=reg, limit=enrich_limit, market_data=_market_data(pre))
    if enriched:
        fund = pd.DataFrame(list(enriched.values()))
        fund = fund.drop_duplicates(subset=["code"])
        # 加前缀避免 merge 后缀把补充数据丢进 *_fund 列
        fund = fund.rename(columns={c: f"fund_{c}" for c in fund.columns if c != "code"})
        df = df.merge(fund, on="code", how="left")

        # 补充数据优先（快照里这些列多为 None）
        for col in CANONICAL_COLUMNS:
            if col == "code":
                continue
            fund_col = f"fund_{col}"
            if fund_col in df.columns:
                if col in df.columns:
                    df[col] = df[fund_col].where(df[fund_col].notna(), df[col])
                else:
                    df[col] = df[fund_col]
                df = df.drop(columns=[fund_col])

        # 只有拿到基本面的标的才进入 Stage 1：
        # 未补全的标的一旦参与打分，会因「同分并列」在排序中挤掉真实入选者。
        enriched_mask = df["pe_ttm"].notna() if "pe_ttm" in df.columns else df["code"].isin(candidates)
        if enriched_mask.any():
            dropped = int((~enriched_mask).sum())
            df = df.loc[enriched_mask].copy()
            log.info(
                "基本面补全覆盖 %d 只进入 Stage 1（其余 %d 只因补全额度未覆盖而排除，"
                "补全额度由 --enrich-limit 控制）",
                len(df),
                dropped,
            )

    if "industry" in df.columns:
        df["sw_l1"] = df["industry"].map(sw_l1)
    df["list_days"] = _list_days(df)
    return df


def _market_data(df: Any) -> Dict[str, Dict[str, float]]:
    """从快照取现价/总市值，供股息率与 FCF 用一致的分母口径。

    同一张快照里取，避免逐股重复请求，也避免不同来源的价格/市值口径打架。
    """
    out: Dict[str, Dict[str, float]] = {}
    if df is None or getattr(df, "empty", True) or "code" not in df.columns:
        return out
    has_price = "price" in df.columns
    has_mv = "total_mv" in df.columns
    if not has_price and not has_mv:
        return out
    for row in df.to_dict("records"):
        code = normalize_code(row.get("code"))
        if not code:
            continue
        item: Dict[str, float] = {}
        price = row.get("price")
        if price is not None and price == price and price > 0:
            item["price"] = float(price)
        mv = row.get("total_mv")
        if mv is not None and mv == mv and mv > 0:
            item["total_mv"] = float(mv)
        if item:
            out[code] = item
    return out


def _list_days(df: Any) -> Any:
    import pandas as pd

    if "list_date" not in df.columns:
        return None
    parsed = pd.to_datetime(df["list_date"], errors="coerce")
    days = (pd.Timestamp.now().normalize() - parsed).dt.days
    return days.astype("float")


__all__ = [
    "CANONICAL_COLUMNS",
    "sw_l1",
    "normalize_code",
    "is_supported_code",
    "SUPPORTED_PREFIXES",
    "load_spot_snapshot",
    "enrich_fundamentals",
    "build_universe",
]
