"""freqtrade 배포 파일(whl)에 든 바이낸스 USDT 무기한 배율 구간표를 futures_rules.json으로 줄인다.

사용: pip download --no-deps freqtrade; python3 -I build_futures_rules.py freqtrade-*.whl futures_rules.json
"""
import hashlib, json, sys, zipfile
whl, out = sys.argv[1:3]
z = zipfile.ZipFile(whl); name = next(n for n in z.namelist() if n.endswith("binance_leverage_tiers.json"))
raw = z.read(name); d = json.loads(raw)
sym = {}
for k, tiers in d.items():
    base, _, rest = k.partition("/")
    if rest == "USDT:USDT":
        sym[base + "USDT"] = [[t["minNotional"], t["maxNotional"], t["maxLeverage"], t["maintenanceMarginRate"], float(t["info"]["cum"])] for t in tiers]
head = dict(source=f"{whl.split('/')[-1]} 안의 {name} (freqtrade가 바이낸스에서 받아 배포한 표, 바이낸스에서 직접 확인한 값이 아님)",
            as_of="%d-%02d-%02d" % z.getinfo(name).date_time[:3], sha256=hashlib.sha256(raw).hexdigest(),
            columns=["포지션 하한 USDT", "포지션 상한 USDT", "최대 배율", "유지증거금률", "유지증거금 공제액 USDT"])
with open(out, "w", encoding="utf-8") as h:
    h.write(json.dumps(head, ensure_ascii=False)[:-1] + ',\n"symbols": {\n' + ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(sym.items())) + "\n}}\n")
print(len(sym), head["as_of"])
