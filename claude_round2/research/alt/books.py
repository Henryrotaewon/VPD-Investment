"""업비트와 빗썸 원화마켓의 실제 호가를 약 2초마다 함께 받아, 비용을 모두 뺀 뒤에도 남는 차익 기회를 적는다. 거래하지 않고 재기만 한다.

  python3 books.py OUTDIR SECONDS
비용: 업비트 0.05%, 빗썸 0.25% (확정 수수료) + 편도 0.05%씩. 물량: 단계마다 보이는 잔량의 10%. 두 호가의 수신시각 차이 2초, 각 호가 5초.
events.jsonl.gz: 비용을 빼고 -0.1%보다 나은 순간 전부(양쪽 단계와 시각). minute.jsonl.gz: 1분마다 모든 코인의 최우선 호가, OKX 선물 최우선 호가, USDT 호가.
"""
import gzip, json, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
UP, BI, OK = "https://api.upbit.com/v1/", "https://api.bithumb.com/v1/", "https://www.okx.com/api/v5/"
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True); end = time.time() + int(sys.argv[2]); COST = dict(u=.001, b=.003)

def get(url, timeout=6):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=timeout) as r: return json.load(r), time.time() * 1000
def markets():
    a, b = ({x["market"] for x in get(h + "market/all")[0] if x["market"].startswith("KRW-")} for h in (UP, BI)); return sorted(a & b), len(a), len(b)

M, na, nb = markets(); print("공통 원화마켓", len(M), "업비트", na, "빗썸", nb, flush=True)
P = [M[i:i + 60] for i in range(0, len(M), 60)]; pool = ThreadPoolExecutor(12)
stamp = time.strftime("%m%d_%H%M", time.gmtime()); ev = gzip.open(out / f"events_{stamp}.jsonl.gz", "at"); mi = gzip.open(out / f"minute_{stamp}.jsonl.gz", "at")
def pull(h, ms): d, t = get(h + "orderbook?markets=" + ",".join(ms)); return {x["market"]: (x["timestamp"], t, x["orderbook_units"][:15]) for x in d}
n = err = hits = 0; last = 0; gaps = []; seen = {}
def status():
    try: return {k: (v["deposit_status"], v["withdrawal_status"]) for k, v in get("https://api.bithumb.com/public/assetsstatus/ALL")[0]["data"].items()}
    except Exception as e: return str(e)[:80]
mi.write(json.dumps(dict(t=time.time() * 1000, bithumb_wallet=status())) + "\n")
while time.time() < end:
    a = time.time(); fs = [(p, pool.submit(pull, UP, p), pool.submit(pull, BI, p)) for p in P]; U, B = {}, {}
    for p, x, y in fs:
        try: u, b = x.result(), y.result(); U.update(u); B.update(b)
        except Exception as e: err += 1; msg = repr(e)[:100]
    now = time.time() * 1000; n += 1
    for m in U:
        if m not in B: continue
        (tu, ru, lu), (tb, rb, lb) = U[m], B[m]
        if abs(ru - rb) > 2000 or now - min(tu, ru) > 5000 or now - min(tb, rb) > 5000: ok = False      # 발행시각이 오래된 호가는 얇은 코인에서 흔하다. 따로 센다
        else: ok = True
        if not lu or not lb: continue
        for d, buy, sell, cb, cs in (("ub", lu, lb, COST["u"], COST["b"]), ("bu", lb, lu, COST["b"], COST["u"])):      # ub: 업비트에서 사고 빗썸에서 팖
            ask, bid = buy[0]["ask_price"], sell[0]["bid_price"]
            if ask <= 0 or bid <= 0: continue
            net = bid * (1 - cs) / (ask * (1 + cb)) - 1
            if net > -.001:
                hits += net > 0; key = (m, d); sig = (ask, buy[0]["ask_size"], bid, sell[0]["bid_size"])
                if seen.get(key) == sig: continue                         # 똑같은 호가는 한 번만
                seen[key] = sig
                A = [[x["ask_price"], x["ask_size"]] for x in buy if x["ask_price"] * (1 + cb) < bid * (1 - cs) * 1.001][:15]; Z = [[x["bid_price"], x["bid_size"]] for x in sell if x["bid_price"] * (1 - cs) * 1.001 > ask * (1 + cb)][:15]
                ev.write(json.dumps(dict(t=round(now), m=m[4:], d=d, net=round(net, 6), ok=ok, tu=tu, ru=round(ru), tb=tb, rb=round(rb), a=A, b=Z), separators=(",", ":")) + "\n")
    if now // 60000 != last:
        last = now // 60000
        try: o = {x["instId"][:-10]: (float(x["bidPx"]), float(x["askPx"]), float(x["volCcy24h"]) * float(x["last"])) for x in get(OK + "market/tickers?instType=SWAP")[0]["data"] if x["instId"].endswith("-USDT-SWAP") and x["bidPx"] and x["askPx"]}
        except Exception: o = {}
        mi.write(json.dumps(dict(t=round(now), q={m[4:]: (U[m][2][0]["bid_price"], U[m][2][0]["ask_price"], B[m][2][0]["bid_price"], B[m][2][0]["ask_price"]) + o.get(m[4:], ())[:2] for m in U if m in B and U[m][2] and B[m][2]}), separators=(",", ":")) + "\n")
    if n % 300 == 0: print(time.strftime("%H:%M:%S"), "바퀴", n, "실패", err, "0보다 나은 순간", hits, flush=True); ev.flush(); mi.flush()
    time.sleep(max(0, 2 - (time.time() - a)))
ev.close(); mi.close(); print("끝", n, "실패", err, msg if err else "", "0보다 나은 순간", hits)
