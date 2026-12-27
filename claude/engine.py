"""일주일 모의 대결 엔진 (claude/). 실제 주문, 거래소 키, 계좌 연결 코드는 없다.

공개 시세만 읽는다. 표준 라이브러리만 쓴다. MAGI1/2/3 코드와 자료는 읽지도 쓰지도 않는다.
"""
import argparse, csv, json, math, os, statistics as st, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
CFG = dict(
    start_krw=5_000_000, target_mult=2.0, days=7,
    leverage=7.0,            # 전략이 원하는 배율 (v5, 12월 27일 5 -> 7). 실제로는 아래 확인된 한도를 넘지 않는다
    fee=0.0010,              # 한쪽 수수료
    slip=0.0005,             # 호가를 훑은 체결가에 더하는 불리한 미끄러짐, 한쪽
    interest_per_min=0.0003 / 480,  # 8시간 0.03% 가정, 포지션 전체 금액에 부과
    strategy="v6",           # 바뀐 시각과 이유는 CHANGES.md. 이미 열린 포지션에는 적용하지 않는다
    stop_days=1.5,           # 추적 손절 폭 = 하루치 변동성 x 1.5
    min_stop=0.02, max_stop=0.18,
    add_below=0.75,          # 포지션이 목표의 75% 아래로 줄면 채움 (이익 재투자). 이익을 일부 확정한 포지션은 채우지 않는다
    take_at=1.0,             # 진입가에서 손절 폭만큼 유리하게 가면 (v4, 근거는 CHANGES.md)
    take_frac=0.5,           # 그 가격에 미리 걸어 둔 주문으로 절반을 확정하고
    trail_after=0.5,         # 나머지는 추적 손절 폭을 절반으로 좁히고
    breakeven=0.003,         # 손절선이 진입가 + 0.3%(나갈 때 수수료와 미끄러짐)보다 불리해지지 않게 한다
    lock_hours=24,           # 대회 끝 24시간 전부터 (v6)
    lock_mult=1.5,           # 평가금액이 시작 자본의 1.5배(750만원) 이상이면 지금 호가로 정리하고 새로 열지 않는다
    min_score=2.0, universe=20, min_quote_volume=20_000_000, min_order_usdt=10,
)
STABLE = set("USDC FDUSD TUSD USDP DAI BUSD USDE USD1 PYUSD RLUSD USDS USDG XUSD BFUSD USDD GUSD LUSD FRAX EUR EURI AEUR GBP TRY BRL JPY AUD "
             "PAXG XAUT WBTC WBETH BNSOL WETH STETH".split())
STRATEGY = ("1일과 3일 추세가 뚜렷하고 비트코인 방향과 함께 가는 거래대금 상위 코인 하나를 롱 또는 숏으로 잡아요. 선물 교차 증거금으로 계산하고, 배율은 7배까지예요(12월 27일 v5부터, 그 전엔 5배. 한도는 11월 30일 자 공개 구간표가 근거). "
            "하루 변동폭의 1.5배만큼 되밀리면 팔아요. 12월 27일 v4부터는 손절 폭만큼 이익이 나면 절반을 확정하고, 나머지는 손절 폭을 절반으로 좁히고 진입가 아래로는 내려가지 않게 지켜요. "
            "v6부터는 대회 끝 24시간 전부터 평가금액이 750만원(1.5배) 이상이면 정리하고 쉬어 선두를 지켜요. 단, 하루 안에 기록된 경쟁자가 더 앞서 있으면 정리하지 않아요.")


LIMITS = Path(__file__).with_name("limits.json")
APPROVED = Path(__file__).with_name("approved_corrections.json")
RIVALS = Path(__file__).with_name("rivals.json")


def rival_ahead(our_pct, now_ms):
    """사람이 올린 rivals.json에서 오래되지 않은 경쟁자 중 우리보다 앞선 이가 있으면 (True, 설명). 파일이 없거나 모두 오래되면 (False, 설명)."""
    try:
        d = json.loads(RIVALS.read_text(encoding="utf-8"))
        fresh = [r for r in d["rivals"] if now_ms - datetime.fromisoformat(r["read_at"]).timestamp() * 1000 <= d.get("stale_hours", 24) * 3_600_000]
    except Exception as e:
        return False, f"경쟁자 파일을 읽지 못해 고정 기준만 씀 ({type(e).__name__})"
    if not fresh:
        return False, "경쟁자 기록이 모두 오래돼 고정 기준만 씀"
    top = max(fresh, key=lambda r: r["return_pct"])
    return top["return_pct"] > our_pct, f"가장 앞선 경쟁자 {top['name']} {top['return_pct']:+.2f}% ({top['read_at']} 기록)"


