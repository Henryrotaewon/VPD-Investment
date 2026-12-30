# 감사 요청에 대한 근거 (추가 회람 v3, 2026-12-29)

확인한 값과 확인하지 못한 값을 나눠 적습니다. 감사 통과를 뜻하지 않습니다. 공식 공통 시험(v3)의 실행 결과는 `common_test/results/`에 있습니다.

## 1. 선물: 시세 출처, 계약 단위, 배율, 유지증거금, 강제청산
| 항목 | 근거 | 어디서 확인하나 | 남은 한계 |
| --- | --- | --- | --- |
| 시세 출처 하나 | 호가, 표시가격, 펀딩비, 구간표를 모두 OKX에서 받음. 장부의 선물 줄마다 `quote.source`와 OKX 종목 이름을 적고, 진입 때와 출처가 다르면 닫는 체결도 거절 (`core.py`의 `swap`) | `audit.py`가 줄마다 기록 거래소와 시세 출처를 확인하고, `--online`이 체결가를 OKX의 그 1분봉과 비교 | 기록은 바이낸스라, 실제 바이낸스 가격과의 차이는 재지 못함 (2-2 선물 예외) |
| 계약 단위 | OKX 공개 API `public/instruments`의 `ctVal`, `ctMult`, `lotSz`, `minSz`. 원본 값은 `evidence/okx_contracts.json` | 장부 줄의 `contract`(계약 하나의 코인 수, 주문 단위)와 `contract_multiplier`(바이낸스 이름의 1000배 계약 등). 수량은 주문 단위로 내림 | 바이낸스의 주문 단위는 확인하지 못해 OKX 것을 씀 |
| 배율 한도 | OKX `public/position-tiers`를 진입 직전에 받음(5분이 지나면 열지 않음). 바이낸스 공개 표(2026-11-30)의 한도는 자체 제한으로 따로 걸어 낮은 쪽을 씀 | 장부 줄의 `exchange_max_leverage`(OKX 공식), `own_max_leverage`(자체 제한), `limit_sources`, `limit_checked_kst` | **바이낸스 표는 오픈소스 freqtrade가 배포한 값이고 바이낸스에서 직접 확인한 값이 아님.** 확인한 표본은 PUMP 하나(주최자가 보낸 앱 화면). 그 상품이 지금도 바이낸스에 있는지도 확인하지 못함 |
| 유지증거금 | OKX 공식 구간표만 씀 (2-2, 3-3). 포지션 크기에 맞는 구간 | 장부 줄의 `position_tier`, `maintenance_margin_rate`, `maintenance_margin_usdt`, `liquidation_price`. `audit.py`가 청산가를 다시 계산 | 진입할 때 받은 표를 그 포지션이 끝날 때까지 씀 |
| 강제청산 조건 | 지갑 + 미실현손익이 유지증거금 + 청산 수수료 이하가 되면 청산. 가격은 OKX 표시가격. OKX 안내도 유지증거금 비율이 100% 이하가 되면 표시가격 기준으로 청산한다고 적음 ([안내 1](https://www.okx.com/en-us/help/frequently-issues-of-contracts-for-compulsory-liquidation), [안내 2](https://www.okx.com/support/hc/en-us/articles/360054225072-%E2%85%A2-Single-currency-margin-cross-margin-trading)) | 장부의 `liquidation` 줄(표시가격, 평가금액, 유지증거금, 잃은 금액) | 작업이 끊긴 동안은 표시가격 1분봉의 고가·저가로 봄 |
| 강제청산 정산 | OKX 안내 [Forced liquidation FAQ](https://www.okx.com/en-gb/help/forced-liquidation-faq): 선물은 한 번에 두 구간씩 줄이고 다시 잼. 2구간까지 내려오고도 조건이면 남은 것을 표시가격으로 모두 닫음. 청산 수수료는 시장가 요율, 정산비(clearance fee)는 청산이 시작될 때의 유지증거금, 음수는 보호기금이 메움 | 장부의 `liquidation` 줄(단계, 구간, 넘긴 수량, 손익, 두 비용, 보호기금, 남은 지갑). `audit.py`가 다시 계산. `tests/test_rules.py`에 손으로 계산한 예 | 옛 [안내](https://www.okx.com/en-sg/help/iii-single-currency-margin-cross-margin-trading)는 한 구간씩이라고 적어 서로 다름. 지금 안내를 따름. 부분청산 정산비의 구간은 안내에 예가 없어 불리한 쪽으로 봄 |

## 2. 전송: 업비트에서 바이낸스로 USDT (트론)
라운드마다 시작할 때 한 번만 옮깁니다. 봇이 쓰는 값은 수수료 0 USDT, 15분 잠금입니다.

**주최자 결정 (2026-12-29):** 업비트와 바이낸스 사이의 입출금은 가능한 것으로 봅니다(22:52 KST). 전송 시간은 거래소 사이의 입출금 네트워크가 연결되어 있으면 어디든 15분으로 정합니다(22:58 KST, 처음 정한 30분을 줄임). 예상 도착 시간은 화면에 나오지 않으며, 실제로 재어 본 값이 아닙니다. 아래 표는 그 결정과 별도로 찾아 둔 참고 자료입니다.

| 항목 | 확인한 것 | 확인하지 못한 것 |
| --- | --- | --- |
| 수수료 0 USDT | 업비트 앱의 USDT 일반 출금 화면에서 트론을 고르면 수수료(부가세 포함) 0 USDT, 최소 출금 수량 0.000001 USDT로 나옴 (주최자가 보낸 화면, 2026-12-29 22:49 KST에 받음, 출금 수량을 넣지 않은 상태). 공개 자료 넷도 0 또는 무료 ([10-05](https://tetherlounge.com/guide/usdt-withdrawal-fee-comparison), [11-22](https://treedoctor.co.kr/entry/%ED%8A%B8%EB%9E%98%EB%B8%94%EB%A3%B0-100%EB%A7%8C%EC%9B%90-%EA%B8%B0%EC%A4%80-%ED%95%B4%EC%99%B8%EA%B1%B0%EB%9E%98%EC%86%8C-%EC%9E%85%EC%B6%9C%EA%B8%88-USDT-%EC%88%98%EC%88%98%EB%A3%8C-%EC%A0%88%EC%95%BD), [11-26](https://economybloc.com/article/126369/), [12-29 18:57](https://economybloc.com/article/129101/)) | 라운드 시작 때 바뀌어 있을 수 있음 |
| 업비트 쪽 출금 가능 | 봇이 보내기 직전에 업비트 누리집 입출금 현황의 공개 자료에서 USDT와 트론(TRX) 지갑 상태를 읽음(2026-12-30 18:55 KST 실측: 둘을 읽을 수 있음). 업비트가 바이낸스를 100만원 이상 입출금이 되는 거래소로 분류한다는 공개 자료(11-22). 업비트 안내상 100만원 이상은 계정주 확인이 되는 거래소로만 보낼 수 있음 ([안내](https://support.upbit.com/hc/ko/articles/4498679629337-%ED%8A%B8%EB%9E%98%EB%B8%94%EB%A3%B0-%EC%95%8C%EC%95%84%EB%B3%B4%EA%B8%B0)) | 문서로 공개된 API가 아니라 누리집 화면이 쓰는 자료라 바뀔 수 있음. 읽지 못하면 확인 기록의 출금 상태를 봄. USDT의 네트워크별 상태는 나뉘어 있지 않음 |
| 바이낸스 쪽 입금 가능 | 거래소 상태를 모으는 [공개 자료](https://bykaranteli.com/ko/withdrawals/usdt)에 바이낸스 USDT 트론 입금 열림, 출금 열림 (최근 기록일 12-29). 최근 네트워크 종료 소식([12-25](https://panews.io/articles/01a287f4-f5e9-736f-baae-236016e351cd))에 USDT 트론은 없음 | 바이낸스에서 직접 확인한 값이 아님. 트론 지갑 점검이 한 번에 약 1시간씩 예고되는 일이 있음 ([예: 8-13](https://www.moneytoring.ai/mv/1944817)) |
| 걸리는 시간 | 업비트에서 바이낸스까지를 적은 안내 글 다섯: 약 [2분](https://www.bitpunk.one/entry/upbit-usdt-deposit-withdrawal-guide), [5분 이내](https://wikidocs.net/386224), [3~5분](https://mathnet.or.kr/binance-deposit-withdraw/), [5~10분](https://coinsea.co.kr/post/binance/binance-deposit-upbit.html), [1~10분](https://tegongkorea.com/community/posts/binance-deposit-withdrawal). 트론은 3초마다 블록이 나오고 약 1분이면 되돌릴 수 없게 됨 ([자료](https://eco.com/support/en/articles/15197999-usdt-trc-20-confirmation-time-block-speeds-and-finality-in-2026)). 정해진 15분은 이 글들의 가장 긴 값(10분)보다 김 | 글쓴이가 잰 기록이 붙은 자료는 없고, 우리도 재지 못함. 첫 출금이나 큰 금액은 업비트 심사로 더 걸릴 수 있다고 적은 글이 있음 |
| 원화 입금 뒤 출금 제한 | 업비트 [공식 안내](https://support.upbit.com/hc/ko/articles/900005955686-24%EC%8B%9C%EA%B0%84-%EB%94%94%EC%A7%80%ED%84%B8-%EC%9E%90%EC%82%B0-%EC%B6%9C%EA%B8%88-%EC%A7%80%EC%97%B0%EC%A0%9C%EA%B0%80-%EB%AC%B4%EC%97%87%EC%9D%B8%EA%B0%80%EC%9A%94): 첫 원화 입금 뒤 72시간, 그 뒤에는 입금할 때마다 그 금액만큼 24시간 동안 코인 출금 제한 | 봇은 500만원이 라운드 시작 24시간(첫 입금이면 72시간) 전에 이미 업비트에 있었다고 봄. **넣지 않은 가정이므로 공개함** |

**나중에 이 전송이 제외되면:** `settings.json`의 `funding_in.allowed`를 `false`로 바꿉니다. 봇은 USDT를 사지도 보내지도 않고 원화 500만원으로 라운드를 마칩니다. 증거금을 다른 방법으로 만들지 않습니다.

## 3. 환율이 늦거나 없을 때의 평가값과 최대 낙폭
- 환율 때문에 금액을 보류로 남기지 않습니다 (주최자 확정, 2026-12-30 12:51 KST, 매매원칙 3-4). 체결은 원래 분봉, 앞선 분봉의 순서이고, 평가는 원래 분봉, 이어지는 1분봉 5개 가운데 가장 빠른 것, 앞선 분봉의 순서입니다
- 앞선 분봉은 봇이 마지막으로 받은 값이 아니라 업비트 기록에서 원래 분봉보다 먼저 끝난 가장 최근 것입니다. 업비트 기록이 원래 분봉의 자리를 지나간 것을 본 뒤에만 정합니다. 기록이 통째로 늦을 때 더 가까운 분봉을 건너뛰지 않기 위해서입니다
- 기한(체결 60초, 평가 약 6분)을 넘겨 도착한 원래 분봉은 쓰지 않고 앞선 분봉을 씁니다. 원칙의 "받지 못하면"을 이렇게 읽었습니다
- 그래서 라운드가 끝날 때 보류된 평가는 없고, 최대 낙폭은 모든 평가 시점을 넣은 `max_drawdown_pct` 하나입니다. 12월 30일 12:51 이전의 코드와 예행 기록에는 보류 줄과 `max_drawdown_excluding_held_pct`가 있습니다
- `audit.py`가 분봉을 고른 순서, 기한, 더 가까운 분봉을 건너뛰지 않았는지를 다시 확인합니다. `--online`은 업비트 기록과 견줍니다
- **끊긴 정각을 1분봉으로 메우던 방식은 없앰** (2026-12-30 밤). 6-2, 6-3이 임의 가격을 허용하지 않으므로, 실제 호가가 없던 시각은 금액 없이 `누락`으로 적고 받는 대로 실제 호가로 다시 잼
- 라운드 종료 수익률은 종료 시각의 값 하나로 정해집니다. 그 환율도 같은 순서로 정하고, 정해진 뒤에 라운드를 끝냅니다
