#!/usr/bin/env python3
"""트레이딩스킬 규칙 백테스트 (재현용, 표준 라이브러리만 사용).

스킬의 진입·청산 규칙을 일봉으로 재현한다. 신호는 그날 종가까지의 데이터만 쓰고(미래 데이터 미사용),
지표는 market.py 함수를 그대로 호출한다. 수급·연기금·이벤트·100점 채점표는 과거 데이터가 없어 제외한다.

사용법
  python3 backtest.py fetch  data.json               # 기본 유니버스 일봉 수집(네이버·야후·업비트)
  python3 backtest.py run    data.json [--split 2025-04-01] [--set key=value ...]
      예) --set trail=e9 --set tp1_stock=8 --set portfolio=0
  출력: 전략별 거래 수·승률·평균 R·PF·IS/OOS 평균 R, 포트폴리오 연수익률·일별 평가 최대 낙폭·최대 총노출

규칙 요약(PARAMS 기본값 = 스킬 현행 규칙)
  비용: 세금·수수료 왕복(BASE_COST) + 편도 슬리피지 slip% × 2 (기본 0.05%)
  확인 진입: confirm_entry 확정 신호 + 시장 게이트(국내 KODEX200 / 코인 BTC 상승 추세 / 미국 VIX<vix_max)
             + 비용 반영 R:R ≥ rr_min → 신호 봉 종가 일괄 매수(추격 금지, late_entry=1은 비교용), 손절폭 confirm_min_stop% 미만 제외, 손절 = 5봉 저점 -0.2%(코인 -0.5%), 0.5% 룰
  유형 B 3분할: pullback_plan 조건 충족 → 피보 0.382/0.5/0.618 지정가 30:30:40, order_valid 봉 유효,
             손절 = 피보 0.786 -0.2%, 1차 익절 = max(평균가 × (1+최소폭), 20일 스윙 고점), 1% 룰
  유형 A 3분할: bnf_plan 조건 충족 → 1차 종가, 2·3차 계단(개별주·코인 -3%, ETF -2%), 손절 = 평균가 대비 BNF_STOP,
             1차 익절 = R:R 1.5 이상 첫 저항(밀집대 우선) 바로 아래, 둔화 신호 수만큼 주문 활성, 코인 제외, 1% 룰
  청산 공통: 손절(갭이면 시가) → 1차 익절 50% + 본절 상향 → 잔량 trail 일봉 종가 이탈, 같은 봉 손절·익절은 손절 처리
  타임 스탑: A 3봉 청산 / B 3봉째 평균가 미만 청산, b_max_hold 봉 청산(1차 익절 전) / 모든 포지션 최대 20봉
  포트폴리오: max_pos 종목, 총노출 max_exp %, 열린 위험 합계 max_risk % 초과 시 신규 진입 생략(portfolio=0이면 무제한)
"""
import json, sys, os
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market as M

BASE_COST = {"kr_stock": 0.25, "kr_etf": 0.15, "us_stock": 0.25, "us_etf": 0.25, "crypto": 0.10}  # 세금·수수료 왕복 %
COST = dict(BASE_COST)  # run_all에서 슬리피지(편도 slip%)×2를 더해 갱신
CAP = {"kr_stock": 20, "us_stock": 20, "kr_etf": 30, "us_etf": 30, "crypto": 15}
DISP_B = {"kr_stock": 110, "kr_etf": 107, "us_stock": 112, "us_etf": 107, "crypto": 117}
BNF_STOP = {"kr_stock": 3, "kr_etf": 3, "us_etf": 3, "us_stock": 4, "crypto": 4}

