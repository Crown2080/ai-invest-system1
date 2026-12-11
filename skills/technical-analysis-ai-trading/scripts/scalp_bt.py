"""소량단타 규칙 백테스트 (표준 라이브러리만 사용).

데이터: 같은 폴더 backtest.py fetch 결과(data.json). 신호는 그날 종가까지의 데이터만 사용.
  python3 backtest.py fetch data.json   # 국내 17·미국 19·코인 8 일봉 수집(코인은 이 스크립트에서 제외)
체결: 신호 봉 종가(국내 종가 단일가 / 미국 MOC). 같은 봉 손절·익절이면 손절 우선(보수적).

사용법
  python3 scalp_bt.py data.json grid [AB|C] [KR|US|ALL]   # 사전 정의 변형 18개 × 셋업
      셋업 A = 엔벨로프(21) 하단 -8%(ETF -4%) / B = 상승추세 + RSI(2) ≤10 / C = 채택(BNF 4조건)
      진입 E1 = 종가 일괄, E2 = 종가 50% + 지정가 50%(-2%, ETF -1.5%)
      청산 X1 = 종가>SMA5 / X2 = +3%(ETF +2%) 전량 지정가 / X3 = X2에서 50% + 잔량 X1, 본절 상향
      손절 2·3·5% (계획 평균가 대비), 타임 스탑 3거래일
  python3 scalp_bt.py data.json one SETUP ENTRY EXIT STOP [KR|US|ALL] [--buf=0.1]
      --buf: 지정가 체결 보수 가정(%) — 2차 매수·익절 지정가를 가격이 buf만큼 더 지나가야 체결로 인정
       예) python3 scalp_bt.py data.json one A E1 X2 3 KR
"""
import json, sys
from datetime import datetime, timezone, timedelta

TODAY = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")  # 당일 미완성 봉 제외

COST = {"kr_stock": 0.35, "kr_etf": 0.25, "us_stock": 0.35, "us_etf": 0.35}   # 왕복, 슬리피지 편도 0.05% 포함
ETF = {"069500", "102110", "229200", "091160", "SPY", "QQQ", "IWM", "SMH", "XLF"}
LOSERS = {"051900", "036570", "035720", "006400", "003670", "INTC", "PYPL", "NKE", "BA", "PFE"}
SPLIT = "2025-04-01"
ENV = {"stock": 8.0, "etf": 4.0}          # 엔벨로프(21) 하단 이격 %
TP = {"stock": 3.0, "etf": 2.0}           # 고정 익절 %
STEP2 = {"stock": 2.0, "etf": 1.5}        # 2분할 2차 지정가(1차 대비 -%)
HOLD = 3                                  # 타임 스탑(거래일)
FILL_BUF = 0.0                            # 지정가 체결 보수 가정 %: 2차 매수는 저가 ≤ 지정가×(1-buf), 익절은 고가 ≥ 익절가×(1+buf)일 때만 체결


def sma_s(c, n):
    out, s = [None] * len(c), 0.0
    for i, x in enumerate(c):
        s += x
        if i >= n:
            s -= c[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def rsi_s(c, n):
    out = [None] * len(c)
    ag = al = None
    for i in range(1, len(c)):
        g, l = max(c[i] - c[i - 1], 0), max(c[i - 1] - c[i], 0)
        if i < n:
            continue
        if i == n:
            ag = sum(max(c[k] - c[k - 1], 0) for k in range(1, n + 1)) / n
            al = sum(max(c[k - 1] - c[k], 0) for k in range(1, n + 1)) / n
        else:
            ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def ema_s(c, n):
    out, k = [None] * len(c), 2 / (n + 1)
    if len(c) < n:
        return out
    e = sum(c[:n]) / n; out[n - 1] = e
    for i in range(n, len(c)):
        e = c[i] * k + e * (1 - k); out[i] = e
    return out


def prep(bars):
    d = [b[0] for b in bars]; o, h, l, c = ([b[i] for b in bars] for i in range(1, 5))
    return {"d": d, "o": o, "h": h, "l": l, "c": c, "s5": sma_s(c, 5), "s21": sma_s(c, 21),
            "s60": sma_s(c, 60), "e20": ema_s(c, 20), "e60": ema_s(c, 60), "r2": rsi_s(c, 2),
            "s20": sma_s(c, 20), "r14": rsi_s(c, 14), "sd20": sd_s(c, 20)}


def sd_s(c, n):
    out = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1:i + 1]; m = sum(w) / n
        out[i] = (sum((x - m) ** 2 for x in w) / n) ** 0.5
    return out


