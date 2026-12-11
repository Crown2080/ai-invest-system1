import importlib.util
import os
from pathlib import Path

import pandas as pd
import pytest

from trader.backtest import run_backtest
from trader.broker.paper import PaperBroker
from trader.config import ASSETS, RiskParams, Settings, StrategyParams
from trader.data.base import DataSource
from trader.data.synthetic import random_walk
from trader.engine import Engine
from trader.indicators import add_indicators, ema
from trader.position import Position
from trader.risk import PortfolioState, RiskManager
from trader.strategy.confirm_entry import ConfirmEntryStrategy, Signal

CRYPTO = ASSETS["crypto"]
P = StrategyParams(allowed_regimes="AB")   # 스킬 원본 대조용(유형 제한 없음)

SKILL_MARKET = os.environ.get("SKILL_MARKET_PY", "")


def _load_skill():
    if not SKILL_MARKET or not Path(SKILL_MARKET).exists():
        pytest.skip("스킬 market.py 경로(SKILL_MARKET_PY) 미설정")
    spec = importlib.util.spec_from_file_location("skill_market", SKILL_MARKET)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_ema_matches_skill_formula():
    s = pd.Series([float(x) for x in range(1, 31)])
    e = ema(s, 9)
    assert e.iloc[:8].isna().all()
    assert e.iloc[8] == pytest.approx(sum(range(1, 10)) / 9)


def test_signal_matches_skill_confirm_entry():
    """같은 데이터에서 스킬 원본 confirm_entry와 신호·손절가가 일치하는지 대조."""
    M = _load_skill()
    strat = ConfirmEntryStrategy(P, CRYPTO)
    checked = signals = 0
    for seed in range(6):
        df = add_indicators(random_walk(400, seed=seed))
        for i in range(100, len(df)):
            w = df.iloc[: i + 1]   # 스킬 실시간 분석(market.py analyze)과 같은 전체 이력 기준
            ref = M.confirm_entry([str(x.date()) for x in w.index], w.high.tolist(), w.low.tolist(),
                                  w.close.tolist(), False, CRYPTO.stop_buffer)["confirmed"]
            ev = strat.evaluate("X", df.iloc[: i + 1], gate_ok=True)
            raw = not any(r.startswith(("5봉", "종가")) for r in ev.reasons) if ev.signal is None else True
            assert raw == ref["signal"], (seed, i, ev.reasons, ref)
            if ev.signal:
                assert ev.signal.stop == pytest.approx(ref["stop"])
                signals += 1
            checked += 1
    assert checked > 1000 and signals > 0


def test_stop_exit_is_minus_one_R():
    pos = Position("X", 100, 95, 106, "B", 10, 5.2, "2025-01-01")
    pos.on_bar(99, 100, 94, 96, None, 0.2, P)
    assert pos.closed and pos.exit_reason == "stop"
    assert pos.realized * 100 / pos.loss_pct == pytest.approx(-1.0)


def test_tp1_then_breakeven_and_trail():
    pos = Position("X", 100, 95, 106, "B", 10, 5.2, "2025-01-01")
    pos.on_bar(101, 107, 100, 106.5, 100, 0.2, P)
    assert pos.tp_hit and pos.remaining == pytest.approx(0.5)
    assert pos.stop == pytest.approx(100.2)
    pos.on_bar(106, 108, 104, 103, 104, 0.2, P)          # 종가 < EMA20 → 트레일링 청산
    assert pos.closed and pos.exit_reason == "trail"
    assert pos.realized == pytest.approx(0.5 * 0.06 + 0.5 * 0.03 - 0.002)


def test_time_stops():
    a = Position("X", 100, 95, 106, "A", 10, 5.2, "d")
    for _ in range(3):
        a.on_bar(100, 101, 99, 100.5, 99, 0.2, P)
    assert a.closed and a.exit_reason == "time3"
    b = Position("X", 100, 95, 106, "B", 10, 5.2, "d")
    for _ in range(3):
        b.on_bar(100, 101, 99, 99.5, 99, 0.2, P)
    assert b.closed and b.exit_reason == "check3"


