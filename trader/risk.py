"""포지션 사이징과 포트폴리오 한도(스킬 strategy.md 4-2절) + 자동매매 차단 장치."""
from __future__ import annotations

from dataclasses import dataclass

from .config import AssetProfile, RiskParams
from .strategy.confirm_entry import Signal


def position_weight(sig: Signal, risk: RiskParams, asset: AssetProfile) -> float:
    """권장 비중(%) = min(1회 허용 손실 ÷ 비용 반영 손절폭, 자산별 상한)."""
    return min(risk.risk_per_trade_pct / sig.loss_pct * 100, asset.max_weight_pct)


@dataclass
class PortfolioState:
    count: int
    exposure_pct: float          # 보유 비중 합(잔량 반영)
    open_risk_pct: float         # 열린 위험 합
    day_pnl_pct: float = 0.0     # 당일 계좌 손익률
    consecutive_losses: int = 0


class RiskManager:
    def __init__(self, risk: RiskParams, asset: AssetProfile):
        self.r = risk
        self.a = asset

    def halted(self, st: PortfolioState) -> str | None:
        if st.day_pnl_pct <= -self.r.daily_loss_halt_pct:
            return f"당일 손실 {st.day_pnl_pct:.2f}% — 신규 진입 중단"
        if st.consecutive_losses >= self.r.max_consecutive_losses:
            return f"연속 손실 {st.consecutive_losses}회 — 신규 진입 중단(수동 해제 필요)"
        return None

    def select(self, signals: list[Signal], st: PortfolioState) -> tuple[list[Signal], list[str]]:
        """R:R 높은 순으로 한도 안에서 채운다. 반환: (승인 신호, 거절 사유)."""
        approved, notes = [], []
        why = self.halted(st)
        if why:
            return [], [why]
        count, exp, risk = st.count, st.exposure_pct, st.open_risk_pct
        for s in sorted(signals, key=lambda x: x.rr, reverse=True):
            w = position_weight(s, self.r, self.a)
            r = w * s.loss_pct / 100
            if count + 1 > self.r.max_positions:
                notes.append(f"{s.symbol}: 동시 보유 {self.r.max_positions}종목 초과"); continue
            if risk + r > self.r.max_open_risk_pct + 1e-9:
                notes.append(f"{s.symbol}: 열린 위험 {self.r.max_open_risk_pct}% 초과"); continue
            if exp + w > self.r.max_exposure_pct:
                w = self.r.max_exposure_pct - exp
                if w <= 0:
                    notes.append(f"{s.symbol}: 총노출 100% 초과"); continue
                r = w * s.loss_pct / 100
            s.weight_pct = w
            approved.append(s)
            count, exp, risk = count + 1, exp + w, risk + r
        return approved, notes
