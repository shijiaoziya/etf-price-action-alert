"""Agent data layer exporter: lossless 3-layer spatial & factor outputs for AI Agents."""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[2]

NON_LEVEL_TYPES = {"climax_day", "candle_pattern"}
PRIMARY_LEVEL_TYPES = {
    "pattern_neckline",
    "pattern_top_bottom",
    "pattern_upper",
    "pattern_lower",
    "consolidation_zone",
    "trendline",
    "gap",
    "vp_poc",
    "leg_vp_poc",
}


def _is_primary_level(lv: dict[str, Any]) -> bool:
    """Return True if a key level is a primary PA structure (vs. minor MA/Fib)."""
    lv_type = str(lv.get("type") or "")
    if lv_type in PRIMARY_LEVEL_TYPES:
        return True
    if lv_type == "horizontal_sr":
        label = str(lv.get("label") or "")
        if float(lv.get("score") or 0.0) >= 2.0 or "趋势" in label or "触" in label:
            return True
    return False


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically (UTF-8, compact)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_path, path)


def _atomic_write_text(path: Path, content: str) -> None:
    """Write UTF-8 text file atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(tmp_path, path)


def _extract_1d_log_returns(sym_payload: dict[str, Any], max_days: int = 250) -> dict[str, float]:
    """Extract recent daily log returns {YYYY-MM-DD: ln(c_t / c_{t-1})}."""
    bars = ((sym_payload.get("timeframes") or {}).get("1d") or {}).get("bars") or []
    if len(bars) < 2:
        return {}
    tail = bars[-(max_days + 1):]
    rets: dict[str, float] = {}
    prev_c: float | None = None
    for b in tail:
        if isinstance(b, (list, tuple)):
            t_str, c_val = str(b[0]), float(b[4])
        else:
            t_str, c_val = str(b["time"]), float(b["close"])
        if prev_c is not None and prev_c > 0 and c_val > 0:
            rets[t_str] = math.log(c_val / prev_c)
        prev_c = c_val
    return rets


def _compute_etf_corr_clusters(
    etf_entries: list[dict[str, Any]],
    symbol_payloads: dict[str, dict[str, Any]],
    threshold: float = 0.90,
    max_days: int = 250,
    min_overlap: int = 60,
) -> tuple[dict[str, str | None], dict[str, list[dict[str, Any]]]]:
    """Cluster core ETFs with >=0.90 250d log-return Pearson correlation and record top-3 similar ETFs."""
    ids: list[str] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    rets_list: list[dict[str, float]] = []

    for entry in etf_entries:
        eid = str(entry.get("id") or entry.get("symbol"))
        payload = symbol_payloads.get(eid)
        if not payload:
            continue
        rets = _extract_1d_log_returns(payload, max_days=max_days)
        if len(rets) < min_overlap:
            continue
        ids.append(eid)
        meta_by_id[eid] = entry
        rets_list.append(rets)

    cluster_by_id: dict[str, str | None] = {str(e.get("id")): None for e in etf_entries}
    similar_by_id: dict[str, list[dict[str, Any]]] = {str(e.get("id")): [] for e in etf_entries}

    n = len(ids)
    if n < 2:
        return cluster_by_id, similar_by_id

    all_dates = sorted({d for r in rets_list for d in r.keys()})
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    mat = np.full((n, len(all_dates)), np.nan, dtype=np.float64)
    for row_i, rets in enumerate(rets_list):
        for d_str, val in rets.items():
            mat[row_i, date_to_idx[d_str]] = val

    mask = ~np.isnan(mat)
    corr_mat = np.full((n, n), -2.0, dtype=np.float64)

    for i in range(n):
        valid = mask & mask[i]
        cnt = valid.sum(axis=1)
        x = np.where(valid, mat, 0.0)
        y = np.where(valid, mat[i], 0.0)
        nf = cnt.astype(np.float64)
        sx = x.sum(axis=1)
        sy = y.sum(axis=1)
        sxx = (x * x).sum(axis=1)
        syy = (y * y).sum(axis=1)
        sxy = (x * y).sum(axis=1)
        num = nf * sxy - sx * sy
        den = np.sqrt(np.maximum(0.0, nf * sxx - sx * sx) * np.maximum(0.0, nf * syy - sy * sy))
        corr_row = np.where((cnt >= min_overlap) & (den > 1e-12), num / den, -2.0)
        corr_mat[i] = corr_row

    # Symmetrize and build adjacency for connected components
    adj: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        sims: list[tuple[float, int]] = []
        for j in range(n):
            if i == j:
                continue
            c_val = float(corr_mat[i, j])
            if c_val > -1.5:
                sims.append((c_val, j))
            if j > i and c_val >= threshold:
                adj[i].append(j)
                adj[j].append(i)
        sims.sort(key=lambda t: -t[0])
        eid = ids[i]
        similar_by_id[eid] = [
            {
                "id": ids[j],
                "code": str(meta_by_id[ids[j]].get("code") or ids[j]),
                "name": str(meta_by_id[ids[j]].get("name") or ""),
                "corr": round(c_val, 4),
            }
            for c_val, j in sims[:3]
        ]

    visited = [False] * n
    components: list[list[int]] = []
    for i in range(n):
        if visited[i] or not adj[i]:
            continue
        comp: list[int] = []
        q: deque[int] = deque([i])
        visited[i] = True
        while q:
            u = q.popleft()
            comp.append(u)
            for v in adj[u]:
                if not visited[v]:
                    visited[v] = True
                    q.append(v)
        if len(comp) >= 2:
            components.append(comp)

    # Sort components deterministically by highest total_score member
    components.sort(
        key=lambda comp: (
            -max(float(meta_by_id[ids[idx]].get("total_score") or 0.0) for idx in comp),
            ids[comp[0]],
        )
    )
    for c_idx, comp in enumerate(components, start=1):
        rep_idx = max(comp, key=lambda idx: float(meta_by_id[ids[idx]].get("total_score") or 0.0))
        rep_name = str(meta_by_id[ids[rep_idx]].get("name") or ids[rep_idx])[:8]
        cluster_label = f"C{c_idx:02d}_{rep_name}"
        for idx in comp:
            cluster_by_id[ids[idx]] = cluster_label

    return cluster_by_id, similar_by_id


_BJ_TZ = timezone(timedelta(hours=8))


def _format_display_time(raw_time: Any, tf_key: str) -> str:
    """Format bar/pivot timestamp into readable Beijing time (YYYY-MM-DD HH:MM for 1h)."""
    if raw_time is None:
        return "-"
    if isinstance(raw_time, (int, float)) and not isinstance(raw_time, bool):
        dt = datetime.fromtimestamp(float(raw_time), tz=_BJ_TZ)
        return dt.strftime("%Y-%m-%d %H:%M") if tf_key == "1h" else dt.strftime("%Y-%m-%d")
    s = str(raw_time).strip()
    if s.isdigit() and len(s) >= 9:
        dt = datetime.fromtimestamp(float(s), tz=_BJ_TZ)
        return dt.strftime("%Y-%m-%d %H:%M") if tf_key == "1h" else dt.strftime("%Y-%m-%d")
    return s


def _infer_zigzag_trend(zigzag: list[dict[str, Any]], tf_key: str = "1d") -> dict[str, Any]:
    """Infer trend direction and HH/HL/LH/LL sequence from zigzag pivots."""
    if not zigzag or len(zigzag) < 4:
        return {"trend": "unknown", "sequence": [], "label": "数据不足"}
    highs = [p for p in zigzag if p.get("type") == "high"]
    lows = [p for p in zigzag if p.get("type") == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return {"trend": "unknown", "sequence": [], "label": "摆动不足"}

    recent = zigzag[-6:]
    seq_tags: list[str] = []
    last_h: float | None = None
    last_l: float | None = None
    for p in zigzag[-8:]:
        pr = float(p["price"])
        if p.get("type") == "high":
            if last_h is not None:
                seq_tags.append("HH" if pr > last_h else "LH")
            else:
                seq_tags.append("H")
            last_h = pr
        else:
            if last_l is not None:
                seq_tags.append("HL" if pr > last_l else "LL")
            else:
                seq_tags.append("L")
            last_l = pr

    h1, h2 = float(highs[-2]["price"]), float(highs[-1]["price"])
    l1, l2 = float(lows[-2]["price"]), float(lows[-1]["price"])
    if h2 > h1 and l2 > l1:
        trend, label = "uptrend", "上升趋势(HH+HL)"
    elif h2 < h1 and l2 < l1:
        trend, label = "downtrend", "下降趋势(LH+LL)"
    else:
        trend, label = "range", "震荡区间"

    return {
        "trend": trend,
        "label": label,
        "sequence": seq_tags[-6:],
        "recent_pivots": [
            {
                "time": _format_display_time(p.get("exact_1d_time") or p.get("time"), tf_key),
                "type": p.get("type"),
                "price": round(float(p["price"]), 4),
            }
            for p in recent
        ],
    }


def _collect_all_levels(payload: dict[str, Any], latest_close: float, atr_1d: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect deduplicated nearest supports and resistances across timeframes."""
    near_by_id: dict[str, dict[str, Any]] = {
        str(nl.get("id")): nl for nl in (payload.get("near_levels") or []) if nl.get("id")
    }
    supports: list[dict[str, Any]] = []
    resistances: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, float]] = set()

    tfs = payload.get("timeframes") or {}
    for tf_key in ("1M", "1w", "1d", "1h"):
        tf_obj = tfs.get(tf_key)
        if not isinstance(tf_obj, dict):
            continue
        for lv in tf_obj.get("key_levels") or []:
            lv_type = str(lv.get("type") or "")
            if lv_type in NON_LEVEL_TYPES:
                continue
            price_ref = lv.get("price_ref")
            if price_ref is None:
                continue
            pr = float(price_ref)
            if pr <= 0:
                continue
            dedup_key = (tf_key, lv_type, round(pr, 4))
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            lv_id = str(lv.get("id") or "")
            nl_info = near_by_id.get(lv_id) or {}
            dist_pct = round(abs(pr - latest_close) / latest_close, 6) if latest_close > 0 else 0.0
            dist_atr = round(abs(pr - latest_close) / atr_1d, 3) if atr_1d > 0 else 0.0

            rec = {
                "id": lv_id,
                "timeframe": tf_key,
                "type": lv_type,
                "label": str(lv.get("label") or lv_type),
                "price_ref": round(pr, 4),
                "price_low": round(float(lv.get("price_low") or pr), 4),
                "price_high": round(float(lv.get("price_high") or pr), 4),
                "distance_pct": dist_pct,
                "distance_atr": dist_atr,
                "interaction": nl_info.get("interaction") or lv.get("interaction") or "none",
                "score": round(float(nl_info.get("score") or lv.get("score") or 0.0), 2),
            }
            if pr <= latest_close:
                supports.append(rec)
            else:
                resistances.append(rec)

    supports.sort(key=lambda x: (x["distance_atr"], -x["score"]))
    resistances.sort(key=lambda x: (x["distance_atr"], -x["score"]))
    return supports, resistances


