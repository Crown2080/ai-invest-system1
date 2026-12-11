#!/usr/bin/env python3
"""ai트레이딩 매매계획 산술·논리 검증 게이트 (출력 직전 필수 실행).

사용법
  python3 plan_check.py plan.json            # 파일 하나에 종목 1개(dict) 또는 여러 개(list)
  python3 plan_check.py '{"asset":"kr_stock", ...}'

입력 필드
  name        종목명
  symbol      종목 심볼(선택, 예 KR:005930 — 스윙·소량단타 중복 검사용)
  asset       kr_stock | kr_etf | us_stock | us_etf | crypto
  regime      A(BNF) | B(눌림목)            (선택, 손절폭 권장치 점검용)
  current     현재가 (market.py로 방금 확인한 값)
  entry_method split(기존 3분할, 기본) | confirm(확인 후 일괄 진입)
  entries     split: [1차, 2차, 3차] 진입가 / confirm: [진입가] 1개(확인 봉 종가 또는 현재가)
  weights     분할 비중 % (기본 split [30,30,40], confirm [100])
  confirm_signal  confirm 전용: 확정 | 잠정 | 없음 | 만료  (market.py confirm_entry.latest_signal 결과)
  market_gate     confirm 전용: 시장 추세 게이트 통과 여부 true/false
                  (국내 KODEX200_gate, 코인 BTC_gate의 uptrend / 미국은 VIX 필터 결과)
  low5        confirm 전용: 최근 5봉 실제 저점 (손절 위치 점검용)
  allowed_tranches  regime A + split 전용: market.py bnf_context.allowed_tranches (1|2|3)
                  1이면 1차만 활성·판정 최대 '조건부 매수', 2면 1·2차 활성, 3이면 전체 활성
  stop        최종 손절가
  tp1         1차 익절가 (50%)
  resistance  상단 참고 저항선 (선택)
  fx          원/달러 환율 (us_* 의 최소 시드 계산용, 선택)
  verdict     매수 가능 | 조건부 매수 | 대기 | 금지
  scores      {"data":0-20,"trend":0-25,"flow":0-25,"rr":0-20,"event":0-10}
  total       리포트에 적은 총점 (선택, 합계 일치 점검)
  grade       리포트에 적은 등급 A/B/C/관망 (선택)
  entry_timing confirm 전용(선택): close(신호 봉 종가, 기본) | next_open(추격 — FAIL)
  risk_pct    1회 허용 손실률 % (3분할 1.0 / 확인 진입 0.5)
  avg_turnover20  (선택, v4.2) 최근 20일 평균 거래대금(원). account_equity와 함께 넣으면
                  주문금액 ≤ 평균 거래대금의 1%가 되도록 권장비중을 자동 축소(유동성 상한)
  account_equity  (선택, v4.2) 계좌 평가액(원)
  industry    (선택, v4.2) 업종명. 매수 판정 종목은 held.industry_counts 포함 같은 업종 동시 2종목까지

소량단타(Part 3) 계획: "strategy":"scalp"를 넣는다(references/scalp.md).
  필수: name, symbol(예 KR:105560), asset(kr_stock|kr_etf), current, entries [1차 종가, 2차 지정가], stop, tp,
        signal_state(확정|잠정|없음|만료), verdict
  검사: 국내만, 2차 = 1차 -2%(ETF -1.5%), 손절 = 계획 평균가 -5%, 익절 = 계획 평균가 +3%(ETF +2%), 가격 순서,
        잠정 신호에 '매수 가능' 금지, 신호 없음·만료에 매수 판정 금지, 비중 = min(0.25% ÷ 1R, 4%) = 4%(v4.1)
  중복: 같은 symbol(없으면 name)이 스윙 매수 판정과 소량단타 매수 판정에 동시에 있으면 한쪽 FAIL.
        기본은 스윙 우선(소량단타 FAIL). 소량단타 계획에 "prefer":"scalp"를 넣으면 스윙 쪽을 FAIL.
  소량단타 슬롯: 매수 판정 동시 10종목·총 40% 이내(held.scalp_count·scalp_exposure_pct 포함, v4.1)
  종목 수 상한: 스윙 5종목과 소량단타 10종목을 따로 센다. 총노출 100%·열린 위험 3%는 합산.

포트폴리오 검사: {"plans":[...], "held":{"count":보유 종목 수,"exposure_pct":보유 비중 합%,"risk_pct":열린 위험 합%,
                  "scalp_count":보유 중 소량단타 종목 수,"scalp_exposure_pct":그 비중 합%}}
  스윙·소량단타 매수 판정을 합산해 상한(5종목·100%·3%)을 검사한다.
  매수 판정 종목을 R:R 높은 순으로 더해 동시 5종목·총노출 100%·열린 위험 3.0% 초과 시 FAIL.
  plans를 리스트로만 넣어도(보유 없음 가정) 추천 종목끼리의 합계를 검사한다.

출력: 계산값(가중평균가·비용반영 손익률·R:R·권장 비중·분할 금액·본절가)과 FAIL/WARN 목록.
FAIL이 하나라도 있으면 리포트를 고친 뒤 다시 실행한다.
"""
import json, sys

