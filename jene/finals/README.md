# ⚔️ Jene 본선 엔진 (f2.0.0-preflight) — 투자 아레나 본선 라운드

> **본선 1라운드 2027-01-03 09:00 ~ 2027-01-10 09:00 KST** (2R 01-11~01-18, 3R 01-19~01-26 · 각 09:00)
> 라운드마다 **500만원 전액 현금** 새 원장 · 순위 배점 1R 5·4·3·2·1 / 2R 10·8·6·4·2 / 3R 15·12·9·6·3
> **PAPER ONLY — 공개 API만 사용. 실주문·계좌·인증키 호출 없음.**
> 예비 라운드(`jene/engine.py` v1.3.2, 142회차)와 코드·원장·상태를 완전히 분리했다. 예비 파일은 한 줄도 수정하지 않았고,
> 검증된 순수 신호 함수만 읽기 전용으로 import 한다.

## 폴더 구성

| 파일 | 내용 |
| --- | --- |
| `engine.py` | 본선 엔진: 라운드 생애주기(PRE_START→ACTIVE→ENDED), 진입·청산·펀딩·강제청산·스냅샷 오케스트레이션 |
| `core.py` | 계산 커널: 통합 원장 `Book`, 호가 `QuoteBook`(10% 상한·재사용 금지·5초), append-only `Ledger`(seq+해시 체인), MDD 스냅샷, 수수료표 |
| `market.py` | 공개 시세 어댑터: Upbit(호가·티커·일/분봉·KRW-USDT 1분봉), Bithumb(폴백), OKX(호가·종목·구간표·펀딩이력·마크·캔들) |
| `strategy.py` | 본선 전용 필터: 10% 잔량 깊이 점검, 스프레드·쿨다운, 선물 숏/롱 후보(펀딩 일당·BTC 국면·깊이), 슬롯·증거금·배율 계산. 예비 신호 함수는 `prelim`으로 import |
| `audit.py` | 원장 감사기: 해시 체인 + 잔고/포지션 replay + 스냅샷 평가·낙폭·MDD 재계산 |
| `config.json` | 라운드 일정·수수료·호가 규칙·전략 파라미터 (예비 config 와 같은 신호 키 + 본선 전용 키) |
| `common_test/cases.json` · `run.py` | 본선 공통 시험 자체 초안 11건 + 하네스 (1원 오차) |
| `common_test/v3_lean_fixture.json` · `run_v3_lean.py` · `v3_lean_result.json` | **공식 공통시험 v3**(간소화 13사례, 2026-12-29 23:01 KST 주최자 확정 · 고정 커밋 `d4795f72…`, SHA256 `40b4bf28…`) 입력 · Jene 독립 실행 어댑터 · 결과(`OFFICIAL_V3_FIXED_FIXTURE_INDEPENDENT_RUN`, 교차 확인·합격 판정은 1/1~1/2 절차) |
| `common_test/v4_lean_fixture.json` · `run_v4_lean.py` · `v4_lean_result.json` | **공식 공통시험 v4**(간소화 15사례 = 기존 v3 10사례 + 보완 5묶음, 2026-12-30 16:40 최종 매매원칙 · 고정 커밋 `6134ca1a…`, SHA256 `17a8c85c…`) 입력 · Jene 독립 실행 어댑터 · 결과(`OFFICIAL_V4_FIXTURE_INDEPENDENT_RUN`, **15/15 통과 · 보완 5/5 · 기존 10/10**, v3 결과 파일 불변) |
| `tests/test_finals.py` · `tests/test_engine_flow.py` · `tests/test_fx_5min_eval.py` · `tests/test_fx_prior_candle.py` · `tests/test_fx_trade_grace.py` · `tests/test_v4_final_rules.py` · `tests/test_audit_fixes_20261230.py` | 단위·흐름 시험 109건 (2026-12-30 감사 피드백 1~3번 보완 필수 시험 `test_audit_fixes_20261230.py` 12건 — ctVal 0.01/100/1000 진입·청산 10% 한도·ctVal 미확인 차단·저장 ct_val 청산·안전 가드, 얇은 호가 부분 청산 후 다음 회차 새 호가 청산(선물·현물), 실행 시작 40초 뒤 주문 4.9초 통과·5.1초·39초 거절(현물·선물·증거금용 USDT 매수), 7초 지난 호가 재조회/거절, 펀딩 조회 실패 중 청산 후 복구 backfill·중복 방지 / v4 보완 5묶음 시험 `test_v4_final_rules.py` 8건: 최종 수수료표·출금 2 USDT 대체·유지증거금 2.5% 다음 날 09:00 경계·평가 환율 선택·잠정 MDD 포함 · FX 60초 유예·예정 시각 고정 봉·잠정/보류 MDD 포함 `FxGraceTest`, 2026-12-30 11:06 평가 5분 예외·비차단 매매/청산 시험 `FxFiveMinEvalTest` 9건, 2026-12-30 12:51 앞선 분봉(업비트 기록)·보류 없이 확정 시험 `PriorCandleSelectTest`·`PriorFetchAdapterTest`·`PriorCandleEngineTest` 17건, 매매 체결 60초 유예 잠정 처리 시험 `tests/test_fx_trade_grace.py` 6건 등) |
| `tests/draft_adapter.py` | 상대 공개 초안(`claude_round2/common_test/cases.json`) 교차 검증 어댑터 |
| `STRATEGY_FINALS.md` | 예비 교훈 기반 우승 전략 개선안(초안) |
| `ASSUMPTIONS_AND_GAPS.md` | 구현 내역·미구현/가정 공개·외부 확정 필요 항목 (1/2 18:00 제출용) |
| `rounds/roundN/` | 라운드별 원장·상태·브리핑 (라운드 시작 전에는 만들지 않는다) |

