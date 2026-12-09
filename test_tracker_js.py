"""기록장 계산부(app/tracker-core.js)가 리버스까지 엔진과 같은 상태를 내는지 검증한다.

엔진 run()의 가정 체결을 그대로 기록장 기록으로 만들어(가상 내보내기) 다음 세 가지를 날마다 비교한다.
  1) 엔진 run()의 상태   2) replay_tracker.py(엔진 apply_day)   3) 기록장 계산부(JS, Edge 헤드리스)
실행: python test_tracker_js.py
"""
import math

from mubae.engine import run  # 백테스트 반복(규칙 밖)
from mubae.rules import Config, State, apply_day, judge_fills, make_orders, order_tick
from replay_tracker import TOL, config_of, load_bars, price_csv, replay_js, replay_py

CASES = [  # 리버스 진입·리버스 중 소진(MOC)·사이클 여러 번이 들어간 기간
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


def same(a, b):
    return (a["shares"] == b["shares"] and abs(a["avg"] - b["avg"]) <= TOL["avg"] and abs(a["cash"] - b["cash"]) <= TOL["cash"]
            and abs(a["T"] - b["T"]) <= TOL["T"] and a["mode"] == b["mode"])


def main():
    trackers, eng, info = [], [], []
    for c in CASES:
        bars = load_bars(c["ticker"])
        cfg, tr, capped = make_tracker(c, bars)
        r = run(cfg, bars)
        trackers.append(tr)
        eng.append(r)
        info.append((c, capped, bars))
    js = replay_js({"version": 1, "trackers": trackers},
                   {t: price_csv(t, offline=True)[0] for t in {c["ticker"] for c in CASES}})
    if js is None:
        raise SystemExit("Edge를 찾지 못했습니다")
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
    print("\n전체 결과:", "모두 일치(엔진 run = replay_tracker = 기록장)" if not fails else f"{fails}건 불일치")
    raise SystemExit(1 if fails else 0)


if __name__ == "__main__":
    main()