PARAMS = {
    "trail": "e20",          # 잔량 트레일링 기준: e9 | e20
    "tp1_stock": 6.0,        # 개별주·코인 1차 익절 최소폭 %
    "tp1_etf": 3.5,          # 지수·배당 ETF 1차 익절 최소폭 %
    "vix_max": 25,           # 미국 시장 게이트
    "b_max_hold": 10,        # 유형 B 1차 익절 전 최대 보유 봉
    "order_valid": 5,        # 유형 B 지정가 유효 봉
    "b_stop_fib": 0.786,     # 유형 B 손절 기준 피보 비율(1.0 = 스윙 저점)
    "rr_min": 1.5,
    "slip": 0.05,            # 편도 슬리피지 % (왕복 비용에 2배로 더함)
    "confirm_min_stop": 2.0, # 확인 진입 최소 손절폭 % (진입가 대비, 비용 제외)
    "split_min_stop": 2.0,   # 3분할(유형 A·B) 최소 손절폭 % (가중평균가 대비)
    "late_entry": 0,         # 1이면 확인 진입을 다음 봉 시가에 체결(시가 > 신호 종가일 때만) — 추격 진입 비교용
    "tp1_mode": "pct",       # pct = 평균가 +최소폭 / R = 평균가 + tp1_R × (평균가-손절가)
    "tp1_R": 2.0,
    "b_gate": 0,             # 1이면 유형 B에도 국내 KODEX200 상승 추세 게이트 적용
    "b_lt": 0,               # 1이면 유형 B에 종가 > SMA224(장기 추세) 조건 추가
    "b_adx": 20.0,           # 유형 B ADX 하한
    "risk_B": 1.0,           # 유형 B 3분할 1회 허용 손실 %
    "risk_confirm": 0.5, "risk_split": 1.0,
    "portfolio": 1, "max_pos": 5, "max_exp": 100, "max_risk": 3.0,
    "strategies": "confirm,B,A",
}

KR = {"005930": "삼성전자", "000660": "SK하이닉스", "005380": "현대차", "035420": "NAVER", "051910": "LG화학",
      "068270": "셀트리온", "105560": "KB금융", "207940": "삼성바이오로직스", "069500": "KODEX 200",
      "102110": "TIGER 200", "229200": "KODEX 코스닥150", "091160": "KODEX 반도체", "051900": "LG생활건강",
      "036570": "엔씨소프트", "035720": "카카오", "006400": "삼성SDI", "003670": "포스코퓨처엠"}
US = ["AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "JPM", "AVGO", "SPY", "QQQ", "IWM", "SMH", "XLF",
      "INTC", "PYPL", "NKE", "BA", "PFE", "^VIX"]
CR = ["BTC", "ETH", "XRP", "SOL", "DOGE", "ADA", "LINK", "AVAX"]
ETF = {"069500", "102110", "229200", "091160", "SPY", "QQQ", "IWM", "SMH", "XLF"}
LOSERS = {"051900", "036570", "035720", "006400", "003670", "INTC", "PYPL", "NKE", "BA", "PFE"}  # 생존편향 점검용


# ------------------------------------------------------------------ 데이터
def fetch(path):
    out = {}
    for c, n in KR.items():
        out["KR:" + c] = {"name": n, "bars": M.kr_bars(c, 1300)}
    for t in US:
        out["US:" + t] = {"name": t, "bars": M.us_bars(M.us_chart(t, "5y"))}
    for t in CR:
        bars, to = [], None
        for _ in range(7):
            x = M.get(f"https://api.upbit.com/v1/candles/days?market=KRW-{t}&count=200" + (f"&to={to}" if to else ""))
            if not x:
                break
            bars = [[y["candle_date_time_kst"][:10], y["opening_price"], y["high_price"], y["low_price"],
                     y["trade_price"], y["candle_acc_trade_volume"]] for y in reversed(x)] + bars
            to = x[-1]["candle_date_time_utc"].replace("T", "%20")
        out["CRYPTO:" + t] = {"name": t, "bars": bars}
    for k, v in out.items():
        s = k.split(":")[1]
        v["surv"], v["etf"] = s in LOSERS, s in ETF
    json.dump(out, open(path, "w"))
    print(f"saved {path}: {len(out)} symbols")


def load(path, today=None):
    today = today or M.now_kst().strftime("%Y-%m-%d")
    data = {}
    for k, v in json.load(open(path)).items():
        t = k.split(":")[0]
        a = "crypto" if t == "CRYPTO" else (t.lower() + ("_etf" if v["etf"] else "_stock"))
        data[k] = {"asset": a, "surv": v["surv"], "name": v["name"], "bars": [x for x in v["bars"] if x[0] < today]}
    return data


def series(b):
    d = [x[0] for x in b]
    o, h, l, c, v = ([x[i] for x in b] for i in range(1, 6))
    S = {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}
    for n in (9, 20, 60):
        e = M.ema_series(c, n)
        S[f"e{n}"] = [None] * (len(c) - len(e)) + e  # 날짜 정렬(앞부분 None)
    return S


def gates(data, P):
    g = {}
    for key, name in (("KR", "KR:069500"), ("CRYPTO", "CRYPTO:BTC")):
        S = series(data[name]["bars"])
        g[key] = {S["d"][i]: (S["e20"][i] is not None and S["e60"][i] is not None and
                              S["c"][i] > S["e20"][i] > S["e60"][i]) for i in range(len(S["d"]))}
    g["US"] = {x[0]: x[4] < P["vix_max"] for x in data["US:^VIX"]["bars"]}
    return g


