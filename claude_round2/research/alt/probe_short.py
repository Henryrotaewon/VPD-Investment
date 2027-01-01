"""초단타 시험에 쓸 수 있는 공개 자료가 얼마나 있는지 본다. OKX 1분봉의 길이, 체결 자료 내려받기, 국내 세 곳의 1분봉."""
import io, json, sys, time, urllib.request, zipfile, csv
def raw(u, n=None, t=40):
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=t) as r: return r.status, dict(r.headers), r.read(n) if n else r.read()
def show(nm, f):
    t = time.time()
    try: print(nm, "|", f(), f"{time.time() - t:.1f}s", flush=True)
    except Exception as e: print(nm, "| 실패", repr(e)[:200], getattr(e, "read", lambda *_: b"")(200) if hasattr(e, "read") else "", flush=True)
iso = lambda s: time.strftime("%Y-%m-%d %H:%M", time.gmtime(s)); now = int(time.time())
for days in (30, 180, 360):
    a = (now - days * 86400) * 1000
    show(f"OKX 1분봉 {days}일 전", lambda: [iso(int(x[0]) / 1000) for x in json.loads(raw(f"https://www.okx.com/api/v5/market/history-candles?instId=NEAR-USDT-SWAP&bar=1m&limit=100&after={a}")[2])["data"]][:1])
    show(f"OKX 1초봉 {days}일 전", lambda: [iso(int(x[0]) / 1000) for x in json.loads(raw(f"https://www.okx.com/api/v5/market/history-candles?instId=NEAR-USDT-SWAP&bar=1s&limit=100&after={a}")[2])["data"]][:1])
def zipinfo(u):
    s, h, b = raw(u, t=120); z = zipfile.ZipFile(io.BytesIO(b)); n = z.namelist()[0]; f = io.TextIOWrapper(z.open(n), "utf-8"); return len(b), n, z.getinfo(n).file_size, [next(f).strip() for _ in range(3)]
for d in ("2026-12-20", "2026-11-01", "2026-07-01"):
    for kind in ("trades", "aggtrades"):
        show(f"OKX {kind} {d}", lambda: zipinfo(f"https://static.okx.com/cdn/okex/traderecords/{kind}/daily/{d.replace('-', '')}/NEAR-USDT-SWAP-{kind}-{d}.zip"))
for mod in (1, 2, 4, 5, 6):
    a, b = (now - 5 * 86400) * 1000, (now - 3 * 86400) * 1000
    show(f"OKX 자료 목록 module {mod}", lambda: raw(f"https://www.okx.com/api/v5/public/market-data-history?module={mod}&instType=SWAP&instFamilyList=NEAR-USDT&dateAggrType=daily&begin={a}&end={b}")[2][:700].decode())
for days in (7, 30, 90, 180, 360):
    s = now - days * 86400
    show(f"빗썸 1분봉 {days}일 전", lambda: [(x["candle_date_time_kst"]) for x in json.loads(raw(f"https://api.bithumb.com/v1/candles/minutes/1?market=KRW-XRP&count=3&to={time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(s + 32400))}")[2])][:1])
    show(f"코인원 1분봉 {days}일 전", lambda: [iso(x["timestamp"] / 1000) for x in json.loads(raw(f"https://api.coinone.co.kr/public/v2/chart/KRW/XRP?interval=1m&timestamp={s * 1000}&size=500")[2])["chart"]][:1])
    show(f"디지털엑스 1분봉 {days}일 전", lambda: [iso(x["timestamp"] / 1000) for x in json.loads(raw(f"https://api.digitalx.miraeasset.com/v2/candles?symbol=xrp_krw&interval=1&end={s * 1000}&limit=200")[2])["data"]][:1])
show("빗썸 수수료 공지 밖: 거래 많은 코인", lambda: [(x["market"], round(x["acc_trade_price_24h"] / 1e8)) for x in sorted(json.loads(raw("https://api.bithumb.com/v1/ticker?markets=" + ",".join(y["market"] for y in json.loads(raw("https://api.bithumb.com/v1/market/all")[2]) if y["market"].startswith("KRW-")))[2]), key=lambda x: -x["acc_trade_price_24h"])[:25]])
show("코인원 거래 많은 코인", lambda: [(x["target_currency"], round(float(x["quote_volume"]) / 1e8, 1)) for x in sorted(json.loads(raw("https://api.coinone.co.kr/public/v2/ticker_new/KRW")[2])["tickers"], key=lambda x: -float(x["quote_volume"]))[:20]])
show("디지털엑스 거래 많은 코인", lambda: [(x["symbol"], round(float(x["quoteVolume"]) / 1e8, 1)) for x in sorted(json.loads(raw("https://api.digitalx.miraeasset.com/v2/tickers")[2])["data"], key=lambda x: -float(x.get("quoteVolume") or 0))[:20]])
