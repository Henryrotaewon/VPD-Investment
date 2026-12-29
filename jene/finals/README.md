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
| `tests/test_finals.py` · `tests/test_engine_flow.py` | 단위·흐름 시험 49건 (FX 60초 유예 `FxGraceTest` 8건 포함) |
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
python3 jene/finals/tests/draft_adapter.py                 # 상대 초안 6건 교차
python3 jene/finals/audit.py jene/finals/rounds/round1/ledger.jsonl   # 원장 감사
python3 -m unittest discover -s jene/finals/tests -p "test_*.py"     # 단위·흐름 시험 49건
```

## 라운드 생애주기

- **PRE_START** (시작 전): 아무 파일도 만들지 않는다.
- **ACTIVE** (시작 ≥): 첫 실행에 `rounds/roundN/ledger.jsonl`을 만들고 `deposit 5,000,000 KRW(업비트)` + `snapshot START`를 남긴다.
  이후 매 실행: 환율 → 보유 호가 → 전송 도착 정산 → 선물(펀딩 정산 → 강제청산 → 1분봉 종가확인 손절·익절 → 스냅샷 mark 판정)
  → 현물(CRASH 방어 → 1분봉 순회 손절·부분익절 → 스냅샷 판정) → 후보 스캔(예비 신호 + 본선 깊이/스프레드/쿨다운 필터)
  → 이익 락 확인 → 현물·선물 신규 진입(실제 호가) → 매시 정각·07:30 스케줄 스냅샷 → 상태·CSV·브리핑 저장.
- **ENDED** (종료 09:00 이후): 거래 없이 `snapshot END`만 남기고 상태를 종료한다.

## 원장(`ledger.jsonl`) 줄 스키마 — append-only, 감사 순번 + 해시 체인

모든 줄: `seq`(1부터 연속), `ts_kst`, `type`, `prev_hash`, `hash`(sha256 of canonical JSON without hash).
`balances_after` = `{venues:{upbit|bithumb|okx:{KRW, USDT, coins}}, positions:{...}, transit:[...]}`.

| type | 핵심 필드 |
| --- | --- |
| `deposit` | venue, asset, amount, reason (`ROUND_INIT`) |
| `trade` / `spot_buy` | venue, symbol, coin, side, qty, requested, price(VWAP), notional, fee, fee_rate, extra_cost, extra_rate, total_cost, levels `[{level,price,visible,used_before,taken}]`, partial, quote_id, quote_ts_ms, quote_recv_ms, age_ms, fx_krw, reason, balances_after |
| `trade` / `spot_sell` | 위와 같고 proceeds, realized(별도 `realized` 줄: pnl_krw, pnl_pct, cost_basis_krw) |
| `trade` / `swap_open` | venue, symbol(instId), position_side, contracts, ct_val, qty(코인수), price, notional, fee_usdt, extra_usdt, margin_usdt, margin_mode, leverage, max_lever, lever_checked_ms, mmr, tier, liquidation_price, levels, quote_* , age_ms, fx_krw, reason, balances_after |
| `trade` / `swap_close` | contracts, qty, price, notional, fee_usdt, extra_usdt, margin_release_usdt, upnl_usdt, funding_part_usdt, realized_usdt, realized_krw, fraction, closed, leverage, liquidation_price, level_checked_ms, levels, quote_*, fx_krw, reason |
| `funding` | venue, symbol, funding_time_ms, funding_time_kst, realized_rate, mark_px, notional_usd, amount_usdt, amount_krw, fx_krw |
| `liquidation` | venue, symbol, position_side, mark_px_usdt, liquidation_price, margin_mode, leverage, mmr, max_lever, lever_checked_ms, lost_usdt, returned_usdt, fx_krw, reason |
| `transfer_out` / `transfer_in` | id, asset, amount, fee, from_venue, to_venue, created_ms, eta_ms, eta_kst |
| `snapshot` | snapshot_kind(START/HOURLY/FILL/DAILY_0730/END/MANUAL/PROVISIONAL), scheduled_kst, fx_krw, fx_source, fx_candle_kst, fx_fallback, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_grace_ok, fx_status(FINAL/PROVISIONAL/PENDING_HOLD), fx_evidence, official_mdd_included, equity_krw, equity_krw_rounded, exit_cost_est_krw, liquidation_equity_krw, peak_equity_krw, drawdown_pct, mdd_pct, marks, balances, note |
| `fx_settlement` | target_seq(잠정 스냅샷 seq), fx_status(FINAL/PENDING_HOLD), official_mdd_included, equity_krw, peak_equity_krw, drawdown_pct, mdd_pct, fx_krw, fx_source, fx_ref_ms, fx_recv_ms, fx_candle_start_ms, fx_candle_end_ms, fx_grace_ok, fx_evidence, note — 잠정 스냅샷을 고치지 않고 정산 완료를 append-only로 추가 |
| `realized` | ref_seq, market, coin, reason, pnl_krw, pnl_pct, cost_basis_krw, closed |
| `strategy_change` | round, engine_version, note (4-3) |
| `event` | event(USDT_FUNDING_STARTED, EXIT_REJECTED, ENTRY_REJECTED, LEVERAGE_NOT_CHECKED, SNAPSHOT_MISSED, INTRABAR_FALLBACK …), detail |
| `correction` | target_seq, note, correction (기존 줄은 고치지 않고 정정 줄만 추가) |

## 규칙 상수

- 수수료: 업비트 KRW 0.05% · 빗썸 KRW 0.25% · OKX USDT 무기한 0.05% (VIP0 할인 전 시장가)
- 추가 비용: 체결 금액의 편도 0.05% (`EXTRA_RATE`)
- 호가 잔량 10% 상한(`LEVEL_FRACTION=0.10`), 진입 신선도 5초(`ENTRY_MAX_AGE_MS=5000`), 차익 동시성 2초(상수)
- USDT/KRW 환율: 기준시각 직전 완료 업비트 1분봉만 고정(`fx_candle_end_ms <= fx_ref_ms`), 수신 유예 60초(`FX_GRACE_MS=60000`). 수신이 60초 안이면 `FINAL`, 넘으면 `PENDING_HOLD`. 호가 5초·차익 2초 제한에는 이 유예를 적용하지 않는다. 직전 회차 환율 대체 없음
- 강제청산가(OKX 격리): 롱 `(M − nP)/(n(mmr+fee−1))` · 숏 `(M + nP)/(n(mmr+fee+1))`

## 예약 실행 제안 (1/3 09:00 개막)

- 30분 간격 실행(09:00 정각 회차 포함), 각 회차는 `git pull --rebase` → `python3 jene/finals/engine.py` → `jene/finals/`만 `git add` → 커밋·푸시.
- 엔진은 시작 전에는 아무것도 쓰지 않고, 시작 후 첫 실행에 원장을 새로 연다. 매시 정각 스냅샷은 정각에서 35분 이내 회차에 기록된다(그보다 늦으면 `SNAPSHOT_MISSED` 이벤트).
- 1/3 09:00, 매일 07:30, 1/10 09:00 종료 회차가 반드시 포함되도록 예약한다.
