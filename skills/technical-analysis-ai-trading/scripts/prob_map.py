#!/usr/bin/env python3
"""확률 지도 v2.0 (prob_map) — 과거 유사 사례로 BNF(하락장 과매도)·눌림목(상승장) 매수·익절·손절 시나리오를 만든다.
국내·미국 주식·ETF, 업비트 코인. 표준 라이브러리만 사용.

방법
 1) 국면 판정: 하락장 과매도(BNF형) = EMA20<EMA60 + 20일 이격도 ≤ 한도 / 상승장 눌림목 = EMA20≥EMA60·종가>EMA60·
    5봉 내 피보 0.382 터치·종가>EMA9·전일 대비 상승 / 그 외 = 근접 사례(같은 추세 방향 + 비슷한 이격도)
 2) 같은 시장 유니버스(국내 50 / 미국 44 / 코인 18)에서 같은 셋업 + 같은 시장 국면(KODEX200·SPY·BTC 추세) + 같은
    신호 당일 거래량 구간의 사례를 고른다. 표본이 부족하면 조건을 단계적으로 푼다(어느 단계인지 출력).
 3) 사례의 신호 후 H거래일 추가 하락폭·최대 상승폭을 그 사례의 ATR%로 나눠 "ATR 배수" 분포로 만든다.
    현재 종목의 ATR%를 곱해 가격으로 바꾸므로 종목별 변동성이 반영된다.
 4) 후보 계획(3분할/1회, 손절 여유 3종, 익절 분위 3종)을 사례로 모의 체결(손절 우선, 갭 손절은 시가, 1차 익절 50% 후
    손절선=평균가, H봉 종가 청산, 비용 차감). 연도별 워크포워드(과거 연도로 고르고 다음 연도로 검증)로 기대값을
    정직하게 추정하고, 실제 제시 계획은 앞·뒤 구간 중 나쁜 쪽 기대값이 가장 높은 것을 고른다.
 5) 확률은 Wilson 95% 신뢰구간과 함께 낸다(표본 수 = 사례 날짜 수 기준).
 6) 시나리오: 현재 상태 계획(plan) + BNF 시나리오 + 눌림목 시나리오. 셋업이 아직 아니면 트리거 가격을 기준가로 한
    조건부 시나리오를 낸다.

사용법
  python3 prob_map.py KR:005930 KR:000660 US:NVDA CRYPTO:BTC [--h 10] [--split 2025-04-01] [--refresh]
  python3 prob_map.py --calibrate KR|US|CRYPTO     # 확률 보정 점검(뒤 구간 사례로 예측 확률 vs 실제 적중률)
해석 원칙: 출력은 과거 유사 사례의 빈도다. 예측 보장값이 아니며 생존 종목 위주라 상향 편향이 있다.
"""
import json, sys, os, time, math, statistics as st
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market as M
import scalp_scan as SC

VERSION = "확률지도 v2.3 (ai협업트레이딩스킬 2026-12-11 v4.4.4)"
H_DEFAULT = 10
SPLIT = "2025-04-01"
MIN_N = 30
GAP_MAX = 1.0
WEIGHTS = (30, 30, 40)
# 3분할 비중 비교용(같은 진입·손절·익절 가격에서 비중만 바꿔 검증). 첫 항목이 기본값.
WEIGHT_SETS = [(30, 30, 40), (20, 30, 50), (34, 33, 33), (40, 30, 30), (50, 30, 20), (50, 50, 0), (100, 0, 0)]
# 3분할이 성립하지 않을 때(손절선이 3차가에 붙음) 1차·2차만으로 비교하는 2분할 비중
TWO_SETS = [(100, 0, 0), (70, 30, 0), (60, 40, 0), (50, 50, 0), (40, 60, 0), (30, 70, 0)]
MAX_STOP = {"kr_stock": 12.0, "us_stock": 12.0, "kr_etf": 8.0, "us_etf": 8.0, "crypto": 15.0}   # 최대 손절폭 %(현재 ATR 기준)
CACHE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "prob_map_cache_v3.json")

US_UNI = ["AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "JPM", "AVGO", "NFLX", "AMD", "COST", "WMT", "XOM",
          "CVX", "UNH", "LLY", "MRK", "V", "MA", "HD", "KO", "PEP", "ORCL", "CRM", "ADBE", "DIS", "CSCO", "QCOM",
          "INTC", "PYPL", "NKE", "BA", "PFE", "MMM", "VZ",                       # 하락·정체 종목 포함(생존편향 완화)
          "SPY", "QQQ", "IWM", "SMH", "XLF", "DIA", "XLK", "XLE"]
US_ETF = {"SPY", "QQQ", "IWM", "SMH", "XLF", "DIA", "XLK", "XLE"}
CR_UNI = ["BTC", "ETH", "XRP", "SOL", "DOGE", "ADA", "LINK", "AVAX", "TRX", "DOT", "BCH", "ETC", "ATOM", "NEAR",
          "SUI", "APT", "HBAR", "XLM"]
UNIVERSE = {"KR": SC.UNIVERSE, "US": US_UNI, "CRYPTO": CR_UNI}
BENCH = {"KR": "KR:069500", "US": "US:SPY", "CRYPTO": "CRYPTO:BTC"}   # 시장 국면 기준
SETUP_NAME = {"A": "하락장 과매도(BNF형)", "B": "상승장 눌림목", "N": "해당 없음(근접 사례)"}


# ------------------------------------------------------------------ 자산·가격 단위
def asset_of(key):
    m, t = key.split(":", 1)
    if m == "KR":
        return "kr_etf" if t in SC.ETFS else "kr_stock"
    if m == "US":
        return "us_etf" if t in US_ETF else "us_stock"
    return "crypto"


def is_etf(key):
    return asset_of(key).endswith("etf")


# 업비트 원화마켓 호가단위(docs.upbit.com/kr/docs/krw-market-info, 2026-12-07 확인). 예외: USDT·USDC, 2024-10 변경 16개 종목
UPBIT_TICK = [(2_000_000, 1000), (1_000_000, 1000), (500_000, 500), (100_000, 100), (50_000, 50), (10_000, 10),
              (5_000, 5), (1_000, 1), (100, 1), (10, 0.1), (1, 0.01), (0.1, 0.001), (0.01, 0.0001),
              (0.001, 0.00001), (0.0001, 0.000001), (0.00001, 0.0000001), (0, 0.00000001)]


