"""본선 라운드 일정. 지금 돌릴 라운드를 고르고, 그 라운드의 시작·종료 시각만 담은 설정을 만든다. 잔고나 장부는 건드리지 않는다.

  python3 rounds.py --root DIR [--settings FILE]     지금 돌릴 라운드의 "원장폴더 시작까지_남은_초 종료까지_남은_초". 모두 끝났으면 none
"""
import argparse, json, time
from pathlib import Path

from core import ms


def one(cfg, r):
    """설정에서 라운드 하나만 쓰도록 좁힌다."""
    return dict(cfg, start_kst=r["start_kst"], end_kst=r["end_kst"], round=r)


def by_ledger(cfg, name):
    return next((r for r in cfg["rounds"] if r["ledger"] == name), None)


def status(folder):
    """원장이 없으면 None, 있으면 봇이 남긴 상태."""
    f = Path(folder) / "state.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))["bot"]["status"]
    return "broken" if (Path(folder) / "ledger.jsonl").exists() else None


def pick(cfg, root, now):
    """앞 라운드부터 본다. 끝나지 않은 원장은 종료 시각이 지났어도 마무리하지만, 다음 라운드가 시작할 시각이 되면 다음 라운드가 먼저다.
    원장 없이 지나간 라운드는 건너뛴다."""
    rs = cfg["rounds"]
    for r, nxt in zip(rs, rs[1:] + [None]):
        s = status(Path(root) / r["ledger"])
        if (s is None and now < ms(r["end_kst"])) or (s in ("running", "broken") and not (nxt and now >= ms(nxt["start_kst"]))):
            return r
    return None


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("--root", required=True); a.add_argument("--settings", default=str(Path(__file__).with_name("settings.json"))); a = a.parse_args()
    c = json.loads(Path(a.settings).read_text(encoding="utf-8")); now = int(time.time() * 1000); r = pick(c, a.root, now)
    left = lambda k: max(0, (ms(r[k]) - now + 999) // 1000)
    print(f"{r['ledger']} {left('start_kst')} {left('end_kst')}" if r else "none 0 0")