_R = json.loads(Path(__file__).with_name("futures_rules.json").read_text(encoding="utf-8"))
RULES, RULES_DATE = _R["symbols"], _R["as_of"]


def tier(sym, notional_usdt):
    """USDT 무기한 배율 구간표에서 이 포지션 금액의 (최대 배율, 유지증거금률, 공제액)."""
    for lo, hi, lev, mmr, cum in RULES[sym]:
        if notional_usdt <= hi:
            return lev, mmr, cum
    return 0.0, 1.0, 0.0        # 표의 가장 큰 구간보다 크면 열 수 없음


def max_leverage(sym, cfg, notional_usdt=0.0):
    """전략 상한, 화면에서 확인한 한도(있으면), 이 포지션 크기의 구간표 한도 중 가장 작은 값. 표에 없는 종목은 열지 않는다."""
    known = json.loads(LIMITS.read_text(encoding="utf-8")) if LIMITS.exists() else {}
    cap = known.get(sym, {}).get("max_leverage", cfg["leverage"])
    return min(cfg["leverage"], float(cap), tier(sym, notional_usdt)[0] if sym in RULES else 0.0)


def limit_source(sym):
    """배율 한도의 근거: 바이낸스 화면(screen) 또는 공개 구간표(table)."""
    known = json.loads(LIMITS.read_text(encoding="utf-8")) if LIMITS.exists() else {}
    return f"screen {known[sym]['checked_at']}" if known.get(sym, {}).get("checked_at") else f"table {RULES_DATE}"


def liquidation_price(p, wallet_usdt):
    """교차 증거금: 지갑 + 미실현손익 = 유지증거금이 되는 가격."""
    q = p["qty"]
    _, mmr, cum = tier(p["symbol"], abs(q) * p["mark"])
    return (q * p["entry"] - wallet_usdt - cum) / (q - mmr * abs(q))


class DataGap(Exception):
    pass


# ---------------------------------------------------------------- 공개 시세
class Live:
    BN = "https://data-api.binance.vision/api/v3/"

    def _get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "paper-arena/1.0", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)
        except Exception as e:
            raise DataGap(f"{url.split('/')[2]}: {type(e).__name__} {getattr(e, 'code', '')}".strip())

    def usdtkrw(self):
        """업비트와 빗썸의 KRW-USDT. 하나만 되면 그 값을, 둘 다 되면 평균을 쓴다."""
        out, err = {}, []
        for name, host in (("upbit", "api.upbit.com"), ("bithumb", "api.bithumb.com")):
            try:
                out[name] = float(self._get(f"https://{host}/v1/ticker?markets=KRW-USDT")[0]["trade_price"])
            except (DataGap, KeyError, IndexError, TypeError, ValueError) as e:
                err.append(f"{name}: {e}")
        if not out:
            raise DataGap("KRW-USDT 없음 " + "; ".join(err))
        if len(out) == 2 and abs(out["upbit"] / out["bithumb"] - 1) > 0.03:
            raise DataGap(f"KRW-USDT 두 거래소 값이 3% 넘게 다름 {out}")
        return sum(out.values()) / len(out), out, err

    def margin_ok(self, sym):
        s = self._get(self.BN + "exchangeInfo?symbol=" + sym)["symbols"][0]
        if sym not in RULES:
            return False
        return s["status"] == "TRADING" and bool(s.get("isMarginTradingAllowed"))

    def universe(self, cfg):
        info = self._get(self.BN + "exchangeInfo")
        ok = {s["symbol"] for s in info["symbols"] if s["quoteAsset"] == "USDT" and s["status"] == "TRADING"
              and s.get("isMarginTradingAllowed") and s["baseAsset"] not in STABLE and s["symbol"] in RULES}
        t = [x for x in self._get(self.BN + "ticker/24hr") if x["symbol"] in ok]
        t = [x for x in t if float(x["quoteVolume"]) >= cfg["min_quote_volume"]]
        t.sort(key=lambda x: -float(x["quoteVolume"]))
        names = [x["symbol"] for x in t[:cfg["universe"]]]
        return ["BTCUSDT"] + [n for n in names if n != "BTCUSDT"]

    def klines(self, sym, interval, start_ms=None, limit=100):
        q = f"klines?symbol={sym}&interval={interval}&limit={limit}" + (f"&startTime={start_ms}" if start_ms else "")
        return [dict(t=k[0], o=float(k[1]), h=float(k[2]), l=float(k[3]), c=float(k[4]), end=k[6])
                for k in self._get(self.BN + q)]

    def book(self, sym):
        b = self._get(self.BN + f"depth?symbol={sym}&limit=500")
        return {s: [(float(p), float(q)) for p, q in b[s]] for s in ("bids", "asks")}


