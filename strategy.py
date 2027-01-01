"""
15m Session VWAP (00:00 UTC reset) x 21 EMA crossover strategy.
Default filter: No Weekends + Consistent Bad Hours (01-03, 16-17, 22-00 UTC).
"""

from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))
BAR_SECONDS = 900  # 15m

FILTERS: Dict[str, Dict] = {
    "no_wknd_consistent_bad": {
        "label": "No Weekends + Consistent Bad (01–03, 16–17, 22–00 UTC)",
        "short_label": "No Wknd + ConsBad",
        "skip_weekends": True,
        "blocked_hours_utc": [1, 2, 16, 22, 23],
    },
    "no_wknd_no_ny": {
        "label": "No Weekends + No NY (16–21 UTC / 21:30–02:30 IST)",
        "short_label": "No Wknd + No NY",
        "skip_weekends": True,
        "blocked_hours_utc": [16, 17, 18, 19, 20],
    },
    "weekday_only": {
        "label": "Weekday Only (No Sat–Sun UTC)",
        "short_label": "Weekday Only",
        "skip_weekends": True,
        "blocked_hours_utc": [],
    },
    "baseline": {
        "label": "Baseline 24/7 (No Time Filter)",
        "short_label": "24/7 Baseline",
        "skip_weekends": False,
        "blocked_hours_utc": [],
    },
}


def ema_series(values: List[float], period: int = 21) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1)
    sma = sum(values[:period]) / period
    out[period - 1] = sma
    prev = sma
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1.0 - k)
        out[i] = prev
    return out


def session_vwap_series(candles: List[Dict]) -> List[Optional[float]]:
    """Daily 00:00 UTC reset Session VWAP using typical price * volume."""
    out: List[Optional[float]] = [None] * len(candles)
    cur_key = None
    cum_pv = 0.0
    cum_v = 0.0

    for i, c in enumerate(candles):
        dt = datetime.fromtimestamp(int(c["time"]), tz=timezone.utc)
        key = (dt.year, dt.month, dt.day)
        if key != cur_key:
            cur_key = key
            cum_pv = 0.0
            cum_v = 0.0

        tp = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
        vol = float(c.get("volume", 0.0))
        if vol > 0:
            cum_pv += tp * vol
            cum_v += vol
            vwap = cum_pv / cum_v
        else:
            vwap = (cum_pv / cum_v) if cum_v > 0 else tp
        out[i] = vwap

    return out


def is_time_blocked(ts: int, filter_name: str) -> Tuple[bool, str]:
    cfg = FILTERS.get(filter_name, FILTERS["no_wknd_consistent_bad"])
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    if cfg["skip_weekends"] and dt.weekday() >= 5:
        return True, f"Weekend ({dt.strftime('%a UTC')})"
    if dt.hour in cfg["blocked_hours_utc"]:
        return True, f"Blocked hour ({dt.hour:02d}:00–{(dt.hour + 1) % 24:02d}:00 UTC)"
    return False, "Allowed"


def format_ts(ts: Optional[int]) -> Optional[str]:
    if ts is None:
        return None
    dt_u = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    dt_i = dt_u.astimezone(IST)
    return f"{dt_u.strftime('%Y-%m-%d %H:%M UTC')} ({dt_i.strftime('%H:%M IST')})"