def upbit_tick(x):
    for lo, t in UPBIT_TICK:
        if x >= lo:
            return t
    return 0.00000001


def floor_px(x, key):
    m = key.split(":")[0]
    if m == "KR":
        return SC.floor_t(x, "etf" if is_etf(key) else "stock")
    if m == "US":
        return math.floor(x * 100 + 1e-9) / 100
    t = upbit_tick(x)
    v = math.floor(x / t + 1e-9) * t
    return round(v, 8) if t < 1 else int(v)


def ceil_px(x, key):
    m = key.split(":")[0]
    if m == "KR":
        return SC.ceil_t(x, "etf" if is_etf(key) else "stock")
    if m == "US":
        return math.ceil(x * 100 - 1e-9) / 100
    t = upbit_tick(x)
    v = math.ceil(x / t - 1e-9) * t
    return round(v, 8) if t < 1 else int(v)


# ------------------------------------------------------------------ 데이터
def fetch_bars(key):
    m, t = key.split(":", 1)
    if m == "KR":
        return M.kr_bars(t, 1300)
    if m == "US":
        return M.us_bars(M.us_chart(t, "5y"))
    bars, to = [], None
    for _ in range(7):
        x = None
        for _try in range(3):
            try:
                x = M.get(f"https://api.upbit.com/v1/candles/days?market=KRW-{t}&count=200" + (f"&to={to}" if to else ""))
                break
            except Exception:  # noqa
                time.sleep(1.0)
        time.sleep(0.15)
        if not x:
            break
        bars = [[y["candle_date_time_kst"][:10], y["opening_price"], y["high_price"], y["low_price"],
                 y["trade_price"], y["candle_acc_trade_volume"]] for y in reversed(x)] + bars
        to = x[-1]["candle_date_time_utc"].replace("T", "%20")
    return bars


def load_bars(keys, refresh=False):
    today = M.now_kst().strftime("%Y-%m-%d")
    cache = {}
    if not refresh and os.path.exists(CACHE):
        try:
            cache = json.load(open(CACHE))
            if cache.get("_date") != today:
                cache = {}
        except Exception:  # noqa
            cache = {}
    need = [c for c in keys if c not in cache]

    def f(c):
        for _ in range(2):
            try:
                return c, fetch_bars(c)
            except Exception:  # noqa
                time.sleep(1)
        return c, None
    crypto = [c for c in need if c.startswith("CRYPTO:")]
    other = [c for c in need if not c.startswith("CRYPTO:")]
    with ThreadPoolExecutor(6) as ex:
        for c, b in ex.map(f, other):
            if b:
                cache[c] = b
    with ThreadPoolExecutor(2) as ex:   # 업비트 초당 호출 제한
        for c, b in ex.map(f, crypto):
            if b:
                cache[c] = b
    cache["_date"] = today
    try:
        json.dump(cache, open(CACHE, "w"))
    except Exception:  # noqa
        pass
    return cache


def us_now():
    n = datetime.now(timezone.utc)
    y = n.year

    def nth_sun(mo, k):
        d = datetime(y, mo, 1, tzinfo=timezone.utc)
        return d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (k - 1))
    dst = nth_sun(3, 2).replace(hour=7) <= n < nth_sun(11, 1).replace(hour=6)
    return n + timedelta(hours=-4 if dst else -5)


def completed(bars, key="KR:0"):
    """완성봉만. KR 15:30 전 오늘 봉 제외 / US 미 동부 16:00 전 오늘 봉 제외 / 코인 진행 중 일봉 제외."""
    if not bars:
        return bars
    m = key.split(":")[0]
    if m == "CRYPTO":
        n = M.now_kst()
        cur = (n if n.hour >= 9 else n - timedelta(days=1)).strftime("%Y-%m-%d")
        return bars[:-1] if bars[-1][0] == cur else bars
    if m == "US":
        u = us_now()
        return bars[:-1] if bars[-1][0] == u.strftime("%Y-%m-%d") and (u.hour, u.minute) < (16, 0) else bars
    n = M.now_kst()
    return bars[:-1] if bars[-1][0] == n.strftime("%Y-%m-%d") and (n.hour, n.minute) < (15, 30) else bars


# ------------------------------------------------------------------ 지표
def ema_s(c, n):
    k = 2 / (n + 1); o = []; e = None
    for x in c:
        e = x if e is None else e + k * (x - e)
        o.append(e)
    return o


def sma_s(c, n):
    o, s = [None] * len(c), 0.0
    for i, x in enumerate(c):
        s += x
        if i >= n:
            s -= c[i - n]
        if i >= n - 1:
            o[i] = s / n
    return o


def series(bars):
    d = [b[0] for b in bars]; o = [b[1] for b in bars]; h = [b[2] for b in bars]
    l = [b[3] for b in bars]; c = [b[4] for b in bars]; v = [b[5] for b in bars]
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v, "e9": ema_s(c, 9), "e20": ema_s(c, 20),
            "e60": ema_s(c, 60), "s20": sma_s(c, 20), "atr": sma_s(tr, 14)}


def regime_map(bars):
    """날짜 → 시장 상승 국면(종가>EMA20 그리고 EMA20>EMA60)."""
    S = series(bars)
    return {S["d"][i]: (S["c"][i] > S["e20"][i] and S["e20"][i] > S["e60"][i]) for i in range(60, len(bars))}


DISP = {a: r["bnf_disp"] for a, r in M.ASSET_RULES.items()}


def classify(S, i, etf, asset=None):
    if i < 80:
        return None, None, None, {}
    c, h, l, v = S["c"], S["h"], S["l"], S["v"]
    va20 = sum(v[i - 20:i]) / 20
    if va20 <= 0 or S["s20"][i] is None:
        return None, None, None, {}
    vol5 = sum(v[i - 4:i + 1]) / 5 / va20
    sigv = v[i] / va20
    down = S["e20"][i] < S["e60"][i]
    disp = c[i] / S["s20"][i] * 100
    hi20 = max(h[i - 19:i + 1]); lo20 = min(l[i - 19:i + 1]); rng = hi20 - lo20
    lim = DISP.get(asset, 95 if etf else 90)
    det = {"EMA20<EMA60": down, "disp20": round(disp, 1), "disp_limit": lim,
           "close>EMA9": c[i] > S["e9"][i], "close>prev": c[i] > c[i - 1],
           "fib0382_touch_5d": bool(rng > 0 and min(l[i - 4:i + 1]) <= hi20 - 0.382 * rng)}
    if down and disp <= lim:
        return "A", vol5, sigv, det
    if (not down) and c[i] > S["e60"][i] and det["fib0382_touch_5d"] and det["close>EMA9"] and det["close>prev"]:
        return "B", vol5, sigv, det
    return None, vol5, sigv, det


