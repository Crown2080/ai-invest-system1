#!/usr/bin/env python3
"""소량단타 스캐너 v1.1 (2026-12-07, v4.1 슬롯 재설계) — 국내 대형주·지수 ETF 극단 과매도 1~3거래일 단타.

원천: 네이버 증권 API(현재가·체결 시각, 일봉). 표준 라이브러리만 사용. market.py를 같은 폴더에서 import.

사용법
  python3 scalp_scan.py                         # 기본 유니버스 스캔
  python3 scalp_scan.py 005930 069500 ...       # 지정 종목
  python3 scalp_scan.py --seed 10000000         # 계좌 규모(원)를 주면 주문 수량·주문표까지 계산(권장: 항상 지정)
  옵션: --json

규칙(백테스트 C-E2-X2-5, references/backtest-scalp-2026-12.md)
  신호  : EMA20<EMA60 그리고 20일 이격도 ≤90(ETF 95) 그리고 RSI14 ≤30 그리고 종가 < 볼린저(20,2) 하단 — 4개 모두
  진입  : 1차 50% = 신호 봉 종가(종가 단일가 15:20~15:30), 2차 50% = 1차 -2%(ETF -1.5%) 지정가, 3거래일 유효
  익절  : 실제 평균가 +3%(ETF +2%) 지정가 전량(한 번에)
  손절  : 계획 평균가 -5% 장중 이탈 즉시(갭이면 시가)
  타임  : 진입 후 3거래일째 종가 전량 청산
  비중  : 종목당 4%(1·2차 각 2%), 동시 10종목·총 40% 이내(1회 손실 약 0.21%) — v4.1 정수 주 시뮬레이션(시드 1천만 원)
  가격  : 2차 지정가·손절가는 KRX 호가단위로 내림, 익절가는 올림. 1차 차수 금액으로 1주를 못 사면 제외(1주 불가)
"""
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market as M

VERSION = "소량단타 v1.1 (ai협업트레이딩스킬 2026-12-08 v4.4)"
ETFS = ["069500", "102110", "091160", "229200"]
STOCKS = ("005930 000660 373220 207940 005380 000270 068270 105560 055550 035420 012450 005490 028260 006400 "
          "051910 035720 012330 086790 032830 015760 033780 003550 034730 096770 017670 030200 009150 018260 "
          "066570 010130 011200 329180 042660 009540 316140 138040 024110 000810 010950 034020 047050 259960 "
          "352820 323410 011170 090430").split()
UNIVERSE = ETFS + STOCKS  # 2026-12-07 v4 재검증 유니버스(국내 ETF 4 + 코스피 대형주 46), backtest-scalp-2026-12.md 8절
BACKTESTED = set(UNIVERSE) | {"051900", "036570", "003670"}
COST = {"stock": 0.35, "etf": 0.25}
P = {"disp": {"stock": 90.0, "etf": 95.0}, "rsi": 30.0, "step2": {"stock": 2.0, "etf": 1.5},
     "tp": {"stock": 3.0, "etf": 2.0}, "stop": 5.0, "hold": 3, "risk": 0.25, "cap": 4.0,
     "max_pos": 10, "max_exp": 40.0}  # v4.1: 2종목×9.35%는 실전 기대값 ≈0(신호 군집) → 10종목×4%


def tick(px, kind):
    """KRX 호가가격단위(2023-01-25 개편). ETF·ETN은 5원(2,000원 미만 1원 여부는 미확인 — 대상 ETF는 모두 2,000원 이상)."""
    if kind == "etf":
        return 5
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if px < lim:
            return t
    return 1000


