"""규칙 파일(mubae/rules.py, app/rules.js)이 기록된 지문(RULES_SHA256)과 같은지 확인한다.

규칙 파일은 방법론 해석이 바뀔 때만 고친다. 고쳤다면 모든 일치 테스트를 통과시킨 뒤
`python check_rules.py --update`로 지문을 새로 쓰고, 그 커밋 메시지에 무엇을 왜 바꿨는지 남긴다.
봇·폭락장 저장소는 이 지문으로 같은 규칙인지 확인한다(줄바꿈 CRLF/LF 차이는 무시).
실행: python check_rules.py   (다르면 종료 코드 1)
"""
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ["mubae/rules.py", "app/rules.js"]
LOCK = ROOT / "RULES_SHA256"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def main() -> int:
    now = {f: digest(ROOT / f) for f in FILES}
    if "--update" in sys.argv:
        LOCK.write_text("".join(f"{h}  {f}\n" for f, h in now.items()), encoding="utf-8", newline="\n")
        print("지문을 새로 썼습니다:")
        for f, h in now.items():
            print(f"  {h[:16]}  {f}")
        return 0
    want = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        if line.strip():
            h, f = line.split(maxsplit=1)
            want[f] = h
    bad = 0
    for f in FILES:
        ok = want.get(f) == now[f]
        bad += not ok
        print(("같음  " if ok else "다름  ") + f"{f}  {now[f][:16]}" + ("" if ok else f" (기록 {want.get(f, '없음')[:16]})"))
    if bad:
        print("\n규칙 파일이 기록된 지문과 다릅니다. 의도한 규칙 변경이면 테스트 통과 후 --update, 아니면 되돌리세요.")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
