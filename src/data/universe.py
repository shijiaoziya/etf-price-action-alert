"""120-ETF universe: full-market discovery, index-name deduplication, and hierarchical clustering."""

from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_UNIVERSE_PATH = ROOT_DIR / "config" / "etf_universe.json"
DEFAULT_EXTRA_UNIVERSE_PATH = ROOT_DIR / "config" / "etf_extra_universe.json"

EASTMONEY_FUNDCODE_URL = "https://fund.eastmoney.com/js/fundcode_search.js"
TENCENT_QUOTE_URL = "https://qt.gtimg.cn/q="

MONEY_ETF_KEYWORDS = (
    "货币",
    "添益",
    "日利",
    "快线",
    "保证金",
    "现金",
    "理财",
    "华宝添益",
    "银华日利",
)

EXCLUDE_NAME_KEYWORDS = (
    "联接",
    "货币",
    "短债",
    "短融",
    "国债",
    "政金债",
    "地债",
    "地方债",
    "城投",
    "公司债",
    "同业存单",
    "科创债",
    "信用债",
    "可转债",
    "债",
    "基准做市",
    "快线",
    "添益",
    "日利",
    "保证金",
    "现金",
    "理财",
)

EXCLUDE_FTYPE_KEYWORDS = ("货币", "债券", "固收")

SCARCE_KEYWORDS = ("德国", "法国", "沙特", "东南亚", "日经", "豆粕", "能源化工", "有色")

FUND_COMPANIES = sorted(
    [
        "华泰柏瑞", "易方达", "华夏", "南方", "广发", "嘉实", "博时", "国泰", "天弘", "鹏华",
        "工银瑞信", "工银", "富国", "华安", "建信", "汇添富", "招商", "景顺长城", "景顺", "银华",
        "平安", "华宝", "大成", "万家", "兴业", "海富通", "中银", "国联安", "西藏东财", "东财",
        "摩根", "浦银安盛", "浦银", "西部利得", "永赢", "前海开源", "方正富邦", "华富", "国寿安保",
        "中金", "融通", "长城", "长信", "民生加银", "诺安", "泰康", "东兴", "申万菱信", "兴银",
        "国投瑞银", "浙商", "中泰", "财通", "华商", "中邮", "农银汇理", "交银施罗德", "光大保德信",
        "上投摩根", "泰达宏利", "宏利", "鑫元", "太平", "红土创新", "同泰", "贝莱德", "东方红",
        "中欧", "安信", "信达澳亚", "德邦", "国联", "银河", "中信建投", "中信保诚", "汇安", "泓德",
        "华泰紫金", "中航", "金鹰", "博道", "创金合信", "国海富兰克林", "中融", "兴华", "惠升",
    ],
    key=len,
    reverse=True,
)

INDEX_ALIASES = {
    "300": "沪深300",
    "A500": "中证A500",
    "500": "中证500",
    "1000": "中证1000",
    "2000": "中证2000",
    "A50": "中证A50",
    "金": "黄金",
    "上海金": "黄金",
    "AI": "人工智能",
    "新能车": "新能源车",
    "新能源汽车": "新能源车",
    "纳指100": "纳斯达克",
    "纳指": "纳斯达克",
    "纳斯达克100": "纳斯达克",
}

CROSS_BORDER_KEYWORDS = (
    "港股",
    "恒生",
    "H股",
    "香港",
    "纳指",
    "纳斯达克",
    "标普",
    "道琼斯",
    "美股",
    "美国",
    "日经",
    "东京",
    "日本",
    "德国",
    "法国",
    "欧洲",
    "英国",
    "印度",
    "越南",
    "沙特",
    "中韩",
    "东南亚",
    "亚太",
    "全球",
    "海外",
    "中概",
    "中国互联",
    "跨境",
    "富时中国",
)

