"""历史行情抓取子进程。

为什么单独进程：
- Baostock 客户端绑定创建线程，在 Web 服务的后台线程里 login 会失败
  （error_code=10001011，"login failed!"），必须回到主线程；
- 抓取耗时 10~60 秒，放子进程里 Web 服务不会被阻塞，也崩不了一起带走。

用法（由 ProviderRegistry 自动调用，也可手工调试）::

    python -m quant_picker.data.fetch_worker --codes 600519,000001 --out D:\\ai\\cache\\history.pkl
"""

from __future__ import annotations

import argparse
import logging
import os
import pickle
import sys
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger(__name__)


def fetch_many(codes: List[str], timeout: Optional[int] = None) -> Dict[str, object]:
    """抓取多只股票的历史日线，返回 {code: DataFrame}。

    第一轮失败的代码会再来一轮：
    实测 Baostock 偶发 socket 超时（自身要卡满 30 秒才报错），
    同一个代码重试一次基本都能从 akshare 通道拿到数据，
    不重试就会在 Stage3 变成「历史行情缺失」。
    """
    from .providers import ProviderRegistry

    registry = ProviderRegistry()
    out: Dict[str, object] = {}
    failed: List[str] = []

    for code in codes:
        df = _fetch_one(registry, code, timeout)
        if df is not None:
            out[code] = df
        else:
            failed.append(code)

    if failed:
        log.warning("第一轮未取到历史行情 %d 只，重试一轮: %s", len(failed), ",".join(failed))
        retry_failed = []
        for code in failed:
            df = _fetch_one(registry, code, timeout)
            if df is not None:
                out[code] = df
            else:
                retry_failed.append(code)
        if retry_failed:
            log.warning("重试后仍缺历史行情: %s", ",".join(retry_failed))
    return out


def _fetch_one(registry, code: str, timeout: Optional[int]):
    """抓取单只历史日线，失败返回 None（不抛异常）。"""
    try:
        df = registry.get_history(code, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("历史行情抓取失败 %s: %s", code, exc)
        return None
    if df is not None and not getattr(df, "empty", True):
        log.info("历史行情 %s -> %d 行", code, len(df))
        return df
    log.warning("历史行情 %s 全部 provider 无数据", code)
    return None


def _load_existing(path: Path) -> Dict[str, object]:
    """读取已有的批量缓存（读不出来就当空）。"""
    if not path.exists():
        return {}
    try:
        with path.open("rb") as fh:
            data = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001
        log.warning("已有历史行情缓存读取失败 %s: %s", path, exc)
        return {}
    return dict(data) if isinstance(data, dict) else {}


def _load_fresh_caches(out: Path, max_age_h: float = 24.0) -> Dict[str, object]:
    """把逐股缓存里仍在有效期内的行情读出来。

    逐股缓存（``<out 目录>/<code>.pkl``）是行情新鲜度的权威：
    ProviderRegistry.get_history 每次成功抓取都会写它，读取时按 24 小时过期。
    聚合文件是「可回测标的列表」的来源，只装本次抓到的那几只会让列表空掉，
    所以要把仍在有效期内的逐股缓存一并并进来。
    """
    import time

    out_dict: Dict[str, object] = {}
    now = time.time()
    try:
        files = sorted(out.parent.glob("*.pkl"))
    except OSError:
        return out_dict
    for path in files:
        if path.name.startswith("_"):
            continue
        try:
            if (now - path.stat().st_mtime) / 3600.0 > max_age_h:
                continue
            with path.open("rb") as fh:
                out_dict[path.stem] = pickle.load(fh)
        except Exception as exc:  # noqa: BLE001
            log.debug("逐股历史行情缓存读取失败 %s: %s", path, exc)
            continue
    return out_dict


def _stale_codes(out: Path, codes: List[str], max_age_h: float = 24.0) -> set:
    """逐股缓存明确过期的代码。

    聚合文件里「逐股缓存已过期」的条目要丢掉，免得上层拿到陈旧行情；
    没有逐股缓存文件可判断的条目保留（总比没有强）。
    """
    import time

    stale = set()
    now = time.time()
    for code in codes:
        path = out.parent / f"{code}.pkl"
        try:
            if path.exists() and (now - path.stat().st_mtime) / 3600.0 > max_age_h:
                stale.add(code)
        except OSError:
            continue
    return stale


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="quant_picker.data.fetch_worker")
    parser.add_argument("--codes", required=True, help="逗号分隔的 6 位代码")
    parser.add_argument("--out", required=True, help="输出 pickle 路径")
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--log-level", default="WARNING")
    args = parser.parse_args(argv)

    from ..config import load_dotenv_if_present  # noqa: PLC0415
    from ..logging_setup import configure_logging  # noqa: PLC0415

    load_dotenv_if_present()
    configure_logging("worker", level=args.log_level, overwrite=False)

    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    prev_worker_flag = os.environ.get("QUANT_IS_FETCH_WORKER")
    os.environ["QUANT_IS_FETCH_WORKER"] = "1"
    try:
        result = fetch_many(codes, timeout=args.timeout)
    finally:
        if prev_worker_flag is None:
            os.environ.pop("QUANT_IS_FETCH_WORKER", None)
        else:
            os.environ["QUANT_IS_FETCH_WORKER"] = prev_worker_flag

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # 合并而不是覆盖：
    # out 是跨多次运行共享的行情缓存，整份覆盖意味着
    # 「这一批没抓到」就会把之前抓到的行情全清掉（网络抖动一次即清缓存）。
    merged = _load_existing(out)
    # 逐股缓存是新鲜度的权威，先并入仍在有效期内的那些
    merged.update(_load_fresh_caches(out))
    # 本次抓到的最新数据覆盖同名的旧条目
    if result:
        merged.update(result)
    # 只保留「本次抓到」或「逐股缓存未过期」的条目：
    # 过期行情留着没意义，还会让上层误以为数据是最新的。
    stale = _stale_codes(out, list(merged))
    merged = {code: frame for code, frame in merged.items() if code not in stale}
    tmp = out.with_suffix(out.suffix + ".tmp")
    with tmp.open("wb") as fh:
        pickle.dump(merged, fh)
    tmp.replace(out)
    log.info(
        "已写出 %d 只历史行情（本次新增/更新 %d 只）-> %s",
        len(merged),
        len(result),
        out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
