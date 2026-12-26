# Daily Bot

**신호·무거래 조사:** [무거래 원인과 보정 실행 방법](docs/NO_TRADE_DIAGNOSIS_20261128.md).
**Codex 협업:** [사용자 작업 맥락](../docs/USER_WORKING_CONTEXT.md)과 루트 [AGENTS.md](../AGENTS.md)를 따른다.

**현재 실행 과정:** [데일리봇 현재 동작 과정](docs/CURRENT_OPERATION_FLOW.md) — 2026-11-20 기준 코드·설정 대조. 실행 모드, 시간표, 주문·손절, 재시작, trace 기록과 백테스트 차이를 확인한다.

현재 전략을 빠르게 이해하기 위한 입구 문서다. **실제 동작의 진실원천은 코드와 설정**이며, 우선순위는 다음과 같다.

1. `Daily_bot/config/settings.yaml`
2. `Daily_bot/session_slot_runner.py`
3. `Daily_bot/main.py`
4. `Daily_bot/risk/stop_loss.py`
5. `Daily_bot/backtest/replay_refill_threshold.py`

과거 실험 기록은 `Diary.md`, `memo.txt`에 남아 있으며 현재 활성 전략과 혼동하지 않는다.

## 현재 전략 한 줄 요약

KOSPI와 KOSDAQ 전체에서 유동성이 충분한 종목을 대상으로 20호가 잔량에서 단기 균형가격을 추정하고, **최초 진입은 기대수익률 0.71% 이상**, **익절로 반환된 슬롯의 재진입은 0.90% 이상**일 때만 매수한다. 슬롯은 당일 시작자본에 따라 계산되고, 익절 슬롯은 11:30 전까지 재사용할 수 있지만 dynamic stop이 발생한 슬롯은 그 거래일 동안 폐쇄된다.

## 현재 활성 운영값

- 시장: `KOSPI + KOSDAQ`
- 종목 선별: 09:05(KST) 키움 당일 현재가 × 상장주식수 및 당일 누적 거래대금으로 1회 스냅샷 (신규 매수 시작 09:30 유지)
- 시가총액 하한: `2,500억 원`
- 거래대금 하한: `30억 원`
- 스캔 주기: `60초`
- 신규매수 시간: `09:30 ~ 11:30`
- 장 시작 전 이월 포지션 정리: `09:10`
- 강제청산: `15:15`
- 체결/계좌 재정합: `15:20`
- 종료: `15:25`
- 최초/미사용 슬롯 기대수익률 기준: `0.71%`
- 익절 반환 슬롯 재진입 기준: `0.90%`
- `top_ratio = 1.0`: 랭킹 비율 컷 사실상 비활성
- fallback: 비활성
- 전일 등락률 필터: 비활성
- 스프레드 필터: 비활성
- 직전 스캔 급등 필터: 비활성
- 매도호가 깊이 제한: 비활성
- 스캔당 신규매수 상한: `3종목`
- 슬롯 수: 당일 시작자본 기준, 최소 `3`, 최대 `10`
- 슬롯 계산 단위: `500만 원`
- 총 보유 하드 상한: `10종목`
- 고정 장중 손절: 비활성
- dynamic expected-return stop: 기본 `-0.1%` 이하가 `3회 연속`
- 일손실 제한: `10%`

## 09:05 종목 선별 및 재현