SECTOR_KEYWORDS = (
    "芯片",
    "半导体",
    "人工智能",
    "AI",
    "医药",
    "医疗",
    "创新药",
    "中药",
    "生物",
    "新能源",
    "新能车",
    "电池",
    "储能",
    "光伏",
    "军工",
    "国防",
    "银行",
    "证券",
    "券商",
    "保险",
    "金融",
    "消费",
    "酒",
    "食品",
    "有色",
    "稀土",
    "软件",
    "计算机",
    "通信",
    "5G",
    "机器人",
    "汽车",
    "智能",
    "电力",
    "电网",
    "煤炭",
    "化工",
    "钢铁",
    "地产",
    "传媒",
    "游戏",
    "农业",
    "养殖",
    "畜牧",
    "卫星",
    "航空",
    "制造",
    "工业",
    "基建",
    "物流",
    "旅游",
    "影视",
    "教育",
    "环保",
    "碳中和",
    "黄金股",
    "信创",
    "算力",
    "云计算",
    "大数据",
    "电子",
    "家电",
    "机械",
)

BROAD_KEYWORDS = (
    "沪深300",
    "300ETF",
    "上证50",
    "中证500",
    "500ETF",
    "中证1000",
    "1000ETF",
    "中证2000",
    "2000ETF",
    "国证2000",
    "A500",
    "A50",
    "A100",
    "中证100",
    "中证800",
    "上证180",
    "上证380",
    "上证指数",
    "深证100",
    "深证50",
    "深证成指",
    "创业板",
    "科创50",
    "科创100",
    "科创200",
    "科创综指",
    "科创成长",
    "双创",
    "科创创业",
    "北证",
    "超大盘",
    "中小100",
    "红利",
    "高股息",
    "现金流",
    "价值",
    "成长",
    "质量",
    "低波",
    "增强",
    "国企",
    "央企",
    "MSCI",
)

# Minimum daily turnover (in 10k RMB) required for broad/style/regional ETFs
# to prevent low-liquidity ETFs from re-entering the core pool on future rebuilds.
MIN_BROAD_TURNOVER_WAN: float = 3000.0
BROAD_LIQUIDITY_KEYWORDS: tuple[str, ...] = (
    "ESG",
    "基本面",
    "G60",
    "成渝",
    "一带一路",
    "国货",
    "专精特新",
    "新经济",
    "超大盘",
    "A100",
)


def _make_session() -> requests.Session:
    """Create a requests.Session bypassing system proxy with standard UA."""
    sess = requests.Session()
    sess.trust_env = False
    sess.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    return sess


def normalize_index_key(name: str) -> str:
    """Strip fund-company names and ETF suffix to obtain a canonical index/theme key."""
    s = name
    idx = s.find("ETF")
    if idx > 0:
        s = s[:idx]
    for comp in FUND_COMPANIES:
        s = s.replace(comp, "")
    s = re.sub(r"\s+", "", s).upper()
    return INDEX_ALIASES.get(s, s)


def discover_market_etfs(timeout: int = 20) -> list[dict[str, str]]:
    """Discover all SH/SZ listed equity/cross-border/commodity ETFs from Eastmoney."""
    sess = _make_session()
    resp = sess.get(EASTMONEY_FUNDCODE_URL, timeout=timeout)
    resp.raise_for_status()
    m = re.search(r"var\s+r\s*=\s*(\[.*\]);", resp.text, re.S)
    if not m:
        raise RuntimeError("Failed to parse fundcode_search.js payload")
    raw = json.loads(m.group(1))

    discovered: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in raw:
        if len(row) < 4:
            continue
        code = str(row[0]).strip()
        name = str(row[2]).strip()
        ftype = str(row[3]).strip()
        if not code.startswith(("51", "56", "58", "159")) or "ETF" not in name:
            continue
        if any(k in name for k in EXCLUDE_NAME_KEYWORDS):
            continue
        if any(k in ftype for k in EXCLUDE_FTYPE_KEYWORDS):
            continue
        if code in seen:
            continue
        seen.add(code)
        ex = "sz" if code.startswith("159") else "sh"
        discovered.append(
            {
                "symbol": code,
                "exchange": ex,
                "eastmoney_name": name,
                "ftype": ftype,
            }
        )
    return discovered


