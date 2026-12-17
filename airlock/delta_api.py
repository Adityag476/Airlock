"""Delta Exchange REST client — public market data + signed private requests.

Signature per docs.delta.exchange:
    HMAC-SHA256(secret, method + timestamp + path + query + body) -> hex
Headers: api-key, timestamp, signature, User-Agent (mandatory), Content-Type.
Default base is the India production host (www.delta.exchange accounts).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "https://api.india.delta.exchange"
FALLBACK_BASE = "https://api.delta.exchange"
UA = "airlock-prototype/0.1 (hackathon)"


class DeltaError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class DeltaClient:
    def __init__(self, base: str = DEFAULT_BASE, api_key: str | None = None,
                 api_secret: str | None = None):
        self.base = base.rstrip("/")
        self.api_key = api_key
        self.api_secret = api_secret

    @property
    def signed(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _request(self, method: str, path: str, query: str = "",
                 body: dict | None = None, auth: bool = False) -> dict:
        if auth and not self.signed:
            raise DeltaError("no_api_key", "connect an API key first")
        payload = json.dumps(body, separators=(",", ":")) if body else ""
        headers = {"User-Agent": UA, "Accept": "application/json"}
        if auth:
            ts = str(int(time.time()))
            prehash = method + ts + path + query + payload
            sig = hmac.new(self.api_secret.encode(), prehash.encode(), hashlib.sha256).hexdigest()
            headers.update({
                "api-key": self.api_key, "timestamp": ts, "signature": sig,
                "Content-Type": "application/json",
            })
        url = self.base + path + query
        req = urllib.request.Request(url, data=payload.encode() if payload else None,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read().decode())
            except Exception:
                raise DeltaError(f"http_{e.code}", str(e)) from e
        except Exception as e:
            raise DeltaError("network", str(e)) from e
        if isinstance(data, dict) and data.get("success") is False:
            err = data.get("error") or {}
            if isinstance(err, dict):
                raise DeltaError(err.get("code", "error"),
                                 json.dumps(err.get("context", ""))[:200])
            raise DeltaError(str(err))
        return data.get("result", data) if isinstance(data, dict) else data

    # ── public ────────────────────────────────────────────────
    def products(self) -> list:
        return self._request("GET", "/v2/products")

    def ticker(self, symbol: str) -> dict:
        return self._request("GET", f"/v2/tickers/{urllib.parse.quote(symbol)}")

    def candles(self, symbol: str, resolution: str = "5m",
                start: int | None = None, end: int | None = None) -> list:
        now = int(time.time())
        q = urllib.parse.urlencode({
            "symbol": symbol, "resolution": resolution,
            "start": start or now - 172_800, "end": end or now,
        })
        return self._request("GET", "/v2/history/candles", query="?" + q)

    # ── private (signed) ─────────────────────────────────────
    def balances(self) -> list:
        return self._request("GET", "/v2/wallet/balances", auth=True)

    def positions(self) -> list:
        return self._request("GET", "/v2/positions/margined", auth=True)

    def open_orders(self) -> list:
        return self._request("GET", "/v2/orders", query="?state=open", auth=True)

    def place_limit(self, product_id: int, size: int, side: str, limit_price: str) -> dict:
        body = {"product_id": product_id, "size": size, "side": side,
                "order_type": "limit_order", "limit_price": str(limit_price)}
        return self._request("POST", "/v2/orders", body=body, auth=True)

    def cancel_order(self, order_id, product_id: int | None = None,
                     product_symbol: str | None = None) -> dict:
        body: dict = {"id": int(order_id)}
        if product_id is not None:
            body["product_id"] = int(product_id)
        else:
            body["product_symbol"] = product_symbol or "BTCUSD"
        return self._request("DELETE", "/v2/orders", body=body, auth=True)

    def me(self) -> dict:
        return self._request("GET", "/v2/me", auth=True)
