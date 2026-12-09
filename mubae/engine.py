"""무한매수법 V4.0 백테스트 엔진: 규칙(mubae/rules.py)을 날짜순으로 돌리고 통계를 낸다. 주문표 문장(order_lines)도 여기.

계산 규칙은 모두 rules.py에 있다. 이 파일(표시·백테스트 집계)을 고쳐도 규칙과 규칙 지문은 바뀌지 않는다.
예전 코드가 `from mubae.engine import ...`로 규칙 이름을 쓰므로 그대로 다시 내보낸다.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from datetime import date as _date

from .data import Bar
from .rules import (  # noqa: F401  (다시 내보내기)
    ALLOWED_ROLES, BUY_ROLES, DEFAULT_TARGET, MANUAL_ROLES, NORMAL, REVERSE, SELL_ROLES, Config, DayResult, Fill,
    Orders, State, apply_day, day_fee, floor_cent, judge_fills, make_orders, order_tick, star_pct, tier_price,
)


def order_lines(o: Orders, n_tiers: int = 5) -> list[str]:
    """주문표 문장. 표시 순서: 지정가 매도 → MOC 매도 → LOC 매도 → LOC 매수(별지점·평단) → 추가 1주"""
    out = []
    if o.limit_sell and o.limit_sell[1] > 0:
        out.append(f"[지정가 매도] ${o.limit_sell[0]:.2f} x {o.limit_sell[1]}주")
    if o.moc_sell > 0:
        out.append(f"[MOC 매도] {o.moc_sell}주")
    for p, q, lab in o.loc_sells:
        if q > 0:
            out.append(f"[LOC 매도] ${p:.2f} x {q}주 ({lab})")
    for p, q, _, lab in o.buys:
        if q > 0:
            out.append(f"[LOC 매수] ${p:.2f} x {q}주 ({lab})")
    if o.tier_amt > 0:
        for k in range(1, n_tiers + 1):
            out.append(f"[LOC 매수] ${tier_price(o, k):.2f} x 1주 (추가)")
        out.append("  ... (추가 1주 주문 계속)")
    return out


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
        tick = order_tick(cfg, prev_close)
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
    tick = order_tick(cfg, last.close)
    sma5 = sum(closes) / len(closes)
    nxt = make_orders(st, cfg, tick, sma5, st.cash)
    return Result(cfg, stats, cycles, daily, nxt, st)
