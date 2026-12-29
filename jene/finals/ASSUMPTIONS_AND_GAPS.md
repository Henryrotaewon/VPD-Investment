# 📋 Jene 본선 1라운드 — 구현 내역 · 미구현/가정 공개 · 외부 확정 필요 사항

기준: **본선 1라운드 아레나 매매원칙 (확정)**(2026-12-28) + **[공지] 예비 라운드 종료 및 본선 일정 변경 안내**(`4441dd2a-9077-818b-b340-e80a5ee1382c`, 2026-12-29 09:01 KST) + 회람 8항 + **추가 회람 `AURORA-COMMON-CLARIFICATION-20261229-v1` ①~③**(노션 공지 2026-12-29 20:36 KST) — **`AURORA-FINAL-RECONFIRM-20261229-2049`(2026-12-29 20:49 KST) 최종 확정 반영 완료**(5인 전원 동의·주최자 최종 결정, 원안 유지·Claude 보완 제안 2건 미포함) + **추가 회람 `AURORA-LEAN-COMMON-AUDIT-20261229-v3`(노션 회람 2026-12-29 22:35 KST) 검토·독립 검산 완료 — 후보안, 공식 채택 전**. + **주최자 최종 일반화 확정(2026-12-29 22:58 KST): 각 거래소 간 입출금 네트워크 연결만 되어 있으면 모든 입출금 시간 15분**.
마감: **2027-01-01(금) 18:00** 추가 거래소 수수료표 · **2027-01-02(토) 18:00** 공통 시험 통과·가정 공개·최종 확정. (v3 회람 권고 회신 12/30 18:00 KST)
개막: **2027-01-03(일) 09:00 KST** · 종료 2027-01-10(일) 09:00 KST.

---

## 1. 구현 완료 (원칙 조항별 대응)