def collect_events(data, H, reg):
    ev = {"A": [], "B": [], "N": []}
    for code, bars in data.items():
        if code.startswith("_"):
            continue
        bars = completed(bars, code)
        if len(bars) < 120:
            continue
        S = series(bars); etf = is_etf(code); a = asset_of(code); last = -99
        for i in range(80, len(bars) - H - 1):
            s, vol5, sigv, det = classify(S, i, etf, a)
            if not det or not S["atr"][i]:
                continue
            if not s and i % 3:
                continue
            if s and i - last < 5:
                continue
            base = {"code": code, "d": S["d"][i], "etf": etf, "vol5": vol5, "sigv": sigv, "c": S["c"][i],
                    "atr": S["atr"][i] / S["c"][i] * 100, "mup": reg.get(S["d"][i]),
                    "o_next": S["o"][i + 1], "op": S["o"][i + 1:i + 1 + H], "h": S["h"][i + 1:i + 1 + H],
                    "l": S["l"][i + 1:i + 1 + H], "cl": S["c"][i + 1:i + 1 + H]}
            if not s:
                base.update(down=det["EMA20<EMA60"], disp=det["disp20"])
                ev["N"].append(base)
                continue
            last = i
            ev[s].append(base)
    return ev


# ------------------------------------------------------------------ 모의 체결 (ATR 배수 단위)
def simulate(e, plan, entry_px=None):
    """plan 수준(d2,d3,stop,u1,u2)은 ATR 배수. 사례 e의 ATR%로 가격 변환. 반환 (계획 비중 대비 수익률 %, 체결 비중 %, 청산 사유)."""
    ref = entry_px or e["c"]; f = e["atr"] / 100
    w = plan["weights"]
    lv = [ref, ref * (1 + plan["d2"] * f), ref * (1 + plan["d3"] * f)]
    stop = ref * (1 + plan["stop"] * f)
    tp1 = ref * (1 + plan["u1"] * f); tp2 = ref * (1 + plan["u2"] * f)
    fills = [(lv[0], w[0])]; cost = plan["cost"]
    realized = 0.0; remain = 1.0; tp1_done = False
    for op, h, l, c in zip(e["op"], e["h"], e["l"], e["cl"]):
        if not tp1_done:
            for k in (1, 2):
                if len(fills) == k and w[k] > 0 and l <= lv[k] and lv[k] > stop:
                    fills.append((lv[k], w[k]))
        qty = sum(x[1] for x in fills)
        avg = sum(p * q for p, q in fills) / qty
        stp = avg if tp1_done else stop
        if l <= stp:
            realized += (min(stp, op) / avg - 1) * 100 * qty * remain
            return (realized - cost * qty) / 100, qty, "stop" if not tp1_done else "BE"
        if not tp1_done and h >= tp1:
            realized += (tp1 / avg - 1) * 100 * qty * 0.5
            remain = 0.5; tp1_done = True
            if h >= tp2:
                realized += (tp2 / avg - 1) * 100 * qty * 0.5
                return (realized - cost * qty) / 100, qty, "tp2"
            continue
        if tp1_done and h >= tp2:
            realized += (tp2 / avg - 1) * 100 * qty * remain
            return (realized - cost * qty) / 100, qty, "tp2"
    qty = sum(x[1] for x in fills); avg = sum(p * q for p, q in fills) / qty
    realized += (e["cl"][-1] / avg - 1) * 100 * qty * remain
    return (realized - cost * qty) / 100, qty, "time"


def compare_weights(scored, plans, pool, split, px, base_px, live_setup, key):
    """3분할 비중 비교: 가장 좋은 3분할 계획의 가격은 그대로 두고 비중만 바꿔 같은 사례로 검증.
    대표값은 워크포워드(선택에 쓰지 않은 연도) 기대값·승률. 비중 선택도 과거 연도로만 하므로 과최적화를 줄인다."""
    three = [x for x in scored if x[2]["style"] == "3분할"]
    if three:
        mode, sets = "3분할", WEIGHT_SETS
        b3 = three[0][2]
        plist = [p for p in plans if p["style"] == "3분할"]
    else:
        two = [x for x in scored if x[2]["d2"] > x[2]["stop"] + 0.2]
        if not two:
            return {"note": "분할 계획 없음(2차 진입가가 손절선에 붙음) — 1회 진입만 가능, 비중 비교 생략"}
        mode, sets = "2분할", TWO_SETS
        b3 = two[0][2]
        plist = [p for p in plans if p["style"] == "1회" and p["d2"] > p["stop"] + 0.2]
    p1 = base_px if live_setup else px(0.0); p2 = px(b3["d2"]); p3 = px(b3["d3"]); sp = px(b3["stop"])
    rows = []
    for w in sets:
        pw = dict(b3, weights=w)
        r = evaluate(pw, pool, split)
        c = evaluate(pw, pool, split, entry="next_open")
        wf = walk_forward([dict(p, weights=w) for p in plist], pool)
        if not r:
            continue
        avg = sum(pp * ww for pp, ww in zip((p1, p2, p3), w)) / sum(w)
        rows.append({"weights": "/".join(str(x) for x in w), "default": w == WEIGHTS,
                     "avg_price_full": round(avg, 4), "stop_from_avg%_full": round((sp / avg - 1) * 100, 2),
                     "stop_from_1st%": round((sp / p1 - 1) * 100, 2),
                     "n": r["n"], "win%": r["win%"], "ev%": r["ev%"], "IS_ev%": r["IS_ev%"], "OOS_ev%": r["OOS_ev%"],
                     "avg_invested%": r["avg_invested%"],
                     "wf_n": wf["n"] if wf else None, "wf_win%": wf["win%"] if wf else None, "wf_ev%": wf["ev%"] if wf else None,
                     "next_open_ev%": c["ev%"] if c else None})
    ok = [r for r in rows if r["wf_n"] and r["wf_n"] >= 20]
    pick_ev = max(ok, key=lambda r: (r["wf_ev%"], r["wf_win%"])) if ok else None
    pick_win = max(ok, key=lambda r: (r["wf_win%"], r["wf_ev%"])) if ok else None
    row_of = {r["weights"]: r for r in rows}
    applied = pick_ev["weights"] if pick_ev else "/".join(str(x) for x in b3["weights"])
    basis = (f"워크포워드 기대값 1위({mode} 비중 {len(sets)}종 비교)" if pick_ev else
             "기존 비중 유지(워크포워드 표본 20건 미만 — 근거 부족)")
    return {
        "mode": mode, "applied_weights": applied, "applied_basis": basis,
        "prices": {"1차 진입": p1, "2차 지정가": p2, "3차 지정가": p3 if mode == "3분할" else None,
                   "손절": px(b3["stop"]), "1차 익절(50%)": px(b3["u1"], True), "2차 익절(잔량)": px(b3["u2"], True)},
        "same_as_plan": b3 is scored[0][2],
        "rows": rows,
        "best_ev": pick_ev, "best_win": pick_win,
        "best_ev_weights": pick_ev["weights"] if pick_ev else None,
        "best_win_weights": pick_win["weights"] if pick_win else None,
        "note": "비중 = 1차/2차/3차 계획 비중(%). 승률·기대값은 워크포워드(wf_) 대표, 기대값은 계획 비중 100% 대비 %. "
                "2·3차가 체결되지 않으면 실제 투입은 avg_invested%만큼. 워크포워드 표본 20건 미만이면 근거 부족. "
                "stop_from_avg%_full = 계획 차수 전량 체결 시 총평균매수가 대비 손절폭, stop_from_1st% = 1차만 체결 시.",
    }