def rr_of(avg, stop, tp, cost):
    loss = (avg - stop) / avg * 100 + cost
    gain = (tp - avg) / avg * 100 - cost
    return (gain / loss if loss > 0 else -1), loss


def tp_min(a, P):
    return P["tp1_etf"] if a.endswith("etf") else P["tp1_stock"]


# ------------------------------------------------------------------ 청산
def manage(S, i0, fills, stop, tp1, a, mode, regime, P):
    """fills=[(가격, 비중%)], i0 = 마지막 체결 봉. 반환: 포지션 수익률(비용 반영)과 일별 평가 경로."""
    cost = COST[a]
    qty = sum(w for _, w in fills) / 100
    avg = sum(p * w for p, w in fills) / sum(w for _, w in fills)
    rem, real, tp_hit, st, path = 1.0, 0.0, False, stop, []

    def done(px, k, why, held):
        r = real + rem * (px / avg - 1) - cost / 100
        path.append((S["d"][k], r))
        return {"ret": r, "qty": qty, "exit": S["d"][k], "held": held, "tp1": tp_hit, "why": why, "path": path}

    if S["l"][i0] <= st:  # 체결 봉에서 손절
        return done(min(S["o"][i0], st), i0, "stop", 0)
    path.append((S["d"][i0], (S["c"][i0] / avg - 1)))
    for k in range(i0 + 1, len(S["c"])):
        held = k - i0
        o, h, l, c = S["o"][k], S["h"][k], S["l"][k], S["c"][k]
        if l <= st:
            return done(min(o, st), k, "BE" if tp_hit else "stop", held)
        if not tp_hit and h >= tp1:
            real += 0.5 * (max(o, tp1) / avg - 1); rem = 0.5; tp_hit = True
            st = avg * (1 + cost / 100)
            path.append((S["d"][k], real + rem * (c / avg - 1))); continue
        if tp_hit and S[P["trail"]][k] is not None and c < S[P["trail"]][k]:
            return done(c, k, "trail", held)
        if not tp_hit:
            if regime == "A" and held >= 3:
                return done(c, k, "time3", held)
            if regime == "B" and held == 3 and c < avg:
                return done(c, k, "check3", held)
            if regime == "B" and held >= P["b_max_hold"]:
                return done(c, k, "timeB", held)
        if held >= 20:
            return done(c, k, "max20", held)
        path.append((S["d"][k], real + rem * (c / avg - 1)))
    return None


def record(trades, key, X, S, i_sig, k0, res, loss, risk, strat, regime, rr):
    a = X["asset"]
    size = min(risk / loss * 100, CAP[a])
    trades.append({"sym": key, "asset": a, "surv": X["surv"], "strategy": strat, "regime": regime,
                   "signal_d": S["d"][i_sig], "entry_d": S["d"][k0], "exit": res["exit"], "rr_plan": rr,
                   "loss": loss, "size": size * res["qty"], "risk": risk * res["qty"],
                   "R": res["ret"] * 100 * size / 100 * res["qty"] / risk, "why": res["why"], "path": res["path"]})


# ------------------------------------------------------------------ 전략
def run_confirm(key, X, S, G, P, trades):
    a = X["asset"]; gk = key.split(":")[0]; buf = 0.005 if a == "crypto" else 0.002
    busy = None
    for i in range(80, len(S["c"]) - 1):
        d = S["d"][i]
        if busy and d <= busy:
            continue
        w = slice(i - 29, i + 1)
        j = M.confirm_entry(S["d"][w], S["h"][w], S["l"][w], S["c"][w], False, buf)["confirmed"]
        if not j.get("signal") or not G[gk].get(d, False):
            continue
        entry, stop, k_in = S["c"][i], j["stop"], i
        if P["late_entry"]:
            k_in = i + 1
            if k_in >= len(S["c"]) - 1 or S["o"][k_in] <= S["c"][i]:
                continue
            entry = S["o"][k_in]
        if (entry - stop) / entry * 100 < P["confirm_min_stop"]:
            continue
        tp1 = entry * (1 + tp_min(a, P) / 100) if P["tp1_mode"] == "pct" else entry + P["tp1_R"] * (entry - stop)
        rr, loss = rr_of(entry, stop, tp1, COST[a])
        if rr < P["rr_min"]:
            continue
        regime = "B" if S["e20"][i] > S["e60"][i] else "A"
        res = manage(S, k_in, [(entry, 100)], stop, tp1, a, "confirm", regime, P)
        if res:
            record(trades, key, X, S, i, k_in, res, loss, P["risk_confirm"], "confirm", regime, rr)
            busy = res["exit"]


