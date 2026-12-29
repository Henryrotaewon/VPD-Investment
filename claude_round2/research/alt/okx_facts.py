"""감사 요청의 근거: 지금 거래대금 상위 종목의 OKX 계약 규칙과 유지증거금 구간표(공개 API 원본), 바이낸스 공개 표와 합친 결과."""
import json, sys, time
from pathlib import Path
H = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(H))
from core import iso
from market import Live, TABLE, TABLE_DATE, contract
import strategy as S
mk = Live(); P = json.loads((H / "settings.json").read_text(encoding="utf-8"))["strategy"]; P = S.params(P) if hasattr(S, "params") else P
raw = {x["instId"]: x for x in mk.okx("public/instruments?instType=SWAP")}; names = [n for n, v in mk.volumes() if v >= 2e7 and n.split("-")[0] not in S.STABLE][:20]; out = dict(checked_kst=iso(mk.now()), source="www.okx.com 공개 API public/instruments, public/position-tiers", binance_table_date=TABLE_DATE, symbols={})
for n in names:
    x = raw[n]; px = mk.book(n, 1)["asks"][0][0]; t, at = mk.tiers(n, px); d = [y for y in mk.okx(f"public/position-tiers?instType=SWAP&tdMode=cross&instFamily={n[:-5]}") if y["instFamily"] == n[:-5]]; time.sleep(.25); first = d and min(d, key=lambda y: int(y["tier"]))
    out["symbols"][n] = dict(binance_contract=contract(n), ctVal=x["ctVal"], ctMult=x["ctMult"], ctValCcy=x["ctValCcy"], lotSz=x["lotSz"], minSz=x["minSz"], lever=x["lever"], price=px, order_step_usdt=round(float(x["ctVal"]) * float(x["ctMult"]) * float(x["lotSz"]) * px, 4),
                             okx_tier1=dict(maxSz=first["maxSz"], maxLever=first["maxLever"], mmr=first["mmr"], imr=first["imr"]), binance_tier1=TABLE[contract(n)[0]][0], used=[dict(up_to_usdt=round(r[0] * px), max_leverage=r[1], mmr=r[2]) for r in t[:4]])
print("JSON " + json.dumps(out, ensure_ascii=False, separators=(",", ":")))
for n, x in out["symbols"].items(): print(n, x["binance_contract"], "계약", x["ctVal"], x["ctValCcy"], "주문 단위", x["order_step_usdt"], "USDT | OKX", x["okx_tier1"], "| 바이낸스 표", x["binance_tier1"], "| 쓰는 값", x["used"][:3])