def quant(a, q):
    a = sorted(a)
    return a[max(0, min(len(a) - 1, int(q * len(a))))]


def kdist(evs):
    mae = [min(x / e["c"] - 1 for x in e["l"]) * 100 / e["atr"] for e in evs]
    mfe = [max(x / e["c"] - 1 for x in e["h"]) * 100 / e["atr"] for e in evs]
    return mae, mfe


def candidate_plans(evs, cost, atr_now, max_stop=12.0):
    mae, mfe = kdist(evs)
    q = {"mae": {p: quant(mae, p) for p in (.1, .25, .5, .75)}, "mfe": {p: quant(mfe, p) for p in (.25, .5, .75, .9)}}
    plans = []
    d2 = min(-0.3, q["mae"][.5]); d3 = min(d2 - 0.3, q["mae"][.25])
    for style, wts in (("3분할", WEIGHTS), ("1회", (100, 0, 0))):
        for sb in (0.5, 1.0, 1.5):                     # 손절 여유(ATR 배수)
            base = d3 if style == "3분할" else max(q["mae"][.5], -3.0)
            stop = max(base - sb, -max_stop / atr_now)  # 최대 손절폭 상한(자산별 %)
            if abs(stop) * atr_now < 2.0:              # 최소 손절폭 2%(스킬 공통 규칙)
                continue
            if style == "3분할" and d3 <= stop + 0.2:   # 3차 진입가가 손절선에 붙으면 3분할 불가
                continue
            if any(abs(x["stop"] - round(stop, 3)) < 1e-6 and x["style"] == style for x in plans if x["sb"] != sb):
                continue
            for u1q, u2q in ((.5, .25), (.5, .1), (.75, .5)):
                u1 = quant(mfe, 1 - u1q); u2 = quant(mfe, 1 - u2q)
                if u1 * atr_now < cost * 2 or u2 <= u1:
                    continue
                plans.append({"style": style, "weights": wts, "d2": round(d2, 3), "d3": round(d3, 3),
                              "stop": round(stop, 3), "u1": round(u1, 3), "u2": round(u2, 3), "cost": cost,
                              "u_rule": f"최대상승 상위 {int(u1q*100)}%/{int(u2q*100)}%", "sb": sb})
    return plans, q, mae, mfe


def evaluate(plan, evs, split, entry="close"):
    rs, qs, ex = [], [], {}
    for e in evs:
        if entry == "next_open":
            if abs(e["o_next"] / e["c"] - 1) * 100 > GAP_MAX:
                continue
            r, q, why = simulate(e, plan, entry_px=e["o_next"])
        else:
            r, q, why = simulate(e, plan)
        rs.append((e["d"], r)); qs.append(q); ex[why] = ex.get(why, 0) + 1
    if not rs:
        return None
    allr = [r for _, r in rs]
    isr = [r for d, r in rs if d < split]; oos = [r for d, r in rs if d >= split]
    return {"n": len(rs), "win%": round(sum(r > 0 for r in allr) / len(allr) * 100, 1),
            "ev%": round(st.mean(allr), 3), "IS_ev%": round(st.mean(isr), 3) if isr else None, "IS_n": len(isr),
            "OOS_ev%": round(st.mean(oos), 3) if oos else None, "OOS_n": len(oos),
            "avg_invested%": round(st.mean(qs), 1), "exits": ex, "worst%": round(min(allr), 2)}


def walk_forward(plans, evs):
    """연도별: 과거 연도 사례로 계획 선택 → 해당 연도 사례로 검증. 선택에 쓰지 않은 데이터로만 낸 기대값."""
    years = sorted({e["d"][:4] for e in evs})
    out, per = [], {}
    for y in years[2:]:
        tr = [e for e in evs if e["d"][:4] < y]; te = [e for e in evs if e["d"][:4] == y]
        if len(tr) < 15 or not te:
            continue
        best = max(plans, key=lambda p: st.mean(simulate(e, p)[0] for e in tr))
        r = [simulate(e, best)[0] for e in te]
        out += r; per[y] = {"n": len(r), "ev%": round(st.mean(r), 3)}
    if not out:
        return None
    return {"n": len(out), "ev%": round(st.mean(out), 3), "win%": round(sum(x > 0 for x in out) / len(out) * 100, 1),
            "years_positive": f"{sum(v['ev%'] > 0 for v in per.values())}/{len(per)}", "per_year": per}


def wilson(k, n, z=1.96):
    if n <= 0:
        return None
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; w = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0, c - w) * 100), round(min(1, c + w) * 100)]


