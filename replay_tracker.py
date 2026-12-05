"""기록장 내보내기(JSON)의 실제 체결을 엔진 규칙으로 하루씩 다시 계산해 기록장 값과 대조한다.

    python replay_tracker.py <기록장 내보내기.json> [--ticker SOXL] [--no-js]

- 상태 갱신은 엔진의 apply_day(mubae/engine.py)를 그대로 쓴다. 일반모드·리버스·사이클 종료 모두 엔진과 같은 규칙.
- 날마다 보유·평단·잔금·T·모드를 기록장 계산부(app/tracker-core.js, Edge 헤드리스로 실행)의 값과 비교한다.
- 그날 가격으로 엔진이 가정한 체결(judge_fills)과 실제 체결 수량도 나란히 보여 준다(다르면 '가정≠실제').
- 규칙으로 처리할 수 없는 기록(주문표에 없는 체결 역할, 보유보다 많은 매도 등)을 만나면 그 종목은 멈추고 오류를 낸다.
- 가격은 기록장 앱이 쓰는 것과 같은, 사이트에 배포된 가격(GitHub Actions가 매일 갱신)을 받아 쓴다.
  받지 못하면 저장소의 app/data(비상용 사본, 최근 날짜가 빠질 수 있음)로 대신하고 알린다. --offline 이면 처음부터 app/data.
- 결과는 화면에만 출력한다(실계좌 숫자를 파일로 남기지 않는다).
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from mubae.data import Bar
from mubae.engine import (BUY_ROLES, NORMAL, REVERSE, SELL_ROLES, Config, Fill, State, apply_day, judge_fills,
                          make_orders)

ROOT = Path(__file__).resolve().parent
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
TOL = {"cash": 0.005, "avg": 1e-6, "T": 1e-9}
SITE_DATA = "https://esher14.github.io/mumae-v4-backtester/data"  # 기록장 앱이 읽는 가격


def price_csv(ticker: str, offline: bool = False) -> tuple[str, str]:
    """(CSV 텍스트, 출처 설명). 사이트 배포 가격을 먼저, 실패하면 저장소 app/data."""
    t = ticker.upper()
    if not offline:
        try:
            req = urllib.request.Request(f"{SITE_DATA}/{t}.csv", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                text = r.read().decode("utf-8")
            if text.startswith("date,"):
                return text, "사이트 배포 가격"
            raise ValueError("CSV 형식이 아님")
        except Exception as e:  # 사이트를 못 받으면 저장소 사본으로
            print(f"({t}: 사이트 가격을 받지 못해 저장소 app/data 사용, 최근 날짜가 빠질 수 있음: {e})")
    return (ROOT / "app" / "data" / f"{t}.csv").read_text(encoding="utf-8"), "저장소 app/data"


def parse_bars(text: str) -> list[Bar]:
    return [Bar(x["date"], float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]),
                float(x["split"] or 1)) for x in csv.DictReader(text.splitlines())]


def load_bars(ticker: str) -> list[Bar]:
    """저장소 app/data(시험용, 네트워크 없이 같은 결과)."""
    return parse_bars(price_csv(ticker, offline=True)[0])


def _blank(v) -> bool:
    return v is None or v == ""


def config_of(tr: dict) -> Config:
    """tracker-core.js cfgOf 와 같은 설정."""
    return Config(ticker=tr["ticker"], n=float(tr["n"]), target=None if _blank(tr.get("target")) else float(tr["target"]),
                  fee_rate=float(tr.get("feeRate") or 0) / 100, sec_rate=float(tr.get("secRate") or 0) / 100)


def replay_py(tr: dict, bars: list[Bar]):
    """tracker-core.js replay() 와 같은 순서로 하루씩 처리하되, 상태 갱신은 엔진 apply_day로 한다.
    날마다 (날짜, 종가, 주문표, 실제 체결, 가정 체결, 이벤트, 상태) 를 내보낸다."""
    cfg = config_of(tr)
    s0 = tr["start"]
    st = State(cash=float(s0["cash"]), shares=int(float(s0.get("shares") or 0)), avg=float(s0.get("avg") or 0),
               T=float(s0.get("T") or 0), mode=REVERSE if s0.get("mode") == "REVERSE" else NORMAL,
               rev_first=bool(s0.get("revFirst")))
    if not st.shares:
        st.avg, st.T, st.mode, st.rev_first = 0.0, 0.0, NORMAL, False
    begin = s0["begin"]
    recs = sorted(tr.get("records") or [], key=lambda r: r["date"])
    rec_map = {r["date"]: r for r in recs}
    last_rec = recs[-1]["date"] if recs else None
    dates = sorted({b.date for b in bars if last_rec and begin <= b.date <= last_rec}
                   | {r["date"] for r in recs if r["date"] >= begin})
    bar_map = {b.date: b for b in bars}
    closes = [b.close for b in bars if b.date < begin][-5:]

    for date in dates:
        b, rec = bar_map.get(date), rec_map.get(date)
        if b and b.split != 1.0:
            r = b.split
            closes = [c / r for c in closes]
            if st.shares:
                st.shares = int(st.shares * r + 1e-9)
                st.avg /= r
        close = float(rec["close"]) if rec and not _blank(rec.get("close")) and float(rec["close"]) > 0 else (b.close if b else None)
        if close is None:
            raise ValueError(f"{date}: 종가가 없습니다(가격 데이터에도 기록에도 없음)")
        prev = closes[-1] if closes else close
        tick = cfg.tick if prev >= cfg.tick_exempt_below else 0.0
        sma5 = sum(closes) / len(closes) if closes else prev
        o = make_orders(st, cfg, tick, sma5, st.cash)
        guess = judge_fills(st, o, cfg, close, b.high) if b else None
        fills = []
        for f in (rec or {}).get("fills") or []:
            if f.get("role") not in BUY_ROLES + SELL_ROLES:
                raise ValueError(f"{date}: 알 수 없는 체결 역할 {f.get('role')!r}")
            q = float(f.get("qty") or 0)
            if q != int(q):
                raise ValueError(f"{date}: 수량이 정수가 아닙니다 {f}")
            if q > 0:  # 기록장도 0주 체결은 무시한다
                fills.append(Fill(f["role"], int(q), float(f["price"])))
        fee = {"buy": None if _blank((rec or {}).get("feeBuy")) else float(rec["feeBuy"]),
               "sell": None if _blank((rec or {}).get("feeSell")) else float(rec["feeSell"])}
        try:
            res = apply_day(st, o, cfg, fills, close, fee)
        except ValueError as e:
            raise ValueError(f"{date} ({o.kind}): {e}") from None
        events = list(res.events)
        adj = (rec or {}).get("adjust")
        if adj:  # 기록장의 수동 보정(tracker-core.js 와 같은 방식)
            if adj.get("cashDelta"):
                st.cash += float(adj["cashDelta"])
            if not _blank(adj.get("shares")):
                st.shares = max(0, int(float(adj["shares"])))
            if not _blank(adj.get("avg")):
                st.avg = float(adj["avg"])
            if not _blank(adj.get("T")):
                st.T = float(adj["T"])
            if adj.get("mode"):
                st.mode = adj["mode"]
                st.rev_first = bool(adj.get("revFirst")) if adj["mode"] == REVERSE else False
            if not st.shares:
                st.avg = 0.0
            events.append("수동 보정")
        if st.cash < -0.5:
            raise ValueError(f"{date}: 잔금이 마이너스({st.cash:.2f})가 됐습니다. 체결 기록을 확인하세요")
        closes = (closes + [close])[-5:]
        yield {"date": date, "close": close, "kind": o.kind, "fills": fills, "guess": guess, "events": events,
               "recorded": rec is not None,
               "state": {"shares": st.shares, "avg": st.avg, "cash": st.cash, "T": st.T, "mode": st.mode,
                         "revFirst": st.rev_first}}


def replay_js(export: dict, csvs: dict[str, str]) -> list | None:
    """기록장 계산부(tracker-core.js)로 같은 내보내기·같은 가격(csvs: 티커→CSV 텍스트)을 재계산한 날짜별 상태.
    Edge가 없으면 None."""
    if not Path(EDGE).exists():
        return None
    js = lambda x: json.dumps(x, ensure_ascii=False).replace("</", "<\\/")  # noqa: E731
    page = f"""<!doctype html><meta charset="utf-8"><pre id="out">pending</pre>
