/* 무한매수법 V4.0 규칙(브라우저용 원본). mubae/rules.py를 그대로 옮긴 것이며 확정된 해석도 그 머리말과 같다.
 * 주문표 문장·백테스트 통계·CSV 읽기(engine.js), 기록장 화면·재생(tracker-core.js) 같은 표시·운영 코드는 여기 두지 않는다.
 * 이 파일은 방법론 해석이 바뀔 때만 고치고, 고치면 rules.py도 같게 고친 뒤 모든 일치 테스트를 다시 돌린다. */
(function (root) {
  'use strict';
  const DEFAULT_TARGET = { TQQQ: 15, SOXL: 20 };
  const NORMAL = 'NORMAL', REVERSE = 'REVERSE';

  function targetPct(cfg) {
    if (cfg.target != null && cfg.target !== '' && !isNaN(cfg.target)) return +cfg.target;
    return DEFAULT_TARGET[String(cfg.ticker).toUpperCase()] ?? 15;
  }
  function starPct(cfg, T) { const t = targetPct(cfg); return t - t / (cfg.n / 2) * T; }
  // 증권사 정산 방식 수수료: 합계 × 수수료율 센트 미만 버림 + (매도) 합계 × 제세금율 센트 미만 올림
  function dayFee(gross, side, rate, sec) {
    if (!(gross > 0)) return 0;
    const baseC = Math.floor(gross * rate * 100 + 1e-7);
    const taxC = side === 'sell' && sec > 0 ? Math.ceil(gross * sec * 100 - 1e-7) : 0;
    return (baseC + taxC) / 100;
  }
  // 센트 미만 내림(부동소수 오차 보정 포함)
  function floorCent(x) { return Math.floor(x * 100 + 1e-7) / 100; }
  // 추가 1주 LOC(사다리) k번째 주문 가격. 판정은 '종가 <= tierAmt/(tierBase+k)'이고 종가는 센트 단위라
  // 센트 내림 가격이 판정과 정확히 같다(반올림하면 판정보다 비싼 가격에 1주가 더 체결될 수 있다).
  function tierPrice(o, k) { return floorCent(o.tierAmt / (o.tierBase + k)); }
  function rnd(x, tick) { return tick > 0 ? Math.round(x * 100) / 100 : Math.round(x * 10000) / 10000; }
  // 매수점 = 별지점 - tick. 전일 종가가 tickExemptBelow(기본 $2) 미만이면 0
  function orderTick(cfg, prevClose) {
    const tick = cfg.tick ?? 0.01, below = cfg.tickExemptBelow ?? 2.0;
    return prevClose >= below ? tick : 0;
  }

  function makeOrders(st, cfg, tick, sma5, capital) {
    const n = cfg.n, half = n / 2, tgt = targetPct(cfg);
    if (st.shares === 0) {
      const amt = capital / n;
      return { kind: 'FIRST', amt, buys: [], tierAmt: amt, tierBase: 0, locSells: [], mocSell: 0, limitSell: null };
    }
    if (st.mode === NORMAL) {
      const P = starPct(cfg, st.T);
      const star = rnd(st.avg * (1 + P / 100), tick);
      const pA = Math.max(star - tick, 0.0001);
      if (st.T <= n - 1 && st.cash < pA * (1 + (cfg.feeRate || 0))) {
        // 잔금으로 본주문 1주도 못 넣음 → 그날 리버스 진입(applyDay가 모드를 바꾼다)
        return { kind: 'REV_FIRST', amt: 0, buys: [], tierAmt: 0, tierBase: 0, locSells: [], mocSell: Math.max(1, Math.floor(st.shares / half)), limitSell: null };
      }
      const amt = st.cash / Math.max(n - st.T, 1e-9);
      const q4 = Math.floor(st.shares / 4);
      const o = { kind: st.T < half ? 'FRONT' : 'BACK', amt, starPct: P, star, buys: [], tierAmt: amt, tierBase: 0,
        locSells: [[star, q4, '쿼터매도']], mocSell: 0, limitSell: [rnd(st.avg * (1 + tgt / 100), tick), st.shares - q4] };
      if (st.T < half) {
        const qA = Math.floor(amt * 0.5 / pA);
        const pB = rnd(st.avg, tick);
        const qB = Math.max(0, Math.floor(amt / pB) - qA);
        o.buys = [[pA, qA, 0.5, '별지점'], [pB, qB, 0.5, '평단']];
        o.tierBase = qA + qB;
      } else {
        const qA = Math.floor(amt / pA);
        o.buys = [[pA, qA, 1.0, '별지점']];
        o.tierBase = qA;
      }
      return o;
    }
    const qSell = Math.floor(st.shares / half);
    const qMoc = Math.max(1, qSell); // MOC 매도는 최소 1주(보유 < n/2이어도 멈추지 않게)
    if (st.revFirst) return { kind: 'REV_FIRST', amt: 0, buys: [], tierAmt: 0, tierBase: 0, locSells: [], mocSell: qMoc, limitSell: null };
    const star = rnd(sma5, tick);
    const amt = st.cash / 4;
    const pB = Math.max(star - tick, 0.0001);
    const qB = Math.floor(amt / pB);
    if (qB <= 0) return { kind: 'REV_EXHAUST', amt, star, buys: [], tierAmt: 0, tierBase: 0, locSells: [], mocSell: qMoc, limitSell: null };
    return { kind: 'REV', amt, star, buys: [[pB, qB, null, '별지점']], tierAmt: amt, tierBase: qB,
      locSells: [[star, qSell, '별지점 매도']], mocSell: 0, limitSell: null };
  }

  // ---- 하루 처리: 어제 상태 + 오늘 주문표 + 오늘 체결 → 오늘 상태 (rules.py judge_fills / apply_day) ----
  const BUY_ROLES = ['first', 'starBuy', 'avgBuy', 'tierBuy', 'revBuy', 'manualBuy'];
  const SELL_ROLES = ['limitSell', 'mocSell', 'quarterSell', 'revSell', 'manualSell']; // 처리 순서(매도 먼저)
  const MANUAL_ROLES = ['manualBuy', 'manualSell'];
  const ALLOWED_ROLES = {
    FIRST: ['first'], FRONT: ['starBuy', 'avgBuy', 'tierBuy', 'quarterSell', 'limitSell'],
    BACK: ['starBuy', 'tierBuy', 'quarterSell', 'limitSell'], REV_FIRST: ['mocSell'], REV_EXHAUST: ['mocSell'],
    REV: ['revBuy', 'tierBuy', 'revSell'],
  };
  const SELL_EVENT = { limitSell: '지정가매도', mocSell: 'MOC매도', quarterSell: 'LOC매도(쿼터매도)', revSell: 'LOC매도(별지점 매도)', manualSell: '기타매도' };

  // 종가·고가로 그날 체결을 가정한다. 상태는 바꾸지 않는다. high가 없으면 지정가 매도 판정 안 함.
  // 잔금 한도로 0주가 된 주문도 목록에 남긴다(0주는 T 증가분에 넣지 않는다).
  function judgeFills(st, o, cfg, close, high) {
    const C = close, fills = [];
    let shares = st.shares, cash = st.cash;
    if (o.limitSell && o.limitSell[1] > 0 && high != null && high >= o.limitSell[0]) {
      const p = o.limitSell[0], q = Math.min(o.limitSell[1], shares);
      fills.push({ role: 'limitSell', qty: q, price: p }); shares -= q; cash += q * p;
    }
    if (o.mocSell > 0 && shares > 0) {
      const q = Math.min(o.mocSell, shares);
      fills.push({ role: 'mocSell', qty: q, price: C }); shares -= q; cash += q * C;
    }
    let soldLoc = false;
    for (const [p, q0] of o.locSells) {
      if (q0 > 0 && shares > 0 && C >= p) {
        const q = Math.min(q0, shares);
        fills.push({ role: o.kind === 'REV' ? 'revSell' : 'quarterSell', qty: q, price: C }); shares -= q; cash += q * C; soldLoc = true;
      }
    }
    if (soldLoc || o.kind === 'REV_FIRST' || o.kind === 'REV_EXHAUST') return fills;
    const buys = [];
    o.buys.forEach(([p, q], k) => {
      if (q > 0 && C <= p) buys.push({ role: o.kind === 'REV' ? 'revBuy' : k === 0 ? 'starBuy' : 'avgBuy', qty: q, price: C });
    });
    if (o.tierAmt > 0 && C <= o.tierAmt / (o.tierBase + 1)) {
      buys.push({ role: o.kind === 'FIRST' ? 'first' : 'tierBuy', qty: Math.floor(o.tierAmt / C) - o.tierBase, price: C });
    }
    const total = buys.reduce((a, f) => a + f.qty, 0);
    const affordable = C > 0 ? Math.floor(cash / (C * (1 + (cfg.feeRate || 0)))) : 0;
    let room = Math.max(0, Math.min(total, affordable));
    for (const f of buys) { f.qty = Math.min(f.qty, room); room -= f.qty; } // 잔금이 모자라면 뒤쪽 주문부터 줄인다
    return fills.concat(buys);
  }

  const given = (v) => v != null && v !== '' && !isNaN(v);

  // 그날 체결(fills: [{role, qty, price}])을 상태(st)에 반영하고 T·모드·사이클 종료를 갱신한다.
  // opts.feeOverride = { buy, sell }(비우면 계산값), opts.strict(기본 true): rules.py apply_day의 strict와 같다.
  function applyDay(st, o, cfg, fills, close, opts) {
    const n = cfg.n, tgt = targetPct(cfg);
    const strict = !opts || opts.strict !== false;
    if (strict) {
      const allowed = ALLOWED_ROLES[o.kind];
      for (const f of fills) {
        if (!allowed.includes(f.role) && !MANUAL_ROLES.includes(f.role)) throw new Error(`${o.kind} 주문표에 없는 체결 역할: ${f.role}`);
        if (f.qty < 0 || (f.qty > 0 && !(f.price > 0))) throw new Error(`잘못된 체결: ${JSON.stringify(f)}`);
      }
    } else {
      fills = fills.filter((f) => (BUY_ROLES.includes(f.role) || SELL_ROLES.includes(f.role)) && f.qty > 0)
        .map((f) => ({ role: f.role, qty: +f.qty, price: +f.price }));
    }
    const events = [], applied = [];
    let realized = 0, grossBuy = 0, grossSell = 0;
    let soldLimit = false, soldLoc = false, soldMoc = false, soldAny = false;

    // 1) 매도 먼저(지정가 → MOC → LOC → 기타)
    const sells = fills.filter((f) => SELL_ROLES.includes(f.role))
      .sort((a, b) => SELL_ROLES.indexOf(a.role) - SELL_ROLES.indexOf(b.role));
    for (const f of sells) {
      if (f.qty <= 0) continue;
      let q = f.qty;
      const p = f.price;
      if (q > st.shares) {
        if (strict) throw new Error(`보유(${st.shares}주)보다 많은 매도: ${JSON.stringify(f)}`);
        q = st.shares;
        if (q <= 0) continue;
      }
      const gross = q * p;
      st.cash += gross;
      grossSell += gross;
      realized += q * (p - st.avg);
      st.shares -= q;
      if (st.shares === 0) st.avg = 0;
      soldAny = true;
      if (f.role === 'limitSell') soldLimit = true;
      if (f.role === 'mocSell') soldMoc = true;
      if (f.role === 'quarterSell' || f.role === 'revSell') soldLoc = true;
      events.push(`${SELL_EVENT[f.role]} ${q}@${p.toFixed(2)}`);
      applied.push(q === f.qty ? f : { role: f.role, qty: q, price: p });
    }

    // 2) 매수: 전략 매수는 가격별로 묶어 한 번에, 기타 매수는 그다음
    let bought = 0, tInc = 0;
    const groups = new Map(), manualBuys = [];
    for (const f of fills) {
      if (!BUY_ROLES.includes(f.role)) continue;
      if (f.role === 'manualBuy') { if (f.qty > 0) manualBuys.push(f); continue; }
      if (!(f.qty > 0)) continue;
      if (f.role === 'starBuy') tInc += o.kind === 'FRONT' ? 0.5 : 1.0;
      else if (f.role === 'avgBuy') tInc += 0.5;
      groups.set(f.price, (groups.get(f.price) || 0) + f.qty); applied.push(f);
    }
    for (const [p, q] of [...groups.entries()].concat(manualBuys.map((f) => [f.price, f.qty]))) {
      const cost = q * p;
      st.avg = (st.avg * st.shares + cost) / (st.shares + q);
      st.shares += q;
      st.cash -= cost; // 수수료는 그날 합계로 따로 뺀다
      grossBuy += cost;
    }
    for (const [p, q] of groups.entries()) { bought += q; events.push(`LOC매수 ${q}@${p.toFixed(2)}`); }
    for (const f of manualBuys) { events.push(`기타매수 ${f.qty}@${f.price.toFixed(2)}`); applied.push(f); }

    // 3) 그날 매수·매도별 합계로 수수료 정산(평단 제외, 잔금·실현손익에 반영)
    const ov = (opts && opts.feeOverride) || {};
    const feeBuy = given(ov.buy) ? +ov.buy : dayFee(grossBuy, 'buy', cfg.feeRate || 0, cfg.secRate || 0);
    const feeSell = given(ov.sell) ? +ov.sell : dayFee(grossSell, 'sell', cfg.feeRate || 0, cfg.secRate || 0);
    st.cash -= feeBuy + feeSell;
    realized -= feeBuy + feeSell;

    // 4) T 갱신
    let cycleStart = false, cashEntry = false;
    if (o.kind === 'FIRST') {
      if (bought > 0) { st.T = 1; st.mode = NORMAL; cycleStart = true; }
    } else if (o.kind === 'FRONT' || o.kind === 'BACK') {
      if (bought > 0 && tInc === 0) tInc = 1; // 본 주문 수량이 0이고 추가 1주만 체결된 경우
      if (soldLimit) st.T = st.T * 0.25 + tInc;
      else if (soldLoc) st.T = st.T * 0.75 + tInc;
      else st.T += tInc;
    } else {
      if (soldMoc || soldLoc) st.T *= (1 - 2 / n);
      if (bought > 0) st.T += (n - st.T) * 0.25;
      if (o.kind === 'REV_FIRST') {
        st.revFirst = false;
        if (st.mode === NORMAL) { // 잔금 부족 리버스 진입(makeOrders가 일반모드에서 REV_FIRST를 낸 날)
          st.mode = REVERSE; cashEntry = true; events.push('리버스 진입(잔금 부족)');
        }
      }
    }

    // 5) 모드 전환 / 사이클 종료
    let cycleEnd = false, reverseEntry = cashEntry, blockedExit = false, reverseExit = false;
    if (st.shares === 0 && o.kind !== 'FIRST' && soldAny) {
      cycleEnd = true; reverseEntry = false;
      st.T = 0; st.mode = NORMAL; st.revFirst = false;
      events.push('사이클 종료');
    } else if (st.shares > 0 && close != null && close > 0) {
      if (st.mode === NORMAL && st.T > n - 1) {
        st.mode = REVERSE; st.revFirst = true; reverseEntry = true; events.push('리버스 진입');
      } else if (st.mode === REVERSE && close > st.avg * (1 - tgt / 100)) {
        if (st.T > n - 1) { blockedExit = true; events.push('리버스 종료조건 충족했으나 T>n-1로 유지'); }
        else { st.mode = NORMAL; reverseExit = true; events.push('리버스 종료→일반모드'); }
      }
    }
    return { fills: applied, events, realized, feeBuy, feeSell, bought, soldLimit, soldLoc, soldMoc,
      cycleStart, cycleEnd, reverseEntry, blockedExit, reverseExit, grossBuy, grossSell };
  }

  root.MubaeRules = { DEFAULT_TARGET, NORMAL, REVERSE, BUY_ROLES, SELL_ROLES, MANUAL_ROLES, ALLOWED_ROLES,
    targetPct, starPct, dayFee, floorCent, tierPrice, orderTick, makeOrders, judgeFills, applyDay };
})(typeof window !== 'undefined' ? window : globalThis);