# ------------------------------------------------------------------ 사례 선별·시나리오
def select_pool(evm, setup, etf, mup, vol_bucket=None, cut=None, near=None):
    """조건을 단계적으로 푼다: 셋업+자산군+시장국면+거래량 → 셋업+시장국면+거래량 → 셋업+시장국면 → 셋업."""
    base = evm[setup]
    if setup == "N" and near:
        down, disp = near
        b2 = [e for e in base if e["down"] == down]
        for w in (1.0, 2.0, 3.0, 5.0):
            base = [e for e in b2 if abs(e["disp"] - disp) <= w]
            if len(base) >= MIN_N * 4:
                break
    lo, hi = cut if cut else (None, None)

    def vb(e):
        return "적음" if e["sigv"] <= lo else ("많음" if e["sigv"] >= hi else "중간")
    steps = []
    if vol_bucket and lo is not None:
        steps.append(("셋업+자산군+시장국면+거래량", lambda e: e["etf"] == etf and e["mup"] == mup and vb(e) == vol_bucket))
        steps.append(("셋업+시장국면+거래량", lambda e: e["mup"] == mup and vb(e) == vol_bucket))
    steps.append(("셋업+시장국면", lambda e: e["mup"] == mup))
    steps.append(("셋업만(시장국면 조건 표본 부족)", lambda e: True))
    for name, f in steps:
        pool = [e for e in base if f(e)]
        if len(pool) >= MIN_N:
            return pool, name
    return base, "셋업만(표본 부족)"


def build(key, base_px, pool, cond, atr_now, split, kind_note, live_setup, vol_bucket, mkt, fresh):
    asset = asset_of(key); cost = M.ASSET_RULES[asset]["cost"]
    res = {"base_price": base_px, "base_note": kind_note, "atr_pct_now": round(atr_now, 2),
           "analogs": {"n": len(pool), "dates": len({e["d"] for e in pool}), "condition": cond,
                       "own_n": sum(e["code"] == key for e in pool),
                       "period": [min(e["d"] for e in pool), max(e["d"] for e in pool)] if pool else None}}
    if len(pool) < 10:
        res["verdict"] = "대기 — 근거 부족(사례 10건 미만)"
        return res
    plans, qd, mae, mfe = candidate_plans(pool, cost, atr_now, MAX_STOP[asset])
    if not plans:
        res["verdict"] = "대기 — 후보 계획 없음(손절폭 2% 미만 또는 익절폭이 비용 이하)"
        return res
    nd = len({e["d"] for e in pool})
    pct = lambda k: round(k * atr_now, 1)
    res["distribution"] = {
        "추가하락_ATR배수": {k: round(qd["mae"][p], 2) for k, p in (("상위25%", .75), ("중앙", .5), ("하위25%", .25), ("하위10%", .1))},
        "최대상승_ATR배수": {k: round(qd["mfe"][p], 2) for k, p in (("하위25%", .25), ("중앙", .5), ("상위25%", .75), ("상위10%", .9))},
        "예상반등구간": {"중앙": floor_px(base_px * (1 + pct(qd["mae"][.5]) / 100), key), "중앙%": pct(qd["mae"][.5]),
                    "하위10%": floor_px(base_px * (1 + pct(qd["mae"][.1]) / 100), key), "하위10%_pct": pct(qd["mae"][.1])},
        "예상상승구간": {"중앙": ceil_px(base_px * (1 + pct(qd["mfe"][.5]) / 100), key), "중앙%": pct(qd["mfe"][.5]),
                    "상위25%": ceil_px(base_px * (1 + pct(qd["mfe"][.75]) / 100), key), "상위25%_pct": pct(qd["mfe"][.75])}}
    scored = []
    for p in plans:
        r = evaluate(p, pool, split)
        if r and r["IS_n"] >= 10 and r["OOS_n"] >= 10:
            scored.append((min(r["IS_ev%"], r["OOS_ev%"]), r["ev%"], p, r))
    if not scored:
        scored = [(r["ev%"], r["ev%"], p, r) for p in plans for r in [evaluate(p, pool, split)] if r]
    scored.sort(key=lambda x: (-x[0], -x[1]))
    _, _, best, rb = scored[0]
    wf = walk_forward(plans, pool)
    cons = evaluate(best, pool, split, entry="next_open")

    def prob(level, arr, up):
        k = sum((x >= level) if up else (x <= level) for x in arr)
        p = k / len(arr)
        return {"p%": round(p * 100), "ci95": wilson(round(p * nd), nd)}
    px = lambda k, up=False: (ceil_px if up else floor_px)(base_px * (1 + k * atr_now / 100), key)
    three = best["style"] == "3분할"
    res["plan"] = {
        "style": best["style"], "weights": list(best["weights"]) if three else [100],
        "levels_atr": {k: best[k] for k in ("d2", "d3", "stop", "u1", "u2")},
        "levels_pct": {k: pct(best[k]) for k in ("d2", "d3", "stop", "u1", "u2")},
        "prices": {"1차 진입": base_px if live_setup else floor_px(base_px, key),
                   "2차 지정가": px(best["d2"]) if three else None, "3차 지정가": px(best["d3"]) if three else None,
                   "손절": px(best["stop"]), "1차 익절(50%)": px(best["u1"], True), "2차 익절(잔량)": px(best["u2"], True)},
        "prob": {"2차 체결": prob(best["d2"], mae, False) if three else None,
                 "3차 체결": prob(best["d3"], mae, False) if three else None,
                 "손절가 도달": prob(best["stop"], mae, False),
                 "1차 익절 도달": prob(best["u1"], mfe, True), "2차 익절 도달": prob(best["u2"], mfe, True)},
        "target_rule": best["u_rule"],
        "time_stop": "10거래일째 종가 잔량 청산, 1차 익절 후 손절선을 평균가로 상향",
        "backtest": rb, "walk_forward": wf, "next_open_conservative": cons,
        "selection": f"후보 {len(plans)}개 중 앞·뒤 구간 기대값의 작은 값이 가장 큰 계획. 워크포워드는 선택에 쓰지 않은 연도로 검증한 추정치"}
    wc = compare_weights(scored, plans, pool, split, px, base_px, live_setup, key)
    res["weights_compare"] = wc
    # 최적 비중 적용(v2.2): 대표 계획이 3분할이고 비교 결과 기대값 1위 비중이 있으면 그 비중으로 계획·성과를 다시 계산
    if wc.get("same_as_plan") and wc.get("applied_weights"):
        aw = tuple(int(x) for x in wc["applied_weights"].split("/"))
        if aw != tuple(best["weights"]):
            bw = dict(best, weights=aw)
            nz = sum(1 for x in aw if x)
            res["plan"]["style"] = {1: "1회", 2: "2분할", 3: "3분할"}[nz]
            res["plan"]["weights"] = list(aw) if nz > 1 else [100]
            res["plan"]["prices"]["2차 지정가"] = px(best["d2"]) if aw[1] else None
            res["plan"]["prices"]["3차 지정가"] = px(best["d3"]) if aw[2] else None
            res["plan"]["prob"]["2차 체결"] = prob(best["d2"], mae, False) if aw[1] else None
            res["plan"]["prob"]["3차 체결"] = prob(best["d3"], mae, False) if aw[2] else None
            res["plan"]["backtest"] = evaluate(bw, pool, split)
            res["plan"]["walk_forward"] = walk_forward([dict(p, weights=aw) for p in plans
                                                        if (p["style"] == "3분할") == (wc.get("mode") == "3분할")
                                                        and p["d2"] > p["stop"] + 0.2], pool)
            res["plan"]["next_open_conservative"] = evaluate(bw, pool, split, entry="next_open")
            rb = res["plan"]["backtest"]; wf = res["plan"]["walk_forward"]; cons = res["plan"]["next_open_conservative"]
        res["plan"]["weights_basis"] = wc["applied_basis"]
    pr = res["plan"]["prices"]; wts = res["plan"]["weights"]
    lv = [pr["1차 진입"], pr.get("2차 지정가"), pr.get("3차 지정가")]
    pairs = [(a, b) for a, b in zip(lv, wts) if a is not None and b]
    avgp = sum(a * b for a, b in pairs) / sum(b for _, b in pairs)
    res["plan"]["avg_price_full"] = round(avgp, 4)
    res["plan"]["stop_from_avg%_full"] = round((pr["손절"] / avgp - 1) * 100, 2)
    res["plan"]["stop_from_1st%"] = round((pr["손절"] / lv[0] - 1) * 100, 2)
    reasons = []
    if len(pool) < MIN_N:
        reasons.append(f"사례 {len(pool)}건 < {MIN_N}(근거 부족)")
    if wf is None or wf["n"] < 20:
        reasons.append("워크포워드 표본 부족(근거 부족)")
    elif wf["ev%"] <= 0:
        reasons.append("워크포워드 기대값 ≤ 0")
    if rb["ev%"] <= 0:
        reasons.append("전체 기대값 ≤ 0")
    if rb["OOS_ev%"] is not None and rb["OOS_ev%"] <= 0:
        reasons.append("뒤 구간 기대값 ≤ 0")
    if cons and cons["ev%"] <= 0:
        reasons.append("보수치(다음날 시가) 기대값 ≤ 0")
    if live_setup == "B" and vol_bucket == "적음" and mkt in ("KR", "US"):
        reasons.append("반등일 거래량 적음(국내·미국 검증: 성과 최저)")
    if "표본 부족" in cond:
        reasons.append("시장 국면 조건 미적용(표본 부족)")
    if not fresh:
        reasons.append("시세 신선도 미통과")
    if not live_setup:
        reasons.append("조건부 시나리오 — 트리거 가격 도달·셋업 확정 후 재실행")
    res["verdict"] = ("대기 — " + ", ".join(reasons)) if reasons else "시나리오 유효(과거 빈도 기준 기대값 양수)"
    return res