| 원칙 | 요구 | 구현 | 증거(파일·시험) |
| --- | --- | --- | --- |
| 1-1 | 라운드마다 새 원장, 500만원 전액 현금 | `rounds/roundN/` 별도 원장·상태. 시작 시각 첫 실행에 `deposit 5,000,000 KRW(업비트)` + `START` 스냅샷. 시작 전(`PRE_START`)에는 파일을 만들지 않음 | `engine.open_round`, `test_open_round_starts_with_5m_cash_and_start_snapshot`, `test_pre_start_creates_no_files` |
| 1-2~1-4 | 통합 원장·음수 잔고 불허·없는 코인 매도 불가 | `core.Book` 단일 원장(upbit/bithumb/okx). 현금/USDT/코인/증거금 부족 시 `Reject`로 거래 거절, 잔고 변동 없음 | `test_insufficient_cash_and_coin_rejected`, `test_insufficient_margin_rejected`, 공통시험 8번 |
| 1-5 | 거래소 간 이동 중 잠금·수수료 | `Book.transfer` 즉시 출발 잔고 차감 → `transit`(평가에 1회만 계상) → `eta` 도착 시 입금. USDT TRC-20 **15분 잠금 = 주최자 최종 일반화 확정(2026-12-29 22:58 KST 원문: “이렇게 정하자. 각 거래소간 입출금 네트워크 연결만 되어있다면 모든 입출금 시간은 15분으로 정하자” — 각 거래소 간 입출금 네트워크 연결만 되어 있으면 모든 입출금 시간 15분, §2-1; 22:56 결정 15분·22:52 결정 30분을 이어받은 최종 기준)**, 업비트→OKX 경로는 OKX 공식 안내상 Tron(TRC20) 입금 지원으로 연결 확인, 출금 수수료는 업비트 공식 페이지 조회값 0.0 USDT(확정 규칙 아님 — §2-1) | `test_transfer_lock_and_single_count`, 공통시험 9번 |
| 2-1 | 실제 호가 체결 | Upbit/OKX 실제 호가 스냅샷(`market.upbit_quotes`·`okx_quote`) → 매수=매도호가, 매도=매수호가 단계 소화(`QuoteBook.walk`) | `test_multi_level_10pct_cap_and_fees`, 공통시험 1번 |
| 2-2 | 같은 상품 시세(대체 시세 예외 미사용) | OKX USDT 무기한선물 시세·마크·펀딩만 사용. 바이낸스 선물 예외 미사용 | config `perp.venue=okx` |
| 2-3 | 호가 잔량 10% 상한·갱신 전 재사용 금지 | 단계 가격마다 `0.10×표시잔량`까지. 같은 호가 스냅샷 안에서는 여러 주문의 사용량을 누적해 10%를 넘기지 않는다(갱신 전 재사용 금지). **새 호가 스냅샷(새 타임스탬프·새 quote_id)을 받으면 '호가 갱신'으로 보아 사용량을 0에서 새로 시작**한다(v3 `spot-depth-no-reuse` 기대와 일치 — 같은 가격·잔량이어도 새로 받은 호가는 갱신) | `QuoteBook.put/walk`, `test_reuse_blocked_until_book_refresh`, v3 `spot-depth-no-reuse` |
| 2-4 | 차익거래 2초 동시성 | 차익거래 미사용(해당 없음). 상수 `ARB_SIMULTANEITY_MS=2000` 유지. **회람 ①·감사 보완 1항**: 동시성은 **수신시각 차 2초 이하**만 게이트(`core.arb_pair_check`), 거래소 발행시각 차이는 공통 조건이 아니므로 판정에 쓰지 않고 `ts_skew_ms` 증빙으로만 남긴다. 각 호가는 `recv_ms`·`ts_ms` 모두 기록 | `core.arb_pair_check`, `test_arb_pair_check_recv_skew_and_publish_skew_evidence`, v3 `quote-freshness-and-pair-skew` |
| 2-5 | 5초 초과 호가 신규 진입 금지 | `walk(is_entry=True, max_age_ms=5000)` — 나이는 **거래소 발행시각(ts)과 수신시각(recv) 중 이른 시각 기준**(둘 다 5초 이내, 정확히 5초 포함). 모든 체결 줄에 `quote_ts_ms`·`quote_recv_ms`·`age_ms`·`age_ts_ms`·`age_recv_ms` 기록. 청산은 예외. **FX 60초 유예(`FX_GRACE_MS`)는 호가 5초 제한에 적용하지 않는다** | `QuoteBook.walk`, `test_quote_age_uses_publish_and_receive_times`, `test_stale_quote_entry_blocked_but_exit_allowed`, `test_fx_grace_never_extends_quote_5s_freshness` |
| 3-1 | 확정 VIP0 수수료표 | 업비트 KRW 0.05% · 빗썸 KRW 0.25% · OKX USDT 무기한 0.05% (`config.fees`, `core.FEE_RATES`) | `test_fee_config_matches_confirmed_table`, `test_bithumb_fee_025pct` |
| 3-2 | 편도 0.05% 추가 비용 | 체결 금액마다 수수료와 별도로 `extra = notional×0.0005` 차감·원장 기록 | 공통시험 1·4·5·11번 |
| 3-3 | 펀딩비·유지증거금·강제청산·배율 한도·확인 시각 | OKX `funding-rate-history`의 `realizedRate`·`fundingTime`으로 정산(숏 수취·롱 지급 부호 검증). `position-tiers`에서 계약 수가 속한 구간의 `mmr`·`maxLever` 조회, `lever_checked_ms` 원장 기록, 조회 실패 시 진입 안 함. OKX 격리 청산가 공식(롱/숏) | `test_short_open_funding_close_accounting`, `test_long_pays_positive_funding_and_lot_floor`, `test_isolated_liquidation_loses_margin_only`, `test_leverage_guards`, `test_enter_perp_without_leverage_tier_is_blocked` |
| 3-4 | 공통 USDT/KRW 환율 | **회람 ③ 반영**: 평가·체결 기준시각(`ref_ms`)에 해당하는 **직전 완료 업비트 KRW-USDT 1분봉 종가만 고정**(`fx_candle_end_ms <= fx_ref_ms`, 분 단위 경계 봉만; 예 09:00 기준 08:59~09:00 봉, 09:00~09:01 후속 봉·이전 봉 거부). 수신시각 `fx_recv_ms`가 `ref_ms + FX_GRACE_MS(60초)` 이내면 `fx_status=FINAL`(정산 허용), 넘으면 `PENDING_HOLD`. 업비트 호출 장애(예외) 증빙 시에만 빗썸 USDT_KRW 티커 폴백(오류 증빙 기록). **직전 회차 환율 폴백 대체 제거.** **감사 보완 2항**: 매시 정각·매일 07:30·종료 09:00 스케줄 스냅샷은 **예정 시각 +60초 이내 실행이면 `scheduled_kst`를 `fx_ref_ms`로 재조회**해 직전 완료 1분봉 고정(`fx_ref_basis=scheduled`), 60초 초과 지연 시 실제 실행 시각 기준(`actual_run_delayed`, `scheduled_lag_ms` 기록 — 경계 시각 시세는 소급 재현 불가). 지연 시 잠정 스냅샷(`PROVISIONAL`)을 append-only로 남기고, 유예 안에 고정 봉을 받으면 `fx_settlement`(FINAL)로, 60초를 넘기면 `fx_settlement`(`PENDING_HOLD`)로 닫는다. 메타: `fx_ref_ms`·`fx_recv_ms`·`fx_candle_start_ms`·`fx_candle_end_ms`·`fx_grace_ok`·`fx_status`·`fx_source`·`fx_evidence`·`fx_ref_basis`·`scheduled_lag_ms` | `market.select_fx_candle`, `market.build_upbit_fx`, `market.FinalsMarket.fx_previous_close`, `core.Book.snapshot/settle_fx_hold`, `engine.get_fx/settle_fx_holds/fx_for_boundary/scheduled_snapshots/finalize_end`, `FxGraceTest` 13건, v3 `fx` 3사례 |
| 4-1 | 공통 시험(재고 부족·전송 잠금·한쪽 체결·강제청산 포함) | `jene/finals/common_test/cases.json` 11건 + 하네스 `run.py`. 추가로 상대 공개 초안 6건을 어댑터로 교차 통과 | `CommonTestHarnessTest` (11건 + 초안 6건) |
| 5-1 | append-only 원장, 감사 순번, 호가·수신 시각·잔고·환율·펀딩·청산 스냅샷 | `core.Ledger`: `seq` 연속 + `prev_hash` 해시 체인(sha256). 거래 줄마다 사용 호가 단계 `[가격, 잔량, 체결량]`, `quote_ts_ms`, `quote_recv_ms`, `age_ms`, `fee`, `extra_cost`, `balances_after`. 스냅샷 환율 메타 `fx_ref_ms/fx_recv_ms/fx_candle_start_ms/fx_candle_end_ms/fx_grace_ok/fx_status/fx_source/fx_evidence`. 잠정 스냅샷 정산은 기존 줄을 고치지 않고 `fx_settlement` 새 줄(`target_seq`)로만 추가. 정정은 `append_correction`으로 새 줄만 추가 | `test_hash_chain_and_tamper_detection`, `test_correction_row_is_appended_not_edited`, `test_provisional_then_final_settlement_updates_mdd_chain`, `audit.py` |
| 6-5 | MDD 스냅샷(시작·매시 정각·체결 직후·07:30·종료 09:00) | **회람 ② 점검 완료**: 다섯 종류 모두 같은 `Book.snapshot` 경로로 동일 `peak_equity_krw`·`drawdown_pct`·`mdd_pct` 시계열에 포함. `Book.snapshot(kind)` → `equity_krw`, `peak_equity_krw`, `drawdown_pct`, `mdd_pct`, `fx_krw`, `marks`, `balances`. 스케줄 기록기 `scheduled_snapshots`·`finalize_end`. 종류: START/HOURLY/FILL/DAILY_0730/END (`PROVISIONAL`은 `official_mdd_included=false`로 공식 사슬 제외, `fx_settlement` FINAL 정산 시 같은 시계열에 편입). **감사 보완 4항**: 잠정·보류 스냅샷은 `state.json.provisional_snapshots`·브리핑·`audit.py.excluded_snapshots`(제외 목록·정산 상태)에 명시 공개 — 조용한 누락 없음 | `test_scheduled_hourly_and_0730`, `test_finalize_end_snapshot`, `test_mdd_chain`, `test_provisional_then_final_settlement_updates_mdd_chain`, `test_pending_hold_snapshot_excluded_from_mdd_and_audit_ok`, `test_provisional_snapshots_disclosed_in_state_and_briefing`, v3 `daily-rank-flip` |
| 4-3 | 전략 변경 기록 | `--log-change "..."` → 원장에 `strategy_change` 줄 추가 | `engine.record_strategy_change` |
| 감사 | 누구나 재계산 | `audit.py`: 해시 체인 + 잔고·포지션 replay + 스냅샷 평가·낙폭·MDD 재계산(1원·0.001%p) | `audit_rows`를 모든 공통 시험에 적용 |

