"""JS 시험용: 헤드리스 브라우저(윈도 Edge, 리눅스·GitHub Actions의 Chrome/Chromium)로 페이지를 열어
<pre id="out">의 글자를 돌려준다. 브라우저 경로는 환경변수 MUMAE_BROWSER로 바꿀 수 있다."""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "msedge", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
]


def find_browser() -> str | None:
    for c in [os.environ.get("MUMAE_BROWSER")] + _CANDIDATES:
        if not c:
            continue
        p = c if Path(c).is_file() else shutil.which(c)
        if p:
            return p
    return None


def run_page(page: str, timeout: int = 300) -> str:
    """page(HTML 전체)를 열고 <pre id="out"> 내용을 돌려준다. 브라우저가 없으면 RuntimeError."""
    exe = find_browser()
    if exe is None:
        raise RuntimeError("헤드리스 브라우저(Edge/Chrome)를 찾지 못했습니다. MUMAE_BROWSER로 경로를 지정하세요.")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.html"
        p.write_text(page, encoding="utf-8")
        args = [exe, "--headless", "--disable-gpu", f"--user-data-dir={Path(td) / 'prof'}"]
        if os.name != "nt":
            args.append("--no-sandbox")  # GitHub Actions 우분투에서 Chrome 샌드박스가 막히는 경우 대비
        out = subprocess.run(args + ["--dump-dom", p.as_uri()], capture_output=True, text=True, encoding="utf-8",
                             timeout=timeout).stdout
    m = re.search(r'<pre id="out">(.*?)</pre>', out, re.S)
    return html.unescape(m.group(1)) if m else out[:500]
