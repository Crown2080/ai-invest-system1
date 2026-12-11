#!/usr/bin/env python3
"""소량단타 매매일지 집계·중단 기준 점검 (표준 라이브러리만 사용).

사용법
  python3 journal_stats.py 일지.csv
  양식: references/scalp-journal-template.csv (UTF-8, 첫 줄 헤더). 청산 전 행은 exit_price를 비워 둔다.

열
  date_in, symbol, name, asset(kr_stock|kr_etf), signal_state(확정|잠정), e1(1차 체결가), e2(2차 지정가),
  e2_filled(Y|N), exit_date, exit_price, exit_reason(tp|stop|time), note

계산(규칙 references/scalp.md와 같은 정의)
  q = 0.5(1차만) | 1.0(2차까지), 평균가 = 체결분 평균
  포지션 손익% = q × (청산가/평균가 − 1) × 100 − q × 왕복 비용
  R = 포지션 손익% ÷ (5% + 왕복 비용)   (계획 전량 기준 1R)

중단 기준(백테스트 53종목 328건 기준으로 정함, references/scalp.md '실전 운용 기준')
  즉시 일시중지: 연속 손실 6회 이상 (백테스트 최대 5회)
  20건 점검  : 승률 60% 미만 → 중단·재검토 (백테스트 20건 구간 중 11%만 해당)
  40건 점검  : 승률 60% 미만 그리고 평균 R ≤ 0 → 규칙 폐기 검토
"""
import csv, json, sys

COST = {"kr_stock": 0.35, "kr_etf": 0.25}
STOP = 5.0
BT = {"win%": 75.0, "avgR": 0.088, "max_consec_loss": 5}   # 2026-12-07 v4.1 정수 주 시뮬레이션(10종목×4%, 시드 1천만 원, 208건)


def main():
    if len(sys.argv) < 2:
        print(__doc__); return
    rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8-sig")))
    done, openp = [], []
    for r in rows:
        if not (r.get("e1") or "").strip():
            continue
        if not (r.get("exit_price") or "").strip():
            openp.append(r.get("name") or r.get("symbol")); continue
        a = r.get("asset", "kr_stock").strip() or "kr_stock"
        e1 = float(r["e1"]); e2 = float(r["e2"]) if (r.get("e2") or "").strip() else e1
        filled = (r.get("e2_filled") or "N").strip().upper() == "Y"
        q = 1.0 if filled else 0.5
        avg = (e1 + e2) / 2 if filled else e1
        pnl = q * (float(r["exit_price"]) / avg - 1) * 100 - q * COST[a]
        R = pnl / (STOP + COST[a])
        done.append({"date": r["date_in"], "name": r.get("name"), "R": round(R, 3), "pnl%": round(pnl, 3),
                     "reason": r.get("exit_reason"), "e2_filled": filled})
    done.sort(key=lambda x: x["date"])
    n = len(done)
    out = {"청산 완료": n, "보유 중": openp}
    if n:
        wins = sum(1 for d in done if d["R"] > 0)
        cur = mx = 0
        for d in done:
            cur = cur + 1 if d["R"] <= 0 else 0; mx = max(mx, cur)
        win = round(wins / n * 100, 1); avgR = round(sum(d["R"] for d in done) / n, 3)
        flags = []
        if cur >= 6:
            flags.append("즉시 일시중지: 현재 연속 손실 %d회 (백테스트 최대 %d회)" % (cur, BT["max_consec_loss"]))
        if n >= 20 and win < 60:
            flags.append(f"20건 점검 미달: 승률 {win}% < 60% → 중단·재검토")
        if n >= 40 and win < 60 and avgR <= 0:
            flags.append(f"40건 점검 미달: 승률 {win}%·평균 R {avgR} → 규칙 폐기 검토")
        out.update({"승률%": win, "평균R": avgR, "누적R": round(sum(d["R"] for d in done), 2),
                    "현재 연속 손실": cur, "최대 연속 손실": mx,
                    "2차 체결률%": round(sum(d["e2_filled"] for d in done) / n * 100, 1),
                    "청산 사유": {k: sum(1 for d in done if d["reason"] == k) for k in ("tp", "stop", "time")},
                    "백테스트 기준": BT,
                    "판정": flags or ([f"정상 — 20건까지 {20 - n}건 남음"] if n < 20 else ["정상 — 기준 이내"]),
                    "거래": done})
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