def run_B(key, X, S, G, P, trades):
    a = X["asset"]; gk = key.split(":")[0]
    busy, i = None, 260
    while i < len(S["c"]) - 2:
        d = S["d"][i]
        if (busy and d <= busy) or not (S["e20"][i] > S["e60"][i]):
            i += 1; continue
        if (gk == "US" and not G["US"].get(d, True)) or (gk == "CRYPTO" and not G["CRYPTO"].get(d, False)) \
                or (P["b_gate"] and gk == "KR" and not G["KR"].get(d, False)):
            i += 1; continue
        if P["b_lt"] and S["c"][i] < sum(S["c"][i - 223:i + 1]) / 224:
            i += 1; continue
        w = slice(i - 259, i + 1)
        pl = M.pullback_plan(S["d"][w], S["o"][w], S["h"][w], S["l"][w], S["c"][w], S["v"][w], False,
                             disp_max=DISP_B[a], tp1_min_pct=tp_min(a, P), stop_fib=P["b_stop_fib"])
        if not pl.get("eligible") or (pl.get("ADX") or 0) < P["b_adx"]:
            i += 1; continue
        e, stop, tp1 = pl["entries"], pl["stop"], pl["tp1"]
        if P["tp1_mode"] == "R":
            tp1 = pl["avg"] + P["tp1_R"] * (pl["avg"] - stop)
        rr, loss = rr_of(pl["avg"], stop, tp1, COST[a])
        if rr < P["rr_min"] or (pl["avg"] - stop) / pl["avg"] * 100 < P["split_min_stop"]:
            i += 1; continue
        fills, k0 = [], None
        for k in range(i + 1, min(i + 1 + P["order_valid"], len(S["c"]))):
            for idx, (px, wt) in enumerate(zip(e, (30, 30, 40))):
                if idx >= len(fills) and S["l"][k] <= px:
                    fills.append((min(px, S["o"][k]), wt)); k0 = k
            if S["l"][k] <= stop or (fills and S["h"][k] >= tp1):
                break
        if not fills:
            i += 1; continue
        res = manage(S, k0, fills, stop, tp1, a, "split", "B", P)
        if not res:
            break
        record(trades, key, X, S, i, k0, res, loss, P["risk_B"], "B", "B", rr)
        busy = res["exit"]; i += 1


def run_A(key, X, S, G, P, trades):
    a = X["asset"]
    if a == "crypto":  # 코인 BNF 3분할은 판정 최대 '대기'
        return
    busy, i = None, 260
    while i < len(S["c"]) - 2:
        d = S["d"][i]
        if (busy and d <= busy) or S["e20"][i] > S["e60"][i]:
            i += 1; continue
        w = slice(i - 259, i + 1)
        bars = [[S["d"][k], S["o"][k], S["h"][k], S["l"][k], S["c"][k], S["v"][k]] for k in range(i - 259, i + 1)]
        ind = M.indicators(bars, False)
        pl = M.bnf_plan(ind, S["c"][i], etf=a.endswith("etf"), stop_pct=BNF_STOP[a], cost=COST[a], rr_min=P["rr_min"])
        if not pl.get("eligible"):
            i += 1; continue
        e, stop, tp1, act = pl["entries"], pl["stop"], pl["tp1"], pl["allowed_tranches"]
        rr, loss = rr_of(pl["avg"], stop, tp1, COST[a])
        if (pl["avg"] - stop) / pl["avg"] * 100 < P["split_min_stop"]:
            i += 1; continue
        fills, k0 = [(e[0], 30)], i
        for k in range(i + 1, min(i + 4, len(S["c"]))):
            for idx in (1, 2):
                if idx < act and len(fills) == idx and S["l"][k] <= e[idx]:
                    fills.append((min(e[idx], S["o"][k]), (30, 30, 40)[idx])); k0 = k
            if S["l"][k] <= stop or S["h"][k] >= tp1:
                break
        res = manage(S, k0, fills, stop, tp1, a, "split", "A", P)
        if not res:
            break
        record(trades, key, X, S, i, i, res, loss, P["risk_split"], "A", "A", rr)
        busy = res["exit"]; i += 1