def fetch_live_quotes_and_dedupe_indices(
    candidates: list[dict[str, str]],
    min_turnover_wan: float = 300.0,
    min_scarce_turnover_wan: float = 100.0,
    batch_size: int = 60,
    timeout: int = 15,
) -> tuple[list[dict[str, Any]], int]:
    """Fetch Tencent live quotes, apply gentle liquidity floor, and keep best-liquid ETF per unique index."""
    sess = _make_session()
    by_full = {f"{c['exchange']}{c['symbol']}": c for c in candidates}
    keys = list(by_full.keys())

    live_rows: list[dict[str, Any]] = []
    for i in range(0, len(keys), batch_size):
        batch = keys[i : i + batch_size]
        url = TENCENT_QUOTE_URL + ",".join(batch)
        resp = sess.get(url, timeout=timeout)
        resp.raise_for_status()
        for line in resp.text.strip().splitlines():
            if "=" not in line:
                continue
            left, right = line.split("=", 1)
            full = left.replace("v_", "").strip()
            item = by_full.get(full)
            if item is None:
                continue
            parts = right.strip('" ;').split("~")
            if len(parts) <= 37:
                continue
            tname = parts[1].strip()
            try:
                price = float(parts[3] or 0.0)
            except ValueError:
                price = 0.0
            try:
                turn_wan = float(parts[37] or 0.0)
            except ValueError:
                turn_wan = 0.0
            if not tname or price <= 0.0 or turn_wan <= 0.0:
                continue

            is_scarce = item["ftype"] in ("指数型-其他", "指数型-海外股票") or any(
                k in tname for k in SCARCE_KEYWORDS
            )
            floor = min_scarce_turnover_wan if is_scarce else min_turnover_wan
            if turn_wan < floor:
                continue

            cat, _ = classify_etf(tname, item["ftype"])
            is_broad_or_style = cat == "宽基策略" or any(
                k in tname for k in BROAD_LIQUIDITY_KEYWORDS
            )
            if is_broad_or_style and turn_wan < MIN_BROAD_TURNOVER_WAN:
                continue

            live_rows.append(
                {
                    "symbol": item["symbol"],
                    "exchange": item["exchange"],
                    "name": tname,
                    "ftype": item["ftype"],
                    "price": price,
                    "turnover_wan": turn_wan,
                    "index_key": normalize_index_key(tname),
                }
            )
        time.sleep(0.05)

    live_rows.sort(key=lambda r: r["turnover_wan"], reverse=True)
    unique_by_index: dict[str, dict[str, Any]] = {}
    for row in live_rows:
        idx_key = row["index_key"]
        if idx_key not in unique_by_index:
            unique_by_index[idx_key] = row

    return list(unique_by_index.values()), len(live_rows)


def classify_etf(name: str, ftype: str) -> tuple[str, str]:
    """Classify an ETF into (category, sub_category) from its live name and Eastmoney ftype."""
    idx = name.find("ETF")
    sub = name[:idx].strip() if idx > 0 else name.strip()
    if not sub:
        sub = name.strip()

    # 1. Commodity futures ETFs
    if ftype == "指数型-其他" or (
        any(k in name for k in ("黄金", "上海金", "豆粕", "能源化工", "有色期货", "白银"))
        and "股" not in name
        and "金属" not in name
    ):
        if "黄金" in name or "上海金" in name or "金ETF" in name:
            return "商品", "黄金"
        if "豆粕" in name:
            return "商品", "豆粕"
        if "能源化工" in name:
            return "商品", "能源化工"
        if "有色" in name:
            return "商品", "有色期货"
        return "商品", sub

    # 2. Cross-border ETFs (HK / US / Global)
    if ftype == "指数型-海外股票" or any(k in name for k in CROSS_BORDER_KEYWORDS):
        return "跨境", sub

    # 3. Broad-based & Strategy ETFs (exclude sector/theme ETFs)
    has_sector = any(k in name for k in SECTOR_KEYWORDS)
    if not has_sector and any(k in name for k in BROAD_KEYWORDS):
        return "宽基策略", sub

    # 4. Bond / Convertible-bond ETFs
    if "债券" in ftype or "固收" in ftype or any(
        k in name
        for k in (
            "可转债",
            "国债",
            "政金债",
            "短债",
            "短融",
            "信用债",
            "公司债",
            "城投",
            "地方债",
            "地债",
            "基准做市",
            "同业存单",
            "科创债",
            "债ETF",
        )
    ):
        return "债券", sub

    # 5. Industry / Sector / Theme ETFs
    return "行业", sub


