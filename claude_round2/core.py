"""본선 공통 계산기: 잔고, 체결, 전송, 선물 증거금. 매매 판단과 시세 수집은 여기에 없다.

원칙(노션 '본선 1라운드 아레나 매매원칙')의 번호를 주석에 적었다. 실제 주문, 거래소 키, 계좌 연결 코드는 없다.
지키지 못하는 거래는 Reject로 거절하고 잔고를 건드리지 않는다.
"""
import copy, hashlib, json
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
EPS = 1e-9


class Reject(Exception):
    """원칙 때문에 체결하지 않은 거래."""


class Short(Reject):
    """이 호가의 쓸 수 있는 잔량으로는 포지션을 다 닫을 수 없어 평가금액을 낼 수 없음 (6-2)."""


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, KST).isoformat(timespec="milliseconds")


def ms(text):
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def quote(venue, symbol, bids, asks, ts, recv, seq=None, source=None, source_symbol=None, contract_multiplier=1):
    """한 번 받은 호가. 수량은 코인 단위. ts는 거래소가 찍은 시각, recv는 받은 시각(모두 ms).

    source: 시세를 가져온 거래소와 종목 (2-2 선물 예외에서는 기록하는 거래소 venue와 다르다)."""
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        raise Reject(f"{venue} {symbol} 호가가 비었거나 뒤집힘")
    return dict(venue=venue, symbol=symbol, bids=bids, asks=asks, ts=ts, recv=recv, seq=seq, source=source or venue, source_symbol=source_symbol or symbol, mult=contract_multiplier)


def canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Book:
    """계좌 전체. 모든 변화는 줄 하나로 남고, 줄은 앞줄의 해시를 물고 이어진다 (5-1)."""

    def __init__(self, settings, state=None):
        self.cfg, self.lines, self.closes = settings, [], {}
        self.s = state or dict(n=0, prev="0" * 64, bal={}, transit=[], pos={}, used={}, wiped=False)

    # ------------------------------------------------------------ 잔고
    def bal(self, venue, asset):
        return self.s["bal"].get(venue, {}).get(asset, 0.0)

    def _add(self, venue, asset, x):
        v = self.bal(venue, asset) + x
        if v < -1e-6 * max(1.0, abs(x)):                       # 1-4: 한순간도 0 아래로 내려가지 않는다
            raise Reject(f"{venue} {asset} 잔고 부족: {-v:.8g} 모자람")
        self.s["bal"].setdefault(venue, {})[asset] = max(0.0, v)

    def _atomic(self, f):
        """중간에 거절되면 처음 상태로 되돌린다."""
        keep, k = copy.deepcopy(self.s), len(self.lines)
        try:
            return f()
        except Reject:
            self.s = keep; del self.lines[k:]
            raise

    def _line(self, now, kind, **more):
        self.s["n"] += 1
        row = dict(n=self.s["n"], time_kst=iso(now), ms=now, kind=kind, **more,
                   balances={v: {a: round(x, 10) for a, x in b.items() if x > EPS} for v, b in self.s["bal"].items()},
                   in_transit=[dict(asset=t["asset"], amount=t["amount"], to=t["to"], arrive_kst=iso(t["arrive"])) for t in self.s["transit"]],
                   positions={k: dict(qty=p["qty"], entry=p["entry"]) for k, p in self.s["pos"].items()}, prev=self.s["prev"])
        row["hash"] = hashlib.sha256(canon(row).encode()).hexdigest()
        self.s["prev"] = row["hash"]; self.lines.append(row)
        return row

    def deposit(self, now, venue, asset, amount, why):
        self._add(venue, asset, amount)
        return self._line(now, "deposit", venue=venue, asset=asset, amount=amount, reason=why)

    # ------------------------------------------------------------ 전송 (1-5)
    def transfer(self, now, src, dst, asset, amount, fee, minutes, open_for_transfer=True, network=None, proof=None):
        if not open_for_transfer:
            raise Reject(f"{src} -> {dst} {asset} 입출금 막힘")
        if amount <= 0 or minutes <= 0:
            raise Reject("전송 수량과 시간은 0보다 커야 함")

        def f():
            self._add(src, asset, -(amount + fee))
            self.s["transit"].append(dict(src=src, to=dst, asset=asset, amount=amount, sent=now, arrive=now + round(minutes * 60_000)))
            return self._line(now, "transfer_out", venue=src, to=dst, asset=asset, amount=amount, transfer_fee=fee, minutes=minutes, network=network, **(dict(proof=proof) if proof else {}))
        return self._atomic(f)

    def settle(self, now):
        """도착한 전송만 잔고에 넣는다. 그 전에는 쓸 수 없고 평가금액에만 한 번 센다."""
        for t in [t for t in self.s["transit"] if t["arrive"] <= now]:
            self.s["transit"].remove(t); self._add(t["to"], t["asset"], t["amount"])
            self._line(now, "transfer_in", venue=t["to"], asset=t["asset"], amount=t["amount"], sent_kst=iso(t["sent"]))

    # ------------------------------------------------------------ 호가 (2-1, 2-3, 2-5)
    def levels(self, q, side):
        """이 호가에서 쓸 수 있는 물량: 단계마다 보이는 잔량의 10%에서 이미 쓴 만큼을 뺀 값.

        공통 계산(2-3): 새로 발행된 호가가 오면 쓴 물량 기록을 지운다. 같은 호가나 그보다 앞서 발행된 호가로는 다시 쓰지 않는다.
        우리 봇의 자체 제한(own_limits.reuse_needs_size_change): 새 호가라도 그 가격의 잔량 표시가 그대로면 갱신되지 않은 것으로 보고 다시 쓰지 않는다.
        """
        key = f"{q['venue']}|{q['symbol']}|{side}"; u = self.s["used"].get(key)
        side_levels = q["asks" if side == "buy" else "bids"]
        if u:
            same = u["seq"] is not None and u["seq"] == q["seq"] and u["ts"] == q["ts"]; strict = self.cfg.get("own_limits", {}).get("reuse_needs_size_change", True)
            seen = {repr(p): z for p, z in side_levels}
            u["lv"] = {p: x for p, x in u["lv"].items() if same or (strict and seen.get(p) == x[0])}
            u["seq"], u["ts"] = q["seq"], q["ts"]
        lv = u["lv"] if u else {}
        return [(p, z, max(0.0, z * self.cfg["book_share"] - (lv[repr(p)][1] if repr(p) in lv else 0.0))) for p, z in side_levels]

    def _use(self, q, side, taken):
        key = f"{q['venue']}|{q['symbol']}|{side}"
        u = self.s["used"].setdefault(key, dict(seq=q["seq"], ts=q["ts"], lv={}))
        for p, z, x in taken:
            u["lv"][repr(p)] = [z, (u["lv"][repr(p)][1] if repr(p) in u["lv"] else 0.0) + x]

    def newest(self, q, side):
        """이미 물량을 쓴 호가보다 앞서 발행된 호가로는 체결하지 않는다 (2-3)."""
        u = self.s["used"].get(f"{q['venue']}|{q['symbol']}|{side}")
        if u and q["ts"] < u["ts"]:
            raise Reject("이미 쓴 호가보다 앞서 발행된 호가")

    def usable(self, q, now, signal, opening):
        if q["recv"] <= signal:
            raise Reject("신호 뒤에 받은 호가가 아님")                  # 2-1
        if q["recv"] > now + 1000 or q["ts"] > q["recv"] + 2000:
            raise Reject("호가 시각이 앞뒤가 맞지 않음")
        if opening and now - min(q["ts"], q["recv"]) > self.cfg["max_quote_age_ms"]:
            raise Reject("5초보다 오래된 호가")                       # 2-5

    def walk(self, q, side, qty, limit=None, step=0.0):
        """위 물량으로 qty까지 채운다. limit 가격을 넘는 단계는 쓰지 않고, step(주문 단위)으로 내림한다. (수량, 평균가, 쓴 단계)"""
        left, taken = qty, []
        for p, z, free in self.levels(q, side):
            if left <= EPS or (limit and (p > limit if side == "buy" else p < limit)):
                break
            x = min(left, free)
            if x > 0:
                taken.append([p, z, x]); left -= x
        got = sum(x for _, _, x in taken)
        if step:
            cut = got - int(got / step + 1e-7) * step
            while cut > EPS * step and taken:
                d = min(cut, taken[-1][2]); taken[-1][2] -= d; cut -= d
                if taken[-1][2] <= EPS * step:
                    taken.pop()
            got = sum(x for _, _, x in taken)
        if got <= 0:
            return 0.0, None, []
        return got, sum(p * x for p, _, x in taken) / got, taken

    @staticmethod
    def _q(q):
        return dict(source=q["source"], symbol=q["source_symbol"], exchange_time_kst=iso(q["ts"]), received_kst=iso(q["recv"]), seq=q["seq"], best_bid=q["bids"][0][0], best_ask=q["asks"][0][0])

    # ------------------------------------------------------------ 현물
    def spot(self, now, q, side, qty, quote_asset, signal, reason, limit=None, step=0.0, partial=True, opening=True, note=None):
        """현물 매수/매도. 가진 돈과 코인 안에서만 (1-4)."""
        v, coin = q["venue"], q["symbol"]; fee_r, ex_r = self.cfg["fees"][v]["spot"], self.cfg["extra_cost"]
        self.usable(q, now, signal, opening); self.newest(q, side)

        def f():
            got, px, taken = self.walk(q, side, qty, limit, step)
            if not got or (not partial and got < qty * (1 - 1e-9)):
                raise Reject("호가 물량 부족")
            cash = got * px; fee, extra = cash * fee_r, cash * ex_r
            self._add(v, coin, got if side == "buy" else -got)
            self._add(v, quote_asset, -(cash + fee + extra) if side == "buy" else cash - fee - extra)
            self._use(q, side, taken)
            return self._line(now, "spot", venue=v, symbol=coin, quote_asset=quote_asset, side=side, qty=got, price=px, fee=fee, extra_cost=extra,
                              signal_ms=signal, reason=reason, quote=self._q(q), levels=taken, **(note or {}))
        return self._atomic(f)

    # ------------------------------------------------------------ 선물 (USDT 무기한, 교차 증거금)
    @staticmethod
    def tier(tiers, qty):
        """거래소가 이 수량에 허용하는 (최대 배율, 유지증거금률). 표 밖이면 열 수 없다."""
        for hi, lev, mmr, *_ in tiers:
            if qty <= hi * (1 + 1e-9):
                return lev, mmr
        return 0.0, 1.0

    @staticmethod
    def tier_no(tiers, qty):
        return next((i for i, t in enumerate(tiers, 1) if qty <= t[0] * (1 + 1e-9)), len(tiers))

    def upnl(self, venue, marks):
        return sum(p["qty"] * (marks.get(k, p["entry"]) - p["entry"]) for k, p in self.s["pos"].items() if p["venue"] == venue)

    def swap(self, now, q, side, qty, signal, reason, tiers=None, lev=None, marks=None, tiers_ms=None, reduce_only=False, limit=None, step=0.0,
             partial=True, note=None, own=None):
        """무기한 선물 체결. 여는 거래는 거래소 한도와 개시증거금을, 닫는 거래는 보유 수량을 넘지 못한다 (3-3).

        tiers: 시세를 준 거래소의 공식 구간표. 유지증거금과 청산은 이것만 쓴다 (2-2).  own: 우리 봇이 스스로 더 낮춘 배율 한도 [[상한 수량, 배율, 유지증거금률, 근거]]. 진입 크기에만 건다."""
        v, key = q["venue"], f"{q['venue']}|{q['symbol']}"; sgn = 1 if side == "buy" else -1; p = self.s["pos"].get(key)
        fee_r, ex_r = self.cfg["fees"][v]["swap"], self.cfg["extra_cost"]; have = p["qty"] if p else 0.0
        self.usable(q, now, signal, not reduce_only); self.newest(q, side)
        if reduce_only:
            if not p or have * sgn >= 0:
                raise Reject("줄일 포지션이 없음")
            qty = min(qty, abs(have))
        elif have * sgn < 0:
            raise Reject("반대 포지션을 먼저 닫아야 함")
        elif not tiers or not tiers_ms or not lev:
            raise Reject("거래소 배율 한도를 확인하지 못함")
        elif now - tiers_ms > 5 * 60_000:
            raise Reject("배율 한도를 확인한 지 5분이 넘음")
        if p and p["source"] != q["source"]:
            raise Reject("진입할 때와 다른 거래소 시세")                 # 2-2: 진입부터 청산까지 한 거래소 시세만
        if p and p.get("source_symbol", q["source_symbol"]) != q["source_symbol"]:
            raise Reject(f"진입할 때와 다른 상품의 시세: {p['source_symbol']} 포지션에 {q['source_symbol']} 호가")

        def f():
            got, px, taken = self.walk(q, side, qty, limit, step)
            if not got or (not partial and got < qty * (1 - 1e-9)):
                raise Reject("호가 물량 부족")
            if reduce_only and abs(have) - got > max(EPS, step * 1e-6):      # 1-4: 일부만 닫는 체결이 지갑을 0 아래로 내리면, 0이 되는 데까지만 닫는다. 남은 것은 표시가격 청산 점검이 맡는다
                loss = lambda n, x: n * (sgn * (x - p["entry"]) + x * (fee_r + ex_r))
                if loss(got, px) > self.bal(v, "USDT"):
                    room, n = self.bal(v, "USDT"), 0.0
                    for x, _, z in taken:
                        one = loss(1, x); z = z if one <= 0 else min(z, max(0.0, room) / one); n += z; room -= loss(z, x)
                    got, px, taken = self.walk(q, side, int(n / step + 1e-9) * step if step else n * (1 - 1e-12), limit, step) if n > EPS and (not step or n >= step) else (0.0, None, [])
                    if not got:
                        raise Reject("지갑이 0 아래로 내려가는 체결이라 하지 않음. 강제청산 점검 대상")
            cash = got * px; fee, extra = cash * fee_r, cash * ex_r; more = {}; realized = None
            if reduce_only:
                realized = -sgn * got * (px - p["entry"]); wallet = self.bal(v, "USDT") + realized - fee - extra
                np = have + sgn * got
                if abs(np) <= max(EPS, step * 1e-6):
                    del self.s["pos"][key]; np = 0.0
                else:
                    p["qty"] = np
                if wallet < 0:                                      # 모두 닫고도 모자라면 0에서 멈추고, 모자란 만큼은 거래소 보호기금 몫으로 적는다
                    more["shortfall_usdt"] = -wallet; wallet = 0.0
                self.s["bal"].setdefault(v, {})["USDT"] = wallet
            else:
                np = have + sgn * got; top, _ = self.tier(tiers, abs(np)); cap = self.cfg.get("common_leverage_cap")
                top = min(top, cap) if cap else top
                if lev > top + 1e-9:
                    raise Reject(f"{lev:g}배는 이 크기의 거래소 한도 {top:g}배를 넘음")
                if own and lev > self.tier(own, abs(np))[0] + 1e-9:
                    raise Reject(f"{lev:g}배는 자체 배율 제한 {self.tier(own, abs(np))[0]:g}배를 넘음")
                self._add(v, "USDT", -(fee + extra))
                self.s["pos"][key] = dict(p or {}, venue=v, symbol=q["symbol"], qty=np, entry=((p["entry"] * have if p else 0.0) + px * sgn * got) / np,
                                          lev=lev, tiers=tiers, tiers_ms=tiers_ms, source=q["source"], source_symbol=q["source_symbol"], opened=p["opened"] if p else now)
                mk = dict(marks or {}); mk[key] = q["bids"][0][0] if np > 0 else q["asks"][0][0]      # 지금 되팔 수 있는 값으로 본다
                equity = self.bal(v, "USDT") + self.upnl(v, mk)
                need = sum(abs(x["qty"]) * mk.get(k, x["entry"]) / x["lev"] for k, x in self.s["pos"].items() if x["venue"] == v)
                if need > equity * (1 + 1e-9):
                    raise Reject(f"개시증거금 부족: {need:.2f} USDT 필요, {equity:.2f} 있음")
                more = dict(leverage=lev, exchange_max_leverage=top, limit_checked_kst=iso(tiers_ms), initial_margin_usdt=round(need, 4))
                mine = next((t for t in own or [] if abs(np) <= t[0] * (1 + 1e-9)), None)
                if mine:
                    more.update(own_max_leverage=mine[1], limit_sources=mine[3])
            left = self.s["pos"].get(key)                          # 체결 뒤 남은 포지션의 유지증거금과 청산가 (3-3)
            if left:
                rate = self.tier(left["tiers"], abs(left["qty"]))[1]; at = (marks or {}).get(key, px)
                more.update(position_tier=self.tier_no(left["tiers"], abs(left["qty"])), maintenance_margin_rate=rate, maintenance_margin_source=f"{q['source']} 공식 구간표", maintenance_margin_usdt=round(abs(left["qty"]) * at * rate, 6), liquidation_price=self.liquidation_price(key))
            else:
                more.update(liquidation_price=None)
            self._use(q, side, taken)
            return self._line(now, "swap", venue=v, symbol=q["symbol"], side=side, reduce_only=reduce_only, qty=got, price=px, fee=fee, extra_cost=extra, contract_multiplier=q["mult"],
                              realized_usdt=realized, signal_ms=signal, reason=reason, quote=self._q(q), levels=taken, **more, **(note or {}))
        return self._atomic(f)

    def funding(self, now, key, qty, mark, rate, when, source=None, proof=None):
        """펀딩비 (3-3). 요율이 +면 롱이 낸다. 같은 거래소·계약·정산시각은 한 번만 계산한다. 지갑이 모자라면 0까지만 내려가고, 못 낸 만큼을 적은 뒤 청산 점검이 뒤따른다."""
        v = key.split("|")[0]; once = f"{source or v}|{key}|{when}"; paid = self.s.setdefault("funded", [])
        if once in paid:
            return None
        pay = qty * mark * rate; w = self.bal(v, "USDT") - pay; paid.append(once); del paid[:-400]
        self.s["bal"].setdefault(v, {})["USDT"] = max(0.0, w)
        return self._line(now, "funding", venue=v, symbol=key.split("|")[1], qty=qty, mark=mark, rate=rate, funding_time_kst=iso(when), paid_usdt=pay, source=source or v,
                          **(dict(unpaid_usdt=-w) if w < 0 else {}), **(dict(proof=proof) if proof else {}))

    def liq_fee(self, venue):
        """강제청산 수수료율: 시세를 준 거래소(OKX)의 시장가 요율. 바이낸스 매매수수료와 따로 둔다 (2-2)."""
        return self.cfg.get("liquidation", {}).get("fee", self.cfg["fees"][venue]["swap"])

    def maintenance(self, venue, marks):
        """유지증거금 + 청산 수수료. 지갑과 미실현손익의 합이 이 값 이하가 되면 청산이 시작된다."""
        fee = self.liq_fee(venue); m = 0.0
        for k, p in self.s["pos"].items():
            if p["venue"] == venue:
                n = abs(p["qty"]) * marks.get(k, p["entry"]); m += n * (self.tier(p["tiers"], abs(p["qty"]))[1] + fee)
        return m

    def liquidation_price(self, key):
        """이 포지션 하나만 있을 때 강제청산이 시작되는 표시가격."""
        p = self.s["pos"][key]; q = p["qty"]; r = self.tier(p["tiers"], abs(q))[1] + self.liq_fee(p["venue"])
        x = (q * p["entry"] - self.bal(p["venue"], "USDT")) / (q - r * abs(q))
        return max(0.0, x)

    def liquidate_if_needed(self, now, venue, marks, basis):
        """OKX 교차 증거금 강제청산 (3-3). 조건과 단계는 OKX 안내 'Forced liquidation FAQ'를 따른다.

        조건   지갑 + 미실현손익 <= 유지증거금 + 청산 수수료. 가격은 표시가격만 본다.
        단계   구간이 3 이상이면 두 구간 아래의 상한까지만 표시가격으로 넘기고 다시 잰다. 1·2구간이면 남은 것을 모두 넘긴다.
        비용   청산 수수료(시장가 요율) + 정산비(청산이 시작된 구간의 유지증거금). 둘 다 넘긴 수량에만.
        결과   모두 넘기고도 모자라면 보호기금이 메워 지갑은 0이 된다. 음수로 남지 않는다.
        단계마다 장부 줄을 하나씩 남기고 마지막 줄을 돌려준다."""
        row, start, S = None, {}, self.s; mine = lambda: [k for k, p in S["pos"].items() if p["venue"] == venue]
        while mine():
            eq, mm, w0 = self.bal(venue, "USDT") + self.upnl(venue, marks), self.maintenance(venue, marks), self.bal(venue, "USDT")
            if eq > mm:
                break
            sum3, closed, price = [0.0, 0.0, 0.0], {}, {}

            def take(k, cut):
                p = S["pos"][k]; n = abs(p["qty"]); d = 1 if p["qty"] > 0 else -1; x = price[k] = marks.get(k, p["entry"]); rate = start.setdefault(k, self.tier(p["tiers"], n)[1])
                for i, y in enumerate((d * cut * (x - p["entry"]), cut * x * self.liq_fee(venue), cut * x * rate)):
                    sum3[i] += y
                closed[k] = closed.get(k, 0.0) + d * cut
                if n - cut <= EPS:
                    del S["pos"][k]
                else:
                    p["qty"] = d * (n - cut)
            k = max(mine(), key=lambda k: self.tier_no(S["pos"][k]["tiers"], abs(S["pos"][k]["qty"])))      # 여럿이면 구간이 높은 것부터
            p = S["pos"][k]; t = self.tier_no(p["tiers"], abs(p["qty"])); part = t > 2; take(k, abs(p["qty"]) - p["tiers"][t - 3][0] if part else abs(p["qty"]))
            left = lambda: w0 + sum3[0] - sum3[1] - sum3[2]
            if left() < 0 and mine():                              # 지갑이 0 아래로 내려가면(1-4) 남은 포지션도 모두 넘긴다. 한 종목만 들고 있으면 이미 파산한 경우다
                part = False
                for y in mine():
                    take(y, abs(S["pos"][y]["qty"]))
            w = left(); S["bal"].setdefault(venue, {})["USDT"] = max(0.0, w); S["wiped"] = S["wiped"] or not mine()
            row = self._line(now, "liquidation", venue=venue, stage="부분청산" if part else "전량청산", symbol=k.split("|")[1], tier=t, tier_after=self.tier_no(S["pos"][k]["tiers"], abs(S["pos"][k]["qty"])) if k in S["pos"] else None,
                             closed=closed, marks=price, equity_usdt=eq, maintenance_usdt=mm, realized_usdt=sum3[0], liquidation_fee=sum3[1], clearance_fee=sum3[2], clearance_rate=start[k],
                             security_fund_usdt=max(0.0, -w), lost_usdt=w0 - max(0.0, w), wallet_after=max(0.0, w), basis=basis)
        return row

    # ------------------------------------------------------------ 차익거래 (2-4)
    def pair(self, now, q1, q2, first, second):
        """양쪽을 함께 체결한다. 받은 시각 차이가 2초를 넘으면 거절. 덜 채워진 쪽만큼 남은 물량을 돌려준다(다음 실제 호가로 정리해야 함)."""
        if abs(q1["recv"] - q2["recv"]) > self.cfg["pair_gap_ms"]:
            raise Reject("양쪽 호가 시각 차이가 2초를 넘음")
        done = []
        for f in (first, second):
            try:
                done.append(f()["qty"])
            except Reject as e:
                done.append(0.0); self._line(now, "leg_failed", reason=str(e))
        return done[0] - done[1]

    # ------------------------------------------------------------ 평가 (6-2)
    def value_krw(self, fx, quotes, spot_quotes=None):
        """지금 모두 팔았을 때 비용을 빼고 남는 원화. 전송 중인 돈은 한 번만 센다.

        포지션마다 닫는다고 본 평균가를 self.closes에 남겨, 장부와 환율만으로 다시 계산할 수 있게 한다.
        쓸 수 있는 10% 물량으로 다 닫을 수 있을 때만 금액을 낸다. 모자라면 남은 수량의 가격을 지어내지 않고 Short로 거절한다 (6-2). USDT는 공통 환율에서 업비트 매도 비용을 뺀다.
        """
        fx = fx or 0.0; out = 1 - self.cfg["fees"]["upbit"]["spot"] - self.cfg["extra_cost"]; krw = usdt = 0.0; by = {}; self.closes = {}
        def sell(q, side, n, what):
            got, px, _ = self.walk(q, side, n)
            if got < n * (1 - 1e-9):
                raise Short(f"{what} 잔량 부족: {n:.8g}개 가운데 {got:.8g}개만 닫을 수 있는 호가")
            return n * px
        hold = [(v, a, x) for v, b in self.s["bal"].items() for a, x in b.items()] + [("이동 중", t["asset"], t["amount"]) for t in self.s["transit"]]
        for v, a, x in hold:
            if a == "KRW":
                w = x
            elif a == "USDT":
                w = None; usdt += x; by[v] = by.get(v, 0.0) + x * fx * out
            elif x > EPS:
                q = (spot_quotes or {})[a]; w = sell(q, "sell", x, a) * (1 - self.cfg["fees"][q["venue"]]["spot"] - self.cfg["extra_cost"])
            else:
                w = 0.0
            if w is not None:
                krw += w; by[v] = by.get(v, 0.0) + w
        closes = {}
        for k, p in self.s["pos"].items():
            n = abs(p["qty"]); cash = sell(quotes[k], "sell" if p["qty"] > 0 else "buy", n, k); closes[k] = cash / n
            r = self.cfg["fees"][p["venue"]]["swap"] + self.cfg["extra_cost"]
            u = (1 if p["qty"] > 0 else -1) * (cash - n * p["entry"]) - cash * r
            usdt += u; by[p["venue"]] = by.get(p["venue"], 0.0) + u * fx * out
        self.closes = closes
        return max(0.0, krw + max(0.0, usdt) * fx * out), {k: round(x) for k, x in by.items()}