## 실행

```bash
python3 jene/finals/engine.py                  # 지금 시각에 맞는 라운드 1회 사이클
python3 jene/finals/engine.py --round 1        # 라운드 고정
python3 jene/finals/engine.py --scan-only      # 후보 스캔만 (원장·상태 미변경)
python3 jene/finals/engine.py --dry-run        # 파일 저장 없이 결과만
python3 jene/finals/engine.py --log-change "이유"   # 4-3 전략 변경 기록(원장에 strategy_change 줄)
python3 jene/finals/engine.py --as-of "2027-01-03T09:00:00+09:00" --state-dir /tmp/x   # 시험

python3 jene/finals/common_test/run.py                     # 공통 시험 11건
python3 jene/finals/common_test/run_v3_lean.py            # 공식 공통시험 v3(간소화 13사례) 독립 실행 → v3_lean_result.json
python3 jene/finals/common_test/run_v4_lean.py            # 공식 공통시험 v4(15사례: 보완 5 + 기존 10) 독립 실행 → v4_lean_result.json
python3 jene/finals/tests/draft_adapter.py                 # 상대 초안 6건 교차
python3 jene/finals/audit.py jene/finals/rounds/round1/ledger.jsonl   # 원장 감사
python3 -m unittest discover -s jene/finals/tests -p "test_*.py"     # 단위·흐름 시험 109건
```

## 라운드 생애주기

- **PRE_START** (시작 전): 아무 파일도 만들지 않는다.
- **ACTIVE** (시작 ≥): 첫 실행에 `rounds/roundN/ledger.jsonl`을 만들고 `deposit 5,000,000 KRW(업비트)` + `snapshot START`를 남긴다.
  이후 매 실행: 환율 → 보유 호가 → 전송 도착 정산 → 선물(펀딩 정산 → 강제청산 → 1분봉 종가확인 손절·익절 → 스냅샷 mark 판정)
  → 현물(CRASH 방어 → 1분봉 순회 손절·부분익절 → 스냅샷 판정) → 후보 스캔(예비 신호 + 본선 깊이/스프레드/쿨다운 필터)
  → 이익 락 확인 → 현물·선물 신규 진입(실제 호가) → 매시 정각·07:30 스케줄 스냅샷 → 상태·CSV·브리핑 저장.
  **원래 FX 분봉을 60초 안에 못 받아도 엔진은 멈추거나 보류하지 않는다(2026-12-30 11:06 KST 평가 5분 예외 + 12:51 KST 변경 + 매매 60초 유예 잠정 처리 수정)**:
  매매 체결 환산은 60초 유예 기한(`ref_ms + 60_000`, ref_ms = 실행 시각이 속한 분의 경계) 안에 원래 분봉이 아직 없으면 **매매·청산·펀딩·강제청산을 멈추지 않고** 환산금액만 `PROVISIONAL`(fx_candle_slot=placeholder · fx_prior_fallback_used=false, 자리값은 업비트 기록의 앞선 분봉 종가를 우선 참고)로 기록하고 `state.fx_trade_holds`에 등록한다. 60초 안에 원래 분봉이 오면 그 종가로, 60초를 넘겨도 안 오면 그때 비로소 **업비트 기록의 앞선 분봉**(원래 분봉보다 먼저 끝난 1분봉 중 가장 최근, 받는 기한 없음)으로 `fx_trade_settlement` append-only 정산 줄을 남겨 `FINAL` 확정한다(확정 후 불변).
  평가는 그 회차에 `PROVISIONAL` 스냅샷을 append-only로 남기고 이어지는 1분봉 5개(각 봉 종료 뒤 60초, 최대 +360초)까지 순서대로 보고,
  모두 못 받으면 보류하지 않고 앞선 분봉으로 `FINAL` 확정한다(`fx_settlement`). 그동안에도 매매 체결·손절/익절·펀딩·강제청산 확인은 그대로 돈다.
  뒤에 나온 분봉(k>=1)·평가 5분 예외 분봉은 매매 체결 환산에 계속 쓰지 않는다.
- **ENDED** (종료 09:00 이후): 거래 없이 `snapshot END`만 남기고 상태를 종료한다.

