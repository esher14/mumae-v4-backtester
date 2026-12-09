"""규칙 해석 검증: 방법론 글의 예시 숫자 + 드문 분기 가상 시나리오의 기대 숫자.  실행: python test_rules.py

드문 분기 시나리오(SCENARIOS)는 실제 가격 백테스트에서 거의 일어나지 않는 분기라 시작 상태와 가상 가격을 직접 준다.
새 시나리오는 SCENARIOS에 넣고 main()의 11번 구역에 기대 숫자를 적는다.
test_js.py가 같은 시나리오를 불러 JS 규칙·기록장 계산부도 같은 결과인지 확인한다.
"""
import math

from mubae.data import Bar
from mubae.engine import run  # 백테스트 반복(규칙 밖)
from mubae.rules import (NORMAL, REVERSE, Config, Fill, Orders, State, apply_day, judge_fills, make_orders, order_tick,
                         star_pct, tier_price)

# ── 드문 분기 시나리오 ──────────────────────────────────────────────
# 가격·티커는 가상이다(실제 종목·날짜와 무관). 티커 이름은 기록장 재생에서 시나리오별 가격을 구분하는 용도.
# 휴장일이 없는 가상의 평일(앞 5일은 직전 종가·5일 평균용)
DATES = ["2030-03-04", "2030-03-05", "2030-03-06", "2030-03-07", "2030-03-08",
         "2030-03-11", "2030-03-12", "2030-03-13", "2030-03-14", "2030-03-15"]

SCENARIOS = [
    dict(key="cash_entry", name="잔금 부족 리버스 진입(T 19 ≤ n-1, 잔금 < 별지점 매수가×(1+수수료))",
         cfg=dict(ticker="SCA", n=20, target=15, fee_rate=0.0007),
         start=dict(cash=43.25, shares=100, avg=50.0, T=19.0, mode=NORMAL),
         pre=[45.0] * 5, days=[40.0, 41.0]),
    dict(key="cash_entry_exit", name="잔금 부족 진입 날 종가가 종료 조건을 넘음 → MOC 매도 후 그날 일반모드 복귀",
         cfg=dict(ticker="SCH", n=20, target=15, fee_rate=0.0007),
         start=dict(cash=43.25, shares=100, avg=50.0, T=19.0, mode=NORMAL),
         pre=[45.0] * 5, days=[45.0, 44.0]),
    dict(key="blocked_exit", name="리버스 종료 보류(종료 조건 충족, T > n-1) 후 종료",
         cfg=dict(ticker="SCB", n=20, target=15),
         start=dict(cash=5000.0, shares=100, avg=50.0, T=19.5, mode=REVERSE),
         pre=[50.0] * 5, days=[45.0, 46.0, 50.0]),
    dict(key="tick_exempt", name="틱 면제(전일 종가 $2 미만: 매수점 = 별지점, 같은 가격이면 매도 우선)",
         cfg=dict(ticker="SCC", n=20, target=15),
         start=dict(cash=15000.0, shares=1000, avg=1.6, T=5.0, mode=NORMAL),
         pre=[1.7] * 5, days=[1.72, 1.5]),
    dict(key="cash_cap", name="잔금 부족으로 추가 1주가 깎임(수수료 포함 한도) → 다음 날 리버스",
         cfg=dict(ticker="SCD", n=20, target=15, fee_rate=0.0007),
         start=dict(cash=1000.0, shares=100, avg=60.0, T=19.0, mode=NORMAL),
         pre=[52.0] * 5, days=[50.0, 49.0]),
    dict(key="tier_only", name="본주문 0주 + 추가 1주만 체결 → T+1",
         cfg=dict(ticker="SCE", n=40, target=15),
         start=dict(cash=1000.0, shares=5, avg=60.0, T=2.0, mode=NORMAL),
         pre=[60.0] * 5, days=[26.0]),
    dict(key="exhaust_small", name="리버스 소진인데 보유 < n/2 → MOC 최소 1주씩 팔아 잔금 확보 → 쿼터매수 주문 복귀",
         cfg=dict(ticker="SCF", n=20, target=15),
         start=dict(cash=10.0, shares=5, avg=50.0, T=18.0, mode=REVERSE),
         pre=[40.0] * 5, days=[41.0] * 5),
    dict(key="cash_entry_small", name="잔금 부족 진입인데 보유 < n/2 → MOC 최소 1주 → 소진 MOC 1주씩 → 매수 후 리버스 종료",
         cfg=dict(ticker="SCG", n=20, target=15),
         start=dict(cash=10.0, shares=5, avg=50.0, T=10.0, mode=NORMAL),
         pre=[45.0] * 5, days=[40.0] * 5),
]