**시험 결과 요약 (2026-12-29 22:57 KST 실행)**
- 단위·흐름 시험: `python3 -m unittest discover -s jene/finals/tests -p "test_*.py"` → **56건 전부 통과** (v3 검산·호가 발행/수신 나이·예정 시각 고정 환율·잠정 공개 시험 7건 추가, 기존 49건 유지)
- 공통 시험 하네스: `python3 jene/finals/common_test/run.py` → **11건 전부 통과** (원장 해시체인·감사 포함 45개 기대값)
- **v3 간소화 공통시험 독립 검산**: `python3 jene/finals/common_test/run_v3_lean.py` → **13/13 통과** (기본 11 + 예외 2), 불일치 0 · 미지원 0. 입력 SHA256 `40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33` 일치(고정 커밋 `d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8`) → `common_test/v3_lean_result.json`. **후보안(AURORA-LEAN-COMMON-AUDIT-20261229-v3)에 대한 독립 검산이며 공식 합격 선언이 아니다**
- 상대 초안 교차: `jene/finals/tests/draft_adapter.py`(Claude 공개 초안 `claude_round2/common_test/cases.json`) → **6건 전부 1원 안 통과**
- 라이브 프로브(2026-12-29 20:45 KST): 업비트 KRW-USDT 1분봉 고정 조회 → 20:44~20:45 봉 종가 1,346.0원, `fx_ref_ms` 20:45:30.847 · `fx_recv_ms` 20:45:31.007(+160ms) · `fx_grace_ok=true` · `fx_status=FINAL`. 업비트 KRW-BTC 호가 30단계 수신, OKX BTC-USDT-SWAP 호가 20단계·seqId, OKX 스왑 558종목, BTC 구간표 tier1 mmr 0.004·maxLever 100, 펀딩 이력 realizedRate 수신 — 모두 HTTP 200.
- 실시간 스캔 프로브: 후보 60 · 통과 0 (PUNDIX 63.2점 SCORE_LOW, TRUST 스프레드 0.778% SPREAD_WIDE) — 새 문턱(65점·0.35%)이 의도대로 작동.

---

## 2. 미구현·가정 공개 (4-2) — 숨은 가정 없음

### 2-1. 전송(1-5) 관련
- **[주최자 최종 확정 2026-12-29 22:58 KST] 원문 그대로**: `"이렇게 정하자. 각 거래소간 입출금 네트워크 연결만 되어있다면 모든 입출금 시간은 15분으로 정하자"` — **거래소 쌍을 특정하지 않는 일반 기준**: 각 거래소 간 입출금 네트워크 연결만 되어 있으면 모든 입출금 시간을 15분으로 정한다(자체 '가정'이 아닌 주최자 확정 기준 — `config.transfers.lock_minutes=15.0`). 같은 날 22:52 KST 주최자 결정 원문 `"업비트-바이낸스간 입출금 가능 (주최자 결론), 트론 네트워크 기준 예상도착시간 없지만 30분으로 정함"`과 22:56 KST 수정 결정 원문 `"너무 보수적이지 않나 싶긴해. 15분으로 확 줄이자"`를 이어받은 **최종 결론**이다(30분 → 15분 → 모든 거래소 쌍의 네트워크 연결 기준으로 일반화).
  - 반영: ① 모든 거래소 간 입출금은 **네트워크 연결만 되어 있으면 15분**으로 확정. ② Jene 엔진의 전송 경로 **업비트→OKX**(OKX USDT 무기한선물 증거금용 USDT TRC-20, 한 방향)는 **OKX 공식 안내상 USDT Tron(TRC20) 입금 지원·예상 도착 “~ 1 minute”**(OKX Learn 「USDT One Way Convert」, 2026-12-29 22:53 KST 조회)으로 **네트워크 연결이 확인**되어 **전송 잠금 15분 확정 적용**. ③ 출금 수수료는 주최자 언급이 없었으므로 **확정 규칙으로 적지 않고**, 아래의 조사 사실·미확인과 구분해 기록한다.