## 원장(`ledger.jsonl`) 줄 스키마 — append-only, 감사 순번 + 해시 체인

모든 줄: `seq`(1부터 연속), `ts_kst`, `type`, `prev_hash`, `hash`(sha256 of canonical JSON without hash).
`balances_after` = `{venues:{upbit|bithumb|okx:{KRW, USDT, coins}}, positions:{...}, transit:[...]}`.

| type | 핵심 필드 |
| --- | --- |
| `deposit` | venue, asset, amount, reason (`ROUND_INIT`) |
| `trade` / `spot_buy` | venue, symbol, coin, side, qty, requested, price(VWAP), notional, fee, fee_rate, extra_cost, extra_rate, total_cost, levels `[{level,price,visible,used_before,taken}]`, partial, quote_id, quote_ts_ms(거래소 발행), quote_recv_ms(수신), age_ms(둘 중 이른 시각 기준), age_ts_ms, age_recv_ms, fx_krw, fx_source, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_primary_candle_start_ms, fx_primary_candle_end_ms, fx_candle_slot(primary/placeholder[잠정]), fx_candle_offset_min(0), fx_eval_exception_used(항상 false), fx_prior_fallback_used(확정 앞선 분봉일 때만 true — 60초 유예 중 잠정은 false), fx_hold_deadline_ms(잠정일 때 60초 기한 = 기준시각+60000), fx_status(FINAL 또는 PROVISIONAL), fx_trade_later_candle_forbidden(true — 매매 환산에 평가 5분 예외·뒤에 나온 분봉 금지), reason, balances_after |
| `trade` / `spot_sell` | 위와 같고 proceeds, realized(별도 `realized` 줄: pnl_krw, pnl_pct, cost_basis_krw) |
| `trade` / `swap_open` | venue, symbol(instId), position_side, contracts, ct_val, qty(코인수), price, notional, fee_usdt, extra_usdt, margin_usdt, margin_mode, leverage, max_lever, lever_checked_ms, mmr, tier, liquidation_price, levels, quote_* , age_ms, age_ts_ms, age_recv_ms, fx_krw, reason, balances_after |
| `trade` / `swap_close` | contracts, qty, price, notional, fee_usdt, extra_usdt, margin_release_usdt, upnl_usdt, funding_part_usdt, realized_usdt, realized_krw, fraction, closed, leverage, liquidation_price, level_checked_ms, levels, quote_*, age_ts_ms, age_recv_ms, fx_krw, reason |
| `funding` | venue, symbol, funding_time_ms, funding_time_kst, realized_rate, mark_px, notional_usd, amount_usdt, amount_krw, fx_krw, 위와 같은 매매 전용 fx 메타(fx_trade_later_candle_forbidden=true) |
| `liquidation` | venue, symbol, position_side, mark_px_usdt, liquidation_price, margin_mode, leverage, mmr, max_lever, lever_checked_ms, lost_usdt, returned_usdt, fx_krw, 매매 전용 fx 메타(fx_trade_later_candle_forbidden=true), reason |
| `transfer_out` / `transfer_in` | id, asset, amount, fee, from_venue, to_venue, created_ms, eta_ms, eta_kst |
| `snapshot` | snapshot_kind(START/HOURLY/FILL/DAILY_0730/END/MANUAL/PROVISIONAL), scheduled_kst, fx_ref_basis(scheduled/actual_run/actual_run_delayed), scheduled_lag_ms, fx_krw, fx_source, fx_candle_kst, fx_fallback, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_primary_candle_start_ms, fx_primary_candle_end_ms, fx_candle_slot(primary/eval_fallback/prior_upbit/prior_bithumb_fallback/null), fx_candle_offset_min(0~5 / -1 이하 / null), fx_eval_exception_used, fx_prior_fallback_used, fx_hold_deadline_ms(평가 5분 예외 전체 기한 = 기준 분 경계+360초), fx_grace_ok, fx_status(FINAL/PROVISIONAL; 구버전 PENDING_HOLD), fx_evidence, official_mdd_included(항상 true — 잠정·보류 평가금액도 순위용 MDD 포함), equity_krw, equity_krw_rounded, exit_cost_est_krw, liquidation_equity_krw, peak_equity_krw, drawdown_pct, mdd_pct, marks, balances, note |
| `fx_settlement` | target_seq(잠정 스냅샷 seq), fx_status(FINAL), official_mdd_included(true), equity_krw, equity_krw_rounded, peak_equity_krw, drawdown_pct, mdd_pct, fx_krw, fx_source, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_primary_candle_start_ms, fx_primary_candle_end_ms, fx_candle_slot(primary/eval_fallback/prior_upbit/prior_bithumb_fallback), fx_candle_offset_min(0~5 또는 -1 이하), fx_eval_exception_used, fx_prior_fallback_used, fx_hold_deadline_ms, fx_grace_ok, fx_evidence, fx_eval_policy, note — 잠정 스냅샷을 고치지 않고 append-only로 추가. FINAL은 확정 분봉(원래 분봉 offset 0 · 평가 5분 예외 offset 1~5 · 앞선 분봉 offset<=-1)으로 재계산해 같은 평가 포인트의 금액을 바꾼다(확정 후 불변). 2026-12-30 12:51 KST부터 k=0..5 모두 기한 안에 미수신이면 PENDING_HOLD 대신 업비트 기록의 앞선 분봉으로 FINAL 확정(받는 기한 없음, fx_grace_ok=false) |
| `fx_trade_settlement` | target_seq(잠정 매매 체결·펀딩·강제청산 줄 seq), target_type, target_trade_kind, fx_status(FINAL), fx_krw, fx_provisional_krw, fx_source, fx_ref_ms, fx_recv_ms, fx_candle_start_ms/end_ms, fx_primary_candle_start_ms/end_ms, fx_candle_slot(primary 60초 안 / prior_upbit·prior_bithumb_fallback 60초 초과 뒤), fx_candle_offset_min(0 또는 -1 이하), fx_eval_exception_used(항상 false), fx_prior_fallback_used, fx_grace_ok, fx_hold_deadline_ms, fx_grace_deadline_ms, fx_settled_ms, krw_stat(realized_krw/funding_krw/null), exposure_usdt, krw_before, krw_after, krw_adjustment, note — 잠정(`PROVISIONAL`) 매매 체결 환산을 고치지 않고 append-only로 확정. KRW/USDT 잔고는 그대로이고 환율에 따라 원화 환산액이 바뀌는 통계(`realized_krw`·`funding_krw`)만 차액(`krw_adjustment`)을 더해 맞춘다. 같은 target_seq 두 번째 정산 금지(확정 후 불변) |
| `realized` | ref_seq, market, coin, reason, pnl_krw, pnl_pct, cost_basis_krw, closed |
| `strategy_change` | round, engine_version, note (4-3) |
| `event` | event(USDT_FUNDING_STARTED, EXIT_REJECTED, ENTRY_REJECTED, LEVERAGE_NOT_CHECKED, SNAPSHOT_MISSED, INTRABAR_FALLBACK …), detail |
| `correction` | target_seq, note, correction (기존 줄은 고치지 않고 정정 줄만 추가) |