COST = {"kr_stock": 0.35, "kr_etf": 0.25, "us_stock": 0.35, "us_etf": 0.35, "crypto": 0.20}  # 왕복 % = 세금·수수료 + 슬리피지 편도 0.05%×2
MIN_STOP = 2.0  # 최소 손절폭 %(진입가·평균가 대비). 미만이면 매수 판정 불가(2026-12 v3 검증)
CAP = {"kr_stock": 20, "us_stock": 20, "kr_etf": 30, "us_etf": 30, "crypto": 15}
TP1_MIN = {"kr_stock": 6.0, "us_stock": 6.0, "crypto": 6.0, "kr_etf": 3.5, "us_etf": 3.5}
BNF_STOP = {"kr_stock": (3, 3), "kr_etf": (3, 3), "us_etf": (3, 3), "us_stock": (4, 4), "crypto": (4, 4)}  # 평균가 대비 손절 % (고정값)
PORT = {"max_pos": 5, "max_exp": 100.0, "max_risk": 3.0, "max_industry": 2}  # 포트폴리오 상한 (strategy.md 4-2절)
MAX = {"data": 20, "trend": 25, "flow": 25, "rr": 20, "event": 10}


SCALP = {"step2": {"kr_stock": 2.0, "kr_etf": 1.5}, "tp": {"kr_stock": 3.0, "kr_etf": 2.0}, "stop": 5.0,
         "risk": 0.25, "cap": 4.0, "max_pos": 10, "max_exp": 40.0, "tol": 0.3}  # v4.1  # references/scalp.md 고정값


