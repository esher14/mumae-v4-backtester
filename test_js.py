"""브라우저 쪽 JS가 Python 규칙·엔진과 같은 결과를 내는지 검증한다(헤드리스 Edge/Chrome, headless.py가 찾음).

가격은 저장소 app/data(고정 사본)라 어디서 돌려도 같은 결과. 네 구역을 차례로 돌리고, 한 구역이 오류로 멈춰도 나머지는 계속한다.
  1) 시나리오 JS 규칙   : test_rules.py의 드문 분기 시나리오를 JS 규칙(rules.js)으로 돌려 Python 규칙과 날마다 비교
  2) JS 엔진            : 백테스트 페이지 엔진(rules.js + engine.js) 결과 = Python 엔진(실제 가격 6개 설정)
  3) 시나리오 기록장    : 같은 시나리오를 기록장 기록으로 만들어 규칙 = replay_tracker = 기록장 계산부(tracker-core.js)
  4) 기록장             : 엔진 run()의 가정 체결을 기록장 기록으로 만들어 엔진 = replay_tracker = 기록장 계산부(실제 가격 7개 기간)
실행: python test_js.py   (하나라도 다르면 종료 코드 1)
"""
import json
import math
import traceback
from pathlib import Path

import test_rules as TR
from headless import run_page
from mubae.engine import run  # 백테스트 반복(규칙 밖)
from mubae.rules import Config, State, apply_day, judge_fills, make_orders, order_tick
from replay_tracker import TOL, load_bars, parse_bars, price_csv, replay_js, replay_py

ROOT = Path(__file__).resolve().parent
SCENARIOS = TR.SCENARIOS


# ── 공용 ──────────────────────────────────────────────────────────
def sc_csv(sc) -> str:
    """시나리오 가격 CSV(기록장 재생용)."""
    rows = ["date,open,high,low,close,split"] + [f"{b.date},{b.open},{b.high},{b.low},{b.close},1.0" for b in TR.sc_bars(sc)]
    return "\n".join(rows) + "\n"


def sc_tracker(sc, days) -> dict:
    """시나리오의 가정 체결(1주 이상)을 기록장 기록으로 만든 가상 기록장(중간 진입)."""
    c, s, k = sc["cfg"], sc["start"], len(sc["pre"])
    return {"id": sc["key"], "name": sc["key"], "ticker": c["ticker"], "n": c["n"], "target": c.get("target"),
            "feeRate": c.get("fee_rate", 0.0) * 100, "secRate": c.get("sec_rate", 0.0) * 100,
            "start": {"kind": "mid", "begin": TR.DATES[k], "asOf": TR.DATES[k - 1], "cash": s["cash"],
                      "shares": s["shares"], "avg": s["avg"], "T": s["T"], "mode": s["mode"],
                      "revFirst": s.get("rev_first", False)},
            "records": [{"date": d["date"], "close": d["close"],
                         "fills": [{"role": r, "qty": q, "price": p} for r, q, p in d["fills"] if q > 0]} for d in days]}


def same(a, b):
    """기록장 비교 허용 오차(replay_tracker와 같은 기준)로 상태가 같은지."""
    return (a["shares"] == b["shares"] and abs(a["avg"] - b["avg"]) <= TOL["avg"] and abs(a["cash"] - b["cash"]) <= TOL["cash"]
            and abs(a["T"] - b["T"]) <= TOL["T"] and a["mode"] == b["mode"])