- 기존 PC 실행 스케줄(장 시작 전 프로세스 시작)은 유지한다. 09:05:00~09:05:59 사이 선별을 시작하고 09:10 전에 완료해야 한다. 키움 `ka10099` 상장주식수와 `ka10032` KRX 당일 거래대금 순위의 현재가/누적 거래대금(백만원 → 원)을 사용한다. 순차 API 호출이므로 전 종목의 원자적인 동일 시각 스냅샷은 아니다.
- 시총 2,500억원 및 거래대금 30억원 기준, 매수/매도/손절/슬롯 정책은 유지한다. 선별된 목록을 당일 고정하고 실제 매수 판단에는 기존처럼 새 호가를 사용한다. 실제 전일 종가는 전일 등락률 필드에만 사용하며 선별 가격으로 대체하지 않는다.
- 완성된 목록과 선별 시작/완료 시각은 기존 시장 trace DB/CSV에 `opening_universe` phase로 한 번 기록한다. 재시작 시 해당 기록만 재사용한다. 조회 실패, 장 시작 지연, 스캔 누락 또는 미지원 브로커에서는 전일 목록으로 돌아가지 않고 신규매수를 차단한다. 기존 보유분 관리/청산은 유지한다. 키움 기본 실행이 대상이며 토스의 동등한 시장 전체 실시간 제공 계약은 아직 구현하지 않았다.
- 표준 백테스트는 같은 기록을 사용한다. 기존 과거 trace에 09:05 전체 시장 선별 기록이 없으면 백테스트에 한해 이전 종목 선별 방식으로 기록된 후보를 대체 사용하며 날짜별 경고를 출력한다. 정확한 09:05 결과는 아니다. `allow_legacy_fallback: false`로 엄격 검증하거나 `--legacy-universe`로 전 구간 과거 전략을 명시적으로 재현할 수 있다. 가상자료는 실제 모의 체결금액을 누적하고 고정된 가상 상장주식수(초기 시총 약 1조원)를 사용한다. 09:05 분에 관측값이 없는 저해상도 자료는 새 기준 검증에 사용할 수 없다.

## 호가 기반 예상가

전략의 핵심 신호는 차트 지표가 아니라 20호가 잔량이다.

- 현재가에 가까운 호가잔량은 크게 반영한다.
- 멀어질수록 선형으로 가중치를 낮춘다.
- 매수/매도 양쪽 모두 `1.0 -> 0.0` 대칭 감쇠를 사용한다.
- 가장 먼 호가 레벨은 가격 레벨 자체는 남지만 잔량 가중치가 `0`이므로 예상가 계산에 실질적으로 기여하지 않는다.
- 감쇠된 호가잔량으로 균형가격 `expect_price`를 다시 계산한다.
- 실제 목표 매도가는 예상가 그대로 (`sell_tick_offset = 0`)이다.

즉 “중간값에서 멀수록 호가잔량의 영향력을 줄이는” 처리가 현재 활성 상태다.

## 슬롯과 재진입 정책

현재 전략은 고정 3종목 전략이 아니다.

- 세션 시작 시 주문가능 자본을 기준으로 총 슬롯 수를 계산한다.
- 자본이 작아도 최소 3슬롯을 유지한다.
- 자본이 증가하면 슬롯은 늘 수 있으며 최대 10슬롯이다.
- 한 번의 스캔에서는 최대 3종목까지만 새로 산다.

빈 슬롯은 두 종류로 구분한다.

### 아직 사용하지 않은 슬롯

해당 세션에서 아직 채워본 적 없는 슬롯이다. 기존 진입 기준인 `0.71%`를 적용한다.

### 익절로 반환된 슬롯

한 번 사용했다가 `take_profit`으로 비워진 슬롯이다. 11:30 전이면 다시 사용할 수 있지만 기대수익률이 `0.90%` 이상이어야 한다.

현재 **full-batch lock은 없다**. 즉 전체 슬롯이 한 번 꽉 찼더라도 익절로 자리가 비면 11:30 전까지 다시 사용할 수 있다.

## 손절과 슬롯 폐쇄

고정 퍼센트/틱 손절은 현재 꺼져 있다. 대신 보유 종목도 호가를 다시 읽어 예상가를 재계산한다.

기본 dynamic stop 조건:

```text
expected_return <= -0.1%
3회 연속 관측
```

조건이 충족되면 기존 매도주문을 취소하고 실행 가능한 매도호가 근처로 청산한다.

추가 정책:

- 손절된 종목은 같은 날 재진입하지 않는다.
- 손절이 발생한 슬롯은 **그 거래일 동안만 폐쇄**된다.
- 다음 거래일에는 손절 슬롯 폐쇄 기록을 버리고 새 시작자본으로 슬롯 수를 다시 계산한다.

현재 실거래 코드의 추가 동작: **dynamic stop이 한 종목에서라도 발생하면 `market.stop_buy_time`을 해당 프로세스에서 `00:00`으로 바꿔 당일 전체 신규매수도 중단한다.** 슬롯 폐쇄만 수행하는 것으로 해석하면 안 된다. 이 동작은 `risk/stop_loss.py`에 있으며 이번 실거래 실행 옵션 변경에서 새로 추가한 정책은 아니다. 동적 손절 기준은 매입가 대비 실현손익이 아니라 현재 호가로 다시 계산한 기대수익률이다. 환경변수 `DYNAMIC_EXPECT_STOP_PERCENT`, `DYNAMIC_EXPECT_STOP_CONSECUTIVE`로 기본값이 달라질 수 있다.