def check_scalp(p):
    fail, warn = [], []
    a = p["asset"]
    if a not in ("kr_stock", "kr_etf"):
        return {"name": p.get("name"), "strategy": "scalp", "FAIL": [f"소량단타는 국내 주식·ETF만: {a}"], "WARN": [],
                "RESULT": "FAIL", "R:R": None, "권장비중%": 0, "열린위험%": 0}
    cur = float(p["current"]); e = [float(x) for x in p["entries"]]
    stop, tp = float(p["stop"]), float(p["tp"]); cost = COST[a]
    buy = p.get("verdict") in ("매수 가능", "조건부 매수")
    near = lambda x, y: abs(x / y - 1) * 100 <= SCALP["tol"]
    if len(e) != 2:
        fail.append(f"소량단타는 2분할(1차 종가·2차 지정가): {e}")
        e = (e + e)[:2]
    e2_rule = e[0] * (1 - SCALP["step2"][a] / 100)
    avg = (e[0] + e[1]) / 2
    stop_rule = avg * (1 - SCALP["stop"] / 100)
    tp_rule = avg * (1 + SCALP["tp"][a] / 100)
    tp_1only = e[0] * (1 + SCALP["tp"][a] / 100)
    if not near(e[1], e2_rule):
        fail.append(f"2차 지정가 {e[1]:,.0f} ≠ 규칙 {e2_rule:,.0f} (1차 -{SCALP['step2'][a]}%)")
    if not near(stop, stop_rule):
        fail.append(f"손절가 {stop:,.0f} ≠ 규칙 {stop_rule:,.0f} (계획 평균가 -5%)")
    if not near(tp, tp_rule):
        fail.append(f"익절가 {tp:,.0f} ≠ 규칙 {tp_rule:,.0f} (계획 평균가 +{SCALP['tp'][a]}%)")
    if not (tp_1only > e[0] > e[1] > stop):
        fail.append("가격 순서 위반: 익절 > 1차 > 2차 > 손절 불성립")
    sig = p.get("signal_state")
    if sig not in ("확정", "잠정", "없음", "만료"):
        fail.append("signal_state 누락 또는 값 오류(확정|잠정|없음|만료)")
    elif buy and sig in ("없음", "만료"):
        fail.append(f"신호 {sig}인데 매수 판정 → 대기")
    elif p.get("verdict") == "매수 가능" and sig == "잠정":
        fail.append("장중 잠정 신호는 '매수 가능' 불가 → '조건부 매수(오늘 종가 확인 시 종가 단일가)'")
    if buy and abs(e[0] / cur - 1) * 100 > 1.0:
        warn.append(f"1차 가격 {e[0]:,.0f}이 현재가 {cur:,.0f}와 1% 넘게 다름 — 신호 봉 종가로 갱신 필요")
    loss = SCALP["stop"] + cost
    size = min(SCALP["risk"] / loss * 100, SCALP["cap"])
    gain = SCALP["tp"][a] - cost
    return {"name": p.get("name"), "symbol": p.get("symbol"), "strategy": "scalp", "asset": a, "current": cur,
            "진입방식": "소량단타 2분할(50:50)", "계획평균가": round(avg), "2차 체결 시 익절가": round(tp_rule),
            "1차만 체결 시 익절가": round(tp_1only), "손절가(규칙)": round(stop_rule),
            "1R(비용 포함)%": round(loss, 2), "익절 시 손익%(비용 반영)": round(gain, 2),
            "R:R": f"1:{gain / loss:.2f}", "권장비중%": round(size, 2), "분할비중%": [round(size / 2, 2)] * 2,
            "시드100만원당 분할금액(원)": [round(size / 2 / 100 * 1_000_000)] * 2,
            "열린위험%": round(size / 100 * loss, 3), "1회허용손실%": SCALP["risk"],
            "타임스탑": "진입 후 3거래일째 종가 청산", "참고": "승률형 규칙 — R:R 1.5 기준 미적용(백테스트 승률 72~77%), 가격은 호가단위 보정값 허용(±0.3%)",
            "FAIL": fail, "WARN": warn, "RESULT": "PASS" if not fail else "FAIL"}


def grade_of(t):
    return "A" if t >= 80 else "B" if t >= 65 else "C" if t >= 50 else "관망"