# ------------------------------------------------------------------ 집계
def stats(tr, split):
    if not tr:
        return {"n": 0}
    R = [t["R"] for t in tr]
    w = [x for x in R if x > 0]; ls = [x for x in R if x <= 0]
    f = lambda v: round(sum(v) / len(v), 3) if v else None
    eq = pk = dd = 0
    for t in sorted(tr, key=lambda t: t["exit"]):
        eq += t["R"]; pk = max(pk, eq); dd = min(dd, eq - pk)
    iS = [t["R"] for t in tr if t["entry_d"] < split]; oS = [t["R"] for t in tr if t["entry_d"] >= split]
    yr = {}
    for t in tr:
        yr.setdefault(t["entry_d"][:4], []).append(t["R"])
    return {"years": {y: [len(v), f(v)] for y, v in sorted(yr.items())},
            "pos_years": f"{sum(1 for v in yr.values() if sum(v) > 0)}/{len(yr)}",
            "n": len(R), "win%": round(len(w) / len(R) * 100, 1), "avgR": f(R),
            "PF": round(sum(w) / -sum(ls), 2) if ls and sum(ls) < 0 else None, "maxDD_R": round(dd, 1),
            "IS": f(iS), "IS_n": len(iS), "OOS": f(oS), "OOS_n": len(oS)}


def portfolio(tr, P, start=None, end=None):
    """신호 순서대로 진입 여부 결정(상한 초과 시 생략), 일별 평가(미실현 포함) 단리 자산곡선."""
    tr = [t for t in tr if (not start or t["entry_d"] >= start) and (not end or t["entry_d"] < end)]
    ev = sorted(tr, key=lambda t: (t["entry_d"], -t["rr_plan"]))
    taken, active, peak_exp, peak_n = [], [], 0, 0
    for t in ev:
        active = [x for x in active if x["exit"] > t["entry_d"]]
        exp = sum(x["size"] for x in active); rk = sum(x["risk"] for x in active)
        if P["portfolio"] and (len(active) >= P["max_pos"] or exp + t["size"] > P["max_exp"]
                               or rk + t["risk"] > P["max_risk"]):
            continue
        active.append(t); taken.append(t)
        peak_n = max(peak_n, len(active)); peak_exp = max(peak_exp, exp + t["size"])
    if not taken:
        return {"taken": 0}
    contrib = {}
    for t in taken:
        prev = 0.0
        for d, r in t["path"]:
            contrib[d] = contrib.get(d, 0) + (r - prev) * t["size"]
            prev = r
    eq, pk, mdd = 100.0, 100.0, 0.0
    for d in sorted(contrib):
        eq += contrib[d]; pk = max(pk, eq); mdd = min(mdd, eq / pk - 1)
    d0 = date.fromisoformat(min(t["entry_d"] for t in taken)); d1 = date.fromisoformat(max(t["exit"] for t in taken))
    yrs = max((d1 - d0).days / 365.25, 0.1)
    return {"taken": len(taken), "final": round(eq, 1), "CAGR%": round(((eq / 100) ** (1 / yrs) - 1) * 100, 2),
            "MDD%(일별 평가)": round(mdd * 100, 1), "수익/낙폭": round((((eq / 100) ** (1 / yrs) - 1) * 100) / (-mdd * 100), 2) if mdd < 0 else None,
            "최대 동시보유": peak_n, "최대 총노출%": round(peak_exp)}


def run_all(data, P):
    for k in COST:
        COST[k] = BASE_COST[k] + 2 * P["slip"]
    G = gates(data, P)
    trades = []
    strat = P["strategies"].split(",")
    for key, X in data.items():
        if key == "US:^VIX" or len(X["bars"]) < 300:
            continue
        S = series(X["bars"])
        if "confirm" in strat:
            run_confirm(key, X, S, G, P, trades)
        if "B" in strat:
            run_B(key, X, S, G, P, trades)
        if "A" in strat:
            run_A(key, X, S, G, P, trades)
    return trades


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__); return
    if a[0] == "fetch":
        fetch(a[1]); return
    P = dict(PARAMS); split = "2025-04-01"
    for j, x in enumerate(a):
        if x == "--set":
            k, v = a[j + 1].split("=")
            P[k] = type(PARAMS[k])(v) if not isinstance(PARAMS[k], str) else v
        if x == "--split":
            split = a[j + 1]
    tr = run_all(load(a[1]), P)
    out = {"params": P, "split": split}
    for s in ["confirm", "B", "A"]:
        out[s] = stats([t for t in tr if t["strategy"] == s], split)
    out["전체"] = stats(tr, split)
    out["포트폴리오"] = portfolio(tr, P)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
