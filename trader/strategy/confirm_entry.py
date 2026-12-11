"""확인 후 일괄 진입 전략 (ai협업트레이딩스킬 strategy.md 4-1절 ②).

조건(신호 봉 기준, 모두 충족):
  ① 신호 봉 포함 최근 5봉 저가 최저값 <= 20일 스윙 피보 0.382 되돌림가
  ② 신호 봉 종가 > EMA9
  ③ 신호 봉 종가 > 전봉 종가
  + 시장 게이트(코인: BTC 종가>EMA20>EMA60)
진입 = 신호 봉 종가 일괄 100%. 손절 = 5봉 실제 저점 × (1-buffer).
제외: 손절폭 < 2%, 비용 반영 R:R < 1.5.
유형: 종목 EMA20>EMA60이면 B(눌림목), 아니면 A(BNF) — 타임 스탑 규칙이 다르다.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from ..config import AssetProfile, StrategyParams
from ..indicators import fib_pullback


@dataclass
class Signal:
    symbol: str
    date: object
    entry: float
    stop: float
    tp1: float
    regime: str                 # "A" | "B"
    stop_pct: float             # 진입가 대비 손절폭(비용 제외)
    loss_pct: float             # 비용 반영 1R 손실률
    rr: float                   # 비용 반영 손익비
    weight_pct: float = 0.0     # 계좌 대비 권장 비중(리스크 모듈이 채움)


@dataclass
class Evaluation:
    signal: Signal | None
    reasons: list[str] = field(default_factory=list)   # 미충족·제외 사유(로그용)


def rr_of(entry: float, stop: float, tp: float, cost_pct: float) -> tuple[float, float]:
    """비용 반영 손익비와 1R 손실률(%). 스킬 backtest.rr_of와 동일."""
    loss = (entry - stop) / entry * 100 + cost_pct
    gain = (tp - entry) / entry * 100 - cost_pct
    return (gain / loss if loss > 0 else -1.0), loss


class ConfirmEntryStrategy:
    name = "confirm_entry"

    def __init__(self, params: StrategyParams, asset: AssetProfile):
        self.p = params
        self.a = asset

    def evaluate(self, symbol: str, df: pd.DataFrame, gate_ok: bool) -> Evaluation:
        """df: 지표가 붙은 일봉, 마지막 행 = 신호 봉(체결 기준 종가)."""
        p, reasons = self.p, []
        if len(df) < max(p.min_bars, p.fib_lookback + 1):
            return Evaluation(None, ["일봉 부족"])
        last, prev = df.iloc[-1], df.iloc[-2]
        win = df.iloc[-p.fib_lookback:]
        fib = fib_pullback(win["high"], win["low"], p.fib_level)
        low5 = float(df["low"].iloc[-p.dip_window:].min())
        ema_fast = last[f"ema{p.ema_fast}"]

        c1 = low5 <= fib
        c2 = pd.notna(ema_fast) and last["close"] > ema_fast
        c3 = last["close"] > prev["close"]
        if not c1:
            reasons.append(f"5봉 저점 {low5:,.4g} > 피보0.382 {fib:,.4g}")
        if not c2:
            reasons.append("종가 <= EMA9")
        if not c3:
            reasons.append("종가 <= 전일 종가")
        if not gate_ok:
            reasons.append("시장 게이트 미통과")
        if reasons:
            return Evaluation(None, reasons)

        entry = float(last["close"])
        stop = low5 * (1 - self.a.stop_buffer)
        stop_pct = (entry - stop) / entry * 100
        if stop_pct < p.min_stop_pct:
            return Evaluation(None, [f"손절폭 {stop_pct:.2f}% < {p.min_stop_pct}%"])
        tp1 = entry * (1 + self.a.tp1_min_pct / 100)
        rr, loss = rr_of(entry, stop, tp1, self.a.round_trip_cost_pct)
        if rr < p.rr_min:
            return Evaluation(None, [f"R:R {rr:.2f} < {p.rr_min}"])
        e20, e60 = last.get("ema20"), last.get("ema60")
        regime = "B" if pd.notna(e20) and pd.notna(e60) and e20 > e60 else "A"
        if regime not in p.allowed_regimes:
            return Evaluation(None, [f"유형 {regime} 비허용"])
        return Evaluation(Signal(symbol, df.index[-1], entry, stop, tp1, regime, stop_pct, loss, rr))
