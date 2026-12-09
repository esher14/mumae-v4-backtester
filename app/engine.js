/* 무한매수법 V4.0 백테스트 엔진 (브라우저용): 규칙(rules.js)을 날짜순으로 돌리고 통계를 낸다. 주문표 문장(orderLines)·CSV 읽기도 여기.
 * 계산 규칙은 모두 rules.js에 있다(mubae/rules.py와 같음). 이 파일을 고쳐도 규칙은 바뀌지 않는다.
 * 페이지에서 rules.js를 먼저 불러야 한다. 결과가 Python 엔진과 같은지 test_js_engine.py로 검증한다. */
(function (root) {
  'use strict';
  const R = root.MubaeRules;
  if (!R) throw new Error('rules.js를 engine.js보다 먼저 불러야 합니다');
  const { NORMAL, REVERSE, targetPct, tierPrice, orderTick, makeOrders, judgeFills, applyDay } = R;

  function parseCSV(text) {
    const lines = text.trim().split(/\r?\n/);
    const head = lines[0].split(',');
    const ix = (k) => head.indexOf(k);
    const iD = ix('date'), iO = ix('open'), iH = ix('high'), iL = ix('low'), iC = ix('close'), iS = ix('split');
    const out = [];
    for (let i = 1; i < lines.length; i++) {
      const c = lines[i].split(',');
      out.push({ date: c[iD], open: +c[iO], high: +c[iH], low: +c[iL], close: +c[iC], split: +c[iS] || 1 });
    }
    return out;
  }

  function orderLines(o, nTiers = 5) {
    const out = [];
    if (o.kind === 'FIRST') {
      out.push(`[LOC 매수] 1회 매수금 $${o.amt.toFixed(2)} 전액을 종가에 매수 (첫 매수: 큰수 LOC + 추가 1주 주문)`);
      return out;
    }
    // 표시 순서: 지정가 매도 → MOC 매도 → LOC 매도 → LOC 매수(별지점·평단) → 추가 1주
    if (o.limitSell && o.limitSell[1] > 0) out.push(`[지정가 매도] $${o.limitSell[0].toFixed(2)} × ${o.limitSell[1]}주`);
    if (o.mocSell > 0) out.push(`[MOC 매도] ${o.mocSell}주`);
    for (const [p, q, lab] of o.locSells) if (q > 0) out.push(`[LOC 매도] $${p.toFixed(2)} × ${q}주 (${lab})`);
    for (const [p, q, , lab] of o.buys) if (q > 0) out.push(`[LOC 매수] $${p.toFixed(2)} × ${q}주 (${lab})`);
    if (o.tierAmt > 0) {
      for (let k = 1; k <= nTiers; k++) out.push(`[LOC 매수] $${tierPrice(o, k).toFixed(2)} × 1주 (추가)`);
      out.push('… 추가 1주 주문 계속');
    }
    return out;
  }

  // 백테스트 화면용 체결 표시(종류·라벨·손익)와 이벤트 문장. 계산은 applyDay 결과를 그대로 쓴다.
  function dayDisplay(o, judged, res, avgBefore, C) {
    const events = [], fills = [];
    for (const f of res.fills) {
      if (!R.SELL_ROLES.includes(f.role)) continue;
      const pnl = f.qty * (f.price - avgBefore);
      if (f.role === 'limitSell') {
        events.push(`지정가매도 ${f.qty}주 @${f.price.toFixed(2)}`);
        fills.push({ side: 'sell', type: '지정가', label: '목표가', qty: f.qty, price: f.price, pnl });
      } else if (f.role === 'mocSell') {
        events.push(`MOC매도 ${f.qty}주 @${f.price.toFixed(2)}`);
        fills.push({ side: 'sell', type: 'MOC', label: o.kind === 'REV_FIRST' ? '리버스 1일차' : '소진', qty: f.qty, price: f.price, pnl });
      } else {
        const lab = o.locSells[0][2];
        events.push(`LOC매도(${lab}) ${f.qty}주 @${f.price.toFixed(2)}`);
        fills.push({ side: 'sell', type: 'LOC', label: lab, qty: f.qty, price: f.price, pnl });
      }
    }
    if (res.bought > 0) {
      events.push(`LOC매수 ${res.bought}주 @${C.toFixed(2)}`);
      // 체결된 본 주문(잔금 한도로 0주가 된 것 포함)의 T 증가분으로 라벨을 고른다
      let tInc = 0;
      o.buys.forEach(([p, q, inc]) => { if (q > 0 && C <= p) tInc += inc || 0; });
      const lab = o.kind === 'FIRST' ? '첫 매수' : o.kind === 'REV' ? '쿼터매수' : o.kind === 'BACK' ? '별지점'
        : tInc >= 1 ? '별지점+평단' : '별지점(절반)';
      fills.push({ side: 'buy', type: 'LOC', label: lab, qty: res.bought, price: C, pnl: 0 });
    }
    if (res.cycleStart) events.push('사이클 시작');
    return { events, fills };
  }

  function run(cfgIn, bars) {
    const cfg = Object.assign({ ticker: 'TQQQ', n: 20, target: null, principal: 20000, start: null, end: null,
      compound: true, feeRate: 0, secRate: 0, tick: 0.01, tickExemptBelow: 2.0 }, cfgIn);
    const n = cfg.n, tgt = targetPct(cfg);
    let iStart = -1, iEnd = -1;
    for (let i = 0; i < bars.length; i++) {
      const d = bars[i].date;
      if ((cfg.start == null || d >= cfg.start) && (cfg.end == null || d <= cfg.end)) { if (iStart < 0) iStart = i; iEnd = i; }
    }
    if (iStart < 0) throw new Error('기간 내 데이터가 없습니다');

    const st = { cash: cfg.principal, shares: 0, avg: 0, T: 0, mode: NORMAL, revFirst: false };
    let withdrawn = 0;
    let closes = [];
    const daily = [], cycles = [];
    let cyc = null;
    let peakEq = cfg.principal, mdd = 0, mddPeak = null, mddTrough = null, curPeak = null;
    const cnt = { reverseEntries: 0, blockedExits: 0, exhaustMoc: 0, reverseDays: 0, tickExemptDays: 0 };
    let maxT = 0;

    for (let i = Math.max(0, iStart - 5); i <= iEnd; i++) {
      const b = bars[i];
      if (b.split !== 1) {
        const r = b.split;
        closes = closes.map((c) => c / r);
        if (st.shares) { st.shares = Math.floor(st.shares * r + 1e-9); st.avg /= r; }
      }
      if (i < iStart) { closes.push(b.close); if (closes.length > 5) closes.shift(); continue; }

      const prevClose = closes.length ? closes[closes.length - 1] : b.open;
      const tick = orderTick(cfg, prevClose);
      if (tick === 0) cnt.tickExemptDays++;
      const sma5 = closes.length ? closes.reduce((a, c) => a + c, 0) / closes.length : prevClose;
      const capital = st.cash;
      const o = makeOrders(st, cfg, tick, sma5, capital);
      const modeBefore = st.mode, Tbefore = st.T;
      const C = b.close;
      const avgBefore = st.avg, sharesBefore = st.shares, cashBefore = st.cash;

      // 체결 가정 → 상태 반영(매도·매수·수수료·T·모드·사이클 종료). 규칙은 모두 rules.js
      const judged = judgeFills(st, o, cfg, C, b.high);
      const res = applyDay(st, o, cfg, judged, C);
      const { events, fills } = dayDisplay(o, judged, res, avgBefore, C);
      const realized = res.realized, feeBuy = res.feeBuy, feeSell = res.feeSell;

      if (res.cycleStart) cyc = { start: b.date, startIdx: daily.length, startCapital: capital, maxT: 1, reverseEntries: 0, days: 0, peak: capital, mdd: 0, lowRet: 0 };
      if (o.kind === 'REV_EXHAUST') cnt.exhaustMoc++;
      let endedCycle = null;
      if (res.cycleEnd) {
        cyc.days += 1;
        Object.assign(cyc, { end: b.date, endIdx: daily.length, endCash: st.cash, profit: st.cash - cyc.startCapital,
          retPct: (st.cash / cyc.startCapital - 1) * 100, finalT: Tbefore });
        cycles.push(cyc); endedCycle = cyc; cyc = null;
        if (!cfg.compound && st.cash > cfg.principal) { withdrawn += st.cash - cfg.principal; st.cash = cfg.principal; }
        events.push('사이클 종료');
      } else if (res.reverseEntry) {
        cnt.reverseEntries++; cyc.reverseEntries++; events.push('리버스 진입');
      } else if (res.blockedExit) {
        cnt.blockedExits++; events.push('리버스 종료조건 충족, T>n-1로 유지');
      } else if (res.reverseExit) {
        events.push('리버스 종료 → 일반모드');
      }

      if (modeBefore === REVERSE) cnt.reverseDays++;
      maxT = Math.max(maxT, st.T);
      closes.push(C); if (closes.length > 5) closes.shift();

      const equity = st.cash + st.shares * C + withdrawn;
      if (equity > peakEq) { peakEq = equity; curPeak = b.date; }
      const dd = equity / peakEq - 1;
      if (dd < mdd) { mdd = dd; mddPeak = curPeak; mddTrough = b.date; }
      if (cyc) {
        cyc.days += 1;
        cyc.maxT = Math.max(cyc.maxT, st.T);
        const ceq = st.cash + st.shares * C;
        cyc.peak = Math.max(cyc.peak, ceq);
        cyc.mdd = Math.min(cyc.mdd, ceq / cyc.peak - 1);
        cyc.lowRet = Math.min(cyc.lowRet, ceq / cyc.startCapital - 1);
      }
      daily.push({ date: b.date, close: C, kind: o.kind, mode: st.mode, modeBefore, T: st.T, Tbefore, starPct: o.starPct ?? null,
        star: o.star ?? null, amt: o.amt, shares: st.shares, avg: st.avg, cash: st.cash, withdrawn, equity, dd, realized,
        events, cycleEnd: endedCycle, fills, feeBuy, feeSell, orders: o, high: b.high, low: b.low, open: b.open,
        avgBefore, sharesBefore, cashBefore, limitPrice: o.limitSell ? o.limitSell[0] : null });
    }

    const last = bars[iEnd], firstDate = bars[iStart].date;
    const years = Math.max((Date.parse(last.date) - Date.parse(firstDate)) / 86400000 / 365.25, 1e-9);
    const finalEq = st.cash + st.shares * last.close + withdrawn;
    const stats = {
      ticker: String(cfg.ticker).toUpperCase(), n, target: tgt, compound: cfg.compound, start: firstDate, end: last.date, years,
      principal: cfg.principal, finalEquity: finalEq, totalReturnPct: (finalEq / cfg.principal - 1) * 100,
      cagrPct: finalEq > 0 ? (Math.pow(finalEq / cfg.principal, 1 / years) - 1) * 100 : -100,
      mddPct: mdd * 100, mddPeak, mddTrough, cycles: cycles.length, winCycles: cycles.filter((c) => c.profit > 0).length,
      maxT, ...cnt,
      openCycle: cyc, openMode: cyc ? st.mode : null, openT: cyc ? st.T : null,
      openUnrealizedPct: cyc ? ((st.cash + st.shares * last.close) / cyc.startCapital - 1) * 100 : null,
    };
    const tickN = orderTick(cfg, last.close);
    const sma5 = closes.reduce((a, c) => a + c, 0) / closes.length;
    const nextOrders = makeOrders(st, cfg, tickN, sma5, st.cash);
    return { cfg, stats, cycles, daily, nextOrders, state: Object.assign({}, st) };
  }

  // 예전 코드가 MubaeEngine.makeOrders 등 규칙 이름을 쓰므로 그대로 다시 내보낸다
  root.MubaeEngine = { DEFAULT_TARGET: R.DEFAULT_TARGET, dayFee: R.dayFee, targetPct, starPct: R.starPct, makeOrders,
    floorCent: R.floorCent, tierPrice, orderTick, judgeFills, applyDay, parseCSV, orderLines, run };
})(typeof window !== 'undefined' ? window : globalThis);