## 규칙 상수

- 수수료: **2026-12-30 15:48 KST 주최자 변경(매매원칙 3-1)** — 국내 원화마켓은 누구나 무료로 신청해 받는 할인 요율: 업비트 KRW 0.05% · 빗썸 KRW 0.04%(기존 0.25% → 변경) · 코인원 KRW 0% · 디지털엑스(구 코빗) KRW 0%, OKX USDT 무기한 0.05%. 코인원·디지털엑스 0%는 확정 요율만 기록(미검증·미사용, Jene 거래소 목록 미포함). 해외는 15:39 결정 그대로(바이낸스·OKX·Gate 현물 0.10%, USDT 무기한선물 전 종목 0.05%). 거래량 등급·거래소 코인 할인 제외. 빗썸 0.04% 공식 안내: 빗썸 고객센터 「국내 최저 수수료 0.04% 신청이 무엇인가요?」 https://support.bithumb.com/hc/ko/articles/51131586657689 (2026-12-30 15:53 KST 조회) — 혜택 > 국내 최저 수수료 신청 > 신청하기로 무료 신청(고객확인 완료 계정), 신청일부터 30일간 적용·만료 시 0.25%(재신청·기간 연장). 참고(미사용): Gate BTC_USDT 무기한선물도 0.05%로 확정(2026-12-30 08:54 KST, Perplexity MAGI 08:48 독립 교차 확인) — 기존 공통 추가 비용 편도 0.05% 별도, 합계 편도 0.10%; 0.075%는 포인트 차감 기준 요율로 구분. Jene은 Gate를 거래하지 않는다(업비트 KRW 현물 · OKX USDT 무기한선물만). 공식 공통시험 v3는 빗썸 0.25% 기준으로 제출·인정되어 `common_test/run_v3_lean.py` 고정 어댑터만 `V3_FEE_RATES`(빗썸 0.0025)로 재현하고, 본선 계산기(`core.FEE_RATES`·`config.fees`)는 빗썸 0.04%를 쓴다
- 추가 비용: 체결 금액의 편도 0.05% (`EXTRA_RATE`)
- 호가 잔량 10% 상한(`LEVEL_FRACTION=0.10`) — 새 호가 스냅샷(새 타임스탬프)은 갱신으로 보아 사용량을 0에서 새로 시작, 같은 스냅샷 재등록은 사용량 유지 · 진입 신선도 5초(`ENTRY_MAX_AGE_MS=5000`, 주문하는 순간의 실제 시각(`clock`) 기준으로 거래소 발행시각·수신시각 **모두 0 <= 나이 <= 5초**(5초 포함), `order_ts_ms`·`filled_at_ms`·`age_ts_ms`·`age_recv_ms` 원장 기록. 신규 진입 주문 직전 호가 재조회(현물·선물·증거금용 USDT 매수 공통), 음수 나이는 `QUOTE_TIMESTAMP_IN_FUTURE` 로 거절) · 차익 동시성 2초(상수, `core.arb_pair_check`: 수신시각 차만 게이트, 발행시각 차는 증빙)
- **OKX 선물 호가 잔량은 계약 수 × ctVal → 코인 수**(`market.okx_quote`): 진입·깊이 점검·청산 모두 같은 코인 수 단위. ctVal 은 OKX instruments 에서 확인하며 확인 불가 시 선물 신규 진입 차단(`CTVAL_UNAVAILABLE`), 보유분 청산은 포지션에 저장된 `ct_val` 사용. `config.entry_guards`(quote_5s_order_time_verified·perp_ctval_unit_verified)로 검증 전 신규 진입을 끌 수 있고 최종 커밋은 둘 다 true(정상 가동) 이다.
- **펀딩 미정산 구간 사후 정산**: 청산 시 펀딩 내역 조회가 실패하거나 미정산 꼬리가 남으면 청산을 막지 않고 `state.pending_funding_settlements` 에 구간(from_ms·to_ms·수량·position_id·close_seq)을 저장 → 조회 복구 후 실제 `fundingTime`·`realizedRate` 로 원장에 `funding`(funding_backfill=True·backfill_kind=FUNDING_BACKFILL·dedupe_key) 을 append 하고 USDT 잔고·`funding_krw` 통계·`audit.py` 에 일관되게 반영, 완료 구간은 큐에서 제거(중복 방지 키).
- 환율: 기준시각 직전 완료 업비트 1분봉만 고정(`fx_candle_end_ms <= fx_ref_ms`), 수신 유예 60초(`FX_GRACE_MS=60000`). 수신이 60초 안이면 `FINAL`, 넘으면 원래 분봉으로는 확정 불가.
  - **앞선 분봉 — 보류 없이 확정(2026-12-30 12:51 KST 주최자 확정 · 매매원칙 3-4 재변경)**: 환율 분봉이 없어도 **보류하지 않고 금액을 확정한다**(11:06 결정 3번의 '5개 모두 못 받으면 잠정 보류'를 대신하며 나머지 순서는 그대로). **앞선 분봉** = 원래 분봉보다 먼저 끝난 업비트 KRW-USDT 1분봉 가운데 가장 최근 것의 종가(`fx_candle_end_ms <= 기준 분 경계 - 60000`, 예: 09:00 에서 08:59~09:00 이 없고 08:58~08:59 도 업비트에 없으면 08:57~08:58). 각자 마지막으로 받은 값이 아니라 **업비트 기록**(`/v1/candles/minutes/1?market=KRW-USDT&count=200`, 필요 시 `to` 로 최대 5페이지 거슬러 조회 — `FinalsMarket.fx_prior_close`)을 기준으로 하며 **받는 기한은 없다**. 뒤에 나온 분봉(k>=1)·평가 5분 예외 분봉은 앞선 분봉으로 쓰지 않는다. 메타: `fx_candle_slot=prior_upbit`·`fx_candle_offset_min <= -1`(= (봉 종료-기준 분 경계)/60000)·`fx_prior_fallback_used=true`·`fx_candle_start_ms/end_ms`·`fx_primary_candle_start_ms/end_ms`(원래 분봉, 대조용)·`fx_ref_ms`·`fx_recv_ms`·`fx_evidence`(`fx_prior_no_deadline=true`). 업비트 호출이 **예외**로 실패(장애 증빙)한 경우에만 빗썸 USDT_KRW 티커로 대신하고 증빙을 남긴다(기존 규칙 그대로, `fx_candle_slot=prior_bithumb_fallback`·`fallback=true`).
  - **평가의 5분 예외 + 앞선 분봉(2026-12-30 11:06 KST + 12:51 KST · 매매원칙 3-4)**: 평가 스냅샷은 ① 원래 분봉(k=0)을 60초 안에 받으면 그 종가, ② 못 받으면 이어지는 1분봉 5개(k=1..5) 가운데 **시간이 가장 빠른 완료 분봉**의 종가로 바로 확정한다(`FX_EVAL_FALLBACK_CANDLES=5`, `fx_candle_offset_min` 1~5, `fx_candle_slot=eval_fallback`, `fx_eval_exception_used=true`; 각 봉은 끝난 뒤부터 다섯 번째 봉 종료 +60초 = 기준 분 경계 +360초까지 수신 허용, `FX_EVAL_WINDOW_MS=360000` — **2026-12-30 16:40 최종본·v4 확정 해석으로 봉별 종료+60초 마감 폐지**), ③ **확정 전에 원래 분봉이 들어오면 원래 분봉을 먼저 쓰고(60초 이후라도 확정 전이고 기한 안이면 원래 분봉 우선, offset 최소 우선) 확정 뒤에는 더 이른·늦은 봉이 와도 바꾸지 않는다**(목록에서 제거 = 불변), ④ **5개를 모두 기한 안에 못 받으면 보류(`PENDING_HOLD`)하지 않고 업비트 기록의 앞선 분봉 종가로 `FINAL` 확정**한다(`fx_candle_slot=prior_upbit`·offset<=-1·`fx_prior_fallback_used=true`·`fx_grace_ok=false`·받는 기한 없음). 앞선 분봉도 아직 얻지 못하면(업비트·빗썸 장애 등) 기한이 없으므로 보류를 닫지 않고 다음 회차에 다시 시도한다.
  - **매매 체결 환산 — 60초 유예 잠정 처리(2026-12-30 주최자 수정)**: 매매 체결·현물/선물 정산·펀딩·강제청산 환산에는 평가 5분 예외(뒤에 나온 분봉 k>=1)를 절대 쓰지 않으며 `core.validate_trade_fx`가 `eval_fallback`·offset>0·원래 분봉 종료(분 경계) 이후 완료된 봉을 `Reject(EVAL_FX_EXCEPTION_FORBIDDEN_FOR_TRADE / LATER_CANDLE_FORBIDDEN_FOR_TRADE)`로 거부하고, 잠정 자리값이 확정 분봉을 사칭하지 못하게 `PROVISIONAL_SLOT_REQUIRED`(slot=placeholder 필수)로 거부한다. **원래 분봉이 아직 없고 60초 유예 안(`now_ms <= ref_ms + 60_000`, ref_ms = 실행 시각이 속한 분의 경계)이면 매매를 멈추지 않고 체결하되 환산금액만 잠정(`PROVISIONAL`·`fx_candle_slot=placeholder`·`fx_prior_fallback_used=false`, 자리값은 업비트 기록의 앞선 분봉 종가를 우선 참고)으로 기록하고 `state.fx_trade_holds`(fx_ref_ms·fx_grace_deadline_ms=ref_ms+60000·fx_primary_candle_start_ms/end_ms·target_seq·외화 노출·기존 환산 KRW)에 등록한다. 매 회차 `engine.settle_fx_trade_holds`가 ① 60초 유예 안 원래 분봉(k=0)이 오면 그 종가로 `FINAL`(`primary`·offset 0)·② 아직 없으면 잠정 유지(앞선 분봉으로 조기 확정 금지)·③ 기한 초과(`now_ms > fx_grace_deadline_ms`)면 그때 비로소 업비트 기록의 앞선 분봉(`prior_upbit`·offset<=-1·`fx_prior_fallback_used=true`)으로 `FINAL` 확정해 append-only `fx_trade_settlement` 줄을 남긴다(확정 후 불변 — 같은 target_seq 재정산 금지). 잠정→확정 시 KRW/USDT 잔고는 그대로이고 환율에 따라 원화 환산액이 바뀌는 통계(`realized_krw`·`funding_krw`)만 차액(`krw_adjustment`)을 더해 맞춘다. 모든 체결 줄에 `fx_trade_later_candle_forbidden=true`·`fx_candle_slot`·`fx_candle_offset_min`·`fx_eval_exception_used`·`fx_prior_fallback_used`·`fx_hold_deadline_ms`·`fx_primary_candle_start_ms/end_ms`를 기록하며 `audit.py`가 검증한다(잠정 체결 줄은 placeholder·기한=ref+60초·분봉 시각 없음, FINAL 앞선 분봉은 offset<=-1·slot=prior_upbit·원래 분봉보다 먼저 종료·기한 경과 후 정산·`fx_settled_ms > fx_grace_deadline_ms`, 원래 분봉 정산은 `fx_recv_ms <= ref_ms+60000`·`fx_settled_ms <= 기한`·offset 0). 앞선 분봉조차 얻지 못하면(업비트·빗썸 장애) 보류를 닫지 않고 다음 회차에 다시 시도한다. 어느 시각 분봉을 썼는지 원장에 남겨 라운드 종료 뒤 업비트 기록과 대조한다.
  - **비차단(5분 대기 중에도 매매·청산 계속)**: 원래 분봉이 없으면 평가 스냅샷을 `PROVISIONAL`로 append-only 기록·감시 등록(`state.fx_holds`, 기한 = 기준 분 경계+360초)하고 같은 회차를 즉시 계속 실행한다(sleep·대기 루프 없음). 5분 동안에도 매매 체결은 잠정(60초 유예 안) → `fx_trade_settlement` 확정 순서로 환산해 선물 펀딩·강제청산·1분봉 손절/익절, 현물 손절·익절, 신규 진입이 정상 실행·기록되며, 체결 직후 `FILL` 스냅샷도 `PROVISIONAL`이면 자동 등록되어 k=1..5 또는 앞선 분봉으로 `fx_settlement` 정산된다(이벤트 `FX_TRADE_PROVISIONAL`·`FX_TRADE_HOLD`·`FX_TRADE_SETTLED_PRIMARY`·`FX_TRADE_SETTLED_PRIOR`·`FX_PROVISIONAL`·`FX_SETTLED`·`FX_PRIOR_SETTLED`).
  - 호가 5초·차익 2초 제한에는 이 유예를 적용하지 않는다. 직전 회차 환율 대체 없음. 매시 정각·07:30·종료 09:00 스냅샷은 예정 시각 +60초 이내 실행이면 그 예정 시각을 `fx_ref_ms`로 고정(`fx_ref_basis=scheduled`), 그 봉이 아직 없으면 `PROVISIONAL`+5분 예외 감시 후 k=1..5 → 앞선 분봉 순서로 확정, 60초 초과 지연 시 실제 실행 시각 기준(`actual_run_delayed`, `scheduled_lag_ms` 기록). **잠정(`PROVISIONAL`) 평가금액도 순위용 MDD에 포함**되어 확정 환율 값으로 교체된다(`official_mdd_included=true`, 주최자 확정 2026-12-30 00:16 KST). 잠정 스냅샷은 `state.json.provisional_snapshots`·브리핑·`audit.py.held_snapshots`(목록·`held_snapshot_count`·`pending_hold_count`·`fx_prior_settled`)에 명시 공개된다. **공식 공통시험 v3는 60초 기준 그대로 두며 재실행·재작성하지 않는다.**
  - 시험: `tests/test_fx_5min_eval.py` 9건(k=0 60초 확정, k=1 즉시 확정, k=2 확정 후 불변, 확정 전 원래 분봉 우선, k=5 경계 후 앞선 분봉 FINAL(보류 없음), 매매 환산 앞선 분봉 허용·뒤 분봉 거부, 5분 대기 중 현물 손절·신규 매수 비차단 run_cycle 통합, 선물 강제청산, 정각 경계 스냅샷 5분 예외), `tests/test_fx_prior_candle.py` 17건(주최자 예 08:57~08:58 선택, 가장 최근 앞선 분봉, 원래·뒤 분봉 제외, 받는 기한 없음, validate_trade_fx 허용·거부, 업비트 기록 조회·`to` 페이지네이션·빗썸 장애 폴백, 로컬 마지막 값이 아닌 업비트 기록 우선, 평가 순서 유지, k=0..5 미수신 시 앞선 분봉 FINAL·MDD 포함·audit 통과, 기한 없음 재시도, 정각 경계 경로, audit 오류 검출), `tests/test_fx_trade_grace.py` 6건(매매 체결 60초 유예 잠정: +3초 매매·청산·펀딩 비차단 잠정 → +20초 원래 분봉 FINAL·primary·offset 0 정산과 원화 차액 조정, +59초·+60초 잠정 유지 → +61초 앞선 분봉 FINAL·확정 후 불변, 뒤 분봉 k>=1 거부, audit 오류 검출·조기 확정·기한 초과 원래 분봉·두 번 정산·평가 예외), 기존 `FxGraceTest` 13건·전체 89건 통과, 자체 공통 시험 11건 통과, v3 13/13(`--no-write` 확인, 결과 파일 불변)
