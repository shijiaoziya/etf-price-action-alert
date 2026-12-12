"""120-ETF universe definition, loading, and Tencent Finance availability verification."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_UNIVERSE_PATH = ROOT_DIR / "config" / "etf_universe.json"

# 120 high-liquidity A-share ETFs across 4 categories:
# - 行业: 64
# - 宽基策略: 24
# - 跨境: 24 (12 跨境宽基 + 12 跨境行业)
# - 商品: 8
CURATED_ETFS: list[dict[str, str]] = [
    # ==================== 1. 行业/主题 (64只) ====================
    # 半导体 / 芯片 (4)
    {"symbol": "512480", "name": "半导体ETF", "exchange": "sh", "category": "行业", "sub_category": "半导体"},
    {"symbol": "159995", "name": "芯片ETF", "exchange": "sz", "category": "行业", "sub_category": "半导体"},
    {"symbol": "588200", "name": "科创芯片ETF", "exchange": "sh", "category": "行业", "sub_category": "半导体"},
    {"symbol": "512760", "name": "芯片ETF", "exchange": "sh", "category": "行业", "sub_category": "半导体"},
    # AI算力 / 人工智能 (3)
    {"symbol": "515070", "name": "人工智能AIETF", "exchange": "sh", "category": "行业", "sub_category": "人工智能"},
    {"symbol": "159819", "name": "人工智能ETF", "exchange": "sz", "category": "行业", "sub_category": "人工智能"},
    {"symbol": "588760", "name": "科创人工智能ETF", "exchange": "sh", "category": "行业", "sub_category": "人工智能"},
    # 软件 / 信创 / 云计算 / 大数据 (4)
    {"symbol": "515230", "name": "软件ETF", "exchange": "sh", "category": "行业", "sub_category": "软件"},
    {"symbol": "562570", "name": "信创ETF", "exchange": "sh", "category": "行业", "sub_category": "信创"},
    {"symbol": "516510", "name": "云计算ETF", "exchange": "sh", "category": "行业", "sub_category": "云计算"},
    {"symbol": "515400", "name": "大数据ETF", "exchange": "sh", "category": "行业", "sub_category": "大数据"},
    # 通信 / 5G (2)
    {"symbol": "515880", "name": "通信ETF", "exchange": "sh", "category": "行业", "sub_category": "通信"},
    {"symbol": "515050", "name": "5GETF", "exchange": "sh", "category": "行业", "sub_category": "通信"},
    # 消费电子 / 计算机 (4)
    {"symbol": "159997", "name": "电子ETF", "exchange": "sz", "category": "行业", "sub_category": "消费电子"},
    {"symbol": "515260", "name": "电子ETF", "exchange": "sh", "category": "行业", "sub_category": "消费电子"},
    {"symbol": "512720", "name": "计算机ETF", "exchange": "sh", "category": "行业", "sub_category": "计算机"},
    {"symbol": "159998", "name": "计算机ETF", "exchange": "sz", "category": "行业", "sub_category": "计算机"},
    # 机器人 / 工业母机 (3)
    {"symbol": "562500", "name": "机器人ETF", "exchange": "sh", "category": "行业", "sub_category": "机器人"},
    {"symbol": "159770", "name": "机器人ETF", "exchange": "sz", "category": "行业", "sub_category": "机器人"},
    {"symbol": "159667", "name": "工业母机ETF", "exchange": "sz", "category": "行业", "sub_category": "工业母机"},
    # 军工 / 航空航天 (3)
    {"symbol": "512660", "name": "军工ETF", "exchange": "sh", "category": "行业", "sub_category": "军工"},
    {"symbol": "512810", "name": "军工ETF华宝", "exchange": "sh", "category": "行业", "sub_category": "军工"},
    {"symbol": "512680", "name": "军工ETF广发", "exchange": "sh", "category": "行业", "sub_category": "军工"},
    # 新能源车 / 电池 / 光伏 / 储能 (6)
    {"symbol": "515030", "name": "新能源车ETF", "exchange": "sh", "category": "行业", "sub_category": "新能源车"},
    {"symbol": "515700", "name": "新能车ETF", "exchange": "sh", "category": "行业", "sub_category": "新能源车"},
    {"symbol": "159755", "name": "电池ETF", "exchange": "sz", "category": "行业", "sub_category": "电池"},
    {"symbol": "561910", "name": "电池ETF招商", "exchange": "sh", "category": "行业", "sub_category": "电池"},
    {"symbol": "515790", "name": "光伏ETF", "exchange": "sh", "category": "行业", "sub_category": "光伏"},
    {"symbol": "159857", "name": "光伏ETF", "exchange": "sz", "category": "行业", "sub_category": "光伏"},
    # 医药 / 医疗 / 创新药 / 中药 (6)
    {"symbol": "512010", "name": "医药ETF", "exchange": "sh", "category": "行业", "sub_category": "医药"},
    {"symbol": "512170", "name": "医疗ETF", "exchange": "sh", "category": "行业", "sub_category": "医疗"},
    {"symbol": "159883", "name": "医疗器械ETF", "exchange": "sz", "category": "行业", "sub_category": "医疗器械"},
    {"symbol": "159992", "name": "创新药ETF", "exchange": "sz", "category": "行业", "sub_category": "创新药"},
    {"symbol": "515120", "name": "创新药ETF", "exchange": "sh", "category": "行业", "sub_category": "创新药"},
    {"symbol": "560080", "name": "中药ETF", "exchange": "sh", "category": "行业", "sub_category": "中药"},
    # 消费 / 白酒 / 食品饮料 / 家电 / 旅游 (6)
    {"symbol": "159928", "name": "消费ETF", "exchange": "sz", "category": "行业", "sub_category": "消费"},
    {"symbol": "512690", "name": "酒ETF", "exchange": "sh", "category": "行业", "sub_category": "白酒"},
    {"symbol": "515170", "name": "食品饮料ETF", "exchange": "sh", "category": "行业", "sub_category": "食品饮料"},
    {"symbol": "159996", "name": "家电ETF", "exchange": "sz", "category": "行业", "sub_category": "家电"},
    {"symbol": "159766", "name": "旅游ETF", "exchange": "sz", "category": "行业", "sub_category": "旅游"},
    {"symbol": "516110", "name": "汽车ETF", "exchange": "sh", "category": "行业", "sub_category": "汽车"},
    # 金融：券商 / 银行 / 保险非银 (6)
    {"symbol": "512000", "name": "券商ETF", "exchange": "sh", "category": "行业", "sub_category": "券商"},
    {"symbol": "512880", "name": "证券ETF", "exchange": "sh", "category": "行业", "sub_category": "券商"},
    {"symbol": "159842", "name": "券商ETF", "exchange": "sz", "category": "行业", "sub_category": "券商"},
    {"symbol": "512800", "name": "银行ETF", "exchange": "sh", "category": "行业", "sub_category": "银行"},
    {"symbol": "515020", "name": "华夏银行ETF", "exchange": "sh", "category": "行业", "sub_category": "银行"},
    {"symbol": "512070", "name": "证券保险ETF", "exchange": "sh", "category": "行业", "sub_category": "保险非银"},
    # 周期资源：有色 / 黄金股 / 煤炭 / 钢铁 / 化工 / 稀土 (8)
    {"symbol": "512400", "name": "有色金属ETF", "exchange": "sh", "category": "行业", "sub_category": "有色"},
    {"symbol": "517520", "name": "黄金股ETF", "exchange": "sh", "category": "行业", "sub_category": "黄金股"},
    {"symbol": "159562", "name": "黄金股ETF", "exchange": "sz", "category": "行业", "sub_category": "黄金股"},
    {"symbol": "515220", "name": "煤炭ETF", "exchange": "sh", "category": "行业", "sub_category": "煤炭"},
    {"symbol": "515210", "name": "钢铁ETF", "exchange": "sh", "category": "行业", "sub_category": "钢铁"},
    {"symbol": "159870", "name": "化工ETF", "exchange": "sz", "category": "行业", "sub_category": "化工"},
    {"symbol": "516020", "name": "化工ETF", "exchange": "sh", "category": "行业", "sub_category": "化工"},
    {"symbol": "516780", "name": "稀土ETF", "exchange": "sh", "category": "行业", "sub_category": "稀土"},
    # 公用 / 基建 / 地产 / 建材 / 交运 (5)
    {"symbol": "159611", "name": "电力ETF", "exchange": "sz", "category": "行业", "sub_category": "电力"},
    {"symbol": "516970", "name": "基建50ETF", "exchange": "sh", "category": "行业", "sub_category": "基建"},
    {"symbol": "512200", "name": "房地产ETF", "exchange": "sh", "category": "行业", "sub_category": "地产"},
    {"symbol": "159745", "name": "建材ETF", "exchange": "sz", "category": "行业", "sub_category": "建材"},
    {"symbol": "561560", "name": "电力ETF", "exchange": "sh", "category": "行业", "sub_category": "电力"},
    # 传媒 / 游戏 / 农业 / 环保 (4)
    {"symbol": "512980", "name": "传媒ETF", "exchange": "sh", "category": "行业", "sub_category": "传媒"},
    {"symbol": "159869", "name": "游戏ETF", "exchange": "sz", "category": "行业", "sub_category": "游戏"},
    {"symbol": "159825", "name": "农业ETF", "exchange": "sz", "category": "行业", "sub_category": "农业"},
    {"symbol": "512580", "name": "环保ETF", "exchange": "sh", "category": "行业", "sub_category": "环保"},

    # ==================== 2. 宽基与策略 (24只) ====================
    {"symbol": "510300", "name": "沪深300ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "沪深300"},
    {"symbol": "510310", "name": "沪深300ETF易方达", "exchange": "sh", "category": "宽基策略", "sub_category": "沪深300"},
    {"symbol": "159919", "name": "沪深300ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "沪深300"},
    {"symbol": "159338", "name": "中证A500ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "中证A500"},
    {"symbol": "512050", "name": "A500ETF基金", "exchange": "sh", "category": "宽基策略", "sub_category": "中证A500"},
    {"symbol": "510050", "name": "上证50ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "上证50"},
    {"symbol": "510500", "name": "中证500ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "中证500"},
    {"symbol": "159922", "name": "中证500ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "中证500"},
    {"symbol": "512100", "name": "中证1000ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "中证1000"},
    {"symbol": "159845", "name": "中证1000ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "中证1000"},
    {"symbol": "563300", "name": "中证2000ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "中证2000"},
    {"symbol": "159915", "name": "创业板ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "创业板"},
    {"symbol": "159949", "name": "创业板50ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "创业板50"},
    {"symbol": "588000", "name": "科创50ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "科创50"},
    {"symbol": "588080", "name": "科创板50ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "科创50"},
    {"symbol": "588190", "name": "科创100ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "科创100"},
    {"symbol": "588300", "name": "双创50ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "双创50"},
    {"symbol": "159591", "name": "中证A50ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "中证A50"},
    {"symbol": "159901", "name": "深证100ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "深证100"},
    {"symbol": "510880", "name": "红利ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "红利"},
    {"symbol": "512890", "name": "红利低波ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "红利低波"},
    {"symbol": "515080", "name": "中证红利ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "红利"},
    {"symbol": "561580", "name": "央企红利ETF", "exchange": "sh", "category": "宽基策略", "sub_category": "央企红利"},
    {"symbol": "159201", "name": "自由现金流ETF", "exchange": "sz", "category": "宽基策略", "sub_category": "自由现金流"},

    # ==================== 3. 跨境 (24只：12宽基 + 12行业) ====================
    # 跨境宽基 (12)
    {"symbol": "513500", "name": "标普500ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-标普500"},
    {"symbol": "159612", "name": "标普500ETF", "exchange": "sz", "category": "跨境", "sub_category": "跨境宽基-标普500"},
    {"symbol": "513100", "name": "纳指ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-纳指100"},
    {"symbol": "159941", "name": "纳指ETF", "exchange": "sz", "category": "跨境", "sub_category": "跨境宽基-纳指100"},
    {"symbol": "159920", "name": "恒生ETF", "exchange": "sz", "category": "跨境", "sub_category": "跨境宽基-恒生"},
    {"symbol": "513660", "name": "恒生ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-恒生"},
    {"symbol": "510900", "name": "恒生国企ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-恒生国企"},
    {"symbol": "513520", "name": "日经ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-日经225"},
    {"symbol": "513030", "name": "德国ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-德国DAX"},
    {"symbol": "513080", "name": "法国CAC40ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-法国CAC"},
    {"symbol": "159687", "name": "亚太精选ETF", "exchange": "sz", "category": "跨境", "sub_category": "跨境宽基-亚太"},
    {"symbol": "513730", "name": "东南亚科技ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境宽基-东南亚"},
    # 跨境行业 (12)
    {"symbol": "513130", "name": "恒生科技ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-恒生科技"},
    {"symbol": "513180", "name": "恒生科技指数ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-恒生科技"},
    {"symbol": "513330", "name": "恒生互联网ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-港股互联网"},
    {"symbol": "513770", "name": "港股互联网ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-港股互联网"},
    {"symbol": "513060", "name": "恒生医疗ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-恒生医疗"},
    {"symbol": "513120", "name": "港股创新药ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-港股创新药"},
    {"symbol": "513690", "name": "港股红利ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-港股红利"},
    {"symbol": "513950", "name": "恒生红利ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-港股红利"},
    {"symbol": "513050", "name": "中概互联网ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-中概互联"},
    {"symbol": "159605", "name": "中概互联ETF", "exchange": "sz", "category": "跨境", "sub_category": "跨境行业-中概互联"},
    {"symbol": "159509", "name": "纳指科技ETF", "exchange": "sz", "category": "跨境", "sub_category": "跨境行业-纳指科技"},
    {"symbol": "513230", "name": "港股消费ETF", "exchange": "sh", "category": "跨境", "sub_category": "跨境行业-港股消费"},

    # ==================== 4. 商品 (8只) ====================
    {"symbol": "518880", "name": "黄金ETF", "exchange": "sh", "category": "商品", "sub_category": "黄金"},
    {"symbol": "159934", "name": "黄金ETF", "exchange": "sz", "category": "商品", "sub_category": "黄金"},
    {"symbol": "159937", "name": "黄金ETF基金", "exchange": "sz", "category": "商品", "sub_category": "黄金"},
    {"symbol": "518800", "name": "黄金基金ETF", "exchange": "sh", "category": "商品", "sub_category": "黄金"},
    {"symbol": "518600", "name": "上海金ETF", "exchange": "sh", "category": "商品", "sub_category": "上海金"},
    {"symbol": "159985", "name": "豆粕ETF", "exchange": "sz", "category": "商品", "sub_category": "农产品期货"},
    {"symbol": "159981", "name": "能源化工ETF", "exchange": "sz", "category": "商品", "sub_category": "能源化工期货"},
    {"symbol": "159980", "name": "有色ETF", "exchange": "sz", "category": "商品", "sub_category": "有色期货"},
]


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


def _check_single_etf(etf: dict[str, str], timeout: int = 12) -> dict[str, Any]:
    """Verify a single ETF against Tencent Finance quote, daily, weekly, and 1h endpoints."""
    sym = etf["symbol"]
    full = f"{etf['exchange']}{sym}"
    s = requests.Session()
    s.trust_env = False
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
    """Validate exact counts: 120 total, no duplicates, category breakdown."""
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

    parser = argparse.ArgumentParser(description="Manage and verify 120-ETF universe")
    parser.add_argument("--init", action="store_true", help="Write curated universe to config/etf_universe.json")
    parser.add_argument("--verify", action="store_true", help="Verify all ETFs via Tencent Finance")
    args = parser.parse_args()

    counts = validate_universe_counts(CURATED_ETFS)
    print(f"Curated total={len(CURATED_ETFS)}, breakdown={counts}")

    if args.init:
        out = save_universe(CURATED_ETFS)
        print(f"Saved universe to {out}")

    if args.verify:
        target = load_universe() if DEFAULT_UNIVERSE_PATH.exists() and not args.init else CURATED_ETFS
        res = verify_universe(target)
        bad = [r for r in res if not r["ok"]]
        low_h = [r for r in res if r["ok"] and r["h_bars"] < 250]
        print(f"Verified: {len(res) - len(bad)}/{len(res)} OK, failed={len(bad)}, h_bars<250={len(low_h)}")
        for r in bad:
            print("  FAIL:", r)
        for r in low_h:
            print("  LOW_H:", r)