# ---------------------------------------------------------------- 계산
def walk(levels, qty):
    """호가를 위에서부터 채운 평균 체결가. 물량이 모자라면 체결하지 않는다."""
    left, cost = qty, 0.0
    for p, q in levels:
        take = min(left, q); cost += take * p; left -= take
        if left <= 1e-12:
            return cost / qty
    raise DataGap("호가 물량 부족")


def signal(hours):
    """닫힌 1시간봉 73개 이상 -> (점수, 하루 변동성). 24시간과 72시간 방향이 다르면 0점."""
    c = [k["c"] for k in hours][-73:]
    if len(c) < 73:
        return 0.0, None
    v = st.pstdev([math.log(b / a) for a, b in zip(c[-49:], c[-48:])])
    if v < 0.0005:           # 사실상 움직이지 않는 코인(스테이블 등)은 제외
        return 0.0, None
    z24 = math.log(c[-1] / c[-25]) / (v * 24 ** .5)
    z72 = math.log(c[-1] / c[-73]) / (v * 72 ** .5)
    return (0.5 * z24 + 0.5 * z72 if z24 * z72 > 0 else 0.0), v * 24 ** .5


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, KST).isoformat(timespec="seconds")


class Account:
    def __init__(self, state, cfg=CFG):
        self.s, self.cfg, self.new_trades, self.corrections = state, cfg, [], []
        self.s.setdefault("start_wallet_krw", float(cfg["start_krw"]))

    @staticmethod
    def fresh(now, fx, cfg=CFG):
        return dict(version=1, started_ms=now, end_ms=now + cfg["days"] * 86_400_000, status="running",
                    wallet_krw=float(cfg["start_krw"]), position=None, last_signal_hour=None,
                    trades=0, usdtkrw=fx, last_ok_ms=now)

    def equity(self, px=None):
        p = self.s["position"]
        if not p:
            return self.s["wallet_krw"]
        px = px or p["mark"]
        return self.s["wallet_krw"] + p["qty"] * (px - p["entry"]) * self.s["usdtkrw"]

    @staticmethod
    def line(p):
        """지금 걸려 있는 손절선: 최고점(숏은 최저점)에서 추적 손절 폭만큼, 이익을 일부 확정했으면 본전선보다 불리하지 않게."""
        sgn = 1 if p["qty"] > 0 else -1
        x = p["best"] * (1 - sgn * p["stop"] * ((p.get("trail_after") or 1.0) if p.get("took") else 1.0))
        if p.get("floor"):
            x = max(x, p["floor"]) if sgn > 0 else min(x, p["floor"])
        return x

    @staticmethod
    def take_price(p):
        """절반을 확정하는 가격. 아직 확정하지 않은 v4 포지션에만 있다."""
        if not p.get("take_at") or p.get("took"):
            return None
        sgn = 1 if p["qty"] > 0 else -1
        return p["entry"] * (1 + sgn * p["take_at"] * p["stop"])

    def net(self, px):
        """지금 이 가격에 닫았을 때 남는 금액."""
        p = self.s["position"]
        if not p:
            return self.s["wallet_krw"]
        f = px * (1 - math.copysign(self.cfg["slip"], p["qty"]))
        return self.equity(f) - abs(p["qty"]) * f * self.s["usdtkrw"] * self.cfg["fee"]

    def _log(self, ms, action, sym, qty, price, fee, reason, pnl=None, **more):
        self.s["trades"] += 1
        self.new_trades.append(dict(n=self.s["trades"], time_kst=iso(ms), action=action, exchange="binance", symbol=sym,
                                    side="long" if qty > 0 else "short", qty=abs(qty), price_usdt=price,
                                    usdtkrw=self.s["usdtkrw"], notional_krw=round(abs(qty) * price * self.s["usdtkrw"]),
                                    fee_krw=round(fee), realized_krw=None if pnl is None else round(pnl),
                                    wallet_krw=round(self.s["wallet_krw"]), reason=reason, **more))

    def buy_or_short(self, ms, sym, dqty, price, stop, reason, mark=None, lev=5.0):
        fx, p = self.s["usdtkrw"], self.s["position"]
        fee = abs(dqty) * price * fx * self.cfg["fee"]
        self.s["wallet_krw"] -= fee
        if p:
            q = p["qty"] + dqty
            p["entry"] = (p["entry"] * p["qty"] + price * dqty) / q
            p["qty"] = q     # checked_ms는 그대로 둔다: 이 분의 봉 전체를 늘어난 물량으로 불리하게 점검
        else:
            self.s["position"] = dict(symbol=sym, qty=dqty, entry=price, mark=mark or price, best=price, stop=stop,
                                      opened_ms=ms, checked_ms=ms, mark_ms=ms, interest_krw=0.0, lev=lev,
                                      take_at=self.cfg.get("take_at"), took=False, floor=None)
        if mark:             # 내 체결가가 아니라 지금 되팔 수 있는 반대편 호가로 평가한다
            self.s["position"]["mark"], self.s["position"]["mark_ms"] = mark, ms
        self._log(ms, "add" if p else "open", sym, dqty, price, fee, reason, stop_frac=self.s["position"]["stop"],
                  leverage_limit=self.s["position"].get("lev", 5.0), strategy=self.cfg["strategy"],
                  leverage_limit_source=limit_source(sym))

    def reduce(self, ms, raw, reason):
        """이익 일부 확정. 미리 걸어 둔 주문으로 보고, 나머지의 손절선을 본전 위로 올린다."""
        p, fx, cfg = self.s["position"], self.s["usdtkrw"], self.cfg
        sgn = 1 if p["qty"] > 0 else -1
        f = raw * (1 - sgn * cfg["slip"])
        dq = p["qty"] * cfg["take_frac"]
        fee = abs(dq) * f * fx * cfg["fee"]
        pnl = dq * (f - p["entry"]) * fx
        self.s["wallet_krw"] += pnl - fee
        p["qty"] -= dq
        p["took"], p["trail_after"] = True, cfg["trail_after"]
        p["floor"] = p["entry"] * (1 + sgn * cfg["breakeven"])
        self._log(ms, "reduce", p["symbol"], dq, f, fee, reason, pnl, raw_price_usdt=raw, entry_usdt=p["entry"],
                  stop_floor_usdt=p["floor"], stop_frac_after=p["stop"] * p["trail_after"], strategy=cfg["strategy"])

    def close(self, ms, raw, reason, wiped=False):
        p, fx = self.s["position"], self.s["usdtkrw"]
        f = raw * (1 - math.copysign(self.cfg["slip"], p["qty"]))
        n = abs(p["qty"]) * f * fx
        fee = n * self.cfg["fee"]
        pnl = p["qty"] * (f - p["entry"]) * fx
        self.s["wallet_krw"] = max(0.0, self.s["wallet_krw"] + pnl - fee)   # 빚은 남지 않는다고 가정
        if wiped:            # 교차 증거금 강제청산: 남은 증거금을 모두 잃는 것으로 본다
            self.s["wallet_krw"] = 0.0
        self.s["position"] = None
        self._log(ms, "close", p["symbol"], p["qty"], f, fee, reason, pnl,
                  liquidated=wiped, interest_krw=round(p["interest_krw"], 2), raw_price_usdt=raw)

    # 지난 실행 뒤의 1분봉을 순서대로 되짚는다. 손절과 청산은 미리 걸어 둔 주문으로 본다.
    def replay(self, bars):
        cfg = self.cfg; pending = False
        for b in bars:
            p = self.s["position"]
            if not p:
                return
            if b["end"] < p["checked_ms"]:
                continue
            if b["t"] < p["checked_ms"]:      # 진입한 분은 진입 전 고가와 저가가 섞여 있어 종가로만 점검한다
                b = dict(b, o=b["c"], h=b["c"], l=b["c"])
            if b["t"] >= self.s["end_ms"]:
                return self.close(b["t"], b["o"], "일주일 종료")
            if pending:
                self.close(b["t"], b["o"], "목표 2배 도달"); return
            sgn = 1 if p["qty"] > 0 else -1
            worst, top = (b["l"], b["h"]) if sgn > 0 else (b["h"], b["l"])
            cost = abs(p["qty"]) * b["o"] * self.s["usdtkrw"] * cfg["interest_per_min"]
            self.s["wallet_krw"] -= cost; p["interest_krw"] += cost
            self.s["interest_total_krw"] = self.s.get("interest_total_krw", 0.0) + cost
            stop = self.line(p)
            liq = liquidation_price(p, self.s["wallet_krw"] / self.s["usdtkrw"])
            hit_stop, hit_liq = sgn * (worst - stop) <= 0, sgn * (worst - liq) <= 0
            # 체결가는 기준선, 그 분의 시가, 종가 중 가장 불리한 값. 있었던 가격보다 좋게 체결하지 않는다
            bad = min if sgn > 0 else max
            why = "본전 손절" if p.get("floor") and stop == p["floor"] else "추적 손절"
            if hit_stop and sgn * (stop - liq) > 0:
                out = bad(stop, b["o"], b["c"])       # 손절 체결가가 이미 청산가 너머면 청산으로 본다
                return self.close(b["t"], out, why if sgn * (out - liq) > 0 else "강제청산", wiped=sgn * (out - liq) <= 0)
            if hit_liq:
                return self.close(b["t"], bad(liq, b["o"], b["c"]), "강제청산", wiped=True)
            moved = sgn * (top - p["best"]) > 0
            if moved:
                p["best"] = top
            tp = self.take_price(p)
            if tp is not None and sgn * (top - tp) >= 0:   # 걸어 둔 이익 확정 주문. 시가가 이미 넘었으면 시가로
                self.reduce(b["t"], tp if sgn * (b["o"] - tp) < 0 else b["o"],
                            f"이익 일부 확정 (손절 폭의 {p['take_at']:g}배 도달)"); moved = True
            if moved and sgn * (b["c"] - self.line(p)) <= 0:   # 새 고점이나 확정 뒤 같은 분에 되밀려 끝난 경우
                return self.close(b["t"], b["c"], "본전 손절" if p.get("floor") and self.line(p) == p["floor"] else "추적 손절")
            p["mark"], p["checked_ms"], p["mark_ms"] = b["c"], b["t"] + 60_000, b["t"] + 60_000
            pending = self.net(b["c"]) >= cfg["start_krw"] * cfg["target_mult"]


