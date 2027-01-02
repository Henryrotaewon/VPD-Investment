"""매매 판단만 한다. 시세를 받거나 잔고를 바꾸지 않는다. 숫자는 settings.json의 strategy에 있고, 근거는 README에 있다."""
import math, statistics as st

STABLE = set("USDC FDUSD TUSD USDP DAI BUSD USDE USD1 PYUSD RLUSD USDS USDG XUSD BFUSD USDD EUR GBP TRY PAXG XAUT WBTC WETH STETH".split())
DEFAULT = dict(name="r2-v1", fast=24, slow=72, min_score=1.5, btc_filter=True, universe=20, min_volume=20_000_000,
               leverage=0.0, risk=0.65, stop_days=1.5, min_stop=0.01, max_stop=0.18, take_at=0.0, take_frac=0.5, take_again=False, trail_after=0.5, breakeven=0.003,
               reinvest_below=0.75, entry_band=0.001, exit_band=0.002, entry_seconds=90, max_impact=0.005,
               ease_after_h=0, ease_score=0.0, free_after_h=0,                                                                        # 오래 현금이면 문턱 낮추기. 0이면 끔
               guard=None, guard_goal=1.02,                                                                                           # 지키는 2안. [[원금의 배수, 남은 시간], ...]. None이면 끔
               quick=False, quick_after_h=24, quick_size=0.5, quick_hold_min=15, quick_stop=3.0, quick_volume=3.0,                   # 예비용 초단타. quick 하나로 켜고 끔
               watch=False)                                                                                                           # 들고 있는 동안에도 매시 다른 코인의 점수를 기록. 매매에는 쓰지 않음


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
        if dv and z and abs(z) >= p["min_score"] and (not p["btc_filter"] or z * btc > 0):
            out.append((s, z, dv))
    return sorted(out, key=lambda x: -abs(x[1])), btc


def eased(p, idle_h):
    """현금으로 있은 시간에 맞춘 진입 조건. ease_after_h가 지나면 점수 문턱을 ease_score로, free_after_h가 지나면 비트코인 방향도 보지 않는다. 손절, 크기, 호가 조건은 그대로다."""
    q = dict(p)
    if p["ease_after_h"] and idle_h >= p["ease_after_h"]:
        q["min_score"] = min(p["min_score"], p["ease_score"])
    if p["free_after_h"] and idle_h >= p["free_after_h"]:
        q["btc_filter"] = False
    return q


def guarded(p, x, left_h):
    """지키는 2안을 쓸 자리인지. x는 평가금액을 원금으로 나눈 값, left_h는 라운드 끝까지 남은 시간. 표의 시간은 1안의 1,000만원 확률이 10%로 내려가는 시간이고 사이는 곧게 잇는다."""
    g = p["guard"]
    if not g:
        return False
    if x <= g[0][0] or x >= g[-1][0]:
        return left_h <= g[0 if x <= g[0][0] else -1][1]
    (a, s), (b, e) = next((u, w) for u, w in zip(g, g[1:]) if u[0] <= x <= w[0])
    return left_h <= s + (e - s) * (x - a) / (b - a)


def burst(rows, day_volume, p):
    """닫힌 5분봉들 -> 초단타 점수. 마지막 봉이 앞 2시간의 최고가 위나 최저가 아래에서 닫히고, 그 봉과 지난 1시간의 거래대금이 하루 평균의 quick_volume배를 넘으면 그 방향으로 1시간 배수, 아니면 0."""
    if len(rows) < 25 or not day_volume:
        return 0.0
    last, old = rows[-1], rows[-25:-1]; side = 1 if last[4] > max(r[2] for r in old) else -1 if last[4] < min(r[3] for r in old) else 0
    hour = sum(r[5] for r in rows[-12:]) / (day_volume / 24); k = p["quick_volume"]
    return side * min(hour, 20.0) if hour >= k and last[5] >= k * day_volume / 288 else 0.0


def stop_width(dv, p):
    return min(p["max_stop"], max(p["min_stop"], dv * p["stop_days"]))


def leverage(stop, max_lev, p):
    """쓸 배율. 고정 배율이 있으면 그 값, 없으면 손절 한 번의 손실이 평가금액의 risk 비율이 되는 배율. 언제나 거래소 한도 안."""
    want = p["leverage"] or p["risk"] / (stop + 0.004)
    return math.floor(min(want, max_lev) * 100) / 100


def stop_line(t, p):
    """추적 손절선. t: side, best, stop, took, entry"""
    if t.get("until"):                                           # 초단타는 따라가지 않는 손절
        return t["entry"] * (1 - t["side"] * t["stop"])
    s = t["side"]; x = t["best"] * (1 - s * t["stop"] * (p["trail_after"] if t["took"] else 1.0))
    if t["took"]:
        fl = t["entry"] * (1 + s * p["breakeven"]); x = max(x, fl) if s > 0 else min(x, fl)
    return x


def take_line(t, p):
    return None if t["took"] or t.get("until") or not p["take_at"] else t["entry"] * (1 + t["side"] * p["take_at"] * t["stop"])