def check(p):
    if p.get("strategy") == "scalp":
        return check_scalp(p)
    fail, warn = [], []
    a = p["asset"]
    if a not in COST:
        return {"name": p.get("name"), "FAIL": [f"asset 값 오류: {a}"]}
    cur, e = float(p["current"]), [float(x) for x in p["entries"]]
    method = p.get("entry_method", "split")
    if method not in ("split", "confirm"):
        return {"name": p.get("name"), "FAIL": [f"entry_method 값 오류: {method}"], "RESULT": "FAIL"}
    w = p.get("weights") or ([100] if method == "confirm" else [30, 30, 40])
    stop, tp1 = float(p["stop"]), float(p["tp1"])
    cost = COST[a]
    # 확인 진입은 2026-12 백테스트에서 뒤 구간 기대값이 음수(우위 미확인) → 기본 1회 허용 손실 0.5%
    risk = float(p.get("risk_pct", 0.5 if method == "confirm" else 1.0))
    if method == "confirm" and risk > 0.5:
        warn.append(f"확인 진입 1회 허용 손실 {risk}% — 백테스트상 우위 미확인으로 기본값은 0.5%")
    buy = p.get("verdict") in ("매수 가능", "조건부 매수")
    if len(e) != len(w):
        fail.append(f"진입가 개수({len(e)})와 비중 개수({len(w)}) 불일치")

    # 0) 확인 후 일괄 진입 전용 점검
    if method == "confirm":
        if len(e) != 1:
            fail.append(f"confirm 방식은 진입가 1개(일괄 매수)여야 함: {e}")
        sig = p.get("confirm_signal")
        if sig not in ("확정", "잠정", "없음", "만료"):
            fail.append("confirm_signal 누락 또는 값 오류(확정|잠정|없음|만료)")
        elif buy and sig in ("없음", "만료"):
            fail.append(f"확인 신호 {sig}인데 매수 판정 → 대기로 변경"
                        + (" (현재가가 신호 종가 이하로 회귀했거나 3봉 경과 — 백테스트상 기대값 음수)" if sig == "만료" else ""))
        elif p.get("verdict") == "매수 가능" and sig == "잠정":
            fail.append("장중 잠정 신호는 '매수 가능' 불가 → '조건부 매수(종가 확인 시)'로 변경")
        if p.get("market_gate") is None:
            fail.append("market_gate 누락(국내 KODEX200 / 코인 BTC 추세 게이트 결과)")
        elif buy and not p["market_gate"]:
            fail.append("시장 추세 게이트 미통과인데 매수 판정 → 대기/금지로 변경")
        if p.get("low5") is not None:
            lo5 = float(p["low5"])
            if stop >= lo5:
                fail.append(f"손절가({stop:,})가 5봉 실제 저점({lo5:,}) 이상 — 저점 바로 아래에 둬야 함")
            elif (lo5 - stop) / lo5 * 100 > 1.0:
                warn.append(f"손절가가 5봉 저점 대비 -{(lo5 - stop) / lo5 * 100:.2f}% — '저점 바로 아래' 기준(0.2%, 코인 0.5%)보다 멂")
        else:
            warn.append("low5 미입력 — 손절가가 실제 저점 바로 아래인지 점검 못 함")

    # 1) 가격 순서
    chain = [("1차 익절", tp1), ("현재가/1차 진입", max(cur, e[0]))] + \
            [(f"{i + 2}차 진입", x) for i, x in enumerate(e[1:])] + [("손절", stop)]
    if p.get("resistance") is not None:
        chain = [("참고 저항", float(p["resistance"]))] + chain
    for (n1, v1), (n2, v2) in zip(chain, chain[1:]):
        if not v1 > v2:
            fail.append(f"가격 순서 위반: {n1}({v1:,}) > {n2}({v2:,}) 불성립")
    if not all(x > y for x, y in zip(e, e[1:])):
        fail.append(f"진입가 순서 위반: {e}")
    if e[0] > cur * 1.005:
        warn.append(f"1차 진입가({e[0]:,})가 현재가({cur:,})보다 0.5% 이상 높음 — 추격 매수 구조인지 확인")
    if abs(sum(w) - 100) > 0.01:
        fail.append(f"분할 비중 합계 {sum(w)}% ≠ 100%")

    # 2) 비용 반영 손익
    avg = sum(x * y for x, y in zip(e, w)) / sum(w)
    stop_dist = (avg - stop) / avg * 100
    if buy and stop_dist < MIN_STOP:
        fail.append(f"손절폭 {stop_dist:.2f}% < {MIN_STOP}% — 비용·슬리피지가 R을 잠식(v3 검증) → 대기")
    if method == "confirm" and buy and p.get("entry_timing") == "next_open":
        fail.append("확인 진입 추격(다음 봉 시가 진입) 금지 — 신호 봉 종가에서만 진입(v3 검증: 추격 시 뒤 구간 수익 음수)")
    loss = (avg - stop) / avg * 100 + cost
    gain = (tp1 - avg) / avg * 100 - cost
    rr = gain / loss if loss > 0 else None
    gross_up = (tp1 / avg - 1) * 100
    if rr is None or rr <= 0:
        fail.append("손익비 계산 불가(손절가가 평균가 이상이거나 익절가가 평균가 이하)")
    if rr is not None and rr < 1.5 and buy:
        fail.append(f"R:R 1:{rr:.2f} < 1:1.5 인데 판정이 '{p.get('verdict')}' → 대기/금지로 변경")
    if gross_up < TP1_MIN[a] - 0.01:
        msg = f"1차 익절폭 +{gross_up:.2f}% < 자산 기준 +{TP1_MIN[a]}%"
        if p.get("regime") in ("A", "BNF") and method == "split":
            warn.append(msg + " — BNF는 R:R 1.5 이상 첫 저항 기준이라 허용")
        else:
            fail.append(msg + " — 유형 B·확인 진입의 1차 익절은 max(평균가 +최소폭, 20일 스윙 고점)")
    active = None
    if p.get("regime") in ("A", "BNF") and method == "split":
        if a == "crypto" and buy:
            fail.append("코인 유형 A(BNF) 3분할은 2026-12 백테스트에서 두 검증 구간 모두 기대값 음수 → '대기'(참고 시나리오만)")
        at = p.get("allowed_tranches")
        if at is None:
            warn.append("allowed_tranches 미입력 — BNF 하락 둔화 단계(bnf_context)를 확인하지 않음")
        elif at not in (1, 2, 3):
            fail.append(f"allowed_tranches 값 오류: {at} (1|2|3)")
        else:
            active = at
            if at == 1 and p.get("verdict") == "매수 가능":
                fail.append("하락 진행 중(둔화 신호 0개)인데 '매수 가능' → '조건부 매수(1차 30%만)'로 변경")
            if at < len(e):
                warn.append(f"현재 활성 주문은 {at}차까지 — {at + 1}차 이후는 체결 시점에 bnf_context 재확인 후 유지/취소")
    if p.get("regime") in ("A", "BNF") and method == "split":
        lo, hi = BNF_STOP[a]
        sl = (avg - stop) / avg * 100
        if sl > hi + 0.01:
            warn.append(f"BNF 손절폭 -{sl:.2f}%가 권장 상한 -{hi}% 초과")

    # 3) 1% 룰 비중 (+ v4.2 유동성 상한: 주문금액 ≤ 20일 평균 거래대금의 1%)
    size = min(risk / loss * 100, CAP[a]) if loss > 0 else 0
    capped = loss > 0 and risk / loss * 100 > CAP[a]
    liq_cap = None
    if p.get("avg_turnover20") and p.get("account_equity"):
        liq_cap = float(p["avg_turnover20"]) * 0.01 / float(p["account_equity"]) * 100
        if size > liq_cap:
            warn.append(f"유동성 상한 적용: 권장비중 {size:.2f}% → {liq_cap:.2f}% (20일 평균 거래대금의 1%)")
            size = liq_cap
    elif buy and a.startswith("kr"):
        warn.append("avg_turnover20·account_equity 미입력 — 유동성 상한(평균 거래대금 1%) 미검사")
    split = [size * x / 100 for x in w]
    per_m = [s / 100 * 1_000_000 for s in split]
    out_min = None
    if a != "crypto" and size > 0:
        px_krw = cur * float(p["fx"]) if a.startswith("us") and p.get("fx") else (cur if a.startswith("kr") else None)
        if px_krw:
            out_min = px_krw / (size / 100 * min(w) / 100)

    # 4) 점수·등급
    sc = p.get("scores") or {}
    total = None
    if sc:
        for k, mx in MAX.items():
            v = sc.get(k)
            if v is None:
                fail.append(f"세부 점수 누락: {k}")
            elif not 0 <= v <= mx:
                fail.append(f"세부 점수 범위 초과: {k}={v} (0~{mx})")
        total = sum(sc.get(k, 0) for k in MAX)
        if p.get("total") is not None and p["total"] != total:
            fail.append(f"총점 불일치: 표기 {p['total']} vs 합계 {total}")
        exp_rr = (8 if not any("가격 순서" in f for f in fail) else 0) + \
                 (6 if rr and rr >= 1.5 else 0) + (6 if rr and rr >= 2.0 else 0)
        if sc.get("rr") is not None and sc["rr"] != exp_rr:
            fail.append(f"손익비 점수 {sc['rr']} ≠ 규칙상 {exp_rr} (순서 8 + R:R≥1.5 6 + R:R≥2.0 6)")
        g = grade_of(total)
        if p.get("grade") and p["grade"] not in (g, g + "등급") and not (g == "관망" and "관망" in p["grade"]):
            fail.append(f"등급 불일치: 표기 {p['grade']} vs 총점 {total}점 → {g}")
        if buy and g == "관망":
            fail.append(f"총점 {total}점(관망)인데 판정이 '{p.get('verdict')}'")

    res = {
        "name": p.get("name"), "asset": a, "current": cur,
        "진입방식": "확인 후 일괄 진입" if method == "confirm" else "3분할",
        "BNF 활성 분할": (f"{active}차까지 (활성 비중 {sum(w[:active])}%, 손익·비중은 전량 체결 기준)"
                       if active else None),
        "타임스탑": ("1차 익절 전까지만 적용(A 3거래일 청산 / B 3거래일 점검→최대 10거래일), "
                 "최대 보유 20거래일(코인 20일)") if method == "confirm" else
                ("A 3거래일(코인 72h) 청산" if p.get("regime") in ("A", "BNF") else
                 "B 3거래일 점검 → 최대 10거래일"),
        "가중평균진입가": round(avg, 4), "왕복비용%": cost,
        "손절폭%(비용반영)": round(loss, 2), "1차익절폭%(비용반영)": round(gain, 2),
        "R:R": f"1:{rr:.2f}" if rr else None, "1차익절 R배수": f"+{rr:.2f}R" if rr else None,
        "본절스탑가(평균가+비용)": round(avg * (1 + cost / 100), 4),
        "1회허용손실%": risk, "권장비중%": round(size, 2), "상한캡적용": capped, "상한캡%": CAP[a],
        "유동성상한%": round(liq_cap, 2) if liq_cap is not None else None,
        "분할비중%": [round(x, 2) for x in split],
        "시드100만원당 분할금액(원)": [round(x) for x in per_m],
        ("1주 최소시드(원)" if method == "confirm" else "3분할 최소시드(원)"): round(out_min) if out_min else None,
        "열린위험%": round(size / 100 * loss, 3) if loss > 0 else None,
        "총점": total, "등급": grade_of(total) if total is not None else None,
        "FAIL": fail, "WARN": warn, "RESULT": "PASS" if not fail else "FAIL",
    }
    return res


