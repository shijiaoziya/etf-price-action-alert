"""Tests for intraday 1h->1d/1w/1M snapshot synthesis, hfq alignment, fund-flow isolation, and workflows."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
import yaml

from scripts import check_intraday_stale, check_postclose_ready
from src.data import fetcher
from src.data.cleaner import CANONICAL_COLUMNS, resample_monthly
from src.pipeline import run_daily
from src.price_action.scorer import _align_higher_tf_to_1d
from src.price_action.swings import format_bar_time

ROOT_DIR = Path(__file__).resolve().parents[1]


def _make_1d_df(rows: list[tuple[str, float, float, float, float, float]], symbol: str = "510300") -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "timestamp": pd.Timestamp(dt),
                "symbol": symbol,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
            for dt, o, h, l, c, v in rows
        ],
        columns=CANONICAL_COLUMNS,
    )


def _make_1h_df(rows: list[tuple[str, float, float, float, float, float]], symbol: str = "510300") -> pd.DataFrame:
    return _make_1d_df(rows, symbol=symbol)


def test_synthesize_intraday_daily_bar_ohlcv_conservation() -> None:
    df_1h = _make_1h_df(
        [
            ("2026-12-11 14:00:00", 3.90, 3.95, 3.88, 3.92, 1000.0),
            ("2026-12-14 10:30:00", 4.00, 4.10, 3.98, 4.05, 1200.0),
            ("2026-12-14 11:30:00", 4.05, 4.15, 4.02, 4.12, 800.0),
            ("2026-12-14 14:00:00", 4.12, 4.14, 3.95, 4.08, 1500.0),
        ]
    )
    bar = fetcher.synthesize_intraday_daily_bar(df_1h, "2026-12-14", "510300")
    assert len(bar) == 1
    row = bar.iloc[0]
    assert row["timestamp"] == pd.Timestamp("2026-12-14")
    assert row["symbol"] == "510300"
    assert row["open"] == pytest.approx(4.00)
    assert row["high"] == pytest.approx(4.15)
    assert row["low"] == pytest.approx(3.95)
    assert row["close"] == pytest.approx(4.08)
    assert row["volume"] == pytest.approx(3500.0)

    empty_bar = fetcher.synthesize_intraday_daily_bar(df_1h, "2026-12-15", "510300")
    assert empty_bar.empty
    assert list(empty_bar.columns) == CANONICAL_COLUMNS


def test_upsert_intraday_daily_snapshot_idempotent_and_resamples() -> None:
    df_1d = _make_1d_df(
        [
            ("2026-12-10", 3.80, 3.86, 3.78, 3.85, 5000.0),
            ("2026-12-11", 3.85, 3.92, 3.84, 3.90, 6000.0),
        ]
    )

    # First intraday snapshot (10:30)
    df_1h_1030 = _make_1h_df(
        [
            ("2026-12-14 10:30:00", 3.91, 3.96, 3.90, 3.95, 1000.0),
        ]
    )
    snap1 = fetcher.upsert_intraday_daily_snapshot(df_1d, df_1h_1030, "510300")
    assert len(snap1) == 3
    assert snap1["timestamp"].iloc[-1] == pd.Timestamp("2026-12-14")
    assert snap1["close"].iloc[-1] == pytest.approx(3.95)

    # Second intraday snapshot (11:30) on same date: idempotent replacement, no duplicate row
    df_1h_1130 = _make_1h_df(
        [
            ("2026-12-14 10:30:00", 3.91, 3.96, 3.90, 3.95, 1000.0),
            ("2026-12-14 11:30:00", 3.95, 4.02, 3.94, 4.01, 1500.0),
        ]
    )
    snap2 = fetcher.upsert_intraday_daily_snapshot(snap1, df_1h_1130, "510300")
    assert len(snap2) == 3
    assert snap2["timestamp"].is_unique
    assert snap2["open"].iloc[-1] == pytest.approx(3.91)
    assert snap2["high"].iloc[-1] == pytest.approx(4.02)
    assert snap2["low"].iloc[-1] == pytest.approx(3.90)
    assert snap2["close"].iloc[-1] == pytest.approx(4.01)
    assert snap2["volume"].iloc[-1] == pytest.approx(2500.0)

    # Resample 1w and 1M from updated 1d
    df_1w = fetcher._resample_daily_to_weekly(snap2, "510300")
    assert df_1w["timestamp"].iloc[-1] == pd.Timestamp("2026-12-14")
    assert df_1w["close"].iloc[-1] == pytest.approx(4.01)

    df_1M = resample_monthly(snap2)
    assert df_1M["timestamp"].iloc[-1] == pd.Timestamp("2026-12-14")
    assert df_1M["open"].iloc[-1] == pytest.approx(3.80)
    assert df_1M["high"].iloc[-1] == pytest.approx(4.02)
    assert df_1M["low"].iloc[-1] == pytest.approx(3.78)
    assert df_1M["close"].iloc[-1] == pytest.approx(4.01)
    assert df_1M["volume"].iloc[-1] == pytest.approx(5000.0 + 6000.0 + 2500.0)


def test_tencent_hourly_hfq_ffill_no_gap_on_today(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # adj_series only knows up to 2026-12-11 (no 2026-12-14 yet)
    adj_series = pd.Series(
        [2.45, 2.50],
        index=pd.DatetimeIndex(["2026-12-10", "2026-12-11"]),
        dtype="float64",
    )

    fake_payload = {
        "data": {
            "sh510300": {
                "m60": [
                    ["202612141030", "4.00", "4.02", "4.04", "3.98", "1000"],
                    ["202612141130", "4.02", "4.05", "4.06", "4.01", "1200"],
                ]
            }
        }
    }
    monkeypatch.setattr(fetcher, "_request_json", lambda *args, **kwargs: fake_payload)

    df_1h = fetcher._fetch_tencent_hourly_incremental(
        "sh510300",
        "510300",
        adj_series,
        cache_dir=tmp_path,
    )
    assert len(df_1h) == 2
    # Must be multiplied by 2.50 (ffill), NOT 1.0 or NaN
    assert df_1h["open"].iloc[0] == pytest.approx(4.00 * 2.50)
    assert df_1h["close"].iloc[-1] == pytest.approx(4.05 * 2.50)

    df_1d_hist = _make_1d_df([("2026-12-11", 9.80, 10.10, 9.75, 10.00, 5000.0)])
    merged_1d = fetcher.upsert_intraday_daily_snapshot(df_1d_hist, df_1h, "510300")
    assert merged_1d["close"].iloc[-1] == pytest.approx(4.05 * 2.50)


def test_fetch_ths_industry_intraday_fallback_and_merge(monkeypatch: pytest.MonkeyPatch) -> None:
    existing_1d = _make_1d_df(
        [("2026-12-11", 1000.0, 1020.0, 990.0, 1010.0, 100000.0)],
        symbol="sec_ths881121",
    )

    def fake_jsonp(url: str, timeout: int = 15, retries: int = 3) -> dict:
        if "today.js" in url:
            raise RuntimeError("today.js unavailable")
        return {"data": "20261211,1000,1020,990,1010,100000,500;20261214,1012,1030,1008,1025,60000,300"}

    monkeypatch.setattr(fetcher, "_request_ths_jsonp", fake_jsonp)
    out = fetcher.fetch_ths_industry_intraday("881121", "sec_ths881121", existing_1d=existing_1d)
    assert len(out) == 2
    assert out["timestamp"].iloc[-1] == pd.Timestamp("2026-12-14")
    assert out["close"].iloc[-1] == pytest.approx(1025.0)

    # Also test when today.js succeeds and overrides last.js for same date
    def fake_jsonp_with_today(url: str, timeout: int = 15, retries: int = 3) -> dict:
        if "today.js" in url:
            return {"bk_881121": {"1": "20261214", "7": "1012", "8": "1035", "9": "1008", "11": "1032", "13": "75000"}}
        return {"data": "20261214,1012,1030,1008,1025,60000,300"}

    monkeypatch.setattr(fetcher, "_request_ths_jsonp", fake_jsonp_with_today)
    out2 = fetcher.fetch_ths_industry_intraday("881121", "sec_ths881121", existing_1d=existing_1d)
    assert len(out2) == 2
    assert out2["close"].iloc[-1] == pytest.approx(1032.0)
    assert out2["volume"].iloc[-1] == pytest.approx(75000.0)


def test_detect_snapshot_slot() -> None:
    tz_bj = timezone(timedelta(hours=8))
    assert run_daily._detect_snapshot_slot(intraday=False) == "close"
    assert run_daily._detect_snapshot_slot(intraday=True, explicit_slot="14:00") == "14:00"
    assert run_daily._detect_snapshot_slot(intraday=True, now=datetime(2026, 12, 14, 10, 33, tzinfo=tz_bj)) == "10:30"
    assert run_daily._detect_snapshot_slot(intraday=True, now=datetime(2026, 12, 14, 11, 33, tzinfo=tz_bj)) == "11:30"
    assert run_daily._detect_snapshot_slot(intraday=True, now=datetime(2026, 12, 14, 14, 3, tzinfo=tz_bj)) == "14:00"
    assert run_daily._detect_snapshot_slot(intraday=True, now=datetime(2026, 12, 14, 15, 3, tzinfo=tz_bj)) == "15:00"


def test_attach_sector_fund_flow_persist_history_false_zero_file_change(tmp_path: Path) -> None:
    history_path = tmp_path / "ths_fund_flow_history.json"
    initial_payload = {
        "updated_at": "2026-12-11 15:00:00",
        "days": [
            {
                "date": "2026-12-11",
                "items": [
                    {
                        "code": "881121",
                        "name": "半导体",
                        "net_1d": 12.5,
                        "inflow_rank": 1,
                        "outflow_rank": 1,
                        "change_pct": 1.2,
                        "norm_flow": 0.1,
                        "norm_inflow_rank": 1,
                        "norm_outflow_rank": 1,
                        "sigma_60d": 1.5,
                        "norm_ret_1d": 0.8,
                        "norm_chg_rank": 1,
                    }
                ],
            }
        ],
    }
    history_path.write_text(json.dumps(initial_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    before_bytes = history_path.read_bytes()

    sector_ranked = [
        {
            "id": "sec_ths881121",
            "code": "881121",
            "name": "半导体",
            "latest_date": "2026-12-14",
            "change_pct": 2.34,
            "timeframes": {},
        }
    ]
    fund_flow_payload = {
        "updated_at": "2026-12-14 11:30:00",
        "by_code": {
            "881121": {
                "net_1d": 18.0,
                "inflow_1d": 50.0,
                "outflow_1d": 32.0,
                "lead_stock": "中芯国际",
                "lead_pct": 4.5,
            }
        },
        "by_name": {},
    }

    updated_at, hist_days = run_daily._attach_sector_fund_flow_and_signals(
        sector_ranked,
        fund_flow_payload,
        history_path=history_path,
        persist_history=False,
    )
    after_bytes = history_path.read_bytes()

    assert before_bytes == after_bytes
    assert updated_at == "2026-12-14 11:30:00"
    assert hist_days == 2
    assert sector_ranked[0]["fund_flow"]["net_1d"] == pytest.approx(18.0)
    assert sector_ranked[0]["fund_flow"]["inflow_rank"] == 1


def test_sector_flow_history_guard_blocks_cross_day_overwrite(tmp_path: Path) -> None:
    history_path = tmp_path / "ths_fund_flow_history.json"
    initial_payload = {
        "updated_at": "2026-12-11 15:00:00",
        "days": [
            {
                "date": "2026-12-11",
                "items": [
                    {
                        "code": "881279",
                        "name": "光伏设备",
                        "net_1d": -6.08,
                        "inflow_rank": 69,
                        "outflow_rank": 22,
                        "change_pct": -0.09,
                        "norm_flow": -0.067331,
                        "norm_inflow_rank": 71,
                        "norm_outflow_rank": 20,
                        "sigma_60d": 2.6362,
                        "norm_ret_1d": -0.0341,
                        "norm_chg_rank": 58,
                    }
                ],
            }
        ],
    }
    history_path.write_text(json.dumps(initial_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    before_bytes = history_path.read_bytes()

    sector_ranked = [
        {
            "id": "sec_ths881279",
            "code": "881279",
            "name": "光伏设备",
            "latest_date": "2026-12-11",
            "change_pct": 0.73,
            "timeframes": {},
        }
    ]
    fund_flow_payload = {
        "updated_at": "2026-12-14 15:00:00",
        "by_code": {
            "881279": {
                "net_1d": 9.8,
                "inflow_1d": 25.0,
                "outflow_1d": 15.2,
                "lead_stock": "隆基绿能",
                "lead_pct": 2.1,
            }
        },
        "by_name": {},
    }

    updated_at, hist_days = run_daily._attach_sector_fund_flow_and_signals(
        sector_ranked,
        fund_flow_payload,
        history_path=history_path,
        persist_history=True,
        reference_trading_date="2026-12-14",
    )
    after_bytes = history_path.read_bytes()

    assert before_bytes == after_bytes
    assert updated_at == "2026-12-14 15:00:00"
    assert hist_days == 1
    saved = json.loads(history_path.read_text(encoding="utf-8"))
    assert len(saved["days"]) == 1
    assert saved["days"][0]["date"] == "2026-12-11"
    assert saved["days"][0]["items"][0]["net_1d"] == pytest.approx(-6.08)


def test_check_postclose_ready_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report_path = tmp_path / "latest_report.json"

    report_path.write_text(
        json.dumps(
            {
                "trading_date": "2026-12-14",
                "update_mode": "intraday",
                "snapshot_slot": "14:00",
                "generated_at": "2026-12-14T14:05:00+08:00",
            }
        ),
        encoding="utf-8",
    )
    rc_intraday = check_postclose_ready.main(["--path", str(report_path), "--date", "2026-12-14"])
    out_intraday = json.loads(capsys.readouterr().out)
    assert rc_intraday == 1
    assert out_intraday["ready"] is False

    report_path.write_text(
        json.dumps(
            {
                "trading_date": "2026-12-14",
                "update_mode": "post_close",
                "snapshot_slot": "close",
                "generated_at": "2026-12-14T15:35:00+08:00",
            }
        ),
        encoding="utf-8",
    )
    rc_ok = check_postclose_ready.main(["--path", str(report_path), "--date", "2026-12-14"])
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert out_ok["ready"] is True

    rc_wrong_date = check_postclose_ready.main(["--path", str(report_path), "--date", "2026-12-15"])
    out_wrong_date = json.loads(capsys.readouterr().out)
    assert rc_wrong_date == 1
    assert out_wrong_date["ready"] is False


def test_workflows_yaml_syntax_and_config() -> None:
    daily_text = (ROOT_DIR / ".github" / "workflows" / "daily_1530.yml").read_text(encoding="utf-8")
    daily_wf = yaml.safe_load(daily_text)
    intraday_text = (ROOT_DIR / ".github" / "workflows" / "intraday_1h.yml").read_text(encoding="utf-8")
    intraday_wf = yaml.safe_load(intraday_text)

    # daily_1530.yml: staggered off :30 peak, concurrency only on merge-and-deploy, no history_1d in extra-shard or extra-etfs-published
    daily_on = daily_wf.get(True) or daily_wf.get("on")
    daily_crons = [c["cron"] for c in daily_on["schedule"]]
    assert daily_crons == ["32 7 * * 1-5"]
    assert "concurrency" not in daily_wf
    assert daily_wf["jobs"]["merge-and-deploy"]["concurrency"] == {
        "group": "pages",
        "cancel-in-progress": False,
    }
    extra_upload_step = next(
        s for s in daily_wf["jobs"]["extra-etfs"]["steps"] if s.get("uses") == "actions/upload-artifact@v4"
    )
    assert "web/data/history_1d" not in extra_upload_step["with"]["path"]

    merge_steps = daily_wf["jobs"]["merge-and-deploy"]["steps"]
    save_steps = [s for s in merge_steps if s.get("uses") == "actions/cache/save@v4"]
    assert len(save_steps) == 2
    assert save_steps[0]["with"]["key"] == "extra-etfs-published-${{ github.run_id }}"
    assert "web/data/history_1d" not in save_steps[0]["with"]["path"]
    assert "web/data/symbols_extra" in save_steps[0]["with"]["path"]
    assert "web/data/etf_extra_index.json" in save_steps[0]["with"]["path"]
    assert save_steps[1]["with"]["key"] == "web-data-core-${{ github.run_id }}"
    assert "web/data/symbols_extra" not in save_steps[1]["with"]["path"]
    upload_idx = next(i for i, s in enumerate(merge_steps) if s.get("uses") == "actions/upload-pages-artifact@v3")
    for s in save_steps:
        assert merge_steps.index(s) < upload_idx

    # intraday_1h.yml: 2-job split (check-staleness + intraday-update), job-level concurrency, no history_1d in extra-etfs
    on_block = intraday_wf.get(True) or intraday_wf.get("on")
    crons = [c["cron"] for c in on_block["schedule"]]
    assert crons == [
        "32,41,51 2 * * 1-5",
        "32,41,51 3 * * 1-5",
        "2,11,21,32 6 * * 1-5",
        "2,11,21 7 * * 1-5",
    ]
    assert "workflow_dispatch" in on_block
    dispatch_inputs = on_block["workflow_dispatch"]["inputs"]
    assert "snapshot_slot" in dispatch_inputs
    assert dispatch_inputs["force"]["type"] == "boolean"
    assert dispatch_inputs["force"]["default"] is False
    assert "concurrency" not in intraday_wf
    assert intraday_wf["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}

    assert set(intraday_wf["jobs"].keys()) == {"check-staleness", "intraday-update"}
    stale_job = intraday_wf["jobs"]["check-staleness"]
    assert "concurrency" not in stale_job
    assert "environment" not in stale_job
    assert stale_job["outputs"]["should_run"] == "${{ steps.stale.outputs.should_run }}"
    assert stale_job["outputs"]["snapshot_slot"] == "${{ steps.stale.outputs.snapshot_slot }}"
    stale_steps = stale_job["steps"]
    assert any("scripts/check_intraday_stale.py" in (s.get("run") or "") for s in stale_steps)

    update_job = intraday_wf["jobs"]["intraday-update"]
    assert update_job["needs"] == "check-staleness"
    assert update_job["if"] == "needs.check-staleness.outputs.should_run == 'true' || inputs.force == true"
    assert update_job["concurrency"] == {"group": "pages", "cancel-in-progress": False}
    assert update_job["environment"]["name"] == "github-pages"

    intraday_steps = update_job["steps"]
    assert "inputs.snapshot_slot || needs.check-staleness.outputs.snapshot_slot" in intraday_text
    restore_steps = [s for s in intraday_steps if s.get("uses") == "actions/cache/restore@v4"]
    assert len(restore_steps) == 2
    assert "web/data/history_1d" not in restore_steps[1]["with"]["path"]
    save_core = [s for s in intraday_steps if s.get("uses") == "actions/cache/save@v4"]
    assert len(save_core) == 1
    assert save_core[0]["with"]["key"] == "web-data-core-${{ github.run_id }}"
    assert "git commit" not in intraday_text
    assert "git push" not in intraday_text


def test_deploy_pages_workflow_yaml_and_config() -> None:
    deploy_text = (ROOT_DIR / ".github" / "workflows" / "deploy_pages.yml").read_text(encoding="utf-8")
    deploy_wf = yaml.safe_load(deploy_text)

    on_block = deploy_wf.get(True) or deploy_wf.get("on")
    assert "main" in on_block["push"]["branches"]
    assert "web/**" in on_block["push"]["paths"]
    assert "data/watchlist/**" in on_block["push"]["paths"]
    assert ".github/workflows/deploy_pages.yml" in on_block["push"]["paths"]
    assert "workflow_dispatch" in on_block
    assert deploy_wf["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    assert deploy_wf["concurrency"] == {"group": "pages", "cancel-in-progress": False}

    assert "deploy-pages" in deploy_wf["jobs"]
    steps = deploy_wf["jobs"]["deploy-pages"]["steps"]
    restore_steps = [s for s in steps if s.get("uses") == "actions/cache/restore@v4"]
    assert len(restore_steps) == 3
    assert restore_steps[0]["with"]["key"] == "web-data-core-deploy"
    assert "web-data-core-" in restore_steps[0]["with"]["restore-keys"]
    assert "web-data-published-" not in restore_steps[0]["with"]["restore-keys"]
    assert restore_steps[1]["with"]["key"] == "extra-etfs-published-deploy"
    assert "extra-etfs-published-" in restore_steps[1]["with"]["restore-keys"]
    assert "web/data/history_1d" not in restore_steps[1]["with"]["path"]
    assert restore_steps[2]["with"]["key"] == "multiboard-cache-deploy"
    assert "multiboard-cache-" in restore_steps[2]["with"]["restore-keys"]

    save_steps = [s for s in steps if s.get("uses") == "actions/cache/save@v4"]
    assert len(save_steps) == 1
    assert save_steps[0]["with"]["key"] == "web-data-core-${{ github.run_id }}"

    assert "--skip-fetch" in deploy_text
    assert "steps.check-data.outputs.has_data != 'true'" in deploy_text
    assert "data/watchlist/active_watchlist.json" in deploy_text
    for required_file in (
        "web/data/latest_report.json",
        "web/data/watchlist.json",
        "web/data/bundle_etf.json",
        "web/data/bundle_sector.json",
        "web/data/bundle_index.json",
    ):
        assert f"test -s {required_file}" in deploy_text

    daily_text = (ROOT_DIR / ".github" / "workflows" / "daily_1530.yml").read_text(encoding="utf-8")
    intraday_text = (ROOT_DIR / ".github" / "workflows" / "intraday_1h.yml").read_text(encoding="utf-8")
    assert "web-data-core-${{ github.run_id }}" in daily_text
    assert "web-data-core-${{ github.run_id }}" in intraday_text
    assert "test -s web/data/latest_report.json" in intraday_text
    assert "test -s web/data/watchlist.json" in intraday_text

    uses_list = [s.get("uses") for s in steps if s.get("uses")]
    assert "actions/configure-pages@v5" in uses_list
    assert "actions/upload-pages-artifact@v3" in uses_list
    assert "actions/deploy-pages@v4" in uses_list


def test_watchlist_matches_latest_report_and_synced() -> None:
    web_wl_path = ROOT_DIR / "web" / "data" / "watchlist.json"
    data_wl_path = ROOT_DIR / "data" / "watchlist" / "active_watchlist.json"
    latest_report_path = ROOT_DIR / "web" / "data" / "latest_report.json"
    if not web_wl_path.exists() or not latest_report_path.exists():
        pytest.skip("web/data/ is gitignored and not generated in this environment")

    assert web_wl_path.read_bytes() == data_wl_path.read_bytes()

    wl_payload = json.loads(web_wl_path.read_text(encoding="utf-8"))
    active = wl_payload.get("active", [])
    assert len(active) > 0

    report_payload = json.loads(latest_report_path.read_text(encoding="utf-8"))
    etf_ids = {item["id"] for item in report_payload.get("boards", {}).get("etf", [])}
    missing = [item["id"] for item in active if item.get("id") not in etf_ids]
    assert not missing, f"Watchlist ids missing from boards.etf: {missing}"


def test_compute_latest_1h_bar_time_uses_shanghai_tz() -> None:
    ts_1030 = format_bar_time(pd.Timestamp("2026-12-14 10:30:00"), "1h")
    ts_1400 = format_bar_time(pd.Timestamp("2026-12-14 14:00:00"), "1h")
    etf_items = [
        {"id": "510300", "timeframes": {"1h": {"bars": [{"time": ts_1030}]}}},
        {"id": "510050", "timeframes": {"1h": {"bars": [{"time": ts_1400}]}}},
        {"id": "512480", "timeframes": {"1h": {"bars": []}}},
    ]
    assert run_daily._compute_latest_1h_bar_time(etf_items) == "2026-12-14 14:00"
    assert run_daily._compute_latest_1h_bar_time([{"id": "512480", "timeframes": {}}]) is None


def test_parse_latest_closed_1h_bar_filters_unclosed_and_bad_rows() -> None:
    tz_cst = ZoneInfo("Asia/Shanghai")
    rows = [
        ["202612141030", "4.00", "4.05", "4.06", "3.99", "1000"],
        ["202612141130", "4.05", "4.08", "4.10", "4.04", "1200"],
        ["202612141400", "4.08", "4.11", "4.12", "4.07", "900"],
        ["bad_row"],
        [],
    ]
    # At 11:31 CST, 14:00 bar is not closed yet -> max closed is 11:30
    assert (
        check_intraday_stale.parse_latest_closed_1h_bar(
            rows,
            datetime(2026, 12, 14, 11, 31, tzinfo=tz_cst),
        )
        == "2026-12-14 11:30"
    )
    # At exact 14:00 CST, 14:00 bar is closed
    assert (
        check_intraday_stale.parse_latest_closed_1h_bar(
            rows,
            datetime(2026, 12, 14, 14, 0, tzinfo=tz_cst),
        )
        == "2026-12-14 14:00"
    )
    # Before first bar -> None
    assert (
        check_intraday_stale.parse_latest_closed_1h_bar(
            rows,
            datetime(2026, 12, 14, 9, 45, tzinfo=tz_cst),
        )
        is None
    )


def test_infer_slot_from_bar_time_and_evaluate_staleness() -> None:
    assert check_intraday_stale.infer_slot_from_bar_time("2026-12-14 10:30") == "10:30"
    assert check_intraday_stale.infer_slot_from_bar_time("2026-12-14 11:30") == "11:30"
    assert check_intraday_stale.infer_slot_from_bar_time("2026-12-14 14:00") == "14:00"
    assert check_intraday_stale.infer_slot_from_bar_time("2026-12-14 15:00") == "15:00"
    assert check_intraday_stale.infer_slot_from_bar_time("2026-12-14 13:15") == "15:00"
    assert check_intraday_stale.infer_slot_from_bar_time(None) == "15:00"

    # 1. Same timestamp -> skip
    same_res = check_intraday_stale.evaluate_staleness(
        "2026-12-14 14:00",
        {"latest_1h_bar_time": "2026-12-14 14:00", "trading_date": "2026-12-14"},
    )
    assert same_res["should_run"] is False
    assert same_res["reason"] == "up_to_date"

    # 2. Holiday / no market bar -> skip
    holiday_res = check_intraday_stale.evaluate_staleness(
        None,
        {"latest_1h_bar_time": "2026-12-11 15:00"},
    )
    assert holiday_res["should_run"] is False
    assert holiday_res["reason"] == "no_market_bar"

    # 3. Holiday when market bar is still previous trading day 15:00 -> skip
    holiday_same_res = check_intraday_stale.evaluate_staleness(
        "2026-12-11 15:00",
        {"latest_1h_bar_time": "2026-12-11 15:00"},
    )
    assert holiday_same_res["should_run"] is False
    assert holiday_same_res["reason"] == "up_to_date"

    # 4. Stale against old post-close report (with fallback when latest_1h_bar_time missing)
    stale_postclose = check_intraday_stale.evaluate_staleness(
        "2026-12-14 10:30",
        {"trading_date": "2026-12-11", "update_mode": "post_close", "snapshot_slot": "close"},
    )
    assert stale_postclose["should_run"] is True
    assert stale_postclose["reason"] == "stale"
    assert stale_postclose["snapshot_slot"] == "10:30"
    assert stale_postclose["published_latest_1h"] == "2026-12-11 15:00"

    # 5. Stale against old intraday slot fallback (without latest_1h_bar_time)
    stale_intraday = check_intraday_stale.evaluate_staleness(
        "2026-12-14 14:00",
        {"trading_date": "2026-12-14", "update_mode": "intraday", "snapshot_slot": "11:30"},
    )
    assert stale_intraday["should_run"] is True
    assert stale_intraday["reason"] == "stale"
    assert stale_intraday["snapshot_slot"] == "14:00"
    assert stale_intraday["published_latest_1h"] == "2026-12-14 11:30"

    # 6. Missing published report -> run
    missing_report = check_intraday_stale.evaluate_staleness("2026-12-14 10:30", None)
    assert missing_report["should_run"] is True
    assert missing_report["reason"] == "stale"
    assert missing_report["snapshot_slot"] == "10:30"


def test_check_intraday_stale_cli_writes_github_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    local_report = tmp_path / "latest_report.json"
    local_report.write_text(
        json.dumps({"trading_date": "2026-12-14", "latest_1h_bar_time": "2026-12-14 11:30"}),
        encoding="utf-8",
    )
    gh_out = tmp_path / "github_output.txt"

    monkeypatch.setattr(
        check_intraday_stale,
        "fetch_tencent_m60",
        lambda *args, **kwargs: [["202612141400", "4.08", "4.10", "4.12", "4.07", "900"]],
    )

    rc = check_intraday_stale.main(
        [
            "--report-url",
            "",
            "--local-report",
            str(local_report),
            "--github-output",
            str(gh_out),
        ]
    )
    assert rc == 0
    stdout_payload = json.loads(capsys.readouterr().out)
    assert stdout_payload["should_run"] is True
    assert stdout_payload["snapshot_slot"] == "14:00"
    assert stdout_payload["reason"] == "stale"

    out_text = gh_out.read_text(encoding="utf-8")
    assert "should_run=true\n" in out_text
    assert "snapshot_slot=14:00\n" in out_text
    assert "market_latest_1h=2026-12-14 14:00\n" in out_text
    assert "reason=stale\n" in out_text


def test_check_intraday_stale_remote_unavailable_no_today_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    tz_cst = ZoneInfo("Asia/Shanghai")
    # 1. evaluate_staleness with remote unavailable (published_report=None) and only prior-day bar
    res = check_intraday_stale.evaluate_staleness(
        "2026-12-11 15:00",
        None,
        now_cst=datetime(2026, 12, 14, 10, 31, tzinfo=tz_cst),
    )
    assert res["should_run"] is False
    assert res["reason"] == "remote_unavailable_no_today_bar"

    # 2. check_intraday_stale end-to-end when remote fails and market returns empty (holiday/weekend)
    monkeypatch.setattr(check_intraday_stale, "load_published_report", lambda **kwargs: None)
    monkeypatch.setattr(check_intraday_stale, "fetch_tencent_m60", lambda **kwargs: [])
    res2 = check_intraday_stale.check_intraday_stale(
        now_cst=datetime(2026, 12, 12, 10, 31, tzinfo=tz_cst),
    )
    assert res2["should_run"] is False
    assert res2["reason"] == "no_market_bar"


def test_filter_closed_intraday_1h_bars_and_cutoff() -> None:
    tz_cst = ZoneInfo("Asia/Shanghai")
    for hh, mm in ((14, 29), (14, 45)):
        cutoff = fetcher.resolve_intraday_1h_cutoff(
            now_cst=datetime(2026, 12, 14, hh, mm, tzinfo=tz_cst),
        )
        assert cutoff == pd.Timestamp("2026-12-14 14:00:00")

    cutoff_slot = fetcher.resolve_intraday_1h_cutoff(
        snapshot_slot="14:00",
        now_cst=datetime(2026, 12, 14, 14, 45, tzinfo=tz_cst),
    )
    assert cutoff_slot == pd.Timestamp("2026-12-14 14:00:00")

    df_1h = _make_1h_df(
        [
            ("2026-12-14 10:30:00", 4.00, 4.05, 3.99, 4.02, 1000.0),
            ("2026-12-14 11:30:00", 4.02, 4.06, 4.01, 4.04, 1100.0),
            ("2026-12-14 14:00:00", 4.04, 4.08, 4.03, 4.06, 1200.0),
            ("2026-12-14 15:00:00", 4.06, 4.09, 4.05, 4.07, 500.0),
        ]
    )
    filtered = fetcher.filter_closed_intraday_1h_bars(df_1h, cutoff_slot)
    assert len(filtered) == 3
    assert filtered["timestamp"].max() == pd.Timestamp("2026-12-14 14:00:00")


def test_fetch_tencent_daily_and_adj_no_false_split_on_intraday_move(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    existing_1d = _make_1d_df(
        [
            ("2026-12-11", 9.90, 10.05, 9.85, 10.00, 5000.0),
            ("2026-12-14", 10.00, 10.02, 9.98, 10.00, 2000.0),
        ]
    )
    new_hfq = _make_1d_df(
        [
            ("2026-12-11", 9.90, 10.05, 9.85, 10.00, 5000.0),
            ("2026-12-14", 10.00, 10.18, 9.98, 10.15, 3500.0),
        ]
    )
    new_bfq = _make_1d_df(
        [
            ("2026-12-11", 3.96, 4.02, 3.94, 4.00, 5000.0),
            ("2026-12-14", 4.00, 4.072, 3.992, 4.06, 3500.0),
        ]
    )

    monkeypatch.setattr(fetcher, "load_ohlcv", lambda *args, **kwargs: existing_1d)
    monkeypatch.setattr(fetcher, "_fetch_tencent_slice", lambda *args, **kwargs: (new_hfq, new_bfq))
    monkeypatch.setattr(fetcher, "_is_backfill_done", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        fetcher,
        "_fetch_tencent_reverse_slices",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not trigger full re-fetch")),
    )

    merged_1d, _ = fetcher._fetch_tencent_daily_and_adj("sh510300", "510300", cache_dir=tmp_path)
    assert len(merged_1d) == 2
    assert merged_1d["close"].iloc[-1] == pytest.approx(10.15)


def test_align_higher_tf_to_1d_weekly_anchors_to_monday() -> None:
    df_1d = _make_1d_df(
        [
            ("2026-12-11", 4.45, 4.50, 4.40, 4.42, 8000.0),  # Friday of previous week
            ("2026-12-14", 4.02, 4.10, 4.00, 4.08, 3000.0),  # Monday of current week
        ]
    )
    res_1w = {
        "zigzag": [
            {"time": "2026-12-14", "type": "high", "price": 4.10},
        ],
    }
    _align_higher_tf_to_1d(res_1w, df_1d, "1w")
    assert res_1w["zigzag"][0]["exact_1d_time"] == "2026-12-14"


def test_tencent_hfq_lagging_backfilled_from_bfq_adj(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    existing_1d = _make_1d_df(
        [
            ("2026-12-10", 1.475, 1.500, 1.470, 1.490, 4000.0),
            ("2026-12-11", 1.490, 1.5125, 1.480, 1.500, 5000.0),
        ],
        symbol="159941",
    )
    new_hfq = _make_1d_df(
        [
            ("2026-12-10", 5.90, 6.00, 5.88, 5.96, 4000.0),
            ("2026-12-11", 5.96, 6.05, 5.92, 6.00, 5000.0),
        ],
        symbol="159941",
    )
    new_bfq = _make_1d_df(
        [
            ("2026-12-10", 1.475, 1.500, 1.470, 1.490, 4000.0),
            ("2026-12-11", 1.490, 1.5125, 1.480, 1.500, 5000.0),
            ("2026-12-14", 1.505, 1.550, 1.500, 1.542, 6200.0),
        ],
        symbol="159941",
    )

    monkeypatch.setattr(fetcher, "load_ohlcv", lambda *args, **kwargs: existing_1d)
    monkeypatch.setattr(fetcher, "_fetch_tencent_slice", lambda *args, **kwargs: (new_hfq, new_bfq))
    monkeypatch.setattr(fetcher, "_is_backfill_done", lambda *args, **kwargs: True)

    merged_1d, adj_series = fetcher._fetch_tencent_daily_and_adj(
        "sz159941", "159941", cache_dir=tmp_path, is_etf=True
    )
    assert merged_1d["timestamp"].iloc[-1] == pd.Timestamp("2026-12-14")
    assert merged_1d["close"].iloc[-1] == pytest.approx(1.542, rel=1e-4)
    assert pd.Timestamp("2026-12-14") in adj_series.index
    assert adj_series.loc[pd.Timestamp("2026-12-14")] == pytest.approx(1.0, rel=1e-4)
    assert adj_series.attrs.get("is_qfq") is True


def test_postclose_1h_fallback_when_1d_lags(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    item = {"id": "159941", "symbol": "159941", "board": "etf", "source": "tencent", "query_symbol": "sz159941"}
    adj = pd.Series([4.0], index=pd.DatetimeIndex(["2026-12-11"]), dtype="float64")
    df_1h = _make_1h_df(
        [
            ("2026-12-14 10:30:00", 6.02, 6.10, 6.00, 6.08, 1000.0),
            ("2026-12-14 15:00:00", 6.08, 6.20, 6.07, 6.168, 2000.0),
        ],
        symbol="159941",
    )

    # Case 1: 1d lags at 12-11 while 1h has 12-14 -> fallback must backfill 12-14
    df_1d_lag = _make_1d_df([("2026-12-11", 5.96, 6.05, 5.92, 6.00, 5000.0)], symbol="159941")
    monkeypatch.setattr(fetcher, "_fetch_tencent_daily_and_adj", lambda *args, **kwargs: (df_1d_lag, adj))
    monkeypatch.setattr(fetcher, "_fetch_tencent_hourly_incremental", lambda *args, **kwargs: df_1h)
    res_lag = fetcher.process_one_item(item, cache_dir=tmp_path, intraday=False)
    assert res_lag["ok"] is True
    assert res_lag["1d_end"] == "2026-12-14"
    saved_1d_lag = fetcher.load_ohlcv("159941", "1d", cache_dir=tmp_path)
    assert saved_1d_lag is not None
    assert saved_1d_lag["close"].iloc[-1] == pytest.approx(6.168)

    # Case 2: 1d already has official 12-14 -> must NOT be overwritten by 1h
    df_1d_fresh = _make_1d_df(
        [
            ("2026-12-11", 5.96, 6.05, 5.92, 6.00, 5000.0),
            ("2026-12-14", 6.02, 6.25, 6.00, 6.22, 9999.0),
        ],
        symbol="159941",
    )
    monkeypatch.setattr(fetcher, "_fetch_tencent_daily_and_adj", lambda *args, **kwargs: (df_1d_fresh, adj))
    res_fresh = fetcher.process_one_item(item, cache_dir=tmp_path, intraday=False)
    assert res_fresh["ok"] is True
    assert res_fresh["1d_end"] == "2026-12-14"
    saved_1d_fresh = fetcher.load_ohlcv("159941", "1d", cache_dir=tmp_path)
    assert saved_1d_fresh is not None
    assert saved_1d_fresh["close"].iloc[-1] == pytest.approx(6.22)


def test_ths_industry_daily_merges_today_js_when_last_js_lags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Case 1: last.js lags at 12-11, today.js has 12-14 -> merge today.js
    def fake_jsonp_lag(url: str, timeout: int = 15, retries: int = 3) -> dict:
        if "today.js" in url:
            return {"bk_881121": {"1": "20261214", "7": "1012", "8": "1035", "9": "1008", "11": "1032", "13": "75000"}}
        return {"data": "20261211,1000,1020,990,1010,100000,500"}

    monkeypatch.setattr(fetcher, "_request_ths_jsonp", fake_jsonp_lag)
    df_lag = fetcher.fetch_ths_industry_daily("881121", "sec_ths881121")
    assert len(df_lag) == 2
    assert df_lag["timestamp"].iloc[-1] == pd.Timestamp("2026-12-14")
    assert df_lag["close"].iloc[-1] == pytest.approx(1032.0)

    # Case 2: last.js already contains 12-14 with amount=123456 -> must NOT be overwritten by today.js
    def fake_jsonp_fresh(url: str, timeout: int = 15, retries: int = 3) -> dict:
        if "today.js" in url:
            return {"bk_881121": {"1": "20261214", "7": "1012", "8": "1035", "9": "1008", "11": "9999", "13": "75000"}}
        return {"data": "20261211,1000,1020,990,1010,100000,500;20261214,1012,1030,1008,1025,60000,123456"}

    monkeypatch.setattr(fetcher, "_request_ths_jsonp", fake_jsonp_fresh)
    df_fresh = fetcher.fetch_ths_industry_daily("881121", "sec_ths881121")
    assert len(df_fresh) == 2
    assert df_fresh["timestamp"].iloc[-1] == pd.Timestamp("2026-12-14")
    assert df_fresh["close"].iloc[-1] == pytest.approx(1025.0)
    assert df_fresh["amount"].iloc[-1] == pytest.approx(123456.0)


def test_ex_dividend_day_159691_proportional_qfq_zero_gap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Reproduce 159691 2026-12-21 ex-dividend day: prev_close=1.125, today=1.118 (-0.62%, not -1.58%)."""
    new_hfq = _make_1d_df(
        [
            ("2026-12-17", 1.132, 1.142, 1.128, 1.140, 4000.0),
            ("2026-12-18", 1.140, 1.155, 1.138, 1.150, 5000.0),
        ],
        symbol="159691",
    )
    new_bfq = _make_1d_df(
        [
            ("2026-12-17", 1.118, 1.128, 1.114, 1.126, 4000.0),
            ("2026-12-18", 1.126, 1.141, 1.124, 1.136, 5000.0),
        ],
        symbol="159691",
    )
    qt_quote = {"now": 1.118, "prev_close": 1.125, "open": 1.124, "quote_date": "2026-12-21"}

    monkeypatch.setattr(fetcher, "_fetch_tencent_reverse_slices", lambda *args, **kwargs: ([new_hfq], [new_bfq]))

    df_1d, qfq_adj = fetcher._fetch_tencent_daily_and_adj(
        "sz159691",
        "159691",
        cache_dir=tmp_path,
        full_history=True,
        qt_quote=qt_quote,
        is_etf=True,
    )
    assert df_1d["close"].iloc[-1] == pytest.approx(1.125, abs=1e-6)
    assert qfq_adj.attrs["hfq_max_date"] == pd.Timestamp("2026-12-18")
    assert qfq_adj.attrs["is_qfq"] is True

    # Old 1h cache (pre-dividend bfq scale) has 12-17 15:00 and 12-18 15:00
    old_1h_cache = _make_1h_df(
        [
            ("2026-12-17 15:00:00", 1.120, 1.128, 1.118, 1.126, 1000.0),
            ("2026-12-18 15:00:00", 1.130, 1.138, 1.128, 1.136, 1200.0),
        ],
        symbol="159691",
    )
    fetcher.save_ohlcv(old_1h_cache, "159691", "1h", cache_dir=tmp_path)

    fake_m60 = {
        "data": {
            "sz159691": {
                "m60": [
                    ["202612181500", "1.130", "1.136", "1.138", "1.128", "1200"],
                    ["202612211030", "1.124", "1.120", "1.126", "1.119", "1500"],
                    ["202612211130", "1.120", "1.118", "1.122", "1.117", "1600"],
                ]
            }
        }
    }
    monkeypatch.setattr(fetcher, "_request_json", lambda *args, **kwargs: fake_m60)

    df_1h = fetcher._fetch_tencent_hourly_incremental(
        "sz159691",
        "159691",
        qfq_adj,
        cache_dir=tmp_path,
    )
    expected_scale = 1.125 / 1.136
    assert df_1h.loc[df_1h["timestamp"] == pd.Timestamp("2026-12-17 15:00:00"), "close"].iloc[0] == pytest.approx(
        1.126 * expected_scale, rel=1e-5
    )
    assert df_1h.loc[df_1h["timestamp"] == pd.Timestamp("2026-12-18 15:00:00"), "close"].iloc[0] == pytest.approx(
        1.125, rel=1e-5
    )
    assert df_1h.loc[df_1h["timestamp"] == pd.Timestamp("2026-12-21 11:30:00"), "close"].iloc[0] == pytest.approx(
        1.118, rel=1e-6
    )

    merged_1d = fetcher.upsert_intraday_daily_snapshot(df_1d, df_1h, "159691")
    assert merged_1d["close"].iloc[-2] == pytest.approx(1.125, abs=1e-6)
    assert merged_1d["close"].iloc[-1] == pytest.approx(1.118, abs=1e-6)
    pct_chg = (merged_1d["close"].iloc[-1] - merged_1d["close"].iloc[-2]) / merged_1d["close"].iloc[-2]
    assert pct_chg == pytest.approx((1.118 - 1.125) / 1.125, abs=1e-4)


