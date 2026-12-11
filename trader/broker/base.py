"""브로커 인터페이스. 국내·미국 주식 확장 시 증권사 API로 이 클래스를 구현한다."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class Fill:
    symbol: str
    side: str          # buy | sell
    qty: float
    price: float
    amount: float      # 체결 금액(수수료 제외)
    fee: float
    order_id: str = ""


class Broker(ABC):
    @abstractmethod
    def cash(self) -> float: ...

    @abstractmethod
    def holdings(self) -> dict[str, float]:
        """종목별 보유 수량."""

    @abstractmethod
    def buy_amount(self, symbol: str, amount: float, ref_price: float) -> Fill:
        """금액 기준 시장가 매수."""

    @abstractmethod
    def sell_qty(self, symbol: str, qty: float, ref_price: float) -> Fill:
        """수량 기준 시장가 매도."""

    def equity(self, prices: dict[str, float]) -> float:
        return self.cash() + sum(q * prices.get(s, 0.0) for s, q in self.holdings().items())
