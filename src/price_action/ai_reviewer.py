"""Optional rate-limited AI review module for Top-N ranked ETFs (disabled by default)."""

from __future__ import annotations

import logging
import os
from typing import Any

import requests

logger = logging.getLogger(__name__)


def review_top_symbols(
    ranked_results: list[dict[str, Any]],
    settings: dict[str, Any],
) -> list[dict[str, Any]]:
    """Optionally attach AI structural review notes to top ranked ETFs.

    Strictly respects ``ai_review.enabled`` and ``ai_review.max_ai_calls_per_day`` (default 25).
    When disabled or API key is unconfigured, silently skips without error.
    """
    ai_cfg = settings.get("ai_review", {})
    if not bool(ai_cfg.get("enabled", False)):
        return ranked_results

    api_key_env = str(ai_cfg.get("api_key_env", "ETF_RADAR_AI_API_KEY"))
    api_key = os.environ.get(api_key_env, "").strip()
    if not api_key:
        logger.info("AI review enabled in settings, but %s is not set; skipping.", api_key_env)
        return ranked_results

    max_calls = max(0, int(ai_cfg.get("max_ai_calls_per_day", 25)))
    if max_calls == 0:
        return ranked_results

    model = str(ai_cfg.get("model", "gpt-4o-mini"))
    base_url = str(ai_cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
    endpoint = f"{base_url}/chat/completions"

    session = requests.Session()
    session.trust_env = False

    calls_made = 0
    for item in ranked_results[:max_calls]:
        if calls_made >= max_calls:
            break
        near_desc = ", ".join(
            f"[{lv['timeframe']}]{lv['label']}@{lv['price_ref']}({lv['interaction_label']})"
            for lv in item.get("near_levels", [])[:6]
        )
        prompt = (
            f"标的：{item.get('symbol')} {item.get('name')}，最新收盘价：{item.get('latest_close')}，"
            f"多周期共振总分：{item.get('total_score')}（1w={item['scores']['1w']},1d={item['scores']['1d']},1h={item['scores']['1h']}），"
            f"主交互：{item.get('primary_interaction_label')}。近价关键位：{near_desc or '无'}。"
            "请用不超过80字简述当前结构位置与关键观察点。"
        )
        try:
            resp = session.post(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2,
                    "max_tokens": 160,
                },
                timeout=15,
            )
            calls_made += 1
            if resp.status_code == 200:
                data = resp.json()
                text = data["choices"][0]["message"]["content"].strip()
                item["ai_review"] = text
        except Exception as exc:  # noqa: BLE001
            logger.warning("AI review skipped for %s due to error: %s", item.get("symbol"), exc)

    return ranked_results
