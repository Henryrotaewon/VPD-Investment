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
| `tests/test_finals.py` · `tests/test_engine_flow.py` · `tests/test_fx_5min_eval.py` | 단위·흐름 시험 66건 (FX 60초 유예·예정 시각 고정 봉·잠정/보류 MDD 포함 `FxGraceTest`, 2026-12-30 11:06 평가 5분 예외·비차단 매매/청산 시험 9건 `FxFiveMinEvalTest` 등) |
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
python3 jene/finals/tests/draft_adapter.py                 # 상대 초안 6건 교차
python3 jene/finals/audit.py jene/finals/rounds/round1/ledger.jsonl   # 원장 감사
python3 -m unittest discover -s jene/finals/tests -p "test_*.py"     # 단위·흐름 시험 66건
```

## 라운드 생애주기

- **PRE_START** (시작 전): 아무 파일도 만들지 않는다.
- **ACTIVE** (시작 ≥): 첫 실행에 `rounds/roundN/ledger.jsonl`을 만들고 `deposit 5,000,000 KRW(업비트)` + `snapshot START`를 남긴다.
  이후 매 실행: 환율 → 보유 호가 → 전송 도착 정산 → 선물(펀딩 정산 → 강제청산 → 1분봉 종가확인 손절·익절 → 스냅샷 mark 판정)
  → 현물(CRASH 방어 → 1분봉 순회 손절·부분익절 → 스냅샷 판정) → 후보 스캔(예비 신호 + 본선 깊이/스프레드/쿨다운 필터)
  → 이익 락 확인 → 현물·선물 신규 진입(실제 호가) → 매시 정각·07:30 스케줄 스냅샷 → 상태·CSV·브리핑 저장.
  **원래 FX 분봉을 60초 안에 못 받아도 엔진은 멈추지 않는다(2026-12-30 11:06 KST 평가 5분 예외)**: 평가만 `PROVISIONAL`
  스냅샷으로 append-only 대기하며 이어지는 1분봉 5개(각 봉 종료 뒤 60초, 최대 +360초)로 확정을 기다리고, 그동안에도
  매매 체결·손절/익절·펀딩·강제청산 확인은 그대로 돈다(체결 환산은 원래 분봉만, 없으면 직전 원래 분봉 FINAL `CARRY_LAST_FINAL` 캐리 — 뒤 분봉·평가 예외 미사용).
- **ENDED** (종료 09:00 이후): 거래 없이 `snapshot END`만 남기고 상태를 종료한다.

## 원장(`ledger.jsonl`) 줄 스키마 — append-only, 감사 순번 + 해시 체인

모든 줄: `seq`(1부터 연속), `ts_kst`, `type`, `prev_hash`, `hash`(sha256 of canonical JSON without hash).
`balances_after` = `{venues:{upbit|bithumb|okx:{KRW, USDT, coins}}, positions:{...}, transit:[...]}`.

| type | 핵심 필드 |
| --- | --- |
| `deposit` | venue, asset, amount, reason (`ROUND_INIT`) |
| `trade` / `spot_buy` | venue, symbol, coin, side, qty, requested, price(VWAP), notional, fee, fee_rate, extra_cost, extra_rate, total_cost, levels `[{level,price,visible,used_before,taken}]`, partial, quote_id, quote_ts_ms(거래소 발행), quote_recv_ms(수신), age_ms(둘 중 이른 시각 기준), age_ts_ms, age_recv_ms, fx_krw, fx_source, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_candle_slot(primary/carry_last_final), fx_candle_offset_min(항상 0), fx_eval_exception_used(항상 false), fx_status(FINAL/CARRY_LAST_FINAL), fx_trade_later_candle_forbidden(true — 매매 환산에 평가 5분 예외·후속 분봉 금지), reason, balances_after |
| `trade` / `spot_sell` | 위와 같고 proceeds, realized(별도 `realized` 줄: pnl_krw, pnl_pct, cost_basis_krw) |
| `trade` / `swap_open` | venue, symbol(instId), position_side, contracts, ct_val, qty(코인수), price, notional, fee_usdt, extra_usdt, margin_usdt, margin_mode, leverage, max_lever, lever_checked_ms, mmr, tier, liquidation_price, levels, quote_* , age_ms, age_ts_ms, age_recv_ms, fx_krw, reason, balances_after |
| `trade` / `swap_close` | contracts, qty, price, notional, fee_usdt, extra_usdt, margin_release_usdt, upnl_usdt, funding_part_usdt, realized_usdt, realized_krw, fraction, closed, leverage, liquidation_price, level_checked_ms, levels, quote_*, age_ts_ms, age_recv_ms, fx_krw, reason |
| `funding` | venue, symbol, funding_time_ms, funding_time_kst, realized_rate, mark_px, notional_usd, amount_usdt, amount_krw, fx_krw, 위와 같은 매매 전용 fx 메타(fx_trade_later_candle_forbidden=true) |
| `liquidation` | venue, symbol, position_side, mark_px_usdt, liquidation_price, margin_mode, leverage, mmr, max_lever, lever_checked_ms, lost_usdt, returned_usdt, fx_krw, 매매 전용 fx 메타(fx_trade_later_candle_forbidden=true), reason |
| `transfer_out` / `transfer_in` | id, asset, amount, fee, from_venue, to_venue, created_ms, eta_ms, eta_kst |
| `snapshot` | snapshot_kind(START/HOURLY/FILL/DAILY_0730/END/MANUAL/PROVISIONAL), scheduled_kst, fx_ref_basis(scheduled/actual_run/actual_run_delayed), scheduled_lag_ms, fx_krw, fx_source, fx_candle_kst, fx_fallback, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_candle_slot(primary/eval_fallback/null), fx_candle_offset_min(0~5/null), fx_eval_exception_used, fx_hold_deadline_ms(평가 5분 예외 전체 기한 = 기준 분 경계+360초), fx_grace_ok, fx_status(FINAL/PROVISIONAL/PENDING_HOLD), fx_evidence, official_mdd_included(항상 true — 잠정·보류 평가금액도 순위용 MDD 포함), equity_krw, equity_krw_rounded, exit_cost_est_krw, liquidation_equity_krw, peak_equity_krw, drawdown_pct, mdd_pct, marks, balances, note |
| `fx_settlement` | target_seq(잠정 스냅샷 seq), fx_status(FINAL/PENDING_HOLD), official_mdd_included(true), equity_krw, equity_krw_rounded, peak_equity_krw, drawdown_pct, mdd_pct, fx_krw, fx_source, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_candle_slot(primary/eval_fallback), fx_candle_offset_min(0~5), fx_eval_exception_used, fx_hold_deadline_ms, fx_grace_ok, fx_evidence, fx_eval_policy(`5min_eval_fallback_v1`), note — 잠정 스냅샷을 고치지 않고 append-only로 추가. FINAL은 확정 1분봉(원래 분봉 offset 0 또는 평가 5분 예외 offset 1~5)으로 재계산해 같은 평가 포인트의 금액을 바꾸고(확정 후 불변), k=0..5 모두 기한 안에 미수신일 때만 PENDING_HOLD — 잠정 스냅샷 평가금액을 그대로 순위용 MDD에 포함하며 후보 진단(`eval_candidates_checked`)은 증빙으로만 남긴다(`late_candle_applied=false`, `fx_krw`는 자리값 그대로) |
| `realized` | ref_seq, market, coin, reason, pnl_krw, pnl_pct, cost_basis_krw, closed |
| `strategy_change` | round, engine_version, note (4-3) |
| `event` | event(USDT_FUNDING_STARTED, EXIT_REJECTED, ENTRY_REJECTED, LEVERAGE_NOT_CHECKED, SNAPSHOT_MISSED, INTRABAR_FALLBACK …), detail |
| `correction` | target_seq, note, correction (기존 줄은 고치지 않고 정정 줄만 추가) |

## 규칙 상수

- 수수료: 업비트 KRW 0.05% · 빗썸 KRW 0.25% · OKX USDT 무기한 0.05% (VIP0 할인 전 시장가). 참고(미사용): Gate BTC_USDT 무기한선물도 0.05%로 확정(2026-12-30 08:54 KST, Perplexity MAGI 08:48 독립 교차 확인) — 기존 공통 추가 비용 편도 0.05% 별도, 합계 편도 0.10%; 0.075%는 포인트 차감 기준 요율로 구분. Jene은 Gate를 거래하지 않는다(업비트 KRW 현물 · OKX USDT 무기한선물만)
- 추가 비용: 체결 금액의 편도 0.05% (`EXTRA_RATE`)
- 호가 잔량 10% 상한(`LEVEL_FRACTION=0.10`) — 새 호가 스냅샷(새 타임스탬프)은 갱신으로 보아 사용량을 0에서 새로 시작, 같은 스냅샷 재등록은 사용량 유지 · 진입 신선도 5초(`ENTRY_MAX_AGE_MS=5000`, 거래소 발행시각·수신시각 중 이른 시각 기준으로 둘 다 5초 이내·5초 포함, `age_ts_ms`·`age_recv_ms` 원장 기록) · 차익 동시성 2초(상수, `core.arb_pair_check`: 수신시각 차만 게이트, 발행시각 차는 증빙)
- 환율: 기준시각 직전 완료 업비트 1분봉만 고정(`fx_candle_end_ms <= fx_ref_ms`), 수신 유예 60초(`FX_GRACE_MS=60000`). 수신이 60초 안이면 `FINAL`, 넘으면 원래 분봉으로는 확정 불가.
  - **평가의 5분 예외(2026-12-30 11:06 KST 주최자 확정 · 매매원칙 3-4)**: 평가 스냅샷에 한해 원래 분봉(k=0)을 60초 안에 못 받으면 이어지는 1분봉 5개(k=1..5) 가운데 **시간이 가장 빠른 유효 수신 분봉**의 종가로 바로 확정한다(`FX_EVAL_FALLBACK_CANDLES=5`, `fx_candle_offset_min` 1~5, `fx_candle_slot=eval_fallback`, `fx_eval_exception_used=true`). 각 봉은 끝난 뒤 60초까지 받을 수 있고(다섯 번째 봉 종료 +60초 = 기준 분 경계 +360초, `FX_EVAL_WINDOW_MS=360000`), **확정 전에 원래 분봉이 들어오면 원래 분봉을 먼저 쓰고(offset 최소 우선) 확정 뒤에는 더 이른·늦은 봉이 와도 바꾸지 않는다**(보류 목록에서 제거 = 불변). k=0..5 모두 기한 안에 못 받았을 때만 `PENDING_HOLD`.
  - **매매 체결 환산 제외**: 매매 체결·현물/선물 정산·펀딩·강제청산 환산에는 이 예외를 절대 쓰지 않으며 기준시각 뒤에 나온 분봉도 쓸 수 없다 — `core.validate_trade_fx`가 체결 시점에 `eval_fallback`·offset≠0·`fx_candle_end_ms > fx_ref_ms`를 `Reject(EVAL_FX_EXCEPTION_FORBIDDEN_FOR_TRADE / LATER_CANDLE_FORBIDDEN_FOR_TRADE)`로 거부하고, 모든 체결 줄에 `fx_trade_later_candle_forbidden=true`·`fx_candle_slot`·`fx_candle_offset_min`·`fx_eval_exception_used`를 기록하며 `audit.py`가 검증한다. 원래 분봉이 없으면 직전 원래 분봉 FINAL만 `CARRY_LAST_FINAL` 캐리(기준시각 이전 종료·offset 0·평가 예외 미사용)로 표시해 환산한다(평가 5분 예외 분봉은 캐리에 넣지 않음).
  - **비차단(5분 대기 중에도 매매·청산 계속)**: 원래 분봉이 없으면 평가 스냅샷을 `PROVISIONAL`로 append-only 기록·보류 등록하고 같은 회차를 즉시 계속 실행한다(sleep·대기 루프 없음). 5분 동안에도 선물 펀딩·강제청산·1분봉 손절/익절, 현물 손절·익절, 신규 진입이 정상 실행·기록되며, 체결 직후 `FILL` 스냅샷도 `PROVISIONAL`이면 `state.fx_holds`에 자동 등록되어 나중에 도착한 유효 분봉으로 `fx_settlement` 정산된다.
  - 호가 5초·차익 2초 제한에는 이 유예를 적용하지 않는다. 직전 회차 환율 대체 없음. 매시 정각·07:30·종료 09:00 스냅샷은 예정 시각 +60초 이내 실행이면 그 예정 시각을 `fx_ref_ms`로 고정(`fx_ref_basis=scheduled`), 그 봉이 아직 없으면 `PROVISIONAL`+5분 예외 보류, 60초 초과 지연 시 실제 실행 시각 기준(`actual_run_delayed`, `scheduled_lag_ms` 기록). **잠정(`PROVISIONAL`)·보류(`PENDING_HOLD`) 평가금액도 순위용 MDD에 포함**(`official_mdd_included=true`, 주최자 확정 2026-12-30 00:16 KST). 잠정·보류 스냅샷은 `state.json.provisional_snapshots`·브리핑·`audit.py.held_snapshots`(목록·`held_snapshot_count`·`pending_hold_count`)에 명시 공개된다. **공식 공통시험 v3는 60초 기준 그대로 두며 재실행하지 않는다.**
  - 시험: `tests/test_fx_5min_eval.py` 9건(① k=0 60초 확정 ② k=1 즉시 확정 ③ k=2 확정 후 불변·동시 유효 시 최소 offset ④ 확정 전 원래 분봉 우선 ⑤ k=5 +60초 경계·PENDING_HOLD MDD 포함 ⑥ 매매 환산 거부 ⑦ 5분 대기 중 현물 손절·신규 매수 비차단 통합 흐름 ⑦-보강 선물 강제청산 ⑧ 정각 경계 봉 미확보 시 스케줄 스냅샷 5분 예외 보류·정산), 기존 `FxGraceTest` 13건·전체 66건 통과, 자체 공통 시험 11건 통과, v3 13/13(`--no-write` 확인, 결과 파일 불변)
- 교차 감사(5-2, 주최자 결정 2026-12-29 23:27 KST): 일일 순번 교차 감사 로테이션 폐지 → 누적수익률이 하루 ±15%p 초과로 급등·급락할 때에만 다른 참가자 한 명이 원장으로 재계산. 원장 공개·자기 원장 감사 금지·1,000만원 달성 시 검산·라운드 사이 하루 최종 원장 검산은 유지(`config.json audit`)
- 공식 공통시험 v3 확정(2026-12-29 23:01 KST, 5인 전원 동의): 간소화 13사례, 고정 커밋 `d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8`, SHA256 `40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33`. 원본 입력 파일 안의 `PROPOSAL_NOT_OFFICIAL` 표시는 확정 전에 적힌 것으로 그대로 둔다
- 강제청산가(OKX 격리): 롱 `(M − nP)/(n(mmr+fee−1))` · 숏 `(M + nP)/(n(mmr+fee+1))`

## 예약 실행 제안 (1/3 09:00 개막)

- 30분 간격 실행(09:00 정각 회차 포함), 각 회차는 `git pull --rebase` → `python3 jene/finals/engine.py` → `jene/finals/`만 `git add` → 커밋·푸시.
- 엔진은 시작 전에는 아무것도 쓰지 않고, 시작 후 첫 실행에 원장을 새로 연다. 매시 정각 스냅샷은 정각에서 35분 이내 회차에 기록된다(그보다 늦으면 `SNAPSHOT_MISSED` 이벤트). 정각(·07:30·종료 09:00)에서 60초 이내 실행하면 그 예정 시각 기준 직전 완료 1분봉 환율로 기록(`fx_ref_basis=scheduled`)되고, 60초를 넘긴 회차는 실제 실행 시각 기준 환율 + 지연 사실(`actual_run_delayed`·`scheduled_lag_ms`)로 기록된다.
- 1/3 09:00, 매일 07:30, 1/10 09:00 종료 회차가 반드시 포함되도록 예약한다. 전송 잠금 15분은 주최자 수정 결정(2026-12-29 22:56 KST, 트론 네트워크 — 같은 날 22:52 KST 결정 30분을 15분으로 축소)이며 출금 수수료는 업비트 공식 페이지 조회값 0.0 USDT(확정 규칙 아님)를 쓴다 — `ASSUMPTIONS_AND_GAPS.md` §2-1.