def load_universe(path: Path | str = DEFAULT_UNIVERSE_PATH) -> list[dict[str, str]]:
    """Load ETF universe from JSON file."""
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"Expected list in {p}, got {type(data).__name__}")
    return data


def save_universe(etfs: list[dict[str, str]], path: Path | str = DEFAULT_UNIVERSE_PATH) -> Path:
    """Save ETF universe to UTF-8 JSON file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        json.dump(etfs, f, ensure_ascii=False, indent=2)
    return p


def load_extra_etf_universe(path: Path | str = DEFAULT_EXTRA_UNIVERSE_PATH) -> list[dict[str, Any]]:
    """Load extra (out-of-pool) ETF universe from JSON file."""
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"Expected list in {p}, got {type(data).__name__}")
    return data


def save_extra_etf_universe(
    etfs: list[dict[str, Any]],
    path: Path | str = DEFAULT_EXTRA_UNIVERSE_PATH,
) -> Path:
    """Save extra (out-of-pool) ETF universe to UTF-8 JSON file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        json.dump(etfs, f, ensure_ascii=False, indent=2)
    return p


def discover_extra_etfs(
    in_pool_path: Path | str = DEFAULT_UNIVERSE_PATH,
    timeout: int = 20,
    batch_size: int = 60,
) -> list[dict[str, Any]]:
    """Discover all tradable SH/SZ ETFs outside the core 120 pool (excluding money-market ETFs)."""
    sess = _make_session()
    resp = sess.get(EASTMONEY_FUNDCODE_URL, timeout=timeout)
    resp.raise_for_status()
    m = re.search(r"var\s+r\s*=\s*(\[.*\]);", resp.text, re.S)
    if not m:
        raise RuntimeError("Failed to parse fundcode_search.js payload")
    raw = json.loads(m.group(1))

    in_pool_syms: set[str] = set()
    in_pool_p = Path(in_pool_path)
    if in_pool_p.exists():
        in_pool_syms = {str(e["symbol"]).strip() for e in load_universe(in_pool_p)}

    candidates: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in raw:
        if len(row) < 4:
            continue
        code = str(row[0]).strip()
        name = str(row[2]).strip()
        ftype = str(row[3]).strip()
        if len(code) != 6 or not code.isdigit() or not code.startswith(("51", "56", "58", "15")):
            continue
        if "ETF" not in name.upper() and "ETF" not in ftype.upper():
            continue
        if "联接" in name or "联接" in ftype:
            continue
        if any(k in name for k in MONEY_ETF_KEYWORDS) or "货币" in ftype:
            continue
        if code in in_pool_syms or code in seen:
            continue
        seen.add(code)
        ex = "sz" if code.startswith("15") else "sh"
        candidates.append(
            {
                "symbol": code,
                "exchange": ex,
                "eastmoney_name": name,
                "ftype": ftype,
            }
        )

    by_full = {f"{c['exchange']}{c['symbol']}": c for c in candidates}
    keys = list(by_full.keys())
    extra_etfs: list[dict[str, Any]] = []

    for i in range(0, len(keys), batch_size):
        batch = keys[i : i + batch_size]
        q_resp = sess.get(TENCENT_QUOTE_URL + ",".join(batch), timeout=timeout)
        q_resp.raise_for_status()
        for line in q_resp.text.strip().splitlines():
            if "=" not in line:
                continue
            left, right = line.split("=", 1)
            full = left.replace("v_", "").strip()
            item = by_full.get(full)
            if item is None:
                continue
            parts = right.strip('" ;').split("~")
            if len(parts) <= 37:
                continue
            tname = parts[1].strip()
            try:
                price = float(parts[3] or 0.0)
            except ValueError:
                price = 0.0
            if not tname or price <= 0.0:
                continue
            # Re-check money-market keywords against live Tencent name
            if any(k in tname for k in MONEY_ETF_KEYWORDS):
                continue

            cat, sub = classify_etf(tname, item["ftype"])
            code = item["symbol"]
            extra_etfs.append(
                {
                    "id": code,
                    "symbol": code,
                    "code": code,
                    "board": "etf_extra",
                    "name": tname,
                    "exchange": item["exchange"],
                    "category": cat,
                    "sub_category": sub,
                    "in_pool": False,
                }
            )
        time.sleep(0.03)

    extra_etfs.sort(key=lambda r: r["symbol"])
    return extra_etfs


