# 무매 V4 백테스터

라오어 님의 무한매수법 V4.0 규칙으로 TQQQ·SOXL 일봉 백테스트를 돌리는 웹 페이지와 Python 도구입니다.
규칙 자체는 원문([일반모드](https://cafe.naver.com/infinitebuying/79263), [소진후 리버스모드](https://cafe.naver.com/infinitebuying/79264))을 참고하세요.

과거 데이터로 계산한 참고용 결과이며 투자 권유가 아닙니다.

## 웹 페이지 (`app/`)

- `app/index.html`: 화면. 종목·분할수·목표수익률·기간·원금을 넣으면 기간 수익률, MDD, 사이클 종료 시점, 다음 거래일 주문표를 보여줍니다.
  종목 단순 보유·QQQ 단순 보유와 평가금·낙폭을 비교하고, 사이클을 누르면 날짜별 체결 내역과 T·평단·별지점 흐름을 볼 수 있습니다.
- `app/tracker.html`: 실제 매매 기록장. 체결을 날짜별로 기록하면 T·평단·잔금·모드와 다음 거래일 주문표를 계산하고,
  평가금 추이·사이클 기록·규칙과 다르게 체결된 날·같은 조건 백테스트와의 비교를 보여줍니다. 보유 주식과 현금으로 중간 진입할 수 있습니다.
  수수료는 증권사 방식으로 그날 매수·매도 합계에 요율을 곱해(수수료 센트 미만 버림, 매도 제세금 올림) 잔금에만 반영하고 평단에는 넣지 않습니다. 날짜별로 실제 수수료를 직접 넣을 수도 있습니다.
  **기록은 사용하는 브라우저(localStorage)에만 저장되고 서버로 전송되지 않습니다.** 기기를 옮기거나 보관하려면 백업 파일(JSON)을 저장·불러오세요.
  PC의 크롬·엣지에서는 **파일 동기화**로 원드라이브·구글 드라이브 같은 동기화 폴더의 JSON 파일 하나에 자동 저장하고, 다른 PC에서 같은 파일을 연결해 기록을 합칠 수 있습니다.
- `app/tracker-sync.js`: 파일 동기화. 마지막으로 맞춘 상태를 기준으로 무매 설정·날짜별 기록 단위 3방향 병합을 하고, 양쪽이 같은 항목을 다르게 고친 경우만 어느 쪽을 쓸지 묻습니다. 병합 규칙은 `test_sync.html`로 검증합니다.
- `app/rules.js`: 무매 규칙(브라우저용). `mubae/rules.py`를 그대로 옮긴 것으로 주문 계산·체결 판정·체결 반영(T·리버스·사이클 종료)만 들어 있습니다.
- `app/tracker-core.js`: 기록장 화면용 계산부. 주문 계산과 체결 반영은 `rules.js`를 그대로 쓰고, 화면용 손익·이벤트 문장과 재생 순서만 맡습니다.
  엔진이 가정한 체결을 그대로 기록하면 엔진과 같은 결과가 나오는지 `python test_tracker_js.py`(리버스·리버스 중 소진 포함)와 `test_tracker.html`(저장소 루트에서 `python -m http.server` 후 브라우저로 열기)로 검증합니다.
- `app/engine.js`: 백테스트 반복·통계·주문표 문장(브라우저용). `mubae/engine.py`와 같은 결과를 내는지 `python test_js_engine.py`로 검증합니다.
- `app/data/*.csv`: 가격 데이터. GitHub Actions(`.github/workflows/update-and-deploy.yml`)가 평일 매일 오전 6시 40분과 8시 17분(한국시간, 두 번째는 다시 받아 확정값으로 덮어쓰기)에
  `scripts/fetch_prices.py`로 Yahoo Finance 일봉을 받아 새로 만들고 GitHub Pages에 배포합니다.
  저장소에 커밋된 CSV는 받기에 실패했을 때 쓰는 비상용 사본입니다.

## Python 도구

```powershell
python test_rules.py                                              # 규칙 검증(방법론 예시 숫자)
python check_rules.py                                             # 규칙 파일 지문 = RULES_SHA256
python test_golden.py                                             # 대표 설정 24개 결과 = GOLDEN_SHA256
python test_js_engine.py                                          # JS = Python (헤드리스 Edge/Chrome)
python test_tracker_js.py                                         # 기록장 계산부 = 엔진
python backtest.py --ticker TQQQ --n 20 --start 2020-01-01 --end 2023-12-31
python sweep.py --horizon 3                                       # 종목 x 분할 x 시작월 스윕
python replay_tracker.py 기록장백업.json                           # 기록장 실제 체결을 엔진으로 재계산해 기록장 값과 날마다 대조(가격은 사이트 배포본)
```

### 규칙과 나머지의 분리

계산 규칙은 `mubae/rules.py`(Python)와 `app/rules.js`(브라우저)에만 있습니다. 하루 처리는 `make_orders`(주문표) → `judge_fills`(가격으로 체결 가정) → `apply_day`(체결 반영·T·모드·사이클 종료)입니다.
`apply_day`는 가정한 체결과 실제 체결을 똑같이 받으므로 백테스트(`run`), 기록장, `replay_tracker.py`가 같은 규칙을 씁니다.
주문표 문장, 백테스트 통계, 화면 코드는 규칙 파일 밖(`engine.py`/`engine.js`, `tracker-core.js`)에 있어 고쳐도 규칙은 바뀌지 않습니다.

- 규칙 파일은 방법론 해석이 바뀔 때만 고칩니다. 지문이 `RULES_SHA256`에 기록되어 있고, GitHub Actions가 매번 `check_rules.py`로 확인합니다.
- push 때마다 Actions가 규칙 예시(`test_rules.py`), 기준 결과(`test_golden.py`), JS·Python 일치, 기록장 일치를 모두 확인하고, 하나라도 실패하면 배포하지 않습니다.

## 백테스트 가정

| 항목 | 처리 |
|---|---|
| 가격 | Yahoo Finance 일봉을 액면분할 복원한 실제 당시 가격. 배당 미반영 |
| 추가 LOC 매수 | 개수 제한 없이 건 것으로 계산. 큰수 매수 미반영 |
| 지정가 매도 | 당일 고가 >= 목표가이면 목표가 체결(갭 상승도 목표가 체결로 가정) |
| 매수점 -0.01 | 전일 종가 $2 미만이면 적용하지 않음 |
| 리버스 종료 | 종료 조건을 만족해도 소진 상태(T > 분할수-1)이면 리버스 유지 |
| 20·40 이외 분할수 | 20·40분할 공식을 분할수에 비례해 일반화 |
| 사이클 종료 후 | 다음 거래일 재시작. 복리(기본) 또는 단리(원금 초과분 인출, 평가금에는 포함) |
| 수수료 | 그날 매수·매도별 체결금액 합계 x 수수료율(센트 미만 버림), 매도는 제세금율(센트 미만 올림) 추가. 평단 제외, 잔금·실현손익에 반영 |
| 수익률·MDD | 일별 평가금(현금 + 보유수량 x 종가) 기준, 미실현 손익 포함 |