def live_state(key, data):
    m, t = key.split(":", 1)
    raw = data.get(key) or fetch_bars(key)
    bars = completed(raw, key)
    if m == "KR":
        q = M.kr_quote(t)
        seg = q.get("market_segment")
        today = M.now_kst().strftime("%Y-%m-%d"); live = bars
        if q.get("market_status") == "OPEN" and bars[-1][0] != today:
            tb = [b for b in M.kr_bars(t, 3) if b[0] == today]
            n_ = M.now_kst(); frac = min(max(((n_.hour - 9) * 60 + n_.minute) / 390, 0.05), 1.0)
            px = q["price"]
            live = bars + ([[today, tb[0][1], max(tb[0][2], px), min(tb[0][3], px), px, tb[0][5] / frac]] if tb
                           else [[today, px, px, px, px, bars[-1][5]]])
        return q, seg, bars, live
    if m == "US":
        r = M.us_chart(t, "5d")
        q = M.us_quote(t, r)
        live = bars
        u = us_now(); today = u.strftime("%Y-%m-%d")
        if "실시간" in q["tag"] and bars[-1][0] != today:
            tb = [b for b in M.us_bars(r) if b[0] == today]
            frac = min(max(((u.hour - 9) * 60 + u.minute - 30) / 390, 0.05), 1.0)
            px = q["price"]
            if tb:
                live = bars + [[today, tb[0][1], max(tb[0][2], px), min(tb[0][3], px), px, tb[0][5] / frac]]
        return q, ("ETF" if is_etf(key) else "US"), bars, live
    q = M.crypto_quotes([t])[0]
    rawb = raw if raw and raw[-1][0] != bars[-1][0] else M.crypto_bars(t, 3)
    cur = rawb[-1]
    n_ = M.now_kst(); frac = min(max(((n_.hour - 9) % 24 + n_.minute / 60) / 24, 0.05), 1.0)
    px = q.get("price") or cur[4]
    live = bars + ([[cur[0], cur[1], max(cur[2], px), min(cur[3], px), px, cur[5] / frac]] if cur[0] != bars[-1][0] else [])
    return q, "UPBIT-KRW", bars, live


