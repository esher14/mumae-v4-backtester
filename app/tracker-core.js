/* 무매 V4 기록장 계산부. 실제 체결 기록을 날짜순으로 다시 계산해 T·평단·잔금·모드와 다음 주문표를 만든다.
 * 주문 계산·체결 판정·체결 반영은 모두 규칙 파일(rules.js)을 그대로 쓴다. 여기는 재생 순서와 화면용 문장만 맡는다.
 * 백테스터는 가격으로 체결을 가정하지만, 여기서는 사용자가 기록한 체결을 그대로 반영한다. */
(function (root) {
  'use strict';
  const RU = root.MubaeRules;
  if (!RU) throw new Error('rules.js를 tracker-core.js보다 먼저 불러야 합니다');

  // 체결 역할: 어떤 주문이 체결됐는지에 따라 T가 달라지므로 역할로 기록한다
  const ROLES = {
    first: { side: 'buy', type: 'LOC', label: '첫 매수', strat: true },
    starBuy: { side: 'buy', type: 'LOC', label: '별지점 매수', strat: true },
    avgBuy: { side: 'buy', type: 'LOC', label: '평단 매수', strat: true },
    tierBuy: { side: 'buy', type: 'LOC', label: '추가 1주 매수', strat: true },
    revBuy: { side: 'buy', type: 'LOC', label: '쿼터매수', strat: true },
    quarterSell: { side: 'sell', type: 'LOC', label: '쿼터매도', strat: true },
    revSell: { side: 'sell', type: 'LOC', label: '별지점 매도', strat: true },
    limitSell: { side: 'sell', type: '지정가', label: '목표가 매도', strat: true },
    mocSell: { side: 'sell', type: 'MOC', label: 'MOC 매도', strat: true },
    manualBuy: { side: 'buy', type: '수동', label: '기타 매수', strat: false },
    manualSell: { side: 'sell', type: '수동', label: '기타 매도', strat: false },
  };

  function cfgOf(tr) {
    const rate = (+tr.feeRate || 0) / 100, sec = (+tr.secRate || 0) / 100;
    // feeRate·secRate: 규칙(rules.js)이 쓰는 이름. rate·sec는 화면 코드가 쓰는 예전 이름(같은 값)
    return { ticker: tr.ticker, n: +tr.n, target: tr.target === '' || tr.target == null ? null : +tr.target, feeRate: rate, secRate: sec, rate, sec };
  }

  // 증권사 방식 수수료: 그날 매수(또는 매도) 체결금액 합계에 수수료율을 곱해 센트 미만 버림,
  // 매도는 제세금(SEC fee 등)을 따로 곱해 센트 미만 올림. 평단에는 넣지 않고 잔금(정산금액)에만 반영한다.
  const dayFee = RU.dayFee;

  // 그날 주문(o)에 대해 기록 입력 칸 목록을 만든다
  function orderRows(o) {
    const rows = [];
    if (o.kind === 'FIRST') {
      rows.push({ role: 'first', plan: `LOC 매수: 1회 매수금 $${o.amt.toFixed(2)}어치(큰수 LOC + 추가 1주 포함)` });
      return rows;
    }
    // 표시 순서: 지정가 매도 → LOC 매도 → 별지점 매수 → 평단 매수 → 추가 1주 (주문표와 같음)
    if (o.kind === 'FRONT' || o.kind === 'BACK') {
      if (o.limitSell && o.limitSell[1] > 0) rows.push({ role: 'limitSell', plan: `지정가 매도 $${o.limitSell[0].toFixed(2)} × ${o.limitSell[1]}주`, planQty: o.limitSell[1], limit: o.limitSell[0], fixedPrice: true });
      const [ls] = o.locSells;
      if (ls && ls[1] > 0) rows.push({ role: 'quarterSell', plan: `LOC 매도 $${ls[0].toFixed(2)} × ${ls[1]}주`, planQty: ls[1], limit: ls[0] });
      const [a, b] = o.buys;
      if (a) rows.push({ role: 'starBuy', plan: `LOC 매수 $${a[0].toFixed(2)} × ${a[1]}주`, planQty: a[1], limit: a[0] });
      if (b) rows.push({ role: 'avgBuy', plan: `LOC 매수 $${b[0].toFixed(2)} × ${b[1]}주`, planQty: b[1], limit: b[0] });
      rows.push({ role: 'tierBuy', plan: `추가 1주 LOC 매수 (첫 가격 $${RU.tierPrice(o, 1).toFixed(2)}부터)`, tier: true });
      return rows;
    }
    if (o.kind === 'REV_FIRST' || o.kind === 'REV_EXHAUST') {
      rows.push({ role: 'mocSell', plan: `MOC 매도 ${o.mocSell}주${o.kind === 'REV_EXHAUST' ? ' (잔금 소진)' : ' (리버스 1일차)'}`, planQty: o.mocSell });      return rows;
    }
    const [rs] = o.locSells;
    if (rs && rs[1] > 0) rows.push({ role: 'revSell', plan: `LOC 매도 $${rs[0].toFixed(2)} × ${rs[1]}주`, planQty: rs[1], limit: rs[0] });
    const [bb] = o.buys;
    if (bb) rows.push({ role: 'revBuy', plan: `LOC 매수 $${bb[0].toFixed(2)} × ${bb[1]}주`, planQty: bb[1], limit: bb[0] });
    rows.push({ role: 'tierBuy', plan: `추가 1주 LOC 매수 (첫 가격 $${RU.tierPrice(o, 1).toFixed(2)}부터)`, tier: true });
    return rows;
  }

  // 종가(와 고가)로 규칙상 체결됐을 내역을 추정한다. 입력 칸 기본값용. 규칙(rules.js judgeFills)을 그대로 쓴다.
  function autoJudge(o, st, close, high, feeRate) {
    const C = +close;
    if (!(C > 0)) return [];
    return RU.judgeFills(st, o, { feeRate }, C, high).filter((f) => f.qty > 0);
  }

  // 하루치 체결을 상태(st)에 반영한다. 계산은 규칙(rules.js applyDay)을 기록장 방식(strict: false)으로 쓴다:
  // 모르는 역할은 건너뛰고, 보유보다 많은 매도는 보유 수량으로 줄인다. 여기서는 화면용 손익·이벤트 문장만 만든다.
  // feeOverride: { buy, sell } 그날 실제 수수료를 직접 넣은 경우(비우면 계산값)
  function applyDay(st, o, fills, close, cfg, feeOverride) {
    const avgBefore = st.avg;
    const res = RU.applyDay(st, o, cfg, fills, close, { strict: false, feeOverride });
    const events = [];
    if (res.cycleStart) events.push('사이클 시작');
    if (res.cycleEnd) events.push('사이클 종료');
    else if (res.reverseEntry) events.push(o.kind === 'REV_FIRST' ? '리버스 진입(잔금 부족)' : '리버스 진입');
    else if (res.blockedExit) events.push('리버스 종료조건 충족, T>n-1로 유지');
    else if (res.reverseExit) events.push('리버스 종료 → 일반모드');
    // 매도 손익 = 수수료 전(수수료는 그날 합계로 realized에서 뺀다). 매도는 평단을 바꾸지 않으므로 그날 아침 평단 기준
    const outFills = res.fills.map((f) => ({ role: f.role, qty: f.qty, price: f.price,
      pnl: ROLES[f.role].side === 'sell' ? f.qty * (f.price - avgBefore) : 0 }));
    return { realized: res.realized, events, fills: outFills, cycleStart: res.cycleStart, cycleEnd: res.cycleEnd,
      feeBuy: res.feeBuy, feeSell: res.feeSell, buyGross: res.grossBuy, sellGross: res.grossSell };
  }

  function addDays(d, k) { const t = new Date(d + 'T00:00:00Z'); t.setUTCDate(t.getUTCDate() + k); return t.toISOString().slice(0, 10); }
  // 미국 정규장(NYSE) 휴장일을 규칙으로 계산한다. 임시 휴장(국장일 등)은 미리 알 수 없어 빠진다.
  const ymd = (y, m, d) => new Date(Date.UTC(y, m - 1, d)).toISOString().slice(0, 10);
  const nthDow = (y, m, dow, n) => { const f = new Date(Date.UTC(y, m - 1, 1)).getUTCDay(); return ymd(y, m, 1 + ((dow - f + 7) % 7) + 7 * (n - 1)); };
  const lastDow = (y, m, dow) => { const l = new Date(Date.UTC(y, m, 0)); return ymd(y, m, l.getUTCDate() - ((l.getUTCDay() - dow + 7) % 7)); };
  function observed(y, m, d) { const w = new Date(Date.UTC(y, m - 1, d)).getUTCDay(); return w === 6 ? ymd(y, m, d - 1) : w === 0 ? ymd(y, m, d + 1) : ymd(y, m, d); }
  function easter(y) { // 그레고리력 부활절(Anonymous Gregorian)
    const a = y % 19, b = Math.floor(y / 100), c = y % 100, d = Math.floor(b / 4), e = b % 4, f = Math.floor((b + 8) / 25), g = Math.floor((b - f + 1) / 3);
    const h = (19 * a + b - d - g + 15) % 30, i = Math.floor(c / 4), k = c % 4, l = (32 + 2 * e + 2 * i - h - k) % 7, m = Math.floor((a + 11 * h + 22 * l) / 451);
    const mo = Math.floor((h + l - 7 * m + 114) / 31), da = ((h + l - 7 * m + 114) % 31) + 1;
    return Date.UTC(y, mo - 1, da);
  }
  const holCache = {};
  function nyseHolidays(y) {
    if (holCache[y]) return holCache[y];
    const s = new Set();
    const ny = new Date(Date.UTC(y, 0, 1)).getUTCDay();
    if (ny !== 6) s.add(observed(y, 1, 1)); // 토요일이면 전날(12/31) 대체 휴장 없음
    s.add(nthDow(y, 1, 1, 3)); s.add(nthDow(y, 2, 1, 3));
    s.add(new Date(easter(y) - 2 * 86400000).toISOString().slice(0, 10));
    s.add(lastDow(y, 5, 1));
    if (y >= 2022) s.add(observed(y, 6, 19));
    s.add(observed(y, 7, 4)); s.add(nthDow(y, 9, 1, 1)); s.add(nthDow(y, 11, 4, 4)); s.add(observed(y, 12, 25));
    return (holCache[y] = s);
  }
  function isHoliday(d) { return nyseHolidays(+d.slice(0, 4)).has(d); }
  function nextWeekday(d) {
    let x = addDays(d, 1);
    while ([0, 6].includes(new Date(x + 'T00:00:00Z').getUTCDay()) || isHoliday(x)) x = addDays(x, 1);
    return x;
  }

  // 지금 시각(ms) 기준으로 가격 데이터에 들어와 있어야 할 마지막 거래일.
  // 거래일 D의 종가는 D+1일 00:30 UTC(한국 09:30)까지 들어온다고 본다(예약 갱신 06:40·08:17 KST + GitHub 지연 감안).
  // 임시 휴장(국장일 등)은 모르므로 그런 날은 지연으로 잘못 알릴 수 있다.
  function expectedLastClose(nowMs) {
    let d = addDays(new Date(nowMs - 30 * 60000).toISOString().slice(0, 10), -1);
    while ([0, 6].includes(new Date(d + 'T00:00:00Z').getUTCDay()) || isHoliday(d)) d = addDays(d, -1);
    return d;
  }

  // 기록 전체를 처음부터 다시 계산한다
  function replay(tr, bars) {
    const cfg = cfgOf(tr), n = cfg.n;
    const s0 = tr.start;
    const st = { cash: +s0.cash, shares: +s0.shares || 0, avg: +s0.avg || 0, T: +s0.T || 0, mode: s0.mode === 'REVERSE' ? 'REVERSE' : 'NORMAL', revFirst: !!s0.revFirst };
    if (!st.shares) { st.avg = 0; st.T = 0; st.mode = 'NORMAL'; st.revFirst = false; }
    const recs = (tr.records || []).slice().sort((a, b) => (a.date < b.date ? -1 : 1));
    const recMap = new Map(recs.map((r) => [r.date, r]));
    const lastRec = recs.length ? recs[recs.length - 1].date : null;
    const begin = s0.begin;
    const dset = new Set();
    for (const b of bars) if (b.date >= begin && lastRec && b.date <= lastRec) dset.add(b.date);
    for (const r of recs) if (r.date >= begin) dset.add(r.date);
    const dates = [...dset].sort();
    const barMap = new Map(bars.map((b) => [b.date, b]));

    let closes = bars.filter((b) => b.date < begin).slice(-5).map((b) => b.close);
    const days = [], cycles = [];
    let cyc = null, cumRealized = 0;
    if (st.shares > 0) cyc = { no: 1, start: begin, startCapital: st.cash + st.shares * st.avg, mid: true, maxT: st.T, reverseEntries: 0, days: 0, realized: 0 };
    const warnings = [];

    for (const date of dates) {
      const b = barMap.get(date), rec = recMap.get(date);
      if (b && b.split && b.split !== 1) {
        const r = b.split;
        closes = closes.map((c) => c / r);
        if (st.shares) { st.shares = Math.floor(st.shares * r + 1e-9); st.avg /= r; }
      }
      const close = rec && rec.close > 0 ? +rec.close : b ? b.close : null;
      const prevClose = closes.length ? closes[closes.length - 1] : close;
      const tick = RU.orderTick(cfg, prevClose);
      const sma5 = closes.length ? closes.reduce((a, c) => a + c, 0) / closes.length : prevClose;
      const before = Object.assign({}, st);
      const o = RU.makeOrders(st, cfg, tick, sma5, st.cash);
      const res = applyDay(st, o, rec ? rec.fills || [] : [], close, cfg, rec ? { buy: rec.feeBuy, sell: rec.feeSell } : null);
      const adj = rec && rec.adjust;
      if (adj) {
        if (adj.cashDelta) st.cash += +adj.cashDelta;
        if (adj.shares != null && adj.shares !== '') st.shares = Math.max(0, Math.floor(+adj.shares));
        if (adj.avg != null && adj.avg !== '') st.avg = +adj.avg;
        if (adj.T != null && adj.T !== '') st.T = +adj.T;
        if (adj.mode) { st.mode = adj.mode; st.revFirst = adj.mode === 'REVERSE' ? !!adj.revFirst : false; }
        if (!st.shares) { st.avg = 0; }
        res.events.push('수동 보정');
      }
      if (res.cycleStart) cyc = { no: cycles.length + 1, start: date, startCapital: before.cash, mid: false, maxT: 1, reverseEntries: 0, days: 0, realized: 0 };
      if (res.events.some((e) => e.startsWith('리버스 진입')) && cyc) cyc.reverseEntries++;
      cumRealized += res.realized;
      let ended = null;
      if (cyc) {
        cyc.days++; cyc.realized += res.realized; cyc.maxT = Math.max(cyc.maxT, st.T);
        if (res.cycleEnd) {
          Object.assign(cyc, { end: date, endCash: st.cash, profit: st.cash - cyc.startCapital, retPct: (st.cash / cyc.startCapital - 1) * 100 });
          cycles.push(cyc); ended = cyc; cyc = null;
        }
      }
      if (st.cash < -0.5) warnings.push(`${date}: 잔금이 마이너스(${st.cash.toFixed(2)})가 됐습니다. 체결 기록을 확인하세요.`);
      if (close > 0) { closes.push(close); if (closes.length > 5) closes.shift(); }
      days.push({ date, recorded: !!rec, close, o, before, after: Object.assign({}, st), fills: res.fills, events: res.events,
        realized: res.realized, cumRealized, feeBuy: res.feeBuy, feeSell: res.feeSell, feeManual: !!(rec && ((rec.feeBuy ?? '') !== '' || (rec.feeSell ?? '') !== '')), cycleEnd: ended, cycleNo: ended ? ended.no : cyc ? cyc.no : null, note: rec ? rec.note || '' : '',
        equity: close > 0 ? st.cash + st.shares * close : null, adjust: adj || null });
    }

    // 다음에 기록할 날: 마지막 처리일 이후의 거래일(데이터에 있으면 그날, 없으면 다음 평일)
    const lastDone = dates.length ? dates[dates.length - 1] : null;
    const after = lastDone || addDays(begin, -1);
    const missing = bars.filter((b) => b.date > after && b.date >= begin).map((b) => b.date);
    const nextDate = missing.length ? missing[0] : (lastDone ? nextWeekday(lastDone) : begin);
    // 다음 거래일에 액면분할이 있으면 그 날 주문은 분할 반영 후 기준
    const nextState = Object.assign({}, st);
    let closesN = closes.slice();
    const nb = barMap.get(nextDate);
    if (nb && nb.split && nb.split !== 1) {
      closesN = closesN.map((c) => c / nb.split);
      if (nextState.shares) { nextState.shares = Math.floor(nextState.shares * nb.split + 1e-9); nextState.avg /= nb.split; }
    }
    const lastClose = closesN.length ? closesN[closesN.length - 1] : null;
    const tickN = RU.orderTick(cfg, lastClose);
    const sma5 = closesN.length ? closesN.reduce((a, c) => a + c, 0) / closesN.length : lastClose;
    const nextOrders = RU.makeOrders(nextState, cfg, tickN, sma5, nextState.cash);
    const lastBar = bars[bars.length - 1];
    const markClose = lastBar && (!lastDone || lastBar.date >= lastDone) ? lastBar.close : lastClose;
    const markDate = lastBar && (!lastDone || lastBar.date >= lastDone) ? lastBar.date : lastDone;
    return { cfg, state: Object.assign({}, st), nextState, splitNext: nb && nb.split !== 1 ? nb.split : null, days, cycles, openCycle: cyc, cumRealized, lastDone, nextDate, missing, nextOrders,
      markClose, markDate, warnings, sma5 };
  }

  // 중간 진입: 원금이 1회씩 고르게 들어갔다고 보고 T를 어림한다(T ≈ n × 매입금 / (매입금 + 현금))
  function estimateT(n, cash, shares, avg) {
    const inv = shares * avg;
    if (!(inv > 0)) return 0;
    return n * inv / (inv + Math.max(0, cash));
  }

  root.MubaeTracker = { ROLES, cfgOf, dayFee, orderRows, autoJudge, applyDay, replay, estimateT, nextWeekday, addDays, isHoliday, nyseHolidays, expectedLastClose };
})(typeof window !== 'undefined' ? window : globalThis);