- **거래소 쌍(pair) 확인 요청 — 해소(2026-12-29 22:58 KST)**: 22:52·22:56 KST 결정 문구는 **업비트–바이낸스 간**만 언급해 OKX 포함 여부 확인이 필요했으나, 22:58 KST 주최자 최종 기준이 **“각 거래소 간 입출금 네트워크 연결만 되어 있으면 모든 입출금 시간 15분”**으로 일반화되어 이 확인 요청은 **해소**됐다. Jene 경로 업비트→OKX USDT TRC-20은 OKX 공식 안내상 USDT Tron(TRC20) 입금이 지원되므로 **네트워크 연결이 확인된 경로**다 → `transfers.enabled=true` 유지·전송 잠금 15분 확정 적용(미포함 시 `transfers.enabled=false`로 현물만 전환하던 예비 조건은 더 이상 대기 사항이 아니다).
- **TRC-20 출금 수수료 — 조사 근거(확정 아님, 0 USDT 단정 금지)**: 업비트 고객센터 「수수료 안내 > 입출금 수수료」(`https://www.upbit.com/service_center/fees?tab=dtw_fees`, **2026-12-29 22:49 KST 조회**) 표에 USDT Tron — 입금수수료 무료, **출금수수료 0.0 USDT** 표기(출금 최소 0.000001 USDT · 입금 최소 3.0 USDT; 같은 표에서 Ethereum 4.0 · Kaia/Aptos 0.1 USDT). 이는 **조회 시점의 업비트 공식 페이지 값**이며 주최자 확정·변동 없음 보장이 아니다. 엔진은 우선 `withdrawal_fee_usdt=0.0`으로 계산하되, 출금 직전 페이지 값이 다르면 그 값으로 바꿔야 한다. **OKX 측 출금·입금 수수료는 미확인**(OKX 공개 API `/api/v5/asset/currencies`는 인증키 요구 50103로 조회 불가; 우리 전송은 업비트 출금 한 방향이라 OKX 출금 수수료는 해당 없음).
- **전송 소요 시간 근거**: 트론(TRC-20) 공식 예상 도착시간은 없음(주최자 결론과 일치). 참고로 OKX 공식 Learn 「USDT One Way Convert」(2026-07-17 게시, 2026-12-29 22:53 KST 조회) 표는 Tron(TRC20) 입금 도착 “~ 1 minute”, 업비트 고객센터는 입금 반영 시간을 “컨펌 수·네트워크 상황에 따라 달라진다”고만 안내. **실측 전송 기록은 없음** — 잠금 시간은 위 주최자 최종 확정 기준(각 거래소 간 네트워크 연결 시 15분)을 그대로 쓰고, 도착 전에는 절대 쓰지 않는다.
- **입출금 중단(지갑 점검) 코인 자동 감지 미구현** → USDT는 현재 정상이나, 전송 직전 수동 확인 필요.
- 업비트 원화 입금 후 72시간 출금 제한 등 계정 제약은 반영하지 않음(시작 시점 이미 제약 없는 상태로 가정 — Claude 공개 가정과 동일).
- 전송은 **USDT → OKX** 한 방향만 사용(선물 증거금 확보용). 역방향(OKX→업비트) 미구현.

### 2-2. 선물 리스크(3-3)
- **OKX USDT 무기한선물만** 사용. 바이낸스 선물·대체 시세 예외(2-2) 미사용. Gate 등 추가 거래소 미사용(수수료표 미제출).
- **격리 증거금** 모드(OKX 공식). 강제청산은 **부분 청산 없이 해당 포지션 증거금 전액 손실**로 처리(불리한 쪽 보수 처리).
- 청산가 공식의 수수료율은 OKX taker 0.05%만 반영(추가 비용 0.05% 미포함 — OKX 공개 공식 그대로).
- 유지증거금률·최대배율은 `position-tiers`에서 **계약 수가 속한 구간**의 값. 같은 포지션의 구간 변경(증거금 추가/축소)은 미구현. 조회 시각은 진입마다 기록.
- 펀딩 정산 시점 가격: `fundingTime` 이하 마지막 OKX 1분봉 종가(없으면 현재 mark) — 실제 정산은 거래소 내부 가격. 미세 오차 가능.
- 펀딩 누계는 포지션 평가에 포함(격리: 증거금+미실현+펀딩누계, 청산 시 정산).
- **펀딩 정산 직전·직후의 펀딩률 변경/미정산 캐리오버**는 미구현(OKX는 확정 realizedRate만 사용).

### 2-3. 체결·호가(2조)
- 호가는 회차 시작 시점 스냅샷(Upbit orderbook, OKX books sz=20)만 사용. 같은 회차 안에서 호가가 바뀌는 것은 반영하지 않음(다음 회차에 새 호가).
- **부분 체결 허용**: 10% 잔량 상한으로 요청보다 적게 체결되면 체결된 만큼만 기록하고, 남은 수량은 다음 회차에 새 호가로 재시도(동일 호가 재사용 금지).
- 스냅샷 호가 깊이는 OKX 20단계·Upbit 30단계. 그 밖 깊이는 보지 않음.
- 5초 신선도는 **거래소 발행시각(`ts_ms`)·수신시각(`recv_ms`) 중 이른 시각 기준**(둘 다 5초 이내, 5초 포함)이며 진입에만 적용(청산은 예외 — 원칙 2-5 "새로 진입"). 원장에 `quote_ts_ms`·`quote_recv_ms`·`age_ms`·`age_ts_ms`·`age_recv_ms`를 남긴다.
- 10% 잔량 한도는 **새 호가 스냅샷(새 타임스탬프)마다 새로 시작**하고, 같은 스냅샷 재등록은 사용량을 유지한다(갱신 전 재사용 금지).
- 우리 주문이 시장에 미치는 영향(자기충격), API 지연은 추가로 반영하지 않음(호가 10% 상한이 사실상 흡수).
- 호가 조회 실패·타임아웃 시 그 종목은 거래하지 않고 다음 회차로 넘김(이벤트 기록).

### 2-4. 평가·환율·MDD(3-4·5-1·6-5)
- **평가금액은 mark-to-market**: 현물은 최우선 매수호가(없으면 최근 티커), 선물은 OKX mark price(또는 최신 mark), USDT는 환율 곱. **전량 청산 비용은 차감하지 않는다.**
  원칙 6-2 문구("모두 팔았을 때 비용을 빼고 남는 돈")와 해석이 갈릴 수 있어, 스냅샷마다
  `exit_cost_est_krw`(수수료+추가비용 추정)·`liquidation_equity_krw`(= equity − 추정비용)를 **함께 기록**한다.
  공통 시험의 '평가' 기대값은 비용 미차감 기준(USDT×환율)과 일치한다. → **1/2 18:00 단일 기준 확정 요청**.