<script>{(ROOT / "app" / "engine.js").read_text(encoding="utf-8")}</script>
<script>{(ROOT / "app" / "tracker-core.js").read_text(encoding="utf-8")}</script>
<script>
const EXP = {js(export)}, CSV = {js(csvs)};
try {{
  const out = EXP.trackers.map((tr) => {{
    if (!CSV[tr.ticker]) return null;
    const r = MubaeTracker.replay(tr, MubaeEngine.parseCSV(CSV[tr.ticker]));
    return {{ days: r.days.map((d) => ({{ date: d.date, kind: d.o.kind, after: d.after, events: d.events }})), warnings: r.warnings }};
  }});
  document.getElementById('out').textContent = JSON.stringify(out);
}} catch (e) {{ document.getElementById('out').textContent = 'ERROR ' + e.stack; }}
</script>"""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.html"
        p.write_text(page, encoding="utf-8")
        out = subprocess.run([EDGE, "--headless", "--disable-gpu", f"--user-data-dir={td}\\prof", "--dump-dom",
                              p.as_uri()], capture_output=True, text=True, encoding="utf-8", timeout=180).stdout
    m = re.search(r'<pre id="out">(.*?)</pre>', out, re.S)
    txt = html.unescape(m.group(1)) if m else out[:500]
    if not txt.startswith("["):
        raise RuntimeError("기록장 계산부 실행 실패: " + txt[:500])
    return json.loads(txt)


def _qty(fills, side_roles) -> int:
    return sum(f.qty for f in fills if f.role in side_roles)


def _fmt_fills(fills) -> str:
    return ", ".join(f"{f.role} {f.qty}@{f.price:.2f}" for f in fills if f.qty > 0) or "-"


def _diff(py: dict, js: dict) -> list[str]:
    bad = []
    if py["shares"] != js["shares"]:
        bad.append(f"보유 {js['shares']}")
    for k in ("avg", "cash", "T"):
        if abs(py[k] - js[k]) > TOL[k]:
            bad.append(f"{k} {js[k]:.6g}")
    if py["mode"] != js["mode"] or py["revFirst"] != bool(js.get("revFirst")):
        bad.append(f"모드 {js['mode']}{'(1일차)' if js.get('revFirst') else ''}")
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", help="기록장 내보내기 JSON")
    ap.add_argument("--ticker", help="이 종목만")
    ap.add_argument("--no-js", action="store_true", help="기록장 계산부(JS) 대조 생략")
    ap.add_argument("--offline", action="store_true", help="사이트 가격을 받지 않고 저장소 app/data 사용")
    a = ap.parse_args()
    export = json.loads(Path(a.export).read_text(encoding="utf-8-sig"))
    trackers = export.get("trackers") or []
    if not trackers:
        sys.exit("내보내기에 기록장이 없습니다")
    csvs, bars = {}, {}
    for t in sorted({t["ticker"] for t in trackers}):
        csvs[t], src = price_csv(t, a.offline)
        bars[t] = parse_bars(csvs[t])
        print(f"{t} 가격: {src}, 마지막 {bars[t][-1].date}")
    js_all = None if a.no_js else replay_js(export, csvs)
    if js_all is None and not a.no_js:
        print("(Edge를 찾지 못해 기록장 계산부 대조는 생략)")

    problems = 0
    for ti, tr in enumerate(trackers):
        if a.ticker and tr["ticker"].upper() != a.ticker.upper():
            continue
        cfg = config_of(tr)
        print(f"\n== {tr.get('name') or tr['ticker']} | {tr['ticker']} {cfg.n:g}분할 목표 {cfg.target_pct():g}% "
              f"| 수수료 {cfg.fee_rate * 100:g}% | 시작 {tr['start']['begin']} ==")
        js_days = {d["date"]: d for d in (js_all[ti]["days"] if js_all and js_all[ti] else [])}
        if js_all and js_all[ti] and js_all[ti]["warnings"]:
            print("  기록장 경고:", *js_all[ti]["warnings"], sep="\n    ")
        n_days = n_bad = n_guess = 0
        try:
            for d in replay_py(tr, bars[tr["ticker"]]):
                n_days += 1
                s = d["state"]
                g = d["guess"]
                if g is None:
                    gtxt = "가격 데이터 없음"
                else:
                    same = (_qty(g, BUY_ROLES) == _qty(d["fills"], BUY_ROLES)
                            and _qty(g, SELL_ROLES) == _qty(d["fills"], SELL_ROLES))
                    gtxt = "가정=실제" if same else f"가정≠실제(가정 {_fmt_fills(g)})"
                    n_guess += not same
                cmp = ""
                if js_days:
                    jd = js_days.get(d["date"])
                    bad = ["기록장에 이 날 없음"] if jd is None else _diff(s, jd["after"])
                    if jd is not None and jd["kind"] != d["kind"]:
                        bad.append(f"주문표 {jd['kind']}")
                    cmp = "기록장 일치" if not bad else "기록장 다름: " + ", ".join(bad)
                    n_bad += bool(bad)
                rev = "R1" if s["revFirst"] else ("R" if s["mode"] == REVERSE else "")
                print(f"{d['date']} {d['kind']:<11} 종가 {d['close']:8.2f} | 실제 {_fmt_fills(d['fills'])} | {gtxt}"
                      f" | 보유 {s['shares']} 평단 {s['avg']:.4f} 잔금 {s['cash']:.2f} T {s['T']:.4f} {rev}"
                      f"{(' | ' + ' / '.join(d['events'])) if d['events'] else ''}{(' | ' + cmp) if cmp else ''}"
                      f"{'' if d['recorded'] else ' | (기록 없음)'}")
        except ValueError as e:
            problems += 1
            print(f"  오류: {e}\n  → 이 종목은 여기서 멈춤. 기록을 고치거나 엔진이 처리하도록 바꿔야 합니다.")
            continue
        if js_days and len(js_days) != n_days:
            n_bad += 1
            print(f"  처리한 날 수가 다름: 엔진 {n_days}일, 기록장 {len(js_days)}일")
        problems += n_bad
        print(f"  요약: {n_days}일, 기록장 대조 {'생략' if not js_days else ('모두 일치' if not n_bad else f'{n_bad}일 다름')}, "
              f"가정 체결과 실제가 다른 날 {n_guess}일")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
