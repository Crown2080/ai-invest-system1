"""포지션 청산 관리. 백테스트와 실전이 같은 코드를 쓴다(스킬 backtest.manage 이식).

청산 규칙:
  - 손절: 가격 <= stop (장중) → 전량
  - 1차 익절: 가격 >= tp1 → 50% 익절, 잔량 손절선을 본절(평균가+왕복비용)로 상향
  - 1차 익절 후: 종가 < EMA20 → 잔량 청산(트레일링)
  - 1차 익절 전 타임 스탑: 유형 A 3봉 / 유형 B 3봉째 종가<평균가 또는 10봉
  - 최대 보유 20봉
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .config import StrategyParams


@dataclass
class Action:
    kind: str          # "sell"
    fraction: float    # 현재 잔량이 아닌 '최초 수량' 대비 비율
    price: float
    reason: str        # stop | BE | tp1 | trail | time3 | check3 | timeB | max20


@dataclass
class Position:
    symbol: str
    entry: float
    stop: float
    tp1: float
    regime: str
    weight_pct: float
    loss_pct: float
    entry_date: str
    qty: float = 0.0             # 실전: 보유 수량
    remaining: float = 1.0       # 최초 수량 대비 잔량 비율
    realized: float = 0.0        # 실현 수익률 합(최초 수량 기준, 비용 제외)
    tp_hit: bool = False
    held: int = 0                # 진입 후 경과 봉 수
    closed: bool = False
    exit_reason: str = ""
    history: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Position":
        return cls(**d)

    # ---------------------------------------------------------------- 내부
    def _sell(self, fraction: float, price: float, reason: str, cost_pct: float) -> Action:
        self.realized += fraction * (price / self.entry - 1)
        self.remaining -= fraction
        if self.remaining <= 1e-9:
            self.remaining, self.closed, self.exit_reason = 0.0, True, reason
            self.realized -= cost_pct / 100   # 왕복 비용은 청산 완료 시 1회 반영
        self.history.append({"reason": reason, "price": price, "fraction": fraction})
        return Action("sell", fraction, price, reason)

    # ---------------------------------------------------------------- 장중
    def check_price(self, price: float, cost_pct: float, open_price: float | None = None,
                    p: StrategyParams | None = None) -> list[Action]:
        """장중 가격 점검. open_price가 있으면 갭(시가가 이미 손절/익절 너머)을 반영한다."""
        if self.closed:
            return []
        frac = (p.tp1_fraction if p else 0.5)
        if price <= self.stop:
            fill = min(open_price, self.stop) if open_price is not None else price
            return [self._sell(self.remaining, fill, "BE" if self.tp_hit else "stop", cost_pct)]
        if not self.tp_hit and price >= self.tp1:
            fill = max(open_price, self.tp1) if open_price is not None else price
            act = self._sell(frac, fill, "tp1", cost_pct)
            self.tp_hit = True
            self.stop = self.entry * (1 + cost_pct / 100)   # 본절 스탑
            return [act]
        return []

    # ---------------------------------------------------------------- 일봉 마감
    def on_close(self, close: float, trail_ema: float | None, cost_pct: float,
                 p: StrategyParams, tp_hit_this_bar: bool = False) -> list[Action]:
        """일봉 마감(또는 마감 직전) 판정. held를 1 늘린 뒤 규칙 적용."""
        if self.closed:
            return []
        self.held += 1
        if tp_hit_this_bar:
            return []                                   # 스킬: 익절 봉은 추가 판정 없이 다음 봉으로
        if self.tp_hit and trail_ema is not None and close < trail_ema:
            return [self._sell(self.remaining, close, "trail", cost_pct)]
        if not self.tp_hit:
            if self.regime == "A" and self.held >= p.a_time_stop:
                return [self._sell(self.remaining, close, "time3", cost_pct)]
            if self.regime == "B" and self.held == p.b_check_day and close < self.entry:
                return [self._sell(self.remaining, close, "check3", cost_pct)]
            if self.regime == "B" and self.held >= p.b_max_hold:
                return [self._sell(self.remaining, close, "timeB", cost_pct)]
        if self.held >= p.max_hold:
            return [self._sell(self.remaining, close, "max20", cost_pct)]
        return []

    # ---------------------------------------------------------------- 백테스트용 봉 처리
    def on_bar(self, o: float, h: float, l: float, c: float, trail_ema: float | None,
               cost_pct: float, p: StrategyParams) -> list[Action]:
        """완성 봉 하나 처리: 저가로 손절 → 고가로 익절 → 종가 판정 (스킬과 같은 보수적 순서)."""
        acts = self.check_price(l, cost_pct, open_price=o, p=p)
        if self.closed:
            self.held += 1
            return acts
        tp_before = self.tp_hit
        acts += self.check_price(h, cost_pct, open_price=o, p=p) if not self.tp_hit else []
        if self.closed:
            return acts
        acts += self.on_close(c, trail_ema, cost_pct, p, tp_hit_this_bar=(self.tp_hit and not tp_before))
        return acts

    def unrealized(self, price: float) -> float:
        return self.realized + self.remaining * (price / self.entry - 1)
