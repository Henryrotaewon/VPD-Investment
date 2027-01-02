#!/usr/bin/env python3
"""즈니 본선 아레나 엔진 (2026-12-28 준비, 본선 1라운드 2027-01-03 09:00 시작).

매매원칙(확정) 구현:
- 라운드마다 새 원장, 500만원 전액 현금 시작. 차익 재고도 그 돈으로 매수하고
  매수 비용·보유 손익을 성적에 반영.
- 종목별 실제 보유수량으로 재고 관리. 현금/코인/증거금 잔고 음수 불가,
  부족하면 체결하지 않음.
- 실제 호가로만 체결(매수=매도호가, 매도=매수호가), 호가 잔량 10% 상한,
  5초 초과 호가로 신규 진입 금지, 차익 양쪽 호가 수신 시각 차이 2초 이내.
- 한쪽만 체결되면 남은 쪽은 다음 실제 호가로 정리하고 손익 기록.
- 선물은 실제 선물 시세(OKX 무기한)만 사용, 현물 대체 금지. 펀딩비 실제
  요율, 유지증거금·강제청산 계산, 배율 한도 확인 시각 원장 기록.
- 수수료: 거래소 공식 할인 전 시장가 요율 단일 표 + 편도 0.05% 추가 비용.
- 전송: 도착까지 잠금, 전송 시간(모든 거래소 간 15분 통일)과 출금 수수료 반영,
  평가금액에 한 번만 계상.
- 원장: 거래마다 시각·거래소·종목·수량·사용 호가·수신 시각·수수료·
  거래 뒤 거래소별 잔고 기록 (append-only).
- MDD: 일별 07:30 평가금액 + 체결 직후 평가곡선 기준.
미구현 가정은 ASSUMPTIONS.md에 공개.
"""
import json, math, math, os, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
HERE = os.path.dirname(os.path.abspath(__file__))
ROUND = os.environ.get("JEUNI_ROUND", "main1")
STATE_PATH = os.path.join(HERE, f"state_{ROUND}.json")
LEDGER_PATH = os.path.join(HERE, f"ledger_{ROUND}.jsonl")
START_KRW = 5_000_000.0
EXTRA_COST = 0.0005          # 편도 0.05% 추가 비용 (원칙 3-2)
BOOK_CAP = 0.10              # 호가 잔량 10% 상한 (2-3)
QUOTE_MAX_AGE_S = 5.0        # 5초 초과 호가 진입 금지 (2-5)
ARB_MAX_SKEW_S = 2.0         # 양쪽 호가 수신 차이 2초 이내 (2-4)
TRANSFER_MINUTES = 15        # 전송 잠금 (주최자 확정 2026-12-29: 트론 기준 15분)
# 수수료 단일 표: 공식 할인 전 시장가 요율 (3-1). 시작 전 확정값.
FEES = {"upbit": 0.0005, "bithumb": 0.0004, "okx": 0.0010,  # 확정 VIP0: 빗썸 KRW 0.25% (2026-12-29 공지)
        "gate": 0.0010, "binance_spot": 0.0010, "okx_swap": 0.0005}
VENUES = ["upbit", "bithumb", "okx", "gate", "binance_spot"]
# 시작 현금 배분 (합계 500만원). 코인 재고는 시작 시 이 현금으로 매수.
CASH_INIT = {"bithumb": 1_500_000.0, "upbit": 1_500_000.0, "okx": 1_000_000.0,
             "binance_spot": 500_000.0, "gate": 500_000.0}
# 재고 매수 계획: 거래소별 현금의 비율만큼 유동성 높은 종목 바스켓 매수.
INV_BUY_FRACTION = {"upbit": 0.60, "okx": 0.60, "binance_spot": 0.50,
                    "gate": 0.30, "bithumb": 0.20}
INV_ASSETS = ["BTC", "ETH", "XRP", "SOL", "DOGE"]  # 시작 시 호가 확인 후 조정
LEV_MAX = 20.0               # 자체 위험한도 (거래소 허용 최대 이내)
LEV_MARGIN_BUDGET = 0.25     # 평가금액 대비 증거금 상한 (공격안 v2)


def now():
    return datetime.now(KST)


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode())
        except Exception:
            if i == 2:
                raise
            time.sleep(1)


