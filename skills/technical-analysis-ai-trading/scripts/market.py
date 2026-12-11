#!/usr/bin/env python3
"""ai트레이딩 시세 수집·지표 계산기 (표준 라이브러리만 사용).

원천 API의 원본 JSON을 직접 받아 현재가·체결 시각·신선도·일봉 지표를 계산한다.
웹 검색 스니펫이나 WebFetch 요약은 수치가 틀어지거나 수개월 지난 값이 섞일 수 있으므로,
가격·지표는 이 스크립트 결과를 1순위로 사용한다.

사용법
  python3 market.py quote   KR:005930 US:AAPL CRYPTO:BTC     # 현재가+체결시각+신선도
  python3 market.py analyze KR:005930 [US:SPY CRYPTO:XRP ...]  # 현재가+일봉지표+피보나치+수급/ETF/김프
  python3 market.py macro                                      # 지수·VIX·금리·달러·환율·BTC 김프
  python3 market.py drift KR:005930=205750 CRYPTO:BTC=71033000  # 분석에 쓴 가격 대비 현재가 괴리 재확인
옵션: --json (기계 판독용 JSON 출력)

심볼: KR:6자리코드(주식·ETF), US:티커(주식·ETF·^VIX 등), CRYPTO:티커(업비트 KRW 마켓)
"""
import json, sys, time, urllib.request, urllib.parse, re
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0"}
# 신선도 허용치(초): 장중 실시간 판정 기준
FRESH = {"KR": 5 * 60, "US": 20 * 60, "CRYPTO": 5 * 60, "FX": 30 * 60}
# 재확인(drift) 허용 괴리(%): 초과 시 타점 재계산 필요
DRIFT_LIMIT = {"KR": 1.0, "KR_ETF": 0.7, "US": 1.0, "US_ETF": 0.7, "CRYPTO": 1.5}


def now_kst():
    return datetime.now(KST)


def get(url, raw=False, enc="utf-8", tries=2):
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=12) as r:
                b = r.read()
            return b.decode(enc, "replace") if raw else json.loads(b.decode(enc))
        except Exception as e:  # noqa
            last = e
            time.sleep(0.8)
    raise RuntimeError(f"fetch failed: {url} ({last})")


