"""무한매수법 V4.0 백테스트 엔진.

근거: 라오어 'V4.0 방법론 1.일반모드 / 2.소진후 리버스모드' (2026.03.14) + 언이 자동계산 시트 스크립트 1.1.

확정된 해석
- 큰수(증권사 주문거부 회피용)는 반영하지 않는다. 첫 매수는 종가에 원금/n 만큼 무조건 매수.
- 아래로 거는 1주씩 추가 LOC 매수는 개수 제한 없음 → 체결되는 날은 1회 매수금으로 종가에 살 수 있는 만큼 산다.
- 지정가 매도: 당일 고가 >= 목표가이면 목표가에 체결(갭 상승도 프리/애프터에서 목표가 체결로 가정).
- 가격은 실제 당시 가격. 전일 종가가 tick_exempt_below($2) 미만이면 매수점 -0.01 규칙을 쓰지 않는다
  (매수점=매도점=별지점, 같은 가격에서 둘 다 해당되면 매도 우선).
- 리버스 종료 조건을 만족해도 T > n-1 이면 종료하지 않고 리버스를 유지한다(발생 횟수 기록).
- 같은 날 LOC 매도가 체결되면 LOC 매수는 체결되지 않는다(가격 구조상 자연스럽게 배타적).
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date as _date

from .data import Bar

DEFAULT_TARGET = {"TQQQ": 15.0, "SOXL": 20.0}
NORMAL, REVERSE = "NORMAL", "REVERSE"


@dataclass
class Config:
    ticker: str = "TQQQ"
    n: float = 20                  # 분할수
    target: float | None = None    # 목표수익률(%). None이면 종목 기본값(TQQQ 15, SOXL 20)
    principal: float = 20000.0     # 원금
    start: str | None = None       # 시작일(첫 매수일). None이면 데이터 처음
    end: str | None = None         # 종료일. None이면 데이터 끝
    compound: bool = True          # True=복리(사이클 종료 금액 전부 재투입), False=단리(원금 초과분 인출)
    fee_rate: float = 0.0          # 수수료율(예: 0.0007 = 0.07%). 그날 매수·매도별 체결금액 합계에 적용, 센트 미만 버림
    sec_rate: float = 0.0          # 매도 제세금율(예: 0.0000206). 그날 매도 합계에 적용, 센트 미만 올림
    tick: float = 0.01             # 매수점 = 별지점 - tick
    tick_exempt_below: float = 2.0 # 전일 종가가 이 값 미만이면 tick 미적용

    def target_pct(self) -> float:
        if self.target is not None:
            return float(self.target)
        return DEFAULT_TARGET.get(self.ticker.upper(), 15.0)


@dataclass
class State:
    cash: float
    shares: int = 0
    avg: float = 0.0
    T: float = 0.0
    mode: str = NORMAL
    rev_first: bool = False  # 리버스 1일차(무조건 MOC 매도, 매수 없음) 대기 중


@dataclass
class Orders:
    """하루치 주문표. 전날 장 마감 후의 상태로 만든다."""
    kind: str                     # FIRST / FRONT(전반전) / BACK(후반전) / REV_FIRST / REV / REV_EXHAUST
    amt: float = 0.0              # 1회 매수 시도액
    star_pct: float | None = None # 별%
    star: float | None = None     # 별지점(매도점)
    buys: list = field(default_factory=list)       # (가격, 수량, T증가분, 라벨)
    tier_amt: float = 0.0         # 추가 1주 LOC: 가격 = tier_amt / (tier_base + k), k=1,2,...
    tier_base: int = 0
    loc_sells: list = field(default_factory=list)  # (가격, 수량, 라벨)
    moc_sell: int = 0
    limit_sell: tuple | None = None                # (가격, 수량)

    def lines(self, n_tiers: int = 5) -> list[str]:
        # 표시 순서: 지정가 매도 → MOC 매도 → LOC 매도 → LOC 매수(별지점·평단) → 추가 1주
        out = []
        if self.limit_sell and self.limit_sell[1] > 0:
            out.append(f"[지정가 매도] ${self.limit_sell[0]:.2f} x {self.limit_sell[1]}주")
        if self.moc_sell > 0:
            out.append(f"[MOC 매도] {self.moc_sell}주")
        for p, q, lab in self.loc_sells:
            if q > 0:
                out.append(f"[LOC 매도] ${p:.2f} x {q}주 ({lab})")
        for p, q, _, lab in self.buys:
            if q > 0:
                out.append(f"[LOC 매수] ${p:.2f} x {q}주 ({lab})")
        if self.tier_amt > 0:
            for k in range(1, n_tiers + 1):
                out.append(f"[LOC 매수] ${tier_price(self, k):.2f} x 1주 (추가)")
            out.append("  ... (추가 1주 주문 계속)")
        return out


def day_fee(gross: float, side: str, rate: float, sec: float) -> float:
    """증권사 정산 방식 수수료. 평단에는 넣지 않고 잔금에만 반영한다."""
    if gross <= 0:
        return 0.0
    base_c = math.floor(gross * rate * 100 + 1e-7)
    tax_c = math.ceil(gross * sec * 100 - 1e-7) if side == "sell" and sec > 0 else 0
    return (base_c + tax_c) / 100


def floor_cent(x: float) -> float:
    """센트 미만 내림(부동소수 오차 보정 포함)."""
    return math.floor(x * 100 + 1e-7) / 100


def tier_price(o: "Orders", k: int) -> float:
    """추가 1주 LOC(사다리) k번째 주문 가격. 체결 판정은 '종가 <= tier_amt/(tier_base+k)'이고 종가는 센트 단위이므로
    센트 내림 가격이 판정과 정확히 같다(반올림하면 판정보다 비싼 가격에 1주가 더 체결될 수 있다)."""
    return floor_cent(o.tier_amt / (o.tier_base + k))


def _r(x: float, tick: float) -> float:
    return round(x, 2) if tick > 0 else round(x, 4)


def star_pct(cfg: Config, T: float) -> float:
    """별% = 목표 - 목표/(n/2) * T  (예: TQQQ 20분할 = 15 - 1.5T)"""
    tgt = cfg.target_pct()
    return tgt - tgt / (cfg.n / 2.0) * T


def make_orders(st: State, cfg: Config, tick: float, sma5: float, capital: float) -> Orders:
    n, half, tgt = cfg.n, cfg.n / 2.0, cfg.target_pct()

    if st.shares == 0:  # 처음 매수: 원금/n, 종가에 무조건
        amt = capital / n
        return Orders(kind="FIRST", amt=amt, tier_amt=amt, tier_base=0)

    if st.mode == NORMAL:
        P = star_pct(cfg, st.T)
        star = _r(st.avg * (1 + P / 100.0), tick)
        amt = st.cash / max(n - st.T, 1e-9)  # 일반모드에서는 T <= n-1 이므로 n-T >= 1
        q4 = st.shares // 4
        o = Orders(kind="FRONT" if st.T < half else "BACK", amt=amt, star_pct=P, star=star)
        o.loc_sells = [(star, q4, "쿼터매도")]
        o.limit_sell = (_r(st.avg * (1 + tgt / 100.0), tick), st.shares - q4)
        pA = max(star - tick, 0.0001)
        if st.T < half:  # 전반전: 절반 별지점 LOC, 절반 평단 LOC
            qA = math.floor(amt * 0.5 / pA)
            pB = _r(st.avg, tick)
            qB = max(0, math.floor(amt / pB) - qA)
            o.buys = [(pA, qA, 0.5, "별지점"), (pB, qB, 0.5, "평단")]
            o.tier_base = qA + qB
        else:            # 후반전: 전액 별지점 LOC
            qA = math.floor(amt / pA)
            o.buys = [(pA, qA, 1.0, "별지점")]
            o.tier_base = qA
        o.tier_amt = amt
        return o

    # REVERSE
    q_sell = math.floor(st.shares / half)  # 20분할=10등분, 40분할=20등분
    if st.rev_first:
        return Orders(kind="REV_FIRST", moc_sell=q_sell)
    star = _r(sma5, tick)  # 직전 5거래일 종가 평균
    amt = st.cash / 4.0    # 쿼터매수
    pB = max(star - tick, 0.0001)
    qB = math.floor(amt / pB)
    if qB <= 0:            # 리버스 중 소진: 1주도 못 사면 MOC 매도
        return Orders(kind="REV_EXHAUST", amt=amt, star=star, moc_sell=q_sell)
    o = Orders(kind="REV", amt=amt, star=star)
    o.buys = [(pB, qB, None, "별지점")]
    o.tier_amt, o.tier_base = amt, qB
    o.loc_sells = [(star, q_sell, "별지점 매도")]
    return o


# ---------------------------------------------------------------------------
# 하루 처리: "어제 상태 + 오늘 주문표 + 오늘 체결 → 오늘 상태"
#   - judge_fills: 가격(종가·고가)으로 체결을 가정한다(백테스트용).
#   - apply_day : 체결 목록을 상태에 반영한다. 가정한 체결이든 실제 체결(기록장·봇)이든 같은 함수를 쓴다.
# 체결 역할 이름은 기록장(app/tracker-core.js ROLES)과 같다.
# ---------------------------------------------------------------------------
BUY_ROLES = ("first", "starBuy", "avgBuy", "tierBuy", "revBuy", "manualBuy")
SELL_ROLES = ("limitSell", "mocSell", "quarterSell", "revSell", "manualSell")  # 처리 순서(매도 먼저)
MANUAL_ROLES = ("manualBuy", "manualSell")  # 전략 밖 매매: 보유·평단·잔금만 바뀌고 T는 그대로
ALLOWED_ROLES = {  # 주문표 종류별로 나올 수 있는 전략 체결
    "FIRST": {"first"},
    "FRONT": {"starBuy", "avgBuy", "tierBuy", "quarterSell", "limitSell"},
    "BACK": {"starBuy", "tierBuy", "quarterSell", "limitSell"},
    "REV_FIRST": {"mocSell"},
    "REV_EXHAUST": {"mocSell"},
    "REV": {"revBuy", "tierBuy", "revSell"},
}
_SELL_EVENT = {"limitSell": "지정가매도", "mocSell": "MOC매도", "quarterSell": "LOC매도(쿼터매도)",
               "revSell": "LOC매도(별지점 매도)", "manualSell": "기타매도"}


@dataclass
class Fill:
    role: str     # BUY_ROLES / SELL_ROLES 중 하나
    qty: int      # 가정 체결에서는 잔금 한도로 0이 될 수 있다(그래도 T 증가분 판정에는 들어간다: 엔진 규칙)
    price: float


@dataclass
class DayResult:
    fills: list
    events: list
    realized: float
    fee_buy: float
    fee_sell: float
    bought: int               # 전략 매수 수량 합계
    sold_limit: bool
    sold_loc: bool
    sold_moc: bool
    cycle_start: bool
    cycle_end: bool
    reverse_entry: bool
    blocked_exit: bool


def judge_fills(st: State, o: Orders, cfg: Config, close: float, high: float) -> list[Fill]:
    """종가·고가로 그날 체결을 가정한다(백테스트 체결 가정). 상태는 바꾸지 않는다."""
    C = close
    fills: list[Fill] = []
    shares, cash = st.shares, st.cash
    # 1) 장중 지정가 매도
    if o.limit_sell and o.limit_sell[1] > 0 and high >= o.limit_sell[0]:
        p, q = o.limit_sell
        q = min(q, shares)
        fills.append(Fill("limitSell", q, p))
        shares -= q
        cash += q * p
    # 2) 종가 MOC / LOC 매도
    if o.moc_sell > 0 and shares > 0:
        q = min(o.moc_sell, shares)
        fills.append(Fill("mocSell", q, C))
        shares -= q
        cash += q * C
    sold_loc = False
    for p, q, _lab in o.loc_sells:
        if q > 0 and shares > 0 and C >= p:
            q = min(q, shares)
            fills.append(Fill("revSell" if o.kind == "REV" else "quarterSell", q, C))
            shares -= q
            cash += q * C
            sold_loc = True
    # 3) 종가 LOC 매수 (LOC 매도가 체결된 날은 없음)
    if sold_loc or o.kind in ("REV_FIRST", "REV_EXHAUST"):
        return fills
    buys: list[Fill] = []
    for k, (p, q, _inc, _lab) in enumerate(o.buys):
        if q > 0 and C <= p:
            buys.append(Fill("revBuy" if o.kind == "REV" else ("starBuy" if k == 0 else "avgBuy"), q, C))
    if o.tier_amt > 0 and C <= o.tier_amt / (o.tier_base + 1):
        buys.append(Fill("first" if o.kind == "FIRST" else "tierBuy", math.floor(o.tier_amt / C) - o.tier_base, C))
    total = sum(f.qty for f in buys)
    affordable = math.floor(cash / (C * (1 + cfg.fee_rate))) if C > 0 else 0
    room = max(0, min(total, affordable))
    for f in buys:  # 잔금이 모자라면 뒤쪽 주문부터 줄인다
        f.qty = min(f.qty, room)
        room -= f.qty
    return fills + buys


def apply_day(st: State, o: Orders, cfg: Config, fills: list[Fill], close: float,
              fee_override: dict | None = None) -> DayResult:
    """그날 체결(fills)을 상태(st)에 반영하고 T·모드·사이클 종료를 갱신한다.

    o는 그날 아침 주문표(make_orders 결과). fee_override={"buy": x, "sell": y}는 실제 수수료를 넣을 때.
    규칙으로 처리할 수 없는 체결(주문표에 없는 역할, 보유보다 많은 매도 등)은 ValueError를 낸다.
    """
    n, tgt = cfg.n, cfg.target_pct()
    allowed = ALLOWED_ROLES[o.kind]
    for f in fills:
        if f.role not in allowed and f.role not in MANUAL_ROLES:
            raise ValueError(f"{o.kind} 주문표에 없는 체결 역할: {f.role}")
        if f.qty < 0 or (f.qty > 0 and not f.price > 0):
            raise ValueError(f"잘못된 체결: {f}")
    events: list[str] = []
    realized = 0.0
    gross_buy = gross_sell = 0.0
    sold_limit = sold_loc = sold_moc = sold_any = False
    applied: list[Fill] = []

    # 1) 매도 먼저(지정가 → MOC → LOC → 기타)
    for f in sorted((f for f in fills if f.role in SELL_ROLES), key=lambda f: SELL_ROLES.index(f.role)):
        if f.qty <= 0:
            continue
        if f.qty > st.shares:
            raise ValueError(f"보유({st.shares}주)보다 많은 매도: {f}")
        q, p = f.qty, f.price
        gross = q * p
        st.cash += gross
        gross_sell += gross
        realized += q * (p - st.avg)
        st.shares -= q
        if st.shares == 0:
            st.avg = 0.0
        sold_any = True
        sold_limit |= f.role == "limitSell"
        sold_moc |= f.role == "mocSell"
        sold_loc |= f.role in ("quarterSell", "revSell")
        events.append(f"{_SELL_EVENT[f.role]} {q}@{p:.2f}")
        applied.append(f)

    # 2) 매수: 전략 매수는 가격별로 묶어 한 번에(같은 종가 LOC면 한 번), 기타 매수는 그다음
    bought, t_inc = 0, 0.0
    groups: dict[float, int] = {}
    manual_buys = []
    for f in fills:
        if f.role not in BUY_ROLES:
            continue
        if f.role == "manualBuy":
            if f.qty > 0:
                manual_buys.append(f)
            continue
        if f.role == "starBuy":
            t_inc += 0.5 if o.kind == "FRONT" else 1.0
        elif f.role == "avgBuy":
            t_inc += 0.5
        if f.qty > 0:
            groups[f.price] = groups.get(f.price, 0) + f.qty
            applied.append(f)
    for p, q in list(groups.items()) + [(f.price, f.qty) for f in manual_buys]:
        cost = q * p
        st.avg = (st.avg * st.shares + cost) / (st.shares + q)
        st.shares += q
        st.cash -= cost  # 수수료는 그날 합계로 따로 뺀다
        gross_buy += cost
    for p, q in groups.items():
        bought += q
        events.append(f"LOC매수 {q}@{p:.2f}")
    for f in manual_buys:
        events.append(f"기타매수 {f.qty}@{f.price:.2f}")
        applied.append(f)

    # 3) 그날 매수·매도별 합계로 수수료 정산(평단 제외, 잔금·실현손익에 반영)
    ov = fee_override or {}
    fee_b = float(ov["buy"]) if ov.get("buy") is not None else day_fee(gross_buy, "buy", cfg.fee_rate, cfg.sec_rate)
    fee_s = float(ov["sell"]) if ov.get("sell") is not None else day_fee(gross_sell, "sell", cfg.fee_rate, cfg.sec_rate)
    st.cash -= fee_b + fee_s
    realized -= fee_b + fee_s

    # 4) T 갱신
    cycle_start = False
    if o.kind == "FIRST":
        if bought > 0:
            st.T = 1.0
            st.mode = NORMAL
            cycle_start = True
    elif o.kind in ("FRONT", "BACK"):
        if bought > 0 and t_inc == 0.0:
            t_inc = 1.0  # 본 주문 수량이 0이고 추가 1주만 체결된 경우
        if sold_limit:
            st.T = st.T * 0.25 + t_inc       # 지정가 매도 후 LOC 매수: x0.25 + 1 / +0.5
        elif sold_loc:
            st.T = st.T * 0.75 + t_inc       # 쿼터매도(가정 체결에서는 같은 날 매수 없음 → t_inc=0)
        else:
            st.T += t_inc
    else:  # 리버스
        if sold_moc or sold_loc:
            st.T *= (1 - 2.0 / n)            # 20분할 x0.9, 40분할 x0.95
        if bought > 0:
            st.T += (n - st.T) * 0.25
        if o.kind == "REV_FIRST":
            st.rev_first = False

    # 5) 모드 전환 / 사이클 종료
    cycle_end = reverse_entry = blocked_exit = False
    if st.shares == 0 and o.kind != "FIRST" and sold_any:
        cycle_end = True
        st.T, st.mode, st.rev_first = 0.0, NORMAL, False
        events.append("사이클 종료")
    elif st.shares > 0:
        if st.mode == NORMAL and st.T > n - 1:
            st.mode, st.rev_first = REVERSE, True
            reverse_entry = True
            events.append("리버스 진입")
        elif st.mode == REVERSE and close > st.avg * (1 - tgt / 100.0):
            if st.T > n - 1:
                blocked_exit = True
                events.append("리버스 종료조건 충족했으나 T>n-1로 유지")
            else:
                st.mode = NORMAL
                events.append("리버스 종료→일반모드")

    return DayResult(applied, events, realized, fee_b, fee_s, bought, sold_limit, sold_loc, sold_moc,
                     cycle_start, cycle_end, reverse_entry, blocked_exit)


@dataclass
class Result:
    config: Config
    stats: dict
    cycles: list
    daily: list
    next_orders: Orders | None
    next_state: State | None


def run(cfg: Config, bars: list[Bar], keep_daily: bool = True) -> Result:
    n, tgt = cfg.n, cfg.target_pct()
    fee, sec = cfg.fee_rate, cfg.sec_rate
    idx = [i for i, b in enumerate(bars)
           if (cfg.start is None or b.date >= cfg.start) and (cfg.end is None or b.date <= cfg.end)]
    if not idx:
        raise ValueError("기간 내 데이터가 없습니다")
    i_start, i_end = idx[0], idx[-1]

    st = State(cash=cfg.principal)
    withdrawn = 0.0       # 단리 모드에서 인출한 수익
    closes: deque = deque(maxlen=5)
    daily, cycles = [], []
    cyc = None            # 진행 중 사이클
    peak_eq, mdd, mdd_peak_date, mdd_trough_date, cur_peak_date = cfg.principal, 0.0, None, None, None
    cnt = {"reverse_entries": 0, "blocked_exits": 0, "exhaust_moc": 0, "reverse_days": 0,
           "tick_exempt_days": 0}
    max_T = 0.0

    for i in range(max(0, i_start - 5), i_end + 1):
        b = bars[i]
        if b.split != 1.0:  # 액면분할: 장 시작 전 수량/평단/과거 종가 보정
            r = b.split
            closes = deque((c / r for c in closes), maxlen=5)
            if st.shares:
                st.shares = int(math.floor(st.shares * r + 1e-9))
                st.avg /= r
        if i < i_start:
            closes.append(b.close)
            continue

        prev_close = closes[-1] if closes else b.open
        tick = cfg.tick if prev_close >= cfg.tick_exempt_below else 0.0
        if tick == 0.0:
            cnt["tick_exempt_days"] += 1
        sma5 = sum(closes) / len(closes) if closes else prev_close
        capital = st.cash
        o = make_orders(st, cfg, tick, sma5, capital)
        mode_before, T_before = st.mode, st.T
        C = b.close

        # 1~5) 체결 가정 → 상태 반영(매도·매수·수수료·T·모드·사이클 종료)
        res = apply_day(st, o, cfg, judge_fills(st, o, cfg, C, b.high), C)
        events, realized = res.events, res.realized
        if o.kind == "REV_EXHAUST":
            cnt["exhaust_moc"] += 1
        if res.cycle_start:
            cyc = {"start": b.date, "start_capital": capital, "max_T": 1.0, "reverse_entries": 0,
                   "days": 0, "peak": capital, "mdd": 0.0, "low_ret": 0.0}
        if res.cycle_end:
            end_cash = st.cash
            cyc["days"] += 1
            cyc.update(end=b.date, end_cash=end_cash, profit=end_cash - cyc["start_capital"],
                       ret_pct=(end_cash / cyc["start_capital"] - 1) * 100, final_T=T_before)
            cycles.append(cyc)
            cyc = None
            if not cfg.compound and st.cash > cfg.principal:
                withdrawn += st.cash - cfg.principal
                st.cash = cfg.principal
        if res.reverse_entry:
            cnt["reverse_entries"] += 1
            cyc["reverse_entries"] += 1
        if res.blocked_exit:
            cnt["blocked_exits"] += 1

        if mode_before == REVERSE:
            cnt["reverse_days"] += 1
        max_T = max(max_T, st.T)
        closes.append(C)

        equity = st.cash + st.shares * C + withdrawn
        if equity > peak_eq:
            peak_eq, cur_peak_date = equity, b.date
        dd = equity / peak_eq - 1
        if dd < mdd:
            mdd, mdd_peak_date, mdd_trough_date = dd, cur_peak_date, b.date
        if cyc is not None:
            cyc["days"] += 1
            cyc["max_T"] = max(cyc["max_T"], st.T)
            ceq = st.cash + st.shares * C
            cyc["peak"] = max(cyc["peak"], ceq)
            cyc["mdd"] = min(cyc["mdd"], ceq / cyc["peak"] - 1)
            cyc["low_ret"] = min(cyc["low_ret"], ceq / cyc["start_capital"] - 1)

        if keep_daily:
            daily.append({
                "date": b.date, "open": b.open, "high": b.high, "low": b.low, "close": C,
                "order_kind": o.kind, "mode": st.mode, "T": st.T, "T_before": T_before,
                "star_pct": o.star_pct, "star": o.star, "amt": o.amt,
                "shares": st.shares, "avg": st.avg, "cash": st.cash, "withdrawn": withdrawn,
                "equity": equity, "drawdown": dd, "realized": realized, "events": " / ".join(events),
            })

    # 결과 집계
    last = bars[i_end]
    first_date = bars[i_start].date
    years = max((_date.fromisoformat(last.date) - _date.fromisoformat(first_date)).days / 365.25, 1e-9)
    final_eq = st.cash + st.shares * last.close + withdrawn
    wins = [c for c in cycles if c["profit"] > 0]
    stats = {
        "ticker": cfg.ticker.upper(), "n": cfg.n, "target": tgt, "compound": cfg.compound,
        "fee_rate": fee, "sec_rate": sec, "start": first_date, "end": last.date, "years": round(years, 3),
        "principal": cfg.principal, "final_equity": round(final_eq, 2),
        "total_return_pct": round((final_eq / cfg.principal - 1) * 100, 2),
        "cagr_pct": round(((final_eq / cfg.principal) ** (1 / years) - 1) * 100, 2) if final_eq > 0 else -100.0,
        "mdd_pct": round(mdd * 100, 2), "mdd_peak": mdd_peak_date, "mdd_trough": mdd_trough_date,
        "cycles": len(cycles), "win_cycles": len(wins),
        "avg_cycle_days": round(sum(c["days"] for c in cycles) / len(cycles), 1) if cycles else None,
        "max_cycle_days": max((c["days"] for c in cycles), default=None),
        "avg_cycle_ret_pct": round(sum(c["ret_pct"] for c in cycles) / len(cycles), 2) if cycles else None,
        "worst_cycle_ret_pct": round(min((c["ret_pct"] for c in cycles)), 2) if cycles else None,
        "worst_cycle_low_pct": round(min([c["low_ret"] for c in cycles] + ([cyc["low_ret"]] if cyc else [0])) * 100, 2),
        "max_T": round(max_T, 4),
        "reverse_entries": cnt["reverse_entries"], "reverse_days": cnt["reverse_days"],
        "blocked_exits": cnt["blocked_exits"], "exhaust_moc": cnt["exhaust_moc"],
        "tick_exempt_days": cnt["tick_exempt_days"],
        "open_cycle": cyc is not None, "open_mode": st.mode if cyc else None,
        "open_T": round(st.T, 4) if cyc else None,
        "open_days": cyc["days"] if cyc else None,
        "open_unrealized_pct": round((st.cash + st.shares * last.close) / cyc["start_capital"] * 100 - 100, 2) if cyc else None,
    }
    tick = cfg.tick if last.close >= cfg.tick_exempt_below else 0.0
    sma5 = sum(closes) / len(closes)
    nxt = make_orders(st, cfg, tick, sma5, st.cash)
    return Result(cfg, stats, cycles, daily, nxt, st)
