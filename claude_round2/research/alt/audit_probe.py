"""감사 보완용 실측: 거래대금 상위 20개의 OKX 공식 구간표와 우리 포지션 크기, 펀딩 응답의 칸, 업비트 공개 입출금 현황을 읽을 수 있는지."""
import json, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[2]))
import market as M, strategy as S
mk = M.Live(); p = S.params(json.loads((Path(M.__file__).parent / "settings.json").read_text()))
top = [(n, v) for n, v in mk.volumes() if v >= p["min_volume"] and n.split("-")[0] not in S.STABLE][:20]; eqs = (3700, 7400)
for n, v in top:
    d = sorted((x for x in mk.okx(f"public/position-tiers?instType=SWAP&tdMode=cross&instFamily={n[:-5]}") if x["instFamily"] == n[:-5]), key=lambda x: int(x["tier"])); px, _ = mk.mark(n); ct = mk.instruments()[n]["ct"]
    rows = mk.candles(n, "1H", limit=77); z, dv = S.signal(rows, p); st = S.stop_width(dv or .04, p); out = []
    for eq in eqs:
        lev = 1e9
        for _ in range(4):
            q = eq * min(lev, S.leverage(st, 1e9, p)) / px; t = next((x for x in d if q <= float(x["maxSz"]) * ct), d[-1]); lev = S.leverage(st, float(t["maxLever"]), p)
        out.append((round(eq * lev), round(lev, 1), int(t["tier"]), float(t["mmr"])))
    print(n, f"{v/1e6:.0f}M", "구간 상한(USDT)", [round(float(x["maxSz"]) * ct * px) for x in d[:4]], "유지", [x["mmr"] for x in d[:4]], "손절폭", round(st, 3), "포지션(원금, 두 배일 때)", out, flush=True); time.sleep(.15)
f = mk.okx("public/funding-rate?instId=BTC-USDT-SWAP")[0]; print("펀딩", f); print("이력", mk.okx("public/funding-rate-history?instId=BTC-USDT-SWAP&limit=2"))
for u in ("https://ccx.upbit.com/api/v1/status/wallet", "https://api.upbit.com/v1/status/wallet"):
    try:
        d = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 paper-arena", "Accept": "application/json"}), timeout=10)); print(u, len(d), [x for x in d if x.get("currency") == "USDT"])
    except Exception as e: print(u, type(e).__name__, getattr(e, "code", ""), getattr(e, "read", lambda: b"")()[:200])
