"""기준 결과 비교: 대표 설정 24개의 백테스트 결과 지문이 기록된 값(GOLDEN_SHA256)과 같은지 확인한다.

규칙(rules.py)이든 백테스트 반복(engine.py run)이든 계산이 조금이라도 바뀌면 실패한다.
가격은 저장소 app/data(고정 사본)를 쓰므로 어디서 돌려도 같다. app/data를 바꾸거나 계산을 의도적으로 바꿨다면,
다른 테스트를 모두 통과시킨 뒤 사용자 승인을 받고 `python test_golden.py --update`로 새로 쓴다.
비교 대상: 날마다 주문 종류·보유·평단·잔금·T·모드·이벤트, 사이클 목록, 통계(거듭제곱을 쓰는 CAGR 제외), 다음 주문표.
실행: python test_golden.py   (다르면 종료 코드 1)
"""
import dataclasses
import hashlib
import json
import sys
from pathlib import Path

from mubae.engine import run  # 백테스트 반복(규칙 밖)
from mubae.rules import Config
from replay_tracker import load_bars

ROOT = Path(__file__).resolve().parent
LOCK = ROOT / "GOLDEN_SHA256"


def cases():
    out = []
    for t in ("TQQQ", "SOXL"):
        for n in (20, 40):
            for start, end in (("2011-01-03", None), ("2018-10-01", "2020-12-31"), ("2021-11-15", None)):
                for comp, fee, sec, tgt in ((True, 0.0, 0.0, None), (False, 0.0007, 0.0000206, 12)):
                    out.append(Config(ticker=t, n=n, target=tgt, principal=10000, start=start, end=end,
                                      compound=comp, fee_rate=fee, sec_rate=sec))
    return out


def label(c: Config) -> str:
    return f"{c.ticker} {c.n:g}분할 목표{c.target} {c.start}~{c.end or '끝'} {'복리' if c.compound else '단리'} 수수료{c.fee_rate}"


def fingerprint(c: Config, bars) -> str:
    r = run(c, bars)
    stats = {k: v for k, v in r.stats.items() if k != "cagr_pct"}
    daily = [[d["date"], d["order_kind"], d["shares"], d["avg"], d["cash"], d["T"], d["mode"], d["events"]] for d in r.daily]
    blob = json.dumps([stats, r.cycles, daily, dataclasses.asdict(r.next_orders), dataclasses.asdict(r.next_state)],
                      ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def main() -> int:
    bars = {t: load_bars(t) for t in ("TQQQ", "SOXL")}
    now = {label(c): fingerprint(c, bars[c.ticker]) for c in cases()}
    if "--update" in sys.argv:
        LOCK.write_text("".join(f"{h}  {k}\n" for k, h in now.items()), encoding="utf-8", newline="\n")
        print(f"기준 결과 {len(now)}개를 새로 썼습니다.")
        return 0
    want = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        if line.strip():
            h, k = line.split(maxsplit=1)
            want[k] = h
    bad = [k for k in now if want.get(k) != now[k]] + [k for k in want if k not in now]
    for k in bad:
        print("다름 ", k)
    print(f"\n전체 결과: 기준 결과 {len(now)}개", "모두 같음" if not bad else f"중 {len(bad)}개 다름")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