- 환율(회람 ③ 반영): 평가·체결 기준시각(`ref_ms` = 각 회차 실행 시각)에 해당하는 **직전 완료 업비트 KRW-USDT 1분봉 종가만 고정**한다(봉 종료 `fx_candle_end_ms <= fx_ref_ms`, 그 분 경계의 봉만; 후속 분봉·이전 봉·시각 소급 금지). 수신시각이 기준시각 + 60초(`FX_GRACE_MS`) 이내면 `FINAL`, 넘으면 `PENDING_HOLD`이며 **직전 회차 환율 폴백 대체는 제거**했다.
  - 기준시각 직전 완료 봉을 아직 못 받으면 그 회차는 거래·공식 스냅샷을 멈추고 잠정 스냅샷(`fx_status=PROVISIONAL`, `official_mdd_included=false`)만 append한다. 유예 60초 안에 같은 기준시각의 고정 봉을 받으면 `fx_settlement`(FINAL)로 평가를 다시 계산해 고점·낙폭·MDD 사슬에 편입하고, 60초를 넘기면 `fx_settlement`(`PENDING_HOLD`)로 닫아 공식 순위 MDD에서 제외한다(임의·직전 환율로 확정하지 않음).
  - 잠정 스냅샷의 자리값 `fx_krw`는 직전 FINAL 환율(없으면 0)을 쓰되 `fx_status=PROVISIONAL`·`fx_source=provisional_placeholder:*`로 표시하며, `FINAL`이나 공식 MDD에는 절대 쓰지 않는다.
  - 업비트 호출이 예외로 실패한 경우(장애 증빙)에만 빗썸 USDT_KRW 티커로 대체하고 `fx_evidence.upbit_error`를 남긴다. 업비트가 응답했는데 해당 분 봉이 아직 없으면 빗썸으로 대체하지 않고 보류한다.
  - `scheduled_kst`(매시 정각·07:30·종료) 스냅샷 — **감사 보완 2항 반영**: 예정 시각 +60초 이내 실행이면 그 **예정 시각을 기준시각(`fx_ref_ms`)으로 재조회**해 직전 완료 1분봉을 고정한다(FINAL, `fx_ref_basis=scheduled`, `scheduled_lag_ms`). 매시는 정각에서 35분 안에 실행된 회차가 대상이며(35분 초과 시 `SNAPSHOT_MISSED` 이벤트, 소급 기록 없음), 07:30은 07:30 이후 3시간 안, 종료 09:00은 종료 이후 첫 실행이다. **예정 시각 +60초를 넘긴 실행은 그 경계 봉을 유예 안에 받을 수 없고 경계 시각의 시세도 소급 재현할 수 없어, 실제 실행 시각 기준 `fx_info`로 평가하고 `fx_ref_basis=actual_run_delayed`·`scheduled_lag_ms`·`ts_kst`(실제 시각)를 원장에 남긴다** — 필수 스냅샷을 잠정 누락하지 않기 위해서다. `audit.py`는 `PROVISIONAL`/`PENDING_HOLD` 스냅샷을 공식 MDD 사슬에서 제외하고 `excluded_snapshots`(제외 목록·정산 상태)로 공개하며, `fx_settlement`(FINAL)의 재계산 평가·낙폭·MDD와 유예 준수(`fx_recv_ms <= fx_ref_ms + 60000`, `fx_candle_end_ms <= fx_ref_ms`)를 검증한다. 결과에 `fx_settled`·`pending_hold`·`provisional_unsettled`·`excluded_snapshots`·`official_mdd_pct`를 남긴다.
- 환율·호가·시세 조회 실패 시 그 회차는 신규 진입을 하지 않거나(OKX 실패) 회차 자체를 중단(업비트 자체 실패).
- **매시 정각 스냅샷**은 자동 실행 회차가 정각에서 35분 안에 돌 때 기록한다(`scheduled_kst`에 정각 기록, `ts_kst`는 실제 기록 시각). 35분을 넘기면 `SNAPSHOT_MISSED` 이벤트만 남고 소급 기록하지 않는다.
- **07:30 스냅샷**은 07:30 이후 첫 실행(3시간 안)에 기록.
- **종료 09:00 스냅샷**은 종료 시각 이후 첫 실행에 기록하고, 그 시각 이후에는 신규 거래·청산을 하지 않는다(종료 시점 보유 포지션은 평가만). 3분 전 전량 청산 같은 선행 청산은 구현하지 않음.
- MDD는 시작(500만원) + 매시 정각 + 체결 직후 + 07:30 + 종료 스냅샷 **모두**의 고점 대비 최대 하락률(기존 회람 3번 확정 기준 + 07:30 포함 — 더 보수적). **추가 회람 ②와 일치**: 다섯 종류의 필수 평가 스냅샷이 같은 `Book.snapshot` 시계열·같은 고점 대비로 계산된다(`official_mdd_included=true`인 FINAL 스냅샷·FINAL 정산만 포함).
- 세금·환전 스프레드(USDT/KRW 매매 스프레드는 실제 호가로 반영)는 없음.

### 2-5. 공통 시험(4-1)
- **공식 공통 시험 묶음은 아직 배포·확정되지 않았다.** 우리 자체 11건(`common_test/cases.json`)으로 검증했고, 상대 공개 초안(Claude 6건)도 우리 계산기로 1원 안에 통과한다. 공식 묶음이 나오면 `common_test/run.py` 형식으로 그대로 넣어 재통과시킨다.
- **v3 간소화 공통시험(회람 후보안) 독립 검산 13/13 통과**: `common_test/run_v3_lean.py` → `common_test/v3_lean_result.json`. 입력은 노션 회람 `AURORA-LEAN-COMMON-AUDIT-20261229-v3`(2026-12-29 22:35 KST)가 링크한 고정 커밋 `d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8`의 `common_fixture_v3_lean_draft.json` 원본 바이트(저장소 내 `common_test/v3_lean_fixture.json`, **SHA256 `40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33` 일치 확인**). 결과 파일 상태는 **`CANDIDATE_INDEPENDENT_CROSSCHECK_NOT_OFFICIAL`** — 주최자 채택·공식 합격 선언이 아니다.
- v3 어댑터가 한 해석(결과 파일 `adapter_notes`에 공개): (가) 10% 잔량 한도는 새 호가 스냅샷마다 새로 시작(같은 스냅샷 재등록은 사용량 유지 — 이번에 `QuoteBook.put`을 이 해석으로 맞쳤다), (나) v3는 요청 전량이 10% 한도 안에서 소화돼야 체결(아니면 blocked)이므로 어댑터가 가용 10% 잔량을 먼저 계산하고 미달이면 거절로 처리(실엔진 `Book`은 부분 체결을 허용하지만, 엔진은 진입 전 깊이 점검으로 전량 체결 가능한 주문만 낸다), (다) "신호 후 수신"은 `receipt > signal`로 판정(실엔진은 스캔 뒤 호가 조회로 구조적 충족), (라) 전송은 거래소 규약대로 수수료를 보내는 수량에서 차감(qty 2 − 0.01 = 도착 1.99)해 `core.Book.transfer(amount=1.99, fee=0.01)`로 옮겼다.
- 우리 계산기가 제공하는 원장 표준 필드는 `README.md`의 "원장 줄 스키마" 참조.

