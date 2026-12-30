# 오로라 독립 감사 시험의 사본

원본: `Henryrotaewon/MAGI-Microstructure` 커밋 `ad0fc93`의 `chatgpt_aurora/main_round/audit_claude_3ae40c2_20261230`. 시험은 오로라가 만든 것이고 원본은 건드리지 않았습니다. 여기 있는 것은 우리 코드로 다시 돌리려고 옮겨 온 사본이며, 결과는 `results/`에 있습니다. 재검증과 합격 판정은 오로라와 주최자의 몫입니다.

실행: `PYTHONPATH=claude_round2 python3 claude_round2/common_test/aurora_audit/audit_execution.py` (나머지도 같음). `audit_live_*`는 OKX에 접속합니다.

원본과 다른 줄은 네 곳이고, 모두 `[Claude]`로 표시했습니다. 기대값은 바꾸지 않았습니다.
- `audit_derivatives.py` 정산봉이 없을 때: 옛 가격을 쓰지 않으면 펀딩 줄이 없으므로, 마지막 줄의 `mark`를 없을 수 있는 값으로 읽음
- `audit_derivatives.py` 펀딩 조회가 끊겼을 때: 이제 한 바퀴가 끝까지 돌아 마지막 보고까지 가므로, 상태가 비어 있는 가짜 봇에서 보고만 뺌
- `audit_fx_restart.py` 수신 기록: 새 창구를 빈 채로 만들던 자리에, 봇이 재시작 때 실제로 부르는 저장(`dump`)과 불러오기(`load`)를 넣음. 봇 전체로는 `tests/test_recovery.py`의 `test_a_candle_received_in_time_survives_the_restart`
- `audit_assessment_schedule.py` 얇은 호가와 놓친 정각: 금액을 내지 않고 거절하는 것을 결과로 받고, 통과 조건(금액 없음, 누락 줄, 실제 호가)을 적음. 원본은 결함을 재현하는 용도라 통과로 적는 값이 없었음

원본 그대로 돌리면 위의 자리에서 시험 코드가 멈추거나, `test_desk_receipt_state_not_carried` 하나가 실패로 나옵니다.