def order(acct, mk, sym, direction, stop, now, reason):
    """신호가 정해진 뒤 새로 받은 호가로만 체결한다. 크기는 증거금이 허락하는 만큼.

    열린 뒤 포지션/배율(개시증거금) + 이번 수수료가 평가금액을 넘지 않아야 한다.
    """
    cfg, s = acct.cfg, acct.s
    if not mk.margin_ok(sym):
        return False
    book = mk.book(sym); fx = s["usdtkrw"]
    levels = book["asks" if direction > 0 else "bids"]; out = book["bids" if direction > 0 else "asks"][0][0]
    p = s["position"]; eq = acct.equity(out) / fx; have = abs(p["qty"]) * out if p else 0.0
    lev = max_leverage(sym, cfg, eq * max_leverage(sym, cfg))
    if p:                    # 이미 연 포지션은 처음 정한 배율을 넘겨 늘리지 않는다
        lev = min(lev, p["lev"])
    if lev < 1:
        return False
    usdt = (eq - have / lev) / (1 / lev + cfg["fee"])
    if usdt < cfg["min_order_usdt"]:
        return False
    qty = usdt / levels[0][0]
    for _ in range(3):       # 호가를 훑은 실제 체결가로 증거금을 다시 맞춘다
        price = walk(levels, qty) * (1 + direction * cfg["slip"])
        qty = min(qty, usdt / price)
    price = walk(levels, qty) * (1 + direction * cfg["slip"])
    acct.buy_or_short(now(), sym, direction * qty, price, stop, reason, mark=out, lev=lev)
    return True