def analyze(key, data, ev, reg_now, H, split):
    mkt = key.split(":")[0]
    etf = is_etf(key); asset = asset_of(key)
    q, seg, bars, live = live_state(key, data)
    if q.get("error"):
        return {"symbol": key, "error": q["error"]}
    px = q["price"]
    S = series(live); i = len(live) - 1
    setup, vol5, sigv, det = classify(S, i, etf, asset)
    atr_now = (S["atr"][i] or S["atr"][i - 1]) / S["c"][i] * 100
    mup = reg_now.get(mkt)
    out = {"symbol": key, "name": q.get("name") or key.split(":")[1], "market_segment": seg, "price": px,
           "currency": "USD" if mkt == "US" else "KRW", "traded_at_kst": q["traded_at_kst"], "tag": q["tag"],
           "fresh": q["fresh"], "state_basis": "진행 중 봉 잠정(현재가 반영)" if len(live) > len(bars) else "완성봉",
           "setup": SETUP_NAME.get(setup or "N"), "setup_detail": det, "atr14_pct": round(atr_now, 2),
           "market_regime": {"기준": BENCH[mkt], "상승국면": mup},
           "vol5_ratio": round(vol5, 2) if vol5 else None, "signal_vol_ratio": round(sigv, 2) if sigv else None,
           "horizon_days": H, "version": VERSION}
    if mkt == "CRYPTO":
        out["price_rounding"] = "업비트 원화마켓 호가단위 적용(일부 종목 예외 — 주문 전 확인)"
    hi20 = max(S["h"][i - 19:i + 1]); lo20 = min(S["l"][i - 19:i + 1])
    fib382 = hi20 - 0.382 * (hi20 - lo20); fib5 = hi20 - 0.5 * (hi20 - lo20)
    bnf_px = S["s20"][i] * det["disp_limit"] / 100
    down = det["EMA20<EMA60"]
    out["triggers"] = {
        "BNF 과매도 진입 가격(이격도 한도)": floor_px(bnf_px, key) if down else None,
        "눌림목 피보 0.382": floor_px(fib382, key), "눌림목 피보 0.5": floor_px(fib5, key),
        "EMA9(종가 회복 기준)": round(S["e9"][i], 2), "EMA20": round(S["e20"][i], 2), "EMA60": round(S["e60"][i], 2),
        "EMA20-EMA60 간격%": round((S["e20"][i] / S["e60"][i] - 1) * 100, 2)}
    evm = ev[mkt]
    cut = {s: (quant([e["sigv"] for e in evm[s]], 1 / 3), quant([e["sigv"] for e in evm[s]], 2 / 3)) for s in ("A", "B", "N") if evm[s]}
    vb = lambda s: ("적음" if sigv <= cut[s][0] else "많음" if sigv >= cut[s][1] else "중간") if s in cut else None
    # 현재 상태 계획
    cs = setup or "N"
    pool, cond = select_pool(evm, cs, etf, mup, vb(cs), cut.get(cs), near=(down, det["disp20"]) if cs == "N" else None)
    out["volume"] = {"basis": "신호 당일 거래량 ÷ 20일 평균" + (" (장중 누적을 하루치로 환산한 추정치)" if len(live) > len(bars) else ""),
                     "value": round(sigv, 2), "bucket": vb(cs)}
    cur = build(key, px, pool, cond, atr_now, split, "현재가", setup, vb(cs), mkt, q["fresh"])
    out["plan"] = cur.get("plan"); out["distribution"] = cur.get("distribution"); out["analogs"] = cur["analogs"]; out["weights_compare"] = cur.get("weights_compare")
    out["verdict"] = cur["verdict"]
    # BNF·눌림목 시나리오
    sc = {}
    if setup == "A":
        pA, cA = select_pool(evm, "A", etf, mup, vb("A"), cut.get("A"))
        sc["BNF"] = build(key, px, pA, cA, atr_now, split, "현재가(셋업 충족)", "A", vb("A"), mkt, q["fresh"])
    elif down:
        pA, cA = select_pool(evm, "A", etf, mup)
        sc["BNF"] = build(key, floor_px(bnf_px, key), pA, cA, atr_now, split,
                          f"BNF 트리거 가격(20일 이격도 {det['disp_limit']} 도달, 현재가 대비 {round((bnf_px / px - 1) * 100, 1)}%) — SMA20이 매일 바뀌므로 근사",
                          None, None, mkt, q["fresh"])
    else:
        sc["BNF"] = {"verdict": "해당 없음 — 상승 추세(EMA20≥EMA60)에서는 BNF 과매도 셋업이 성립하지 않음"}
    if setup == "B":
        pB, cB = select_pool(evm, "B", etf, mup, vb("B"), cut.get("B"))
        sc["눌림목"] = build(key, px, pB, cB, atr_now, split, "현재가(셋업 충족)", "B", vb("B"), mkt, q["fresh"])
    elif not down and px > S["e60"][i]:
        base = min(px, fib382)
        pB, cB = select_pool(evm, "B", etf, mup)
        sc["눌림목"] = build(key, floor_px(base, key), pB, cB, atr_now, split,
                          "피보 0.382 도달 후 종가가 EMA9 위·전일 대비 상승으로 마감할 때(현재가 대비 "
                          f"{round((base / px - 1) * 100, 1)}%)", None, None, mkt, q["fresh"])
    else:
        sc["눌림목"] = {"verdict": f"해당 없음 — 하락 추세(EMA20<EMA60, 간격 {out['triggers']['EMA20-EMA60 간격%']}%). "
                                 "EMA20이 EMA60을 상향 돌파하고 종가가 EMA60 위로 올라와야 눌림목 셋업 성립"}
    out["scenarios"] = sc
    out["caution"] = "과거 유사 사례 빈도이며 예측 보장값 아님. 유니버스는 현재 상장 대형주·메이저 코인 위주라 상향 편향 가능."
    if key.split(":")[1] not in UNIVERSE[mkt]:
        out["caution"] += (" 이 종목은 검증 유니버스 밖이다" + (" (코스닥 — 변동성·업종 특성 미반영)" if seg == "KOSDAQ" else "")
                           + ". 확률을 낮춰 해석한다.")
    return out