def signal(S, i, setup, kind):
    c = S["c"][i]
    if None in (S["s21"][i], S["s60"][i], S["r2"][i], S["e60"][i]):
        return False
    if setup == "A":   # BNF 단타: 엔벨로프(21) 하단 이탈 + 당일 하락 마감이 아닐 것(투매 당일 회피 X → 단순화: 조건 1개)
        return c <= S["s21"][i] * (1 - ENV[kind] / 100)
    if setup == "B":   # 눌림목 단타: 상승 추세(EMA20>EMA60, 종가>SMA60) + RSI(2) ≤ 10
        return S["e20"][i] > S["e60"][i] and c > S["s60"][i] and S["r2"][i] <= 10
    if setup == "C":   # 기존 스킬 BNF 조건 그대로: 역배열 + 이격도 ≤90(ETF 95) + RSI14 ≤30 + 종가 < 볼린저 하단
        if None in (S["s20"][i], S["r14"][i], S["sd20"][i], S["e20"][i]):
            return False
        disp = c / S["s20"][i] * 100
        return (S["e20"][i] < S["e60"][i] and disp <= (95 if kind == "etf" else 90) and S["r14"][i] <= 30
                and c < S["s20"][i] - 2 * S["sd20"][i])
    return False


def trade(S, i, entry_mode, exit_mode, stop_pct, kind, cost):
    """반환: (수익률 %, 최대손실 기준 %) 또는 None(데이터 끝)."""
    e1 = S["c"][i]
    fills = [(e1, 0.5 if entry_mode == "E2" else 1.0)]
    e2 = e1 * (1 - STEP2[kind] / 100)
    plan_avg = (e1 + e2) / 2 if entry_mode == "E2" else e1
    stop = plan_avg * (1 - stop_pct / 100)
    risk_pct = stop_pct + cost                      # 1R (계획 전량 체결 기준)
    rem, real, half_done = 1.0, 0.0, False
    for k in range(i + 1, min(i + 1 + HOLD, len(S["c"]))):
        o, h, l, c = S["o"][k], S["h"][k], S["l"][k], S["c"][k]
        if entry_mode == "E2" and len(fills) == 1 and l <= e2 * (1 - FILL_BUF / 100):
            fills.append((min(o, e2), 0.5))
        q = sum(w for _, w in fills); avg = sum(p * w for p, w in fills) / q
        tp_px = avg * (1 + TP[kind] / 100)
        cur_stop = avg * (1 + cost / 100) if half_done else stop
        if l <= cur_stop:
            px = min(o, cur_stop)
            r = real + rem * (px / avg - 1) * 100
            return (r * q - cost * q, risk_pct, "stop" if not half_done else "BE", k - i)
        if exit_mode in ("X2", "X3") and not half_done and h >= tp_px * (1 + FILL_BUF / 100):
            px = max(o, tp_px)
            if exit_mode == "X2":
                return (((px / avg - 1) * 100) * q - cost * q, risk_pct, "tp", k - i)
            real += 0.5 * (px / avg - 1) * 100; rem = 0.5; half_done = True
            continue
        if exit_mode in ("X1", "X3") and S["s5"][k] is not None and c > S["s5"][k]:
            r = real + rem * (c / avg - 1) * 100
            return (r * q - cost * q, risk_pct, "sma5", k - i)
        if k - i >= HOLD:
            r = real + rem * (c / avg - 1) * 100
            return (r * q - cost * q, risk_pct, "time", k - i)
    return None


