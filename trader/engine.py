"""실전/모의 실행 엔진.

- daily_cycle(): 일봉 마감 직전(코인 08:55 KST) 1회 — 보유 종목 종가 판정(트레일링·타임 스탑) → 신규 신호 → 주문
- intraday_check(): 주기적(기본 60초) — 손절·1차 익절 가격 감시
- 상태(포지션·연속 손실·당일 시작 평가액)는 state_dir/state.json에 저장되어 재시작해도 이어진다.
- state_dir/STOP 파일이 있으면 신규 진입을 하지 않는다(보유 포지션 청산 관리는 계속).
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .broker.base import Broker
from .config import MIN_TURNOVER_24H_KRW, Settings
from .data.base import DataSource
from .indicators import add_indicators, uptrend
from .position import Position
from .risk import PortfolioState, RiskManager
from .strategy.confirm_entry import ConfirmEntryStrategy

KST = timezone(timedelta(hours=9))
log = logging.getLogger("trader")


def notify(msg: str) -> None:
    """텔레그램 알림(선택). TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 환경변수가 있을 때만."""
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    log.info(msg)
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          json={"chat_id": chat, "text": msg}, timeout=10)
        except requests.RequestException as e:
            log.warning("텔레그램 전송 실패: %s", e)


class Engine:
    def __init__(self, settings: Settings, data: DataSource, broker: Broker, state_dir: str | Path):
        self.st, self.data, self.broker = settings, data, broker
        self.sp, self.ap = settings.strategy, settings.asset_profile
        self.strategy = ConfirmEntryStrategy(self.sp, self.ap)
        self.risk = RiskManager(settings.risk, self.ap)
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.state = self._load()

    # ------------------------------------------------------------------ 상태
    def _load(self) -> dict:
        if self.state_file.exists():
            s = json.loads(self.state_file.read_text(encoding="utf-8"))
            s["positions"] = {k: Position.from_dict(v) for k, v in s["positions"].items()}
            return s
        return {"positions": {}, "consecutive_losses": 0, "day_start_equity": None, "last_daily": None}

    def _save(self) -> None:
        s = dict(self.state)
        s["positions"] = {k: v.to_dict() for k, v in self.state["positions"].items()}
        self.state_file.write_text(json.dumps(s, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    @property
    def positions(self) -> dict[str, Position]:
        return self.state["positions"]

    def _journal(self, row: dict) -> None:
        with open(self.dir / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    # ------------------------------------------------------------------ 주문 실행
    def _execute(self, pos: Position, actions, ref_price: float) -> None:
        for a in actions:
            held = self.broker.holdings().get(pos.symbol, 0.0)
            qty = held if pos.closed else min(pos.qty * a.fraction, held)
            if qty <= 0:
                log.warning("%s 매도 수량 없음(보유 %s)", pos.symbol, held)
                continue
            fill = self.broker.sell_qty(pos.symbol, qty, ref_price)
            notify(f"[매도] {pos.symbol} {a.reason} {fill.qty:.6g}개 @ {fill.price:,.4g}")
            self._journal({"t": datetime.now(KST), "side": "sell", "symbol": pos.symbol, "reason": a.reason,
                           "qty": fill.qty, "price": fill.price, "fee": fill.fee})
        if pos.closed:
            self.state["consecutive_losses"] = self.state["consecutive_losses"] + 1 if pos.realized <= 0 else 0
            notify(f"[청산 완료] {pos.symbol} {pos.exit_reason} 수익률 {pos.realized*100:.2f}% "
                   f"(R {pos.realized*100/pos.loss_pct:.2f})")
            del self.positions[pos.symbol]

    # ------------------------------------------------------------------ 장중 감시
    def intraday_check(self) -> None:
        for sym, pos in list(self.positions.items()):
            price = self.data.price(sym)
            acts = pos.check_price(price, self.ap.round_trip_cost_pct, p=self.sp)
            if acts:
                self._execute(pos, acts, price)
        self._save()

    # ------------------------------------------------------------------ 일일 판정
    def daily_cycle(self, today: str | None = None) -> dict:
        today = today or datetime.now(KST).strftime("%Y-%m-%d")
        if self.state.get("last_daily") == today:
            return {"skipped": "오늘 이미 실행"}
        report = {"date": today, "exits": [], "entries": [], "rejected": []}
        cost = self.ap.round_trip_cost_pct

        # 1) 보유 종목: 현재가로 손절/익절 → 마감 직전 종가 판정
        for sym, pos in list(self.positions.items()):
            df = add_indicators(self.data.daily(sym, 200), self.sp.ema_fast, self.sp.trail_ema)
            price = float(df["close"].iloc[-1])
            acts = pos.check_price(price, cost, p=self.sp)
            tp_now = any(a.reason == "tp1" for a in acts)
            if not pos.closed:
                acts += pos.on_close(price, df[f"ema{self.sp.trail_ema}"].iloc[-1], cost, self.sp, tp_now)
            if acts:
                report["exits"] += [f"{sym} {a.reason}" for a in acts]
                self._execute(pos, acts, price)

        # 2) 평가액·차단 장치
        prices = {s: self.data.price(s) for s in set(self.broker.holdings()) | set(self.positions)}
        equity = self.broker.equity(prices)
        if not self.state.get("day_start_equity"):
            self.state["day_start_equity"] = equity
        day_pnl = (equity / self.state["day_start_equity"] - 1) * 100

        if (self.dir / "STOP").exists():
            report["rejected"].append("STOP 파일 존재 — 신규 진입 중단")
        else:
            # 3) 시장 게이트
            gate_ok = True
            gsym = self.st.market_profile.gate_symbol
            if gsym and self.sp.use_market_gate:
                g = add_indicators(self.data.daily(gsym, 200), self.sp.ema_fast, self.sp.trail_ema).iloc[-1]
                gate_ok = uptrend(g.close, g.ema20, g.ema60)
            report["gate_ok"] = gate_ok
            # 4) 거래 가능 종목 → 신호
            cands = [s for s in self.st.universe if s not in self.positions]
            ok = self.data.tradable(cands, MIN_TURNOVER_24H_KRW) if hasattr(self.data, "tickers") \
                else {s: None for s in cands}
            sigs = []
            for s in cands:
                if ok.get(s):
                    report["rejected"].append(f"{s}: {ok[s]}"); continue
                df = add_indicators(self.data.daily(s, 200), self.sp.ema_fast, self.sp.trail_ema)
                ev = self.strategy.evaluate(s, df, gate_ok)
                if ev.signal:
                    sigs.append(ev.signal)
                else:
                    report["rejected"].append(f"{s}: {', '.join(ev.reasons)}")
            state = PortfolioState(
                count=len(self.positions),
                exposure_pct=sum(p.weight_pct * p.remaining for p in self.positions.values()),
                open_risk_pct=sum(p.weight_pct * p.loss_pct / 100 for p in self.positions.values() if not p.tp_hit),
                day_pnl_pct=day_pnl, consecutive_losses=self.state["consecutive_losses"])
            approved, why = self.risk.select(sigs, state)
            report["rejected"] += why
            # 5) 주문
            for sg in approved:
                amount = equity * sg.weight_pct / 100
                if amount < self.st.risk.min_order_krw or amount > self.broker.cash():
                    report["rejected"].append(f"{sg.symbol}: 주문금액 {amount:,.0f} 불가(최소/현금)"); continue
                fill = self.broker.buy_amount(sg.symbol, amount, sg.entry)
                if fill.qty <= 0:
                    report["rejected"].append(f"{sg.symbol}: 체결 없음"); continue
                entry = fill.price
                pos = Position(sg.symbol, entry, sg.stop, entry * (1 + self.ap.tp1_min_pct / 100), sg.regime,
                               sg.weight_pct, sg.loss_pct, today, qty=fill.qty)
                self.positions[sg.symbol] = pos
                report["entries"].append(f"{sg.symbol} {sg.weight_pct:.1f}% @ {entry:,.4g} "
                                         f"손절 {sg.stop:,.4g} 익절1 {pos.tp1:,.4g} 유형 {sg.regime}")
                notify(f"[매수] {report['entries'][-1]}")
                self._journal({"t": datetime.now(KST), "side": "buy", "symbol": sg.symbol, "qty": fill.qty,
                               "price": entry, "fee": fill.fee, "stop": sg.stop, "tp1": pos.tp1,
                               "regime": sg.regime, "weight_pct": sg.weight_pct})

        report["equity"] = round(equity)
        report["day_pnl_%"] = round(day_pnl, 2)
        self.state["day_start_equity"] = self.broker.equity(
            {s: self.data.price(s) for s in set(self.broker.holdings()) | set(self.positions)})
        self.state["last_daily"] = today
        self._save()
        self._journal({"t": datetime.now(KST), "daily": report})
        return report

    # ------------------------------------------------------------------ 상시 실행
    def loop(self, interval: int = 60) -> None:
        hh, mm = map(int, self.st.market_profile.decision_kst.split(":"))
        notify(f"엔진 시작: 판정 {hh:02d}:{mm:02d} KST, 감시 {interval}초")
        while True:
            try:
                now = datetime.now(KST)
                # 업비트 일봉은 09:00 KST 시작 → 08:55 판정분은 '전일 날짜' 봉의 마감 직전
                decision = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                day_key = now.strftime("%Y-%m-%d")
                if now >= decision and self.state.get("last_daily") != day_key \
                        and now < decision + timedelta(minutes=4):
                    notify(f"일일 판정: {json.dumps(self.daily_cycle(day_key), ensure_ascii=False)}")
                else:
                    self.intraday_check()
            except Exception as e:  # 네트워크 오류 등: 기록 후 계속
                log.exception("루프 오류: %s", e)
                notify(f"[오류] {e}")
            time.sleep(interval)