def num(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = str(s).replace(",", "").replace("%", "").replace("+", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def fmt_age(sec):
    if sec is None:
        return "?"
    sec = int(sec)
    if sec < 120:
        return f"{sec}초"
    if sec < 7200:
        return f"{sec // 60}분"
    if sec < 172800:
        return f"{sec / 3600:.1f}시간"
    return f"{sec / 86400:.1f}일"


# ---------------------------------------------------------------- 지표
def sma(a, n):
    return sum(a[-n:]) / n if len(a) >= n else None


def ema_series(a, n):
    if len(a) < n:
        return []
    k = 2 / (n + 1)
    out = [sum(a[:n]) / n]
    for x in a[n:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def ema(a, n):
    s = ema_series(a, n)
    return s[-1] if s else None


def wilder(vals, n):
    if len(vals) < n:
        return []
    out = [sum(vals[:n]) / n]
    for v in vals[n:]:
        out.append((out[-1] * (n - 1) + v) / n)
    return out


def rsi(c, n=14):
    if len(c) <= n:
        return None
    g = [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    l = [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, al = wilder(g, n)[-1], wilder(l, n)[-1]
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def mfi(h, l, c, v, n=14):
    if len(c) <= n:
        return None
    tp = [(h[i] + l[i] + c[i]) / 3 for i in range(len(c))]
    pos = neg = 0.0
    for i in range(len(c) - n, len(c)):
        f = tp[i] * v[i]
        if tp[i] > tp[i - 1]:
            pos += f
        elif tp[i] < tp[i - 1]:
            neg += f
    return 100.0 if neg == 0 else 100 - 100 / (1 + pos / neg)


def stoch(h, l, c, n=14, k=3, d=3):
    if len(c) < n + k + d:
        return None, None
    raw = []
    for i in range(n - 1, len(c)):
        hh, ll = max(h[i - n + 1:i + 1]), min(l[i - n + 1:i + 1])
        raw.append(50.0 if hh == ll else (c[i] - ll) / (hh - ll) * 100)
    ks = [sum(raw[i - k + 1:i + 1]) / k for i in range(k - 1, len(raw))]
    ds = [sum(ks[i - d + 1:i + 1]) / d for i in range(d - 1, len(ks))]
    return ks[-1], ds[-1]


def macd(c, f=12, s=26, sig=9):
    ef, es = ema_series(c, f), ema_series(c, s)
    if not es:
        return None, None, None
    ef = ef[len(ef) - len(es):]
    line = [a - b for a, b in zip(ef, es)]
    sg = ema_series(line, sig)
    if not sg:
        return line[-1], None, None
    return line[-1], sg[-1], line[-1] - sg[-1]


def adx(h, l, c, n=14):
    if len(c) < 2 * n + 1:
        return None, None, None
    tr, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(up if up > dn and up > 0 else 0)
        mdm.append(dn if dn > up and dn > 0 else 0)
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    atr, sp, sm = wilder(tr, n), wilder(pdm, n), wilder(mdm, n)
    pdi = [100 * a / b if b else 0 for a, b in zip(sp, atr)]
    mdi = [100 * a / b if b else 0 for a, b in zip(sm, atr)]
    dx = [100 * abs(a - b) / (a + b) if a + b else 0 for a, b in zip(pdi, mdi)]
    ax = wilder(dx, n)
    return (ax[-1] if ax else None), pdi[-1], mdi[-1]


def bollinger(c, n=20, k=2):
    if len(c) < n:
        return None
    m = sum(c[-n:]) / n
    sd = (sum((x - m) ** 2 for x in c[-n:]) / n) ** 0.5
    return m + k * sd, m, m - k * sd


def ichimoku(h, l, c):
    def mid(i, n):
        return (max(h[i - n + 1:i + 1]) + min(l[i - n + 1:i + 1])) / 2
    i = len(c) - 1
    if i < 52 + 26:
        return None
    tenkan, kijun = mid(i, 9), mid(i, 26)
    j = i - 26  # 오늘 위치에 그려지는 구름 = 26봉 전 계산값
    span_a = (mid(j, 9) + mid(j, 26)) / 2
    span_b = mid(j, 52)
    top, bot = max(span_a, span_b), min(span_a, span_b)
    pos = "구름 위" if c[i] > top else ("구름 아래" if c[i] < bot else "구름 안")
    return {"전환선": tenkan, "기준선": kijun, "구름상단": top, "구름하단": bot, "위치": pos}


def fib_swing(dates, h, l, lookback=20):
    hs, ls, ds = h[-lookback:], l[-lookback:], dates[-lookback:]
    hi, lo = max(hs), min(ls)
    hi_d, lo_d = ds[hs.index(hi)], ds[ls.index(lo)]
    rng = hi - lo
    ratios = (0.236, 0.382, 0.5, 0.618)
    pull = {str(r): hi - rng * r for r in ratios}   # 고점→되돌림 지지(눌림목)
    bounce = {str(r): lo + rng * r for r in ratios}  # 저점→반등 저항(BNF 목표)
    trend = "상승 스윙(저점→고점)" if lo_d < hi_d else "하락 스윙(고점→저점)"
    return {"swing_high": [hi, hi_d], "swing_low": [lo, lo_d], "direction": trend,
            "pullback_support": pull, "bounce_resistance": bounce}


def trend_gate(c):
    """시장 추세 게이트: 종가 > EMA20 이고 EMA20 > EMA60 이면 상승 추세(매매 허용)."""
    e20, e60 = ema(c, 20), ema(c, 60)
    if e20 is None or e60 is None:
        return {"error": "일봉 부족(60봉 미만)"}
    return {"EMA20": e20, "EMA60": e60, "close": c[-1], "above_EMA20": c[-1] > e20,
            "EMA20>EMA60": e20 > e60, "uptrend": c[-1] > e20 and e20 > e60,
            "gap_close_vs_EMA20_pct": (c[-1] / e20 - 1) * 100,
            "gap_EMA20_vs_EMA60_pct": (e20 / e60 - 1) * 100,  # 음수면 이만큼 EMA20이 EMA60 아래 → 게이트 통과까지 거리
            "chg_3d_pct": (c[-1] / c[-4] - 1) * 100 if len(c) >= 4 else None}


SKILL_VERSION = "2026-12-08 v4.4"  # 예약 작업이 구버전 실행을 감지하는 기준
MIN_STOP_PCT = 2.0  # 모든 진입 방식의 최소 손절폭 %(진입가·평균가 대비). 이보다 좁으면 비용이 R을 잠식(2026-12 v3 검증)
STOP_BUFFER = 0.002  # 확인 진입 손절: 실제 저점 대비 0.2% 아래 (코인은 0.5%)


def confirm_entry(d, h, l, c, partial_today, buffer=STOP_BUFFER):
    """확인 후 일괄 진입 신호.

    조건(판정 봉 기준): ① 판정 봉 포함 최근 5봉 안에 저가가 20일 스윙 피보나치 0.382 되돌림가 이하로 내려감
    ② 판정 봉 종가 > EMA9 ③ 판정 봉 종가 > 전봉 종가.
    피보나치(20일 스윙)는 판정 봉까지의 데이터로 계산한다.
    당일 봉이 미완성이면 직전 완성봉으로 '확정' 판정하고, 당일 봉은 '장중 잠정'으로 따로 보여준다.
    손절가 = 최근 5봉 실제 저점 × (1 - buffer).
    """
    def judge(i):  # i = 판정 봉 인덱스(음수)
        n = len(c) + i + 1
        if n < 25:
            return {"error": "일봉 부족"}
        cc, hh, ll, dd = c[:n], h[:n], l[:n], d[:n]
        fib = fib_swing(dd, hh, ll, 20)
        lvl = fib["pullback_support"]["0.382"]
        low5 = min(ll[-5:])
        low5_d = dd[-5:][ll[-5:].index(low5)]
        e9 = ema(cc, 9)
        c1 = low5 <= lvl
        c2 = e9 is not None and cc[-1] > e9
        c3 = cc[-1] > cc[-2]
        return {"bar": dd[-1], "close": cc[-1], "prev_close": cc[-2], "EMA9": e9,
                "fib0382": lvl, "fib_direction": fib["direction"],
                "low5": low5, "low5_date": low5_d,
                "cond_dip_below_0382_in_5d": c1, "cond_close_above_EMA9": c2, "cond_close_up": c3,
                "signal": c1 and c2 and c3, "stop": low5 * (1 - buffer)}

    out = {"rule": "최근 5봉 내 저가 <= 피보 0.382 → 종가 > EMA9 그리고 종가 > 전일 종가 → 일괄 매수, "
                   f"손절 = 5봉 실제 저점 -{buffer * 100:.1f}%",
           "confirmed": judge(-2 if partial_today else -1)}
    out["confirmed"]["basis"] = "직전 완성봉(확정)" if partial_today else "최신 완성봉(확정)"
    if partial_today:
        p = judge(-1)
        p["basis"] = "당일 미완성봉(장중 잠정 — 종가 확인 전 진입 금지)"
        out["provisional_today"] = p
    # 신호 유효기간(2026-12 v3): 진입은 신호 봉 '종가'에서만 한다. 다음 봉 시가 추격은 백테스트에서 뒤 구간 연수익률 -0.03%로
    # 열위라 금지. 장중(당일 미완성봉)에는 provisional_today가 실행 대상이고(종가 확인 시 종가 매수), 지난 봉 신호는 모두 만료다.
    last_done = -2 if partial_today else -1
    out["latest_signal"] = None
    for back in range(0, 3):  # 최근 완성봉부터 3개 확인
        j = last_done - back
        if len(c) + j + 1 < 25:
            break
        s = out["confirmed"] if back == 0 else judge(j)
        if s.get("signal"):
            age = -j - 1  # 신호 봉 이후 지난 봉 수(당일 미완성봉 포함)
            stop_pct = (s["close"] - s["stop"]) / s["close"] * 100
            if age == 0:
                st = ("유효 — 신호 봉 종가로 체결 가능할 때만(국내 시간외 종가 15:40~16:00 등). "
                      "장전 리포트·다음 정규장 시가 추격은 금지")
            else:
                st = f"만료 — 신호 후 {age}봉, 종가 진입 시점 경과(추격 금지). 새 확인 신호 대기"
            if stop_pct < MIN_STOP_PCT:
                st = (st.replace("유효", "제외", 1) if st.startswith("유효") else st) + \
                     f" / 손절폭 {stop_pct:.2f}% < {MIN_STOP_PCT}% (비용이 R을 잠식)"
            out["latest_signal"] = {"bar": s["bar"], "age_bars": age, "signal_close": s["close"],
                                    "stop": s["stop"], "low5": s["low5"], "stop_pct": stop_pct,
                                    "min_stop_ok": stop_pct >= MIN_STOP_PCT, "status": st,
                                    "valid": st.startswith("유효")}
            break
    pt = out.get("provisional_today")
    if pt and pt.get("signal"):
        sp = (pt["close"] - pt["stop"]) / pt["close"] * 100
        pt["stop_pct"], pt["min_stop_ok"] = sp, sp >= MIN_STOP_PCT
        pt["action"] = ("종가 확인 시 종가 매수(국내 종가 단일가 15:20~15:30 / 미국 MOC / 코인 09:00 일봉 마감 직전)"
                        if sp >= MIN_STOP_PCT else f"손절폭 {sp:.2f}% < {MIN_STOP_PCT}% — 진입 제외")
    return out


def bnf_context(d, h, l, c, partial_today, ind):
    """유형 A(BNF)용 하락 추세 판정 + 하락 둔화 신호 + 현재가 위 저항대 사다리.

    추세·둔화 판정은 완성봉 기준(당일 봉이 미완성이면 직전 봉), 저항 사다리는 현재가 기준.
    둔화 신호 개수로 3분할 중 몇 차까지 주문을 살려 둘지 정한다(0개 1차만 / 1개 2차까지 / 2개 이상 3차까지).
    """
    n = len(c) - 1 if partial_today else len(c)
    if n < 40:
        return {"error": "일봉 부족(40봉 미만)"}
    cc, hh, ll, dd = c[:n], h[:n], l[:n], d[:n]
    e9, e20, e60 = ema(cc, 9), ema(cc, 20), ema(cc, 60)
    _, pdi, mdi = adx(hh, ll, cc)
    _, _, mdi1 = adx(hh[:-1], ll[:-1], cc[:-1])
    _, _, mdi2 = adx(hh[:-2], ll[:-2], cc[:-2])

    down = {
        "종가<EMA20": e20 is not None and cc[-1] < e20,
        "EMA20<EMA60": e20 is not None and e60 is not None and e20 < e60,
        "-DI>+DI": pdi is not None and mdi > pdi,
        "고점 낮아짐(5봉 vs 직전 5봉)": max(hh[-5:]) < max(hh[-10:-5]),
        "저점 낮아짐(5봉 vs 직전 5봉)": min(ll[-5:]) < min(ll[-10:-5]),
    }
    k = sum(down.values())
    state = "하락 추세 진행" if k >= 4 else "하락 약화·혼조" if k >= 2 else "하락 추세 아님"

    r_now, r_3 = rsi(cc), rsi(cc[:-3])
    # 상승 다이버전스: 최근 10봉 저점이 직전 10봉 저점보다 낮은데, 그 저점 봉의 RSI는 더 높음
    lo_a = min(ll[-10:]); ia = n - 10 + ll[-10:].index(lo_a)
    lo_b = min(ll[-20:-10]); ib = n - 20 + ll[-20:-10].index(lo_b)
    ra, rb = rsi(cc[:ia + 1]), rsi(cc[:ib + 1])
    low5 = min(ll[-5:])
    slow = {
        "RSI 상승 전환(3봉 전 35 미만에서 상승)": r_now is not None and r_3 is not None and r_3 < 35 and r_now > r_3,
        "-DI 2봉 연속 하락": None not in (mdi, mdi1, mdi2) and mdi < mdi1 < mdi2,
        "저점 갱신 멈춤(5봉 저점이 2봉 이상 전)": ll[-5:].index(low5) <= 2,
        "RSI 상승 다이버전스": lo_a < lo_b and None not in (ra, rb) and ra > rb,
        "종가>EMA9": e9 is not None and cc[-1] > e9,
    }
    s = sum(bool(v) for v in slow.values())
    tranche = 1 if s == 0 else 2 if s == 1 else 3
    stage = ("하락 진행 중 — 1차(30%)만, 2·3차 주문 보류" if s == 0 else
             "둔화 초기 — 1·2차까지, 3차는 둔화 신호 2개 이상일 때" if s == 1 else
             "둔화 확인 — 3분할 전체 허용")

    # 저항 사다리: 현재가(당일 포함 최신 종가) 위 레벨만, 가까운 순
    px = c[-1]
    fib = ind.get("fib20") or {}
    lv = [(f"피보 반등 {r_}", v) for r_, v in (fib.get("bounce_resistance") or {}).items()]
    if fib.get("swing_high"):
        lv.append(("20일 스윙 고점", fib["swing_high"][0]))
    for key in ("EMA9", "EMA20", "EMA60", "SMA20", "SMA60", "SMA112", "SMA224", "BB_mid"):
        if ind.get(key):
            lv.append((key, ind[key]))
    ich = ind.get("ichimoku") or {}
    for key in ("전환선", "기준선", "구름하단", "구름상단"):
        if ich.get(key):
            lv.append((f"일목 {key}", ich[key]))
    ladder = sorted(({"level": name, "price": v, "dist_pct": (v / px - 1) * 100}
                     for name, v in lv if v and v > px), key=lambda x: x["price"])
    # 1% 이내에 다른 레벨이 겹치면 저항 밀집대로 표시(돌파가 어려운 구간 → 1차 익절 후보로 우선)
    for i, x in enumerate(ladder):
        near = [y["level"] for j, y in enumerate(ladder) if j != i and abs(y["price"] / x["price"] - 1) <= 0.01]
        if near:
            x["cluster_with"] = near

    return {"basis": "직전 완성봉" if partial_today else "최신 완성봉", "bar": dd[-1],
            "downtrend_checks": down, "downtrend_state": f"{state} ({k}/5)",
            "slowdown_signals": slow, "slowdown_count": s,
            "allowed_tranches": tranche, "split_guide": stage,
            "RSI_now": r_now, "RSI_3bars_ago": r_3, "-DI": mdi, "+DI": pdi,
            "resistance_ladder": ladder}


ASSET_RULES = {  # 자산별 고정값(strategy.md와 동일). cost = 세금·수수료 왕복 + 슬리피지 편도 0.05%×2
    "kr_stock": {"tp1": 6.0, "disp_b": 110, "bnf_disp": 90, "bnf_step": 3.0, "bnf_stop": 3.0, "cost": 0.35},
    "kr_etf": {"tp1": 3.5, "disp_b": 107, "bnf_disp": 95, "bnf_step": 2.0, "bnf_stop": 3.0, "cost": 0.25},
    "us_stock": {"tp1": 6.0, "disp_b": 112, "bnf_disp": 90, "bnf_step": 3.0, "bnf_stop": 4.0, "cost": 0.35},
    "us_etf": {"tp1": 3.5, "disp_b": 107, "bnf_disp": 95, "bnf_step": 2.0, "bnf_stop": 3.0, "cost": 0.35},
    "crypto": {"tp1": 6.0, "disp_b": 117, "bnf_disp": 90, "bnf_step": 3.0, "bnf_stop": 4.0, "cost": 0.20},
}


def pullback_plan(d, o, h, l, c, v, partial_today, disp_max=110, tp1_min_pct=6.0, stop_fib=0.786, order_valid=5):
    """유형 B(눌림목) 3분할 계획을 산식으로 고정한다(2026-12 개선 백테스트 기준).

    조건(완성봉 기준): EMA20>EMA60, MACD(12,26,9)>0, ADX14>=20, 20일 이격도<=disp_max, 20일 스윙이 상승 스윙,
    5일 평균 거래량 < 20일 평균 거래량(거래량 감소 조정), 1차 진입가(피보 0.382) < 현재가.
    주문: 피보 0.382/0.5/0.618 지정가 30:30:40, order_valid 봉 동안 유효(미체결분 취소).
    손절: 스윙 고점 - (고점-저점)×stop_fib 의 0.2% 아래(종가 아닌 장중 이탈 기준).
    1차 익절: max(가중평균가 × (1+tp1_min_pct%), 20일 스윙 고점). R:R 판정은 plan_check가 한다.
    """
    n = len(c) - 1 if partial_today else len(c)
    if n < 60:
        return {"error": "일봉 부족(60봉 미만)"}
    dd, hh, ll, cc, vv = d[:n], h[:n], l[:n], c[:n], v[:n]
    e20, e60 = ema(cc, 20), ema(cc, 60)
    mac = macd(cc)[0]
    ad = adx(hh, ll, cc)[0]
    s20 = sma(cc, 20)
    disp = cc[-1] / s20 * 100 if s20 else None
    fib = fib_swing(dd, hh, ll, 20)
    v5, v20 = sma(vv, 5), sma(vv, 20)
    ps = fib["pullback_support"]
    hi, lo = fib["swing_high"][0], fib["swing_low"][0]
    entries = [ps["0.382"], ps["0.5"], ps["0.618"]]
    avg = (entries[0] * 30 + entries[1] * 30 + entries[2] * 40) / 100
    stop = (hi - (hi - lo) * stop_fib) * (1 - STOP_BUFFER)
    tp1 = max(avg * (1 + tp1_min_pct / 100), hi)
    conds = {"EMA20>EMA60": e20 is not None and e60 is not None and e20 > e60,
             "MACD>0": mac is not None and mac > 0, "ADX>=20": ad is not None and ad >= 20,
             f"이격도<={disp_max}": disp is not None and disp <= disp_max,
             "상승 스윙": fib["direction"].startswith("상승"),
             "거래량 감소 조정(5일<20일 평균)": v5 is not None and v20 is not None and v5 < v20,
             "1차 진입가<현재가": entries[0] < c[-1],
             f"손절폭>={MIN_STOP_PCT}%": (avg - stop) / avg * 100 >= MIN_STOP_PCT}
    return {"eligible": all(conds.values()), "stop_pct": (avg - stop) / avg * 100, "conditions": conds, "disparity20": disp, "ADX": ad, "MACD": mac,
            "entries": entries, "weights": [30, 30, 40], "avg": avg, "stop": stop, "tp1": tp1,
            "resistance": None, "order_valid_bars": order_valid,
            "rule": f"피보 0.382/0.5/0.618 지정가 30:30:40({order_valid}봉 유효), 손절 피보 {stop_fib} -0.2%, "
                    f"1차 익절 max(평균가 +{tp1_min_pct}%, 20일 스윙 고점)"}


def bnf_plan(ind, px, etf=False, stop_pct=3.0, cost=0.25, rr_min=1.5, step=None, disp_max=None):
    """유형 A(BNF) 3분할 계획을 산식으로 고정한다.

    조건: EMA20<EMA60, 20일 이격도<=90(지수·배당 ETF 95), RSI14<=30, 종가<볼린저 하단.
    주문: 1차 현재가(완성봉 종가), 2·3차 계단 -step%·-2step%(개별주·코인 3%, ETF 2%), 30:30:40.
    활성 주문 수는 bnf_context.allowed_tranches(둔화 신호 수)로 제한.
    손절: 가중평균가 × (1-stop_pct%), 단 3차 진입가 이상이면 3차 진입가 -0.5%.
    1차 익절: 저항 사다리 중 비용 반영 R:R>=rr_min을 만족하는 첫 저항(밀집대 우선)의 0.2% 아래. 없으면 진입 불가.
    """
    step = step if step is not None else (2.0 if etf else 3.0)
    disp_max = disp_max if disp_max is not None else (95 if etf else 90)
    bc = ind.get("bnf_context") or {}
    disp, r, bbl = ind.get("disparity20"), ind.get("RSI14"), ind.get("BB_lower")
    e20, e60 = ind.get("EMA20"), ind.get("EMA60")
    conds = {"EMA20<EMA60": e20 is not None and e60 is not None and e20 < e60,
             f"이격도<={disp_max}": disp is not None and disp <= disp_max,
             "RSI14<=30": r is not None and r <= 30,
             "종가<볼린저 하단": bbl is not None and px < bbl}
    # 손절폭 하한은 아래에서 평균가·손절가 확정 후 추가
    entries = [px, px * (1 - step / 100), px * (1 - 2 * step / 100)]
    avg = (entries[0] * 30 + entries[1] * 30 + entries[2] * 40) / 100
    stop = avg * (1 - stop_pct / 100)
    if stop >= entries[2]:
        stop = entries[2] * 0.995
    conds[f"손절폭>={MIN_STOP_PCT}%"] = (avg - stop) / avg * 100 >= MIN_STOP_PCT
    loss = (avg - stop) / avg * 100 + cost
    tp1, res, pick = None, None, None
    cands = []
    for x in bc.get("resistance_ladder") or []:
        t = x["price"] * 0.998
        gain = (t - avg) / avg * 100 - cost
        if loss > 0 and gain / loss >= rr_min:
            cands.append(x)
    if cands:
        pick = next((x for x in cands if x.get("cluster_with")), cands[0])
        tp1 = pick["price"] * 0.998
        lad = bc["resistance_ladder"]
        nxt = [x for x in lad if x["price"] > pick["price"] * 1.01]
        res = nxt[0]["price"] if nxt else None
    return {"eligible": all(conds.values()) and tp1 is not None, "conditions": conds,
            "entries": entries, "weights": [30, 30, 40], "avg": avg, "stop": stop, "tp1": tp1,
            "tp1_level": pick["level"] if pick else None, "resistance": res,
            "allowed_tranches": bc.get("allowed_tranches", 1),
            "rule": f"1차 종가, 2·3차 -{step}%·-{2 * step}%, 손절 평균가 -{stop_pct}%, "
                    f"1차 익절 = R:R {rr_min} 이상 첫 저항(밀집대 우선) -0.2%"}


def review_triggers(out, c, partial_today):
    """'대기' 종목이 다시 검토 대상이 되는 가격·지표 조건(대략값). 리포트의 재검토 조건 표에 그대로 옮긴다."""
    px = c[-1]
    ce = out["confirm_entry"]
    ls = ce.get("latest_signal")
    t = {}
    # ① 지난 신호는 회복 개념이 없다(종가 진입만 허용, 추격 금지 — v3)
    if ls and ls["valid"]:
        t["신호 회복"] = {"조건": "현재 유효 — 신호 봉 종가로 체결 가능할 때만"}
    else:
        t["신호 회복"] = {"조건": "해당 없음 — 지난 신호는 추격 금지, 아래 '새 확인 신호' 조건으로 종가 진입"}
    # ② 새 확인 신호: 판정 봉 종가 > max(EMA9, 전봉 종가), 그리고 최근 5봉 저점 ≤ 피보 0.382
    cur = ce.get("provisional_today") if partial_today else ce["confirmed"]
    if cur and "error" not in cur:
        base = c[-1] if not partial_today else c[-2]  # 다음 판정 봉의 전봉 종가
        need = max(out["EMA9"] or 0, base)
        f = lambda x: f"{x:,.0f}" if abs(x) >= 1000 else f"{x:,.4f}".rstrip("0").rstrip(".")
        t["새 확인 신호"] = {"조건": (f"{'오늘' if partial_today else '다음 봉'} 종가 > {f(need)} "
                                   f"(EMA9 {f(out['EMA9'])}·전봉 종가 {f(base)} 중 큰 값)"),
                         "5봉 내 0.382 이하 저점": cur["cond_dip_below_0382_in_5d"],
                         "필요 변화%": (need / px - 1) * 100}
    # ③ BNF 3분할 진입권: 이격도·RSI·볼린저 하단
    s20 = out.get("SMA20")
    if s20:
        t["BNF 3분할"] = {"이격도 90 가격(개별주·코인)": s20 * 0.90, "이격도 95 가격(지수·배당 ETF)": s20 * 0.95,
                         "볼린저 하단": out.get("BB_lower"), "현재 RSI14": out.get("RSI14"), "RSI 조건": "30 이하",
                         "필요 변화%(이격도 90)": (s20 * 0.90 / px - 1) * 100,
                         "참고": "SMA20이 매일 움직이므로 대략값"}
    # ④ 눌림목(B) 레짐 전환: EMA20 > EMA60
    e20, e60 = out.get("EMA20"), out.get("EMA60")
    if e20 and e60:
        t["눌림목 레짐"] = {"조건": "EMA20 > EMA60", "현재 EMA20/EMA60": [e20, e60],
                         "간격%": (e20 / e60 - 1) * 100, "충족": e20 > e60}
    return t


def indicators(bars, partial_today, stop_buffer=STOP_BUFFER, asset=None):
    d = [b[0] for b in bars]
    o, h, l, c, v = ([b[i] for b in bars] for i in range(1, 6))
    out = {"bars": len(c), "last_bar": d[-1], "last_bar_partial": partial_today}
    for n in (9, 12, 21, 26, 55, 20, 60, 120):
        out[f"EMA{n}"] = ema(c, n)
    for n in (5, 20, 60, 112, 120, 224):
        out[f"SMA{n}"] = sma(c, n)
    out["RSI14"] = rsi(c)
    out["MFI14"] = mfi(h, l, c, v)
    out["StochK"], out["StochD"] = stoch(h, l, c)
    out["MACD"], out["MACD_signal"], out["MACD_hist"] = macd(c)
    out["MACD_13_21_8"] = macd(c, 13, 21, 8)[0]
    out["ADX14"], out["+DI"], out["-DI"] = adx(h, l, c)
    bb = bollinger(c)
    out["BB_upper"], out["BB_mid"], out["BB_lower"] = bb if bb else (None,) * 3
    out["disparity20"] = c[-1] / out["SMA20"] * 100 if out["SMA20"] else None
    out["disparity25"] = c[-1] / sma(c, 25) * 100 if sma(c, 25) else None
    out["ichimoku"] = ichimoku(h, l, c)
    out["fib20"] = fib_swing(d, h, l, 20)
    out["confirm_entry"] = confirm_entry(d, h, l, c, partial_today, stop_buffer)
    # 거래량: 당일이 장중 부분봉이면 '장중 누적' 표시
    if len(v) >= 22:
        avg20 = sum(v[-21:-1]) / 20
        out["vol_today"] = v[-1]
        out["vol_vs_prev_pct"] = (v[-1] - v[-2]) / v[-2] * 100 if v[-2] else None
        out["vol_vs_avg20_pct"] = v[-1] / avg20 * 100 if avg20 else None
        if partial_today and len(v) >= 23:
            # 당일 봉이 미완성이면 위 비교는 '장중 누적' 기준이라 과소 표시됨 → 직전 완성봉 기준 병기
            avg_c = sum(v[-22:-2]) / 20
            out["vol_basis"] = "당일 미완성봉(장중 누적) — 완성봉 기준 수치 병기"
            out["vol_completed_vs_prev_pct"] = (v[-2] - v[-3]) / v[-3] * 100 if v[-3] else None
            out["vol_completed_vs_avg20_pct"] = v[-2] / avg_c * 100 if avg_c else None
    e20, e60 = out["EMA20"], out["EMA60"]
    out["EMA20>EMA60"] = (e20 > e60) if e20 and e60 else None
    out["bnf_context"] = bnf_context(d, h, l, c, partial_today, out)
    out["review_triggers"] = review_triggers(out, c, partial_today)
    if asset in ASSET_RULES:  # 자산을 알 때만 유형 A/B 계획을 산식으로 산출
        ar = ASSET_RULES[asset]
        out["pullback_plan"] = pullback_plan(d, o, h, l, c, v, partial_today, ar["disp_b"], ar["tp1"])
        out["bnf_plan"] = bnf_plan(out, c[-1], asset.endswith("etf"), ar["bnf_stop"], ar["cost"],
                                   step=ar["bnf_step"], disp_max=ar["bnf_disp"])
        if asset == "crypto":
            out["bnf_plan"]["note"] = "코인 유형 A 3분할은 판정 최대 '대기'(2026-12 백테스트) — 참고 시나리오만"
    return out


# ---------------------------------------------------------------- 국내 (네이버)
def kr_quote(code):
    b = get(f"https://m.stock.naver.com/api/stock/{code}/basic")
    ts = datetime.fromisoformat(b["localTradedAt"])
    age = (now_kst() - ts).total_seconds()
    status = b.get("marketStatus")  # OPEN / CLOSE
    is_etf = b.get("stockEndType") == "etf"
    if status == "OPEN":
        tag = "장중 실시간" if age <= FRESH["KR"] else f"⚠지연({fmt_age(age)}) — 재조회 필요"
        fresh = age <= FRESH["KR"]
    else:
        tag = "정규장 마감" if ts.date() == now_kst().date() else "휴장(직전 마감)"
        fresh = True
    q = {"symbol": f"KR:{code}", "name": b.get("stockName"), "type": "KR_ETF" if is_etf else "KR",
         "price": num(b["closePrice"]), "change_pct": num(b.get("fluctuationsRatio")),
         "traded_at_kst": ts.strftime("%Y-%m-%d %H:%M:%S"), "age_sec": int(age),
         "market_status": status, "tag": tag, "fresh": fresh, "currency": "KRW",
         "market_segment": b.get("stockExchangeName"),  # KOSPI / KOSDAQ → 시장 게이트 선택(v4.2)
         "source": "네이버 증권 m.stock.naver.com/api/stock/{code}/basic"}
    nx = b.get("overMarketPriceInfo") or {}
    if nx.get("overPrice") and nx.get("tradingSessionType") != "REGULAR_MARKET":
        q["after_hours_price"] = num(nx["overPrice"])
        q["after_hours_session"] = nx.get("tradingSessionType")
    return q


def kr_bars(code, count=260):
    x = get(f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count={count}&requestType=0",
            raw=True, enc="euc-kr")
    bars = []
    for m in re.finditer(r'data="([^"]+)"', x):
        p = m.group(1).split("|")
        bars.append([f"{p[0][:4]}-{p[0][4:6]}-{p[0][6:]}"] + [float(t) for t in p[1:6]])
    return bars


def kr_extra(code, is_etf):
    ex = {}
    tr = get(f"https://m.stock.naver.com/api/stock/{code}/trend?pageSize=10")
    rows = tr[:5]
    f = [num(r["foreignerPureBuyQuant"]) for r in rows]
    o = [num(r["organPureBuyQuant"]) for r in rows]

    def streak(a):
        if not a or a[0] == 0:
            return 0
        sgn, n = a[0] > 0, 0
        for x in a:
            if (x > 0) == sgn and x != 0:
                n += 1
            else:
                break
        return n if sgn else -n
    ex["flow_5d"] = {"dates": [r["bizdate"] for r in rows], "foreign_net_qty": f, "organ_net_qty": o,
                     "foreign_5d_sum": sum(f), "organ_5d_sum": sum(o),
                     "foreign_streak": streak(f), "organ_streak": streak(o),
                     "foreign_hold_ratio": rows[0].get("foreignerHoldRatio") if rows else None,
                     "note": "수량 기준(주). 최신일이 먼저. streak 양수=연속 순매수일, 음수=연속 순매도일. "
                             "장중에는 당일 수급 미포함(전일까지 확정치)."}
    if is_etf:
        it = get(f"https://m.stock.naver.com/api/stock/{code}/integration")
        k = it.get("etfKeyIndicator") or {}
        dev = k.get("deviationRate")
        if dev is not None and k.get("deviationSign") == "-":
            dev = -dev
        ex["etf"] = {"AUM(순자산)": k.get("totalNav"), "시가총액": k.get("marketValue"), "NAV": k.get("nav"),
                     "괴리율%": dev, "총보수%": k.get("totalFee"), "운용사": k.get("issuerName")}
        ti = {t["code"]: t["value"] for t in it.get("totalInfos", [])}
        ex["etf"]["기초지수"] = ti.get("etfBaseIdx")
        ex["etf"]["거래대금(당일)"] = ti.get("accumulatedTradingValue")
    return ex


# ---------------------------------------------------------------- 미국 (야후)
def us_chart(sym, rng="1y"):
    s = urllib.parse.quote(sym)
    r = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?interval=1d&range={rng}")["chart"]["result"][0]
    return r


def us_quote(sym, chart=None):
    r = chart or us_chart(sym, "5d")
    m = r["meta"]
    ts = datetime.fromtimestamp(m["regularMarketTime"], KST)
    age = (now_kst() - ts).total_seconds()
    reg = (m.get("currentTradingPeriod") or {}).get("regular") or {}
    now_ts = time.time()
    in_reg = reg and reg["start"] <= now_ts <= reg["end"]
    if in_reg:
        fresh = age <= FRESH["US"]
        tag = "미 정규장 실시간" if fresh else f"⚠지연({fmt_age(age)}) — 재조회 필요"
    else:
        fresh, tag = True, "미 정규장 마감(프리/애프터 별도 확인)"
    etf = m.get("instrumentType") == "ETF"
    prev = m.get("chartPreviousClose") if (r.get("timestamp") and len(r["timestamp"]) <= 2) else None
    closes = (r.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    closes = [x for x in closes if x is not None]
    if len(closes) >= 2:
        prev = closes[-2]
    chg = (m["regularMarketPrice"] / prev - 1) * 100 if prev else None
    return {"symbol": f"US:{sym}", "name": m.get("shortName") or m.get("longName"),
            "type": "US_ETF" if etf else "US", "price": m["regularMarketPrice"], "change_pct": chg,
            "traded_at_kst": ts.strftime("%Y-%m-%d %H:%M:%S"), "age_sec": int(age), "tag": tag, "fresh": fresh,
            "currency": m.get("currency"), "source": "Yahoo Finance chart API"}


def us_bars(r):
    q = r["indicators"]["quote"][0]
    m = r["meta"]
    bars = []
    n = len(r["timestamp"])
    for i, t in enumerate(r["timestamp"]):
        vals = [q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]]
        if None in vals and i == n - 1 and m.get("regularMarketPrice"):
            # 야후는 최신 봉 OHLC를 비워 보내는 경우가 있어 메타의 정규장 값으로 보완
            p = m["regularMarketPrice"]
            vals = [vals[0] or p, vals[1] or m.get("regularMarketDayHigh") or p,
                    vals[2] or m.get("regularMarketDayLow") or p, vals[3] or p,
                    vals[4] or m.get("regularMarketVolume") or 0]
        if None in vals:
            continue
        d = datetime.fromtimestamp(t, timezone(timedelta(seconds=r["meta"].get("gmtoffset", 0))))
        bars.append([d.strftime("%Y-%m-%d")] + [float(x) for x in vals])
    return bars


# ---------------------------------------------------------------- 환율·코인
def usdkrw():
    r = us_chart("KRW=X", "5d")
    m = r["meta"]
    ts = datetime.fromtimestamp(m["regularMarketTime"], KST)
    return {"rate": m["regularMarketPrice"], "at_kst": ts.strftime("%Y-%m-%d %H:%M"),
            "age_sec": int((now_kst() - ts).total_seconds()), "source": "Yahoo KRW=X"}


def crypto_quotes(tickers):
    mk = ",".join(f"KRW-{t}" for t in tickers)
    up = {x["market"][4:]: x for x in get(f"https://api.upbit.com/v1/ticker?markets={mk}")}
    fx = usdkrw()
    out = []
    for t in tickers:
        u = up.get(t)
        if not u:
            out.append({"symbol": f"CRYPTO:{t}", "error": "업비트 KRW 마켓 없음"})
            continue
        ts = datetime.fromtimestamp(u["trade_timestamp"] / 1000, KST)
        age = (now_kst() - ts).total_seconds()
        q = {"symbol": f"CRYPTO:{t}", "type": "CRYPTO", "price": u["trade_price"],
             "change_pct": u["signed_change_rate"] * 100, "traded_at_kst": ts.strftime("%Y-%m-%d %H:%M:%S"),
             "age_sec": int(age), "acc_trade_price_24h_krw": u["acc_trade_price_24h"],
             "fresh": age <= FRESH["CRYPTO"],
             "tag": "실시간" if age <= FRESH["CRYPTO"] else f"⚠지연({fmt_age(age)}) — 재조회 필요",
             "currency": "KRW", "source": "Upbit Open API /v1/ticker"}
        try:
            b = get(f"https://data-api.binance.vision/api/v3/ticker/24hr?symbol={t}USDT")
            bts = datetime.fromtimestamp(b["closeTime"] / 1000, KST)
            bp = float(b["lastPrice"])
            theo = bp * fx["rate"]
            q.update({"binance_usdt": bp, "binance_at_kst": bts.strftime("%Y-%m-%d %H:%M:%S"),
                      "binance_krw": theo, "usdkrw": fx["rate"], "usdkrw_at": fx["at_kst"],
                      "kimchi_premium_pct": (u["trade_price"] / theo - 1) * 100,
                      "kimchi_gap_krw": u["trade_price"] - theo})
        except Exception as e:  # noqa
            q["binance_error"] = str(e)
        out.append(q)
    return out


def upbit_warnings(tickers):
    allm = get("https://api.upbit.com/v1/market/all?isDetails=true")
    res = {}
    for m in allm:
        if m["market"].startswith("KRW-") and m["market"][4:] in tickers:
            ev = m.get("market_event") or {}
            cau = [k for k, v in (ev.get("caution") or {}).items() if v]
            res[m["market"][4:]] = {"유의종목(warning)": ev.get("warning"), "주의 플래그": cau}
    return res


def crypto_bars(t, count=200):
    c = get(f"https://api.upbit.com/v1/candles/days?market=KRW-{t}&count={count}")
    c = list(reversed(c))
    return [[x["candle_date_time_kst"][:10], x["opening_price"], x["high_price"], x["low_price"],
             x["trade_price"], x["candle_acc_trade_volume"]] for x in c]


# ---------------------------------------------------------------- 명령
def parse(sym):
    if ":" not in sym:
        raise SystemExit(f"심볼 형식 오류: {sym} (KR:005930 / US:AAPL / CRYPTO:BTC)")
    a, b = sym.split(":", 1)
    return a.upper(), b.upper() if a.upper() != "KR" else b


def cmd_quote(syms, deep=False):
    res, cryptos = [], []
    for s in syms:
        a, t = parse(s)
        if a == "CRYPTO":
            cryptos.append(t)
            continue
        try:
            if a == "KR":
                q = kr_quote(t)
                if deep:
                    bars = kr_bars(t)
                    partial = q["market_status"] == "OPEN"
                    if bars and bars[-1][0] != q["traded_at_kst"][:10] and q["market_status"] == "OPEN":
                        q["warn_bars"] = "일봉 최신일과 체결일 불일치"
                    q["indicators"] = indicators(bars, partial, asset="kr_etf" if q["type"] == "KR_ETF" else "kr_stock")
                    q.update(kr_extra(t, q["type"] == "KR_ETF"))
            elif a == "US":
                ch = us_chart(t, "2y" if deep else "5d")
                q = us_quote(t, ch)
                if deep:
                    q["indicators"] = indicators(us_bars(ch), "실시간" in q["tag"],
                                                 asset="us_etf" if q["type"] == "US_ETF" else "us_stock")
                    vals = [b[4] * b[5] for b in us_bars(ch)[-21:-1]]
                    q["avg_dollar_volume_20d"] = sum(vals) / len(vals) if vals else None
            else:
                raise SystemExit(f"알 수 없는 자산군: {a}")
        except Exception as e:  # noqa
            q = {"symbol": s, "error": str(e)}
        res.append(q)
    if cryptos:
        try:
            cq = crypto_quotes(cryptos)
            if deep:
                warn = upbit_warnings(cryptos)
                for q in cq:
                    t = q["symbol"].split(":")[1]
                    if "error" in q:
                        continue
                    q["indicators"] = indicators(crypto_bars(t), True, 0.005, asset="crypto")
                    q["upbit_event"] = warn.get(t)
            res += cq
        except Exception as e:  # noqa
            res.append({"symbol": ",".join(cryptos), "error": str(e)})
    for q in res:
        ind = q.get("indicators") or {}
        if ind.get("last_bar") and q.get("traded_at_kst"):
            gap = (datetime.fromisoformat(q["traded_at_kst"][:10]) - datetime.fromisoformat(ind["last_bar"])).days
            if gap > 4:
                q["warn_bars"] = f"일봉 마지막({ind['last_bar']})이 체결일보다 {gap}일 과거 — 일봉 데이터 오염 의심"
    return res


def cmd_macro():
    out = {}
    for name, sym in [("KOSPI", "KR_IDX:KOSPI"), ("KOSDAQ", "KR_IDX:KOSDAQ")]:
        try:
            b = get(f"https://m.stock.naver.com/api/index/{sym.split(':')[1]}/basic")
            out[name] = {"value": num(b["closePrice"]), "chg_pct": num(b.get("fluctuationsRatio")),
                         "status": b.get("marketStatus"), "at": b.get("localTradedAt")}
        except Exception as e:  # noqa
            out[name] = {"error": str(e)}
    for name, sym in [("S&P500", "^GSPC"), ("NASDAQ", "^IXIC"), ("NASDAQ100", "^NDX"), ("DOW", "^DJI"),
                      ("RUSSELL2000", "^RUT"), ("SOX", "^SOX"), ("VIX", "^VIX"), ("US10Y(%)", "^TNX"),
                      ("DXY", "DX-Y.NYB"), ("USDKRW", "KRW=X"), ("WTI", "CL=F"), ("GOLD", "GC=F")]:
        try:
            q = us_quote(sym)
            out[name] = {"value": q["price"], "chg_pct": q["change_pct"], "at_kst": q["traded_at_kst"],
                         "age": fmt_age(q["age_sec"])}
        except Exception as e:  # noqa
            out[name] = {"error": str(e)}
    try:
        b = crypto_quotes(["BTC", "USDT"])
        out["BTC"] = {k: b[0].get(k) for k in ("price", "change_pct", "traded_at_kst", "binance_usdt",
                                                "kimchi_premium_pct")}
        if len(b) > 1 and "price" in b[1]:
            out["USDT_KRW(테더김프 기준)"] = {"upbit": b[1]["price"], "usdkrw": b[0].get("usdkrw"),
                                         "tether_premium_pct": (b[1]["price"] / b[0]["usdkrw"] - 1) * 100
                                         if b[0].get("usdkrw") else None}
        bb = crypto_bars("BTC", 80)
        out["BTC_gate"] = trend_gate([x[4] for x in bb])
    except Exception as e:  # noqa
        out["BTC"] = {"error": str(e)}
    # 국내 확인 진입 시장 게이트: KODEX 200(069500) 일봉 추세
    try:
        out["KODEX200_gate"] = trend_gate([x[4] for x in kr_bars("069500", 80)])
    except Exception as e:  # noqa
        out["KODEX200_gate"] = {"error": str(e)}
    # v4.2: KOSDAQ 종목은 KODEX 코스닥150(229200) 게이트를 쓴다
    try:
        out["KOSDAQ150_gate"] = trend_gate([x[4] for x in kr_bars("229200", 80)])
    except Exception as e:  # noqa
        out["KOSDAQ150_gate"] = {"error": str(e)}
    return out


def cmd_drift(pairs):
    res = []
    for p in pairs:
        sym, used = p.split("=")
        used = float(used.replace(",", ""))
        q = cmd_quote([sym])[0]
        if "error" in q:
            res.append(q)
            continue
        d = (q["price"] / used - 1) * 100
        lim = DRIFT_LIMIT.get(q["type"], 1.0)
        res.append({"symbol": sym, "used_price": used, "now_price": q["price"], "drift_pct": d,
                    "limit_pct": lim, "now_at": q["traded_at_kst"], "tag": q["tag"],
                    "verdict": "OK" if abs(d) <= lim else "RECALC — 현재가 기준으로 타점·R:R·비중 재계산 필요"})
    return res


def r(x):
    if isinstance(x, float):
        return round(x, 4) if abs(x) < 100 else round(x, 2)
    if isinstance(x, dict):
        return {k: r(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [r(v) for v in x]
    return x


def main():
    a = [x for x in sys.argv[1:] if x != "--json"]
    if not a:
        print(__doc__)
        return
    cmd, rest = a[0], a[1:]
    started = now_kst().strftime("%Y-%m-%d %H:%M:%S KST")
    if cmd == "quote":
        out = cmd_quote(rest)
    elif cmd == "analyze":
        out = cmd_quote(rest, deep=True)
    elif cmd == "macro":
        out = cmd_macro()
    elif cmd == "drift":
        out = cmd_drift(rest)
    else:
        raise SystemExit(__doc__)
    print(json.dumps({"run_at": started, "skill_version": SKILL_VERSION, "result": r(out)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
