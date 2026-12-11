#!/usr/bin/env python3
"""국내 BNF·눌림목 리포트: 스킬 스크립트 실행 -> 금액 제거 -> PDF -> 텔레그램 전송.
사용: python3 scripts/daily_report.py [--no-send] [--extra KR:005930 ...]
환경변수: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (없으면 전송 생략, PDF만 생성)
시드 1,000만 원은 수량 계산에만 쓰고 리포트에는 금액·수량을 싣지 않는다."""
import json, os, subprocess, sys, glob, datetime as dt
from pathlib import Path
import requests
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph as _P, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

def Paragraph(t, st): return _P(escape(t), st)

ROOT = Path(__file__).resolve().parent.parent
SK = ROOT / "skills/technical-analysis-ai-trading/scripts"
OUT = ROOT / "reports"
SEED = 10_000_000
BASE = ["KR:069500", "KR:005930", "KR:000660"]  # 항상 포함(KODEX 200, 삼성전자, SK하이닉스)

def run(cmd, timeout=300):
    r = subprocess.run([sys.executable, *cmd], capture_output=True, text=True, timeout=timeout, cwd=SK)
    if r.returncode: raise RuntimeError(r.stderr[-500:])
    return json.loads(r.stdout)

def font():
    for p in glob.glob("/usr/**/NanumGothic.ttf", recursive=True) + glob.glob("/usr/local/**/NanumGothic.ttf", recursive=True):
        pdfmetrics.registerFont(TTFont("K", p)); return "K"
    try:
        import koreanize_matplotlib, os as _o
        pdfmetrics.registerFont(TTFont("K", _o.path.join(_o.path.dirname(koreanize_matplotlib.__file__), "fonts/NanumGothic.ttf"))); return "K"
    except Exception:
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium")); return "HYSMyeongJo-Medium"

def px(v): return "-" if v is None else f"{v:,.0f}"
def pc(v): return "-" if v is None else f"{v:+.1f}%"

def scen_rows(sc):
    p = sc.get("plan")
    if not p: return None
    pr, pb, wf = p["prices"], p["prob"], p.get("walk_forward") or {}
    w = "/".join(str(x) for x in p["weights"])
    rows = [["구분", "가격", "확률(95%CI)"],
            [f"1차 진입(비중 {w})", px(pr["1차 진입"]), ""],
            ["2차 진입", px(pr.get("2차 지정가")), f"{pb['2차 체결']['p%']}%" if pb.get("2차 체결") else "-"],
            ["손절(평균가 대비 %.1f%%)" % p["stop_from_avg%_full"], px(pr["손절"]), f"{pb['손절가 도달']['p%']}% {pb['손절가 도달']['ci95']}"],
            ["1차 익절(50%)", px(pr["1차 익절(50%)"]), f"{pb['1차 익절 도달']['p%']}% {pb['1차 익절 도달']['ci95']}"],
            ["2차 익절(잔량)", px(pr["2차 익절(잔량)"]), f"{pb['2차 익절 도달']['p%']}% {pb['2차 익절 도달']['ci95']}"]]
    perf = f"워크포워드 n={wf.get('n')} 승률 {wf.get('win%')}% 기대값 {wf.get('ev%')}% (양수 연도 {wf.get('years_positive')})"
    return rows, perf

