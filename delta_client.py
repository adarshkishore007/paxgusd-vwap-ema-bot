"""
Pure-stdlib Delta Exchange India REST client (HMAC-SHA256).
Supports both Demo / Testnet (india_testnet) and Live / Production (india_prod).
"""

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

ENV_URLS = {
    "india_testnet": {
        "api": "https://cdn-ind.testnet.deltaex.org",
        "label": "Demo / Testnet (demo.delta.exchange)",
    },
    "india_prod": {
        "api": "https://api.india.delta.exchange",
        "label": "Live / Production (api.india.delta.exchange)",
    },
}


class DeltaAPIError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None, code: Optional[str] = None, raw: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.raw = raw


class DeltaClient:
    def __init__(self, env: str = "india_testnet", api_key: str = "", api_secret: str = "", timeout: int = 12):
        self.env = env if env in ENV_URLS else "india_testnet"
        self.base_url = ENV_URLS[self.env]["api"]
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()
        self.timeout = timeout
        self._product_cache: Dict[str, Dict] = {}

    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _sign(self, method: str, timestamp: str, path: str, query_string: str, payload: str) -> str:
        msg = method + timestamp + path + query_string + payload
        return hmac.new(self.api_secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
        auth: bool = False,
    ) -> Dict[str, Any]:
        qs = ""
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                qs = "?" + urllib.parse.urlencode(clean)
        url = self.base_url + path + qs
        payload = json.dumps(body) if body is not None else ""
        headers = {
            "Accept": "application/json",
            "User-Agent": "paxgusd-vwap-ema-bot/1.0",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"

        if auth:
            if not self.has_credentials():
                raise DeltaAPIError("API key/secret not configured.", status_code=401, code="missing_credentials")
            ts = str(int(time.time()))
            headers["api-key"] = self.api_key
            headers["timestamp"] = ts
            headers["signature"] = self._sign(method.upper(), ts, path, qs, payload)

        data = payload.encode("utf-8") if payload else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw_text = e.read().decode("utf-8", errors="replace")
            try:
                err_obj = json.loads(raw_text)
            except Exception:
                err_obj = {"error": raw_text}
            code = None
            msg = raw_text
            if isinstance(err_obj, dict) and isinstance(err_obj.get("error"), dict):
                code = err_obj["error"].get("code")
                msg = err_obj["error"].get("message") or str(err_obj["error"])
            raise DeltaAPIError(f"Delta API HTTP {e.code}: {msg}", status_code=e.code, code=code, raw=err_obj)
        except Exception as e:
            raise DeltaAPIError(f"Network error: {e}")

    def get_product(self, symbol: str, use_cache: bool = True) -> Dict:
        sym = symbol.upper()
        if use_cache and sym in self._product_cache:
            return self._product_cache[sym]
        res = self._request("GET", f"/v2/products/{sym}", auth=False)
        prod = res.get("result") or {}
        if prod:
            self._product_cache[sym] = prod
        return prod

    def get_ticker(self, symbol: str) -> Dict:
        res = self._request("GET", f"/v2/tickers/{symbol.upper()}", auth=False)
        return res.get("result") or {}

    def get_candles(self, symbol: str, resolution: str = "15m", days_back: int = 3) -> List[Dict]:
        end_ts = int(time.time())
        start_ts = end_ts - days_back * 86400
        res = self._request(
            "GET",
            "/v2/history/candles",
            params={"resolution": resolution, "symbol": symbol.upper(), "start": start_ts, "end": end_ts},
            auth=False,
        )
        return res.get("result") or []

    def get_wallet_balances(self) -> Dict:
        return self._request("GET", "/v2/wallet/balances", auth=True)

    def get_positions(self, product_id: Optional[int] = None) -> List[Dict]:
        params = {"product_id": product_id} if product_id is not None else None
        res = self._request("GET", "/v2/positions/margined", params=params, auth=True)
        return res.get("result") or []

    def get_open_orders(self, product_id: Optional[int] = None) -> List[Dict]:
        params: Dict[str, Any] = {"state": "open"}
        if product_id is not None:
            params["product_id"] = product_id
        res = self._request("GET", "/v2/orders", params=params, auth=True)
        return res.get("result") or []

    def get_product_leverage(self, product_id: int) -> Dict:
        res = self._request("GET", f"/v2/products/{product_id}/orders/leverage", auth=True)
        return res.get("result") or {}

    def set_product_leverage(self, product_id: int, leverage: int) -> Dict:
        res = self._request("POST", f"/v2/products/{product_id}/orders/leverage", body={"leverage": int(leverage)}, auth=True)
        return res.get("result") or {}

    def place_order(
        self,
        product_id: int,
        size: int,
        side: str,
        order_type: str = "market_order",
        limit_price: Optional[float] = None,
        reduce_only: bool = False,
        client_order_id: Optional[str] = None,
    ) -> Dict:
        body: Dict[str, Any] = {
            "product_id": int(product_id),
            "size": int(size),
            "side": side.lower(),
            "order_type": order_type,
            "reduce_only": bool(reduce_only),
        }
        if order_type == "limit_order" and limit_price is not None:
            body["limit_price"] = str(limit_price)
        if client_order_id:
            body["client_order_id"] = client_order_id
        res = self._request("POST", "/v2/orders", body=body, auth=True)
        return res.get("result") or res

    def cancel_all_orders(self, product_id: Optional[int] = None) -> Dict:
        body: Dict[str, Any] = {}
        if product_id is not None:
            body["product_id"] = int(product_id)
        return self._request("DELETE", "/v2/orders/all", body=body, auth=True)

    def close_position_market(self, symbol: str) -> Tuple[bool, str, Optional[Dict]]:
        prod = self.get_product(symbol)
        pid = prod.get("id")
        if not pid:
            return False, f"Product {symbol} not found.", None
        positions = self.get_positions(product_id=pid)
        pos = next((p for p in positions if int(p.get("product_id", 0)) == int(pid) and int(p.get("size", 0)) != 0), None)
        if not pos:
            return False, f"No open position on {symbol}.", None
        size = int(pos["size"])
        side = "sell" if size > 0 else "buy"
        qty = abs(size)
        order = self.place_order(
            product_id=pid,
            size=qty,
            side=side,
            order_type="market_order",
            reduce_only=True,
            client_order_id=f"cls-{int(time.time())}",
        )
        return True, f"Closed {qty} {symbol} via {side.upper()} market order.", order

    def check_connection(self, symbol: str = "PAXGUSD") -> Dict:
        t0 = time.time()
        out: Dict[str, Any] = {
            "env": self.env,
            "env_label": ENV_URLS[self.env]["label"],
            "public_ok": False,
            "auth_ok": False,
            "has_credentials": self.has_credentials(),
            "latency_ms": None,
            "error": None,
            "balance_usd": None,
            "equity_usd": None,
            "user_id": None,
        }
        try:
            self.get_ticker(symbol)
            out["public_ok"] = True
            out["latency_ms"] = int((time.time() - t0) * 1000)
        except Exception as e:
            out["error"] = f"Public API error: {e}"
            return out

        if not self.has_credentials():
            out["error"] = "No API key/secret saved for this environment."
            return out

        try:
            bal = self.get_wallet_balances()
            rows = bal.get("result") or []
            usd = next((r for r in rows if r.get("asset_symbol") in ("USD", "USDT")), rows[0] if rows else None)
            if usd:
                out["balance_usd"] = float(usd.get("available_balance", 0.0) or 0.0)
                out["equity_usd"] = float(usd.get("balance", 0.0) or 0.0)
                out["user_id"] = usd.get("user_id")
            out["auth_ok"] = True
        except DeltaAPIError as e:
            out["error"] = str(e)
        except Exception as e:
            out["error"] = f"Auth check failed: {e}"
        return out
