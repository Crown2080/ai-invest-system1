"""명령줄 진입점: python -m trader <명령>

  fetch     업비트 일봉을 CSV로 저장
  backtest  CSV(또는 --synthetic) 데이터로 포트폴리오 백테스트
  scan      지금 시점 신호만 점검(주문 없음)
  paper     모의 매매(실주문 없음) — --once 1회 판정 / 생략 시 상시 실행
  live      실주문 — --i-understand-the-risk 플래그와 API 키 환경변수 필요
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd

from .config import Settings


def _settings(args) -> Settings:
    s = Settings()
    if getattr(args, "symbols", None):
        s.universe = args.symbols
    if getattr(args, "skill_default", False):   # 스킬 원 규칙: 유형 A·B + BTC 게이트
        s.strategy.allowed_regimes, s.strategy.use_market_gate = "AB", True
    return s


def cmd_fetch(args):
    from .data.csv_store import CsvStore
    from .data.upbit import UpbitData
    src, store = UpbitData(), CsvStore(args.out)
    syms = sorted(set(_settings(args).universe) | {"KRW-BTC"})
    for s in syms:
        df = src.daily(s, args.days + 1).iloc[:-1]   # 마지막 봉은 진행 중(미완성) → 제외
        print(f"{s}: {len(df)}봉 {df.index[0].date()}~{df.index[-1].date()} → {store.save(s, df)}")


def cmd_backtest(args):
    from .backtest import max_consecutive_losses, run_backtest
    st = _settings(args)
    if args.synthetic:
        from .data.synthetic import random_walk
        data = {s: random_walk(1200, seed=i, drift=0.0008) for i, s in enumerate(st.universe)}
        gate = data.get("KRW-BTC") if st.strategy.use_market_gate else None
        print("※ 합성 데이터: 코드 동작 확인용이며 성과 판단 근거가 아님")
    else:
        from .data.csv_store import CsvStore
        store = CsvStore(args.data)
        data = {s: store.daily(s) for s in st.universe if store.path(s).exists()}
        missing = [s for s in st.universe if s not in data]
        if missing:
            print(f"CSV 없음(제외): {missing}")
        gate = store.daily("KRW-BTC") if store.path("KRW-BTC").exists() else None
        if not st.strategy.use_market_gate:
            gate = None
        elif gate is None:
            print("경고: KRW-BTC.csv 없음 → 시장 게이트 미적용")
    res = run_backtest(data, gate, st, start=args.start, entry_mode=args.entry_mode)
    eq = res.equity
    split = eq.index[int(len(eq) * args.split)] if len(eq) else None
    out = {"전체": res.stats(),
           f"앞 구간(~{split.date() if split is not None else '-'})": res.stats(end=split),
           "뒤 구간": res.stats(start=split),
           "최대 연속 손실": max_consecutive_losses(res.trades)}
    if len(res.trades):
        out["청산 사유"] = res.trades["exit"].value_counts().to_dict()
        out["유형별 평균R"] = res.trades.groupby("regime")["R"].agg(["count", "mean"]).round(3).to_dict("index")
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    if args.trades_out:
        res.trades.to_csv(args.trades_out, index=False, encoding="utf-8-sig")
        print(f"거래 내역 저장: {args.trades_out}")


def cmd_scan(args):
    from .data.upbit import UpbitData
    from .indicators import add_indicators, uptrend
    from .strategy.confirm_entry import ConfirmEntryStrategy
    st, src = _settings(args), UpbitData()
    sp = st.strategy
    g = add_indicators(src.daily("KRW-BTC", 200), sp.ema_fast, sp.trail_ema).iloc[-1]
    gate = uptrend(g.close, g.ema20, g.ema60) or not sp.use_market_gate
    print(f"BTC 게이트({'사용' if sp.use_market_gate else '미사용'}): {'통과' if uptrend(g.close, g.ema20, g.ema60) else '미통과'} (종가 {g.close:,.0f}, EMA20 {g.ema20:,.0f}, EMA60 {g.ema60:,.0f})")
    strat = ConfirmEntryStrategy(sp, st.asset_profile)
    for s in st.universe:
        ev = strat.evaluate(s, add_indicators(src.daily(s, 200), sp.ema_fast, sp.trail_ema), gate)
        if ev.signal:
            x = ev.signal
            print(f"{s}: 신호(잠정) 진입 {x.entry:,.4g} 손절 {x.stop:,.4g}({x.stop_pct:.2f}%) "
                  f"익절1 {x.tp1:,.4g} R:R {x.rr:.2f} 유형 {x.regime}")
        else:
            print(f"{s}: 없음 — {', '.join(ev.reasons)}")


def _engine(args, live: bool):
    from .data.upbit import UpbitData
    from .engine import Engine
    st = _settings(args)
    if live:
        from .broker.upbit import UpbitBroker
        broker = UpbitBroker()
    else:
        from .broker.paper import PaperBroker
        broker = PaperBroker(Path(args.state) / "paper_account.json", initial_cash=args.cash)
    return Engine(st, UpbitData(), broker, args.state)


def cmd_run(args, live: bool):
    if live and not args.i_understand_the_risk:
        sys.exit("실주문은 --i-understand-the-risk 플래그가 필요합니다. 먼저 paper 모드로 검증하세요.")
    eng = _engine(args, live)
    if args.once:
        print(json.dumps(eng.daily_cycle(), ensure_ascii=False, indent=2, default=str))
    else:
        eng.loop(args.interval)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="trader", description="확인 진입 자동매매(코인 우선)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(p):
        p.add_argument("--symbols", nargs="+", help="종목(예: KRW-BTC KRW-ETH). 기본: 메이저 8종")
        p.add_argument("--skill-default", action="store_true", help="스킬 원 규칙(유형 A·B + BTC 게이트)으로 실행")

    p = sub.add_parser("fetch"); add_common(p)
    p.add_argument("--days", type=int, default=1300); p.add_argument("--out", default="data")
    p = sub.add_parser("backtest"); add_common(p)
    p.add_argument("--data", default="data"); p.add_argument("--synthetic", action="store_true")
    p.add_argument("--start"); p.add_argument("--split", type=float, default=0.6)
    p.add_argument("--trades-out")
    p.add_argument("--entry-mode", choices=["close", "next_open"], default="close",
                   help="close=신호 봉 종가 체결(기본) / next_open=다음 봉 시가 체결(보수 점검)")
    p = sub.add_parser("scan"); add_common(p)
    for name in ("paper", "live"):
        p = sub.add_parser(name); add_common(p)
        p.add_argument("--state", default=f"state_{name}")
        p.add_argument("--once", action="store_true"); p.add_argument("--interval", type=int, default=60)
        if name == "paper":
            p.add_argument("--cash", type=float, default=10_000_000)
        else:
            p.add_argument("--i-understand-the-risk", action="store_true")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("trader.log", encoding="utf-8")])
    pd.set_option("display.width", 160)
    {"fetch": cmd_fetch, "backtest": cmd_backtest, "scan": cmd_scan,
     "paper": lambda a: cmd_run(a, False), "live": lambda a: cmd_run(a, True)}[args.cmd](args)


if __name__ == "__main__":
    main()
