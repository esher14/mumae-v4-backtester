"""브라우저용 엔진(app/rules.js + app/engine.js)이 Python 엔진(mubae/rules.py + engine.py)과 같은 결과를 내는지 검증.
헤드리스 Edge/Chrome으로 JS를 실행한다. 가격은 저장소 app/data(고정 사본)라 어디서 돌려도 같은 결과.
실행: python test_js_engine.py
"""
import json

from headless import run_page
from mubae.engine import run  # 백테스트 반복(규칙 밖)
from mubae.rules import Config
from replay_tracker import load_bars, price_csv

CASES = [
    dict(ticker="TQQQ", n=20, target=None, start="2011-01-03", compound=True, fee=0.0),
    dict(ticker="TQQQ", n=40, target=10, start="2015-06-01", compound=True, fee=0.0),
    dict(ticker="TQQQ", n=30, target=25, start="2019-01-02", end="2023-06-30", compound=False, fee=0.0007, sec=0.0000206),
    dict(ticker="SOXL", n=20, target=None, start="2011-01-03", compound=True, fee=0.0),
    dict(ticker="SOXL", n=40, target=15, start="2020-02-03", compound=False, fee=0.0),
    dict(ticker="SOXL", n=30, target=20, start="2014-03-03", end="2021-12-31", compound=True, fee=0.001),
]


def py_result(c, bars):
    cfg = Config(ticker=c["ticker"], n=c["n"], target=c["target"], principal=20000, start=c["start"],
                 end=c.get("end"), compound=c["compound"], fee_rate=c["fee"], sec_rate=c.get("sec", 0.0))
    r = run(cfg, bars)
    return {"final": round(r.stats["final_equity"], 2), "mdd": round(r.stats["mdd_pct"], 2),
            "cycles": r.stats["cycles"], "rev": r.stats["reverse_entries"], "blocked": r.stats["blocked_exits"],
            "ends": [cy["end"] for cy in r.cycles], "lastT": round(r.daily[-1]["T"], 6)}


def main():
    from pathlib import Path
    root = Path(__file__).resolve().parent
    csv = {t: price_csv(t, offline=True)[0] for t in ("TQQQ", "SOXL")}
    bars = {t: load_bars(t) for t in ("TQQQ", "SOXL")}
    scripts = "\n".join(f"<script>{(root / 'app' / f).read_text(encoding='utf-8')}</script>" for f in ("rules.js", "engine.js"))
    js_cases = [{"ticker": c["ticker"], "n": c["n"], "target": c["target"], "principal": 20000, "start": c["start"],
                 "end": c.get("end"), "compound": c["compound"], "feeRate": c["fee"], "secRate": c.get("sec", 0.0)} for c in CASES]
    page = f"""<!doctype html><meta charset="utf-8"><pre id="out">pending</pre>
{scripts}
<script>
const CSV = {json.dumps(csv)};
const CASES = {json.dumps(js_cases)};
const bars = {{TQQQ: MubaeEngine.parseCSV(CSV.TQQQ), SOXL: MubaeEngine.parseCSV(CSV.SOXL)}};
try {{
  const res = CASES.map(c => {{ const r = MubaeEngine.run(c, bars[c.ticker]); return {{
    final: Math.round(r.stats.finalEquity*100)/100, mdd: Math.round(r.stats.mddPct*100)/100, cycles: r.stats.cycles,
    rev: r.stats.reverseEntries, blocked: r.stats.blockedExits, ends: r.cycles.map(x => x.end),
    lastT: Math.round(r.daily[r.daily.length-1].T*1e6)/1e6 }}; }});
  document.getElementById('out').textContent = JSON.stringify(res);
}} catch (e) {{ document.getElementById('out').textContent = 'ERROR ' + e.stack; }}
</script>"""
    txt = run_page(page)
    if not txt.startswith("["):
        print("JS 실행 실패:", txt)
        raise SystemExit(1)
    js = json.loads(txt)
    fails = 0
    for c, j in zip(CASES, js):
        p = py_result(c, bars[c["ticker"]])
        diff = {k: (p[k], j[k]) for k in p if (abs(p[k] - j[k]) > 0.011 if isinstance(p[k], float) else p[k] != j[k])}
        label = f"{c['ticker']} {c['n']}분할 목표{c['target']} {c['start']}~{c.get('end') or '끝'}"
        if diff:
            fails += 1
            print("FAIL", label, {k: (v if k != "ends" else f"py {len(v[0])}개 / js {len(v[1])}개") for k, v in diff.items()})
        else:
            print("OK  ", label, f"최종 ${p['final']:,.2f}, MDD {p['mdd']}%, 사이클 {p['cycles']}회")
    print("\n전체 결과:", "모두 일치" if not fails else f"{fails}건 불일치")
    raise SystemExit(1 if fails else 0)


if __name__ == "__main__":
    main()