def _extract_active_patterns(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ongoing or recently triggered chart patterns across timeframes."""
    out: list[dict[str, Any]] = []
    tfs = payload.get("timeframes") or {}
    for tf_key in ("1M", "1w", "1d", "1h"):
        tf_obj = tfs.get(tf_key)
        if not isinstance(tf_obj, dict):
            continue
        for p in tf_obj.get("patterns") or []:
            status = str(p.get("status") or "ongoing")
            if status not in ("ongoing", "triggered", "completed"):
                continue
            out.append(
                {
                    "timeframe": tf_key,
                    "pattern_type": p.get("pattern_type"),
                    "label": p.get("label"),
                    "bias": p.get("bias"),
                    "status": status,
                    "neckline_price": p.get("neckline_price"),
                    "target_price": p.get("target_price"),
                }
            )
    return out


def _compute_position_state(
    supports: list[dict[str, Any]],
    resistances: list[dict[str, Any]],
    near_levels: list[dict[str, Any]],
) -> str:
    """Classify current price spatial state: at_support | near_support | near_resistance | mid_air."""
    sup1_atr = supports[0]["distance_atr"] if supports else 999.0
    res1_atr = resistances[0]["distance_atr"] if resistances else 999.0
    has_near_bull = any(
        nl.get("interaction") in ("breakout_retest", "fakeout", "breakout", "approaching")
        and float(nl.get("distance_atr") or 99.0) <= 0.6
        for nl in near_levels
    )
    if sup1_atr <= 0.5 and (has_near_bull or sup1_atr <= res1_atr):
        return "at_support"
    if sup1_atr <= 1.2 and sup1_atr <= res1_atr:
        return "near_support"
    if res1_atr <= 1.0:
        return "near_resistance"
    return "mid_air"


def _compute_board_ranks(entries: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Compute intra-board 1-based ranks for momentum_score, reversal_score, change_pct."""
    ranks: dict[str, dict[str, int]] = {str(e["id"]): {} for e in entries}
    for field, rank_key in (
        ("momentum_score", "momentum_rank"),
        ("reversal_score", "reversal_rank"),
        ("change_pct", "change_pct_rank"),
    ):
        sorted_items = sorted(
            entries,
            key=lambda x: (-float(x.get(field) if x.get(field) is not None else -1e9), str(x["id"])),
        )
        for idx, item in enumerate(sorted_items, start=1):
            ranks[str(item["id"])][rank_key] = idx
    return ranks


def _compute_recent_bars_table(bars: list[Any], limit: int, tf_key: str = "1d") -> list[dict[str, Any]]:
    """Build compact OHLCV + volume ratio + shadow ratio rows for the last N bars."""
    if not bars:
        return []
    parsed: list[tuple[str, float, float, float, float, float]] = []
    for b in bars:
        if isinstance(b, (list, tuple)):
            parsed.append((str(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])))
        else:
            parsed.append((str(b["time"]), float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b.get("volume", 0))))

    vols = [p[5] for p in parsed]
    rows: list[dict[str, Any]] = []
    start_idx = max(0, len(parsed) - limit)
    for i in range(start_idx, len(parsed)):
        t_str, o, h, l, c, v = parsed[i]
        ma_slice = vols[max(0, i - 19): i + 1]
        v_ma = sum(ma_slice) / len(ma_slice) if ma_slice else 0.0
        vol_ratio = round(v / v_ma, 2) if v_ma > 0 else 0.0
        rng = h - l
        up_wick = round((h - max(o, c)) / rng * 100.0, 1) if rng > 1e-9 else 0.0
        lo_wick = round((min(o, c) - l) / rng * 100.0, 1) if rng > 1e-9 else 0.0
        chg = round((c - parsed[i - 1][4]) / parsed[i - 1][4] * 100.0, 2) if i > 0 and parsed[i - 1][4] > 0 else 0.0
        rows.append(
            {
                "time": _format_display_time(t_str, tf_key),
                "open": round(o, 4),
                "high": round(h, 4),
                "low": round(l, 4),
                "close": round(c, 4),
                "chg_pct": chg,
                "vol_ratio": vol_ratio,
                "up_wick_pct": up_wick,
                "lo_wick_pct": lo_wick,
            }
        )
    return rows