def build(pm, scalp, path):
    f = font()
    S = lambda n, **k: ParagraphStyle(n, fontName=f, **k)
    h1, h2, b, sm = S("h1", fontSize=16, leading=20, spaceAfter=6), S("h2", fontSize=12, leading=15, spaceBefore=8, spaceAfter=3), S("b", fontSize=9, leading=12.5), S("sm", fontSize=7.5, leading=10, textColor=colors.grey)
    d = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
    el = [Paragraph(f"[국내 BNF·눌림목 리포트] {d:%y-%m-%d %H:%M} KST", h1)]
    reg = pm["market_regime_now"].get("KR")
    el.append(Paragraph(f"시장 국면(KODEX 200 기준): {'상승' if reg else '비상승(하락·횡보)'}. 가정: 시드·금액은 계산에만 사용, 리포트는 가격·비중·확률만 표기.", b))
    jc = pm["judgment_candidates"]
    el.append(Paragraph("본인 판단용 후보 2종 (정보 제공용, 판정 상향 없음)", h2))
    for k in ("최고 승률", "최고 기대값"):
        c = jc.get(k)
        if c: el.append(Paragraph(f"· {k}: {c['name']} [{c['scenario']}] 워크포워드 n={c['wf_n']} 승률 {c['wf_win%']}% 기대값 {c['wf_ev%']}% / 판정: {c['verdict'][:60]} / 진입 여부는 사용자 판단" + (" / 기대값 음수 — 과거 빈도상 손실 우위" if c['wf_ev%'] <= 0 else ""), b))
    el.append(Paragraph("소량단타(1~3거래일) 스캔", h2))
    sg = scalp.get("signals") or []
    if sg:
        for s in sg: el.append(Paragraph(f"· {s.get('name')} {s.get('판정(제안)')}", b))
    else:
        near = ", ".join(f"{n}({g:+.1f}%)" for _, n, g in scalp.get("closest_to_trigger", [])[:5])
        el.append(Paragraph(f"신호 종목 없음. 4조건에 가까운 종목(이격도 기준 괴리): {near}", b))
    for r in pm["results"]:
        el.append(Paragraph(f"{r['name']} ({r['symbol']}) 현재가 {px(r['price'])} · {r['tag']} · ATR {r['atr14_pct']}%", h2))
        el.append(Paragraph(f"셋업: {r['setup']} / 판정: {r['verdict'][:90]}", b))
        for nm in ("BNF", "눌림목"):
            sc = r["scenarios"][nm]
            t = scen_rows(sc)
            el.append(Paragraph(f"{nm}: " + (sc.get("verdict", "")[:110]), b))
            if t:
                rows, perf = t
                tb = Table(rows, colWidths=[62*mm, 35*mm, 60*mm])
                tb.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), f), ("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), .3, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee"))]))
                el += [tb, Paragraph(perf, sm)]
    el.append(Spacer(1, 6))
    el.append(Paragraph("※ 과거 유사 사례 빈도이며 예측 보장값이 아님. 투자 권유가 아님. 표본은 생존 대형주 위주라 상향 편향 가능. 출처: 네이버 증권·업비트·Yahoo Finance 원천 API(스킬 market.py).", sm))
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=14*mm, rightMargin=14*mm, topMargin=12*mm, bottomMargin=12*mm).build(el)

def summary(pm, scalp):
    d = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
    L = [f"[국내 BNF·눌림목] {d:%y-%m-%d %H:%M} KST", f"시장 국면: {'상승' if pm['market_regime_now'].get('KR') else '비상승'}"]
    for k in ("최고 승률", "최고 기대값"):
        c = pm["judgment_candidates"].get(k)
        if c: L.append(f"{k}: {c['name']}[{c['scenario']}] 승률 {c['wf_win%']}% / 기대값 {c['wf_ev%']}% (n={c['wf_n']})")
    L.append("소량단타: " + ("신호 " + ", ".join(s.get("name", "") for s in scalp["signals"]) if scalp.get("signals") else "신호 없음"))
    for r in pm["results"]:
        sc = r["scenarios"]["BNF"].get("plan")
        if sc: L.append(f"{r['name']} BNF 진입 {px(sc['prices']['1차 진입'])} 손절 {px(sc['prices']['손절'])} 익절 {px(sc['prices']['1차 익절(50%)'])}")
    L.append("과거 빈도 기반이며 투자 권유가 아님. 자세한 내용은 PDF 참고.")
    return "\n".join(L)

def send(text, pdf):
    tok, cid = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and cid): print("텔레그램 환경변수 없음 — 전송 생략"); return False
    u = f"https://api.telegram.org/bot{tok}"
    requests.post(f"{u}/sendMessage", data={"chat_id": cid, "text": text[:4000]}, timeout=30).raise_for_status()
    with open(pdf, "rb") as fh:
        requests.post(f"{u}/sendDocument", data={"chat_id": cid}, files={"document": fh}, timeout=60).raise_for_status()
    return True

def main():
    a = sys.argv[1:]; extra = [x for x in a if x.startswith("KR:")]
    scalp = run(["scalp_scan.py", "--seed", str(SEED)], 400)
    near = [c for c, _, _ in scalp.get("closest_to_trigger", [])[:4]]
    syms = list(dict.fromkeys(BASE + [s["symbol"] for s in scalp.get("signals", [])] + near + extra))
    pm = run(["prob_map.py", *syms], 400)
    OUT.mkdir(exist_ok=True)
    pdf = OUT / f"kr_report_{dt.datetime.now():%y%m%d}.pdf"
    build(pm, scalp, pdf)
    txt = summary(pm, scalp)
    print(txt); print("PDF:", pdf)
    if "--no-send" not in a: send(txt, pdf)

if __name__ == "__main__":
    main()
