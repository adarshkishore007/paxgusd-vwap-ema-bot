"""
Thread-safe configuration & event log persistence.
Stores API keys strictly inside local data/config.json (chmod 600).
"""

import json
import os
import threading
import time
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
EVENTS_PATH = os.path.join(DATA_DIR, "events.jsonl")

ALLOWED_SYMBOLS = ("PAXGUSD", "BTCUSD", "ETHUSD", "SOLUSD")

DEFAULT_CONFIG: Dict[str, Any] = {
    "env": "india_testnet",
    "symbol": "PAXGUSD",
    "lots": 1,
    "ema_period": 21,
    "filter_name": "no_wknd_consistent_bad",
    "exit_on_blocked": False,
    "live_trading_unlocked": False,
    "credentials": {
        "india_testnet": {"api_key": "", "api_secret": ""},
        "india_prod": {"api_key": "", "api_secret": ""},
    },
    "last_acted_signal_bar_time": None,
}


def mask_secret(val: str) -> str:
    val = (val or "").strip()
    if not val:
        return ""
    if len(val) <= 8:
        return "••••" + val[-2:]
    return f"{val[:4]}••••{val[-4:]}"


class ConfigStore:
    def __init__(self, path: str = CONFIG_PATH, events_path: str = EVENTS_PATH):
        self.path = path
        self.events_path = events_path
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._cfg = self._load()

    def _load(self) -> Dict[str, Any]:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    disk = json.load(f)
                for k in (
                    "env", "symbol", "lots", "ema_period", "filter_name",
                    "exit_on_blocked", "live_trading_unlocked", "last_acted_signal_bar_time",
                ):
                    if k in disk:
                        cfg[k] = disk[k]
                if isinstance(disk.get("credentials"), dict):
                    for env_k in ("india_testnet", "india_prod"):
                        ec = disk["credentials"].get(env_k)
                        if isinstance(ec, dict):
                            cfg["credentials"][env_k]["api_key"] = str(ec.get("api_key", "")).strip()
                            cfg["credentials"][env_k]["api_secret"] = str(ec.get("api_secret", "")).strip()
            except Exception:
                pass

        for env_k, prefix in (("india_testnet", "DELTA_TESTNET"), ("india_prod", "DELTA_LIVE")):
            if not cfg["credentials"][env_k]["api_key"]:
                cfg["credentials"][env_k]["api_key"] = os.getenv(f"{prefix}_API_KEY", "").strip()
            if not cfg["credentials"][env_k]["api_secret"]:
                cfg["credentials"][env_k]["api_secret"] = os.getenv(f"{prefix}_API_SECRET", "").strip()
        return cfg

    def _save_unlocked(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._cfg, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def get_raw(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._cfg))

    def get_public_view(self) -> Dict[str, Any]:
        with self._lock:
            c = self._cfg
            creds_view = {}
            for env_k in ("india_testnet", "india_prod"):
                ak = c["credentials"][env_k]["api_key"]
                sec = c["credentials"][env_k]["api_secret"]
                creds_view[env_k] = {
                    "has_key": bool(ak),
                    "has_secret": bool(sec),
                    "configured": bool(ak and sec),
                    "api_key_masked": mask_secret(ak),
                }
            return {
                "env": c["env"],
                "symbol": c["symbol"],
                "lots": int(c["lots"]),
                "ema_period": int(c["ema_period"]),
                "filter_name": c["filter_name"],
                "exit_on_blocked": bool(c["exit_on_blocked"]),
                "live_trading_unlocked": bool(c["live_trading_unlocked"]),
                "last_acted_signal_bar_time": c["last_acted_signal_bar_time"],
                "credentials": creds_view,
            }

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if "env" in updates and updates["env"] in ("india_testnet", "india_prod"):
                self._cfg["env"] = updates["env"]
            if "symbol" in updates:
                sym = str(updates["symbol"]).strip().upper()
                if sym in ALLOWED_SYMBOLS:
                    self._cfg["symbol"] = sym
            if "lots" in updates:
                lots = int(updates["lots"])
                if 1 <= lots <= 10000:
                    self._cfg["lots"] = lots
            if "ema_period" in updates:
                ep = int(updates["ema_period"])
                if 5 <= ep <= 200:
                    self._cfg["ema_period"] = ep
            if "filter_name" in updates:
                self._cfg["filter_name"] = str(updates["filter_name"])
            if "exit_on_blocked" in updates:
                self._cfg["exit_on_blocked"] = bool(updates["exit_on_blocked"])
            if "live_trading_unlocked" in updates:
                self._cfg["live_trading_unlocked"] = bool(updates["live_trading_unlocked"])
            if "last_acted_signal_bar_time" in updates:
                self._cfg["last_acted_signal_bar_time"] = updates["last_acted_signal_bar_time"]
            self._save_unlocked()
        return self.get_public_view()

    def update_credentials(self, env: str, api_key: str, api_secret: str) -> Dict[str, Any]:
        if env not in ("india_testnet", "india_prod"):
            raise ValueError("env must be 'india_testnet' or 'india_prod'")
        with self._lock:
            if api_key is not None and api_key.strip() != "":
                self._cfg["credentials"][env]["api_key"] = api_key.strip()
            if api_secret is not None and api_secret.strip() != "":
                self._cfg["credentials"][env]["api_secret"] = api_secret.strip()
            self._save_unlocked()
        return self.get_public_view()

    def clear_credentials(self, env: str) -> Dict[str, Any]:
        if env not in ("india_testnet", "india_prod"):
            raise ValueError("env must be 'india_testnet' or 'india_prod'")
        with self._lock:
            self._cfg["credentials"][env] = {"api_key": "", "api_secret": ""}
            self._save_unlocked()
        return self.get_public_view()

    def log_event(self, level: str, kind: str, message: str, details: Any = None) -> Dict[str, Any]:
        entry = {
            "ts": int(time.time()),
            "level": level,
            "kind": kind,
            "message": message,
            "details": details,
        }
        with self._lock:
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        return entry

    def get_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            if not os.path.exists(self.events_path):
                return []
            with open(self.events_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            out = []
            for ln in reversed(lines[-limit:]):
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    out.append(json.loads(ln))
                except Exception:
                    continue
            return out