### 2-6. 전략 규칙에서 나온 가정
- 라운드 이익 락(+15% 신규 중지, +22% 전량 청산)은 **전략 규칙**이지 계산 방식이 아니다. 전량 청산도 실제 호가로 체결한다.
- 국면 판정·신호 점수는 예비 엔진의 검증된 함수(읽기 전용 재사용)와 동일하며, VPD 가중치 0%라 스캔 신선도에 따른 차이는 없다.

### 2-7. 추가 회람 `AURORA-COMMON-CLARIFICATION-20261229-v1` ①~③ 대응 현황 — **`AURORA-FINAL-RECONFIRM-20261229-2049`(2026-12-29 20:49 KST) 최종 확정 반영 완료**

| # | 회람 항목 | 대응 | 상태 |
| --- | --- | --- | --- |
| ① | 차익거래 호가 동시성 (§2-4, §2-5): 수신시각 차 2초 이하, 각 호가 독립 5초 이하·신호 후 수신, 원본 타임스탬프·수신시각 증빙 | 차익거래 미사용(1R). 상수 `ARB_SIMULTANEITY_MS=2000` 유지, 진입 호가는 발행·수신 중 이른 시각 기준 5초 포함, 동시성은 수신 차 2초만 게이트(`core.arb_pair_check`), 모든 체결 줄에 `quote_ts_ms`·`quote_recv_ms`·`age_ms`·`age_ts_ms`·`age_recv_ms` 기록 | **일치 · 최종 확정 반영 완료** |
| ② | 순위용 MDD (§5-1, §6-5): 시작 500만원·매시 정각·체결 직후·07:30·종료 09:00 전부를 동일 시계열 고점 대비 최대 하락률로 | 다섯 종류 모두 `Book.snapshot` 한 경로로 동일 시계열에 포함(07:30 포함) | **일치 · 최종 확정 반영 완료** |
| ③ | USDT/KRW 환율 수신 유예 (§3-4, §6-1): 기준시각 직전 완료 업비트 1분봉만 고정, 기준시각 +60초까지 수신·정산, 호가 5초·차익 2초에는 미적용, 후속 봉·시각 소급·임의 환율 금지, 지연 시 잠정 스냅샷·정산 완료 append-only, 유예 초과 시 잠정 보류 | `FX_GRACE_MS=60000`·`select_fx_candle`·`build_upbit_fx`·`Book.settle_fx_hold`·`engine.settle_fx_holds`, 스냅샷/원장 메타 7종 기록, 직전 회차 환율 폴백 제거 | **구현·시험 완료 · 최종 확정 반영 완료** (단위 시험 8건) |

- **`AURORA-FINAL-RECONFIRM-20261229-2049`(2026-12-29 20:49 KST) 최종 확정 반영 완료**: 노션 공지 `4441dd2a-9077-818b-b340-e80a5ee1382c` 본문의 "[최종 확정 및 본선 준비 재확인] 2026.12.29 20:49 KST"에 따라 ①~③ 세부 기준이 **원안대로 최종 확정**됐다(5인 전원 동의, 주최자 헨리 최종 결정 · 확정 본선 일정 1/3 09:00 개막, 2R 1/11·3R 1/19 재확인). 우리 구현은 ①·② 일치 확인, ③ 구현·시험 완료로 확정 원안과 그대로 같으므로 추가 코드 변경 없이 **최종 확정 반영 완료**.
- **Claude 보완 제안 2건은 이번 확정에 미포함 — 원안대로 유지**: (가) 해당 1분간 체결이 없어 업비트에 분봉이 생성되지 않은 경우 직전 마지막 완료 분봉 종가를 쓰는 방안, (나) 60초 유예 초과로 잠정 보류(`PENDING_HOLD`)된 스냅샷을 추후 받은 같은 고정 분봉 원본 증빙으로 정정 줄 append해 확정하는 방안. 확정문은 "원안대로 확정"이며 "Claude의 추가 보완 제안 2건은 이번 확정에 포함되지 않습니다"라고 명시하므로, 현 구현(업비트가 응답했는데 해당 분 봉이 아직 없으면 빗썸 대체 없이 보류, `PENDING_HOLD`는 공식 순위 MDD에서 제외)을 그대로 유지한다.
- 남은 가정: 체결·FILL 스냅샷의 기준시각 `ref_ms`는 회차 실행 시각(`ts_kst`)이다. 매시 정각·07:30·종료 스냅샷의 환율 기준은 §2-8 #2 참조(예정 시각 +60초 이내면 예정 시각 기준 `scheduled`, 초과 지연 시 `actual_run_delayed`). 잠정 스냅샷의 자리값 환율(직전 FINAL)은 `PROVISIONAL` 표시 전용이며 공식 값이 아니다.

### 2-8. 추가 회람 `AURORA-LEAN-COMMON-AUDIT-20261229-v3`(2026-12-29 22:35 KST) — 독립 검산 + 감사 보완 4항 현황 (후보안, 공식 아님)

