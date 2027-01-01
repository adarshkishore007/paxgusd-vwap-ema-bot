"""
1-Year (or max available history) backtest engine for the dashboard.
Uses the exact indicator and filter logic from strategy.py.
"""

import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List

from strategy import BAR_SECONDS, FILTERS, IST, ema_series, is_time_blocked, session_vwap_series

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
PUBLIC_API = "https://api.india.delta.exchange/v2/history/candles"
CACHE_TTL_SEC = 3600


def _fmt_short(ts: int) -> str:
    dt_u = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    dt_i = dt_u.astimezone(IST)
    return f"{dt_u.strftime('%Y-%m-%d %H:%M UTC')} ({dt_i.strftime('%H:%M IST')})"


def fetch_1y_candles(symbol: str = "PAXGUSD", days: int = 365) -> List[Dict]:
    os.makedirs(DATA_DIR, exist_ok=True)
    cache_path = os.path.join(DATA_DIR, f"bt_cache_{symbol.upper()}.json")
    now_ts = int(time.time())
    if os.path.exists(cache_path):
        age = now_ts - os.path.getmtime(cache_path)
        if age < CACHE_TTL_SEC:
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                if isinstance(cached, list) and len(cached) > 100:
                    return cached
            except Exception:
                pass

    end_ts = (now_ts // BAR_SECONDS) * BAR_SECONDS
    start_ts = end_ts - days * 86400
    chunk_sec = 10 * 86400
    by_time: Dict[int, Dict] = {}
    cur = start_ts
    while cur < end_ts:
        nxt = min(cur + chunk_sec, end_ts)
        url = f"{PUBLIC_API}?resolution=15m&symbol={symbol.upper()}&start={cur}&end={nxt}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        for _ in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode())
                for c in data.get("result", []):
                    t = int(c["time"])
                    if t < end_ts:
                        by_time[t] = {
                            "time": t,
                            "open": float(c["open"]),
                            "high": float(c["high"]),
                            "low": float(c["low"]),
                            "close": float(c["close"]),
                            "volume": float(c.get("volume", 0.0)),
                        }
                break
            except Exception:
                time.sleep(0.4)
        cur = nxt

    candles = [by_time[t] for t in sorted(by_time.keys())]
    if candles:
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(candles, f)
        except Exception:
            pass
    return candles


def run_1y_backtest(
    symbol: str = "PAXGUSD",
    filter_name: str = "no_wknd_consistent_bad",
    ema_period: int = 21,
    fee_per_side: float = 0.0005,
    days: int = 365,
) -> Dict:
    candles = fetch_1y_candles(symbol=symbol, days=days)
    if len(candles) < ema_period + 5:
        return {"ok": False, "error": f"Insufficient candle data for {symbol} ({len(candles)} bars)."}

    closes = [c["close"] for c in candles]
    e_series = ema_series(closes, ema_period)
    v_series = session_vwap_series(candles)

    pos_side = None
    entry_price = 0.0
    entry_time = 0
    trades: List[Dict] = []

    eq_net = 1.0
    eq_gross = 1.0
    peak_net = 1.0
    max_dd_net = 0.0
    peak_gross = 1.0
    max_dd_gross = 0.0

    for i in range(ema_period + 1, len(candles) - 1):
        if e_series[i - 1] is None or v_series[i - 1] is None:
            continue
        prev_diff = e_series[i - 1] - v_series[i - 1]
        curr_diff = e_series[i] - v_series[i]
        sig = None
        if prev_diff <= 0 and curr_diff > 0:
            sig = "LONG"
        elif prev_diff >= 0 and curr_diff < 0:
            sig = "SHORT"
        if not sig:
            continue

        fill_bar = candles[i + 1]
        fill_ts = fill_bar["time"]
        fill_price = fill_bar["open"]

        blocked, _ = is_time_blocked(fill_ts, filter_name)
        if blocked:
            continue
        if sig == pos_side:
            continue

        if pos_side is not None:
            gross_r = (fill_price - entry_price) / entry_price if pos_side == "LONG" else (entry_price - fill_price) / entry_price
            net_r = gross_r - 2.0 * fee_per_side
            eq_gross *= (1.0 + gross_r)
            eq_net *= (1.0 + net_r)
            peak_gross = max(peak_gross, eq_gross)
            peak_net = max(peak_net, eq_net)
            max_dd_gross = max(max_dd_gross, (peak_gross - eq_gross) / peak_gross)
            max_dd_net = max(max_dd_net, (peak_net - eq_net) / peak_net)
            trades.append({
                "num": len(trades) + 1,
                "side": pos_side,
                "entry_time": entry_time,
                "entry_label": _fmt_short(entry_time),
                "entry_price": round(entry_price, 2),
                "exit_time": fill_ts,
                "exit_label": _fmt_short(fill_ts),
                "exit_price": round(fill_price, 2),
                "gross_pct": round(gross_r * 100.0, 3),
                "net_pct": round(net_r * 100.0, 3),
                "cum_net_pct": round((eq_net - 1.0) * 100.0, 2),
                "open": False,
            })

        pos_side = sig
        entry_price = fill_price
        entry_time = fill_ts

    if pos_side is not None:
        last_bar = candles[-1]
        fill_price = last_bar["close"]
        gross_r = (fill_price - entry_price) / entry_price if pos_side == "LONG" else (entry_price - fill_price) / entry_price
        net_r = gross_r - 2.0 * fee_per_side
        eq_gross *= (1.0 + gross_r)
        eq_net *= (1.0 + net_r)
        peak_gross = max(peak_gross, eq_gross)
        peak_net = max(peak_net, eq_net)
        max_dd_gross = max(max_dd_gross, (peak_gross - eq_gross) / peak_gross)
        max_dd_net = max(max_dd_net, (peak_net - eq_net) / peak_net)
        trades.append({
            "num": len(trades) + 1,
            "side": pos_side,
            "entry_time": entry_time,
            "entry_label": _fmt_short(entry_time),
            "entry_price": round(entry_price, 2),
            "exit_time": last_bar["time"],
            "exit_label": _fmt_short(last_bar["time"]) + " (Open)",
            "exit_price": round(fill_price, 2),
            "gross_pct": round(gross_r * 100.0, 3),
            "net_pct": round(net_r * 100.0, 3),
            "cum_net_pct": round((eq_net - 1.0) * 100.0, 2),
            "open": True,
        })

    n = len(trades)
    wins_net = [t for t in trades if t["net_pct"] > 0]
    wins_gross = [t for t in trades if t["gross_pct"] > 0]
    gw_net = sum(t["net_pct"] for t in wins_net)
    gl_net = abs(sum(t["net_pct"] for t in trades if t["net_pct"] <= 0))
    pf_net = (gw_net / gl_net) if gl_net > 0 else 0.0
    gw_gross = sum(t["gross_pct"] for t in wins_gross)
    gl_gross = abs(sum(t["gross_pct"] for t in trades if t["gross_pct"] <= 0))
    pf_gross = (gw_gross / gl_gross) if gl_gross > 0 else 0.0

    bnh = (candles[-1]["close"] - candles[0]["open"]) / candles[0]["open"] * 100.0
    finfo = FILTERS.get(filter_name, FILTERS["no_wknd_consistent_bad"])

    return {
        "ok": True,
        "symbol": symbol.upper(),
        "filter_name": filter_name,
        "filter_label": finfo["label"],
        "ema_period": ema_period,
        "bars": len(candles),
        "start_label": _fmt_short(candles[0]["time"]),
        "end_label": _fmt_short(candles[-1]["time"]),
        "start_price": round(candles[0]["open"], 2),
        "end_price": round(candles[-1]["close"], 2),
        "buy_hold_pct": round(bnh, 2),
        "fee_rt_pct": round(2.0 * fee_per_side * 100.0, 3),
        "summary": {
            "total_trades": n,
            "win_rate_net_pct": round((len(wins_net) / n * 100.0) if n else 0.0, 1),
            "win_rate_gross_pct": round((len(wins_gross) / n * 100.0) if n else 0.0, 1),
            "pf_net": round(pf_net, 2),
            "pf_gross": round(pf_gross, 2),
            "gross_return_pct": round((eq_gross - 1.0) * 100.0, 2),
            "net_return_pct": round((eq_net - 1.0) * 100.0, 2),
            "max_dd_gross_pct": round(max_dd_gross * 100.0, 2),
            "max_dd_net_pct": round(max_dd_net * 100.0, 2),
            "avg_net_pct": round(sum(t["net_pct"] for t in trades) / n, 3) if n else 0.0,
        },
        "trades": trades,
    }
