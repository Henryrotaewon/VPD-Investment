"""OKX 무기한의 공개 체결 1년을 5분 단위 [매수 주도, 매도 주도, 큰 주문 매수, 큰 주문 매도] 달러로 줄인다. python3 whale_trades.py OUTDIR COIN...
같은 1/1000초, 같은 방향의 체결은 주문 하나로 묶는다. '큰 주문'은 (가) 전날 주문 크기의 상위 0.5%보다 큰 것, (나) 10만 달러 이상. (가)의 기준은 전날 값이라 미리 알 수 있다."""
import io, json, os, sys, time, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
import numpy as np, pyarrow.csv as pc
out, coins = sys.argv[1], sys.argv[2:]; os.makedirs(out, exist_ok=True); T0 = 1766793600 - 2 * 86400; DAYS = 372
def get(u, t=90):
    for k in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=t) as r: return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
        except Exception: pass
        time.sleep(2 + 2 * k)
    return None
CT = {x["instId"]: float(x["ctVal"]) for x in json.loads(get("https://www.okx.com/api/v5/public/instruments?instType=SWAP"))["data"] if x["settleCcy"] == "USDT"}
def day(a):
    c, i = a; d = time.strftime("%Y-%m-%d", time.gmtime(T0 + i * 86400)); b = get(f"https://static.okx.com/cdn/okex/traderecords/trades/daily/{d.replace('-', '')}/{c}-USDT-SWAP-trades-{d}.zip")
    if not b: return i, None
    z = zipfile.ZipFile(io.BytesIO(b)); t = pc.read_csv(io.BytesIO(z.read(z.namelist()[0]))); ms = t["created_time"].to_numpy().astype(np.int64); u = t["price"].to_numpy().astype(float) * t["size"].to_numpy().astype(float) * CT[c + "-USDT-SWAP"]; buy = np.array(t["side"].to_numpy(zero_copy_only=False) == "buy")
    k = ms * 2 + buy; o = np.argsort(k, kind="stable"); k, u = k[o], u[o]; s = np.r_[0, np.where(np.diff(k))[0] + 1]; k = k[s]; u = np.add.reduceat(u, s); return i, ((k // 2 // 1000 - T0) // 300, k % 2, u, np.quantile(u, .995))      # 주문마다 (5분 칸, 매수 여부, 달러), 그날의 상위 0.5% 기준
for c in coins:
    t = time.time(); X = np.zeros((DAYS * 288, 6), np.float32); thr = None; got = 0
    with ThreadPoolExecutor(3) as ex:
        for a in range(0, DAYS, 6):
            for i, r in ex.map(day, [(c, j) for j in range(a, min(a + 6, DAYS))]):
                if r is None: thr = None; continue
                b, y, u, q = r; m = (b >= 0) & (b < len(X)); b, y, u = b[m], y[m], u[m]; got += 1
                for w, col in ((None, 0), (u >= (thr if thr else 1e18), 2), (u >= 1e5, 4)):
                    for side in (1, 0):
                        z = (y == side) if w is None else (y == side) & w; X[:, col + 1 - side] += np.bincount(b[z], u[z], len(X)).astype(np.float32)
                thr = q
    np.savez_compressed(f"{out}/{c}.npz", x=X, t0=T0); s = X.sum(0); print(c, "받은 날", got, f"{time.time() - t:.0f}s", "큰 주문 비중", f"{s[2:4].sum() / max(s[:2].sum(), 1):.1%} {s[4:].sum() / max(s[:2].sum(), 1):.1%}", flush=True)