def _render_chart_markdown(
    entry: dict[str, Any],
    payload: dict[str, Any],
    supports: list[dict[str, Any]],
    resistances: list[dict[str, Any]],
    tf_trends: dict[str, dict[str, Any]],
    active_patterns: list[dict[str, Any]],
) -> str:
    """Render compact, lossless single-symbol spatial Markdown view for AI Agents."""
    item_id = entry["id"]
    lines: list[str] = []
    lines.append(f"# {item_id} · {entry['name']} ({entry['code']})")
    lines.append("")
    lines.append(
        f"- **板块**: `{entry['board']}` | **分类**: {entry.get('category', '-')}/{entry.get('sub_category', '-')}"
    )
    if entry.get("board") == "index":
        lines.append("- **数据说明**: 指数仅作原始行情与客观结构数据展示，不作主观大盘环境研判。")
    lines.append(
        f"- **最新价**: `{entry['latest_close']}` ({entry['change_pct']:+.2f}%) | **日期**: `{entry['latest_date']}` | **ATR(1d)**: `{entry['atr_1d']}`"
    )
    sc = entry.get("scores") or {}
    lines.append(
        f"- **PA总分**: `{entry['total_score']}` (1M={sc.get('1M', 0)}, 1w={sc.get('1w', 0)}, 1d={sc.get('1d', 0)}, 1h={sc.get('1h', 0)}) | **主交互**: `{entry['primary_interaction_label']}`"
    )
    lines.append(
        f"- **动量/反转**: 动量 `{entry['momentum_score']}` (#{entry['momentum_rank']}) | 反转 `{entry['reversal_score']}` (#{entry['reversal_rank']}) | 涨幅排名 `#{entry['change_pct_rank']}`"
    )
    if entry.get("est_rr_to_res1") is not None:
        lines.append(
            f"- **空间位置**: `{entry['position_state']}` | **R1盈亏比估算**: `{entry['est_rr_to_res1']}` | **蓄势突破临界**: `{entry.get('is_squeeze_breakout_watch', False)}` | **无效/周期冲突**: `{entry.get('has_noisy_or_tf_conflict', False)}`"
        )

    if entry.get("skip_candle_patterns") or entry.get("underlying_benchmark"):
        bm = entry.get("underlying_benchmark") or {}
        bm_str = f"{bm.get('id', '')} {bm.get('name', '')} ({bm.get('symbol', '')})".strip()
        lines.append(
            f"- **跨境/商品提醒**: `skip_candle_patterns={entry.get('skip_candle_patterns')}`，受汇率/溢价率/时段错位影响，K线形态与缺口应转看原生基准 `{bm_str}`。"
        )

    if entry.get("best_etf"):
        be = entry["best_etf"]
        lines.append(
            f"- **最佳跟踪ETF**: `{be.get('id')}` {be.get('name')} (corr={be.get('corr')}, in_pool={be.get('in_pool')})"
        )

    if entry.get("fund_flow") or entry.get("flow_signal"):
        ff = entry.get("fund_flow") or {}
        lines.append(
            f"- **资金流信号**: `{entry.get('flow_signal')}` ({entry.get('flow_signal_reason') or '-'}) | 1d净额={ff.get('net_1d')}亿, 5d={ff.get('net_5d')}亿, 10d={ff.get('net_10d')}亿"
        )

    if entry.get("corr_cluster") or entry.get("similar_symbols"):
        sim_str = ", ".join(
            f"{s['id']}({s['name']} {s['corr']:.2f})" for s in (entry.get("similar_symbols") or [])
        )
        lines.append(f"- **相似走势聚类**: `{entry.get('corr_cluster') or '独立'}` | Top3: {sim_str or '无'}")

    lines.append("")
    lines.append("## 上下价位阶梯 (阻力 -> 现价 -> 支撑)")
    lines.append("| 方向 | 级别 | 价位 | 区间 | 距现价% | ATR距离 | 关键度 | 交互 | 说明 |")
    lines.append("| --- | --- | ---: | --- | ---: | ---: | ---: | --- | --- |")
    for idx, r in enumerate(reversed(resistances[:3]), start=1):
        tag = f"R{min(3, len(resistances[:3])) - idx + 1}"
        rng_s = f"{r['price_low']}~{r['price_high']}" if r["price_low"] != r["price_high"] else "-"
        lines.append(
            f"| {tag} | {r['timeframe']} | {r['price_ref']} | {rng_s} | +{(r['price_ref']/entry['latest_close']-1)*100 if entry['latest_close'] else 0:.2f}% | {r['distance_atr']:.2f} | {r['score']} | {r['interaction']} | {r['label']} |"
        )
    lines.append(f"| **现价** | **1d** | **{entry['latest_close']}** | - | **0.00%** | **0.00** | - | - | **{entry['latest_date']}** |")
    for idx, s in enumerate(supports[:3], start=1):
        rng_s = f"{s['price_low']}~{s['price_high']}" if s["price_low"] != s["price_high"] else "-"
        lines.append(
            f"| S{idx} | {s['timeframe']} | {s['price_ref']} | {rng_s} | {(s['price_ref']/entry['latest_close']-1)*100 if entry['latest_close'] else 0:.2f}% | {s['distance_atr']:.2f} | {s['score']} | {s['interaction']} | {s['label']} |"
        )

    lines.append("")
    lines.append("## 多周期结构链 (ZigZag / 形态 / VP)")
    for tf_key in ("1M", "1w", "1d", "1h"):
        tr = tf_trends.get(tf_key)
        if not tr:
            continue
        seq = " -> ".join(tr.get("sequence") or []) or "-"
        pivs = ", ".join(f"{p['time']}:{p['type'][0].upper()}@{p['price']}" for p in (tr.get("recent_pivots") or []))
        lines.append(f"- **{tf_key}**: {tr['label']} | 序列 `{seq}` | 近期拐点: {pivs}")

    svp = payload.get("shared_vp")
    if isinstance(svp, dict):
        lines.append(
            f"- **周线趋势VP**: POC=`{svp.get('poc_price')}` | VA=`{svp.get('value_area_low')}~{svp.get('value_area_high')}` | 区间 `{svp.get('leg_start_time')}~{svp.get('leg_end_time')}`"
        )

    if active_patterns:
        lines.append("- **活跃形态**: " + "; ".join(
            f"[{p['timeframe']}]{p['label']}({p['bias']}/{p['status']}, 颈线={p.get('neckline_price')}, 目标={p.get('target_price')})"
            for p in active_patterns[:6]
        ))

    if entry.get("triggered_structures"):
        lines.append("- **已触发结构**: " + ", ".join(str(x) for x in entry["triggered_structures"]))

    tfs_data = payload.get("timeframes") or {}
    bar_limits = (("1d", 20), ("1w", 12), ("1M", 8), ("1h", 16))
    for tf_key, lim in bar_limits:
        tf_obj = tfs_data.get(tf_key)
        bars = (tf_obj or {}).get("bars") or []
        if not bars:
            continue
        rows = _compute_recent_bars_table(bars, lim, tf_key=tf_key)
        lines.append("")
        lines.append(f"## 最近 {len(rows)} 根 {tf_key} K线 (含20期量比与影线%)")
        lines.append("| 时间 | 开 | 高 | 低 | 收 | 涨跌% | 量比 | 上影% | 下影% |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for row in rows:
            lines.append(
                f"| {row['time']} | {row['open']} | {row['high']} | {row['low']} | {row['close']} | "
                f"{row['chg_pct']:+.2f}% | {row['vol_ratio']:.2f} | {row['up_wick_pct']:.1f}% | {row['lo_wick_pct']:.1f}% |"
            )

    lines.append("")
    lines.append("## L3 无损直链")
    lines.append(f"- Detail JSON: `{entry['detail_url']}`")
    if entry.get("history_1d_url"):
        lines.append(f"- Older 1d History: `{entry['history_1d_url']}`")
    lines.append(f"- Web Clean Chart: `{entry['web_clean_url']}`")
    lines.append("")
    return "\n".join(lines)


def _build_schema_dict(total_count: int = 223) -> dict[str, Any]:
    """Return machine-readable schema dictionary for all Agent & Web JSON endpoints."""
    return {
        "schema_version": "1.0",
        "description": "Machine-readable schema for ETF/Sector/Index Price Action Agent Layer",
        "board_roles": {
            "etf": "objective PA analysis target",
            "sector": "objective PA and fund-flow analysis target",
            "index": "raw objective market data only for human traders; AI must NOT analyze broad market/index, assign defensive/neutral/offensive labels, or give position-sizing advice",
        },
        "snapshot_metadata": {
            "cadence": "4 intraday 1h snapshots (10:31/11:31/14:01/15:01 BJT initial trigger + 9 intraday stale self-check slots at 10:31, 10:45, 11:31, 11:45, 14:01, 14:15, 14:30, 15:01, 15:15 BJT via 2-job intraday_1h.yml & scripts/check_intraday_stale.py checking latest_1h_bar_time; synthesizes 1d/1w/1M without touching ths_fund_flow_history.json) + 1 post-close full run (15:30 BJT via daily_1530.yml, verified by scripts/check_postclose_ready.py)",
            "delay_expectation": {
                "intraday": f"3-15 minutes typical (slightly longer during peak queue): GitHub Actions free tier (~1 min data-source bar settle + free Runner cron queue jitter + ~2-3 min compute/Pages deploy for {total_count} symbols), guarded by 9 intraday stale self-check triggers",
                "post_close": "10-15 minutes typical (live around 15:40-15:50 BJT): GitHub Actions free tier full-market compute including 4-shard extra ETFs",
            },
            "locations": ["data/latest_report.json", "data/bundle_{board}.json", "data/agent/universe_map.json"],
            "fields": {
                "update_mode": "intraday | post_close",
                "snapshot_slot": "10:30 | 11:30 | 14:00 | 15:00 | close",
                "latest_1h_bar_time": "latest 1h bar timestamp used by scripts/check_intraday_stale.py for intraday staleness detection",
                "data_version": "monotonic/timestamp version string used by frontend #snapshotStatusBadge (最新数据徽标), web/cache_worker.js, and web/sw.js cache invalidation",
            },
        },
        "endpoints": {
            "llms_txt": "llms.txt",
            "universe_map": "data/agent/universe_map.json",
            "charts_md_template": "data/agent/charts/{id}.md",
            "visual_legend": "data/agent/visual_legend.md",
            "pa_guide": "data/agent/pa_guide.md",
            "latest_report": "data/latest_report.json",
            "bundle_template": "data/bundle_{board}.json",
            "symbol_detail_template": "data/symbols/{id}.json",
            "history_1d_template": "data/history_1d/{id}.json",
            "ths_fund_flow_history": "data/ths_fund_flow_history.json",
            "watchlist": "data/watchlist.json",
        },
        "interactions": {
            "fakeout": {"priority": 4, "mult": 1.50, "label": "假突破", "meaning": "刺穿关键位后迅速收回，常对应破底翻或假突破反转"},
            "breakout_retest": {"priority": 3, "mult": 1.00, "label": "突破回踩", "meaning": "突破关键位后回踩确认，右侧高胜率结构"},
            "breakout": {"priority": 2, "mult": 1.00, "label": "突破", "meaning": "近期刚突破关键位"},
            "approaching": {"priority": 1, "mult": 1.00, "label": "即将到达", "meaning": "现价处于 proximity_threshold 内贴近关键位"},
            "none": {"priority": 0, "mult": 1.00, "label": "无近价交互", "meaning": "当前未贴近任何关键位（半空中）"},
        },
        "six_tier_scoring": {
            "tier_1_patterns": {
                "pattern_neckline": {"base": 3.5, "cap": 5.0, "bonuses": ["ongoing +1.0", "triple/head_shoulders +0.5"]},
                "pattern_upper_lower": {
                    "base": 2.5,
                    "cap": 3.3,
                    "bonuses": ["ongoing +0.8"],
                    "touch_mult": "1.0 + 0.5 * max(0, touches - 2)",
                },
                "pattern_top_bottom": {"base": 2.5, "cap": 3.5, "bonuses": ["ongoing +1.0"]},
                "pattern_measured_move_or_origin": {"base": 2.0, "cap": 2.5, "bonuses": ["ongoing +0.5"]},
            },
            "tier_2_platforms_sr": {
                "horizontal_sr_multi": {
                    "base": 2.0,
                    "cap": 2.0,
                    "touch_mult": "1.0 + 0.5 * max(0, touches - 2)",
                },
                "horizontal_sr_single": {"base": 1.5, "cap": 2.0, "bonuses": ["trend_extreme +0.5"]},
            },
            "tier_3_trendline": {
                "trendline": {
                    "base": 2.0,
                    "cap": 2.5,
                    "bonuses": ["span>=30bars +0.5"],
                    "touch_mult": "1.0 + 0.5 * max(0, touches - 2)",
                },
            },
            "tier_4_volume_gaps": {
                "vp_poc_1w": {"base": 2.2, "cap": 2.5, "bonuses": ["near VA edge +0.3"]},
                "gap": {"base": 2.0, "cap": 2.6, "bonuses": ["gap_atr>=1.0 +0.6"]},
                "leg_vp_poc": {"base": 1.8, "cap": 2.0, "note": "skipped if within 0.25 ATR of weekly POC"},
            },
            "tier_6_minor": {
                "fib_levels": {"base": 0.8, "cap": 1.0, "bonuses": ["0.500/0.618 +0.2"]},
                "ma_levels": {"base": 0.5, "cap": 1.0, "bonuses": ["period>=60 +0.5"]},
            },
            "excluded_from_scoring": ["climax_day", "candle_pattern", "consolidation_zone"],
            "formula": "single_score = round(min(base + bonus, cap) * touch_mult * INTERACTION_MULT[interaction] * tightness_mult(dist, prox), 2)  # touch_mult = 1.0 + 0.5 * max(0, touches - 2) for multi-touch horizontal_sr, trendline, pattern_upper, pattern_lower; consolidation_zone is display-only",
        },
        "shared_vp_tuple3": {
            "format": "tuple3",
            "bin_layout": "[price_low, price_high, ratio]",
            "unpack_formula": "volume_ratio = ratio (already normalized to [0, 1] via volume / max_vol across 144 bins)",
        },
        "exact_1d_time": {
            "purpose": "Projects 1M and 1w swing/pattern/fib anchor timestamps onto exact 1d bar dates/timestamps so cross-timeframe geometry aligns accurately on the 1d chart.",
        },
        "double_normalized_fund_flow": {
            "norm_flow": "(net_1d) / (inflow_1d + outflow_1d), in [-1, 1]",
            "norm_ret_1d": "change_pct / max(sigma_60d, 0.3)",
            "accumulation_rule_a": "norm_inflow_rank <= top25% AND norm_flow > 0 AND norm_chg_rank > 50%",
            "distribution_rule_a": "norm_outflow_rank <= top25% AND norm_flow < 0 AND norm_chg_rank <= 50%",
            "persistence_rule_b": "3..5 days: >= ceil(0.75*N) days in top30% norm_inflow/outflow AND cumulative norm_ret_nd in bottom/top half",
        },
        "squeeze_and_conflict_flags": {
            "is_squeeze_breakout_watch": "bool: support <= 1.8 ATR AND resistance/neckline <= 1.5 ATR AND >=1 primary PA structure (high-value breakout watch, NOT bad conflict)",
            "has_noisy_or_tf_conflict": "bool: True only when lacking primary structures (minor-signal noise) OR 1w downtrend vs 1d uptrend without 1w/1M primary support",
            "has_bull_bear_conflict": "alias of has_noisy_or_tf_conflict for backward compatibility",
        },
    }


def _build_visual_legend_md() -> str:
    """Return exact pixel-level visual legend verified against web/primitives/*.js and web/app.js."""
    return """# Visual Legend (Pixel-Accurate Spec from `web/primitives/*.js` & `web/app.js`)

本文档严格核对自 `web/app.js` 与 `web/primitives/*.js` 源码，用于 AI Agent 看图或与人类对齐图表元素。

## 1. K线与成交量主图 (`web/app.js`)
- **A 股红涨绿跌**：上涨阳线 `#ef5350`，下跌阴线 `#26a69a`。
- **主图底部留白与成交量**：价格坐标轴 `scaleMargins: { top: 0.05, bottom: 0.16 }`，底部约 **14%~16%** 区域用于绘制成交量柱状图。

## 2. Volume Profile 筹码分布 (`web/primitives/volume_profile.js`)
- **144 档直方图**：右对齐，最大宽度占画布宽度的 **14%** (`width * 0.14`)。
  - Value Area (VA) 内柱体：浅蓝灰 `rgba(100, 149, 237, 0.22)`；VA 外柱体：`rgba(100, 149, 237, 0.09)`。
- **POC 高亮柱**：橙黄色 `rgba(245, 158, 11, 0.95)`（聚焦时 `rgba(251, 191, 36, 1.0)` 并带 `#fef08a` 描边），直接高亮在直方图内。

## 3. 中枢与缺口 (`web/primitives/horizontal_zone.js`)
- **中枢区间 (`consolidation_zone`)**：紫色矩形框 + 左侧竖条：
  - `1M`：`rgb(216, 180, 254)`；`1w`：`rgb(196, 181, 253)`；`1d`：`rgb(167, 139, 250)`。
- **跳空缺口 (`gap`)**：
  - 向下缺口（阻力带）：琥珀橙 `rgb(251, 191, 36)`。
  - 向上缺口（支撑带）：天蓝 `rgb(56, 189, 248)`。

## 4. 水平线、斜线、ZigZag、形态与均线 (`web/primitives/trendline_pattern.js`)
- **线宽按周期分级** (`PALabelRegistry.tfLineWidth`)：
  - `1M = 1.75`、`1w = 1.45`、`1d = 0.95`、`1h = 0.75`。
- **透明度分层** (`PALabelRegistry`)：
  - 近价实显：`1.0`；远端淡化：`0.20`（中枢/缺口远端 `0.15`）；目录聚焦未选中元素：`0.08`。
- **水平阻力/支撑 (`horizontal_sr`)**：
  - 阻力带/线：琥珀橙 `rgba(251, 191, 36, 0.88)`；支撑带/线：蓝色 `rgba(96, 165, 250, 0.88)`；并附带历史触碰圆点。
- **趋势斜线 (`trendline`)**：
  - 上升斜线 `#60a5fa`（蓝），下降斜线 `#f59e0b`（橙），锚点处绘制半径 `2.8px` 圆圈。
- **ZigZag 拐点折线**：
  - 折线 `rgba(144, 164, 174, 0.18)`，高点圆点 `#fde047`，低点圆点 `#7dd3fc`。
- **经典形态 (`patterns`)**：
  - 看涨形态：浅蓝 `#7dd3fc`（通道 `#93c5fd`）；看跌形态：品红 `#e879f9`；颈线 `#fbbf24` / `#c084fc`。
  - 1 倍目标位 / 起涨跌点 (`pattern_measured_move` / `pattern_origin`)：虚线渲染。
- **均线 (`MA_COLORS`)**：MA5 `#facc15`、MA10 `#38bdf8`、MA20 `#f97316` 等。**注意**：`?clean=1` 与默认界面不绘制均线（仅在手动开启「均线」图层后显示）。
- **密集叠层提示**：当多个周期的紫色中枢（`consolidation_zone`）或斜线在密集区叠层时，纯看图不易区分周期，请结合 `charts/{id}.md` 的价位阶梯与结构表精确定位。

## 5. 爆量 K 线与极端 PA K 线 (`web/primitives/climax_highlighter.js`)
- **1d 爆量 K 线 (`>=2x / 3x MA20`)**：琥珀金 `#facc15`（聚焦 `#fde047`）高亮 K 线边框。
- **极端 PA K 线形态 (`candle_pattern`)**：
  - 看涨底部信号：青色 `#22d3ee` 高亮 + K 线下方菱形 `◆`。
  - 看跌顶部信号：品红 `#e879f9` 高亮 + K 线上方菱形 `◆`。
  - 中性信号（十字星等）：银白 `#f1f5f9` 高亮 + K 线上方菱形 `◆`。
"""


def _build_pa_guide_md(
    board_counts: dict[str, int] | None = None,
    total_count: int = 223,
) -> str:
    """Return Price Action decision guide for AI Agents."""
    idx_cnt = (board_counts or {}).get("index", 31)
    text = """# Price Action 结构词典与交易决策指南

## 1. 信号分级：主信号 vs 辅助信号
- **主信号（决定能否出手）**：
  - 底部反转形态：**W底 (`double_bottom`)**、三重底 (`triple_bottom`)、头肩底 (`head_shoulders_bottom`) 颈线突破或回踩；
  - 经典 **破底翻 (`fakeout`)**：跌破重要水平支撑/中枢下沿后迅速收回；
  - **下降楔形 (`falling_wedge`) / 上升通道 (`ascending_channel`)** 下沿支撑或上沿突破；
  - **长周期中枢 (`consolidation_zone`)** 下沿与 **多触碰水平支撑 (`horizontal_sr`, touches>=2)**。
- **辅助信号（仅作共振加分，不可单独开仓）**：
  - 黄金分割 (`fib_382`, `fib_500`, `fib_618`)、均线 (`MA5..MA250`)、单次前高前低、孤立 K 线形态（Pinbar/吞没/十字星）。

## 2. 买点模式与风控估算
- **左侧挂单买点**：现价处于 `at_support` / `near_support`（距强支撑 `<= 0.8 ATR`），且 `1w` 趋势未破位或处于大级别箱体下沿；止损设在支撑区下方 `0.5~1.0 ATR`（或假突破低点下方）。
- **右侧突破买点**：`interaction` 为 `breakout_retest`（突破回踩）或 `breakout`（放量突破颈线/下降趋势线），止损设在回踩低点或颈线下方 `0.5 ATR`。
- **止盈与 R:R 估算**：第一目标看最近强阻力 `R1`（`est_rr_to_res1 >= 1.5` 更佳；若 `R:R < 1.0` 说明上方空间受限）。

## 3. 多周期顺大顺小与剔除规则
- **顺大顺小**：以 `1w` 定大方向与核心结构，`1d` 找具体入场位，用 `1M` 确认长期空间、用 `1h` 精细化择时。
- **蓄势突破临界 (`is_squeeze_breakout_watch == true`)**：下方 `<= 1.8 ATR` 有明确主支撑、同时上方 `<= 1.5 ATR` 紧贴关键阻力/颈线/通道上沿且含主结构。**这不是坏冲突**，而是即将选择方向、酝酿强势向上突破的关键观察标的；一旦放量/强看涨K线有效突破，可右侧跟进。
- **真正需要淘汰的冲突 (`has_noisy_or_tf_conflict == true`)**：① 缺乏主结构，仅靠均线/黄金分割/孤立K线等辅助信号相互打架；② `1w` 下降趋势对抗 `1d` 上升且缺乏周/月线主支撑托底。
- **半空中剔除 (`mid_air`)**：`primary_interaction == "none"` 且最近支撑与阻力均较远时，盈亏比差，应剔除等待。
- **跨境/商品 ETF 规则**：当 `skip_candle_patterns == true` 时，A 股 ETF 本身的 K 线形态与跳空缺口受汇率、溢价率与交易时段错位干扰，**必须转看 `underlying_benchmark` 对应的原生指数**做形态与缺口判断。

## 4. 分析范围与客观原则（AI 红线）
- **分析范围**：AI 仅客观分析 **ETF (`etf`)** 与 **同花顺细分行业板块 (`sector`)**；全部 __INDEX_COUNT__ 只 **大盘/主要指数 (`index`)** 仅作客观原始数据供人类交易员研判，**AI 严禁分析大盘**。
- **禁止主观标签与仓位建议**：所有标的均基于客观结构、关键度、量价与资金流数据筛选，**AI 严禁贴“防御/中性/进攻”等主观风格标签，严禁给出任何仓位配置或买卖建议**。
- **盘中与盘后快照校验**：系统每日执行 `4+1` 次自动更新（盘中 `10:31` / `11:31` / `14:01` / `15:01` 首发共 4 次 `intraday` 1h 快照，配合 9 个盘中过时自检时点 `10:31, 10:45, 11:31, 11:45, 14:01, 14:15, 14:30, 15:01, 15:15` 通过 `scripts/check_intraday_stale.py` 检查 `latest_1h_bar_time` 过时自检补齐防漏更；与 `15:30` `post_close` 全量归档）。`latest_report.json`、`bundle_{b}.json` 与 `universe_map.json` 均带有 `update_mode`、`snapshot_slot`、`latest_1h_bar_time` 与 `data_version`；盘后复盘前可通过 `scripts/check_postclose_ready.py` 校验 `update_mode == "post_close"`。
- **行情延迟范围与原因（GitHub Actions 免费版）**：
  - **盘中 1h 快照**：通常延迟约 **3–15 分钟**（高峰队列可能略长），原因：使用 **GitHub Actions 免费版**，包含数据源整点落稳（约 1 分钟）+ GitHub 免费 Runner 定时调度队列抖动 + __TOTAL_COUNT__ 只标的拉取/计算与 Pages 发布耗时（约 2–3 分钟）；通过 9 个盘中过时自检时点自动兜底防漏更，前端「最新数据」徽标（`#snapshotStatusBadge`）实时展示快照状态。
  - **15:30 盘后总检（含全市场库外 ETF 4 分片）**：通常延迟约 **10–15 分钟**（约 `15:40–15:50` 上线）。
"""
    return text.replace("__INDEX_COUNT__", str(idx_cnt)).replace("__TOTAL_COUNT__", str(total_count))


def _build_llms_txt(
    board_counts: dict[str, int] | None = None,
    total_count: int = 223,
) -> str:
    """Return standard llmstxt.org entry index."""
    counts = board_counts or {}
    etf_cnt = counts.get("etf", 102)
    sec_cnt = counts.get("sector", 90)
    idx_cnt = counts.get("index", 31)
    text = """# ETF Price Action Alert — AI Agent Data Layer

> 三层无损 + 空间感 + 完整筛选排序的 Price Action 看盘数据层（覆盖 __ETF_COUNT__ 核心 ETF + __SECTOR_COUNT__ 同花顺行业 + __INDEX_COUNT__ 核心指数，共 __TOTAL_COUNT__ 只标的）。

## Layer 1: 全市场客观索引
- [Agent Universe Map](data/agent/universe_map.json): __TOTAL_COUNT__ 只标的的无损空间位置、多周期趋势、6 档关键度、动量/反转因子、资金流与相似走势聚类（**AI 边界红线**：大盘/指数仅作客观原始数据供人类交易员研判，AI 严禁分析大盘、严禁贴防御/中性/进攻标签或给仓位建议，仅客观分析 ETF 与同花顺行业板块）。
- [Agent Schema](data/agent/schema.json): 全部字段、4 类交互、6 档关键度打分、`shared_vp` `tuple3` 解包公式、双归一化资金流背离公式及 `update_mode` / `snapshot_slot` / `data_version` 元数据的机器可读词典。
- [PA Decision Guide](data/agent/pa_guide.md): 主信号 vs 辅助信号、左右侧买点、R:R 估算、顺大顺小、剔除规则与 AI 客观边界红线。
- [Visual Legend](data/agent/visual_legend.md): 与 Web 前端 `web/primitives/*.js` 完全对齐的像素级视觉图例。

## Layer 2: 单标的紧凑全景空间视图
- [Single Symbol Chart MD](data/agent/charts/{id}.md): __TOTAL_COUNT__ 份单标的 Markdown 全景图，包含概览、上下价位阶梯 (R3~R1 / S1~S3)、4 周期 ZigZag 结构链、VP、最近 `20日/12周/8月/16小时` OHLCV+量比+影线表。

## Layer 3: 全量无损原始数据与资金流
- [Latest Report](data/latest_report.json): 每日 `4+1` 次更新（盘中 `10:31, 10:45, 11:31, 11:45, 14:01, 14:15, 14:30, 15:01, 15:15` 共 9 个过时自检时点驱动 4 次 1h 快照，延迟约 3–15 分钟 + `15:30` 盘后全量，延迟约 10–15 分钟于 `15:40–15:50` 上线）全量榜单摘要，含 `update_mode`（`intraday`/`post_close`）、`snapshot_slot`（`10:30`/`11:30`/`14:00`/`15:00`/`close`）、`latest_1h_bar_time` 与 `data_version`（`bundle_{b}.json` 与 `universe_map.json` 同步携带）。
- [Symbol Detail JSON](data/symbols/{id}.json): 单标的全量 `1M/1w/1d(近400根)/1h` K线、完整 `key_levels`、`patterns`、`zigzag`、`shared_vp`。
- [Older 1d History](data/history_1d/{id}.json): 超过 400 根的更早期日线紧凑元组 `[time, open, high, low, close, volume]`。
- [THS Fund Flow History](data/ths_fund_flow_history.json): 同花顺 90 行业近 30 日资金流与双归一化背离历史（仅 `15:30` 盘后写入，盘中 1h 快照绝不污染）。
- [Active Watchlist](data/watchlist.json): 今日盯盘与重点跟踪池（含有效期与多空计划，收盘空档期由前端自动清空展示）。

## Web 干净直达 URL 参数与零阻塞架构
- `?board={etf|sector|index}&symbol={id}&tf={1M|1w|1d|1h}&higher_tf=1&clean=1`
- 前端通过 `web/cache_worker.js`（Web Worker 后台分片写入 IndexedDB）、`web/indicators/offline_indicators.js`（副图/Series 原地复用）、`#snapshotStatusBadge`（「最新数据」徽标）与 `data_version` 实现主线程零阻塞与版本一致。

## CLI 工具
- `E:\\Python\\python.exe scripts/check_intraday_stale.py` — 校验 `latest_report.json` 中 `latest_1h_bar_time` 是否过时（交易时段每 15 分钟自检防漏更）
- `E:\\Python\\python.exe scripts/check_postclose_ready.py` — 校验 `latest_report.json` 是否已就绪为 `update_mode == "post_close"`（供本机 `15:30` 复盘使用）
- `E:\\Python\\python.exe scripts/agent_radar.py --board index --limit 31` — 查看 31 只指数原始客观数据列表
- `E:\\Python\\python.exe scripts/agent_radar.py --board etf --sort score --limit 10` — 多维筛选与排序
- `E:\\Python\\python.exe scripts/agent_radar.py --chart 159930` — 输出单标的 Layer 2 Markdown 全景图
- `E:\\Python\\python.exe scripts/agent_radar.py --raw 159930` — 读取单标的 Layer 3 无损 JSON
- 可选图表渲染：`scripts/render_agent_chart.py`（若本地/工作区配置）
"""
    return (
        text.replace("__ETF_COUNT__", str(etf_cnt))
        .replace("__SECTOR_COUNT__", str(sec_cnt))
        .replace("__INDEX_COUNT__", str(idx_cnt))
        .replace("__TOTAL_COUNT__", str(total_count))
    )


def export_agent_layer(
    data_dir: Path,
    symbols_dir: Path | None = None,
    ths_flow_history_path: Path | None = None,
) -> dict[str, Any]:
    """Generate the complete 3-layer AI Agent data artifacts under web/."""
    data_dir = Path(data_dir)
    web_dir = data_dir.parent
    symbols_dir = Path(symbols_dir) if symbols_dir else (data_dir / "symbols")
    agent_dir = data_dir / "agent"
    charts_dir = agent_dir / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)

    # 1. Sync ths_fund_flow_history.json -> web/data/ths_fund_flow_history.json
    src_flow_path = Path(ths_flow_history_path) if ths_flow_history_path else (ROOT_DIR / "data" / "ths_fund_flow_history.json")
    dst_flow_path = data_dir / "ths_fund_flow_history.json"
    if src_flow_path.exists():
        shutil.copy2(src_flow_path, dst_flow_path)

    # 1b. Sync data/watchlist/active_watchlist.json -> web/data/watchlist.json
    src_watchlist_path = ROOT_DIR / "data" / "watchlist" / "active_watchlist.json"
    if src_watchlist_path.exists():
        shutil.copy2(src_watchlist_path, data_dir / "watchlist.json")

    latest_report_path = data_dir / "latest_report.json"
    if not latest_report_path.exists():
        raise FileNotFoundError(f"latest_report.json not found at {latest_report_path}")

    with latest_report_path.open("r", encoding="utf-8") as f:
        report = json.load(f)

    boards_report: dict[str, list[dict[str, Any]]] = report.get("boards") or {}

    # Load all symbol detail payloads
    symbol_payloads: dict[str, dict[str, Any]] = {}
    for board_items in boards_report.values():
        for entry in board_items:
            eid = str(entry.get("id") or entry.get("symbol"))
            sym_file = symbols_dir / f"{eid}.json"
            if sym_file.exists():
                with sym_file.open("r", encoding="utf-8") as sf:
                    symbol_payloads[eid] = json.load(sf)

    # 2. Compute ETF correlation clusters (250d log returns, corr >= 0.90)
    etf_entries = boards_report.get("etf") or []
    cluster_by_id, similar_by_id = _compute_etf_corr_clusters(etf_entries, symbol_payloads)

    # 3. Enrich every item across all boards
    all_items: list[dict[str, Any]] = []
    item_by_id: dict[str, dict[str, Any]] = {}
    charts_written = 0

    for board_name, board_items in boards_report.items():
        ranks_map = _compute_board_ranks(board_items)
        for entry in board_items:
            eid = str(entry.get("id") or entry.get("symbol"))
            payload = symbol_payloads.get(eid) or {}
            latest_close = float(entry.get("latest_close") or 0.0)
            atr_1d = float(entry.get("atr_1d") or 0.0)

            tfs_data = payload.get("timeframes") or {}
            tf_trends: dict[str, dict[str, Any]] = {}
            for tf_k in ("1M", "1w", "1d", "1h"):
                tf_obj = tfs_data.get(tf_k)
                if isinstance(tf_obj, dict) and tf_obj.get("zigzag"):
                    tf_trends[tf_k] = _infer_zigzag_trend(tf_obj["zigzag"], tf_key=tf_k)

            supports, resistances = _collect_all_levels(payload, latest_close, atr_1d)
            near_levels = payload.get("near_levels") or []
            active_patterns = _extract_active_patterns(payload)
            triggered_structures = payload.get("triggered_structures") or []
            position_state = _compute_position_state(supports, resistances, near_levels)

            biases = {p.get("bias") for p in active_patterns if p.get("bias") in ("bullish", "bearish")}
            sup_within_18 = [s for s in supports if s["distance_atr"] <= 1.8]
            res_within_15 = [r for r in resistances if r["distance_atr"] <= 1.5]
            has_primary_sup = any(_is_primary_level(s) for s in sup_within_18)
            has_primary_res = any(_is_primary_level(r) for r in res_within_15)
            has_primary_pat = any(p.get("status") in ("ongoing", "triggered") for p in active_patterns)

            is_squeeze_breakout_watch = bool(has_primary_sup and has_primary_res)

            t_1w = (tf_trends.get("1w") or {}).get("trend")
            t_1d = (tf_trends.get("1d") or {}).get("trend")
            has_weekly_primary_support = any(
                _is_primary_level(s) and s["timeframe"] in ("1w", "1M") and s["distance_atr"] <= 2.0
                for s in supports
            )
            has_tf_conflict_without_support = (
                t_1w == "downtrend" and t_1d == "uptrend" and not has_weekly_primary_support
            )
            has_minor_noise_only = (
                not (has_primary_sup or has_primary_res or has_primary_pat) and len(biases) > 1
            )
            has_noisy_or_tf_conflict = bool(has_tf_conflict_without_support or has_minor_noise_only)
            has_bull_bear_conflict = has_noisy_or_tf_conflict

            est_rr: float | None = None
            if resistances and latest_close > 0:
                reward = resistances[0]["price_ref"] - latest_close
                if supports:
                    risk = max(latest_close - supports[0]["price_ref"], 0.5 * atr_1d if atr_1d > 0 else 0.005 * latest_close)
                else:
                    risk = atr_1d if atr_1d > 0 else 0.01 * latest_close
                est_rr = round(max(0.0, reward / risk), 2) if risk > 0 else None

            has_older_1d = bool(((tfs_data.get("1d") or {}).get("has_older_1d")))
            rank_info = ranks_map.get(eid, {})

            enriched: dict[str, Any] = {
                "id": eid,
                "symbol": entry.get("symbol"),
                "code": entry.get("code"),
                "board": board_name,
                "rank": entry.get("rank"),
                "in_pool": entry.get("in_pool", True),
                "name": entry.get("name"),
                "category": entry.get("category", ""),
                "sub_category": entry.get("sub_category", ""),
                "latest_close": latest_close,
                "change_pct": entry.get("change_pct"),
                "change_pct_rank": rank_info.get("change_pct_rank"),
                "latest_date": entry.get("latest_date"),
                "atr_1d": atr_1d,
                "scores": entry.get("scores", {}),
                "total_score": entry.get("total_score"),
                "momentum_score": entry.get("momentum_score"),
                "momentum_rank": rank_info.get("momentum_rank"),
                "reversal_score": entry.get("reversal_score"),
                "reversal_rank": rank_info.get("reversal_rank"),
                "factors": entry.get("factors", {}),
                "primary_interaction": entry.get("primary_interaction"),
                "primary_interaction_label": entry.get("primary_interaction_label"),
                "near_levels_count": entry.get("near_levels_count"),
                "min_distance_pct": entry.get("min_distance_pct"),
                "position_state": position_state,
                "fund_flow": entry.get("fund_flow"),
                "flow_signal": entry.get("flow_signal"),
                "flow_signal_reason": entry.get("flow_signal_reason"),
                "dedup_keep": entry.get("dedup_keep", True),
                "corr_cluster": cluster_by_id.get(eid) if board_name == "etf" else None,
                "similar_symbols": similar_by_id.get(eid, []) if board_name == "etf" else [],
                "best_etf": entry.get("best_etf"),
                "underlying_benchmark": entry.get("underlying_benchmark"),
                "skip_candle_patterns": bool(entry.get("skip_candle_patterns", False)),
                "has_1h": bool(entry.get("has_1h", True)),
                "tf_trends": {k: {"trend": v["trend"], "label": v["label"], "sequence": v["sequence"]} for k, v in tf_trends.items()},
                "nearest_supports": supports[:3],
                "nearest_resistances": resistances[:3],
                "active_patterns": active_patterns[:6],
                "triggered_structures": triggered_structures,
                "is_squeeze_breakout_watch": is_squeeze_breakout_watch,
                "has_noisy_or_tf_conflict": has_noisy_or_tf_conflict,
                "has_bull_bear_conflict": has_bull_bear_conflict,
                "est_rr_to_res1": est_rr,
                "detail_url": f"data/symbols/{eid}.json",
                "history_1d_url": f"data/history_1d/{eid}.json" if has_older_1d else None,
                "chart_md_url": f"data/agent/charts/{eid}.md",
                "web_clean_url": f"?board={board_name}&symbol={eid}&tf=1d&higher_tf=1&clean=1",
            }
            all_items.append(enriched)
            item_by_id[eid] = enriched

            chart_md = _render_chart_markdown(
                enriched,
                payload,
                supports,
                resistances,
                tf_trends,
                active_patterns,
            )
            _atomic_write_text(charts_dir / f"{eid}.md", chart_md)
            charts_written += 1

    # 4. Clean stale chart MDs and write universe_map.json, schema.json, visual_legend.md, pa_guide.md, web/llms.txt
    for stale_md in charts_dir.glob("*.md"):
        if stale_md.stem not in item_by_id:
            stale_md.unlink()

    board_counts = report.get("board_counts") or {
        b: len(items_list) for b, items_list in boards_report.items()
    }
    total_count = len(all_items)
    universe_payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "trading_date": report.get("trading_date"),
        "update_mode": report.get("update_mode"),
        "snapshot_slot": report.get("snapshot_slot"),
        "latest_1h_bar_time": report.get("latest_1h_bar_time"),
        "data_version": report.get("data_version"),
        "universe_count": total_count,
        "board_counts": board_counts,
        "items": all_items,
    }
    _atomic_write_json(agent_dir / "universe_map.json", universe_payload)
    _atomic_write_json(agent_dir / "schema.json", _build_schema_dict(total_count=total_count))
    _atomic_write_text(agent_dir / "visual_legend.md", _build_visual_legend_md())
    _atomic_write_text(
        agent_dir / "pa_guide.md",
        _build_pa_guide_md(board_counts=board_counts, total_count=total_count),
    )
    _atomic_write_text(
        web_dir / "llms.txt",
        _build_llms_txt(board_counts=board_counts, total_count=total_count),
    )

    logger.info(
        "Agent layer exported: %d items, %d chart MDs",
        len(all_items),
        charts_written,
    )
    return {
        "universe_count": len(all_items),
        "charts_written": charts_written,
        "agent_dir": str(agent_dir),
    }