def sc_config(sc) -> Config:
    return Config(**sc["cfg"])


def sc_bars(sc) -> list:
    """앞 5일 + 시나리오 날. 고가 = 종가(지정가 매도는 일어나지 않게)."""
    closes = sc["pre"] + sc["days"]
    return [Bar(d, c, c, c, c) for d, c in zip(DATES, closes)]


def simulate(sc) -> list:
    """엔진 run()과 같은 순서(직전 종가 → 틱, 5일 평균 → 주문표 → 체결 가정 → 반영)로 하루씩 처리한다.
    0주로 깎인 체결도 그대로 넘긴다(엔진과 같음)."""
    cfg, s = sc_config(sc), sc["start"]
    st = State(cash=s["cash"], shares=s["shares"], avg=s["avg"], T=s["T"], mode=s["mode"], rev_first=s.get("rev_first", False))
    closes, out = list(sc["pre"]), []
    for b in sc_bars(sc)[len(sc["pre"]):]:
        tick = order_tick(cfg, closes[-1])
        o = make_orders(st, cfg, tick, sum(closes[-5:]) / len(closes[-5:]), st.cash)
        fills = judge_fills(st, o, cfg, b.close, b.high)
        res = apply_day(st, o, cfg, fills, b.close)
        out.append({"date": b.date, "close": b.close, "tick": tick, "orders": o, "kind": o.kind,
                    "fills": [(f.role, f.qty, f.price) for f in fills], "events": list(res.events),
                    "reverse_entry": res.reverse_entry, "blocked_exit": res.blocked_exit, "reverse_exit": res.reverse_exit,
                    "state": {"shares": st.shares, "avg": st.avg, "cash": st.cash, "T": st.T, "mode": st.mode,
                              "revFirst": st.rev_first}})
        closes = (closes + [b.close])[-5:]
    return out


# ── 검사 ──────────────────────────────────────────────────────────
fails = 0


def check(name, got, want):
    global fails
    ok = got == want if not isinstance(want, float) else abs(got - want) < 1e-6
    print(("OK  " if ok else "FAIL"), name, "got", got, "want", want)
    if not ok:
        fails += 1


def bar(d, o, h, l, c):
    return Bar(d, o, h, l, c)


def st_of(d):
    s = d["state"]
    return (s["shares"], round(s["avg"], 6), round(s["cash"], 2), round(s["T"], 6), s["mode"], s["revFirst"])


