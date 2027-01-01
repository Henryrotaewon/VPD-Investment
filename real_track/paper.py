"""실전용 모의매매. 하루 한 번, 한국 아침 9시 일봉이 끝난 뒤 업비트 공개 시세만 읽어 비트코인 비중을 정하고 지금 호가로 체결된 것으로 적는다.
주문, 계좌, 거래소 열쇠를 쓰는 코드가 없다.  python3 paper.py 장부폴더 [--rehearse]
A 평균선 넷: 종가가 20·40·80·160일 평균 위에 있는 개수 / 4
B 신고가 아홉 x 크기 조절: 5~360일 신고가 추세 아홉 개의 평균 x min(1, 25% / 최근 90일 변동성)
HOLD 비트코인을 늘 들고 있기(비교용).  비중은 신호 x size. 낙폭이 mark_fall을 처음 넘은 날을 적는다. stop_at이 있으면 그 낙폭에서 모두 팔고 멈춘다(지금은 없음)."""
import csv, json, math, os, sys, time, urllib.request
API = "https://api.upbit.com/v1/"; HERE = os.path.dirname(os.path.abspath(__file__)); MA = (20, 40, 80, 160); HIGH = (5, 10, 20, 30, 60, 90, 150, 250, 360); NEED = 1100
def get(path):
    for k in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(API + path, headers={"Accept": "application/json", "User-Agent": "paper-research/1.0"}), timeout=20) as r: return json.load(r)
        except Exception as e: err = e; time.sleep(1 + 2 * k)
    raise SystemExit(f"시세를 못 받음: {path} {err!r}")
def closes(today):                                            # 어제까지 끝난 일봉의 종가. today는 UTC 날짜(한국 9시에 바뀜)
    out, to = {}, today + "T00:00:00Z"
    while len(out) < NEED:
        d = get(f"candles/days?market=KRW-BTC&count=200&to={to}")
        for r in d: out[r["candle_date_time_utc"][:10]] = float(r["trade_price"])
        if len(d) < 200: break
        to = d[-1]["candle_date_time_utc"] + "Z"; time.sleep(.15)
    out.pop(today, None); ks = sorted(out); gap = (time.mktime(time.strptime(today, "%Y-%m-%d")) - time.mktime(time.strptime(ks[-1], "%Y-%m-%d"))) / 86400
    if round(gap) != 1 or len(ks) < 400: raise SystemExit(f"일봉이 모자라거나 어제 봉이 없음: 마지막 {ks[-1]}, {len(ks)}개")
    return [out[k] for k in ks]
def high_trend(c, n):                                         # n일 신고가에 사고, n일 고저 가운데(오르기만 하는 선)를 밑돌면 판다
    on, stop = False, 0.
    for i in range(n, len(c)):
        w = c[i - n + 1:i + 1]; hi, mid = max(w), (max(w) + min(w)) / 2
        if on and c[i] < stop: on = False
        elif on: stop = max(stop, mid)
        if not on and c[i] >= hi: on, stop = True, mid
    return on
def targets(c):
    r = [math.log(b / a) for a, b in zip(c[-91:-1], c[-90:])]; m = sum(r) / 90; vol = (sum((x - m) ** 2 for x in r) / 90 * 365) ** .5
    return dict(A=sum(c[-1] > sum(c[-n:]) / n for n in MA) / 4, B=sum(high_trend(c, n) for n in HIGH) / 9 * min(1, .25 / vol), HOLD=1.), vol
def walk(units, amount, buy):                                 # 호가를 위에서부터 먹는다. 살 때 amount는 원, 팔 때는 코인. (코인, 원)을 돌려준다
    left, q, krw = amount, 0., 0.
    for u in units:
        p, z = float(u["ask_price" if buy else "bid_price"]), float(u["ask_size" if buy else "bid_size"]); k = min(left, p * z if buy else z); q += k / p if buy else k; krw += k if buy else k * p; left -= k
        if left <= amount * 1e-9: return q, krw
    raise SystemExit("보이는 잔량으로 다 못 채움. 기록하지 않음")