def _corr_stats(corr_mat: pd.DataFrame, symbols: list[str]) -> dict[str, Any]:
    """Compute pairwise correlation summary statistics for a symbol list."""
    sub = corr_mat.loc[symbols, symbols].to_numpy(dtype="float64")
    iu = np.triu_indices_from(sub, k=1)
    pairs = sub[iu]
    pairs = pairs[~np.isnan(pairs)]
    if len(pairs) == 0:
        return {
            "pairs_ge_095": 0,
            "pairs_ge_093": 0,
            "pairs_ge_090": 0,
            "max_corr": 0.0,
            "mean_corr": 0.0,
        }
    return {
        "pairs_ge_095": int((pairs >= 0.95).sum()),
        "pairs_ge_093": int((pairs >= 0.93).sum()),
        "pairs_ge_090": int((pairs >= 0.90).sum()),
        "max_corr": round(float(np.max(np.abs(pairs))), 4),
        "mean_corr": round(float(np.mean(pairs)), 4),
    }


def _cluster_category_pick(
    items: list[dict[str, Any]],
    corr_mat: pd.DataFrame,
    target_k: int,
    linkage_method: str = "average",
) -> list[dict[str, Any]]:
    """Hierarchically cluster `items` by d = 1 - corr into `target_k` clusters, picking 1 rep per cluster."""
    if len(items) <= target_k:
        return list(items)

    syms = [it["symbol"] for it in items]
    sub_corr = corr_mat.loc[syms, syms].to_numpy(dtype="float64")
    sub_corr = np.nan_to_num(sub_corr, nan=0.0)
    sub_corr = np.clip(sub_corr, -1.0, 1.0)
    dist = 1.0 - sub_corr
    np.fill_diagonal(dist, 0.0)
    dist = 0.5 * (dist + dist.T)
    dist = np.clip(dist, 0.0, 2.0)

    condensed = squareform(dist, checks=False)
    Z = linkage(condensed, method=linkage_method)
    labels = fcluster(Z, t=target_k, criterion="maxclust")

    clusters: dict[int, list[dict[str, Any]]] = {}
    for item, lbl in zip(items, labels):
        clusters.setdefault(int(lbl), []).append(item)

    reps: list[dict[str, Any]] = []
    for lbl in sorted(clusters.keys()):
        group = sorted(clusters[lbl], key=lambda x: x["turnover_wan"], reverse=True)
        reps.append(group[0])
    return reps


