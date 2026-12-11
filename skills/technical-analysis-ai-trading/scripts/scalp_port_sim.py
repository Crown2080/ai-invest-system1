#!/usr/bin/env python3
"""소량단타 계좌 단위 시뮬레이션 (v4.1, 2026-12-07). 표준 라이브러리만 사용.
종목 단위 백테스트(scalp_bt.py)는 동시 보유 수 제한이 없다. 이 스크립트는 실제 운용처럼
동시 보유 상한·종목당 비중·정수 주(1주 미만이면 거래 안 함)를 적용해 계좌 수익률을 계산한다.

사용법
  python3 scalp_port_sim.py fetch kr53.json                 # 국내 53종목 일봉 수집(scalp_scan 유니버스 + 부진주 3)
  python3 scalp_port_sim.py run kr53.json [시드원] [슬롯] [종목비중%]   # 기본 10000000 10 4
  python3 scalp_port_sim.py grid kr53.json [시드원]          # v4(2×9.35) 포함 7개 구성 비교
가정: 규칙 C-E2-X2-5, 체결 보수 0.1%, 같은 날 신호는 ETF → 이격도 낮은 순.
"""
import json, sys, os, math, statistics as st
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv, ARGS = sys.argv[:1], sys.argv[1:]
import scalp_bt as B
import market as M
from scalp_scan import UNIVERSE

B.FILL_BUF = 0.1


def fetch(path):
    d = {}
    for c in UNIVERSE + ["051900", "036570", "003670"]:
        d["KR:" + c] = {"name": c, "bars": M.kr_bars(c, 1300)}
    json.dump(d, open(path, "w")); print(len(d), "saved", path)


def trades(d):
    tr = B.run(d, "C", "E2", "X2", 5.0, "KR")
    prep = {k: B.prep([b for b in v["bars"] if b[0] < B.TODAY]) for k, v in d.items()}
    for t in tr:
        S = prep[t["sym"]]; i = S["d"].index(t["d"])
        t.update(disp=S["c"][i] / S["s20"][i] * 100, exit=S["d"][min(i + t["held"], len(S["d"]) - 1)],
                 etf=t["sym"].split(":")[1] in B.ETF, px=S["c"][i])
    yrs = len(set(x for v in prep.values() for x in v["d"])) / 252
    return tr, yrs


def sim(tr, yrs, seed, slots, wt):
    op, tk, skip = [], [], 0
    for t in sorted(tr, key=lambda t: (t["d"], not t["etf"], t["disp"])):
        op = [e for e in op if e > t["d"]]
        if len(op) >= slots:
            continue
        n = int(seed * wt / 100 / 2 // t["px"])
        if n == 0:
            skip += 1; continue
        op.append(t["exit"]); tk.append((t, 2 * n * t["px"] / seed * 100))
    pnl = [t["ret"] * w / 100 for t, w in tk]; R = [t["R"] for t, _ in tk]; n = len(R); m = st.mean(R)
    eq = pk = dd = 0
    for (t, w), p in sorted(zip(tk, pnl), key=lambda x: x[0][0]["exit"]):
        eq += p; pk = max(pk, eq); dd = min(dd, eq - pk)
    y = {}
    for (t, w), p in zip(tk, pnl):
        y[t["d"][:4]] = round(y.get(t["d"][:4], 0) + p, 2)
    return {"구성": f"{slots}종목×{wt}%", "거래": n, "1주불가 제외": skip, "승률%": round(100 * sum(r > 0 for r in R) / n, 1),
            "평균R": round(m, 3), "t": round(m / st.stdev(R) * math.sqrt(n), 2), "연 계좌%": round(sum(pnl) / yrs, 2),
            "연 수익(원)": round(sum(pnl) / 100 * seed / yrs), "최대낙폭%": round(dd, 2), "1회 최대손실%": round(min(pnl), 2),
            "연도별 계좌%": y}


if __name__ == "__main__":
    if not ARGS:
        print(__doc__); sys.exit()
    cmd, path = ARGS[0], ARGS[1]
    if cmd == "fetch":
        fetch(path); sys.exit()
    tr, yrs = trades(json.load(open(path)))
    seed = float(ARGS[2]) if len(ARGS) > 2 else 10_000_000
    if cmd == "run":
        s = int(ARGS[3]) if len(ARGS) > 3 else 10; w = float(ARGS[4]) if len(ARGS) > 4 else 4.0
        print(json.dumps(sim(tr, yrs, seed, s, w), ensure_ascii=False, indent=1))
    else:
        for s, w in [(2, 9.35), (10, 2.0), (6, 3.33), (5, 4.0), (8, 2.5), (10, 3.0), (10, 4.0)]:
            print(json.dumps(sim(tr, yrs, seed, s, w), ensure_ascii=False))