# ------------------------------------------------------------------ 보정 점검
def calibrate(mkt, data, ev, split):
    """뒤 구간 사례마다, 앞 구간 사례(같은 셋업·시장국면·거래량)로 예측한 '+1 ATR 도달'·'-1 ATR 도달' 확률과 실제를 비교."""
    rows = []
    for s in ("A", "B"):
        tr = [e for e in ev[s] if e["d"] < split]; te = [e for e in ev[s] if e["d"] >= split]
        if len(tr) < MIN_N or not te:
            continue
        lo, hi = quant([e["sigv"] for e in tr], 1 / 3), quant([e["sigv"] for e in tr], 2 / 3)
        vb = lambda e: "적음" if e["sigv"] <= lo else ("많음" if e["sigv"] >= hi else "중간")
        for e in te:
            pool = [x for x in tr if x["mup"] == e["mup"] and vb(x) == vb(e)]
            if len(pool) < MIN_N:
                pool = [x for x in tr if x["mup"] == e["mup"]] or tr
            mae, mfe = kdist(pool); m1, f1 = kdist([e])
            rows.append((s, sum(x >= 1 for x in mfe) / len(mfe), f1[0] >= 1, sum(x <= -1 for x in mae) / len(mae), m1[0] <= -1))
    out = {}
    for s in ("A", "B"):
        r = [x for x in rows if x[0] == s]
        if not r:
            continue
        res = {}
        for nm, pi, hi_ in (("+1ATR 도달", 1, 2), ("-1ATR 도달", 3, 4)):
            bins = {}
            for x in r:
                b = min(4, int(x[pi] * 5)); bins.setdefault(b, []).append((x[pi], x[hi_]))
            brier = st.mean((x[pi] - x[hi_]) ** 2 for x in r)
            base = st.mean(x[hi_] for x in r); bb = st.mean((base - x[hi_]) ** 2 for x in r)
            res[nm] = {"n": len(r), "예측평균%": round(st.mean(x[pi] for x in r) * 100, 1),
                       "실제%": round(base * 100, 1), "Brier": round(brier, 4), "기준Brier(실제 평균값으로 예측)": round(bb, 4),
                       "구간별(예측→실제)": {f"{b*20}-{b*20+20}%": f"{round(st.mean(p for p, _ in v)*100)}→{round(st.mean(h for _, h in v)*100)}% (n={len(v)})"
                                     for b, v in sorted(bins.items())}}
        out[SETUP_NAME[s]] = res
    return out


# ------------------------------------------------------------------ 실행
def norm(x):
    x = x.strip()
    if ":" not in x:
        return "KR:" + x if x.isdigit() else "US:" + x.upper()
    m, t = x.split(":", 1)
    m = m.upper()
    return f"{m}:{t if m == 'KR' else t.upper()}"


def prepare(mkts, keys, H, refresh=False):
    uni = [f"{m}:{c}" for m in mkts for c in UNIVERSE[m]] + [BENCH[m] for m in mkts]
    data = load_bars(list(dict.fromkeys(uni + keys)), refresh)
    reg, reg_now, ev = {}, {}, {}
    for m in mkts:
        bb = completed(data.get(BENCH[m]) or [], BENCH[m])
        reg[m] = regime_map(bb) if bb else {}
        reg_now[m] = reg[m][max(reg[m])] if reg[m] else None
        ev[m] = collect_events({k: v for k, v in data.items() if k.startswith(m + ":") and k.split(":")[1] in UNIVERSE[m]}, H, reg[m])
    return data, ev, reg_now


def judgment_candidates(res):
    """본인 판단용 후보 2종(v2.3): 최고 승률 1종목·최고 기대값 1종목을 서로 다른 종목으로 고른다.
    범위 = 각 종목의 현재 계획·BNF·눌림목 시나리오 중 워크포워드가 있는 것(금지 판정 제외). 표본 20건 이상 우선.
    최고 승률을 먼저 정하고, 최고 기대값은 그 종목을 뺀 나머지에서 고른다."""
    c = []
    for r in res:
        if r.get("error"):
            continue
        objs = [("현재 계획", r)] + [(k, v) for k, v in (r.get("scenarios") or {}).items() if isinstance(v, dict)]
        for nm, o in objs:
            pl = o.get("plan") or {}; wf = pl.get("walk_forward")
            if not wf or "금지" in str(o.get("verdict", "")):
                continue
            c.append({"symbol": r["symbol"], "name": r.get("name"), "scenario": nm, "wf_n": wf["n"],
                      "wf_win%": wf["win%"], "wf_ev%": wf["ev%"], "verdict": o.get("verdict"),
                      "evidence": "충분" if wf["n"] >= 20 else "근거 부족(워크포워드 20건 미만)"})
    if not c:
        return {"note": "워크포워드가 있는 시나리오 없음"}
    pool = [x for x in c if x["wf_n"] >= 20] or c
    tw = max(pool, key=lambda x: (x["wf_win%"], x["wf_n"]))
    rest = [x for x in pool if x["symbol"] != tw["symbol"]] or [x for x in c if x["symbol"] != tw["symbol"]]
    te = max(rest, key=lambda x: (x["wf_ev%"], x["wf_n"])) if rest else None
    ev1 = max(pool, key=lambda x: (x["wf_ev%"], x["wf_n"]))
    return {"최고 승률": tw, "최고 기대값": te,
            "note": ("최고 기대값 1위가 최고 승률 종목과 같아 다른 종목 중 1위를 표시: 전체 1위 " +
                     f"{ev1['symbol']} {ev1['scenario']} {ev1['wf_ev%']}%") if ev1["symbol"] == tw["symbol"] else ""}


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__); sys.exit(1)
    H = int(a[a.index("--h") + 1]) if "--h" in a else H_DEFAULT
    split = a[a.index("--split") + 1] if "--split" in a else SPLIT
    refresh = "--refresh" in a
    if "--calibrate" in a:
        m = a[a.index("--calibrate") + 1].upper()
        data, ev, _ = prepare([m], [], H, refresh)
        print(json.dumps({"version": VERSION, "market": m, "split": split, "calibration": calibrate(m, data, ev[m], split)},
                         ensure_ascii=False, indent=1))
        return
    skip = {a[a.index(f) + 1] for f in ("--h", "--split") if f in a}
    keys = [norm(x) for x in a if not x.startswith("--") and x not in skip]
    mkts = sorted({k.split(":")[0] for k in keys})
    data, ev, reg_now = prepare(mkts, keys, H, refresh)
    res = []
    for k in keys:
        try:
            res.append(analyze(k, data, ev, reg_now, H, split))
        except Exception as e:  # noqa
            res.append({"symbol": k, "error": f"{type(e).__name__}: {e}"})
    print(json.dumps({"generated_kst": M.now_kst().strftime("%Y-%m-%d %H:%M:%S"), "version": VERSION,
                      "market_regime_now": reg_now, "judgment_candidates": judgment_candidates(res),
                      "universe_events": {m: {s_: len(v) for s_, v in ev[m].items()} for m in mkts},
                      "results": res}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