def select_uncorrelated_universe(
    target_count: int = 120,
    lookback_days: int = 400,
    min_periods: int = 45,
    min_history_bars: int = 60,
    hard_corr_cap: float = 0.93,
    cache_dir: Path | str = ROOT_DIR / "data" / "cache",
    max_workers: int = 8,
) -> dict[str, Any]:
    """Full-market index-deduped discovery + hierarchical clustering into 120 constituent-diverse ETFs."""
    from src.data.cleaner import clean_ohlcv, load_ohlcv
    from src.data.fetcher import FQKLINE_PROXY_URL, _parse_tencent_bars, _request_json

    discovered = discover_market_etfs()
    unique_candidates, live_passed_count = fetch_live_quotes_and_dedupe_indices(discovered)

    candidates: list[dict[str, Any]] = []
    for row in unique_candidates:
        cat, sub = classify_etf(row["name"], row["ftype"])
        candidates.append(
            {
                "symbol": row["symbol"],
                "name": row["name"],
                "exchange": row["exchange"],
                "category": cat,
                "sub_category": sub,
                "turnover_wan": row["turnover_wan"],
                "index_key": row["index_key"],
            }
        )

    def _load_or_fetch_1d(item: dict[str, Any]) -> dict[str, Any]:
        sym = item["symbol"]
        ex = item["exchange"]
        try:
            df_1d = load_ohlcv(sym, "1d", cache_dir=cache_dir)
            if df_1d is None or df_1d.empty:
                time.sleep(0.08)
                full = f"{ex}{sym}"
                j = _request_json(
                    FQKLINE_PROXY_URL,
                    {"param": f"{full},day,,,450,hfq"},
                    retries=4,
                )
                d_data = j.get("data", {}).get(full, {})
                rows = d_data.get("hfqday") or d_data.get("day") or []
                raw_df = _parse_tencent_bars(rows, sym, is_hourly=False)
                df_1d = clean_ohlcv(raw_df, sym, "1d") if not raw_df.empty else raw_df
            return {
                "etf": item,
                "d_bars": len(df_1d) if df_1d is not None else 0,
                "df_1d": df_1d,
            }
        except Exception as exc:
            logger.warning("Candidate %s (%s) 1d fetch failed: %s", sym, item["name"], exc)
            return {"etf": item, "d_bars": 0, "df_1d": None}

    loaded: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_load_or_fetch_1d, c) for c in candidates]
        for fut in as_completed(futs):
            loaded.append(fut.result())

    active = [
        r for r in loaded if r["d_bars"] >= min_history_bars and r["df_1d"] is not None
    ]
    if len(active) < target_count:
        raise RuntimeError(f"Only {len(active)} active candidates (>= {min_history_bars} bars), need {target_count}")

    closes: dict[str, pd.Series] = {}
    for r in active:
        sym = r["etf"]["symbol"]
        s_close = r["df_1d"].set_index("timestamp")["close"].tail(lookback_days + 1)
        closes[sym] = np.log(s_close).diff().dropna()

    ret_df = pd.DataFrame(closes)
    cov_mat = ret_df.cov(min_periods=min_periods)
    corr_mat = ret_df.corr(min_periods=min_periods)

    active_items = [r["etf"] for r in active]
    all_active_syms = [e["symbol"] for e in active_items]
    before_stats = _corr_stats(corr_mat, all_active_syms)

    # Group active unique-index ETFs by category
    by_cat: dict[str, list[dict[str, Any]]] = {"商品": [], "跨境": [], "宽基策略": [], "行业": []}
    for it in active_items:
        by_cat.setdefault(it["category"], []).append(it)

    # Commodity: keep at most 1 per commodity sub_category (max 6)
    seen_comm: set[str] = set()
    comm_picked: list[dict[str, Any]] = []
    for it in sorted(by_cat["商品"], key=lambda x: x["turnover_wan"], reverse=True):
        if it["sub_category"] not in seen_comm:
            seen_comm.add(it["sub_category"])
            comm_picked.append(it)
            if len(comm_picked) >= 6:
                break

    # Target quotas: 商品(4~6), 跨境(22~26 -> 24), 宽基策略(20~22 -> 21), 行业(remainder -> ~71)
    k_cross = min(24, len(by_cat["跨境"]))
    k_broad = min(21, len(by_cat["宽基策略"]))
    k_ind = target_count - len(comm_picked) - k_cross - k_broad

    cross_picked = _cluster_category_pick(by_cat["跨境"], corr_mat, k_cross)
    broad_picked = _cluster_category_pick(by_cat["宽基策略"], corr_mat, k_broad)
    ind_picked = _cluster_category_pick(by_cat["行业"], corr_mat, k_ind)

    selected_items = comm_picked + cross_picked + broad_picked + ind_picked
    selected_syms = {e["symbol"] for e in selected_items}

    # Enforce hard correlation cap (< 0.93 across all pairs): iteratively swap out lower-turnover violator
    pool_by_cat = {
        cat: sorted(items, key=lambda x: x["turnover_wan"], reverse=True)
        for cat, items in by_cat.items()
    }
    for _ in range(50):
        syms_list = [e["symbol"] for e in selected_items]
        sub = corr_mat.loc[syms_list, syms_list].to_numpy(dtype="float64")
        np.fill_diagonal(sub, 0.0)
        max_idx = np.unravel_index(np.nanargmax(np.abs(sub)), sub.shape)
        max_val = abs(float(sub[max_idx]))
        if max_val < hard_corr_cap:
            break

        i, j = max_idx
        drop_idx = i if selected_items[i]["turnover_wan"] < selected_items[j]["turnover_wan"] else j
        dropped = selected_items[drop_idx]
        cat = dropped["category"]
        other_syms = [e["symbol"] for idx_e, e in enumerate(selected_items) if idx_e != drop_idx]

        # Find best replacement in same category with lowest max_corr to existing selected
        best_rep = None
        best_score = 999.0
        for cand in pool_by_cat.get(cat, []):
            csym = cand["symbol"]
            if csym in selected_syms:
                continue
            if cat == "商品" and cand["sub_category"] in {e["sub_category"] for e in selected_items if e["category"] == "商品" and e["symbol"] != dropped["symbol"]}:
                continue
            c_corrs = [
                abs(float(corr_mat.loc[csym, osym]))
                for osym in other_syms
                if not np.isnan(corr_mat.loc[csym, osym])
            ]
            c_max = max(c_corrs) if c_corrs else 0.0
            if c_max < hard_corr_cap and c_max < best_score:
                best_score = c_max
                best_rep = cand

        if best_rep is None:
            raise RuntimeError(f"Cannot resolve corr >= {hard_corr_cap} for {dropped['symbol']} ({dropped['name']})")

        selected_syms.remove(dropped["symbol"])
        selected_syms.add(best_rep["symbol"])
        selected_items[drop_idx] = best_rep

    selected_items.sort(key=lambda x: x["turnover_wan"], reverse=True)
    final_syms = [e["symbol"] for e in selected_items]
    after_stats = _corr_stats(corr_mat, final_syms)
    if after_stats["max_corr"] >= hard_corr_cap or after_stats["pairs_ge_093"] > 0:
        raise RuntimeError(f"Hard correlation cap violated: {after_stats}")

    clean_universe = [
        {
            "symbol": e["symbol"],
            "name": e["name"],
            "exchange": e["exchange"],
            "category": e["category"],
            "sub_category": e["sub_category"],
        }
        for e in selected_items
    ]

    return {
        "selected": clean_universe,
        "selected_with_turnover": selected_items,
        "discovered_count": len(discovered),
        "live_passed_count": live_passed_count,
        "candidate_count": len(candidates),
        "active_count": len(active),
        "before_stats": before_stats,
        "after_stats": after_stats,
        "category_counts": validate_universe_counts(clean_universe),
        "cov_shape": list(cov_mat.shape),
    }