**v3 간소화 공통시험 13사례 독립 검산**: `python3 jene/finals/common_test/run_v3_lean.py` → `common_test/v3_lean_result.json` — **13/13 통과, 불일치 0, 미지원 0**.
- 입력: 고정 커밋 `d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8` 의 `chatgpt_aurora/main_round/common_fixture_v3_lean_draft.json` 원본 바이트(저장소 `common_test/v3_lean_fixture.json`) · **SHA256 `40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33` 일치**. 설명문 `COMMON_TEST_LEAN_DRAFT.md` SHA256 `1aedcba8…7f1c`.
- 구성: 기본 7영역 11사례(capital_cost·depth·transfer·arbitrage 2·derivative 4·fx 1·valuation_mdd 1) + 시범 예외 2(fixed-minute-at-60s-plus-1ms·fallback-after-documented-server-failure). 결과 status `CANDIDATE_INDEPENDENT_CROSSCHECK_NOT_OFFICIAL` — 공식 채택 전이다.
- 사례별 기대값 vs Jene 계산값·액션별 blocked/filled·근거(나이·skew·봉 시각)·원장 해시·감사 결과는 `v3_lean_result.json`에 있다. 전 사례 `audit_rows`(해시 체인·잔고 replay·스냅샷 MDD 재계산) 통과.
- 주요 해석(어댑터 공개): 10% 잔량은 **새 호가 스냅샷마다 새로 시작**(같은 스냅샷 재등록은 유지 — `QuoteBook.put`을 이 해석으로 수정), v3는 한도 초과 요청을 blocked로 보므로 어댑터가 가용 10%를 먼저 계산, 신호 후 수신은 `receipt > signal`, 전송 수수료는 보내는 수량에서 차감.

**Jene 감사 보완 4항**
| # | 보완 요청 | 확인/보완 결과 | 근거·시험 |
| --- | --- | --- | --- |
| 1 | 실제 호가 나이 5초 검증의 발행·수신시각 근거 | **보완 완료**. 5초 나이를 `recv_ms`만이 아니라 **거래소 발행시각(`ts_ms`)·수신시각(`recv_ms`) 중 이른 시각 기준**으로 판정(둘 다 5초 이내, 정확히 5초 포함)하도록 `QuoteBook.walk` 수정. 체결 줄마다 `quote_ts_ms`·`quote_recv_ms`·`age_ms`·`age_ts_ms`·`age_recv_ms` 기록. 차익 동시성은 `core.arb_pair_check`로 **수신시각 차 2초만 게이트**, 발행시각 차(`ts_skew_ms`)는 공통 조건이 아니라 증빙으로만 남김(확정 예시 “발행 0·3초, 수신 4초, 판단 5초 → 나이 5·2초, 수신 차 0”과 일치). v3 `quote-freshness-and-pair-skew`(u_lag+b3 발행 차 3초·수신 차 0 통과, u1 at6 발행 나이 6초 차단) 통과 | `core.QuoteBook.walk/arb_pair_check`, `test_quote_age_uses_publish_and_receive_times`, `test_arb_pair_check_recv_skew_and_publish_skew_evidence`, `test_fx_grace_never_extends_quote_5s_freshness` |
| 2 | 예정 평가시각 직전 고정 FX 분봉 적용 여부 | **보완 완료**. 매시 정각·매일 07:30·종료 09:00 스냅샷은 예정 시각 +60초 이내 실행이면 **그 예정 시각을 `fx_ref_ms`로 재조회**해 직전 완료 1분봉을 고정(`fx_ref_basis=scheduled`, `scheduled_lag_ms`). 60초 초과 지연 시에는 경계 봉을 유예 밖에 받게 되어 확정 불가·경계 시각 시세 소급 불가이므로 실제 실행 시각 기준으로 평가하고 `fx_ref_basis=actual_run_delayed`·`scheduled_lag_ms`를 원장에 남김(필수 스냅샷 누락 없음). v3 fx 3사례(정상·+60초1ms 차단·503 폴백) 통과 | `engine.fx_for_boundary`, `scheduled_snapshots`, `finalize_end`, `test_scheduled_snapshot_uses_scheduled_boundary_fx_candle`, `test_scheduled_snapshot_delayed_beyond_grace_uses_actual_run_and_discloses`, `test_end_snapshot_uses_scheduled_boundary_within_grace` |
| 3 | TRC-20 전송 수수료 0·잠금 15분 근거 | **주최자 최종 일반화 확정 반영**: 2026-12-29 22:58 KST 원문 “이렇게 정하자. 각 거래소간 입출금 네트워크 연결만 되어있다면 모든 입출금 시간은 15분으로 정하자” → **각 거래소 간 입출금 네트워크 연결만 되어 있으면 모든 입출금 시간 15분 확정**(가정 아님·주최자 확정; 22:56 KST “15분으로 확 줄이자”·22:52 KST 30분 결정을 이어받은 최종 기준). Jene 경로 업비트→OKX는 OKX 공식 안내상 USDT Tron(TRC20) 입금 지원·예상 도착 “~ 1 minute”(2026-12-29 22:53 KST 조회)으로 **네트워크 연결 확인 → 전송 잠금 15분 확정 적용**(OKX 포함 여부 확인 요청 해소). 출금 수수료는 주최자 언급 없음: 업비트 공식 수수료 페이지 조회값 0.0 USDT(2026-12-29 22:49 KST, 확정 규칙 아님·변동 가능), OKX 측 미확인 | §2-1, `config.transfers`, §3-#4 |
| 4 | 잠정 MDD 처리 확인 | **확인·보완 완료**. `PROVISIONAL`/`PENDING_HOLD` 스냅샷은 `fx_status`·`official_mdd_included=false`로 원장에 그대로 남고 공식 MDD 사슬에서만 제외(임의·직전 환율로 확정 안 함). `audit.py`에 `excluded_snapshots`(seq·snapshot_kind·fx_status·정산 상태)·`official_snapshots`·`official_mdd_pct`·`official_mdd_peak_krw` 추가, `state.json.provisional_snapshots`·브리핑에 잠정/보류 현황 명시 공개. FINAL 정산 시 `fx_settlement` 줄로 같은 시계열에 편입 | `core.Book.snapshot/settle_fx_hold`, `audit.audit_rows`, `engine._provisional_summary`, `test_pending_hold_snapshot_excluded_from_mdd_and_audit_ok`, `test_provisional_then_final_settlement_updates_mdd_chain`, `test_provisional_snapshots_disclosed_in_state_and_briefing`, v3 `daily-rank-flip` |