def run(data, setup, entry, exit_, stop, market="KR"):
    tr = []
    for key, v in data.items():
        mk, sym = key.split(":")
        if mk == "CRYPTO" or sym == "^VIX" or (market != "ALL" and mk != market):
            continue
        kind = "etf" if sym in ETF else "stock"
        a = mk.lower() + "_" + kind
        S = prep([b for b in v["bars"] if b[0] < TODAY])
        i, n = 60, len(S["c"])
        while i < n - 1:
            if signal(S, i, setup, kind):
                res = trade(S, i, entry, exit_, stop, kind, COST[a])
                if res:
                    ret, risk, why, held = res
                    tr.append({"sym": key, "d": S["d"][i], "R": ret / risk, "ret": ret, "why": why,
                               "held": held, "surv": sym in LOSERS})
                    i += held + 1; continue
            i += 1
    return tr


def stats(tr):
    if not tr:
        return {"n": 0}
    R = [t["R"] for t in tr]; w = [x for x in R if x > 0]; ls = [x for x in R if x <= 0]
    f = lambda v: round(sum(v) / len(v), 3) if v else None
    iS = [t["R"] for t in tr if t["d"] < SPLIT]; oS = [t["R"] for t in tr if t["d"] >= SPLIT]
    yr = {}
    for t in tr:
        yr.setdefault(t["d"][:4], []).append(t["R"])
    eq = pk = dd = 0
    for t in sorted(tr, key=lambda t: t["d"]):
        eq += t["R"]; pk = max(pk, eq); dd = min(dd, eq - pk)
    m = sum(R) / len(R); sd = (sum((x - m) ** 2 for x in R) / (len(R) - 1)) ** 0.5 if len(R) > 1 else 0
    return {"n": len(R), "win%": round(len(w) / len(R) * 100, 1), "avgR": f(R),
            "t": round(m / (sd / len(R) ** 0.5), 2) if sd else None,
            "PF": round(sum(w) / -sum(ls), 2) if ls and sum(ls) < 0 else None,
            "IS": f(iS), "IS_n": len(iS), "OOS": f(oS), "OOS_n": len(oS), "maxDD_R": round(dd, 1),
            "avg_hold": round(sum(t["held"] for t in tr) / len(tr), 2),
            "pos_years": f"{sum(1 for v in yr.values() if sum(v) > 0)}/{len(yr)}",
            "exits": {k: sum(1 for t in tr if t["why"] == k) for k in sorted({t['why'] for t in tr})}}


def main():
    data = json.load(open(sys.argv[1]))
    if sys.argv[2] == "grid":
        rows = []
        for setup in (sys.argv[3] if len(sys.argv) > 3 else "AB"):
            for entry in ("E1", "E2"):
                for ex in ("X1", "X2", "X3"):
                    for st in (2.0, 3.0, 5.0):
                        s = stats(run(data, setup, entry, ex, st, sys.argv[4] if len(sys.argv) > 4 else "KR"))
                        rows.append((setup, entry, ex, st, s))
                        print(setup, entry, ex, st, json.dumps({k: s.get(k) for k in
                              ("n", "win%", "avgR", "t", "PF", "IS", "OOS", "maxDD_R", "avg_hold", "pos_years")},
                              ensure_ascii=False), flush=True)
    else:
        global FILL_BUF
        a = [x for x in sys.argv if not x.startswith("--buf=")]
        for x in sys.argv:
            if x.startswith("--buf="):
                FILL_BUF = float(x.split("=")[1])
        _, _, _, setup, entry, ex, st, *mk = a
        tr = run(data, setup, entry, ex, float(st), mk[0] if mk else "KR")
        s = stats(tr)
        s["survivor_excl"] = stats([t for t in tr if not t["surv"]]).get("avgR")
        s["losers_only"] = stats([t for t in tr if t["surv"]]).get("avgR")
        print(json.dumps(s, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