백테스트에는 실험용 `entry-anchor expected stop` 옵션도 있으나 **기본값은 비활성화(None)** 이며 실거래 전략에는 포함하지 않는다. 이 옵션은 재예측 매도가를 최초 매수가와 비교해 일정 기준 이하가 연속 발생할 때 청산하는 실험용 기능이다.

## 목표가와 장마감

정상 진입 후에는 즉시 목표 지정가 매도를 건다.

- 목표가 도달: 익절
- dynamic stop 발생: 조기 청산 + 당일 슬롯 폐쇄
- 15:15까지 남은 포지션: 강제청산
- 15:20: 브로커 체결내역과 로컬 기록 재정합

## 실거래 실행

권장 실행 경로는 `main.py` 직접 실행이 아니라 세션 슬롯 정책을 설치하는 `session_slot_runner.py`다.

```powershell
.\Daily_bot\scripts\run_real.ps1
```

직접 실행할 경우:

```powershell
.\.venv\Scripts\python.exe .\Daily_bot\session_slot_runner.py --real
```

`run_real.ps1`는 `--real --enable-trading`을 전달하여 **해당 실행 프로세스의 실제 주문을 명시적으로 허용**한다. `.env`의 `is_real_trade=false`를 수정하지 않아도 이 스크립트로 시작한 세션은 주문할 수 있다. 위 직접 실행 예시는 환경변수의 주문 허용값을 따르며, 동일하게 실거래를 명시하려면 다음 명령을 사용한다.

```powershell
.\.venv\Scripts\python.exe .\Daily_bot\session_slot_runner.py --real --enable-trading
```

API 키·계좌·접속 설정은 기존 `Daily_bot/.env`에서 읽는다. 기존 09:10 이월 포지션 정리와 15:15 강제청산 정책도 실행되므로, 이 명령으로 시작하면 기존 보유 종목에 대한 청산 주문도 발생할 수 있다. 코드 갱신만으로 실행 중인 PC의 프로세스가 재시작되지는 않는다. `--dry-run`은 모의 브로커 매매를 실행하며 `--real` 또는 `--enable-trading`과 함께 사용할 수 없다.

## 키움 REST API 호출 제한