def test_risk_limits():
    rm = RiskManager(RiskParams(), CRYPTO)
    sigs = [Signal(f"S{i}", None, 100, 97, 106, "B", 3.0, 3.2, 1.8 - i * 0.01) for i in range(8)]
    ok, notes = rm.select(sigs, PortfolioState(0, 0, 0))
    assert len(ok) == 5 and all(s.weight_pct == pytest.approx(15.0) for s in ok)   # 0.5/3.2*100=15.6 → 캡 15
    assert rm.select(sigs, PortfolioState(0, 0, 0, day_pnl_pct=-3.5))[0] == []


def test_backtest_runs_and_accounts():
    data = {f"KRW-S{i}": random_walk(700, seed=i, drift=0.001) for i in range(4)}
    res = run_backtest(data, data["KRW-S0"], Settings(universe=list(data)))
    assert len(res.equity) > 0
    if len(res.trades):
        assert (res.trades["R"] >= -1.0 - 1e-6).all() or (res.trades["exit"] == "stop").any()


class FakeData(DataSource):
    def __init__(self, frames):
        self.frames = frames

    def daily(self, symbol, count=200):
        return self.frames[symbol].iloc[-count:]

    def price(self, symbol):
        return float(self.frames[symbol]["close"].iloc[-1])


def test_engine_paper_cycle(tmp_path):
    # 신호가 나는 시점을 찾아 그 시점까지의 데이터로 엔진 1회 실행
    strat = ConfirmEntryStrategy(P, CRYPTO)
    for seed in range(30):
        df = add_indicators(random_walk(300, seed=seed))
        hit = next((i for i in range(100, 300) if strat.evaluate("KRW-ETH", df.iloc[: i + 1], True).signal), None)
        if hit:
            break
    frames = {"KRW-ETH": df.iloc[: hit + 1][["open", "high", "low", "close", "volume"]]}
    st = Settings(universe=["KRW-ETH"])
    st.strategy = P
    st.market = "US"   # gate_symbol None → 게이트 없이 엔진 경로만 검증
    eng = Engine(st, FakeData(frames), PaperBroker(tmp_path / "acct.json", 10_000_000), tmp_path)
    rep = eng.daily_cycle("2025-01-01")
    assert rep["entries"], rep
    assert "KRW-ETH" in eng.positions
    assert eng.daily_cycle("2025-01-01") == {"skipped": "오늘 이미 실행"}
    eng2 = Engine(st, FakeData(frames), PaperBroker(tmp_path / "acct.json"), tmp_path)   # 재시작 복원
    assert "KRW-ETH" in eng2.positions


def test_exit_logic_matches_skill_manage():
    """같은 진입에서 스킬 backtest.manage와 청산 수익률·사유가 일치하는지 대조."""
    import sys
    _load_skill()
    sys.path.insert(0, str(Path(SKILL_MARKET).parent))
    import backtest as B  # 스킬 scripts/backtest.py
    B.COST["crypto"] = CRYPTO.round_trip_cost_pct
    strat = ConfirmEntryStrategy(P, CRYPTO)
    n = 0
    for seed in range(8):
        raw = random_walk(500, seed=seed, drift=0.001)
        df = add_indicators(raw)
        bars = [(str(d.date()), r.open, r.high, r.low, r.close, r.volume) for d, r in raw.iterrows()]
        S = B.series(bars)
        for i in range(100, len(df) - 25):
            sg = strat.evaluate("X", df.iloc[: i + 1], True).signal
            if not sg:
                continue
            ref = B.manage(S, i, [(sg.entry, 100)], sg.stop, sg.tp1, "crypto", "confirm", sg.regime, B.PARAMS)
            pos = Position("X", sg.entry, sg.stop, sg.tp1, sg.regime, 10, sg.loss_pct, "d")
            k = i
            while not pos.closed:
                k += 1
                r = df.iloc[k]
                pos.on_bar(r.open, r.high, r.low, r.close, r.ema20, CRYPTO.round_trip_cost_pct, P)
            assert ref is not None
            assert pos.realized == pytest.approx(ref["ret"], abs=1e-9), (seed, i, pos.exit_reason, ref["why"])
            assert pos.exit_reason == ref["why"]
            n += 1
    assert n >= 10
