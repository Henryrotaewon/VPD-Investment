"""공통 시험 초안(cases.json)을 Claude의 계산기로 돌린다. 기대값의 식은 계산기와 관계없이 분수로 따로 계산한다. python3 common_test/run.py"""
import json, re, sys
from fractions import Fraction
from pathlib import Path
H = Path(__file__).parent; sys.path.insert(0, str(H.parent))
from core import Book, Reject, quote

SETTINGS = json.loads((H.parent / "settings.json").read_text(encoding="utf-8")); T = 1_800_000_000_000
CFG = dict(SETTINGS, common_leverage_cap=None); TIERS = [[1e9, 50.0, .01]]


def exact(text):
    """'5*(101-100)' 같은 식을 분수로 계산한다. 숫자와 + - * / 괄호만 받는다."""
    if not re.fullmatch(r"[\d.+\-*/() ]+", text): raise ValueError(text)
    return eval(re.sub(r"\d+(\.\d+)?", lambda m: f"Fraction('{m[0]}')", text), {"Fraction": Fraction, "__builtins__": {}})


def krw(b, fx):
    held = [(a, x) for v in b.s["bal"].values() for a, x in v.items()] + [(t["asset"], t["amount"]) for t in b.s["transit"]]
    return sum(x for a, x in held if a == "KRW") + fx * sum(x for a, x in held if a == "USDT")


def one(case, fx):
    """(어긋난 것, 원화 금액)"""
    b, bad = Book(CFG), []
    for v, x in case["시작"].items():
        for a, n in x.items(): b.deposit(T, v, a, float(n), "공통 시험")
    for i, e in enumerate(case["순서"], 1):
        t = T + e["분"] * 60_000; b.settle(t); got, row = None, None; side = {"매수": "buy", "매도": "sell"}.get(e.get("방향")); lv = lambda k: [tuple(map(float, x)) for x in e[k]]
        try:
            if e["일"] == "현물": row = b.spot(t, quote(e["거래소"], e["코인"], lv("매수호가"), lv("매도호가"), t, t, i), side, e["수량"], "KRW", t - 1, "공통 시험")
            elif e["일"] == "선물":
                row = b.swap(t, quote(e["거래소"], e["종목"], lv("매수호가"), lv("매도호가"), t, t, i), side, e["수량"], t - 1, "공통 시험", tiers=TIERS, tiers_ms=t, lev=e.get("배율"), reduce_only=e.get("닫기", False), step=e.get("주문 단위", 0.0))
            elif e["일"] == "전송": b.transfer(t, e["보냄"], e["받음"], "USDT", e["수량"], e["수수료"], e["걸리는 분"])
            elif e["일"] == "펀딩": k = f"{e['거래소']}|{e['종목']}"; b.funding(t, k, b.s["pos"][k]["qty"], e["표시가격"], e["요율"], t)
            elif e["일"] == "표시가격": got = "청산" if b.liquidate_if_needed(t, e["거래소"], {f"{e['거래소']}|{e['종목']}": e["값"]}, "공통 시험") else "유지"
            elif e["일"] == "평가" and abs(krw(b, fx) - exact(e["기대 원화"])) > 1: bad.append(f"{i}번째: 원화 {krw(b, fx):.2f}")
            got = got or "체결"
        except Reject: got = "거절"
        if "기대" in e and got != e["기대"]: bad.append(f"{i}번째: {got}, 기대는 {e['기대']}")
        if row and "기대 수량" in e and abs(row["qty"] - e["기대 수량"]) > 1e-9: bad.append(f"{i}번째: 수량 {row['qty']}")
        if row and "기대 청산가" in e and abs(row["liquidation_price"] - exact(e["기대 청산가"])) > 1e-6: bad.append(f"{i}번째: 청산가 {row['liquidation_price']}")
    for v, x in case["기대 잔고"].items():
        for a, text in x.items():
            if abs(b.bal(v, a) - exact(text)) * (1 if a == "KRW" else fx) > 1: bad.append(f"{v} {a} {b.bal(v, a)}, 기대는 {float(exact(text))}")
    if abs(krw(b, fx) - exact(case["기대 원화"])) > 1: bad.append(f"원화 {krw(b, fx):.2f}, 기대는 {float(exact(case['기대 원화'])):.2f}")
    return bad, krw(b, fx)


def main():
    d = json.loads((H / "cases.json").read_text(encoding="utf-8")); fail = 0
    for c in d["시험"]:
        bad, x = one(c, d["규칙"]["환율"]); fail += bool(bad); print("통과" if not bad else "실패", c["이름"], f"{x:,.2f}원 (기대 {float(exact(c['기대 원화'])):,.2f}원)", *bad)
    return fail


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