def step(state, mk, now, cfg=CFG):
    """한 번 실행. now는 현재 시각(ms)을 돌려주는 함수. (계좌, 메모 목록)을 돌려준다."""
    notes = []
    fx, sources, err = mk.usdtkrw()
    notes += [f"환율 자료 빠짐 {e}" for e in err]
    if state is None:
        mk.klines("BTCUSDT", "1h", limit=2)      # 바이낸스 시세까지 확인된 뒤에만 대결을 시작한다
        state = Account.fresh(now(), fx, cfg)
    a = Account(state, cfg); s = a.s
    s["usdtkrw"], s["fx_sources"] = fx, sources
    if s["status"] != "running":
        return a, notes

    notes += correct(a, now())

    # 1) 보유 포지션을 지난 실행 시점부터 1분 단위로 점검
    while s["position"]:
        since = s["position"]["checked_ms"] // 60_000 * 60_000
        bars = [b for b in mk.klines(s["position"]["symbol"], "1m", start_ms=since, limit=1000) if b["end"] < now()]
        if not bars:
            if now() - since > 10 * 60_000:
                raise DataGap(f"{s['position']['symbol']} 1분봉이 10분 넘게 비어 있음")
            break
        miss = sum((y["t"] - x["t"]) // 60_000 - 1 for x, y in zip(bars, bars[1:])) + (bars[0]["t"] - since) // 60_000
        if miss:
            notes.append(f"{s['position']['symbol']} 1분봉 {miss}개가 거래소 자료에 없음")
        a.replay(bars)
        if len(bars) < 900:
            break
    done = finish(a, now())
    if done:
        s["last_ok_ms"] = now(); return a, notes

    # 1-1) 막판 선두 지키기 (v6): 끝 lock_hours 전부터 평가금액이 lock_mult 배 이상이면 지금 호가로 정리하고 새로 열지 않는다
    if cfg.get("lock_mult") and s["end_ms"] - now() <= cfg["lock_hours"] * 3_600_000:
        bar = cfg["start_krw"] * cfg["lock_mult"]
        p = s["position"]
        if p:
            book = mk.book(p["symbol"]); side = book["bids" if p["qty"] > 0 else "asks"]
            raw = walk(side, abs(p["qty"]))
            if a.net(raw) >= bar:
                ahead, why = rival_ahead((a.net(raw) / cfg["start_krw"] - 1) * 100, now())
                s["lock_check"] = dict(time_kst=iso(now()), rival_ahead=ahead, note=why)
                if not ahead:      # 경쟁자가 우리보다 앞서 있으면 굳히지 않는다 (2위로 멈추지 않게)
                    a.close(now(), raw, f"선두 지키기 (끝 {cfg['lock_hours']}시간 전, 평가금액 {cfg['lock_mult']:g}배 이상, {why})")
        if not s["position"] and s["wallet_krw"] >= bar:
            ahead, why = rival_ahead((s["wallet_krw"] / cfg["start_krw"] - 1) * 100, now())
            s["lock_check"] = dict(time_kst=iso(now()), rival_ahead=ahead, note=why)
            if not ahead:
                s["locked"] = True; s["last_signal_hour"] = now() // 3_600_000
                finish(a, now()); s["last_ok_ms"] = now(); return a, notes
            s["locked"] = False

    # 2) 새 1시간봉이 닫힌 뒤 첫 실행에서만 신호를 계산
    hour = now() // 3_600_000
    if s["last_signal_hour"] != hour:
        p = s["position"]
        if p:
            eq = a.equity(); want = eq * min(p["lev"], max_leverage(p["symbol"], cfg)); have = abs(p["qty"]) * p["mark"] * fx
            if have < cfg["add_below"] * want and not p.get("took"):
                sgn = 1 if p["qty"] > 0 else -1
                order(a, mk, p["symbol"], sgn, None, now, "이익 재투자")
        else:
            best, btc = None, 0.0
            for sym in mk.universe(cfg):
                h = [k for k in mk.klines(sym, "1h", limit=80) if k["end"] < now()]
                z, dv = signal(h)
                if sym == "BTCUSDT":
                    btc = math.log(h[-1]["c"] / h[-25]["c"]) if len(h) > 24 else 0.0
                if dv and abs(z) >= cfg["min_score"] and z * btc > 0 and (best is None or abs(z) > abs(best[1])):
                    best = (sym, z, dv)
            s["last_scan"] = dict(time_kst=iso(now()), btc_24h_pct=round((math.exp(btc) - 1) * 100, 2),
                                  pick=best and best[0], score=best and round(best[1], 2))
            if best:
                sym, z, dv = best; d = 1 if z > 0 else -1
                stop = min(cfg["max_stop"], max(cfg["min_stop"], dv * cfg["stop_days"]))
                order(a, mk, sym, d, stop, now, f"추세 점수 {z:.2f}")
        s["last_signal_hour"] = hour
    finish(a, now())
    s["last_ok_ms"] = now()
    return a, notes


def finish(a, now):
    s, cfg = a.s, a.cfg
    if s["position"]:
        return False
    w = s["wallet_krw"]
    if w >= cfg["start_krw"] * cfg["target_mult"]:
        s["status"] = "target_reached"
    elif w * 3 < cfg["min_order_usdt"] * s["usdtkrw"]:
        s["status"] = "eliminated"      # 0원이거나 최소 주문도 낼 수 없음
    elif now >= s["end_ms"]:
        s["status"] = "week_finished"
    else:
        return False
    s["finished_ms"] = now
    return True


def correct(a, now):
    """승인된 정정을 한 번만 적용한다. 지난 줄은 두고, 장부에 정정 줄을 덧붙인다.

    손익, 수수료, 이자는 수량에 비례하므로 그 거래가 아직 유일한 거래이고 포지션이 열려 있을 때만 배수로 정확히 고칠 수 있다.
    """
    s, notes, done = a.s, [], a.s.setdefault("corrections_applied", [])
    for c in json.loads(APPROVED.read_text(encoding="utf-8")) if APPROVED.exists() else []:
        if c["id"] in done:
            continue
        p = s["position"]
        if not p or p["symbol"] != c["symbol"] or s["trades"] - len(done) != c["trade_n"]:
            notes.append(f"승인된 정정 {c['id']}을 자동으로 적용하지 못함")
            continue
        f, fee0 = c["factor"], s["start_wallet_krw"] - (s["wallet_krw"] + p["interest_krw"])
        before = dict(qty=p["qty"], fee_krw=round(fee0, 2), interest_krw=round(p["interest_krw"], 2),
                      wallet_krw=round(s["wallet_krw"], 2), equity_krw=round(a.equity()))
        fee_back, int_back = (1 - f) * fee0, (1 - f) * p["interest_krw"]
        s["wallet_krw"] += fee_back + int_back
        s["interest_total_krw"] = s.get("interest_total_krw", 0.0) - int_back
        p["interest_krw"] -= int_back; p["qty"] *= f; p["lev"] = c["leverage"]
        done.append(c["id"]); s["trades"] += 1
        after = dict(qty=p["qty"], fee_krw=round(fee0 * f, 2), interest_krw=round(p["interest_krw"], 2),
                     wallet_krw=round(s["wallet_krw"], 2), equity_krw=round(a.equity()))
        a.new_trades.append(dict(n=s["trades"], time_kst=iso(now), action="correction", corrects_n=c["trade_n"], factor=f,
                                 leverage_limit=c["leverage"], exchange="binance", symbol=p["symbol"], side="long" if p["qty"] > 0 else "short",
                                 qty=abs(p["qty"]), price_usdt=p["entry"], before=before, after=after, reason=c["reason"]))
        a.corrections.append(dict(time_kst=iso(now), file="trades.jsonl", trade_n=c["trade_n"], status="applied", id=c["id"],
                                  approved_at=c["approved_at"], before=before, after=after, mark_usdt=p["mark"], usdtkrw=s["usdtkrw"],
                                  past_equity_lines=f"이 시각 전의 equity.csv 줄은 정정 전 수량 기준. 정정 기준 값 = 5,000,000 + (적힌 값 - 5,000,000) x {f}. "
                                                    "더 앞선 정정이 있는 줄은 그 배수도 함께 곱함",
                                  reason=c["reason"]))
    return notes


# ---------------------------------------------------------------- 저장
def put(path, obj):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def briefing(s, now, notes, cfg=CFG):
    a = Account(s, cfg); p, fx = s["position"], s["usdtkrw"]
    eq, pos, used = a.equity(), [], 0.0
    if p:
        val = abs(p["qty"]) * p["mark"] * fx; used = val / p["lev"]; usdt = abs(p["qty"]) * p["mark"]
        lim, mmr, cum = tier(p["symbol"], usdt); keep = max(0.0, usdt * mmr - cum) * fx
        sgn = 1 if p["qty"] > 0 else -1
        pos = [dict(name=p["symbol"].removesuffix("USDT"), exchange="binance", side="long" if sgn > 0 else "short",
                    value_krw=round(val), weight_pct=round(val / eq * 100, 1) if eq > 0 else None,
                    unrealized_pct=round(sgn * (p["mark"] / p["entry"] - 1) * 100, 2),
                    unrealized_krw=round(p["qty"] * (p["mark"] - p["entry"]) * fx),
                    entry_usdt=p["entry"], mark_usdt=p["mark"], stop_usdt=Account.line(p),
                    take_profit_usdt=Account.take_price(p), profit_taken=bool(p.get("took")), stop_floor_usdt=p.get("floor"),
                    opened_at=iso(p["opened_ms"]), leverage=p["lev"],
                    initial_margin_krw=round(used), maintenance_margin_krw=round(keep),
                    margin_ratio_pct=round(keep / eq * 100, 2) if eq > 0 else None,
                    liquidation_usdt=max(0.0, liquidation_price(p, s["wallet_krw"] / fx)),
                    futures_max_leverage_at_size=lim, futures_rules_as_of=RULES_DATE,
                    leverage_limit_source=limit_source(p["symbol"]),
                    leverage_basis="바이낸스 화면에서 확인한 한도" if limit_source(p["symbol"]).startswith("screen")
                    else f"{RULES_DATE} 자 공개 구간표의 한도, 바이낸스에서 직접 확인한 값은 아님")]
    return dict(agent="claude", mode="paper", updated_at=iso(now), prices_as_of=iso(p.get("mark_ms", s["last_ok_ms"]) if p else s["last_ok_ms"]),
                started_at=iso(s["started_ms"]), ends_at=iso(s["end_ms"]), status=s["status"],
                start_krw=cfg["start_krw"], equity_krw=round(eq),
                cumulative_return_pct=round((eq / cfg["start_krw"] - 1) * 100, 2),
                equity_if_closed_now_krw=round(a.net(p["mark"])) if p else round(eq),
                cash_krw=round(max(0.0, eq - used)), positions=pos, strategy_summary=STRATEGY,
                trades_since_start=s["trades"] - len(s.get("corrections_applied", [])),
                corrections_applied=s.get("corrections_applied", []), usdtkrw=round(fx, 2), fx_sources=s.get("fx_sources"),
                last_scan=s.get("last_scan"), lock_check=s.get("lock_check"), data_gap="; ".join(notes) or None, futures_check=s.get("futures_check"),
                note="weight_pct는 배율을 포함한 포지션 금액을 평가금액으로 나눈 값이라 100%를 넘을 수 있음. cash_krw는 개시증거금을 뺀 "
                     "사용 가능 금액. 바이낸스 USDT 무기한 선물의 교차 증거금 규칙으로 계산하되, 실시간 가격은 바이낸스 현물을 대신 쓰고 "
                     "선물 가격과 펀딩은 다음 날 공개 자료로 대조함(futures_check).")


def main(out, mk=None, now=None):
    now = now or (lambda: int(datetime.now(timezone.utc).timestamp() * 1000))
    mk = mk or Live(); out = Path(out); out.mkdir(parents=True, exist_ok=True)
    f = out / "state.json"
    state = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    g = out / "futures_check.jsonl"
    if state and g.exists():
        state["futures_check"] = json.loads(g.read_text(encoding="utf-8").splitlines()[-1])
    before = json.dumps(state)
    if state and state["status"] != "running":
        print("대결 종료:", state["status"]); return 0
    try:
        a, notes = step(state, mk, now)
    except DataGap as e:
        if before == "null":
            print("시작하지 못함:", e); return 1
        # 중간에 자료가 끊기면 이번 실행의 변경을 모두 버리고 지난 장부를 그대로 둔다
        s = json.loads(before)
        put(out / "briefing.json", briefing(s, now(), [f"이번 실행 실패: {e}"]))
        print("자료 끊김:", e); return 0
    s = a.s
    if a.new_trades:
        with open(out / "trades.jsonl", "a", encoding="utf-8") as h:
            h.writelines(json.dumps(t, ensure_ascii=False) + "\n" for t in a.new_trades)
    if a.corrections:
        with open(out / "corrections.jsonl", "a", encoding="utf-8") as h:
            h.writelines(json.dumps(t, ensure_ascii=False) + "\n" for t in a.corrections)
    b = briefing(s, now(), notes)
    p = s["position"]
    with open(out / "runs.jsonl", "a", encoding="utf-8") as h:      # 검산에 쓰는 실행별 원자료
        h.write(json.dumps(dict(time_kst=b["updated_at"], usdtkrw=s["usdtkrw"], fx_sources=s["fx_sources"],
                                symbol=p and p["symbol"], qty=p and p["qty"], entry_usdt=p and p["entry"],
                                mark_usdt=p and p["mark"], mark_ms=p and p["mark_ms"], best_usdt=p and p["best"],
                                stop_frac=p and p["stop"], lev=p and p["lev"], floor_usdt=p and p.get("floor"),
                                stop_usdt=p and Account.line(p), interest_total_krw=s.get("interest_total_krw", 0.0),
                                wallet_krw=s["wallet_krw"], equity_krw=a.equity(), last_scan=s.get("last_scan")),
                           ensure_ascii=False) + "\n")
    e = out / "equity.csv"; new = not e.exists()
    with open(e, "a", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        if new:
            w.writerow(["time_kst", "equity_krw", "return_pct", "position", "status"])
        p = b["positions"][0] if b["positions"] else None
        w.writerow([b["updated_at"], b["equity_krw"], b["cumulative_return_pct"], f"{p['name']} {p['side']}" if p else "", b["status"]])
    put(out / "briefing.json", b); put(f, s)
    print(json.dumps(b, ensure_ascii=False, indent=1)); return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True)
    raise SystemExit(main(ap.parse_args().out))
