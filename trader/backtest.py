"""포트폴리오 백테스트. 실전과 같은 전략·리스크·포지션 코드를 쓴다.

체결 가정(스킬 v3 규칙): 신호 봉 종가 체결, 추격 금지, 왕복 비용 = 자산 프로필 값.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import Settings
from .indicators import add_indicators, uptrend
from .position import Position
from .risk import PortfolioState, RiskManager
from .strategy.confirm_entry import ConfirmEntryStrategy


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    equity: pd.Series
    notes: list[str] = field(default_factory=list)

    def stats(self, start=None, end=None) -> dict:
        t, eq = self.trades, self.equity
        if start is not None or end is not None:
            if len(t):
                t = t[(t["entry_date"] >= (start or t["entry_date"].min())) &
                      (t["entry_date"] <= (end or t["entry_date"].max()))]
            eq = eq[start:end]
        out = {"trades": int(len(t))}
        if len(t):
            wins = t[t["R"] > 0]["R"].sum()
            losses = -t[t["R"] <= 0]["R"].sum()
            out.update({
                "win_rate_%": round(float((t["R"] > 0).mean() * 100), 1),
                "avg_R": round(float(t["R"].mean()), 3),
                "R_stderr": round(float(t["R"].std(ddof=1) / np.sqrt(len(t))), 3) if len(t) > 1 else None,
                "profit_factor": round(float(wins / losses), 2) if losses > 0 else None,
            })
        if len(eq) > 1:
            dd = (eq / eq.cummax() - 1).min() * 100
            ret = (eq.iloc[-1] / eq.iloc[0] - 1) * 100
            years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
            cagr = ((eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1) * 100
            out.update({"return_%": round(float(ret), 2), "CAGR_%": round(float(cagr), 2),
                        "MDD_%": round(float(dd), 2),
                        "return/MDD": round(float(ret / -dd), 2) if dd < 0 else None})
        return out


def run_backtest(data: dict[str, pd.DataFrame], gate: pd.DataFrame | None,
                 settings: Settings | None = None, start: str | None = None,
                 entry_mode: str = "close", max_gap_pct: float = 1.0) -> BacktestResult:
    """data: 종목별 일봉(오래된 순). gate: 시장 게이트 기준 일봉(None이면 게이트 항상 통과).
    entry_mode: "close" = 신호 봉 종가 체결(기본, 스킬 규칙) / "next_open" = 다음 봉 시가 체결(보수 점검용,
    시가가 신호 종가보다 max_gap_pct% 넘게 높거나 손절가 이하면 취소)."""
    st = settings or Settings()
    sp, ap = st.strategy, st.asset_profile
    cost = ap.round_trip_cost_pct
    strat = ConfirmEntryStrategy(sp, ap)
    rm = RiskManager(st.risk, ap)

    frames = {s: add_indicators(df, sp.ema_fast, sp.trail_ema) for s, df in data.items()}
    pos_of = {s: {d: i for i, d in enumerate(f.index)} for s, f in frames.items()}
    gate_ok: dict = {}
    if gate is not None:
        g = add_indicators(gate, sp.ema_fast, sp.trail_ema)
        gate_ok = {d: uptrend(r.close, r.ema20, r.ema60) for d, r in g.iterrows()}

    dates = sorted(set().union(*[f.index for f in frames.values()]))
    if start:
        dates = [d for d in dates if d >= pd.Timestamp(start)]
    equity, curve, trades, notes = 1.0, {}, [], []
    open_pos: dict[str, tuple[Position, float]] = {}   # symbol -> (포지션, 진입 시 계좌가치)
    day_start_eq = 1.0
    pending: list[tuple] = []   # next_open 모드: (신호, 승인 시 계좌가치)

    for d in dates:
        # 0) next_open 모드: 전일 승인 신호를 오늘 시가에 체결
        for sg, eq_sig in pending:
            i = pos_of[sg.symbol].get(d)
            if i is None or sg.symbol in open_pos:
                continue
            o = float(frames[sg.symbol].iloc[i].open)
            if o > sg.entry * (1 + max_gap_pct / 100) or o <= sg.stop:
                notes.append(f"{d.date()} {sg.symbol}: 시가 갭으로 취소")
                continue
            loss = (o - sg.stop) / o * 100 + cost
            pos = Position(sg.symbol, o, sg.stop, o * (1 + ap.tp1_min_pct / 100), sg.regime, sg.weight_pct,
                           loss, str(d.date()))
            r = frames[sg.symbol].iloc[i]
            pos.check_price(r.low, cost, open_price=o, p=sp)        # 체결 봉은 손절만 점검(스킬 late_entry와 동일)
            if pos.closed:
                equity += pos.weight_pct / 100 * eq_sig * pos.realized
                trades.append({"symbol": sg.symbol, "entry_date": d, "exit_date": d, "regime": pos.regime,
                               "entry": o, "weight_%": round(pos.weight_pct, 2),
                               "ret_%": round(pos.realized * 100, 3), "R": pos.realized * 100 / pos.loss_pct,
                               "held": 0, "exit": pos.exit_reason})
            else:
                open_pos[sg.symbol] = (pos, eq_sig)
        pending = []

        # 1) 보유 포지션: 오늘 봉으로 청산 판정
        for s in list(open_pos):
            pos, eq0 = open_pos[s]
            if pos.entry_date == str(d.date()):
                continue                                           # 오늘 시가 체결분은 위에서 처리
            i = pos_of[s].get(d)
            if i is None:
                continue
            r = frames[s].iloc[i]
            pos.on_bar(r.open, r.high, r.low, r.close, r[f"ema{sp.trail_ema}"], cost, sp)
            if pos.closed:
                pnl = pos.weight_pct / 100 * eq0 * pos.realized
                equity += pnl
                trades.append({"symbol": s, "entry_date": pd.Timestamp(pos.entry_date), "exit_date": d,
                               "regime": pos.regime, "entry": pos.entry, "weight_%": round(pos.weight_pct, 2),
                               "ret_%": round(pos.realized * 100, 3),
                               "R": pos.realized * 100 / pos.loss_pct, "held": pos.held,
                               "exit": pos.exit_reason})
                del open_pos[s]

        mtm = equity + sum(p.weight_pct / 100 * e0 * p.unrealized(frames[s].iloc[pos_of[s][d]].close)
                           for s, (p, e0) in open_pos.items() if d in pos_of[s])
        # 2) 신규 신호(신호 봉 종가 체결)
        sigs = []
        for s, f in frames.items():
            if s in open_pos or d not in pos_of[s]:
                continue
            i = pos_of[s][d]
            if i < sp.min_bars:
                continue
            ev = strat.evaluate(s, f.iloc[: i + 1], gate_ok.get(d, False) if gate is not None else True)
            if ev.signal:
                sigs.append(ev.signal)
        if sigs:
            state = PortfolioState(
                count=len(open_pos),
                exposure_pct=sum(p.weight_pct * p.remaining for p, _ in open_pos.values()),
                open_risk_pct=sum(p.weight_pct * p.loss_pct / 100 for p, _ in open_pos.values() if not p.tp_hit),
                day_pnl_pct=(mtm / day_start_eq - 1) * 100,
                consecutive_losses=0,   # 백테스트는 연속 손실 중단을 적용하지 않고 결과로 보고
            )
            approved, why = rm.select(sigs, state)
            notes += [f"{d.date()} {w}" for w in why]
            for sg in approved:
                if entry_mode == "next_open":
                    pending.append((sg, mtm)); continue
                open_pos[sg.symbol] = (Position(sg.symbol, sg.entry, sg.stop, sg.tp1, sg.regime, sg.weight_pct,
                                                sg.loss_pct, str(d.date())), mtm)
        curve[d] = mtm
        day_start_eq = mtm

    tdf = pd.DataFrame(trades)
    if len(tdf):
        tdf["R"] = tdf["R"].round(3)
    return BacktestResult(tdf, pd.Series(curve, dtype=float), notes)


def max_consecutive_losses(trades: pd.DataFrame) -> int:
    best = cur = 0
    for r in trades.sort_values("exit_date")["R"] if len(trades) else []:
        cur = cur + 1 if r <= 0 else 0
        best = max(best, cur)
    return best