# ── 1) 시나리오 JS 규칙 = Python 규칙 ───────────────────────────────
SCENARIO_JS = """
// 드문 분기 시나리오: test_rules.simulate 와 같은 순서로 규칙 함수(MubaeRules)를 하루씩 부른다(strict 반영).
function simScenario(sc) {
  const RU = MubaeRules, cfg = sc.cfg, st = Object.assign({}, sc.start);
  let closes = sc.pre.slice();
  return sc.days.map((C) => {
    const tick = RU.orderTick(cfg, closes[closes.length - 1]);
    const o = RU.makeOrders(st, cfg, tick, closes.reduce((a, c) => a + c, 0) / closes.length, st.cash);
    const fills = RU.judgeFills(st, o, cfg, C, C);
    const res = RU.applyDay(st, o, cfg, fills, C);
    closes = closes.concat([C]).slice(-5);
    return { kind: o.kind, tick, fills: fills.map((f) => [f.role, f.qty, f.price]), events: res.events,
      flags: [res.reverseEntry, res.blockedExit, res.reverseExit],
      state: { shares: st.shares, avg: st.avg, cash: st.cash, T: st.T, mode: st.mode, revFirst: st.revFirst } };
  });
}
// 0주 본주문은 T에 넣지 않는다(applyDay 단독)
function zeroQty() {
  const st = { cash: 43.25, shares: 100, avg: 50, T: 19, mode: 'NORMAL', revFirst: false };
  const o = { kind: 'BACK', buys: [[43.24, 1, 1.0, '별지점']], tierAmt: 0, tierBase: 0, locSells: [], mocSell: 0, limitSell: null };
  MubaeRules.applyDay(st, o, { n: 20, target: 15, feeRate: 0.0007 }, [{ role: 'starBuy', qty: 0, price: 43.24 }], 43.24);
  return [st.T, st.mode, st.shares];
}
"""


def scenario_rules() -> int:
    js_sc = [{"key": sc["key"], "pre": sc["pre"], "days": sc["days"],
              "cfg": {"ticker": sc["cfg"]["ticker"], "n": sc["cfg"]["n"], "target": sc["cfg"].get("target"),
                      "feeRate": sc["cfg"].get("fee_rate", 0.0), "secRate": sc["cfg"].get("sec_rate", 0.0)},
              "start": {**{k: v for k, v in sc["start"].items() if k != "rev_first"}, "revFirst": sc["start"].get("rev_first", False)}}
             for sc in SCENARIOS]
    page = f"""<!doctype html><meta charset="utf-8"><pre id="out">pending</pre>
<script>{(ROOT / 'app' / 'rules.js').read_text(encoding='utf-8')}</script>
<script>{SCENARIO_JS}
try {{
  const SC = {json.dumps(js_sc, ensure_ascii=False)};
  document.getElementById('out').textContent = JSON.stringify({{ sc: SC.map(simScenario), zero: zeroQty() }});
}} catch (e) {{ document.getElementById('out').textContent = 'ERROR ' + e.stack; }}
</script>"""
    txt = run_page(page)
    if not txt.startswith("{"):
        print("JS 시나리오 실행 실패:", txt)
        return 1
    js = json.loads(txt)
    fails = 0
    for sc, jdays in zip(SCENARIOS, js["sc"]):
        bad = []
        pdays = TR.simulate(sc)
        if len(pdays) != len(jdays):
            bad.append(f"날 수 py {len(pdays)} / js {len(jdays)}")
        for p, j in zip(pdays, jdays):
            ps, jsx = p["state"], j["state"]
            ok = (p["kind"] == j["kind"] and p["tick"] == j["tick"]
                  and [list(f) for f in p["fills"]] == [list(f) for f in j["fills"]]
                  and p["events"] == j["events"]
                  and [p["reverse_entry"], p["blocked_exit"], p["reverse_exit"]] == j["flags"]
                  and ps["shares"] == jsx["shares"] and ps["mode"] == jsx["mode"] and ps["revFirst"] == jsx["revFirst"]
                  and all(abs(ps[k] - jsx[k]) < 1e-9 for k in ("avg", "cash", "T")))
            if not ok:
                bad.append(f"{p['date']}: py {p['kind']} {p['fills']} {p['events']} {ps} / js {j}")
        if bad:
            fails += 1
            print("FAIL 시나리오", sc["key"], bad[0])
        else:
            print("OK   시나리오", sc["key"], f"{len(pdays)}일 일치")
    if js["zero"] != [19, "NORMAL", 100]:
        fails += 1
        print("FAIL 0주 본주문 T", js["zero"])
    else:
        print("OK   0주 본주문 → T 그대로(JS)")
    return fails