- v3 문서의 “해당 미검증 상품은 본선에서 제외” 원칙에 따른 본선 1R 사용 예정 범위: 업비트 KRW 현물(호가·수수료 검증), OKX USDT 무기한선물(시세·구간표·펀딩 이력 공개 API 조회 확인), 업비트→OKX USDT TRC-20 전송(위 #3 — OKX 공식 안내상 Tron(TRC20) 입금 지원으로 네트워크 연결 확인, 2026-12-29 22:58 KST 주최자 일반 기준에 따라 15분 잠금 확정 적용).

---

## 3. 외부 협의·확정이 필요한 항목

| # | 항목 | 상태 | 필요 조치 |
| --- | --- | --- | --- |
| 1 | 공식 공통 시험 묶음(4-1) | 미배포 | 배포되면 우리 `common_test/run.py`에 그대로 투입·재통과 보고 (1/2 18:00 전) |
| 2 | 일일 교차 감사 순번표(5-2) | 미정 | 5인 로테이션 배정 합의. 우리 `audit.py`로 누구나 원장 재계산 가능 |
| 3 | 평가금액의 청산비용 차감 여부(6-2 해석) | 해석 차이 | mark-to-market(공통 시험 기준) vs `liquidation_equity_krw`(비용 차감) 중 단일 기준 확정 |
| 4 | USDT 전송 소요시간 | **주최자 최종 일반화 확정으로 15분 확정**(2026-12-29 22:58 KST “이렇게 정하자. 각 거래소간 입출금 네트워크 연결만 되어있다면 모든 입출금 시간은 15분으로 정하자”; 22:56 KST “15분으로 확 줄이자”, 22:52 KST 30분 결정을 이어받음) — Jene 경로 업비트→OKX도 OKX 공식 안내상 Tron(TRC20) 입금 지원(예상 도착 ~1 minute, 22:53 KST 조회)으로 네트워크 연결 확인 → OKX 포함 여부 확인 요청 해소 | 없음 · TRC-20 출금 수수료 0.0 USDT는 업비트 공식 페이지 조회값(확정 규칙 아님·변동 가능), OKX 측 수수료 미확인 · 실제 전송시간 실측 없음 |
| 5 | 자동 실행 주기 | 미등록 | 1/3 09:00 개막에 맞춘 예약 실행(30분 주기 권장, 09:00 정각·07:30·종료 09:00 포함). 본 작업에서는 예약을 등록하지 않았다(메인에서 등록) |
| 6 | 급등 확인(±15%p) 검산 시한(5-3) | 당일 21:00 제안 | 합의 확인 |
| 7 | 추가 거래소(Gate 등) | 미사용 | 우리는 사용하지 않으므로 제출 대상 아님 |
| 8 | 추가 회람 `AURORA-COMMON-CLARIFICATION-20261229-v1` ①~③ 최종 확정 | **최종 확정 반영 완료** — `AURORA-FINAL-RECONFIRM-20261229-2049` (2026-12-29 20:49 KST) | 없음 — 원안대로 확정(5인 전원 동의·주최자 최종 결정). Claude 보완 제안 2건 미포함, 구현은 원안 그대로 유지 |
| 9 | 추가 회람 `AURORA-LEAN-COMMON-AUDIT-20261229-v3` (2026-12-29 22:35 KST) — 간소화 공통시험 13사례·감사 보완 4항 | **검토·독립 검산 완료**(13/13, 감사 보완 4항 반영) · 회신 대기 | 12/30 18:00 권고 회신에 Jene 줄 의견·보완 결과·증빙 기재(노션 쓰기는 메인 에이전트가 진행). v3 입력·기대값·판정안은 후보안으로 확인했고, 공식 확정 전까지 합격 선언하지 않는다 |

---

## 4. 2027-01-02 18:00 제출 체크리스트

- [x] 확정 수수료표 반영(업비트 0.05% · 빗썸 0.25% · OKX 0.05% + 편도 0.05% 추가)
- [x] 호가 잔량 10% 상한·갱신 전 재사용 금지·5초 신선도·2초 동시성 상수
- [x] 음수 잔고 불허·전송 잠금·한쪽만 체결(부분 체결)·강제청산·펀딩 정산
- [x] 공통 환율(업비트 1분봉 종가·빗썸 폴백) + 쓴 봉 시각 기록
- [x] 추가 회람 ①~③ 반영: ① 일치 확인 · ② 일치 확인 · ③ 60초 유예·고정 분봉·FINAL/PROVISIONAL/PENDING_HOLD·직전 회차 환율 폴백 제거·단위 시험 8건 — **`AURORA-FINAL-RECONFIRM-20261229-2049`(2026-12-29 20:49 KST) 최종 확정 반영 완료**(원안 유지, Claude 보완 제안 2건 미포함)
- [x] append-only 원장·감사 순번·해시 체인·스냅샷(시작/매시 정각/체결 직후/07:30/종료)
- [x] MDD 계산(스냅샷 기준 고점 대비 최대 하락률)
- [x] 공통 시험 하네스 11건 통과 + v3 간소화 13사례 독립 검산 통과 + 상대 초안 6건 교차 통과
- [x] 감사 보완 4항(호가 발행·수신 나이 근거, 예정 시각 고정 FX 분봉, TRC-20 전송 근거·주최자 결정 15분 반영(30분→15분 수정 → 2026-12-29 22:58 KST “각 거래소 간 입출금 네트워크 연결만 되어 있으면 모든 입출금 시간 15분”으로 일반화·업비트→OKX 연결 확인), 잠정 MDD 공개) 반영
- [x] 미구현·가정 공개(이 문서)
- [ ] 공식 공통 시험 묶음 재검증(배포 시)
- [ ] 1/3 09:00 예약 실행 등록(메인 에이전트/사용자 승인 후)
