"""업비트 실주문 브로커(Exchange API, JWT 인증).

주의:
  - API 키는 환경변수 UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY로만 받는다. 코드·저장소에 넣지 않는다.
  - 업비트 키 발급 시 '출금' 권한은 끄고, 허용 IP를 지정한다.
  - 엔드포인트·파라미터는 https://docs.upbit.com 기준이며 변경될 수 있다. 실전 전 소액으로 1회 확인한다.
    매수: POST /v1/orders  side=bid, ord_type=price(시장가, 금액 지정)
    매도: POST /v1/orders  side=ask, ord_type=market(시장가, 수량 지정)
    잔고: GET  /v1/accounts
    조회: GET  /v1/order?uuid=...
"""
from __future__ import annotations

import hashlib
import os
import time
import uuid
from urllib.parse import urlencode

import jwt  # PyJWT
import requests

from .base import Broker, Fill

BASE = "https://api.upbit.com/v1"


class UpbitBroker(Broker):
    def __init__(self, access_key: str | None = None, secret_key: str | None = None):
        self.ak = access_key or os.environ.get("UPBIT_ACCESS_KEY")
        self.sk = secret_key or os.environ.get("UPBIT_SECRET_KEY")
        if not self.ak or not self.sk:
            raise RuntimeError("UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY 환경변수가 필요합니다")
        self.s = requests.Session()

    def _headers(self, params: dict | None = None) -> dict:
        payload = {"access_key": self.ak, "nonce": str(uuid.uuid4())}
        if params:
            q = urlencode(params).encode()
            payload["query_hash"] = hashlib.sha512(q).hexdigest()
            payload["query_hash_alg"] = "SHA512"
        return {"Authorization": f"Bearer {jwt.encode(payload, self.sk, algorithm='HS256')}"}

    def _req(self, method: str, path: str, params: dict | None = None):
        if method == "GET":
            r = self.s.get(f"{BASE}{path}", params=params, headers=self._headers(params), timeout=10)
        else:
            r = self.s.post(f"{BASE}{path}", json=params, headers=self._headers(params), timeout=10)
        if r.status_code >= 400:
            raise RuntimeError(f"업비트 오류 {r.status_code}: {r.text}")
        return r.json()

    def _accounts(self) -> list[dict]:
        return self._req("GET", "/accounts")

    def cash(self) -> float:
        for a in self._accounts():
            if a["currency"] == "KRW":
                return float(a["balance"])
        return 0.0

    def holdings(self) -> dict[str, float]:
        out = {}
        for a in self._accounts():
            if a["currency"] != "KRW":
                q = float(a["balance"]) + float(a.get("locked", 0))
                if q > 0:
                    out[f"KRW-{a['currency']}"] = q
        return out

    def _wait(self, order_uuid: str, timeout: float = 20) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            o = self._req("GET", "/order", {"uuid": order_uuid})
            if o.get("state") in ("done", "cancel") and o.get("trades"):
                return o
            time.sleep(0.5)
        return self._req("GET", "/order", {"uuid": order_uuid})

    @staticmethod
    def _fill(symbol: str, side: str, o: dict) -> Fill:
        trades = o.get("trades") or []
        qty = sum(float(t["volume"]) for t in trades)
        amount = sum(float(t["funds"]) for t in trades)
        return Fill(symbol, side, qty, amount / qty if qty else 0.0, amount,
                    float(o.get("paid_fee", 0)), o.get("uuid", ""))

    def buy_amount(self, symbol, amount, ref_price):
        params = {"market": symbol, "side": "bid", "ord_type": "price", "price": str(int(amount))}
        o = self._req("POST", "/orders", params)
        return self._fill(symbol, "buy", self._wait(o["uuid"]))

    def sell_qty(self, symbol, qty, ref_price):
        params = {"market": symbol, "side": "ask", "ord_type": "market", "volume": f"{qty:.8f}"}
        o = self._req("POST", "/orders", params)
        return self._fill(symbol, "sell", self._wait(o["uuid"]))