def step(a, tgt, size, units, S):                             # 계좌 하나를 목표 비중으로. 바뀐 내용을 돌려준다
    bid = float(units[0]["bid_price"]); eq = a["krw"] + a["btc"] * bid; a["peak"] = max(a["peak"], eq); act, px, fee = "그대로", None, 0.
    if S["stop_at"] and 1 - eq / a["peak"] >= S["stop_at"]: a["stopped"] = True
    w = 0. if a["stopped"] else tgt * size; cur = a["btc"] * bid / eq; d = (w - cur) * eq
    if (abs(w - cur) > .05 * max(size, .2) or (w == 0 and a["btc"] > 0)) and (abs(d) >= 5000 or w == 0):
        if d > 0: k = min(d, a["krw"] / (1 + S["fee"])); q, krw = walk(units, k, True); fee = krw * S["fee"]; a["btc"] += q; a["krw"] -= krw + fee; act = "삼"
        else: q0 = a["btc"] if w == 0 else min(a["btc"], -d / bid); q, krw = walk(units, q0, False); fee = krw * S["fee"]; a["btc"] = 0. if w == 0 else a["btc"] - q; a["krw"] += krw - fee; act = "팖"
        px = krw / q
    if a["stopped"]: act += "(한도에 닿아 멈춤)"
    eq = a["krw"] + a["btc"] * bid; return dict(목표=round(w, 4), 한일=act, 체결가=px and round(px), 수수료=round(fee, 1), 원화=round(a["krw"]), 비트코인=round(a["btc"], 8), 평가금액=round(eq), 낙폭=round(1 - eq / a["peak"], 4), 한도넘음="예" if 1 - eq / a["peak"] >= S["mark_fall"] else "")
def main(out, rehearse=False):
    S = json.load(open(f"{HERE}/settings.json"))
    if not (S["started"] or rehearse): print("아직 시작하지 않음(settings.json started=false)"); return
    now = time.time(); today = time.strftime("%Y-%m-%d", time.gmtime(now)); kst = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now + 32400)); os.makedirs(out, exist_ok=True); f = f"{out}/state.json"
    st = json.load(open(f)) if os.path.exists(f) else dict(last="", acc={k: dict(krw=float(S["start_krw"]), btc=0., peak=float(S["start_krw"]), stopped=False) for k in ("A", "B", "HOLD")})
    if st["last"] == today: print("오늘은 이미 적음"); return
    c = closes(today); t, vol = targets(c); ob = get("orderbook?markets=KRW-BTC")[0]; u = ob["orderbook_units"]
    if abs(time.time() - ob["timestamp"] / 1000) > 60: raise SystemExit("호가가 오래됨. 기록하지 않음")
    Z = S["size"]; rows = []
    for k, a in st["acc"].items(): rows.append(dict(한국시각=kst, 계좌=k, 신호=round(t[k], 4), 크기=Z[k], **step(a, t[k], Z[k], u, S), 어제종가=c[-1], 매수호가=u[0]["bid_price"], 매도호가=u[0]["ask_price"], 변동성=round(vol, 3)))
    for x in rows:
        if x["한도넘음"]: st["acc"][x["계좌"]].setdefault("marked", today)
    st["last"] = today; L = f"{out}/ledger.csv"; new = not os.path.exists(L)
    with open(L, "a", newline="") as h:
        w = csv.DictWriter(h, list(rows[0]))
        if new: w.writeheader()
        w.writerows(rows)
    json.dump(st, open(f + ".tmp", "w"), ensure_ascii=False, indent=1); os.replace(f + ".tmp", f); [print(json.dumps(r, ensure_ascii=False)) for r in rows]
if __name__ == "__main__": main(sys.argv[1], "--rehearse" in sys.argv)
