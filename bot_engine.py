"""
Background trading engine for the PAXGUSD 15m Session VWAP x 21 EMA Bot.
Evaluates closed 15m candles and executes orders safely.
"""

import threading
import time
from typing import Any, Dict, Optional

from config_store import ConfigStore
from delta_client import DeltaClient, ENV_URLS
from strategy import analyze_candles


class BotEngine:
    def __init__(self, store: ConfigStore):
        self.store = store
        self._lock = threading.RLock()
        self._state = "STOPPED"  # STOPPED | RUNNING | PAUSED
        self._stop_evt = threading.Event()
        self._client: Optional[DeltaClient] = None
        self._last_sync_ts: Optional[int] = None
        self._last_error: Optional[str] = None
        self._ticker: Dict[str, Any] = {}
        self._analysis: Dict[str, Any] = {}
        self._account: Dict[str, Any] = {
            "balance_usd": None,
            "equity_usd": None,
            "margin_used": None,
            "user_id": None,
            "position_size": 0,
            "position_entry": None,
            "unrealized_pnl": None,
            "open_orders_count": 0,
            "leverage": None,
        }
        self._conn: Dict[str, Any] = {}
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _get_client(self) -> DeltaClient:
        with self._lock:
            cfg = self.store.get_raw()
            env = cfg["env"]
            creds = cfg["credentials"][env]
            if (
                self._client is None
                or self._client.env != env
                or self._client.api_key != creds["api_key"]
                or self._client.api_secret != creds["api_secret"]
            ):
                self._client = DeltaClient(env=env, api_key=creds["api_key"], api_secret=creds["api_secret"])
            return self._client

    def reset_client(self) -> None:
        with self._lock:
            self._client = None

    def _loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                allow_exec = (self._state == "RUNNING")
                self.refresh_once(allow_execute=allow_exec)
            except Exception as e:
                with self._lock:
                    self._last_error = str(e)
            self._stop_evt.wait(15.0)

    def shutdown(self) -> None:
        self._stop_evt.set()

    def start(self) -> Dict[str, Any]:
        cfg = self.store.get_raw()
        env = cfg["env"]
        if env == "india_prod" and not cfg.get("live_trading_unlocked"):
            return {"ok": False, "error": "Unlock Live Real-Funds Trading in settings before starting on Live."}
        client = self._get_client()
        if not client.has_credentials():
            return {"ok": False, "error": f"No API credentials saved for {env}."}
        with self._lock:
            prev = self._state
            self._state = "RUNNING"
        self.store.log_event(
            "info", "control",
            f"Bot started ({prev} → RUNNING) on {cfg['symbol']} · {cfg['lots']} lot(s) · {ENV_URLS[env]['label']}",
        )
        return {"ok": True, "state": self._state}

    def pause(self) -> Dict[str, Any]:
        with self._lock:
            prev = self._state
            self._state = "PAUSED"
        self.store.log_event("info", "control", f"Bot paused ({prev} → PAUSED).")
        return {"ok": True, "state": self._state}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            prev = self._state
            self._state = "STOPPED"
        self.store.log_event("info", "control", f"Bot stopped ({prev} → STOPPED). Open positions are NOT closed.")
        return {"ok": True, "state": self._state}

    def test_connection(self, env: Optional[str] = None) -> Dict[str, Any]:
        cfg = self.store.get_raw()
        use_env = env if env in ("india_testnet", "india_prod") else cfg["env"]
        creds = cfg["credentials"][use_env]
        c = DeltaClient(env=use_env, api_key=creds["api_key"], api_secret=creds["api_secret"])
        res = c.check_connection(symbol=cfg["symbol"])
        if use_env == cfg["env"]:
            with self._lock:
                self._conn = res
        return res

    def refresh_once(self, allow_execute: bool = False) -> None:
        cfg = self.store.get_raw()
        sym = cfg["symbol"]
        client = self._get_client()
        now_ts = int(time.time())

        # Market data
        ticker = client.get_ticker(sym)
        candles = client.get_candles(sym, resolution="15m", days_back=4)
        analysis = analyze_candles(
            candles,
            now_ts=now_ts,
            filter_name=cfg["filter_name"],
            ema_period=int(cfg["ema_period"]),
            chart_bars=96,
        )

        # Account data (best-effort)
        account = dict(self._account)
        if client.has_credentials():
            try:
                bal = client.get_wallet_balances()
                rows = bal.get("result") or []
                usd = next((r for r in rows if r.get("asset_symbol") in ("USD", "USDT")), rows[0] if rows else None)
                if usd:
                    avail = float(usd.get("available_balance", 0.0) or 0.0)
                    total = float(usd.get("balance", 0.0) or 0.0)
                    account["balance_usd"] = avail
                    account["equity_usd"] = total
                    account["margin_used"] = max(0.0, total - avail)
                    account["user_id"] = usd.get("user_id")
                prod = client.get_product(sym)
                pid = prod.get("id")
                if pid:
                    positions = client.get_positions(product_id=pid)
                    pos = next((p for p in positions if int(p.get("product_id", 0)) == int(pid)), None)
                    if pos:
                        account["position_size"] = int(pos.get("size", 0) or 0)
                        account["position_entry"] = float(pos["entry_price"]) if pos.get("entry_price") else None
                        account["unrealized_pnl"] = float(pos.get("unrealized_pnl", 0.0) or 0.0)
                    else:
                        account["position_size"] = 0
                        account["position_entry"] = None
                        account["unrealized_pnl"] = 0.0
                    orders = client.get_open_orders(product_id=pid)
                    account["open_orders_count"] = len(orders)
                    try:
                        lev = client.get_product_leverage(pid)
                        account["leverage"] = lev.get("leverage")
                    except Exception:
                        pass
            except Exception as e:
                with self._lock:
                    self._last_error = str(e)

        with self._lock:
            self._ticker = ticker
            self._analysis = analysis
            self._account = account
            self._last_sync_ts = now_ts
            self._last_error = None

        if allow_execute and analysis.get("ok"):
            self._maybe_execute_signal(cfg, client, analysis, account)

    def _maybe_execute_signal(self, cfg: Dict, client: DeltaClient, analysis: Dict, account: Dict) -> None:
        cross = analysis.get("latest_crossover")
        if not cross:
            return
        sig_bar_ts = cross["signal_bar_time"]
        if cfg.get("last_acted_signal_bar_time") == sig_bar_ts:
            return
        if cross.get("blocked"):
            if cfg.get("exit_on_blocked") and account.get("position_size", 0) != 0:
                ok, msg, order = client.close_position_market(cfg["symbol"])
                if ok:
                    self.store.log_event("trade", "close_position", f"[BLOCKED EXIT] {msg}", order)
            self.store.update_settings({"last_acted_signal_bar_time": sig_bar_ts})
            return

        if cfg["env"] == "india_prod" and not cfg.get("live_trading_unlocked"):
            return

        lots = int(cfg["lots"])
        cur_pos = int(account.get("position_size", 0) or 0)
        target = lots if cross["signal"] == "LONG" else -lots
        delta = target - cur_pos
        if delta == 0:
            self.store.update_settings({"last_acted_signal_bar_time": sig_bar_ts})
            return

        prod = client.get_product(cfg["symbol"])
        pid = prod.get("id")
        if not pid:
            return
        side = "buy" if delta > 0 else "sell"
        qty = abs(delta)
        tag = "LIVE" if cfg["env"] == "india_prod" else "DEMO"
        try:
            order = client.place_order(
                product_id=pid,
                size=qty,
                side=side,
                order_type="market_order",
                client_order_id=f"sig-{sig_bar_ts}",
            )
            self.store.update_settings({"last_acted_signal_bar_time": sig_bar_ts})
            self.store.log_event(
                "trade", "signal_trade",
                f"[{tag}] Signal {cross['signal']} on {cfg['symbol']}: {side.upper()} {qty} lot(s) (pos {cur_pos} → {target})",
                {"cross": cross, "order": order},
            )
        except Exception as e:
            self.store.log_event("error", "signal_error", f"[{tag}] Signal order failed: {e}")

    def place_manual_order(
        self,
        side: str,
        size: int,
        order_type: str = "market_order",
        limit_price: Optional[float] = None,
        reduce_only: bool = False,
        confirm_live: bool = False,
    ) -> Dict[str, Any]:
        cfg = self.store.get_raw()
        if cfg["env"] == "india_prod" and (not cfg.get("live_trading_unlocked") or not confirm_live):
            return {"ok": False, "error": "Live trading is locked. Unlock and confirm first."}
        client = self._get_client()
        try:
            prod = client.get_product(cfg["symbol"])
            pid = prod.get("id")
            order = client.place_order(
                product_id=pid,
                size=size,
                side=side,
                order_type=order_type,
                limit_price=limit_price,
                reduce_only=reduce_only,
                client_order_id=f"ui-{int(time.time())}",
            )
            tag = "LIVE" if cfg["env"] == "india_prod" else "DEMO"
            self.store.log_event(
                "trade", "manual_order",
                f"[{tag}] Manual {side.upper()} {size} {cfg['symbol']} ({order_type}) submitted",
                order,
            )
            self.refresh_once(allow_execute=False)
            return {"ok": True, "order": order}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def close_position(self, confirm_live: bool = False) -> Dict[str, Any]:
        cfg = self.store.get_raw()
        if cfg["env"] == "india_prod" and not confirm_live:
            return {"ok": False, "error": "Please confirm closing the live position."}
        client = self._get_client()
        try:
            ok, msg, order = client.close_position_market(cfg["symbol"])
            if ok:
                self.store.log_event("trade", "close_position", msg, order)
                self.refresh_once(allow_execute=False)
            return {"ok": ok, "message": msg, "order": order}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def cancel_all_orders(self) -> Dict[str, Any]:
        cfg = self.store.get_raw()
        client = self._get_client()
        try:
            prod = client.get_product(cfg["symbol"])
            res = client.cancel_all_orders(product_id=prod.get("id"))
            self.store.log_event("info", "cancel_orders", f"Cancelled all open orders on {cfg['symbol']}.", res)
            self.refresh_once(allow_execute=False)
            return {"ok": True, "result": res}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_leverage(self, leverage: int, confirm_live: bool = False) -> Dict[str, Any]:
        cfg = self.store.get_raw()
        if cfg["env"] == "india_prod" and not confirm_live:
            return {"ok": False, "error": "Please confirm changing live leverage."}
        client = self._get_client()
        try:
            prod = client.get_product(cfg["symbol"])
            res = client.set_product_leverage(prod.get("id"), leverage)
            self.store.log_event("info", "leverage", f"Updated {cfg['symbol']} leverage to {leverage}x.", res)
            self.refresh_once(allow_execute=False)
            return {"ok": True, "result": res}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "config": self.store.get_public_view(),
                "connection": self._conn,
                "ticker": self._ticker,
                "account": self._account,
                "analysis": self._analysis,
                "last_sync_ts": self._last_sync_ts,
                "last_error": self._last_error,
                "events": self.store.get_events(limit=60),
            }