2026-11-19 확인한 [공식 이용안내](https://openapi.kiwoom.com/intro)와 [kt00018 상세 가이드](https://openapi.kiwoom.com/guide/apiGuideContents/08/kt00018)를 따른다.

- 실서버 국내주식: 주문/조회 한도는 각각 초당 5회다. 이 클라이언트는 기존처럼 주문과 조회를 합쳐 초당 최대 5회로 제한하며 환경변수로 더 낮출 수 있다.
- 2026-12-09 임시 감축: 국내 시세/차트 요청은 공통 제한과 별도로 최소 0.35초 간격(초당 최대 3회), 스캔 설정도 3회/초로 제한한다. 주문 제한은 유지한다.
- 계좌평가잔고내역 `kt00018`: 별도로 초당 1회로 제한한다.
- 모의투자 서버 `mockapi.kiwoom.com`: TR별 초당 1회 제한도 적용한다. 로컬 `--dry-run` 모의 브로커와는 다르다.
- 연속조회·재시도에도 같은 간격을 적용한다. TR 대기 뒤에 다른 API가 몰리지 않도록 전체 요청 간격도 함께 지킨다.

위 제어는 클라이언트 인스턴스 내부에 적용된다. 동일 계좌/토큰으로 실행하는 다른 프로그램의 요청까지 합산하는 기능은 아니다.

## 런타임 로그 파일 정책

실거래 실행 시 `Daily_bot/logs`에 지속적으로 남기는 기록은 다음 3종으로 제한한다.

- `market_traces_YYYYMMDD.csv`: 백테스트/판정 재현용 시장 trace
- `fills_YYYYMMDD.csv`: 브로커에서 실제 체결이 확인된 BUY/SELL만 기록하며 `ticker`와 종목명 `name`을 함께 저장. reconciliation 추정 fill은 CSV에서 제외
- `run_real_YYYYMMDD_HHMMSS.log`: 해당 실거래 세션의 콘솔 실행 로그

Windows 작업 스케줄러의 `StockAutoTradingBot-PushMarketTrace`는 매일 16:00(KST)에
당일 `market_traces_YYYYMMDD.csv`와, 실제 체결이 있었을 때 생성되는
`fills_YYYYMMDD.csv`를 한 커밋으로 `origin/main`에 푸시한다. 체결이 없는 날은 trace만
올라가며, 두 파일이 모두 없는 휴장일에는 성공 상태로 종료한다. 실행 로그와 SQLite DB는
계좌 정보 노출 가능성과 파일 크기 때문에 자동 업로드 대상이 아니다.

`account_traces_*`, `daily_reference_prices_*`, `orders_*`, `daily_rev.csv`, `trade_fills_audit*.csv`, `kt00001_cash_debug_*` 같은 별도 런타임 파일은 더 이상 생성하지 않는다. 필요한 내부 상태는 SQLite에 유지하므로 거래 로직 자체는 그대로 동작한다.

## 가상 호가 시장 백테스트

표준 러너에 `--market-source fake`를 추가하면 난수 시드로 재현 가능한 가상 주문장을 생성하여 같은 전략으로 replay한다. 실제 기록은 기본 `--market-source real`이며 기존 명령을 그대로 쓴다. 가상 생성의 기본값은 20종목과 관측 변동성·가격대·잔량 분산을 반영한 `korean` 프로필이다. [한국장 보정과 새 6개월 자료](docs/KOREAN_VOLATILITY_20261128.md)를 참조한다. 이전 모형은 `--fake-profile ordinary-bull` 또는 `--fake-profile legacy`로 선택한다. 장기 방향은 매수·매도 호가 추가량 비율로 만들고, 별도의 큰 한쪽 수급 편향을 5틱마다 다시 뽑는다. [일반 상승장 설정과 검증](docs/ORDINARY_BULL_MARKET.md), 수급 편향·`n/a~d` 변동 설정, 틱 단위 CSV와 하루 그래프·호가 재생은 [가상 시장 사용법](docs/FAKE_MARKET_BACKTEST.md)을 참조한다.

## 현재 전략과 맞춘 백테스트

기본 체결 모형은 `--fill-model standard`다. 신호 시점 현재가로 전량 매수하고,
이후 관측 현재가가 목표가 이상이면 목표가로 익절하는 간이 재생이다.
동적 손절·시간 청산은 관측 현재가를 사용하며 세금·수수료를 결과에서 차감한다.
주문 지연·부분체결·호가 대기열을 생략하고, 자료가 먼저 끝나면 마지막 관측가로
정산하므로 실전 체결을 보장하지 않는다. `legacy`는 같은 방식의 호환 이름이다.
기존 보수적 체결은 `--fill-model conservative`로 선택할 수 있다.
체결 가정과 한계는 [체결 모형 설명](docs/CONSERVATIVE_REPLAY.md)을 참조한다.

**표준 백테스트 진입점은 하나만 사용한다.**

```text
Daily_bot/backtest/replay_refill_threshold.py
```

이 러너는 아래 정책을 순서대로 포함한다.

1. 기본 market trace replay
2. dynamic expected-return stop
3. 손절 슬롯 당일 폐쇄 + 같은 종목 당일 재진입 금지
4. 익절 반환 슬롯만 `0.90%` 이상의 더 엄격한 재진입 기준 적용

현재 설정을 모두 명시한 표준 실행 예시는 다음과 같다. 아래 값들은 **현재 기본값/실거래 대응값을 일부러 전부 적어 둔 것**이므로, 실험할 때는 바꾸려는 옵션만 수정하면 된다.

`--logs-dir Daily_bot/logs`를 명시하면 백테스트 시작 시 기존 replay cache를 재사용하지 않고, 그 시점에 존재하는 `market_traces_*.csv` 전체를 다시 읽어 replay DB를 재생성한다. 따라서 이후 거래일의 market trace 파일이 추가되어도 아래 표준 커맨드를 그대로 다시 실행하면 새 로그까지 자동 포함된다. 별도로 cache DB를 삭제할 필요는 없다.

```bash
python -m Daily_bot.backtest.replay_refill_threshold \
  --config Daily_bot/config/settings.yaml \
  --db bot.sqlite3 \
  --logs-dir Daily_bot/logs \
  --min-expected-return 0.71 \
  --refill-min-expected-return 0.90 \
  --fallback-min-expected-returns "" \
  --max-spread 0.0 \
  --min-prev-day-change 0.0 \
  --max-prev-day-change 0.0 \
  --max-intraday-jump-from-prev-scan 0.0 \
  --top-n 0 \
  --top-ratio 1.0 \
  --take-profit 0.4 \
  --stop-loss 0.0 \
  --stop-loss-tick-count 0 \
  --stop-loss-tick-multiplier 0.0 \
  --sell-tick-offset 0 \
  --start-buy-time 09:30 \
  --stop-buy-time 11:30 \
  --force-sell-time 15:15 \
  --max-hold-seconds-before-exit 0 \
  --spread-expected-return-multiplier 0.0 \
  --max-orderbook-ask-depth-ratio 0.0 \
  --missing-ask-depth-policy ignore \
  --trend-filter-disabled \
  --starting-capital-krw 1000000 \
  --min-slot-count 3 \
  --max-slot-count 10 \
  --slot-budget-unit-krw 5000000 \
  --max-budget-per-stock-krw 0 \
  --max-position-count 10 \
  --max-buy-count 3 \
  --target-budget-ratio-per-stock 0.50 \
  --ignore-selected-signals \
  --ignore-actual-fill-exits \
  --allow-refill-empty-slots \
  --refill-min-empty-fraction 0.0 \
  --block-stop-loss-reentry-same-day \
  --orderbook-levels-per-side 10 \
  --orderbook-bid-linear-decay-min-weight 0.0 \
  --orderbook-ask-linear-decay-min-weight 0.0 \
  --dynamic-expect-stop-threshold -0.1 \
  --dynamic-expect-stop-consecutive 1 \
  --entry-anchor-stop-consecutive 3 \
  --out Daily_bot/backtest/results/backtest_replay_live_slot_policy.csv
```

### 옵션 기본값과 주의사항

- `--entry-anchor-stop-threshold`: 기본값 `None`(비활성). 이 옵션은 기본 실행 명령에 넣지 않는다. 실험할 때만 예: `--entry-anchor-stop-threshold -0.5`처럼 추가한다.
- `--entry-anchor-stop-consecutive`: 기본 `3`. threshold가 비활성인 동안에는 결과에 영향이 없다.
- `--fallback-min-expected-return VALUE`: 여러 번 지정할 수 있는 단일 fallback 옵션이다. 현재 기본 fallback 목록은 비어 있다.
- `--fallback-min-expected-returns CSV`: 쉼표 구분 fallback 목록. 현재 기본값은 빈 문자열이다.
- `--use-selected-signals` / `--ignore-selected-signals`: 기본은 `ignore`.
- `--use-actual-fill-exits` / `--ignore-actual-fill-exits`: 기본은 `ignore`.
- `--allow-refill-empty-slots` / `--disallow-refill-empty-slots`: 현재 기본은 `allow`.
- `--block-stop-loss-reentry-same-day` / `--allow-stop-loss-reentry-same-day`: live-equivalent 러너는 기본적으로 `block`을 주입한다.
- `--trend-filter-enabled` / `--trend-filter-disabled`: 현재 설정 기본은 `disabled`.
- `--missing-ask-depth-policy`: `ignore` 또는 `skip`, 현재 기본 `ignore`.
- `--out`: 결과 trade CSV. 같은 이름에서 `_daily_rev.csv`, `_trade_fills_audit_daily.csv`도 파생 생성된다.

`take-profit=0.4`는 예상가가 유효하지 않을 때 사용하는 fallback 목표수익률이다. 정상적인 현재 전략에서는 호가 기반 `expect_price`에서 목표가를 계산하므로 일반적인 고정 TP 0.4% 전략이라는 뜻이 아니다.

백테스트는 다음을 맞춘다.

- 20호가 감쇠 계산
- `0.71%` 최초 진입 기준
- `0.90%` 익절 재진입 기준
- dynamic stop `-0.1% / 3회`
- 손절 슬롯 당일 폐쇄
- 손절 종목 당일 재진입 금지
- 자본 기반 슬롯 계산
- 11:30 신규매수 종료
- 예상가 그대로 목표매도

다만 60초 사이 순간 체결, 브로커 내부 체결 순서, 부분체결과 취소/재주문의 모든 세부 흐름까지 완전히 복제하지는 못한다.

### 비용 반영

일별 수익 보고서(`*_daily_rev.csv`)의 `total_profit_krw`, `total_return_percent`, `total_return_percent_on_starting_capital`에는 비용이 반영된다.

현재 기본 비용은:

- 매수 수수료: `0.015%`
- 매도 수수료: `0.015%`
- 매도세: `0.18%`

즉 대략적인 왕복 비용은 매매금액 기준 약 `0.21%`다.

반면 trade CSV의 `pnl_percent`와 콘솔의 `avg_pnl`, `summed_pnl`, 단순 승률은 **가격 차이만 계산한 gross 지표**다. 실제 전략 평가에서는 `*_daily_rev.csv`의 비용후 성과와 별도로 계산한 net trade 통계를 함께 본다.

현재 main 로그 표본에서 현재 전략의 비용후 기준 결과는 다음과 같다.

- 거래 수: `44`
- gross 승/패: `31 / 13`, gross 승률 `70.45%`
- 비용후 승/패: `28 / 16`, 비용후 승률 `63.64%`
- 비용후 평균 승리: `+0.7747%`
- 비용후 평균 실패: `-0.7072%`
- 비용후 payoff ratio: `1.095 : 1`
- 비용후 평균 거래수익률: `+0.2358%`
- 비용후 순이익: `+36,831원`
- 비용후 일별 복리수익률: `+3.3244%`
- MDD: `-1.4730%`

표본은 아직 작으므로 위 수치는 현재 전략 검증용 기준선이지 장기 기대수익률의 확정치가 아니다.

## 관련 문서

- `docs/strategy_design.md`: 전략 철학과 의도
- `docs/CURRENT_DAILY_SETTINGS.md`: 현재 설정값 요약
- `docs/DAILY_BOT_LOGIC_REFERENCE.md`: 로직 상세 설명
- `docs/CODEX_HANDOFF.md`: 다음 작업자를 위한 압축 메모
- `Diary.md`: 과거 변경/실험 기록


## 시장 데이터 수집 전용 운영

수집만 하려면 아래 명령을 사용한다. `-CollectOnly`는 환경변수 `is_real_trade=true`가 있어도 주문 권한을 끈 별도 클라이언트로 수집한다. 이 모드에서는 주문·취소·강제매도·체결 재정합·포지션 슬롯 제한을 실행하지 않는다.

```powershell
.\Daily_bot\scripts\run_real.ps1 -CollectOnly
```

`session_slot_runner.py --real` 또는 `main.py --real`을 직접 실행하면, `--enable-trading`이 없고 `is_real_trade=false`일 때 수집 전용 루프로 전환한다. `--real`만으로는 환경변수의 주문 차단을 해제하지 않는다.

장중 적격 종목 전체의 20호가와 기대수익률을 읽어 기존 `market_traces` 테이블과 `logs/market_traces_YYYYMMDD.csv`에 `phase=scan_candidate`로 저장한다. 시장 종료 후 루프를 정상 종료하면 `run_real_YYYYMMDD_HHMMSS.log`가 정리된다. 기존 `run_real.ps1`가 실행 중인 동안에는 `*.stdout.tmp`가 유지될 수 있다.

선택 설정 예시 (`config/settings.yaml`):

```yaml
market_trace_collection:
  start_time: "09:30"
  end_time: "15:25"
  interval_seconds: 60
```

위 항목이 없으면 시작 시각은 `market.start_buy_time`, 종료 시각은 `market.end_time`, 반복 간격은 `strategy.scan_interval_seconds`를 사용한다. **반복 간격은 한 번의 전체 스캔이 끝난 다음 대기하는 시간**이므로 전체 시장을 반드시 60초마다 수집한다는 뜻은 아니다. API 요청 제한은 `api.quote_rate_limit_per_second`를 따른다.

수집 중 DB/CSV 저장 기능이 비활성화되면 조용히 계속 진행하지 않고 프로세스를 실패 종료한다. 수집 실패나 인증 실패는 로그로 확인한다. 이 모드는 실계좌 포지션을 정리하지 않으므로 이전 보유 종목은 직접 확인해야 한다.

종목 목록 조회의 일시적 오류 또는 빈 목록은 다음 주기에 다시 조회한다. 한 주기에 저장된 종목이 0개이면 경고를 출력하고 목록을 재조회한다. 시작 로그의 `Market trace output`에 DB와 CSV의 절대 경로가 표시되며, 수집 주기마다 `saved=... errors=...`가 표시된다. 파일은 GitHub로 자동 업로드되지 않으므로 실제 운영 PC의 해당 경로에서 갱신 시각을 확인한다.

실거래 루프는 후보 스캔뿐 아니라 보유·관심 종목 trace도 기록한다. 이월 포지션 청산이 실패하는 동안에도 보유 종목 trace를 남기지만 신규매수는 계속 차단한다. 전체 유니버스 스캔은 신규매수 시간과 슬롯 여유 등 기존 진입 조건을 따르므로 수집 전용 모드와 기록 빈도가 같지는 않다.

**전환 전 주의:** 코드 갱신 전에 시작한 예전 Python 프로세스는 자동으로 새 모드로 전환되지 않는다. 실계좌 보유·미체결을 먼저 확인하고 기존 실행 프로세스 및 Windows 작업 스케줄러의 중복 실행 여부를 확인한 뒤, 새 버전으로 시작한다.



### 브로커 선택 (Daily_bot)

`Daily_bot/.env`의 `BROKER_PROVIDER=kiwoom|toss|mock`으로 선택한다.
미설정 시 기존 키움 동작을 유지한다. `--dry-run`은 항상 로컬 mock을 선택하며
`--real`은 설정된 브로커를 사용한다. 실주문은 기본적으로 허용한다 (`is_real_trade=true`, 미설정 시에도 true).
`is_real_trade=false`이면 시세 수집만 수행한다. `--real --enable-trading`은 명시적으로 주문을 허용한다.
토스는 `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`, `TOSS_ACCOUNT_SEQ`(계좌 목록의 accountSeq)를
설정하고 허용 IP를 등록한다. 국내 KRW 주식에 한정하며 API는
https://developers.tossinvest.com/docs 의 REST 명세에 따른다.
토스 호가와 현재가는 별도 조회이므로 시점 차이가 있으며, 요청당 최대 3회/초로 보수적으로 제한한다.
다른 프로세스와 같은 토스 자격증명을 동시에 사용하면 토큰 재발급으로 기존 토큰이 무효화될 수 있다.
실계좌 검증 전에는 주문을 활성화하지 않는다. 기존 거래가 전부 정리된 후 브로커를 전환한다.
키움 데이터는 기존 위치, 토스/mock DB는 `broker_state/<provider>/bot.sqlite3`,
로그와 슬롯 상태는 `logs/<provider>/`로 분리한다. 동일 브로커 내 계좌 변경 시 별도 작업 디렉터리를 사용한다.
mock은 로컬 즉시체결·가상 잔고이며 시장 재현 백테스트가 아니다.
Weekly_bot은 기존 독립 실행 구조를 유지한다.

### Toss activation and ranking limitations

- Populate TOSS_CLIENT_ID, TOSS_CLIENT_SECRET, TOSS_ACCOUNT_SEQ locally. Never commit credentials.
- Run from repository root: python -m Daily_bot.scripts.toss_preflight
- Only after the read-only preflight succeeds and an account without unrelated holdings or open orders has been chosen, set BROKER_PROVIDER=toss and is_real_trade=true.
- Toss /api/v1/rankings accepts no input symbol list and returns at most 100 rows, possibly fewer. A cap filter before the API does not change this cap. The cap-first adapter also queries all top-level sectors' constituents, which provide same-day cumulative turnover, and validates overlapping amounts against fresh ranking snapshots. It rejects an incomplete/unproven universe by default. TOSS_ALLOW_TOP100_UNIVERSE=true explicitly accepts a potentially narrower universe.
- The ranking is broker-provided realtime market turnover; the precise KRX-only cumulative semantics versus combined venues need live verification. Never use a previous-day listing as intraday liquidity.
- Broker-specific state and fills remain in separate paths under broker_state/toss and logs/toss.