def portfolio_check(out, held):
    """매수 판정 종목을 R:R 높은 순으로 기존 보유에 더해 상한을 검사한다.
    종목 수: 스윙 5종목(held.count = 스윙 보유 수), 소량단타 10종목(held.scalp_count)을 따로 센다(v4.1).
    총노출 100%·열린 위험 3%는 스윙·소량단타 합산(held.exposure_pct·risk_pct는 소량단타 포함 전체)."""
    n, exp, rk = int(held.get("count", 0)), float(held.get("exposure_pct", 0)), float(held.get("risk_pct", 0))
    ind = dict(held.get("industry_counts") or {})  # v4.2 동일 업종 동시 2종목 제한
    sn, se = int(held.get("scalp_count", 0)), float(held.get("scalp_exposure_pct", 0))
    # 같은 종목 스윙·소량단타 중복 → 한쪽만 (기본 스윙 우선, prefer=scalp면 소량단타 우선)
    key = lambda o: o.get("symbol") or o.get("name")
    for sc in [o for o in out if o.get("_buy") and o.get("strategy") == "scalp"]:
        for sw in [o for o in out if o.get("_buy") and o.get("strategy") != "scalp" and key(o) == key(sc)]:
            loser = sw if sc.get("_prefer") == "scalp" else sc
            loser["FAIL"].append(f"같은 종목 스윙·소량단타 중복({key(sc)}) → "
                                 + ("스윙 제외(prefer=scalp)" if loser is sw else "소량단타 제외(기본 스윙 우선)"))
            loser["RESULT"] = "FAIL"
    buys = [o for o in out if o.get("_buy") and o["RESULT"] == "PASS"]
    buys.sort(key=lambda o: -(float(o["R:R"].split(":")[1]) if o.get("R:R") else 0))
    rows = []
    for o in buys:
        is_sc = o.get("strategy") == "scalp"
        n2, e2, r2 = n + (0 if is_sc else 1), exp + o["권장비중%"], rk + (o["열린위험%"] or 0)
        why = [m for m, bad in (("스윙 동시 보유 5종목 초과", (not is_sc) and n2 > PORT["max_pos"]),
                                (f"총노출 {e2:.1f}% > 100%", e2 > PORT["max_exp"] + 0.01),
                                (f"열린 위험 {r2:.2f}% > 3.0%", r2 > PORT["max_risk"] + 0.001)) if bad]
        if o.get("industry") and ind.get(o["industry"], 0) + 1 > PORT.get("max_industry", 2):
            why.append(f"동일 업종({o['industry']}) {PORT.get('max_industry', 2)}종목 초과")
        if o.get("strategy") == "scalp":
            why += [m for m, bad in ((f"소량단타 동시 {SCALP['max_pos']}종목 초과", sn + 1 > SCALP["max_pos"]),
                                     (f"소량단타 총 {se + o['권장비중%']:.1f}% > {SCALP['max_exp']}%",
                                      se + o["권장비중%"] > SCALP["max_exp"] + 0.01)) if bad]
        if why:
            room = min(PORT["max_exp"] - exp, (PORT["max_risk"] - rk) / (o["열린위험%"] or 1) * o["권장비중%"])
            o["FAIL"].append("포트폴리오 상한 초과: " + ", ".join(why) +
                             (f" → 비중을 {max(room, 0):.1f}% 이하로 줄이거나 '대기'" if room > 0 and n2 <= PORT["max_pos"] and not any(("소량단타" in m) or ("업종" in m) for m in why) else " → '대기'"))
            o["RESULT"] = "FAIL"
        else:
            n, exp, rk = n2, e2, r2
            if o.get("industry"):
                ind[o["industry"]] = ind.get(o["industry"], 0) + 1
            if o.get("strategy") == "scalp":
                sn, se = sn + 1, se + o["권장비중%"]
        rows.append(o["name"] + (" [소량단타]" if o.get("strategy") == "scalp" else ""))
    return {"기존 보유": held, "통과 후 합계": {"스윙 종목": n, "총노출%": round(exp, 2), "열린위험%": round(rk, 3),
                                          "소량단타 종목": sn, "소량단타 비중%": round(se, 2)},
            "상한": PORT, "검사 순서(R:R 높은 순)": rows}


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    arg = sys.argv[1]
    data = json.loads(arg) if arg.strip().startswith(("{", "[")) else json.load(open(arg, encoding="utf-8"))
    held = None
    if isinstance(data, dict) and "plans" in data:
        held, data = data.get("held") or {}, data["plans"]
    items = data if isinstance(data, list) else [data]
    out = []
    for x in items:
        o = check(x)
        o["_buy"] = x.get("verdict") in ("매수 가능", "조건부 매수")
        o["_prefer"] = x.get("prefer")
        if x.get("symbol"):
            o["symbol"] = x["symbol"]
        if x.get("industry"):
            o["industry"] = x["industry"]
        out.append(o)
    port = portfolio_check(out, held if held is not None else {})
    for o in out:
        o.pop("_buy", None); o.pop("_prefer", None)
    res = out if len(out) > 1 else out[0]
    print(json.dumps({"plans": res, "portfolio": port} if len(out) > 1 or held is not None else res,
                     ensure_ascii=False, indent=1))
    sys.exit(1 if any(o["RESULT"] == "FAIL" for o in out) else 0)


if __name__ == "__main__":
    main()