def test_proportional_qfq_strictly_positive_deep_history(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """High-dividend old ETF (e.g. 510880) remains strictly > 0 across deep history under proportional QFQ."""
    new_hfq = _make_1d_df(
        [
            ("2010-01-04", 1.00, 1.05, 0.98, 1.02, 10000.0),
            ("2018-01-02", 3.50, 3.60, 3.45, 3.55, 20000.0),
            ("2026-12-18", 9.80, 9.95, 9.75, 9.90, 30000.0),
        ],
        symbol="510880",
    )
    new_bfq = _make_1d_df(
        [
            ("2010-01-04", 2.10, 2.20, 2.05, 2.15, 10000.0),
            ("2018-01-02", 2.80, 2.88, 2.76, 2.84, 20000.0),
            ("2026-12-18", 3.27, 3.32, 3.25, 3.30, 30000.0),
        ],
        symbol="510880",
    )

    monkeypatch.setattr(fetcher, "_fetch_tencent_reverse_slices", lambda *args, **kwargs: ([new_hfq], [new_bfq]))

    df_1d, _ = fetcher._fetch_tencent_daily_and_adj(
        "sh510880",
        "510880",
        cache_dir=tmp_path,
        full_history=True,
        qt_quote=None,
        is_etf=True,
    )
    assert len(df_1d) == 3
    assert (df_1d[["open", "high", "low", "close"]] > 0.0).all().all()
    assert df_1d["close"].iloc[-1] == pytest.approx(3.30, rel=1e-6)
    assert df_1d["close"].iloc[0] == pytest.approx(1.02 * (3.30 / 9.90), rel=1e-6)


def test_ths_industry_daily_incremental_skip_self_heal_and_preserve_on_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify THS daily fetcher skips complete historical years, self-heals incomplete years, and preserves cache on 502."""
    monkeypatch.setattr(fetcher.time, "sleep", lambda *_: None)

    dates_2022 = list(pd.bdate_range("2022-01-04", "2022-12-30"))[:100]
    dates_2023 = list(pd.bdate_range("2023-01-03", "2023-12-29"))[:242]
    dates_2024_full = list(pd.bdate_range("2024-01-02", "2024-12-31"))[:242]
    dates_2024_partial = dates_2024_full[:30]
    cur_year = datetime.now(ZoneInfo("Asia/Shanghai")).year
    dates_cur = list(pd.bdate_range(f"{cur_year}-01-02", periods=10))

    existing_rows: list[tuple[str, float, float, float, float, float]] = []
    for dt in dates_2022 + dates_2023 + dates_2024_partial:
        existing_rows.append((dt.strftime("%Y-%m-%d"), 1000.0, 1010.0, 990.0, 1005.0, 50000.0))
    existing_1d = _make_1d_df(existing_rows, symbol="sec_ths881273")

    def _fmt_data(dts: list[pd.Timestamp], close_val: float) -> str:
        return ";".join(
            f"{dt.strftime('%Y%m%d')},1000,1010,990,{close_val},50000,100000" for dt in dts
        )

    requested_urls: list[str] = []

    def fake_jsonp(url: str, timeout: int = 15, retries: int = 5) -> dict:
        requested_urls.append(url)
        if "last.js" in url:
            return {
                "year": {
                    "2022": 242,
                    "2023": len(dates_2023),
                    "2024": len(dates_2024_full),
                    str(cur_year): len(dates_cur),
                },
                "data": _fmt_data(dates_cur, 1200.0),
            }
        if "/2022.js" in url:
            raise RuntimeError("502 Bad Gateway")
        if "/2024.js" in url:
            return {"data": _fmt_data(dates_2024_full, 1100.0)}
        if f"/{cur_year}.js" in url:
            return {"data": _fmt_data(dates_cur, 1200.0)}
        if "today.js" in url:
            return {}
        raise AssertionError(f"Unexpected URL requested: {url}")

    monkeypatch.setattr(fetcher, "_request_ths_jsonp", fake_jsonp)

    df = fetcher.fetch_ths_industry_daily("881273", "sec_ths881273", existing_1d=existing_1d)

    # 2023 is complete -> skipped
    assert not any("/2023.js" in u for u in requested_urls)
    # 2024 is incomplete -> fetched and self-healed to full 242 bars
    assert any("/2024.js" in u for u in requested_urls)
    assert len(df[df["timestamp"].dt.year == 2024]) == len(dates_2024_full)
    # 2022 hit 502 -> existing 100 cached bars preserved
    assert len(df[df["timestamp"].dt.year == 2022]) == len(dates_2022)
    # 2023 complete cache preserved
    assert len(df[df["timestamp"].dt.year == 2023]) == len(dates_2023)
    # Current year fetched
    assert any(f"/{cur_year}.js" in u for u in requested_urls)
    assert len(df[df["timestamp"].dt.year == cur_year]) == len(dates_cur)


def test_ths_seed_merges_and_skips_redundant_year_fetches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify bundled THS seed fills missing years and skips {latest_year}.js when existing_1d + last.js is continuous."""
    monkeypatch.setattr(fetcher.time, "sleep", lambda *_: None)

    cur_year = datetime.now(ZoneInfo("Asia/Shanghai")).year
    prev_year = cur_year - 1
    dates_prev = list(pd.bdate_range(f"{prev_year}-01-02", f"{prev_year}-12-31"))[:242]
    dates_cur_full = list(pd.bdate_range(f"{cur_year}-01-02", periods=160))
    # Seed covers prev_year completely + cur_year up to bar 100
    seed_dates = dates_prev + dates_cur_full[:100]
    seed_rows = [
        (dt.strftime("%Y-%m-%d"), 1000.0, 1010.0, 990.0, 1005.0, 50000.0)
        for dt in seed_dates
    ]
    seed_df = _make_1d_df(seed_rows, symbol="sec_ths881273")
    other_df = _make_1d_df(
        [(f"{prev_year}-01-02", 500.0, 510.0, 490.0, 505.0, 10000.0)],
        symbol="sec_ths881121",
    )
    seed_path = tmp_path / "ths_sector_seed_1d.parquet"
    pd.concat([seed_df, other_df], ignore_index=True).to_parquet(seed_path, index=False, compression="zstd")

    monkeypatch.setattr(fetcher, "DEFAULT_THS_SEED_PATH", seed_path)
    fetcher._THS_SEED_CACHE.pop(seed_path.resolve(), None)

    # Local cache only has a few recent bars (e.g. bar 100..110 with updated close=1050)
    cache_dir = tmp_path / "cache"
    local_existing = _make_1d_df(
        [
            (dt.strftime("%Y-%m-%d"), 1040.0, 1060.0, 1030.0, 1050.0, 60000.0)
            for dt in dates_cur_full[95:110]
        ],
        symbol="sec_ths881273",
    )
    fetcher.save_ohlcv(local_existing, "sec_ths881273", "1d", cache_dir=cache_dir)

    def _fmt_data(dts: list[pd.Timestamp], close_val: float) -> str:
        return ";".join(
            f"{dt.strftime('%Y%m%d')},1000,1010,990,{close_val},50000,100000" for dt in dts
        )

    requested_urls: list[str] = []

    def fake_jsonp(url: str, timeout: int = 15, retries: int = 5) -> dict:
        requested_urls.append(url)
        if "last.js" in url:
            return {
                "year": {
                    str(prev_year): len(dates_prev),
                    str(cur_year): len(dates_cur_full),
                },
                # last.js covers recent ~140 bars (bar 20..160), overlapping seed+existing
                "data": _fmt_data(dates_cur_full[20:], 1200.0),
            }
        if "today.js" in url:
            return {}
        raise AssertionError(f"Redundant yearly URL requested: {url}")

    monkeypatch.setattr(fetcher, "_request_ths_jsonp", fake_jsonp)

    res = fetcher.process_one_item(
        {"id": "sec_ths881273", "symbol": "sec_ths881273", "code": "881273", "source": "ths", "board": "sector"},
        start_date="1990-01-01",
        cache_dir=cache_dir,
        hourly_bars=320,
        timeout=15,
        retries=2,
        full_history=False,
        intraday=False,
    )
    assert res["error"] is None
    assert not any(f"/{prev_year}.js" in u for u in requested_urls)
    assert not any(f"/{cur_year}.js" in u for u in requested_urls)

    saved_1d = fetcher.load_ohlcv("sec_ths881273", "1d", cache_dir=cache_dir)
    assert saved_1d is not None
    assert len(saved_1d) == len(dates_prev) + len(dates_cur_full)
    # Existing local cache bar (bar 95) preserved over seed before last.js, and last.js updates bar 159
    assert saved_1d["close"].iloc[-1] == pytest.approx(1200.0)