def cleanup_unused_cache(
    etfs: list[dict[str, str]],
    cache_dir: Path | str = ROOT_DIR / "data" / "cache",
) -> dict[str, int]:
    """Remove cached parquet/csv files for symbols no longer in the active universe."""
    keep = {e["symbol"] for e in etfs}
    removed: dict[str, int] = {}
    base = Path(cache_dir)
    for tf in ("1d", "1w", "1h"):
        tf_dir = base / tf
        count = 0
        if tf_dir.exists():
            for fp in tf_dir.iterdir():
                if fp.is_file() and fp.suffix in (".parquet", ".csv") and fp.stem not in keep:
                    fp.unlink()
                    count += 1
        removed[tf] = count
    return removed


def _check_single_etf(etf: dict[str, str], timeout: int = 12) -> dict[str, Any]:
    """Verify a single ETF against Tencent Finance quote, daily, weekly, and 1h endpoints."""
    sym = etf["symbol"]
    full = f"{etf['exchange']}{sym}"
    s = _make_session()
    res: dict[str, Any] = {
        "symbol": sym,
        "full": full,
        "ok": False,
        "tencent_name": "",
        "turnover_wan": 0.0,
        "d_bars": 0,
        "w_bars": 0,
        "h_bars": 0,
        "error": None,
    }
    try:
        qr = s.get(f"https://qt.gtimg.cn/q={full}", timeout=timeout)
        line = qr.text.strip()
        if "=" in line:
            parts = line.split("=", 1)[1].strip('"; ').split("~")
            if len(parts) > 37:
                res["tencent_name"] = parts[1].strip()
                try:
                    res["turnover_wan"] = float(parts[37] or 0.0)
                except ValueError:
                    res["turnover_wan"] = 0.0

        dr = s.get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": f"{full},day,2024-01-01,2026-12-31,640,hfq"},
            timeout=timeout,
        ).json()
        d_data = dr.get("data", {}).get(full, {})
        d_bars = d_data.get("hfqday") or d_data.get("day") or []
        res["d_bars"] = len(d_bars)

        wr = s.get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": f"{full},week,2020-01-01,2026-12-31,640,hfq"},
            timeout=timeout,
        ).json()
        w_data = wr.get("data", {}).get(full, {})
        w_bars = w_data.get("hfqweek") or w_data.get("week") or []
        res["w_bars"] = len(w_bars)

        hr = s.get(
            "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
            params={"param": f"{full},m60,,320"},
            timeout=timeout,
        ).json()
        h_data = hr.get("data", {}).get(full, {})
        h_bars = h_data.get("m60") or []
        res["h_bars"] = len(h_bars)

        res["ok"] = bool(res["tencent_name"] and res["d_bars"] > 0 and res["h_bars"] > 0)
    except Exception as exc:  # pragma: no cover - network diagnostic
        res["error"] = str(exc)
    return res


