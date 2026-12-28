"""매매 판단만 한다. 시세를 받거나 잔고를 바꾸지 않는다. 숫자는 settings.json의 strategy에 있고, 근거는 README에 있다."""
import math, statistics as st

STABLE = set("USDC FDUSD TUSD USDP DAI BUSD USDE USD1 PYUSD RLUSD USDS USDG XUSD BFUSD USDD EUR GBP TRY PAXG XAUT WBTC WETH STETH".split())
DEFAULT = dict(name="r2-v1", fast=24, slow=72, min_score=1.5, btc_filter=True, universe=20, min_volume=20_000_000,
               leverage=0.0, risk=0.65, stop_days=1.5, min_stop=0.01, max_stop=0.18, take_at=0.0, take_frac=0.5, trail_after=0.5, breakeven=0.003,
               reinvest_below=0.75, entry_band=0.001, exit_band=0.002, entry_seconds=90, max_refreshes=15)


def params(settings):
    return {**DEFAULT, **settings.get("strategy", {})}


def signal(rows, p):
    """닫힌 1시간봉들 -> (점수, 하루 변동성). 빠른 추세와 느린 추세의 방향이 다르면 0점."""
    c = [r[4] for r in rows][-(p["slow"] + 1):]
    if len(c) <= p["slow"]:
        return 0.0, None
    v = st.pstdev([math.log(b / a) for a, b in zip(c[-49:], c[-48:])])
    if v < 0.0005:
        return 0.0, None
    z = [math.log(c[-1] / c[-1 - n]) / (v * n ** .5) for n in (p["fast"], p["slow"])]
    return (0.5 * z[0] + 0.5 * z[1] if z[0] * z[1] > 0 else 0.0), v * 24 ** .5


def rank(hours, p):
    """{종목: 1시간봉} -> 조건을 넘은 (종목, 점수, 하루 변동성)을 강한 것부터, 그리고 비트코인 24시간 변화."""
    b = hours["BTC-USDT-SWAP"]; btc = math.log(b[-1][4] / b[-25][4]) if len(b) > 24 else 0.0; out = []
    for s, rows in hours.items():
        z, dv = signal(rows, p)
        if dv and abs(z) >= p["min_score"] and (not p["btc_filter"] or z * btc > 0):
            out.append((s, z, dv))
    return sorted(out, key=lambda x: -abs(x[1])), btc


def stop_width(dv, p):
    return min(p["max_stop"], max(p["min_stop"], dv * p["stop_days"]))


def leverage(stop, max_lev, p):
    """쓸 배율. 고정 배율이 있으면 그 값, 없으면 손절 한 번의 손실이 평가금액의 risk 비율이 되는 배율. 언제나 거래소 한도 안."""
    want = p["leverage"] or p["risk"] / (stop + 0.004)
    return math.floor(min(want, max_lev) * 100) / 100


def stop_line(t, p):
    """추적 손절선. t: side, best, stop, took, entry"""
    s = t["side"]; x = t["best"] * (1 - s * t["stop"] * (p["trail_after"] if t["took"] else 1.0))
    if t["took"]:
        fl = t["entry"] * (1 + s * p["breakeven"]); x = max(x, fl) if s > 0 else min(x, fl)
    return x


def take_line(t, p):
    return None if t["took"] or not p["take_at"] else t["entry"] * (1 + t["side"] * p["take_at"] * t["stop"])