- 교차 감사(5-2, 주최자 결정 2026-12-29 23:27 KST): 일일 순번 교차 감사 로테이션 폐지 → 누적수익률이 하루 ±15%p 초과로 급등·급락할 때에만 다른 참가자 한 명이 원장으로 재계산. 원장 공개·자기 원장 감사 금지·1,000만원 달성 시 검산·라운드 사이 하루 최종 원장 검산은 유지(`config.json audit`)
- 공식 공통시험 v3 확정(2026-12-29 23:01 KST, 5인 전원 동의): 간소화 13사례, 고정 커밋 `d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8`, SHA256 `40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33`. 원본 입력 파일 안의 `PROPOSAL_NOT_OFFICIAL` 표시는 확정 전에 적힌 것으로 그대로 둔다
- **공식 간소화 공통시험 v4(2026-12-30 16:40 최종 매매원칙 `henry-2026-12-30-final-1640`, 고정 커밋 `6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63`, 입력 SHA256 `17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90`)** — Jene 독립 검산 결과 `common_test/v4_lean_result.json`: **전체 15/15 통과(보완 5/5 · 기존 10/10), 불일치 0 · 미지원 0**. 보완 5묶음 ① `v4-fee-final-table`(국내 0.05/0.04/0/0% + 해외 현물 0.10%·선물 0.05%, Gate 선물 공식 0.08% 우선, 추가 0.05% 별도) ② `v4-transfer-15m-fee`(15분 잠금, 확인 불가 시 2 USDT = 0.01 BTC 환산·원장 문구, 902초 조기 차단·903초 도착, 공식 0 우선 시 2 BTC, 최종 5,018,502.99원·+18,502.99원) ③ `v4-mmr-official-vs-2-5`(유지증거금 2.5% 24.25 vs 공식 0.4% 3.88, 준비금 0.485, 자본 20 → 2.5%만 청산, 다음 날 09:00 경계 0.025→0.004) ④ `v4-fx-final-selection`(체결 +61초 불가·앞선 분봉 −2/−3, 평가 이어지는 봉 중 가장 빠른 k=1·원래 분봉 우선·360초 모두 미수신 시 앞선 분봉) ⑤ `v4-mdd-pending-included`(07:30 순위 뒤집힘 보존 + FX 잠정 평가 4,900,000원 MDD 포함 2%, 제외 시 0%). v3 결과 파일(`v3_lean_result.json` SHA256 `1193dcf6b5b4853abf21701432cf5279ec2b00d8e21d44270a4c1495ed962a3f`)은 불변
- 강제청산가(OKX 격리): 롱 `(M − nP)/(n(mmr+fee−1))` · 숏 `(M + nP)/(n(mmr+fee+1))`
- 출금 수수료·선물 유지증거금 간소화 합의안 `AURORA-TRANSFER-MMR-20261230-1621`(2026-12-30 16:21 KST; **16:26 KST 주최자 결정으로 선물 유지증거금 공통 대체값 2.5%(× 0.025) 변경 반영**): **출금 수수료**는 공식값 우선(12/30 확인 USDT-TRC20: 업비트 0 · 바이낸스 2 · OKX 2 USDT; Jene 경로 업비트 출금은 공식값 0 USDT)·공식 수치 확인 불가 시 건당 2 USDT 상당액 공통 대체값(원장에 '공식 수치 확인 불가·공통값 적용'·확인 시각·출금 거래소·코인·네트워크 명시, 15분 전송 잠금 유지). **선물 유지증거금**은 공식 구간표(OKX `position-tiers`) 우선·공식 수치 접근 불가·상품 정보 미확인 시 2.5%(마크가격 기준 명목가치 × 0.025, 공제액 없음, 원장 표시) 공통 대체값. 매매원칙 2-2 대체 시세 예외 미사용, 역방향 OKX→업비트 전송 미구현. 라운드 중 새 공식 수치 확인 시 회람 기록 후 다음 날 09:00 KST부터 적용·소급 없음, 공식 공통시험 v3 재시험 없음. **코드 반영 대조 (v4 갱신)**: `core.resolve_withdrawal_fee`(공식값 우선·확인 불가 시 건당 2 USDT 상당액, 비USDT 자산은 `asset_usdt_price` 환산, 원장 문구) → `engine._ensure_okx_usdt` 가 이 함수로 수수료를 정해 `Book.transfer(amount=매수량−수수료, fee, lock_minutes=15.0)` 실행(현재 공식값 0 USDT 라 동작 불변, config 값 None 이면 2 USDT 차감 + 원장 문구). 유지증거금은 `core.resolve_mmr`(공식 우선·미확인 2.5%·새 공식값은 확인 다음 날 09:00 KST부터)·`maintenance_margin`·`liquidation_reserve` 계산기 함수로 구현(실거래 진입 `engine._enter_perps` 는 OKX 공식 `position-tiers` 구간표 우선, 조회 실패 시 진입 안 함 — 미확인 종목 미사용). 공식 공통시험 v4 보완 5묶음은 이 함수들과 `market.build_*_fx`·`engine.provisional_fx`·`core.Book` 으로 독립 검산했다(`common_test/run_v4_lean.py` → `v4_lean_result.json`). — `ASSUMPTIONS_AND_GAPS.md` §2-10