def analyze_candles(
    raw_candles: List[Dict],
    now_ts: int,
    filter_name: str = "no_wknd_consistent_bad",
    ema_period: int = 21,
    chart_bars: int = 96,
) -> Dict:
    by_time: Dict[int, Dict] = {}
    for r in raw_candles:
        t = int(r["time"])
        by_time[t] = {
            "time": t,
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r.get("volume", 0.0)),
        }

    candles = [by_time[t] for t in sorted(by_time.keys())]
    closed = [c for c in candles if c["time"] + BAR_SECONDS <= now_ts]
    forming = next((c for c in reversed(candles) if c["time"] + BAR_SECONDS > now_ts), None)

    if len(closed) < ema_period + 3:
        return {
            "ok": False,
            "error": f"Insufficient closed candles ({len(closed)}; need at least {ema_period + 3})",
        }

    closes = [c["close"] for c in closed]
    e_series = ema_series(closes, ema_period)
    v_series = session_vwap_series(closed)

    crossovers: List[Dict] = []
    for i in range(ema_period + 1, len(closed)):
        if e_series[i - 1] is None or v_series[i - 1] is None:
            continue
        prev_diff = e_series[i - 1] - v_series[i - 1]
        curr_diff = e_series[i] - v_series[i]
        sig = None
        if prev_diff <= 0 and curr_diff > 0:
            sig = "LONG"
        elif prev_diff >= 0 and curr_diff < 0:
            sig = "SHORT"

        if sig:
            fill_ts = closed[i + 1]["time"] if (i + 1) < len(closed) else (
                forming["time"] if forming else closed[i]["time"] + BAR_SECONDS
            )
            fill_price = closed[i + 1]["open"] if (i + 1) < len(closed) else (
                forming["open"] if forming else closed[i]["close"]
            )
            blocked, reason = is_time_blocked(fill_ts, filter_name)
            crossovers.append({
                "signal": sig,
                "signal_bar_time": closed[i]["time"],
                "signal_bar_label": format_ts(closed[i]["time"]),
                "fill_bar_time": fill_ts,
                "fill_bar_label": format_ts(fill_ts),
                "fill_price": round(fill_price, 4),
                "ema": round(e_series[i], 4),
                "vwap": round(v_series[i], 4),
                "diff": round(curr_diff, 4),
                "blocked": blocked,
                "filter_reason": reason,
            })

    last_bar = closed[-1]
    latest_cross = crossovers[-1] if (crossovers and crossovers[-1]["signal_bar_time"] == last_bar["time"]) else None

    implied_side = None
    implied_entry_price = None
    implied_entry_time = None
    for x in crossovers:
        if not x["blocked"] and x["signal"] != implied_side:
            implied_side = x["signal"]
            implied_entry_price = x["fill_price"]
            implied_entry_time = x["fill_bar_time"]

    now_blocked, now_reason = is_time_blocked(now_ts, filter_name)
    last_ema = e_series[-1]
    last_vwap = v_series[-1]
    last_diff = last_ema - last_vwap

    start_idx = max(0, len(closed) - chart_bars)
    cross_by_time = {x["signal_bar_time"]: x for x in crossovers}
    chart_points = []
    for i in range(start_idx, len(closed)):
        c = closed[i]
        cx = cross_by_time.get(c["time"])
        chart_points.append({
            "time": c["time"],
            "open": c["open"],
            "high": c["high"],
            "low": c["low"],
            "close": c["close"],
            "ema21": round(e_series[i], 4) if e_series[i] is not None else None,
            "vwap": round(v_series[i], 4) if v_series[i] is not None else None,
            "signal": cx["signal"] if cx else None,
            "signal_blocked": cx["blocked"] if cx else None,
        })

    forming_info = None
    if forming:
        all_bars = closed + [forming]
        f_ema = ema_series([b["close"] for b in all_bars], ema_period)[-1]
        f_vwap = session_vwap_series(all_bars)[-1]
        forming_info = {
            "time": forming["time"],
            "label": format_ts(forming["time"]),
            "open": forming["open"],
            "high": forming["high"],
            "low": forming["low"],
            "close": forming["close"],
            "ema21": round(f_ema, 4) if f_ema is not None else None,
            "vwap": round(f_vwap, 4) if f_vwap is not None else None,
            "diff": round(f_ema - f_vwap, 4) if (f_ema is not None and f_vwap is not None) else None,
        }

    next_bar_close_ts = last_bar["time"] + 2 * BAR_SECONDS
    finfo = FILTERS.get(filter_name, FILTERS["no_wknd_consistent_bad"])

    return {
        "ok": True,
        "closed_bar_count": len(closed),
        "last_closed_bar": {
            "time": last_bar["time"],
            "label": format_ts(last_bar["time"]),
            "open": last_bar["open"],
            "high": last_bar["high"],
            "low": last_bar["low"],
            "close": last_bar["close"],
            "volume": last_bar["volume"],
        },
        "forming_bar": forming_info,
        "ema21": round(last_ema, 4),
        "vwap": round(last_vwap, 4),
        "diff": round(last_diff, 4),
        "bias": "BULLISH" if last_diff > 0 else "BEARISH",
        "latest_crossover": latest_cross,
        "recent_crossovers": list(reversed(crossovers[-8:])),
        "implied_state": {
            "side": implied_side,
            "entry_price": implied_entry_price,
            "entry_time": implied_entry_time,
            "entry_label": format_ts(implied_entry_time),
        },
        "filter": {
            "name": filter_name,
            "label": finfo["label"],
            "short_label": finfo["short_label"],
            "blocked_now": now_blocked,
            "reason": now_reason,
        },
        "next_close_ts": next_bar_close_ts,
        "chart": chart_points,
    }
