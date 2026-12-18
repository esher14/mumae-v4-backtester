"""웹 백테스터(app/)용 가격 데이터 갱신. GitHub Actions가 매일 실행한다.

Yahoo Finance 일봉을 받아 액면분할을 복원한 실제 당시 가격으로 app/data/<티커>.csv 를 다시 쓰고,
app/data/meta.json 에 갱신 시각과 종목별 마지막 거래일을 남긴다.
받기에 실패한 종목은 기존 파일을 그대로 둔다(저장소에 커밋된 파일이 비상용 사본).

후퇴 방지: Yahoo가 이미 있던 날을 잠시 빼고 주는 일이 있다(2026-12-16, 12/15 종가가 약 13시간 빠짐.
값이 빈 날은 data.py가 건너뛴다). 그래서 지금 배포된 CSV와 비교해, 배포본에 있던 날이 새 데이터에
하나라도 없으면 배포본을 그대로 다시 배포하고 경고를 남긴다(가격이 옛 날짜로 돌아가지 않게).
"""
import json
import shutil
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mubae import data  # noqa: E402

TICKERS = ["TQQQ", "SOXL", "QQQ", "SOXX"]  # QQQ·SOXX는 기초지수 단순 보유 비교용
OUT = ROOT / "app" / "data"
DEPLOYED = "https://esher14.github.io/mumae-v4-backtester/data/"


def fetch_deployed(ticker: str) -> str | None:
    """지금 배포된 CSV 원문. 못 받으면(첫 배포·네트워크 오류) None."""
    try:
        req = urllib.request.Request(DEPLOYED + f"{ticker}.csv", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8")  # 줄바꿈은 그대로 둔다
    except Exception as e:
        print(f"::warning::{ticker} 배포본 확인 실패(후퇴 방지 없이 진행): {e}")
        return None


def csv_dates(text: str) -> list[str]:
    lines = text.strip().splitlines()
    return [ln.split(",", 1)[0] for ln in lines[1:] if ln.strip()]


def missing_dates(new_dates: list[str], old_dates: list[str]) -> list[str]:
    """배포본에는 있는데 새 데이터에는 없는 날(오래된 순)."""
    have = set(new_dates)
    return [d for d in old_dates if d not in have]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    meta_path = OUT / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    meta.setdefault("last_date", {})
    failed = []
    for t in TICKERS:
        try:
            bars = data.load(t, refresh=True)
            if len(bars) < 1000:
                raise ValueError(f"데이터가 너무 적습니다({len(bars)}행)")
        except Exception as e:  # 실패해도 기존 파일로 배포는 계속한다
            failed.append(t)
            print(f"::warning::{t} 갱신 실패, 기존 파일 유지: {e}")
            continue
        print(f"{t}: {len(bars)}행, {bars[0].date} ~ {bars[-1].date}")
        old = fetch_deployed(t)
        lost = missing_dates([b.date for b in bars], csv_dates(old)) if old else []
        if lost:
            failed.append(t)
            shown = ", ".join(lost[-5:]) + (f" 외 {len(lost) - 5}일" if len(lost) > 5 else "")
            print(f"::warning::{t} 새 데이터에 배포본의 날이 빠짐({shown}), 배포본 유지")
            (OUT / f"{t}.csv").write_bytes(old.encode("utf-8"))  # 원문 그대로
            meta["last_date"][t] = csv_dates(old)[-1]
            continue
        shutil.copyfile(data.DATA_DIR / f"{t}.csv", OUT / f"{t}.csv")
        meta["last_date"][t] = bars[-1].date
    kst = datetime.now(timezone.utc) + timedelta(hours=9)
    meta["updated_at"] = kst.strftime("%Y-%m-%d %H:%M KST")
    meta["failed"] = failed
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