def floor_t(px, kind):
    t = tick(px, kind); return int(px // t * t)


def ceil_t(px, kind):
    t = tick(px, kind); return int(-(-px // t) * t)


def sma(a, n):
    return sum(a[-n:]) / n


def sd(a, n):
    w = a[-n:]; m = sum(w) / n
    return (sum((x - m) ** 2 for x in w) / n) ** 0.5


def conds(c, kind):
    e20, e60 = M.ema(c, 20), M.ema(c, 60)
    s20 = sma(c, 20); lo = s20 - 2 * sd(c, 20)
    disp = c[-1] / s20 * 100; r = M.rsi(c, 14)
    return {"EMA20<EMA60": e20 < e60, f"이격도≤{P['disp'][kind]:.0f}": disp <= P["disp"][kind],
            "RSI14≤30": r <= P["rsi"], "종가<볼린저 하단": c[-1] < lo}, \
           {"EMA20": round(e20, 2), "EMA60": round(e60, 2), "SMA20": round(s20, 2), "BB_lower": round(lo, 2),
            "disparity20": round(disp, 2), "RSI14": round(r, 2)}


def trigger_price(prev_c, kind, hi, only=None):
    """오늘 종가가 x일 때 조건(only=조건 이름이면 그 조건만, None이면 4조건 모두)이 성립하는 최고가.
    전일까지 데이터는 고정, 이분 탐색. 현재가의 50%까지 내려도 안 되면 None(1거래일 안에는 불가)."""
    def ok(x):
        cd = conds(prev_c + [x], kind)[0]
        return cd[only] if only else all(cd.values())
    lo_p = hi * 0.5
    if not ok(lo_p):
        return None
    a, b = lo_p, hi
    if ok(b):
        return b
    for _ in range(40):
        m = (a + b) / 2
        a, b = (m, b) if ok(m) else (a, m)
    return a


def plan(px, kind):
    px = floor_t(px, kind)
    e2 = floor_t(px * (1 - P["step2"][kind] / 100), kind)
    avg = (px + e2) / 2
    stop = floor_t(avg * (1 - P["stop"] / 100), kind)
    tp_full = ceil_t(avg * (1 + P["tp"][kind] / 100), kind)
    tp_1only = ceil_t(px * (1 + P["tp"][kind] / 100), kind)
    loss = P["stop"] + COST[kind]
    w = min(P["risk"] / loss * 100, P["cap"])
    return {"1차(50%) 종가": round(px), "2차(50%) 지정가": round(e2), "계획 평균가": round(avg),
            "익절(전량, 2차 체결 시)": round(tp_full), "익절(전량, 1차만 체결 시)": round(tp_1only),
            "손절(장중 이탈)": round(stop), "손절폭%(계획평균가 대비)": P["stop"],
            "1R(비용 포함)%": round(loss, 2), "권장 비중%": round(w, 2),
            "1회 손실 한도%(계좌)": P["risk"], "타임스탑": f"진입 후 {P['hold']}거래일째 종가 청산",
            "가격순서 OK": tp_1only > px > e2 > stop, "호가단위": tick(px, kind)}


def scan(code, seed=None):
    q = M.kr_quote(code)
    kind = "etf" if q["type"] == "KR_ETF" else "stock"
    bars = M.kr_bars(code, 160)
    today = M.now_kst().strftime("%Y-%m-%d")
    # v4.1: 네이버 marketStatus는 15:30 이후에도 넥스트레이드(NXT) 애프터마켓 때문에 OPEN으로 나온다.
    # KRX 정규장 상태는 시계로 판정한다(평일 09:00~15:30). 오늘 봉이 없으면 휴장으로 본다.
    now = M.now_kst(); hm = now.hour * 100 + now.minute
    has_today = bool(bars) and bars[-1][0] == today
    partial = has_today and now.weekday() < 5 and 900 <= hm < 1530
    closed_today = has_today and not partial and hm >= 1530
    after_window = closed_today and hm >= 1600  # 시간외 종가(15:40~16:00) 종료 → 확정 신호도 만료
    c = [b[4] for b in bars]
    if partial:
        c[-1] = q["price"]
    prev = c[:-1] if (partial or closed_today) else c
    cd, val = conds(c, kind)
    sig = all(cd.values())
    if partial:
        state = "잠정 신호 — 오늘 종가 확인 시 종가 단일가 매수" if sig else "신호 없음(장중 기준)"
    elif closed_today:
        state = (("확정 신호 — 시간외 종가(15:40~16:00) 시간 지남 → 만료" if after_window else
                  "확정 신호 — 시간외 종가(15:40~16:00)만 가능, 놓치면 만료") if sig else "신호 없음(오늘 종가 기준)")
    else:
        state = "장전 — 전일 신호는 만료(추격 금지), 오늘 종가 조건만 감시"
    hi = max(c[-1], prev[-1]) * 1.2
    trig = trigger_price(prev, kind, hi)
    each = {}
    for k in cd:
        t = trigger_price(prev, kind, hi, k)
        each[k] = {"가격": round(t), "현재가 대비%": round((t / q["price"] - 1) * 100, 2)} if t else "1거래일 내 불가"
    out = {"symbol": f"KR:{code}", "name": q["name"], "kind": kind, "price": q["price"],
           "change_pct": q["change_pct"], "traded_at_kst": q["traded_at_kst"], "tag": q["tag"],
           "fresh": q["fresh"], "backtested": code in BACKTESTED, "conditions": cd, "values": val,
           "signal": sig, "state": state,
           "진입 가능 최고 종가(나머지 조건 고정 가정)": round(trig) if trig else None,
           "현재가 대비%": round((trig / q["price"] - 1) * 100, 2) if trig else None,
           "조건별 오늘 종가 기준가": each,
           "해석": None if trig else "4조건 동시 충족 불가 — RSI 등은 며칠 연속 하락이 필요(전일까지 고정 가정)"}
    base = q["price"] if sig else trig
    if sig and partial:
        sstate, verdict = "잠정", "조건부 매수"
    elif sig and closed_today and not after_window:
        sstate, verdict = "확정", "매수 가능"
    elif sig and closed_today:
        sstate, verdict = "만료", "대기"
    else:
        sstate, verdict = ("만료" if (not partial and not closed_today and all(conds(c, kind)[0].values())) else "없음"), "대기"
    if code not in BACKTESTED:
        verdict = "대기" if verdict == "대기" else "금지"
        out["주의"] = "백테스트 범위 밖 종목 — 매수 판정 없음"
    out["판정(제안)"] = verdict
    if base:
        pl = plan(base, kind)
        if seed:
            amt = seed * pl["권장 비중%"] / 100
            q1 = int(amt / 2 // pl["1차(50%) 종가"]); q2 = int(amt / 2 // pl["2차(50%) 지정가"])
            pl["차수 금액(원)"] = round(amt / 2)
            pl["주문 수량(1차/2차)"] = [q1, q2]
            pl["실제 투입(원, 2차 체결 시)"] = q1 * pl["1차(50%) 종가"] + q2 * pl["2차(50%) 지정가"]
            if q1 == 0:
                pl["시드 부족"] = "1차 차수 금액으로 1주 불가 — 제외(백테스트도 같은 경우 거래 안 함)"
                if verdict in ("매수 가능", "조건부 매수"):
                    verdict = "대기"; out["판정(제안)"] = "대기(1주 불가 — 제외)"
        out["plan(" + ("현재가 기준" if sig else "트리거가 기준, 참고") + ")"] = pl
        out["plan_check_input"] = {"strategy": "scalp", "name": q["name"], "symbol": f"KR:{code}",
                                   "asset": "kr_etf" if kind == "etf" else "kr_stock", "current": q["price"],
                                   "entries": [pl["1차(50%) 종가"], pl["2차(50%) 지정가"]],
                                   "stop": pl["손절(장중 이탈)"], "tp": pl["익절(전량, 2차 체결 시)"],
                                   "signal_state": sstate, "verdict": verdict}
    return out


def main():
    a = sys.argv[1:]
    js = "--json" in a; a = [x for x in a if x != "--json"]
    seed = None
    if "--seed" in a:
        i = a.index("--seed"); seed = float(a[i + 1]); del a[i:i + 2]
    codes = [x.split(":")[-1] for x in a] or UNIVERSE
    res = []
    for code in codes:
        try:
            res.append(scan(code, seed))
        except Exception as e:  # noqa
            res.append({"symbol": f"KR:{code}", "error": str(e)})
    sig = [r for r in res if r.get("signal")]
    order = []
    if seed:
        buys = sorted([r for r in sig if str(r.get("판정(제안)", "")).startswith(("매수 가능", "조건부 매수"))],
                      key=lambda r: (r["kind"] != "etf", r["values"]["disparity20"]))
        for r in buys[:P["max_pos"]]:
            pl = next(v for k, v in r.items() if k.startswith("plan("))
            order.append({"종목": f'{r["name"]}({r["symbol"][3:]})', "판정": r["판정(제안)"],
                          "1차 종가 매수": f'{pl["1차(50%) 종가"]:,}원 × {pl["주문 수량(1차/2차)"][0]}주',
                          "2차 지정가(3거래일)": f'{pl["2차(50%) 지정가"]:,}원 × {pl["주문 수량(1차/2차)"][1]}주',
                          "익절 지정가": f'2차 체결 시 {pl["익절(전량, 2차 체결 시)"]:,}원 / 1차만 {pl["익절(전량, 1차만 체결 시)"]:,}원',
                          "손절(장중 이탈)": f'{pl["손절(장중 이탈)"]:,}원', "타임스탑": "진입 후 3거래일째 종가"})
    near = sorted([r for r in res if not r.get("signal") and r.get("현재가 대비%") is not None],
                  key=lambda r: -r["현재가 대비%"])
    print(json.dumps({"version": VERSION, "run_at": M.now_kst().strftime("%Y-%m-%d %H:%M:%S KST"),
                      "signals": [r["symbol"] for r in sig],
                      "closest_to_trigger": [(r["symbol"], r["name"], r["현재가 대비%"]) for r in near[:5]],
                      "portfolio_rule": f"동시 {P['max_pos']}종목·총 {P['max_exp']}% 이내(종목당 {P['cap']}%), 신호가 넘치면 ETF 우선 → 이격도 낮은 순(더 과매도)",
                      "주문표": order if seed else "--seed 계좌금액을 주면 주문표를 만든다",
                      "result": res}, ensure_ascii=False, indent=None if js else 1))


if __name__ == "__main__":
    main()
