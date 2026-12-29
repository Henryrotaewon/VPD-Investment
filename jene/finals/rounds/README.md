# 본선 라운드 원장 폴더

- 라운드별 폴더: `round1/`, `round2/`, `round3/` — **라운드 시작 시각(09:00 KST) 이후 첫 실행에서 엔진이 만든다.**
  시작 전에는 아무 파일도 여기 두지 않는다(빈 장부 사전 제출 금지).
- 각 폴더의 파일: `ledger.jsonl`(append-only 원장·해시 체인), `state.json`, `equity_curve.csv`,
  `briefing_latest.md`, `runs.jsonl`.
- 라운드마다 500만원 전액 현금으로 새로 시작한다. 이전 라운드 폴더는 지우거나 고치지 않는다(보존).
- 감사: `python3 jene/finals/audit.py jene/finals/rounds/round1/ledger.jsonl`
