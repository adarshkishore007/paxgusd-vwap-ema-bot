#!/usr/bin/env python3
"""
Web Dashboard & API server for the PAXGUSD 15m Session VWAP x 21 EMA Bot.
Pure Python stdlib — no pip dependencies required.
"""

import base64
import hmac
import json
import os
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from backtest import run_1y_backtest
from bot_engine import BotEngine
from config_store import ConfigStore

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_INDEX = os.path.join(BASE_DIR, "static", "index.html")


def load_dotenv(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            ln = line.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


load_dotenv(os.path.join(BASE_DIR, ".env"))

HOST = os.getenv("BOT_HOST", "127.0.0.1")
PORT = int(os.getenv("BOT_PORT", "8080"))
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")

store = ConfigStore()
engine = BotEngine(store)


def _check_auth(headers) -> bool:
    if not DASHBOARD_PASSWORD:
        return True
    auth = headers.get("Authorization", "")
    if not auth.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(auth[6:]).decode("utf-8")
        user, pwd = decoded.split(":", 1)
        return hmac.compare_digest(user, DASHBOARD_USER) and hmac.compare_digest(pwd, DASHBOARD_PASSWORD)
    except Exception:
        return False


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        if args and str(args[1]).startswith(("4", "5")):
            sys.stderr.write(f"[http] {self.address_string()} - {fmt % args}\n")

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_unauthorized(self) -> None:
        body = b"Authentication required"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Delta PAXGUSD Bot"')
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        if length > 65536:
            raise ValueError("Payload too large")
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def do_GET(self) -> None:
        if not _check_auth(self.headers):
            self._send_unauthorized()
            return
        path = urlparse(self.path).path

        if path in ("/", "/index.html"):
            try:
                with open(STATIC_INDEX, "rb") as f:
                    html = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            except FileNotFoundError:
                self._send_json(404, {"error": "Dashboard UI missing"})
            return

        if path == "/api/health":
            self._send_json(200, {"ok": True, "state": engine.get_status()["state"]})
            return

        if path == "/api/status":
            status = engine.get_status()
            status["auth_enabled"] = bool(DASHBOARD_PASSWORD)
            self._send_json(200, status)
            return

        if path == "/api/trades":
            events = store.get_events(limit=500)
            trades = []
            total_pnl = 0.0
            total_fees = 0.0
            for ev in events:
                if ev.get("kind") not in ("signal_trade", "manual_order", "close_position"):
                    continue
                det = ev.get("details") or {}
                order = det.get("order") if isinstance(det.get("order"), dict) else det
                if not isinstance(order, dict):
                    order = {}
                meta = order.get("meta_data") if isinstance(order.get("meta_data"), dict) else {}
                try:
                    pnl = float(meta.get("pnl") or 0.0)
                except Exception:
                    pnl = 0.0
                try:
                    fee = float(order.get("paid_commission") or 0.0)
                except Exception:
                    fee = 0.0
                total_pnl += pnl
                total_fees += fee
                trades.append({
                    "ts": ev.get("ts"),
                    "kind": ev.get("kind"),
                    "symbol": order.get("product_symbol") or "",
                    "side": (order.get("side") or "").upper(),
                    "size": order.get("size"),
                    "price": order.get("average_fill_price") or order.get("limit_price"),
                    "order_type": order.get("order_type") or "",
                    "pnl": round(pnl, 6),
                    "fee": round(fee, 6),
                    "message": ev.get("message") or "",
                })
            self._send_json(200, {
                "ok": True,
                "count": len(trades),
                "total_pnl": round(total_pnl, 6),
                "total_fees": round(total_fees, 6),
                "net_pnl": round(total_pnl - total_fees, 6),
                "trades": trades,
            })
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if not _check_auth(self.headers):
            self._send_unauthorized()
            return
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except Exception as e:
            self._send_json(400, {"ok": False, "error": f"Invalid JSON: {e}"})
            return

        if path == "/api/bot/start":
            res = engine.start()
            self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/bot/pause":
            self._send_json(200, engine.pause())
            return
        if path == "/api/bot/stop":
            self._send_json(200, engine.stop())
            return
        if path == "/api/refresh":
            engine.refresh_once(allow_execute=False)
            self._send_json(200, engine.get_status())
            return
        if path == "/api/settings":
            old_env = store.get_raw()["env"]
            new_view = store.update_settings(body)
            if new_view["env"] != old_env:
                if engine.get_status()["state"] == "RUNNING":
                    engine.pause()
                engine.reset_client()
                store.log_event("info", "settings", f"Switched environment to {new_view['env']} (bot paused).")
            else:
                store.log_event("info", "settings", "Updated bot settings.", {k: v for k, v in body.items() if k != "credentials"})
            engine.refresh_once(allow_execute=False)
            self._send_json(200, {"ok": True, "config": new_view})
            return
        if path == "/api/credentials":
            env = str(body.get("env", "")).strip()
            if env not in ("india_testnet", "india_prod"):
                self._send_json(400, {"ok": False, "error": "Invalid environment"})
                return
            view = store.update_credentials(env, body.get("api_key", ""), body.get("api_secret", ""))
            engine.reset_client()
            conn = engine.test_connection(env)
            self._send_json(200, {"ok": True, "config": view, "connection": conn})
            return
        if path == "/api/credentials/clear":
            env = str(body.get("env", "")).strip()
            if env not in ("india_testnet", "india_prod"):
                self._send_json(400, {"ok": False, "error": "Invalid environment"})
                return
            view = store.clear_credentials(env)
            engine.reset_client()
            self._send_json(200, {"ok": True, "config": view})
            return
        if path == "/api/connection/test":
            conn = engine.test_connection(env=body.get("env"))
            self._send_json(200, {"ok": True, "connection": conn})
            return
        if path == "/api/order/manual":
            side = str(body.get("side", "")).lower()
            if side not in ("buy", "sell"):
                self._send_json(400, {"ok": False, "error": "side must be 'buy' or 'sell'"})
                return
            limit_price: Optional[float] = float(body["limit_price"]) if body.get("limit_price") not in (None, "") else None
            res = engine.place_manual_order(
                side=side,
                size=int(body.get("size", 1)),
                order_type=str(body.get("order_type", "market_order")),
                limit_price=limit_price,
                reduce_only=bool(body.get("reduce_only", False)),
                confirm_live=bool(body.get("confirm_live", False)),
            )
            self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/position/close":
            res = engine.close_position(confirm_live=bool(body.get("confirm_live", False)))
            self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/orders/cancel":
            res = engine.cancel_all_orders()
            self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/leverage":
            res = engine.set_leverage(int(body.get("leverage", 1)), confirm_live=bool(body.get("confirm_live", False)))
            self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/backtest":
            cfg = store.get_raw()
            sym = str(body.get("symbol") or cfg.get("symbol") or "PAXGUSD").upper()
            flt = str(body.get("filter_name") or cfg.get("filter_name") or "no_wknd_consistent_bad")
            ema_p = int(body.get("ema_period") or cfg.get("ema_period") or 21)
            res = run_1y_backtest(symbol=sym, filter_name=flt, ema_period=ema_p)
            self._send_json(200 if res.get("ok") else 400, res)
            return

        self._send_json(404, {"error": "Not found"})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)

    def _shutdown(signum, frame):
        engine.shutdown()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print(f"PAXGUSD VWAP x 21 EMA Bot running at http://{HOST}:{PORT}")
    print(f"Dashboard password protection: {'enabled' if DASHBOARD_PASSWORD else 'DISABLED (local only recommended!)'}")
    try:
        server.serve_forever()
    finally:
        engine.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