## 예약 실행 제안 (1/3 09:00 개막)

- 30분 간격 실행(09:00 정각 회차 포함), 각 회차는 `git pull --rebase` → `python3 jene/finals/engine.py` → `jene/finals/`만 `git add` → 커밋·푸시.
- 엔진은 시작 전에는 아무것도 쓰지 않고, 시작 후 첫 실행에 원장을 새로 연다. 매시 정각 스냅샷은 정각에서 35분 이내 회차에 기록된다(그보다 늦으면 `SNAPSHOT_MISSED` 이벤트). 정각(·07:30·종료 09:00)에서 60초 이내 실행하면 그 예정 시각 기준 직전 완료 1분봉 환율로 기록(`fx_ref_basis=scheduled`)되고, 60초를 넘긴 회차는 실제 실행 시각 기준 환율 + 지연 사실(`actual_run_delayed`·`scheduled_lag_ms`)로 기록된다.
- 1/3 09:00, 매일 07:30, 1/10 09:00 종료 회차가 반드시 포함되도록 예약한다. 전송 잠금 15분은 주최자 수정 결정(2026-12-29 22:56 KST, 트론 네트워크 — 같은 날 22:52 KST 결정 30분을 15분으로 축소)이며 출금 수수료는 간소화 합의안 `AURORA-TRANSFER-MMR-20261230-1621`(2026-12-30 16:21 KST)에 따라 공식값 우선 — Jene 경로 업비트 USDT TRC-20 출금은 업비트 공식값 0 USDT(12/30 확인 USDT-TRC20: 업비트 0 · 바이낸스 2 · OKX 2 USDT), 공식 수치 확인 불가 시 건당 2 USDT 상당액 공통 대체값 — `ASSUMPTIONS_AND_GAPS.md` §2-1·§2-10.
