"""모의 브로커: 실제 주문 없이 현재가 ± 슬리피지로 체결하고 상태를 파일에 저장한다."""
from __future__ import annotations

import json
from pathlib import Path

from .base import Broker, Fill


class PaperBroker(Broker):
    def __init__(self, state_file: str | Path, initial_cash: float = 10_000_000,
                 fee_rate: float = 0.0005, slippage: float = 0.0005):
        self.path = Path(state_file)
        self.fee_rate, self.slip = fee_rate, slippage
        if self.path.exists():
            st = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            st = {"cash": initial_cash, "holdings": {}}
        self._cash, self._hold = float(st["cash"]), {k: float(v) for k, v in st["holdings"].items()}

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"cash": self._cash, "holdings": self._hold}, indent=2), encoding="utf-8")

    def cash(self) -> float:
        return self._cash

    def holdings(self) -> dict[str, float]:
        return {k: v for k, v in self._hold.items() if v > 0}

    def buy_amount(self, symbol, amount, ref_price):
        amount = min(amount, self._cash / (1 + self.fee_rate))
        px = ref_price * (1 + self.slip)
        qty = amount / px
        fee = amount * self.fee_rate
        self._cash -= amount + fee
        self._hold[symbol] = self._hold.get(symbol, 0.0) + qty
        self._save()
        return Fill(symbol, "buy", qty, px, amount, fee, "paper")

    def sell_qty(self, symbol, qty, ref_price):
        qty = min(qty, self._hold.get(symbol, 0.0))
        px = ref_price * (1 - self.slip)
        amount = qty * px
        fee = amount * self.fee_rate
        self._cash += amount - fee
        self._hold[symbol] = self._hold.get(symbol, 0.0) - qty
        self._save()
        return Fill(symbol, "sell", qty, px, amount, fee, "paper")
