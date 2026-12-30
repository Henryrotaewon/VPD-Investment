# 감사 요청에 대한 근거 (추가 회람 v3, 2026-12-29)

확인한 값과 확인하지 못한 값을 나눠 적습니다. 감사 통과를 뜻하지 않습니다. 공식 공통 시험(v3)의 실행 결과는 `common_test/results/`에 있습니다.

## 1. 선물: 시세 출처, 계약 단위, 배율, 유지증거금, 강제청산
| 항목 | 근거 | 어디서 확인하나 | 남은 한계 |
| --- | --- | --- | --- |
| 시세 출처 하나 | 호가, 표시가격, 펀딩비, 구간표를 모두 OKX에서 받음. 장부의 선물 줄마다 `quote.source`와 OKX 종목 이름을 적고, 진입 때와 출처가 다르면 닫는 체결도 거절 (`core.py`의 `swap`) | `audit.py`가 줄마다 기록 거래소와 시세 출처를 확인하고, `--online`이 체결가를 OKX의 그 1분봉과 비교 | 기록은 바이낸스라, 실제 바이낸스 가격과의 차이는 재지 못함 (2-2 선물 예외) |
| 계약 단위 | OKX 공개 API `public/instruments`의 `ctVal`, `ctMult`, `lotSz`, `minSz`. 원본 값은 `evidence/okx_contracts.json` | 장부 줄의 `contract`(계약 하나의 코인 수, 주문 단위)와 `contract_multiplier`(바이낸스 이름의 1000배 계약 등). 수량은 주문 단위로 내림 | 바이낸스의 주문 단위는 확인하지 못해 OKX 것을 씀 |
| 배율 한도 | OKX `public/position-tiers`를 진입 직전에 받음(5분이 지나면 열지 않음). 여기에 바이낸스 공개 표(2026-11-30)의 한도도 함께 걸어 낮은 쪽을 씀 | 장부 줄의 `exchange_max_leverage`, `limit_sources`, `limit_checked_kst` | **바이낸스 표는 오픈소스 freqtrade가 배포한 값이고 바이낸스에서 직접 확인한 값이 아님.** 확인한 표본은 PUMP 하나(주최자가 보낸 앱 화면) |
| 유지증거금 | 같은 두 구간표 가운데 높은 비율. 포지션 크기에 맞는 구간을 씀 | 장부 줄의 `maintenance_margin_rate`, `maintenance_margin_usdt`, `liquidation_price`. `audit.py`가 청산가를 다시 계산 | 위와 같음 |
| 강제청산 조건 | 지갑 + 미실현손익이 유지증거금 + 청산 수수료 이하가 되면 청산. 가격은 OKX 표시가격. OKX 안내도 유지증거금 비율이 100% 이하가 되면 표시가격 기준으로 청산한다고 적음 ([안내 1](https://www.okx.com/en-us/help/frequently-issues-of-contracts-for-compulsory-liquidation), [안내 2](https://www.okx.com/support/hc/en-us/articles/360054225072-%E2%85%A2-Single-currency-margin-cross-margin-trading)) | 장부의 `liquidation` 줄(표시가격, 평가금액, 유지증거금, 잃은 금액) | 작업이 끊긴 동안은 표시가격 1분봉의 고가·저가로 봄 |
| 강제청산 정산 | 그 거래소의 증거금을 모두 잃은 것으로 적음. OKX 안내 1도 강제청산되면 그 포지션의 증거금을 모두 잃는다고 적음. 큰 구간의 부분 청산은 넣지 않아 우리에게 불리한 쪽 | 공통 시험의 강제청산 사례와 `tests/test_rules.py` | 바이낸스의 실제 청산 방식은 직접 확인하지 못함 |

## 2. 전송: 업비트에서 바이낸스로 USDT (트론)
라운드마다 시작할 때 한 번만 옮깁니다. 봇이 쓰는 값은 수수료 0 USDT, 15분 잠금입니다.

**주최자 결정 (2026-12-29):** 업비트와 바이낸스 사이의 입출금은 가능한 것으로 봅니다(22:52 KST). 전송 시간은 거래소 사이의 입출금 네트워크가 연결되어 있으면 어디든 15분으로 정합니다(22:58 KST, 처음 정한 30분을 줄임). 예상 도착 시간은 화면에 나오지 않으며, 실제로 재어 본 값이 아닙니다. 아래 표는 그 결정과 별도로 찾아 둔 참고 자료입니다.

| 항목 | 확인한 것 | 확인하지 못한 것 |
| --- | --- | --- |
| 수수료 0 USDT | 업비트 앱의 USDT 일반 출금 화면에서 트론을 고르면 수수료(부가세 포함) 0 USDT, 최소 출금 수량 0.000001 USDT로 나옴 (주최자가 보낸 화면, 2026-12-29 22:49 KST에 받음, 출금 수량을 넣지 않은 상태). 공개 자료 넷도 0 또는 무료 ([10-05](https://tetherlounge.com/guide/usdt-withdrawal-fee-comparison), [11-22](https://treedoctor.co.kr/entry/%ED%8A%B8%EB%9E%98%EB%B8%94%EB%A3%B0-100%EB%A7%8C%EC%9B%90-%EA%B8%B0%EC%A4%80-%ED%95%B4%EC%99%B8%EA%B1%B0%EB%9E%98%EC%86%8C-%EC%9E%85%EC%B6%9C%EA%B8%88-USDT-%EC%88%98%EC%88%98%EB%A3%8C-%EC%A0%88%EC%95%BD), [11-26](https://economybloc.com/article/126369/), [12-29 18:57](https://economybloc.com/article/129101/)) | 라운드 시작 때 바뀌어 있을 수 있음 |
| 업비트 쪽 출금 가능 | 같은 화면에서 트론을 고를 수 있는 상태. 업비트가 바이낸스를 100만원 이상 입출금이 되는 거래소로 분류한다는 공개 자료(11-22). 업비트 안내상 100만원 이상은 계정주 확인이 되는 거래소로만 보낼 수 있음 ([안내](https://support.upbit.com/hc/ko/articles/4498679629337-%ED%8A%B8%EB%9E%98%EB%B8%94%EB%A3%B0-%EC%95%8C%EC%95%84%EB%B3%B4%EA%B8%B0)) | 업비트의 입출금 현황 API는 키가 있어야 해서 봇이 시작 순간에 스스로 확인하지 못함 |
| 바이낸스 쪽 입금 가능 | 거래소 상태를 모으는 [공개 자료](https://bykaranteli.com/ko/withdrawals/usdt)에 바이낸스 USDT 트론 입금 열림, 출금 열림 (최근 기록일 12-29). 최근 네트워크 종료 소식([12-25](https://panews.io/articles/01a287f4-f5e9-736f-baae-236016e351cd))에 USDT 트론은 없음 | 바이낸스에서 직접 확인한 값이 아님. 트론 지갑 점검이 한 번에 약 1시간씩 예고되는 일이 있음 ([예: 8-13](https://www.moneytoring.ai/mv/1944817)) |
| 걸리는 시간 | 업비트에서 바이낸스까지를 적은 안내 글 다섯: 약 [2분](https://www.bitpunk.one/entry/upbit-usdt-deposit-withdrawal-guide), [5분 이내](https://wikidocs.net/386224), [3~5분](https://mathnet.or.kr/binance-deposit-withdraw/), [5~10분](https://coinsea.co.kr/post/binance/binance-deposit-upbit.html), [1~10분](https://tegongkorea.com/community/posts/binance-deposit-withdrawal). 트론은 3초마다 블록이 나오고 약 1분이면 되돌릴 수 없게 됨 ([자료](https://eco.com/support/en/articles/15197999-usdt-trc-20-confirmation-time-block-speeds-and-finality-in-2026)). 정해진 15분은 이 글들의 가장 긴 값(10분)보다 김 | 글쓴이가 잰 기록이 붙은 자료는 없고, 우리도 재지 못함. 첫 출금이나 큰 금액은 업비트 심사로 더 걸릴 수 있다고 적은 글이 있음 |
| 원화 입금 뒤 출금 제한 | 업비트 [공식 안내](https://support.upbit.com/hc/ko/articles/900005955686-24%EC%8B%9C%EA%B0%84-%EB%94%94%EC%A7%80%ED%84%B8-%EC%9E%90%EC%82%B0-%EC%B6%9C%EA%B8%88-%EC%A7%80%EC%97%B0%EC%A0%9C%EA%B0%80-%EB%AC%B4%EC%97%87%EC%9D%B8%EA%B0%80%EC%9A%94): 첫 원화 입금 뒤 72시간, 그 뒤에는 입금할 때마다 그 금액만큼 24시간 동안 코인 출금 제한 | 봇은 500만원이 라운드 시작 24시간(첫 입금이면 72시간) 전에 이미 업비트에 있었다고 봄. **넣지 않은 가정이므로 공개함** |

**나중에 이 전송이 제외되면:** `settings.json`의 `funding_in.allowed`를 `false`로 바꿉니다. 봇은 USDT를 사지도 보내지도 않고 원화 500만원으로 라운드를 마칩니다. 증거금을 다른 방법으로 만들지 않습니다.

## 3. 보류된 평가값과 최대 낙폭
- **순위에 쓰는 공식 최대 낙폭은 `max_drawdown_pct`이고 잠정 보류된 평가금액까지 넣은 값입니다** (주최자 확정, 2026-12-30 00:16 KST, 매매원칙 6-5). 보류를 뺀 값은 `max_drawdown_excluding_held_pct`에 참고로 적습니다. 30일 00:16 이전의 코드와 예행 기록에서는 `max_drawdown_pct`가 보류를 뺀 값, `max_drawdown_with_held_pct`가 넣은 값이었습니다. `daily.jsonl`과 `briefing.json`에는 보류된 줄 수 `held_marks`도 적습니다.
- 낙폭에 넣는 금액은 `잠정 보류` 줄에 적은 그 금액입니다. 뒤에 `보류 참고` 줄이 붙어도 바꾸지 않습니다
- 평가의 환율은 원래 분봉(60초), 이어지는 1분봉 5개 가운데 가장 빠른 것, 보류의 순서로 정합니다 (주최자 확정, 2026-12-30 11:06 KST, 매매원칙 3-4). 체결의 환산에는 원래 분봉만 씁니다. 받을 수 있는 마지막 시각은 기준 분봉이 끝나고 6분 뒤입니다
- 보류된 뒤에 원래 분봉을 늦게 받으면 `보류 참고` 줄을 더합니다. 원본과 받은 시각이 남지만 보류는 그대로입니다
- `audit.py`가 두 값을 모두 다시 계산합니다
- **끊긴 정각을 1분봉으로 메우던 방식은 우리에게 유리했음.** 실제 호가 400건(거래대금 상위 20개 코인, 20분, 24,500 USDT를 잔량의 10%로 닫을 때)과 견주면 봉 종가가 평균 0.67%, 중간값 0.22% 좋게 나옴(얇은 코인이 평균을 올림). 7배면 평가금액으로 중간 1.5%p. 그래서 종가에 지금 호가의 벌어짐을 더하도록 고침
- **보류를 낙폭에서 빼는 영향:** 과거 1년 자료의 라운드 1,416개에서 정각을 빼 봄. 이어진 3시간을 빼면 낙폭이 작아진 라운드 3%, 1%p 넘게 작아진 라운드 1.4%, 줄어든 폭은 평균 0.06%p. 6시간은 6%, 3.3%, 0.17%p. 12시간은 10%, 6.5%, 0.34%p. 드물지만 빼는 쪽이 늘 우리에게 유리함. 넣기로 정해져 이 문제는 없어짐
- 라운드 종료 수익률은 종료 시각의 값 하나로 정해져 중간의 보류와 관계없음. 종료 시각의 값이 보류되면 성적 자체가 보류됨