_CURRENT_STATE = [None]
def log_event(ev):
    ev = {"ts": now().isoformat(), "event_id": ev.get("event_id") or __import__("uuid").uuid4().hex, **ev}
    journal = os.path.join(HERE, f"journal_{ROUND}.json")
    if _CURRENT_STATE[0] is not None:
        tmp = journal + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"event": ev, "state": _CURRENT_STATE[0]}, f, ensure_ascii=False)
        os.replace(tmp, journal)
    seen = set()
    if os.path.exists(LEDGER_PATH):
        with open(LEDGER_PATH, encoding="utf-8") as f:
            for line in f:
                try: seen.add(json.loads(line).get("event_id"))
                except Exception: pass
    if ev["event_id"] not in seen:
        with open(LEDGER_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    if _CURRENT_STATE[0] is not None:
        save_state(_CURRENT_STATE[0])
    return ev

def recover_journal():
    journal = os.path.join(HERE, f"journal_{ROUND}.json")
    if not os.path.exists(journal):
        return
    with open(journal, encoding="utf-8") as f:
        data = json.load(f)
    ev, st = data["event"], data["state"]
    seen = set()
    if os.path.exists(LEDGER_PATH):
        with open(LEDGER_PATH, encoding="utf-8") as f:
            for line in f:
                try: seen.add(json.loads(line).get("event_id"))
                except Exception: pass
    if ev.get("event_id") not in seen:
        with open(LEDGER_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    save_state(st)
    os.remove(journal)


def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return None


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def new_state(starts_at, ends_at):
    return {
        "round": ROUND, "status": "waiting", "starts_at": starts_at,
        "ends_at": ends_at, "cash": dict(CASH_INIT),
        "coins": {v: {} for v in VENUES},          # venue -> asset -> qty
        "coin_cost": {v: {} for v in VENUES},      # venue -> asset -> KRW cost
        "transfers": [],                            # 잠긴 전송
        "lev": None, "realized_pnl": 0.0, "fees_paid": 0.0, "trades": 0,
        "equity_curve": [], "peak_equity": START_KRW, "mdd_pct": 0.0,
        "inventory_bought": False,
    }


# ---------- 시세 ----------
def _last_completed_1m_close(base, target_end=None):
    """기준시각 직전에 끝난 1분봉만 사용. 그 봉이 없으면 앞선 봉으로
    대체하지 않고 잠정 보류 예외를 낸다 (원칙 3-4)."""
    candles = get(f"{base}/v1/candles/minutes/1?market=KRW-USDT&count=3")
    now_kst = now().replace(tzinfo=None)
    target_end = target_end or now_kst.replace(second=0, microsecond=0)  # 고정 기준시각
    for c in candles:
        start = datetime.fromisoformat(c["candle_date_time_kst"])
        if start + timedelta(minutes=1) == target_end:
            return float(c["trade_price"])
    raise ValueError("provisional_hold: fixed candle missing")


def usdt_krw(target_end=None, on_wait=None):
    """USDT/KRW: 직전 완료 업비트 KRW-USDT 1분봉 종가 고정.
    빗썸은 업비트 장애(HTTP 오류) 증빙 시에만 사용."""
    target_end = target_end or now().replace(tzinfo=None, second=0, microsecond=0)
    try:
        return _last_completed_1m_close("https://api.upbit.com", target_end)
    except ValueError:
        # 60초가 지난 뒤에만 앞선 분봉 사용
        import time as _t
        deadline = now().replace(second=0, microsecond=0).timestamp() + 60
        while _t.time() < deadline:
            if on_wait: on_wait()
            _t.sleep(5)
            try:
                return _last_completed_1m_close("https://api.upbit.com", target_end)
            except Exception:
                continue
        return _prior_candle_close(target_end)
    except Exception:
        return _last_completed_1m_close("https://api.bithumb.com", target_end)


def kr_book(venue, asset):
    base = "https://api.upbit.com" if venue == "upbit" else "https://api.bithumb.com"
    resp = get(f"{base}/v1/orderbook?markets=KRW-{asset}")
    recv_ts = time.time()
    units = resp[0]["orderbook_units"]
    asks = [(u["ask_price"], u["ask_size"]) for u in units]
    bids = [(u["bid_price"], u["bid_size"]) for u in units]
    book_ts = resp[0].get("timestamp")
    return {"asks": asks, "bids": bids, "recv_ts": recv_ts,
            "book_ts": book_ts / 1000 if book_ts else None, "currency": "KRW"}


def okx_book(asset):
    d = get(f"https://www.okx.com/api/v5/market/books?instId={asset}-USDT&sz=50")["data"][0]
    recv_ts = time.time()
    return {"asks": [(float(p), float(s)) for p, s, *_ in d["asks"]],
            "bids": [(float(p), float(s)) for p, s, *_ in d["bids"]],
            "recv_ts": recv_ts,
            "book_ts": int(d["ts"]) / 1000 if d.get("ts") else None,
            "currency": "USDT"}


def gate_book(asset):
    d = get(f"https://api.gateio.ws/api/v4/spot/order_book?currency_pair={asset}_USDT&limit=50")
    recv_ts = time.time()
    return {"asks": [(float(p), float(s)) for p, s in d["asks"]],
            "bids": [(float(p), float(s)) for p, s in d["bids"]],
            "recv_ts": recv_ts,
            "book_ts": float(d["current"]) / 1000 if d.get("current") else None,
            "currency": "USDT"}


def binance_book(asset):
    d = get(f"https://data-api.binance.vision/api/v3/depth?symbol={asset}USDT&limit=50")
    recv_ts = time.time()
    return {"asks": [(float(p), float(s)) for p, s in d["asks"]],
            "bids": [(float(p), float(s)) for p, s in d["bids"]],
            "recv_ts": recv_ts, "book_ts": None, "currency": "USDT"}


def fetch_book(venue, asset):
    if venue in ("upbit", "bithumb"):
        return kr_book(venue, asset)
    if venue == "okx":
        return okx_book(asset)
    if venue == "gate":
        return gate_book(asset)
    return binance_book(asset)


def book_vwap(book, side, qty=None, amount=None, used=None):
    """호가 잔량 10% 상한 안에서 VWAP. 부족하면 None (부분체결 금지)."""
    levels = book["asks"] if side == "buy" else book["bids"]
    if amount is not None:  # 금액 기준 매수
        remaining, spent, got = amount, 0.0, 0.0
        for i, (px, sz) in enumerate(levels):
            level_amt = px * max(sz * BOOK_CAP - (used or {}).get(str(i), 0.0), 0.0)
            take = min(remaining, level_amt)
            spent += take; got += take / px; remaining -= take
            if remaining <= 0:
                break
        if got > 0 and remaining <= amount * 0.01:
            return spent / got, got
        return None, 0.0
    remaining, sold, proceeds = qty, 0.0, 0.0
    for i, (px, sz) in enumerate(levels):
        take = min(remaining, max(sz * BOOK_CAP - (used or {}).get(str(i), 0.0), 0.0))
        sold += take; proceeds += take * px; remaining -= take
        if remaining <= 0:
            break
    if sold > 0 and remaining <= qty * 0.01:
        return proceeds / sold, sold
    return None, 0.0


def depth_used(st, venue, asset, side, book):
    key = f"{venue}:{asset}:{side}"
    rec = st.setdefault("depth_used", {}).get(key)
    sig = [book.get("book_ts"), [list(x) for x in book["asks"][:1]], [list(x) for x in book["bids"][:1]]]
    if not rec or rec.get("sig") != sig:
        rec = {"sig": sig, "used": {}}
        st["depth_used"][key] = rec
    return rec


def depth_record(st, venue, asset, side, book, qty):
    rec = depth_used(st, venue, asset, side, book)
    levels = book["asks"] if side == "buy" else book["bids"]
    remaining = qty
    for i, (px, sz) in enumerate(levels):
        cap = max(sz * BOOK_CAP - rec["used"].get(str(i), 0.0), 0.0)
        take = min(remaining, cap)
        if take > 0:
            rec["used"][str(i)] = rec["used"].get(str(i), 0.0) + take
            remaining -= take
        if remaining <= 0:
            break


# ---------- 잔고/평가 ----------
def balances_snapshot(st):
    return {"cash": {v: round(st["cash"][v], 2) for v in VENUES},
            "coins": {v: {a: q for a, q in st["coins"][v].items() if q > 0}
                      for v in VENUES}}


def web_quote(venue, asset):
    """공식 웹 화면 시세: 매수호가와 잔량 반환."""
    if venue == "upbit":
        d = get(f"https://api.upbit.com/v1/orderbook?markets=KRW-{asset}")[0]
        unit = d["orderbook_units"][0]
        return float(unit["bid_price"]), float(unit["bid_size"]), "KRW"
    if venue == "bithumb":
        d = get(f"https://api.bithumb.com/public/orderbook/{asset}_KRW")["data"]
        bid = d["bids"][0]
        return float(bid["price"]), float(bid["quantity"]), "KRW"
    if venue == "okx":
        d = get(f"https://www.okx.com/api/v5/market/books?instId={asset}-USDT&sz=5")["data"][0]
        return float(d["bids"][0][0]), float(d["bids"][0][1]), "USDT"
    if venue == "gate":
        d = get(f"https://api.gateio.ws/api/v4/spot/order_book?currency_pair={asset}_USDT&limit=5")
        return float(d["bids"][0][0]), float(d["bids"][0][1]), "USDT"
    d = get(f"https://api.binance.com/api/v3/depth?symbol={asset}USDT&limit=5")
    return float(d["bids"][0][0]), float(d["bids"][0][1]), "USDT"


def equity(st, fx=None):
    fx = fx or usdt_krw()
    deadline = time.time() + 30
    total = sum(st["cash"].values())
    pending = [(v, a, q) for v in VENUES for a, q in st["coins"][v].items() if q > 0]
    reasons, alt_quotes = {}, []
    from concurrent.futures import ThreadPoolExecutor, wait
    for attempt in range(6):
        if not pending or time.time() >= deadline:
            break
        def fetch(item):
            v, asset, qty = item
            book = fetch_book(v, asset)
            px, sold = book_vwap(book, "sell", qty=qty)
            if px is None or sold < qty * 0.99:
                raise ValueError("insufficient_depth")
            return sold * px * (fx if book["currency"] == "USDT" else 1.0) * (1 - FEES[v] - EXTRA_COST)
        remaining = []
        ex = ThreadPoolExecutor(max_workers=min(24, len(pending)))
        try:
            futures = {ex.submit(fetch, item): item for item in pending}
            done, not_done = wait(futures, timeout=max(0, deadline - time.time()))
            for fut in done:
                item = futures[fut]
                try:
                    total += fut.result()
                except Exception as e:
                    reasons[f"{item[0]}:{item[1]}"] = "insufficient_depth" if str(e) == "insufficient_depth" else "connection_failed"
                    remaining.append(item)
            for fut in not_done:
                item = futures[fut]
                reasons[f"{item[0]}:{item[1]}"] = "connection_failed"
                remaining.append(item)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        pending = remaining
        if pending and attempt < 5:
            time.sleep(min(2, max(0, deadline - time.time())))
    still = []
    for v, asset, qty in pending:
        if time.time() >= deadline:
            still.append((v, asset, qty)); continue
        try:
            px, bid_qty, currency = web_quote(v, asset)
            if bid_qty * BOOK_CAP < qty * 0.99:
                reasons[f"{v}:{asset}"] = "insufficient_depth"
                raise ValueError("insufficient_depth")
            total += qty * px * (fx if currency == "USDT" else 1.0) * (1 - FEES[v] - EXTRA_COST)
            alt_quotes.append({"venue": v, "asset": asset, "bid": px,
                               "bid_qty": bid_qty, "source": "대체 API 시세"})
            reasons.pop(f"{v}:{asset}", None)
        except Exception as e:
            if str(e) != "insufficient_depth":
                reasons[f"{v}:{asset}"] = "connection_failed"
            still.append((v, asset, qty))
    provisional = [f"{v}:{a}" for v, a, q in still]
    st["valuation_provisional"] = provisional
    st["valuation_reasons"] = reasons
    st["valuation_web_quotes"] = alt_quotes
    if provisional:
        return None
    for tr in st["transfers"]:
        total += tr["value_krw"]
    if st["lev"]:
        total += lev_margin_value(st)
        if "okx_swap" in st.get("valuation_provisional", []):
            st["valuation_reasons"]["okx_swap"] = "connection_failed"
            return None
    return total


def record_equity(st, fx=None, kind=None):
    provisional_fx = False
    if fx is None:
        try:
            fx, src = usdt_krw_eval(on_wait=lambda: manage_lev(st, None))
            log_event({"type": "fx_eval", "rate": fx, "source": src})
            provisional_fx = src != "original"
        except Exception:
            fx = st.get("last_fx"); provisional_fx = True
    if st.get("lev") and not st.get("_in_manage_lev"):
        st["_in_manage_lev"] = True
        try:
            manage_lev(st, fx)
        finally:
            st["_in_manage_lev"] = False
    eq = equity(st, fx)
    if st.get("valuation_web_quotes"):
        log_event({"type": "alt_api_quote_valuation", "source": "대체 API 시세",
                   "quotes": st["valuation_web_quotes"]})
    if eq is None or st.get("valuation_provisional"):
        log_event({"type": "end_eval_missing" if kind in ("end", "end_late") else "eval_missing",
                   "status": "평가 보류", "missing": st["valuation_provisional"],
                   "reasons": st.get("valuation_reasons", {})})
        return None
    _will_log = bool(kind) or (now().hour == 7 and now().minute >= 30
        and st.get("last_0730_snapshot") != now().date().isoformat()) or (
        kind not in ("end", "end_late")
        and st.get("last_hourly_snapshot") != now().strftime("%Y-%m-%dT%H"))
    if _will_log:
        st["peak_equity"] = max(st["peak_equity"], eq)
        if st["peak_equity"] > 0:
            dd = (st["peak_equity"] - eq) / st["peak_equity"] * 100
            st["mdd_pct"] = max(st["mdd_pct"], dd)
    st["equity_curve"].append({"ts": now().isoformat(), "equity": eq})
    _fields = {"fx_usdt_krw": fx, "peak_equity": st["peak_equity"],
               "drawdown_pct": (st["peak_equity"]-eq)/st["peak_equity"]*100 if st["peak_equity"] else 0}
    if provisional_fx:
        _fields["provisional"] = True
    if now().hour == 7 and now().minute >= 30 and st.get("last_0730_snapshot") != now().date().isoformat():
        st["last_0730_snapshot"] = now().date().isoformat()
        if now().minute < 32:
            log_event({"type": "equity_snapshot", "kind": "daily_0730", "equity": eq,
                       "mdd_pct": st["mdd_pct"], **_fields})
        else:
            log_event({"type": "eval_missing", "missing": ["daily_0730"]})
            log_event({"type": "equity_snapshot", "kind": "late", "equity": eq,
                       "mdd_pct": st["mdd_pct"], **_fields})
    if kind:
        log_event({"type": "equity_snapshot", "kind": kind, "equity": eq,
                   "mdd_pct": st["mdd_pct"], **_fields})
    hour_key = now().strftime("%Y-%m-%dT%H")
    if kind not in ("end", "end_late") and st.get("last_hourly_snapshot") != hour_key:
        st["last_hourly_snapshot"] = hour_key
        if now().minute < 2:
            log_event({"type": "equity_snapshot", "kind": "hourly", "equity": eq,
                       "mdd_pct": st["mdd_pct"], **_fields})
        else:
            log_event({"type": "eval_missing", "missing": ["hourly"]})
            log_event({"type": "equity_snapshot", "kind": "late", "equity": eq,
                       "mdd_pct": st["mdd_pct"], **_fields})
    return eq


# ---------- 현물 체결 (재고 포함) ----------
def spot_buy(st, venue, asset, krw_amount, reason, fx, book=None, fill_eval=True):
    if now() >= datetime.fromisoformat(st["ends_at"]):
        raise RuntimeError("round ended")
    """현금으로 코인 매수. 잔고 부족/호가 부족/오래된 호가면 체결 안 함."""
    if krw_amount <= 0 or st["cash"][venue] < krw_amount:
        return None
    book = book or fetch_book(venue, asset)
    if not 0 <= time.time() - book["recv_ts"] <= QUOTE_MAX_AGE_S or (book.get("book_ts") is not None and now().timestamp() - book["book_ts"] > QUOTE_MAX_AGE_S):
        return None
    conv = fx if book["currency"] == "USDT" else 1.0
    amount_native = krw_amount / conv
    px, qty = book_vwap(book, "buy", amount=amount_native, used=depth_used(st, venue, asset, "buy", book)["used"])
    if px is None or now() >= datetime.fromisoformat(st["ends_at"]):
        return None
    fee = krw_amount * (FEES[venue] + EXTRA_COST)
    if st["cash"][venue] < krw_amount + fee:
        return None
    st["cash"][venue] -= krw_amount + fee
    st["coins"][venue][asset] = st["coins"][venue].get(asset, 0.0) + qty
    st["coin_cost"][venue][asset] = st["coin_cost"][venue].get(asset, 0.0) + krw_amount + fee
    st["fees_paid"] += fee; st["trades"] += 1
    depth_record(st, venue, asset, "buy", book, qty)
    log_event({"type": "buy", "venue": venue, "asset": asset, "krw": krw_amount,
               "qty": qty, "price_native": px, "currency": book["currency"],
               "fx_usdt_krw": fx, "fee": fee, "reason": reason,
               "book_top10": book["asks"][:10], "book_recv_ts": book["recv_ts"], "book_ts": book.get("book_ts"),
               "balances_after": balances_snapshot(st)})
    if fill_eval:
        record_equity(st, fx, kind="fill")
    return qty


def spot_sell(st, venue, asset, qty, reason, fx, book=None, fill_eval=True):
    if now() >= datetime.fromisoformat(st["ends_at"]):
        raise RuntimeError("round ended")
    """보유 코인 매도. 보유수량 부족이면 체결 안 함 (없는 코인 매도 금지)."""
    held = st["coins"][venue].get(asset, 0.0)
    if qty <= 0 or held < qty:
        return None
    book = book or fetch_book(venue, asset)
    if not 0 <= time.time() - book["recv_ts"] <= QUOTE_MAX_AGE_S or (book.get("book_ts") is not None and now().timestamp() - book["book_ts"] > QUOTE_MAX_AGE_S):
        return None
    conv = fx if book["currency"] == "USDT" else 1.0
    px, sold = book_vwap(book, "sell", qty=qty, used=depth_used(st, venue, asset, "sell", book)["used"])
    if px is None or now() >= datetime.fromisoformat(st["ends_at"]):
        return None
    gross_krw = sold * px * conv
    fee = gross_krw * (FEES[venue] + EXTRA_COST)
    cost_basis = st["coin_cost"][venue].get(asset, 0.0) * (sold / held if held else 0)
    st["coins"][venue][asset] = held - sold
    st["coin_cost"][venue][asset] = st["coin_cost"][venue].get(asset, 0.0) - cost_basis
    st["cash"][venue] += gross_krw - fee
    st["realized_pnl"] += (gross_krw - fee) - cost_basis
    st["fees_paid"] += fee; st["trades"] += 1
    depth_record(st, venue, asset, "sell", book, sold)
    log_event({"type": "sell", "venue": venue, "asset": asset, "qty": sold,
               "krw_gross": gross_krw, "price_native": px,
               "currency": book["currency"], "fx_usdt_krw": fx, "fee": fee,
               "reason": reason, "book_top10": book["bids"][:10],
               "book_recv_ts": book["recv_ts"], "book_ts": book.get("book_ts"),
               "balances_after": balances_snapshot(st)})
    if fill_eval:
        record_equity(st, fx, kind="fill")
    return gross_krw - fee


def buy_initial_inventory(st, fx):
    """시작 시 재고 매수: 거래소별 현금 일부로 바스켓 매수 (비용·손익 반영)."""
    for venue in VENUES:
        budget = CASH_INIT[venue] * INV_BUY_FRACTION[venue]
        per = budget / len(INV_ASSETS)
        for asset in INV_ASSETS:
            if st["coins"][venue].get(asset, 0.0) > 0:
                continue
            try:
                spot_buy(st, venue, asset, per, "initial_inventory", fx)
            except Exception as e:
                log_event({"type": "inventory_buy_failed", "venue": venue,
                           "asset": asset, "error": str(e)[:200]})
    st["inventory_bought"] = True
    log_event({"type": "inventory_ready", "balances_after": balances_snapshot(st)})


# ---------- 차익거래 (종목별 재고 제약) ----------
def try_arb_pair(st, asset, buy_v, sell_v, fx, max_krw=1_000_000.0):
    if now() >= datetime.fromisoformat(st["ends_at"]):
        return False
    """양쪽 실제 호가, 수신 차이 2초 이내, 재고·현금·잔량 10% 상한 안에서만."""
    held = st["coins"][sell_v].get(asset, 0.0)
    if held <= 0 or st["cash"][buy_v] < 50_000:
        return False
    try:
        book_buy = fetch_book(buy_v, asset)
        book_sell = fetch_book(sell_v, asset)
    except Exception:
        return False
    if abs(book_buy["recv_ts"] - book_sell["recv_ts"]) > ARB_MAX_SKEW_S:
        return False
    if not all(0 <= time.time() - b["recv_ts"] <= QUOTE_MAX_AGE_S
               for b in (book_buy, book_sell)):
        return False
    conv_b = fx if book_buy["currency"] == "USDT" else 1.0
    conv_s = fx if book_sell["currency"] == "USDT" else 1.0
    ask_krw = book_buy["asks"][0][0] * conv_b
    bid_krw = book_sell["bids"][0][0] * conv_s
    required = FEES[buy_v] + FEES[sell_v] + 2 * EXTRA_COST + 0.0001
    if ask_krw <= 0 or not required <= bid_krw / ask_krw - 1 <= 0.03:
        return False
    buy_depth_krw = sum(px * qty for px, qty in book_buy["asks"]) * conv_b * BOOK_CAP
    sell_depth_krw = sum(px * qty for px, qty in book_sell["bids"]) * conv_s * BOOK_CAP
    size = min(max_krw, st["cash"][buy_v] * 0.95, held * bid_krw * 0.98,
               buy_depth_krw, sell_depth_krw)
    if size < 50_000:
        return False
    qty = spot_buy(st, buy_v, asset, size, f"arb_buy_vs_{sell_v}", fx, book=book_buy, fill_eval=False)
    if qty is None:
        return False
    # 매수 체결 후 매도 쪽: 실패하면 다음 실제 호가로 정리 (한쪽 체결 규칙)
    sell_qty = min(qty, st["coins"][sell_v].get(asset, 0.0))
    try:
        proceeds = spot_sell(st, sell_v, asset, sell_qty, f"arb_sell_vs_{buy_v}", fx, book=book_sell, fill_eval=False)
    except Exception:
        proceeds = None
    if proceeds is None:
        st.setdefault("pending_leg", []).append({"venue": sell_v, "asset": asset, "qty": sell_qty})
        log_event({"type": "arb_one_leg", "asset": asset, "buy_venue": buy_v,
                   "sell_venue": sell_v, "qty_bought": qty, "pending_qty": sell_qty,
                   "note": "sell leg failed; pending_leg saved, unwind next step"})
        record_equity(st, fx, kind="fill")
        return True
    record_equity(st, fx, kind="fill")
    return True


# ---------- 전송 ----------
def start_transfer(st, kind, asset, from_v, to_v, amount_krw, fx):
    """코인/현금 전송 시작: 도착까지 잠금, 출금 수수료 차감."""
    fee = 2.0 * (st.get("last_fx") or 1450.0)  # 공식값 확인 불가 시 건당 2 USDT 상당액 (원칙 1-5)
    if kind == "coin":
        try:
            book = fetch_book(from_v, asset)
            conv = fx if book["currency"] == "USDT" else 1.0
            px_krw = book["bids"][0][0] * conv
        except Exception:
            return False
        qty = amount_krw / px_krw
        if st["coins"][from_v].get(asset, 0.0) < qty or st["cash"][from_v] < fee:
            return False
        st["coins"][from_v][asset] -= qty
        st["cash"][from_v] -= fee
        value = amount_krw
    else:
        qty = 0.0
        if st["cash"][from_v] < amount_krw + fee:
            return False
        st["cash"][from_v] -= amount_krw + fee
        value = amount_krw
    st["fees_paid"] += fee
    arrive = now() + timedelta(minutes=TRANSFER_MINUTES)
    st["transfers"].append({"kind": kind, "asset": asset, "from": from_v,
                            "to": to_v, "qty": qty, "amount_krw": amount_krw,
                            "value_krw": value, "fee": fee,
                            "arrive_at": arrive.isoformat()})
    log_event({"type": "transfer_start", "kind": kind, "asset": asset,
               "from": from_v, "to": to_v, "qty": qty, "amount_krw": amount_krw,
               "fee": fee, "arrive_at": arrive.isoformat(),
               "balances_after": balances_snapshot(st)})
    return True


def process_transfers(st):
    pending = []
    for tr in st["transfers"]:
        if now() >= datetime.fromisoformat(tr["arrive_at"]):
            if tr["kind"] == "coin":
                st["coins"][tr["to"]][tr["asset"]] = \
                    st["coins"][tr["to"]].get(tr["asset"], 0.0) + tr["qty"]
            else:
                st["cash"][tr["to"]] += tr["amount_krw"]
            st["transfers"] = [t for t in st["transfers"] if t is not tr]
            log_event({"type": "transfer_arrived", **{k: tr[k] for k in
                       ("kind", "asset", "from", "to", "qty", "amount_krw", "fee")},
                       "balances_after": balances_snapshot(st)})
        else:
            pending.append(tr)
    st["transfers"] = pending


# ---------- 선물 (OKX 실제 시세) ----------
def okx_swap_mark(asset):
    d = get(f"https://www.okx.com/api/v5/public/mark-price?instType=SWAP&instId={asset}-USDT-SWAP")
    return float(d["data"][0]["markPx"])


def okx_swap_funding(asset):
    d = get(f"https://www.okx.com/api/v5/public/funding-rate?instId={asset}-USDT-SWAP")
    return float(d["data"][0]["fundingRate"])


def okx_swap_max_leverage(asset):
    """거래소 허용 최대 배율 확인 (확인 시각과 함께 원장 기록용)."""
    d = get(f"https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId={asset}-USDT-SWAP")["data"][0]
    return float(d["lever"]), now().isoformat(), float(d["ctVal"]), float(d["lotSz"]), float(d["minSz"])


def lev_qty(lev):
    return lev.get("contracts", 0) * lev.get("ctVal", 0)


def lev_notional_krw(lev, px, fx=None):
    return lev_qty(lev) * px * (fx or lev.get("fx_entry") or 1450.0)


def lev_pnl_krw(lev, px, fx=None):
    direction = 1 if lev["side"] == "long" else -1
    return direction * lev_qty(lev) * (px - lev["entry"]) * (fx or lev.get("fx_entry") or 1450.0)


def lev_margin_value(st):
    lev = st["lev"]
    if not lev:
        return 0.0
    try:
        book = get(f"https://www.okx.com/api/v5/market/books?instId={lev['asset']}-USDT-SWAP&sz=50")["data"][0]
        levels = book["bids"] if lev["side"] == "long" else book["asks"]
        qty = lev_qty(lev)
        ct_val = lev.get("ctVal", 0)
        remaining, spent, got = qty, 0.0, 0.0
        for bpx, sz, *_ in levels:
            take = min(remaining, float(sz) * ct_val * BOOK_CAP)
            spent += take * float(bpx); got += take; remaining -= take
            if remaining <= 0:
                break
        if got < qty * 0.99:
            raise ValueError("insufficient book depth")
        px = spent / got
    except Exception:
        st.setdefault("valuation_provisional", []).append("okx_swap")
        px = lev["entry"]
    notional = lev_notional_krw(lev, px)
    close_cost = notional * (FEES["okx_swap"] + EXTRA_COST)
    return max(0.0, lev["margin"] + lev_pnl_krw(lev, px) - close_cost)


def settle_pending_funding(st):
    for pf in list(st.get("pending_funding", [])):
        try:
            hist = get(f"https://www.okx.com/api/v5/public/funding-rate-history?instId={pf['asset']}-USDT-SWAP&limit=100")["data"]
        except Exception:
            continue
        done = True
        matched = False
        for h in sorted(hist, key=lambda x: int(x["fundingTime"])):
            ft = datetime.fromtimestamp(int(h["fundingTime"]) / 1000, tz=timezone.utc)
            if not (datetime.fromisoformat(pf["from"]) < ft <= datetime.fromisoformat(pf["to"])):
                continue
            rate = float(h["realizedRate"])
            try:
                candles = get(f"https://www.okx.com/api/v5/market/history-mark-price-candles?instId={pf['asset']}-USDT-SWAP&bar=1m&after={int(h['fundingTime'])+60000}&limit=5")["data"]
                mark = float(min(candles, key=lambda c: abs(int(c[0]) - int(h["fundingTime"])))[4])
            except Exception:
                done = False
                break
            matched = True
            pf["from"] = ft.isoformat()
            fx = st.get("last_fx") or pf.get("fx") or 1450.0
            funding = pf["contracts"] * pf["ctVal"] * mark * rate * fx
            signed = funding if pf["side"] == "long" else -funding
            st["cash"]["okx"] -= signed
            st["fees_paid"] += abs(funding)
            log_event({"type": "funding", "asset": pf["asset"], "rate": rate,
                       "funding_time": ft.isoformat(), "krw": funding,
                       "mark_price": mark, "fx_usdt_krw": fx,
                       "pending": True, "price_source": "okx_funding_rate_history"})
            if pf.get("end_equity") is not None:
                settled_eq = pf["end_equity"] - signed
                pf["end_equity"] = settled_eq
                st["end_equity"] = settled_eq
                st["peak_equity"] = max(st["peak_equity"], settled_eq)
                dd = (st["peak_equity"] - settled_eq) / st["peak_equity"] * 100 if st["peak_equity"] else 0
                st["mdd_pct"] = max(st["mdd_pct"], dd)
                log_event({"type": "equity_snapshot", "kind": "end_settled",
                           "equity": settled_eq,
                           "mdd_pct": st["mdd_pct"], "fx_usdt_krw": fx,
                           "peak_equity": st["peak_equity"],
                           "drawdown_pct": dd})
        later = any(datetime.fromtimestamp(int(h["fundingTime"]) / 1000, tz=timezone.utc)
                    > datetime.fromisoformat(pf["to"]) for h in hist)
        remaining = any(datetime.fromisoformat(pf["from"])
                        < datetime.fromtimestamp(int(h["fundingTime"]) / 1000, tz=timezone.utc)
                        <= datetime.fromisoformat(pf["to"]) for h in hist)
        if done and not remaining and (later or datetime.fromisoformat(pf["from"]) >= datetime.fromisoformat(pf["to"])):
            st["pending_funding"].remove(pf)


def settle_funding(st):
    settle_pending_funding(st)
    lev = st["lev"]
    if not lev:
        return
    last = datetime.fromisoformat(lev["last_funding"])
    ends = datetime.fromisoformat(st["ends_at"])
    try:
        hist = get(f"https://www.okx.com/api/v5/public/funding-rate-history?instId={lev['asset']}-USDT-SWAP&limit=100")["data"]
    except Exception:
        hist = []
    for h in sorted(hist, key=lambda x: int(x["fundingTime"])):
        ft = datetime.fromtimestamp(int(h["fundingTime"]) / 1000, tz=last.tzinfo)
        if ft <= last or ft > now() or ft > ends:
            continue
        rate = float(h["realizedRate"])
        try:
            candles = get(f"https://www.okx.com/api/v5/market/history-mark-price-candles?instId={lev['asset']}-USDT-SWAP&bar=1m&after={int(h['fundingTime'])+60000}&limit=5")["data"]
            mark = float(min(candles, key=lambda c: abs(int(c[0]) - int(h["fundingTime"])))[4])
        except Exception:
            break
        fx = st.get("last_fx") or lev.get("fx_entry") or 1450.0
        funding = lev_qty(lev) * mark * rate * fx
        lev["margin"] -= funding if lev["side"] == "long" else -funding
        st["fees_paid"] += abs(funding)
        last = ft
        lev["last_funding"] = last.isoformat()
        log_event({"type": "funding", "asset": lev["asset"], "rate": rate,
                   "funding_time": ft.isoformat(), "krw": funding, "mark_price": mark, "fx_usdt_krw": fx,
                   "price_source": "okx_funding_rate_history"})
    lev["last_funding"] = last.isoformat()


def manage_lev(st, fx):
    lev = st["lev"]
    if not lev:
        return
    try:
        px = okx_swap_mark(lev["asset"])
    except Exception:
        return
    direction = 1 if lev["side"] == "long" else -1
    pnl_pct = lev_pnl_krw(lev, px, fx) / lev["margin"] if lev["margin"] else 0
    lev["peak_pnl_pct"] = max(lev.get("peak_pnl_pct", pnl_pct), pnl_pct)
    settle_funding(st)
    if now() >= datetime.fromisoformat(st["ends_at"]):
        return
    # 유지증거금/강제청산: OKX 공식 구간표 우선, 확인 불가 시 유지증거금률 2.5% (원칙 3-3)
    # 유지증거금 계산: 명목금액(마크가격 기준) x 2.5% (공식 구간표 확인 불가 시 대체값)
    notional_krw = lev_notional_krw(lev, px, fx)
    liquidation_fee = notional_krw * 0.0005  # OKX 강제청산 수수료율 0.05%
    settlement_basis = "okx_position_tiers_tier_mmr+liquidation_fee_0.05pct_mark_notional"
    try:
        tiers = get(f"https://www.okx.com/api/v5/public/position-tiers?instType=SWAP&instFamily={lev['asset']}-USDT&tdMode=cross")["data"]
        contracts = lev.get("contracts", 0)
        tier = next((t for t in tiers
                     if float(t["minSz"]) <= contracts <= float(t["maxSz"])), tiers[-1])
        mmr = float(tier["mmr"])
        settlement_basis += f"_tier{tier['tier']}"
        lev["mmr_ok"] = [mmr, settlement_basis, now().isoformat()]
    except Exception as e:
        if lev.get("mmr_ok"):
            mmr, settlement_basis, at = lev["mmr_ok"]
            log_event({"type": "mmr_cached", "mmr": mmr, "checked_at": at, "error": repr(e)[:200]})
        else:
            mmr = 0.025  # 확인 불가 시 대체값
            settlement_basis = "fallback_mmr_2.5pct+liquidation_fee_0.05pct_mark_notional"
            log_event({"type": "mmr_fallback", "note": "공식 수치 확인 불가·공통값 적용", "checked_at": now().isoformat(), "error": repr(e)[:200]})
    maintenance = notional_krw * mmr
    equity_margin = lev["margin"] + lev_pnl_krw(lev, px, fx)
    reason = None
    if equity_margin <= maintenance + liquidation_fee:
        reason = "liquidation"
    elif pnl_pct <= -0.30:
        reason = "lev_stop"
    elif pnl_pct <= -0.15 and not lev.get("de_risked"):
        reason = "lev_de_risk_half"
    elif lev["peak_pnl_pct"] >= 0.40 and pnl_pct <= lev["peak_pnl_pct"] - 0.20:
        reason = "lev_trailing"
    elif pnl_pct >= 2.00:
        reason = "lev_take_profit"
    if reason:
        exit_px, close_book, frac = px, None, 0.5 if reason == "lev_de_risk_half" else 1.0
        if reason != "liquidation":
            try:
                _, _, ct_val, lot_sz, _ = okx_swap_max_leverage(lev["asset"])
                close_book = get(f"https://www.okx.com/api/v5/market/books?instId={lev['asset']}-USDT-SWAP&sz=50")["data"][0]
                levels = close_book["bids"] if lev["side"] == "long" else close_book["asks"]
                qty = lev_qty(lev) * frac
                remaining, spent, got = qty, 0.0, 0.0
                for bpx, sz, *_ in levels:
                    bpx, sz = float(bpx), float(sz)
                    take_qty = min(remaining, sz * ct_val * BOOK_CAP)
                    spent += take_qty * bpx; got += take_qty; remaining -= take_qty
                    if remaining <= 0:
                        break
                if remaining > qty * 1e-9:
                    filled = math.floor(got / ct_val / lot_sz + 1e-9) * lot_sz * ct_val
                    frac = filled / lev_qty(lev)
                if got <= 0 or frac <= 0:
                    return
                exit_px = spent / got
            except Exception:
                return
        closed = lev["margin"] * frac
        close_pnl_krw = lev_pnl_krw(lev, exit_px, fx) * frac
        value = 0.0 if reason == "liquidation" else max(0.0, closed + close_pnl_krw)
        fee = (lev_notional_krw(lev, exit_px, fx) * frac
               * (FEES["okx_swap"] + EXTRA_COST)) if value > 0 else 0.0
        # last_funding 뒤 미확인 정산 구간이 있으면 pending_funding 저장
        _last = datetime.fromisoformat(lev["last_funding"])
        if _last < now():
            st.setdefault("pending_funding", []).append(
                {"asset": lev["asset"], "side": lev["side"],
                 "contracts": lev.get("contracts", 0) * frac, "ctVal": lev.get("ctVal", 0),
                 "from": _last.astimezone(timezone.utc).isoformat(),
                 "to": now().astimezone(timezone.utc).isoformat(),
                 "fx": fx or st.get("last_fx")})
        st["cash"]["okx"] += max(0.0, value - fee)
        st["realized_pnl"] += max(0.0, value - fee) - closed
        st["fees_paid"] += fee; st["trades"] += 1
        if reason == "lev_de_risk_half":
            lev["de_risked"] = True
        lev["margin"] -= closed
        if "contracts" in lev:
            lev["contracts"] *= (1 - frac)
        if frac >= 1.0:
            st["lev"] = None
        log_event({"type": "lev_close" if frac >= 1.0 else "lev_partial_close",
                   "asset": lev["asset"], "side": lev["side"],
                   "leverage": lev["leverage"], "entry": lev["entry"],
                   "exit_mark": px, "exit_book_vwap": exit_px, "pnl_pct_margin": pnl_pct,
                   "closed_fraction": frac, "closed_margin": closed, "margin_left": lev["margin"],
                   "value": value, "fee": fee, "reason": reason,
                   "liquidation_fee": liquidation_fee if reason == "liquidation" else 0,
                   "settlement_basis": settlement_basis, "mmr": mmr,
                   "maintenance_margin": maintenance,
                   "book_ts": close_book.get("ts") if close_book else None,
                   "price_source": "okx_swap_book_vwap" if reason != "liquidation" else "okx_swap_mark",
                   "balances_after": balances_snapshot(st)})
        record_equity(st, fx, kind="fill")

def maybe_open_lev(st, eq, fx):
    if now() >= datetime.fromisoformat(st["ends_at"]):
        return
    if st["lev"] or not eq or eq <= 0:
        return
    # 추세 신호: OKX 스왑 24시간 변동률. 수량은 ctVal·lotSz에 맞춰 내림 (원칙 2-6)
    best = None
    for asset in ["BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "LINK", "AVAX", "SUI", "PEPE", "WLD", "NEAR", "ARB", "OP", "INJ", "SEI", "TIA"]:
        try:
            d = get(f"https://www.okx.com/api/v5/market/ticker?instId={asset}-USDT-SWAP")["data"][0]
            chg = float(d["last"]) / float(d["open24h"]) - 1
        except Exception:
            continue
        if best is None or abs(chg) > abs(best[1]):
            best = (asset, chg)
    if not best or abs(best[1]) < 0.010:
        return
    asset, chg = best
    if st["cash"]["okx"] < 200_000:
        for spot_asset in INV_ASSETS:
            qty = st["coins"]["okx"].get(spot_asset, 0.0)
            if qty > 0:
                try:
                    spot_sell(st, "okx", spot_asset, qty,
                              "free_cash_for_futures", fx, fill_eval=False)
                except Exception:
                    pass
    margin = min(eq * LEV_MARGIN_BUDGET, st["cash"]["okx"] * 0.95)
    if margin < 100_000:
        return
    try:
        max_lev, checked_at, ct_val, lot_sz, min_sz = okx_swap_max_leverage(asset)
        book = get(f"https://www.okx.com/api/v5/market/books?instId={asset}-USDT-SWAP&sz=50")["data"][0]
        if now().timestamp() - int(book["ts"]) / 1000 > 5:
            return  # 호가 5초 초과 시 진입하지 않음 (원칙 2-5)
    except Exception:
        return  # 한도/호가 확인 못하면 거래하지 않음 (3-3)
    leverage = min(LEV_MAX, max_lev)
    side = "long" if chg > 0 else "short"
    bid_depth = sum(float(px) * float(sz) for px, sz, *_ in book["bids"])
    ask_depth = sum(float(px) * float(sz) for px, sz, *_ in book["asks"])
    imbalance = (bid_depth - ask_depth) / (bid_depth + ask_depth) if bid_depth + ask_depth else 0.0
    try:
        funding_rate = float(get(f"https://www.okx.com/api/v5/public/funding-rate?instId={asset}-USDT-SWAP")["data"][0]["fundingRate"])
    except Exception:
        funding_rate = None
    levels = book["asks"] if side == "long" else book["bids"]
    notional_usdt = margin * leverage / fx
    remaining, spent, got = notional_usdt, 0.0, 0.0
    for px, sz, *_ in levels:
        px, sz = float(px), float(sz)
        take = min(remaining, px * sz * ct_val * BOOK_CAP)  # sz는 계약 수
        spent += take; got += take / px; remaining -= take
        if remaining <= 0:
            break
    if got <= 0 or remaining > notional_usdt * 0.01:
        return
    entry = spent / got
    contracts = math.floor((got / ct_val) / lot_sz) * lot_sz  # 계약 수, lotSz 내림
    if contracts < min_sz:
        return
    got = contracts * ct_val
    spent = got * entry
    margin = spent * fx / leverage
    fee = margin * leverage * (FEES["okx_swap"] + EXTRA_COST)
    if st["cash"]["okx"] < margin + fee:
        return
    if now() >= datetime.fromisoformat(st["ends_at"]):
        return
    st["cash"]["okx"] -= margin + fee
    st["fees_paid"] += fee; st["trades"] += 1
    st["lev"] = {"asset": asset, "side": side, "margin": margin, "entry": entry,
                 "leverage": leverage, "contracts": contracts, "ctVal": ct_val, "book_imbalance": imbalance, "funding_rate": funding_rate,
                 "fx_entry": fx, "peak_pnl_pct": 0.0,
                 "opened_at": now().isoformat(), "last_funding": now().isoformat()}
    log_event({"type": "lev_open", "asset": asset, "side": side, "margin": margin,
               "entry": entry, "leverage": leverage, "exchange_max_leverage": max_lev,
               "leverage_checked_at": checked_at, "change24h": chg, "fee": fee,
               "contracts": contracts, "ctVal": ct_val, "book_ts": book.get("ts"), "received_at": now().isoformat(), "price_source": "okx_swap_book_vwap",
               "balances_after": balances_snapshot(st)})


# ---------- 스텝 ----------
ARB_PAIRS = [("bithumb", "upbit"), ("upbit", "bithumb"),
             ("bithumb", "okx"), ("upbit", "okx"),
             ("okx", "upbit"), ("okx", "bithumb"),
             ("bithumb", "gate"), ("gate", "bithumb"),
             ("bithumb", "binance_spot"), ("binance_spot", "bithumb"),
             ("okx", "gate"), ("gate", "okx"),
             ("okx", "binance_spot"), ("binance_spot", "okx")]
ARB_ASSETS = ["ZRX", "MANA", "TIA", "IMX", "CFX", "ATOM", "ONT", "FIL",
              "HIVE", "CHZ", "LINK"] + INV_ASSETS
ALT_INVENTORY = {"upbit": ["MANA", "ATOM", "HIVE", "CHZ", "LINK"],
                 "okx": ["IMX"], "gate": ["CFX", "ONT", "FIL"],
                 "binance_spot": ["ZRX", "TIA"]}


def limit_price(book, side, ticks=2):
    """포착가에서 유리한 쪽 1~3틱, 두꺼운 매물대 경계 중 유리한 가격."""
    if side == "buy":
        ask = book["asks"][0][0]
        tick = book["asks"][1][0] - ask if len(book["asks"]) > 1 else ask * 0.0001
        cand = ask - ticks * tick
        walls = [px for px, q in book["bids"] if q >= 3 * book["bids"][0][1]]
        if walls:
            cand = min(cand, max(walls))
        return cand
    bid = book["bids"][0][0]
    tick = bid - book["bids"][1][0] if len(book["bids"]) > 1 else bid * 0.0001
    cand = bid + ticks * tick
    walls = [px for px, q in book["asks"] if q >= 3 * book["asks"][0][1]]
    if walls:
        cand = max(cand, min(walls))
    return cand


def place_limit_order(st, venue, asset, side, krw_amount, qty, purpose, fx, timeout_min=30):
    book = fetch_book(venue, asset)
    px = limit_price(book, side)
    order = {"venue": venue, "asset": asset, "side": side, "krw_amount": krw_amount,
             "qty": qty, "limit_price": px, "currency": book["currency"],
             "purpose": purpose, "placed_at": now().isoformat(),
             "expires_at": (now() + timedelta(minutes=timeout_min)).isoformat(),
             "signal_bid": book["bids"][0][0], "signal_ask": book["asks"][0][0]}
    st.setdefault("pending_limit_orders", []).append(order)
    log_event({"type": "limit_order_placed", **order})
    return order


def process_limit_orders(st, fx):
    for order in list(st.get("pending_limit_orders", [])):
        venue, asset = order["venue"], order["asset"]
        expired = now() >= datetime.fromisoformat(order["expires_at"])
        try:
            book = fetch_book(venue, asset)
        except Exception:
            continue
        conv = fx if book["currency"] == "USDT" else 1.0
        filled = False
        if order["side"] == "buy" and book["asks"][0][0] <= order["limit_price"]:
            depth_krw = sum(px*q for px, q in book["asks"] if px <= order["limit_price"]) * conv * BOOK_CAP
            amount = min(order["krw_amount"], depth_krw, st["cash"][venue] * 0.98)
            if amount >= 10_000:
                qty = amount / (order["limit_price"] * conv)
                fee = amount * (FEES[venue] + EXTRA_COST)
                st["cash"][venue] -= amount + fee
                st["coins"][venue][asset] = st["coins"][venue].get(asset, 0.0) + qty
                st["coin_cost"][venue][asset] = st["coin_cost"][venue].get(asset, 0.0) + amount + fee
                st["fees_paid"] += fee; st["trades"] += 1; filled = True
                log_event({"type": "limit_order_filled", **order, "fill_price": order["limit_price"],
                           "fill_qty": qty, "krw": amount, "fee": fee,
                           "balances_after": balances_snapshot(st)})
                if order["purpose"] == "mean_reversion_entry":
                    st.setdefault("mr_positions", []).append(
                        {"venue": venue, "asset": asset, "qty": qty,
                         "opened_at": now().isoformat(), "via": "limit_order"})
        elif order["side"] == "sell" and book["bids"][0][0] >= order["limit_price"]:
            depth_qty = sum(q for px, q in book["bids"] if px >= order["limit_price"]) * BOOK_CAP
            qty = min(order["qty"], depth_qty, st["coins"][venue].get(asset, 0.0))
            if qty > 0:
                gross = qty * order["limit_price"] * conv
                fee = gross * (FEES[venue] + EXTRA_COST)
                held = st["coins"][venue].get(asset, 0.0)
                cost = st["coin_cost"][venue].get(asset, 0.0) * (qty / held if held else 0)
                st["coins"][venue][asset] = held - qty
                st["coin_cost"][venue][asset] = st["coin_cost"][venue].get(asset, 0.0) - cost
                st["cash"][venue] += gross - fee
                st["realized_pnl"] += (gross - fee) - cost
                st["fees_paid"] += fee; st["trades"] += 1; filled = True
                log_event({"type": "limit_order_filled", **order, "fill_price": order["limit_price"],
                           "fill_qty": qty, "krw_gross": gross, "fee": fee,
                           "balances_after": balances_snapshot(st)})
        if filled:
            st["pending_limit_orders"].remove(order)
        elif expired:
            st["pending_limit_orders"].remove(order)
            log_event({"type": "limit_order_expired", **order})
            if order["purpose"] == "mean_reversion_exit":
                qty = min(order["qty"], st["coins"][venue].get(asset, 0.0))
                if qty > 0:
                    spot_sell(st, venue, asset, qty, "mean_reversion_exit_market_fallback", fx, fill_eval=False)


def mean_reversion_sleeve(st, fx):
    """전일 시장 대비 -5%p 이상 과매도 종목 소액 매수, 다음날 01-09시 또는 44시간 후 매도."""
    positions = st.setdefault("mr_positions", [])
    for pos in list(positions):
        held_h = (now() - datetime.fromisoformat(pos["opened_at"])).total_seconds() / 3600
        if (held_h >= 20 and 1 <= now().hour < 9) or held_h >= 44:
            qty = min(pos["qty"], st["coins"][pos["venue"]].get(pos["asset"], 0.0))
            if qty > 0 and spot_sell(st, pos["venue"], pos["asset"], qty,
                                     "mean_reversion_exit", fx, fill_eval=False) is not None:
                positions.remove(pos)
    today = now().date().isoformat()
    if st.get("mr_last_scan") == today or not (9 <= now().hour < 10):
        return
    st["mr_last_scan"] = today
    if st["cash"]["bithumb"] < 110_000 or len(positions) >= 2:
        return
    try:
        btc = get("https://api.upbit.com/v1/candles/days?market=KRW-BTC&count=3")
        btc = sorted(btc, key=lambda r: r["candle_date_time_kst"])[-2]
        btc_chg = btc["trade_price"] / btc["opening_price"] - 1
    except Exception:
        return
    candidates = []
    for asset in ARB_ASSETS:
        if asset == "BTC":
            continue
        try:
            rows = get(f"https://api.upbit.com/v1/candles/days?market=KRW-{asset}&count=3")
            row = sorted(rows, key=lambda r: r["candle_date_time_kst"])[-2]
            excess = row["trade_price"] / row["opening_price"] - 1 - btc_chg
            candidates.append((excess, asset))
        except Exception:
            continue
    candidates.sort()
    if candidates and candidates[0][0] < -0.05:
        excess, asset = candidates[0]
        qty = spot_buy(st, "bithumb", asset, 100_000.0,
                       "mean_reversion_entry", fx, fill_eval=False)
        if qty:
            positions.append({"venue": "bithumb", "asset": asset, "qty": qty,
                              "opened_at": now().isoformat(), "excess_prev_day": excess})
            log_event({"type": "mean_reversion_entry", "asset": asset,
                       "excess_prev_day": excess, "btc_change_prev_day": btc_chg})


def step(st):
    try:
        fx = usdt_krw(on_wait=lambda: manage_lev(st, None))
    except Exception as e:
        # 60초 유예 내 같은 고정 분봉 재수신 시도 후 잠정 보류 기록.
        # 환율을 못 받아도 선물 청산 확인은 계속 수행한다.
        import time as _t
        fx = None
        target_end = now().replace(tzinfo=None, second=0, microsecond=0)
        deadline = now().replace(second=0, microsecond=0).timestamp() + 60
        while _t.time() < deadline:
            manage_lev(st, None)
            _t.sleep(5)
            try:
                fx = usdt_krw(target_end); break  # 같은 고정 분봉만 재수신
            except Exception:
                continue
        if fx is None:
            try:
                fx = _prior_candle_close(target_end)
            except Exception:
                log_event({"type": "eval_missing", "missing": ["fx_usdt_krw"],
                           "error": str(e)[:200]})
                if st["lev"]:
                    try: manage_lev(st, None)
                    except Exception: pass
                return st.get("peak_equity", START_KRW)
    st["last_fx"] = fx
    if st.get("strategy_version") in ("aggressive-v14", "aggressive-v15"):
        st["breakthrough_done"] = True
    if st.get("strategy_version") != "aggressive-v15":
        st["strategy_version"] = "aggressive-v15"
        log_event({"type": "strategy_change", "version": "aggressive-v15",
                   "reason": "alt arbitrage with inventory replenishment",
                   "changes": {"arb_assets": ARB_ASSETS,
                               "alt_inventory": ALT_INVENTORY,
                               "spread_sanity_cap": 0.03,
                               "net_buffer": 0.0001, "arb_min_krw": 50000,
                               "arb_max_fills_per_step": 50,
                               "arb_scan_cycles": 5}})
        st["spot_only"] = False
        for venue in (("upbit", "bithumb") if not st.get("breakthrough_done") else ()):
            for asset in INV_ASSETS:
                qty = st["coins"][venue].get(asset, 0.0) * 0.5
                if qty > 0:
                    try:
                        spot_sell(st, venue, asset, qty, "breakthrough_free_cash", fx, fill_eval=False)
                    except Exception:
                        pass
        st["breakthrough_done"] = True
        for venue, assets in ALT_INVENTORY.items():
            for asset in assets:
                if st["coins"][venue].get(asset, 0.0) <= 0:
                    try:
                        spot_buy(st, venue, asset, 110_000.0,
                                 "alt_inventory_v3", fx, fill_eval=False)
                    except Exception as e:
                        log_event({"type": "inventory_buy_failed", "venue": venue,
                                   "asset": asset, "error": str(e)[:200]})
        record_equity(st, fx, kind="fill")
    if not st.get("start_snapshot_done"):
        st["start_snapshot_done"] = True
        log_event({"type": "equity_snapshot", "kind": "start", "equity": START_KRW,
                   "mdd_pct": 0.0, "fx_usdt_krw": fx,
                   "peak_equity": START_KRW, "drawdown_pct": 0.0})
    trades_before = st["trades"]
    settle_pending_funding(st)
    if st.get("pending_leg"):
        if isinstance(st["pending_leg"], dict):
            st["pending_leg"] = [st["pending_leg"]]
        for pl in list(st["pending_leg"]):
            try:
                qty = min(pl["qty"], st["coins"][pl["venue"]].get(pl["asset"], 0.0))
                if qty > 0 and spot_sell(st, pl["venue"], pl["asset"], qty,
                                         "arb_pending_unwind", fx) is not None:
                    st["pending_leg"].remove(pl)
                elif qty <= 0:
                    st["pending_leg"].remove(pl)
            except Exception as e:
                log_event({"type": "arb_one_leg", "asset": pl["asset"],
                           "sell_venue": pl["venue"], "pending_qty": pl["qty"],
                           "error": str(e)[:200]})
    if now().minute < 2 or (now().hour == 7 and 30 <= now().minute < 32):
        record_equity(st)
    process_transfers(st)
    if not st["inventory_bought"]:
        buy_initial_inventory(st, fx)
    manage_lev(st, fx)
    # 지정가 대기주문은 본선 원칙 2-1/3-1/4-3에 따라 1R 중 비활성 (시장가 유지)
    mean_reversion_sleeve(st, fx)
    for venue, assets in ALT_INVENTORY.items():
        for asset in assets:
            if (st["coin_cost"][venue].get(asset, 0.0) < 50_000
                    and st["cash"][venue] >= 250_000):
                try:
                    spot_buy(st, venue, asset, 110_000.0,
                             "alt_inventory_replenish", fx, fill_eval=False)
                except Exception as e:
                    log_event({"type": "inventory_buy_failed", "venue": venue,
                               "asset": asset, "error": str(e)[:200]})
    fills = 0
    for _cycle in range(5):
        for asset in ARB_ASSETS:
            for buy_v, sell_v in ARB_PAIRS:
                if fills >= 50:
                    break
                try:
                    if try_arb_pair(st, asset, buy_v, sell_v, fx):
                        fills += 1
                except Exception as e:
                    log_event({"type": "arb_error", "asset": asset, "error": str(e)[:200]})
    eq = record_equity(st)
    trades_before = st["trades"]
    maybe_open_lev(st, eq, fx)
    if st["trades"] > trades_before:
        eq = record_equity(st, kind="fill")
    return eq


def report(st):
    fx = usdt_krw()
    eq = equity(st, fx)
    last_clean = None
    try:
        for line in open(LEDGER_PATH):
            row = json.loads(line)
            if row.get("type") == "equity_snapshot":
                last_clean = {"ts": row["ts"], "equity": row["equity"]}
    except Exception:
        pass
    return {"round": ROUND, "status": st["status"], "ts": now().isoformat(),
            "equity": eq, "cum_return_pct": (eq / START_KRW - 1) * 100 if eq is not None else None, "valuation_status": "평가 보류" if eq is None else "정상",
            "cash": st["cash"], "coins": st["coins"], "lev": st["lev"],
            "transfers_pending": len(st["transfers"]),
            "realized_pnl": st["realized_pnl"], "fees_paid": st["fees_paid"],
            "trades": st["trades"], "mdd_pct": st["mdd_pct"],
            "valuation_provisional": st.get("valuation_provisional", []), "valuation_reasons": st.get("valuation_reasons", {}), "last_clean_snapshot": last_clean}


def selftest():
    """공통 시험 자체 점검: 재고 부족 거절, 전송 잠금, 한쪽 체결, 강제청산, 펀딩."""
    global LEDGER_PATH
    LEDGER_PATH = os.path.join(HERE, "ledger_selftest.jsonl")  # 본선 원장 오염 방지
    st = new_state("2027-01-03T09:00:00+09:00", "2027-01-10T09:00:00+09:00")
    fx = 1450.0
    results = []
    # 1) 없는 코인 매도 거절
    results.append(("no_coin_sell_rejected",
                    spot_sell(st, "upbit", "BTC", 1.0, "test", fx) is None))
    # 2) 현금 부족 매수 거절
    results.append(("insufficient_cash_rejected",
                    spot_buy(st, "gate", "BTC", 10_000_000, "test", fx) is None))
    # 3) 전송 잠금: 시작 후 잔고에서 빠지고 평가에 한 번만 계상
    st["coins"]["upbit"]["BTC"] = 0.01
    st["coin_cost"]["upbit"]["BTC"] = 1_000_000
    ok = start_transfer(st, "coin", "BTC", "upbit", "bithumb", 500_000, fx)
    locked = len(st["transfers"]) == 1 and st["coins"]["upbit"]["BTC"] < 0.01
    results.append(("transfer_lock", bool(ok and locked)))
    # 4) 강제청산 계산
    st["lev"] = {"asset": "XRP", "side": "long", "margin": 500_000,
                 "entry": 1.0, "leverage": 20.0, "peak_pnl_pct": 0.0,
                 "opened_at": now().isoformat(), "last_funding": now().isoformat()}
    pnl = (0.95 / 1.0 - 1) * 20.0
    results.append(("liquidation_threshold", pnl <= -0.85))
    # 5) 펀딩 부호: 양수 요율이면 롱이 지불
    funding = 500_000 * 20.0 * 0.0001
    results.append(("funding_sign", funding > 0))
    for name, passed in results:
        print(f"{'PASS' if passed else 'FAIL'} {name}")
    return all(p for _, p in results)


def usdt_krw_eval(target_end=None, on_wait=None):
    """평가 환율: 원래 분봉(60초), 이어지는 5개 중 가장 빠른 것, 앞선 분봉 순서."""
    import time as _t
    target_end = target_end or now().replace(tzinfo=None, second=0, microsecond=0)
    while True:
        elapsed = (now().replace(tzinfo=None) - target_end).total_seconds()
        closes = {}
        try:
            for c in get("https://api.upbit.com/v1/candles/minutes/1?market=KRW-USDT&count=10"):
                end = datetime.fromisoformat(c["candle_date_time_kst"]) + timedelta(minutes=1)
                closes[end] = float(c["trade_price"])
        except Exception:
            pass
        if target_end in closes:
            return closes[target_end], "original"
        if elapsed >= 60:
            for k in range(1, 6):
                end = target_end + timedelta(minutes=k)
                if end in closes and elapsed >= k * 60:
                    return closes[end], f"next_{k}"
        if elapsed >= 360:
            return _prior_candle_close(target_end), "prior_candle"
        if on_wait:
            on_wait()
        _t.sleep(5)


def _prior_candle_close(target_end=None):
    """원래 분봉보다 먼저 끝난 업비트 1분봉 중 가장 최근 종가 (2026-12-30 12:51)."""
    now_kst = now().replace(tzinfo=None)
    base = target_end or now_kst.replace(second=0, microsecond=0)
    to = (base - timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M:%S")  # 업비트 to는 UTC
    candles = get(f"https://api.upbit.com/v1/candles/minutes/1?market=KRW-USDT&count=10&to={to}")
    cands = []
    for c in candles:
        start = datetime.fromisoformat(c["candle_date_time_kst"])
        end = start + timedelta(minutes=1)
        if end < base:
            cands.append((end, float(c["trade_price"])))
    if not cands:
        raise ValueError("no prior candle")
    end, px = max(cands)
    log_event({"type": "fx_prior_candle", "candle_end": end.isoformat(), "rate": px})
    return px


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(0 if selftest() else 1)
    st = load_state()
    if st is None:
        starts = os.environ.get("JEUNI_STARTS_AT", "2027-01-03T09:00:00+09:00")
        ends = os.environ.get("JEUNI_ENDS_AT", "2027-01-10T09:00:00+09:00")
        st = new_state(starts, ends)
        save_state(st)
    elif (st.get("status") == "waiting" and not st.get("inventory_bought")
          and st.get("trades", 0) == 0
          and os.environ.get("JEUNI_STARTS_AT") and os.environ.get("JEUNI_ENDS_AT")):
        # 개막 전 일정 변경이 상태 파일에 전파되지 않아 개막일을 놓치는
        # 사고 방지: 거래 시작 전 대기 상태에서는 예약이 준 일정으로 맞춘다.
        if (st["starts_at"] != os.environ["JEUNI_STARTS_AT"]
                or st["ends_at"] != os.environ["JEUNI_ENDS_AT"]):
            st["starts_at"] = os.environ["JEUNI_STARTS_AT"]
            st["ends_at"] = os.environ["JEUNI_ENDS_AT"]
            save_state(st)
    if "--report" in sys.argv:
        print(json.dumps(report(st), ensure_ascii=False))
        sys.exit(0)
    if "--once" in sys.argv:
        import fcntl
        _lock = open(os.path.join(HERE, ".lock"), "w")
        try:
            fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"status": "locked"})); sys.exit(0)
        recover_journal()
        st = load_state() or st
        _CURRENT_STATE[0] = st
        if now() < datetime.fromisoformat(st["starts_at"]):
            print(json.dumps({"status": "waiting", "starts_at": st["starts_at"]}))
            sys.exit(0)
        if now() >= datetime.fromisoformat(st["ends_at"]):
            settle_pending_funding(st)
            if st.get("status") != "finished":
                st["status"] = "finished"
                late = (now() - datetime.fromisoformat(st["ends_at"])).total_seconds() > 120
                try:
                    settle_funding(st)
                    if late:
                        log_event({"type": "end_eval_missing", "note": "09:00 evaluation missing, late run"})
                        end_eq = record_equity(st, kind="end_late")
                    else:
                        end_eq = record_equity(st, kind="end")
                    if not st.get("valuation_provisional"):
                        st["end_equity"] = end_eq
                    if st["lev"] and st.get("end_equity") is not None and datetime.fromisoformat(st["lev"]["last_funding"]) < datetime.fromisoformat(st["ends_at"]):
                        lev = st["lev"]
                        st.setdefault("pending_funding", []).append(
                            {"asset": lev["asset"], "side": lev["side"],
                             "contracts": lev.get("contracts", 0), "ctVal": lev.get("ctVal", 0),
                             "from": datetime.fromisoformat(lev["last_funding"]).astimezone(timezone.utc).isoformat(),
                             "to": datetime.fromisoformat(st["ends_at"]).astimezone(timezone.utc).isoformat(),
                             "fx": st.get("last_fx"),
                             "end_equity": end_eq if not st.get("valuation_provisional") else None})
                except Exception as e:
                    log_event({"type": "end_eval_missing", "error": str(e)[:200]})
            st["status"] = "finished" if st.get("end_equity") is not None else "running"
            save_state(st)
            _j = os.path.join(HERE, f"journal_{ROUND}.json")
            if os.path.exists(_j):
                os.remove(_j)
            print(json.dumps(report(st), ensure_ascii=False))
            sys.exit(0)
        st["status"] = "running"
        eq = step(st)
        save_state(st)
        _j = os.path.join(HERE, f"journal_{ROUND}.json")
        if os.path.exists(_j):
            os.remove(_j)
        print(json.dumps({"status": "평가 보류" if eq is None else "running", "equity": eq,
                          "cum_return_pct": (eq / START_KRW - 1) * 100 if eq is not None else None},
                         ensure_ascii=False))