def main() -> int:
    # 1. 별% 공식 / 별지점: SOXL 20분할, 평단 38.30, T=8.6 → 별% 2.8%, 별지점 39.37
    c = Config(ticker="SOXL", n=20)
    check("SOXL20 별%", round(star_pct(c, 8.6), 6), 2.8)
    check("SOXL20 별지점", round(38.30 * (1 + star_pct(c, 8.6) / 100), 2), 39.37)
    check("TQQQ40 별%(T=10)", star_pct(Config(ticker="TQQQ", n=40), 10), 7.5)

    # 2. 1회 매수금: 2만달러 40분할, 첫 매수 478 사용 → 2회차 19522/39
    st = State(cash=20000 - 478, shares=10, avg=47.8, T=1.0)
    o = make_orders(st, Config(ticker="TQQQ", n=40), 0.01, 0, 0)
    check("2회차 매수시도액", round(o.amt, 4), round(19522 / 39, 4))

    # 3. 첫 매수: 1회 617.89$, 다음날 종가 44 → 14개 (12개 + 47.53 1개 + 44.13 1개)
    o = make_orders(State(cash=617.89 * 20), Config(n=20), 0.01, 0, 617.89 * 20)
    check("첫매수 시도액", round(o.amt, 2), 617.89)
    check("첫매수 체결수량(종가44)", math.floor(o.amt / 44), 14)
    check("첫매수 추가주문가 47.53", round(o.amt / 13, 2), 47.53)

    # 4. 전반전 주문표: 별지점 78.12, 평단 69.75, 1회 539.2$ → 78.11x3, 69.75x4, 67.40x1, 59.91x1
    #    (TQQQ 40분할, T를 역산해 별지점 78.12가 되도록 설정)
    cfg = Config(ticker="TQQQ", n=40)
    avg = 69.75
    P = (78.12 / avg - 1) * 100
    T = (15 - P) / 0.75
    st = State(cash=539.2 * (40 - T), shares=100, avg=avg, T=T)
    o = make_orders(st, cfg, 0.01, 0, 0)
    check("전반전 별지점", o.star, 78.12)
    check("전반전 별LOC", (round(o.buys[0][0], 2), o.buys[0][1]), (78.11, 3))
    check("전반전 평단LOC", (o.buys[1][0], o.buys[1][1]), (69.75, 4))
    check("전반전 추가1", tier_price(o, 1), 67.40)
    check("전반전 추가2", tier_price(o, 2), 59.91)

    # 5. 후반전 주문표: 별지점 59.55, 1회 약 568.5$ → 59.54x9, 56.85, 51.68, 47.37
    avg = 70.0
    P = (59.55 / avg - 1) * 100
    T = (15 - P) / 0.75
    st = State(cash=568.5 * (40 - T), shares=141, avg=avg, T=T)  # 예시의 1회 약 568.5$ (사다리 가격은 센트 내림)
    o = make_orders(st, cfg, 0.01, 0, 0)
    check("후반전 kind", o.kind, "BACK")
    check("후반전 별LOC", (round(o.buys[0][0], 2), o.buys[0][1]), (59.54, 9))
    check("후반전 추가", [tier_price(o, k) for k in (1, 2, 3)], [56.85, 51.68, 47.37])

    # 5-1. 사다리 가격(센트 내림)이 체결 판정과 정확히 같은지: 센트 단위 종가 C에 대해
    #      'C <= tier_amt/(tier_base+k)'(엔진 판정) == 'C <= 표시 가격'(증권사 LOC)
    mismatch = 0
    for amt in (539.2, 568.5, 150.0, 617.89, 1234.56, 99.99):
        for base in (0, 3, 7, 9, 12):
            o_t = Orders(kind="BACK", amt=amt, tier_amt=amt, tier_base=base)
            for k in (1, 2, 3, 4, 5):
                exact, shown = amt / (base + k), tier_price(o_t, k)
                for c in range(int(exact * 100) - 3, int(exact * 100) + 4):
                    C = c / 100
                    mismatch += (C <= exact) != (C <= shown)
    check("사다리 센트 내림 = 체결 판정", mismatch, 0)
    # 매도표: 141개 → LOC 35개, 지정가 106개
    check("쿼터매도 수량", o.loc_sells[0][1], 35)
    check("지정가 수량", o.limit_sell[1], 106)

    # 6. 리버스 매도수량: 40분할 200개 → 10, 190→9, 181→9, 172→8 ; 198개 20분할→19
    seq, s = [], 200
    for _ in range(4):
        q = math.floor(s / 20)
        seq.append(q)
        s -= q
    check("리버스 매도수량 40분할", seq, [10, 9, 9, 8])
    o = make_orders(State(cash=0, shares=198, avg=50, T=19.5, mode=REVERSE, rev_first=True), Config(n=20), 0.01, 0, 0)
    check("리버스 1일차 MOC 20분할 198개", (o.kind, o.moc_sell), ("REV_FIRST", 19))

    # 7. 리버스 T: 40분할 T=39.5 → 매도 37.525 → 매수 38.14375
    T = 39.5 * (1 - 2 / 40)
    check("리버스 매도 T", round(T, 6), 37.525)
    check("리버스 매수 T", round(T + (40 - T) * 0.25, 6), 38.14375)

    # 8. 리버스 쿼터매수액: 잔금 400 + 매도금 300 → 175
    o = make_orders(State(cash=700, shares=190, avg=50, T=37.525, mode=REVERSE), Config(n=40), 0.01, 30.0, 0)
    check("리버스 쿼터매수액", o.amt, 175.0)
    check("리버스 별지점=5일평균", o.star, 30.0)

    # 9. 통합 시뮬레이션(합성 가격): 지정가 매도 후 LOC 매수 → T = x0.25 + 1
    bars = [bar("2020-01-01", 100, 100, 100, 100),
            bar("2020-01-02", 100, 100, 95, 95),     # 전반전 평단 아래 → +1
            bar("2020-01-03", 95, 120, 90, 90)]      # 장중 +15% 도달(지정가 매도) 후 종가 급락 → LOC 매수
    r = run(Config(ticker="TQQQ", n=20, principal=20000), bars)
    d = r.daily
    check("1일차 T", d[0]["T"], 1.0)
    check("2일차 T", d[1]["T"], 2.0)
    check("3일차 T (x0.25+1)", d[2]["T"], 2.0 * 0.25 + 1.0)
    check("3일차 이벤트에 지정가매도", "지정가매도" in d[2]["events"], True)

    # 10. 사이클 종료: 지정가+쿼터 동시 체결
    bars = [bar("2020-01-01", 100, 100, 100, 100),
            bar("2020-01-02", 100, 120, 100, 116)]
    r = run(Config(ticker="TQQQ", n=20, principal=20000), bars)
    check("사이클 종료", r.stats["cycles"], 1)
    check("사이클 종료 후 보유", r.daily[-1]["shares"], 0)

    # 11. 드문 분기 시나리오(위 SCENARIOS). 방법론 예시가 아니라 우리 해석을 고정하는 검사.
    SC = {sc["key"]: simulate(sc) for sc in SCENARIOS}

    # 11-1. 잔금 부족 리버스 진입: TQQQ식 20분할, T 19, 잔금 43.25 < 별지점 매수가 43.24 × 1.0007
    d = SC["cash_entry"]
    check("잔금부족 진입: 1일차 주문표", (d[0]["kind"], d[0]["fills"]), ("REV_FIRST", [("mocSell", 10, 40.0)]))
    check("잔금부족 진입: 1일차 상태", st_of(d[0]), (90, 50.0, 442.97, 17.1, REVERSE, False))
    check("잔금부족 진입: 진입 기록", (d[0]["reverse_entry"], "리버스 진입(잔금 부족)" in d[0]["events"]), (True, True))
    check("잔금부족 진입: 2일차 쿼터매수", (d[1]["kind"], d[1]["fills"], st_of(d[1])[2:4]), ("REV", [("revBuy", 2, 41.0)], (360.92, 17.825)))
    cfg = sc_config(SCENARIOS[0])
    check("잔금부족 경계: 43.27이면 리버스", make_orders(State(cash=43.27, shares=100, avg=50.0, T=19.0), cfg, 0.01, 45, 0).kind, "REV_FIRST")
    o = make_orders(State(cash=43.28, shares=100, avg=50.0, T=19.0), cfg, 0.01, 45, 0)
    check("잔금부족 경계: 43.28이면 본주문 1주", (o.kind, round(o.buys[0][0], 2), o.buys[0][1]), ("BACK", 43.24, 1))
    d = SC["cash_entry_exit"]
    check("잔금부족 진입 날 종료 조건 충족 → 그날 일반 복귀", (d[0]["events"][1:], st_of(d[0])[2:]),
          (["리버스 진입(잔금 부족)", "리버스 종료→일반모드"], (492.94, 17.1, NORMAL, False)))
    check("복귀 다음 날 후반전 주문", (d[1]["kind"], d[1]["fills"], round(d[1]["state"]["T"], 6)), ("BACK", [("starBuy", 3, 44.0)], 18.1))

    # 11-2. 0주로 깎인 본주문은 T에 넣지 않는다
    st = State(cash=43.25, shares=100, avg=50.0, T=19.0)
    apply_day(st, Orders(kind="BACK", buys=[(43.24, 1, 1.0, "별지점")]), cfg, [Fill("starBuy", 0, 43.24)], 43.24)
    check("0주 본주문 → T 그대로", (st.T, st.mode, st.shares), (19.0, NORMAL, 100))

    # 11-3. 리버스 종료 보류(T > n-1) → 매도로 T가 내려간 날 종료
    d = SC["blocked_exit"]
    check("종료 보류 1일차", (d[0]["blocked_exit"], st_of(d[0])), (True, (127, 48.937008, 3785.0, 19.625, REVERSE, False)))
    check("종료 보류 2일차", (d[1]["blocked_exit"], round(d[1]["state"]["T"], 6)), (True, 19.71875))
    check("3일차 매도 후 종료", (d[2]["reverse_exit"], st_of(d[2])[3:5]), (True, (17.746875, NORMAL)))

    # 11-4. 틱 면제: 전일 종가 1.70 < $2 → 매수점 = 별지점 1.72, 종가 1.72면 쿼터매도만
    d = SC["tick_exempt"]
    o = d[0]["orders"]
    check("틱 면제: tick 0, 매수점 = 별지점", (d[0]["tick"], o.star, o.buys[0][0]), (0.0, 1.72, 1.72))
    check("틱 면제: 같은 가격이면 매도 우선", (d[0]["fills"], round(d[0]["state"]["T"], 6)), ([("quarterSell", 250, 1.72)], 3.75))

    # 11-5. 잔금 부족으로 추가 1주가 0주로 깎임(수수료 포함 한도 19주) → T>n-1로 리버스 진입
    d = SC["cash_cap"]
    check("잔금 한도: 별지점 19주, 추가 1주 0주", d[0]["fills"], [("starBuy", 19, 50.0), ("tierBuy", 0, 50.0)])
    check("잔금 한도: 상태·리버스 진입", (st_of(d[0]), d[0]["reverse_entry"]), ((119, 58.403361, 49.34, 20.0, REVERSE, True), True))

    # 11-6. 본주문 0주(1회 매수금 26.32 < 주가)인데 추가 1주만 체결 → T+1
    d = SC["tier_only"]
    check("추가 1주만 체결 → T+1", (d[0]["fills"], d[0]["state"]["T"]), ([("tierBuy", 1, 26.0)], 3.0))

    # 11-7. 리버스 MOC 매도 최소 1주: 보유 < n/2 여도 1주씩 팔아 멈추지 않는다
    d = SC["exhaust_small"]
    check("리버스 소진·보유 5주: 4일간 MOC 1주씩", [(x["kind"], x["fills"]) for x in d[:4]],
          [("REV_EXHAUST", [("mocSell", 1, 41.0)])] * 4)
    check("리버스 소진·보유 5주: 4일 뒤 상태", st_of(d[3]), (1, 50.0, 174.0, 11.8098, REVERSE, False))
    check("잔금 생긴 다음 날 쿼터매수 주문(1주)", (d[4]["kind"], [b[1] for b in d[4]["orders"].buys]), ("REV", [1]))
    d = SC["cash_entry_small"]
    check("잔금부족 진입·보유 5주: 1일차 MOC 1주", (d[0]["kind"], d[0]["fills"], st_of(d[0]), d[0]["events"][-1]),
          ("REV_FIRST", [("mocSell", 1, 40.0)], (4, 50.0, 50.0, 9.0, REVERSE, False), "리버스 진입(잔금 부족)"))
    check("잔금부족 진입·보유 5주: 이후 소진 MOC 1주씩", [(x["kind"], x["fills"]) for x in d[1:4]],
          [("REV_EXHAUST", [("mocSell", 1, 40.0)])] * 3)
    check("잔금부족 진입·보유 5주: 매수 후 리버스 종료", (d[4]["fills"], st_of(d[4]), d[4]["reverse_exit"]),
          ([("revBuy", 1, 40.0)], (2, 45.0, 130.0, 9.92075, NORMAL, False), True))
    # 경계: MOC 최소 1주는 내림이 0일 때만. 리버스 일반 날 별지점 LOC 매도 수량은 그대로(0주 가능)
    rv = Config(n=20)
    check("MOC 수량: 보유 9주 → 1, 25주 → 2(그대로)",
          [make_orders(State(cash=0, shares=s, avg=50, T=19.5, mode=REVERSE, rev_first=True), rv, 0.01, 0, 0).moc_sell for s in (9, 25)], [1, 2])
    o = make_orders(State(cash=1000, shares=5, avg=50, T=18, mode=REVERSE), rv, 0.01, 40.0, 0)
    check("리버스 일반 날 보유 5주: 별지점 LOC 매도 0주(그대로)", (o.kind, o.loc_sells[0][1]), ("REV", 0))

    print("\n전체 결과:", "모두 통과" if fails == 0 else f"{fails}건 실패")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