# ── 2) JS 엔진 = Python 엔진 ───────────────────────────────────────
ENGINE_CASES = [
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


def engine() -> int:
    csv = {t: price_csv(t, offline=True)[0] for t in ("TQQQ", "SOXL")}
    bars = {t: load_bars(t) for t in ("TQQQ", "SOXL")}
    scripts = "\n".join(f"<script>{(ROOT / 'app' / f).read_text(encoding='utf-8')}</script>" for f in ("rules.js", "engine.js"))
    js_cases = [{"ticker": c["ticker"], "n": c["n"], "target": c["target"], "principal": 20000, "start": c["start"],
                 "end": c.get("end"), "compound": c["compound"], "feeRate": c["fee"], "secRate": c.get("sec", 0.0)}
                for c in ENGINE_CASES]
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
        return 1
    js = json.loads(txt)
    fails = 0
    for c, j in zip(ENGINE_CASES, js):
        p = py_result(c, bars[c["ticker"]])
        diff = {k: (p[k], j[k]) for k in p if (abs(p[k] - j[k]) > 0.011 if isinstance(p[k], float) else p[k] != j[k])}
        label = f"{c['ticker']} {c['n']}분할 목표{c['target']} {c['start']}~{c.get('end') or '끝'}"
        if diff:
            fails += 1
            print("FAIL", label, {k: (v if k != "ends" else f"py {len(v[0])}개 / js {len(v[1])}개") for k, v in diff.items()})
        else:
            print("OK  ", label, f"최종 ${p['final']:,.2f}, MDD {p['mdd']}%, 사이클 {p['cycles']}회")
    return fails


# ── 3) 시나리오: 규칙 = replay_tracker = 기록장 ──────────────────────
def scenario_tracker() -> int:
    sims = [TR.simulate(sc) for sc in SCENARIOS]
    trs = [sc_tracker(sc, days) for sc, days in zip(SCENARIOS, sims)]
    js = replay_js({"version": 1, "trackers": trs}, {sc["cfg"]["ticker"]: sc_csv(sc) for sc in SCENARIOS})
    if js is None:
        print("Edge/Chrome을 찾지 못했습니다")
        return 1
    fails = 0
    for sc, days, tr, jr in zip(SCENARIOS, sims, trs, js):
        py = list(replay_py(tr, parse_bars(sc_csv(sc))))
        bad = []
        if not (len(days) == len(py) == len(jr["days"])):
            bad.append(("days", len(days), len(py), len(jr["days"])))
        for d, p, j in zip(days, py, jr["days"]):
            if not (d["date"] == p["date"] == j["date"] and d["kind"] == p["kind"] == j["kind"]
                    and same(d["state"], p["state"]) and same(d["state"], j["after"])
                    and d["state"]["revFirst"] == p["state"]["revFirst"] == bool(j["after"].get("revFirst"))):
                bad.append((d["date"], d["kind"], d["state"], p["kind"], p["state"], j["kind"], j["after"]))
        if bad:
            fails += 1
            print("FAIL 시나리오", sc["key"], "| 첫 차이:", bad[0])
        else:
            print("OK   시나리오", sc["key"], f"{len(days)}일 (규칙 = replay_tracker = 기록장)")
    return fails


# ── 4) 기록장 = 엔진(실제 가격) ─────────────────────────────────────
TRACKER_CASES = [  # 리버스 진입·리버스 중 소진(MOC)·사이클 여러 번이 들어간 기간
    dict(ticker="SOXL", n=20, target=None, fee=0.0007, sec=0.0000206, start="2021-11-01", end="2023-06-30"),
    dict(ticker="SOXL", n=40, target=None, fee=0.0, sec=0.0, start="2018-09-04", end="2020-12-31"),
    dict(ticker="TQQQ", n=20, target=None, fee=0.0007, sec=0.0000206, start="2021-12-01", end="2023-12-29"),
    dict(ticker="TQQQ", n=30, target=12, fee=0.001, sec=0.0, start="2018-09-04", end="2019-12-31"),
    dict(ticker="SOXL", n=20, target=None, fee=0.0007, sec=0.0000206, start="2024-07-01", end=None),
    dict(ticker="SOXL", n=20, target=None, fee=0.0007, sec=0.0, start="2018-02-28", end="2020-02-28"),  # 소진 MOC
    dict(ticker="TQQQ", n=40, target=None, fee=0.0007, sec=0.0000206, start="2021-11-01", end="2023-06-30"),
]


def make_tracker(c, bars):
    """엔진 체결 가정을 기록장 기록 형식으로 만든다."""
    cfg = Config(ticker=c["ticker"], n=c["n"], target=c["target"], principal=10000, start=c["start"], end=c["end"],
                 fee_rate=c["fee"], sec_rate=c["sec"])
    idx = [i for i, b in enumerate(bars) if b.date >= c["start"] and (c["end"] is None or b.date <= c["end"])]
    st, closes, recs = State(cash=cfg.principal), [b.close for b in bars[idx[0] - 5:idx[0]]], []
    capped = 0
    for i in idx:
        b = bars[i]
        if b.split != 1.0:
            closes = [x / b.split for x in closes]
            if st.shares:
                st.shares, st.avg = int(math.floor(st.shares * b.split + 1e-9)), st.avg / b.split
        tick = order_tick(cfg, closes[-1])
        o = make_orders(st, cfg, tick, sum(closes) / len(closes), st.cash)
        fills = judge_fills(st, o, cfg, b.close, b.high)
        capped += any(f.qty == 0 for f in fills)
        apply_day(st, o, cfg, fills, b.close)
        recs.append({"date": b.date, "close": b.close,
                     "fills": [{"role": f.role, "qty": f.qty, "price": f.price} for f in fills if f.qty > 0]})
        closes = (closes + [b.close])[-5:]
    tr = {"id": "t", "name": "test", "ticker": c["ticker"], "n": c["n"], "target": c["target"],
          "feeRate": c["fee"] * 100, "secRate": c["sec"] * 100,
          "start": {"begin": c["start"] if bars[idx[0]].date == c["start"] else bars[idx[0]].date,
                    "cash": cfg.principal, "shares": 0, "avg": 0, "T": 0, "mode": "NORMAL", "revFirst": False},
          "records": recs}
    return cfg, tr, capped


def tracker() -> int:
    trackers, eng, info = [], [], []
    for c in TRACKER_CASES:
        bars = load_bars(c["ticker"])
        cfg, tr, capped = make_tracker(c, bars)
        trackers.append(tr)
        eng.append(run(cfg, bars))
        info.append((c, capped, bars))
    js = replay_js({"version": 1, "trackers": trackers},
                   {t: price_csv(t, offline=True)[0] for t in {c["ticker"] for c in TRACKER_CASES}})
    if js is None:
        print("Edge/Chrome을 찾지 못했습니다")
        return 1
    fails = 0
    for (c, capped, bars), tr, r, jr in zip(info, trackers, eng, js):
        py = list(replay_py(tr, bars))
        e_days = [{"date": d["date"], "shares": d["shares"], "avg": d["avg"], "cash": d["cash"], "T": d["T"],
                   "mode": d["mode"]} for d in r.daily]
        bad = []
        for e, p, j in zip(e_days, py, jr["days"]):
            if not (e["date"] == p["date"] == j["date"] and same(e, p["state"]) and same(e, j["after"])):
                bad.append((e, p["state"], j["after"]))
        if not (len(e_days) == len(py) == len(jr["days"])):
            bad.append(("days", len(e_days), len(py), len(jr["days"])))
        s = r.stats
        label = (f"{c['ticker']} {c['n']}분할 {c['start']}~{c['end'] or '끝'}: {len(e_days)}일, 사이클 {s['cycles']}, "
                 f"리버스 진입 {s['reverse_entries']}, 리버스 {s['reverse_days']}일, 소진 MOC {s['exhaust_moc']}, 잔금 한도 {capped}일")
        if bad:
            fails += 1
            print("FAIL", label, "| 첫 차이:", bad[0])
        else:
            print("OK  ", label)
    return fails


SECTIONS = [("시나리오 JS 규칙 = Python 규칙", scenario_rules),
            ("JS 엔진 = Python 엔진", engine),
            ("시나리오 규칙 = replay_tracker = 기록장", scenario_tracker),
            ("기록장 = 엔진 = replay_tracker", tracker)]


def main() -> int:
    summary = []
    for title, fn in SECTIONS:
        print(f"\n== {title} ==")
        try:
            f = fn()
        except Exception:
            traceback.print_exc()
            f = 1
        summary.append((title, f))
    print("\n전체 결과:")
    for title, f in summary:
        print(("  OK  " if not f else "  FAIL"), title, "" if not f else f"({f}건)")
    return 1 if any(f for _, f in summary) else 0


if __name__ == "__main__":
    raise SystemExit(main())