def verify_universe(etfs: list[dict[str, str]], max_workers: int = 8) -> list[dict[str, Any]]:
    """Verify all ETFs concurrently against Tencent Finance."""
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(_check_single_etf, e): e for e in etfs}
        for fut in as_completed(futs):
            results.append(fut.result())
    order = {e["symbol"]: idx for idx, e in enumerate(etfs)}
    results.sort(key=lambda r: order.get(r["symbol"], 9999))
    return results


def validate_universe_counts(etfs: list[dict[str, str]]) -> dict[str, int]:
    """Validate exact counts: no duplicates, category breakdown."""
    symbols = [e["symbol"] for e in etfs]
    if len(symbols) != len(set(symbols)):
        dups = [s for s in symbols if symbols.count(s) > 1]
        raise ValueError(f"Duplicate symbols found: {sorted(set(dups))}")
    counts: dict[str, int] = {}
    for e in etfs:
        cat = e["category"]
        counts[cat] = counts.get(cat, 0) + 1
    return counts


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Discover, index-dedupe, cluster, and verify 120-ETF universe")
    parser.add_argument("--select", action="store_true", help="Run full-market discovery + hierarchical clustering and save config/etf_universe.json")
    parser.add_argument("--verify", action="store_true", help="Verify all ETFs in config/etf_universe.json via Tencent Finance")
    args = parser.parse_args()

    if args.select:
        report = select_uncorrelated_universe()
        out = save_universe(report["selected"])
        removed = cleanup_unused_cache(report["selected"])
        print(
            f"Saved {len(report['selected'])} ETFs to {out} "
            f"(discovered={report['discovered_count']}, live_passed={report['live_passed_count']}, "
            f"unique_indices={report['candidate_count']}, active={report['active_count']}, cov_shape={report['cov_shape']})"
        )
        print(f"Before (all active): {report['before_stats']}")
        print(f"After  (120 picked): {report['after_stats']}")
        print(f"Category breakdown: {report['category_counts']}")
        print(f"Cleaned unused cache files: {removed}")
        print("Top 15 selected by live turnover:")
        for idx, item in enumerate(report["selected_with_turnover"][:15], 1):
            print(
                f"  {idx:2d}. {item['symbol']} {item['name']} "
                f"[{item['category']}/{item['sub_category']}] "
                f"turnover={item['turnover_wan']:.0f}万"
            )
        print("Niche/Classic check:")
        for kw in ("588170", "豆粕", "能源化工", "有色", "德国", "法国", "沙特", "东南亚", "稀土", "畜牧", "旅游", "影视", "工程机械", "黄金股", "卫星", "工业母机", "通用航空"):
            hits = [f"{it['symbol']} {it['name']}" for it in report["selected_with_turnover"] if kw in it["symbol"] or kw in it["name"]]
            if hits:
                print(f"  [{kw}]: {hits}")

    if args.verify:
        target = load_universe()
        res = verify_universe(target)
        bad = [r for r in res if not r["ok"]]
        low_h = [r for r in res if r["ok"] and r["h_bars"] < 250]
        print(f"Verified: {len(res) - len(bad)}/{len(res)} OK, failed={len(bad)}, h_bars<250={len(low_h)}")
        for r in bad:
            print("  FAIL:", r)
        for r in low_h:
            print("  LOW_H:", r)
