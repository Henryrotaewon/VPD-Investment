#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene — 1주일 모의투자 대결 엔진 (PAPER ONLY)

- 공개 시세 API만 사용한다 (Upbit KRW 현물 주력, Binance/Bithumb 공개 시세 참고).
- 실주문·계좌·인증키 호출은 코드 어디에도 없다.
- 전략: 24h 거래대금 상위 유니버스 + 5일 아래꼬리 압력(WPI5, BULLISH_WICK) + 거래대금 급증 + BTC 대비 상대강도(RS)
        + BTC 국면(레짐) 필터 + 동적 포지션 사이징(3~4슬롯) + 손절/수익보호/분할익절/트레일링
        + BTC 급락 시 현금 대피.
        v1.1.0: 낡은 VPD 스캔 자동 감가·재가중, Upbit/Bithumb/Binance 교차 상대강도 확인,
                정체 슬롯 보수적 로테이션(36h·±1.5%·점수 70+·격차 ≥15).
        v1.2.0: VPD 독립화(유니버스=24h 거래대금 상위 60, VPD 가중치 0%), 장중 1분봉 체결 정확도(전방 한정),
                로테이션 사각지대 수정(24h·−5%~+2% 밴드·후보 80+·격차 ≥8·회차당 최대 1건).
        v1.3.0: 멀티 베뉴 — OKX USDT 무기한선물 숏 슬리브(2x 격리 공식·펀딩비 실측 정산·강제청산 공식),
                장중 손절 1분봉 종가 확인(H7), 직전 5분 급등 추격 필터(H6), OKX 펀딩비·OI·스프레드 필터.
        v1.3.1: 로테이션 가드 — 슬롯이 정확히 가득 찼을 때(보유 = 최대 슬롯)만 교체한다. 국면 하향으로
                상한 초과 보유가 된 상태(len > max_pos)에서는 매도 후 교체 매수가 불가능하므로 로테이션을 발동하지
                않는다(강제 축소 없음 — 기존 손절·수익보호·트레일·시간손절만 작동).
        v1.3.2: 장중 1분봉 부분 익절 뒤 나머지 분봉 순회 — TP1/TP2 체결에서 멈추지 않고 같은 창의
                남은 분봉으로 고점·트레일링·손절·다음 목표를 계속 판정한다(현물·OKX perp 공통).
- 산출물(state.json, trades.jsonl, equity_curve.csv, briefing_latest.md)은 모두 원자적 쓰기.

사용법:
    python3 jene/engine.py               # 실제 1사이클 (상태 갱신·기록)
    python3 jene/engine.py --dry-run     # 상태를 저장하지 않고 결과만 출력
    python3 jene/engine.py --scan-only   # 후보 스캔 결과만 표로 출력 (원장 미수정)
    python3 jene/engine.py --state-dir /tmp/x   # 다른 폴더로 출력 (테스트용)
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

KST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "config.json"

EQUITY_HEADER = [
    "ts_kst", "equity_krw", "cash_krw", "invested_krw", "cum_return_pct",
    "drawdown_pct", "positions", "btc_price_krw", "btc_chg24_pct",
    "btc_chg3_pct", "btc_ma_gap_pct", "btc_regime", "note",
]


# --------------------------------------------------------------------------
# 시간 / 숫자 / 파일 유틸
# --------------------------------------------------------------------------
def now_kst() -> datetime:
    return datetime.now(KST)


def to_kst(dt: datetime | str) -> datetime:
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def iso_kst(dt: datetime) -> str:
    return to_kst(dt).isoformat(timespec="seconds")


def fmt_kst(dt: datetime | str) -> str:
    return to_kst(dt).strftime("%Y-%m-%d %H:%M KST")


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def won(x: float) -> str:
    return f"{round(x):,.0f}원"


def atomic_write_text(path: Path, text: str) -> None:
    """같은 디렉터리 임시파일 → fsync → os.replace (부분 기록으로 인한 손상 방지)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def append_jsonl(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def append_equity_row(path: Path, row: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists() and path.stat().st_size > 0
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=EQUITY_HEADER)
        if not exists:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in EQUITY_HEADER})
        f.flush()
        os.fsync(f.fileno())


# --------------------------------------------------------------------------
# HTTP (공개 시세 전용, 재시도 포함)
# --------------------------------------------------------------------------
class MarketData:
    def __init__(self, cfg: dict):
        if requests is None:
            raise RuntimeError("requests 모듈이 필요합니다: pip install requests")
        self.cfg = cfg
        ex = cfg["exchange"]
        self.upbit = ex["upbit_base_url"].rstrip("/")
        self.binance = ex["binance_data_base_url"].rstrip("/")
        self.bithumb = ex["bithumb_base_url"].rstrip("/")
        self.okx = ex.get("okx_base_url", "https://www.okx.com").rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "jene-paper-engine/1.0 (PAPER ONLY; public data)"})
        self.pace_s = 0.12          # Upbit 호출 간 최소 간격 (초당 ~8회 이하)
        self._last_call = 0.0

    def _get(self, url: str, params: dict | None = None, timeout: int = 15, retries: int = 4):
        last = None
        for i in range(retries):
            wait = self.pace_s - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                self._last_call = time.monotonic()
                r = self.s.get(url, params=params, timeout=timeout)
                if r.status_code == 429:
                    time.sleep(1.0 + i)
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(0.4 * (i + 1))
        raise RuntimeError(f"GET {url} 실패: {last}")

    # ---- Upbit ----
    def krw_markets(self) -> list[str]:
        rows = self._get(f"{self.upbit}/v1/market/all", {"isDetails": "false"})
        return [r["market"] for r in rows if str(r.get("market", "")).startswith("KRW-")]

    def tickers(self, markets: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(markets), 100):
            chunk = markets[i:i + 100]
            rows = self._get(f"{self.upbit}/v1/ticker", {"markets": ",".join(chunk)}, timeout=20)
            for r in rows:
                out[r["market"]] = r
        return out

    def daily_candles(self, market: str, count: int = 15) -> list[dict]:
        """Upbit 일봉: 최신(진행 중) 봉이 index 0. 여기서는 오래된 순으로 뒤집어 반환."""
        rows = self._get(f"{self.upbit}/v1/candles/days", {"market": market, "count": count})
        return list(reversed(rows))

    def minute_candles(self, market: str, count: int = 60, to: datetime | str | None = None) -> list[dict]:
        """Upbit 1분봉(v1.2.0 장중 체결용). 오래된 순으로 뒤집어 반환.

        `to`는 '이 시각 이전' 한도를 뜻한다. Upbit는 offset이 없는 `to`를 UTC로 해석하므로
        (예: '2026-12-26T09:51:00'을 UTC 09:51 = KST 18:51로 읽어 미래 봉이 아니라 과거 9시간 구간을 돌려줌),
        반드시 `+09:00` KST 오프셋을 붙여 보낸다.
        """
        params: dict[str, Any] = {"market": market, "count": int(count)}
        if to is not None:
            if isinstance(to, str):
                txt = to.strip()
                if not re.search(r"([+-]\d{2}:\d{2}|Z)$", txt):
                    txt = iso_kst(parse_kst(txt) or to_kst(txt))
                else:
                    txt = iso_kst(to_kst(txt))
                params["to"] = txt
            else:
                params["to"] = iso_kst(to_kst(to))
        rows = self._get(f"{self.upbit}/v1/candles/minutes/1", params)
        return list(reversed(rows))

    def orderbooks(self, markets: list[str]) -> dict[str, dict]:
        if not markets:
            return {}
        rows = self._get(f"{self.upbit}/v1/orderbook", {"markets": ",".join(markets)}, timeout=15)
        return {r["market"]: r for r in rows}

    # ---- 참고용 (실패해도 전체 실행은 계속) ----
    def binance_ref(self) -> dict | None:
        try:
            k = self._get(f"{self.binance}/api/v3/klines",
                          {"symbol": "BTCUSDT", "interval": "1d", "limit": 3}, timeout=10, retries=2)
            t = self._get(f"{self.binance}/api/v3/ticker/24hr", {"symbol": "BTCUSDT"}, timeout=10, retries=2)
            last = float(k[-1][4])
            prev = float(k[-2][4])
            return {
                "source": "data-api.binance.vision",
                "btc_usdt": float(t["lastPrice"]),
                "btc_chg24_pct": round(float(t["priceChangePercent"]), 2),
                "btc_prev_close_usdt": prev,
                "kline_last_close": last,
            }
        except Exception:  # noqa: BLE001
            return None

    def bithumb_ref(self) -> dict | None:
        try:
            d = self._get(f"{self.bithumb}/public/ticker/BTC_KRW", timeout=10, retries=2)
            data = d.get("data", {})
            return {
                "source": "api.bithumb.com",
                "btc_krw": float(data.get("closing_price", 0) or 0),
                "btc_chg24_pct": round(float(data.get("fluctate_rate_24H", 0) or 0), 2),
            }
        except Exception:  # noqa: BLE001
            return None

    # ---- 다중 거래소 24h 맵 (v1.1.0 상대강도 교차 확인용, 실패해도 실행 계속) ----
    def _excluded_coins(self) -> set[str]:
        return {str(c).upper() for c in self.cfg.get("universe", {}).get("exclude_coins", [])}

    def binance_24h_map(self) -> dict | None:
        """Binance USDT 마켓 전 종목 24h 변동률 (base → {chg24_pct,last}). 스테이블코인·제외코인 제외."""
        try:
            rows = self._get(f"{self.binance}/api/v3/ticker/24hr", timeout=30, retries=2)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(rows, list):
            return None
        excl = self._excluded_coins()
        out: dict[str, dict] = {}
        for r in rows:
            sym = str(r.get("symbol", ""))
            if not sym.endswith("USDT"):
                continue
            base = sym[:-4].upper()
            if not base or base in excl or is_stable(self.cfg, base):
                continue
            try:
                out[base] = {"chg24_pct": round(float(r["priceChangePercent"]), 2),
                             "last": float(r["lastPrice"])}
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def bithumb_24h_map(self) -> dict | None:
        """Bithumb 원화 마켓 전 종목 24h 변동률 (coin → {chg24_pct,last}). 스테이블코인·제외코인·BTC 제외."""
        try:
            d = self._get(f"{self.bithumb}/public/ticker/ALL_KRW", timeout=20, retries=2)
        except Exception:  # noqa: BLE001
            return None
        data = (d or {}).get("data")
        if not isinstance(data, dict):
            return None
        excl = self._excluded_coins()
        out: dict[str, dict] = {}
        for coin, r in data.items():
            cu = str(coin).upper()
            if cu == "BTC" or cu in excl or is_stable(self.cfg, cu):
                continue
            try:
                out[cu] = {"chg24_pct": round(float(r.get("fluctate_rate_24H", 0) or 0), 2),
                           "last": float(r.get("closing_price", 0) or 0)}
            except (AttributeError, TypeError, ValueError):
                continue
        return out

    # ---- v1.3.0: OKX 공개 API (USDT 무기한선물 숏 슬리브·파생 지표) ----
    def _okx(self, path: str, params: dict | None = None, timeout: int = 15, retries: int = 2):
        d = self._get(f"{self.okx}{path}", params, timeout=timeout, retries=retries)
        if str((d or {}).get("code", "0")) != "0":
            raise RuntimeError(f"OKX {path} code={(d or {}).get('code')} msg={(d or {}).get('msg')}")
        return (d or {}).get("data") or []

    def okx_swaps(self) -> dict | None:
        """OKX USDT 무기한선물 instruments: base coin → 계약 사양(inst_id·ct_val·lot_sz·min_sz·max_lever)."""
        try:
            rows = self._okx("/api/v5/public/instruments", {"instType": "SWAP"}, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        out: dict[str, dict] = {}
        for x in rows:
            inst = str(x.get("instId", ""))
            if not inst.endswith("-USDT-SWAP") or x.get("state") != "live" or x.get("settleCcy") != "USDT":
                continue
            try:
                ct_val = float(x.get("ctVal") or 0)
                if ct_val <= 0:
                    continue
                out[inst.split("-")[0].upper()] = {
                    "inst_id": inst, "ct_val": ct_val, "lot_sz": float(x.get("lotSz") or 0),
                    "min_sz": float(x.get("minSz") or 0), "tick_sz": float(x.get("tickSz") or 0),
                    "max_lever": float(x.get("lever") or 0),
                }
            except (TypeError, ValueError):
                continue
        return out

    def okx_swap_tickers(self) -> dict | None:
        """OKX USDT 무기한선물 전종목 티커: instId → {last, ask, bid, vol_ccy24h, ts}."""
        try:
            rows = self._okx("/api/v5/market/tickers", {"instType": "SWAP"}, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        out: dict[str, dict] = {}
        for x in rows:
            try:
                out[str(x["instId"])] = {
                    "last": float(x["last"]), "ask": float(x.get("askPx") or 0),
                    "bid": float(x.get("bidPx") or 0), "vol_ccy24h": float(x.get("volCcy24h") or 0),
                    "ts": int(x.get("ts") or 0),
                }
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def okx_open_interest(self) -> dict | None:
        """OKX SWAP 전종목 미결제약정: instId → {oi_usd, oi}."""
        try:
            rows = self._okx("/api/v5/public/open-interest", {"instType": "SWAP"}, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        out: dict[str, dict] = {}
        for x in rows:
            try:
                out[str(x["instId"])] = {"oi_usd": float(x.get("oiUsd") or 0), "oi": float(x.get("oi") or 0)}
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def okx_funding_rate(self, inst_id: str) -> dict | None:
        """OKX 현재 펀딩비(공개): {funding_rate_pct, funding_time_ms}."""
        try:
            rows = self._okx("/api/v5/public/funding-rate", {"instId": inst_id}, timeout=10)
        except Exception:  # noqa: BLE001
            return None
        if not rows:
            return None
        x = rows[0]
        try:
            return {"funding_rate_pct": float(x["fundingRate"]) * 100.0,
                    "funding_time_ms": int(x.get("fundingTime") or 0)}
        except (KeyError, TypeError, ValueError):
            return None

    def okx_funding_history(self, inst_id: str, limit: int = 100) -> list | None:
        """OKX 펀딩비 정산 이력(공개): [{fundingTime(ms), realizedRate, fundingRate}, ...]."""
        try:
            rows = self._okx("/api/v5/public/funding-rate-history", {"instId": inst_id, "limit": str(limit)}, timeout=15)
        except Exception:  # noqa: BLE001
            return None
        return rows if isinstance(rows, list) else None

    def okx_mark_price(self, inst_id: str) -> float | None:
        try:
            rows = self._okx("/api/v5/public/mark-price", {"instType": "SWAP", "instId": inst_id}, timeout=10)
        except Exception:  # noqa: BLE001
            return None
        try:
            return float(rows[0]["markPx"]) if rows else None
        except (KeyError, TypeError, ValueError, IndexError):
            return None

    def okx_position_tiers(self, inst_family: str) -> list | None:
        """OKX 격리 포지션 구간표(공개): [{mmr, maxLever, maxSz, ...}] — tier 1 mmr을 강제청산 공식에 쓴다."""
        try:
            return self._okx("/api/v5/public/position-tiers",
                             {"instType": "SWAP", "tdMode": "isolated", "instFamily": inst_family}, timeout=10)
        except Exception:  # noqa: BLE001
            return None

    def okx_candles(self, inst_id: str, bar: str = "1m", limit: int = 300) -> list | None:
        """OKX 캔들(오래된 순): [{ts(ms), o, h, l, c, confirm}]. 최근 캔들 실패 시 history-candles로 폴백."""
        rows = None
        try:
            rows = self._okx("/api/v5/market/candles", {"instId": inst_id, "bar": bar, "limit": str(limit)}, timeout=15)
        except Exception:  # noqa: BLE001
            try:
                rows = self._okx("/api/v5/market/history-candles",
                                 {"instId": inst_id, "bar": bar, "limit": str(min(limit, 100))}, timeout=15)
            except Exception:  # noqa: BLE001
                return None
        out: list[dict] = []
        for r in rows or []:
            try:
                out.append({"ts": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]),
                            "c": float(r[4]), "confirm": str(r[8]) == "1"})
            except (IndexError, TypeError, ValueError):
                continue
        out.sort(key=lambda x: x["ts"])
        return out

    def usdt_krw(self) -> dict | None:
        """USDT/KRW 환율: Upbit KRW-USDT 체결가 + Bithumb USDT_KRW 종가 평균(공개). 실패한 쪽은 무시."""
        vals: dict[str, float] = {}
        try:
            rows = self._get(f"{self.upbit}/v1/ticker", {"markets": "KRW-USDT"}, timeout=10, retries=2)
            v = float(rows[0]["trade_price"])
            if v > 0:
                vals["upbit"] = v
        except Exception:  # noqa: BLE001
            pass
        try:
            d = self._get(f"{self.bithumb}/public/ticker/USDT_KRW", timeout=10, retries=2)
            v = float((d or {}).get("data", {}).get("closing_price") or 0)
            if v > 0:
                vals["bithumb"] = v
        except Exception:  # noqa: BLE001
            pass
        if not vals:
            return None
        return {"fx_krw": round(sum(vals.values()) / len(vals), 2), "sources": vals}


# --------------------------------------------------------------------------
# 지표 계산 (WPI5 정의는 repo scanner/wpi5_shadow.py 와 동일)
# --------------------------------------------------------------------------
def wick_metrics(candles_oldest_to_newest: list[dict]) -> dict:
    """완료 일봉 5개 기준 WPI5/VWPI5. wpi5 >= 20 → BULLISH_WICK, <= -20 → BEARISH_WICK."""
    lows, ups, vals = [], [], []
    for c in candles_oldest_to_newest:
        o = float(c["opening_price"])
        h = float(c["high_price"])
        l = float(c["low_price"])
        cl = float(c["trade_price"])
        rng = max(h - l, 0.0)
        if rng <= 0:
            lo = up = 0.0
        else:
            lo = max(min(o, cl) - l, 0.0) / rng
            up = max(h - max(o, cl), 0.0) / rng
        lows.append(lo)
        ups.append(up)
        vals.append(float(c.get("candle_acc_trade_price", 0.0) or 0.0))
    sl, su = sum(lows), sum(ups)
    den = sl + su
    wpi = 0.0 if den == 0 else (sl - su) / den * 100.0
    wl = sum(a * b for a, b in zip(lows, vals))
    wu = sum(a * b for a, b in zip(ups, vals))
    wden = wl + wu
    vwpi = 0.0 if wden == 0 else (wl - wu) / wden * 100.0
    status = "BULLISH_WICK" if wpi >= 20 else ("BEARISH_WICK" if wpi <= -20 else "NEUTRAL")
    return {
        "wpi5": round(wpi, 2),
        "vwpi5": round(vwpi, 2),
        "status": status,
        "lower_dominant_days": sum(1 for lo, up in zip(lows, ups) if lo > up),
        "upper_dominant_days": sum(1 for lo, up in zip(lows, ups) if up > lo),
    }


def score_candidate(c: dict, cfg: dict, weights: dict | None = None) -> tuple[float, dict]:
    """0~100 종합 점수. vpd / wick / volume / momentum / liquidity / rs 가중합.
    weights를 지정하면 해당 가중치(예: 낡은 VPD용 stale_weights)를 적용한다."""
    s = cfg["signal"]
    w = weights if weights is not None else s["weights"]
    vpd_n = clamp(c["vpd"] / 100.0, 0.0, 1.0)

    wick_n = clamp(c["wpi5"] / s["wick_full_score_at"], 0.0, 1.0)
    if c.get("vwpi5", 0.0) > 0:
        wick_n = min(1.0, wick_n + 0.10)

    vol_n = clamp((c["vol_ratio"] - 1.0) / (s["volume_full_ratio"] - 1.0), 0.0, 1.0)

    ch = c["chg24"]
    if 0 <= ch <= 20:
        mom_n = 0.60 + 0.40 * ch / 20.0
    elif -5 <= ch < 0:
        mom_n = 0.35
    elif 20 < ch <= s["max_chg24_pct"]:
        mom_n = 0.50
    else:
        mom_n = 0.10

    liq_n = clamp(math.log10(max(c["val24_krw"], 1.0) / s.get("min_daily_value_krw", 3e8)) / 2.0, 0.0, 1.0)
    # BTC 대비 상대강도(0~1). 호출자가 rs_score를 붙이지 않으면(레거시·테스트) 중립 0.5.
    rs_n = clamp(float(c.get("rs_score", 0.5)), 0.0, 1.0)

    parts = {"vpd": vpd_n, "wick": wick_n, "volume": vol_n, "momentum": mom_n,
             "liquidity": liq_n, "rs": rs_n}
    score = 100.0 * sum(float(w.get(k, 0.0)) * parts[k] for k in parts)
    return round(score, 1), {k: round(v, 3) for k, v in parts.items()}


def compute_btc_regime(cfg: dict, btc_price: float, btc_tick: dict, btc_completed: list[dict]) -> dict:
    """BTC 국면: BULL / NEUTRAL / BEAR / CRASH."""
    rc = cfg["btc_regime"]
    closes = [float(c["trade_price"]) for c in btc_completed[-rc["ma_days"]:]] + [btc_price]
    ma_days = rc["ma_days"]
    ma = sum(closes[-ma_days:]) / max(len(closes[-ma_days:]), 1)
    chg24 = float(btc_tick.get("signed_change_rate", 0.0)) * 100.0
    n = len(btc_completed)
    chg3 = (btc_price / float(btc_completed[-3]["trade_price"]) - 1.0) * 100.0 if n >= 3 else 0.0
    chg7 = (btc_price / float(btc_completed[-7]["trade_price"]) - 1.0) * 100.0 if n >= 7 else 0.0
    ma_gap = (btc_price / ma - 1.0) * 100.0 if ma > 0 else 0.0

    if chg24 <= rc["crash_chg24_pct"] or chg3 <= rc["crash_chg3_pct"]:
        regime = "CRASH"
    elif btc_price < ma and chg3 < rc["bear_chg3_pct"]:
        regime = "BEAR"
    elif btc_price < ma or chg3 < 0 or ma_gap < 1.0:
        regime = "NEUTRAL"
    else:
        regime = "BULL"
    return {
        "regime": regime, "btc_price_krw": btc_price, "chg24_pct": round(chg24, 2),
        "chg3_pct": round(chg3, 2), "chg7_pct": round(chg7, 2),
        "ma20_krw": round(ma, 2), "ma20_gap_pct": round(ma_gap, 2),
        "table": rc["table"][regime],
    }


# --------------------------------------------------------------------------
# v1.1.0: VPD 스캔 신선도 기반 자동 감가·재가중 + BTC 대비 상대강도(RS)
# --------------------------------------------------------------------------
def parse_kst(s: str | None) -> datetime | None:
    """'2026-12-25 07:24:14 KST' / ISO 문자열을 KST datetime으로. 실패하면 None."""
    if not s:
        return None
    txt = str(s).strip()
    for suf in (" KST", "KST"):
        if txt.endswith(suf):
            txt = txt[: -len(suf)].strip()
            break
    try:
        return to_kst(txt)
    except Exception:  # noqa: BLE001
        return None


def vpd_age_hours(asof_kst: str | None, now: datetime) -> float | None:
    """VPD 스캔 기준 시각과 현재 시각의 경과 시간(시간). 파싱 불가/없음이면 None."""
    asof = parse_kst(asof_kst)
    if asof is None:
        return None
    return max((to_kst(now) - asof).total_seconds() / 3600.0, 0.0)


def _normalize_weights(w: dict) -> dict:
    out = {str(k): round(float(v), 6) for k, v in w.items()}
    diff = round(1.0 - sum(out.values()), 6)
    if diff and out:
        k = max(out, key=lambda kk: out[kk])
        out[k] = round(out[k] + diff, 6)
    return out


def resolve_signal_weights(cfg: dict, vpd_asof_kst: str | None, now: datetime,
                          vpd_available: bool = True) -> dict:
    """이번 회차에 적용할 신호 가중치를 결정한다.
    - VPD 스캔 경과 < max_age_hours(18h): 기본(fresh) 가중치
    - 경과 >= max_age_hours: stale_weights로 VPD 가중치를 <=10%로 감가, 실시간 신호로 재분배
    - VPD 데이터 자체가 없음: VPD 0%로 두고 나머지 실시간 신호에 비례 재분배
    """
    s = cfg["signal"]
    fresh = {str(k): float(v) for k, v in s["weights"].items()}
    stale_cfg = s.get("stale_vpd", {}) or {}
    stale = {str(k): float(v) for k, v in (stale_cfg.get("stale_weights") or fresh).items()}
    max_age = float(stale_cfg.get("max_age_hours", 18.0))
    age = vpd_age_hours(vpd_asof_kst, now) if vpd_available else None

    if age is not None and age < max_age:
        return {"profile": "fresh", "vpd_stale": False, "vpd_age_hours": round(age, 2),
                "vpd_max_age_hours": max_age, "weights": _normalize_weights(fresh)}

    if age is None:
        w = {k: v for k, v in stale.items() if k != "vpd"}
        w = _normalize_weights(w)
        w["vpd"] = 0.0
        return {"profile": "vpd_unavailable", "vpd_stale": True, "vpd_age_hours": None,
                "vpd_max_age_hours": max_age, "weights": _normalize_weights(w)}

    return {"profile": "stale_vpd", "vpd_stale": True, "vpd_age_hours": round(age, 2),
            "vpd_max_age_hours": max_age, "weights": _normalize_weights(stale)}


def rs_score(rs_upbit_pp: float, venue_rs: dict | None, cfg: dict) -> tuple[float, int, int, float]:
    """BTC 대비 상대강도 점수(0~1) + 다중 거래소 확인 가점.
    rs_upbit_pp = alt 24h% − BTC 24h%(Upbit). floor_pp 이하면 0, full_pp 이상이면 1.
    Bithumb/Binance에도 상장돼 있으면 각 거래소의 (alt 24h% − BTC 24h%)로 확인:
    모두 플러스면 all 보너스, 일부만 플러스면 any 보너스. 음수(언더퍼폼)면 가점 없음.
    반환: (score, 확인 가능 거래소 수, 플러스 확인 수, 보너스)
    """
    rc = cfg["signal"].get("rs", {}) or {}
    floor_pp = float(rc.get("floor_pp", -5.0))
    full_pp = float(rc.get("full_pp", 20.0))
    base = clamp((float(rs_upbit_pp) - floor_pp) / max(full_pp - floor_pp, 1e-9), 0.0, 1.0)
    avail = [float(v) for v in (venue_rs or {}).values() if v is not None]
    confirms = sum(1 for v in avail if v > 0.0)
    bonus = 0.0
    if avail:
        if confirms == len(avail):
            bonus = float(rc.get("venue_confirm_all_bonus", 0.10))
        elif confirms >= 1:
            bonus = float(rc.get("venue_confirm_any_bonus", 0.05))
    return round(clamp(base + bonus, 0.0, 1.0), 3), len(avail), confirms, round(bonus, 3)


def btc_trend_alignment(btc_views: dict) -> bool | None:
    """여러 거래소의 BTC 24h 변동률 부호가 모두 같은지. 거래소가 2개 미만이면 None."""
    vals = [float(v) for v in (btc_views or {}).values() if v is not None]
    if len(vals) < 2:
        return None
    return len({v > 0 for v in vals}) == 1


# --------------------------------------------------------------------------
# 로컬 스캔 데이터(VPD) 읽기
# --------------------------------------------------------------------------
def resolve(cfg: dict, key: str) -> Path:
    p = Path(cfg["paths"][key])
    return p if p.is_absolute() else (BASE_DIR / p).resolve()


def load_vpd(cfg: dict) -> dict:
    """data/vpd_latest.json + data/vpd_all_latest.csv → 후보 사전."""
    out: dict[str, Any] = {"asof_kst": None, "rows": {}, "available": False}
    latest = resolve(cfg, "vpd_latest")
    all_csv = resolve(cfg, "vpd_all")
    try:
        j = json.loads(latest.read_text(encoding="utf-8"))
        out["asof_kst"] = j.get("asof_kst")
        out["available"] = True
        for x in j.get("top10", []) or []:
            m = x.get("market")
            if m:
                out["rows"].setdefault(m, {}).update({
                    "vpd": float(x.get("VPD", 0) or 0),
                    "top10": True,
                    "scan_wpi5": x.get("WPI5"),
                    "scan_wpi5_status": x.get("WPI5Status"),
                    "today_value_ratio": x.get("TodayValue/10"),
                })
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(all_csv, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                m = r.get("market")
                if not m:
                    continue
                try:
                    v = float(r.get("VPD") or 0)
                except ValueError:
                    v = 0.0
                row = out["rows"].setdefault(m, {})
                row.setdefault("vpd", v)
                row["coin"] = r.get("coin")
                row.setdefault("top10", False)
                row["scan_1d_pct"] = r.get("1D%")
                row["scan_vol3_10"] = r.get("Vol3/10")
                row["scan_max_ret"] = r.get("MaxPriceReturn%")
        out["available"] = out["available"] or bool(out["rows"])
    except Exception:  # noqa: BLE001
        pass
    return out


# --------------------------------------------------------------------------
# 후보 스캔
# --------------------------------------------------------------------------
def is_stable(cfg: dict, coin: str) -> bool:
    coin_u = coin.upper()
    stables = {s.upper() for s in cfg["stablecoins"]}
    if coin_u in stables:
        return True
    return any(coin_u.startswith(s) for s in ("USD", "EURC", "JPYC")) and coin_u not in ("USDJ",)


def build_candidates(md: MarketData, cfg: dict, tickers: dict[str, dict], vpd: dict,
                     as_of: datetime, btc_chg24: float | None = None,
                     venue_maps: dict | None = None,
                     weights: dict | None = None) -> list[dict]:
    """유니버스 → 일봉 지표 계산 → 점수/필터.
    - v1.2.0 (universe_mode="volume_top"): 24h 거래대금 상위 top_volume_n 종목. VPD≥55 게이트 없음(VPD는 표시·참고용).
    - 레거시(universe_mode 없음): 1) VPD≥vpd_min 2) 24h 거래대금 상위 top_volume_extra.
    v1.1.0: BTC 대비 상대강도(Upbit 실시간) + Bithumb/Binance 교차 확인 가점을 점수에 반영."""
    uni = cfg["universe"]
    sig = cfg["signal"]
    excluded = {c.upper() for c in uni.get("exclude_coins", [])}
    sig_weights = weights if weights is not None else sig["weights"]
    if btc_chg24 is None:
        bt = tickers.get("KRW-BTC")
        btc_chg24 = float(bt.get("signed_change_rate", 0.0)) * 100.0 if bt else 0.0
    venue_maps = venue_maps or {}
    bithumb_map = venue_maps.get("bithumb") or {}
    binance_map = venue_maps.get("binance") or {}
    btc_bh = (venue_maps.get("btc_chg24") or {}).get("bithumb")
    btc_bn = (venue_maps.get("btc_chg24") or {}).get("binance")

    mode = str(uni.get("universe_mode", "vpd_plus_volume") or "vpd_plus_volume")
    picked: dict[str, float] = {}
    order = sorted(tickers.values(), key=lambda t: -float(t.get("acc_trade_price_24h", 0) or 0))
    if mode == "volume_top":
        top_n = int(uni.get("top_volume_n", 60))
        for t in order:
            m = t["market"]
            if not m.startswith("KRW-") or is_stable(cfg, m[4:]) or m[4:].upper() in excluded:
                continue
            info = vpd["rows"].get(m) or {}
            picked[m] = float(info.get("vpd", 0) or 0)   # 표시·참고용
            if len(picked) >= top_n:
                break
        items = sorted(picked.items(), key=lambda kv: -float(tickers[kv[0]].get("acc_trade_price_24h", 0) or 0))
    else:
        for m, info in vpd["rows"].items():
            if m in tickers and m.startswith("KRW-") and not is_stable(cfg, m[4:]) and m[4:].upper() not in excluded:
                if float(info.get("vpd", 0) or 0) >= uni["vpd_min"]:
                    picked[m] = float(info.get("vpd", 0) or 0)
        extra = 0
        for t in order:
            m = t["market"]
            if m in picked:
                continue
            if not m.startswith("KRW-") or is_stable(cfg, m[4:]) or m[4:].upper() in excluded:
                continue
            picked[m] = 0.0
            extra += 1
            if extra >= uni["top_volume_extra"]:
                break
        items = sorted(picked.items(), key=lambda kv: (-kv[1], -float(tickers[kv[0]].get("acc_trade_price_24h", 0) or 0)))

    items = items[: uni["max_candle_candidates"]]

    rows: list[dict] = []
    for m, vpd_val in items:
        t = tickers[m]
        try:
            candles = md.daily_candles(m, 15)
        except Exception:  # noqa: BLE001
            continue
        completed = candles[:-1] if candles else []
        price = float(t["trade_price"])
        chg24 = float(t.get("signed_change_rate", 0.0)) * 100.0
        val24 = float(t.get("acc_trade_price_24h", 0.0) or 0.0)
        row: dict[str, Any] = {
            "market": m, "coin": m[4:], "vpd": round(vpd_val, 1), "price": price,
            "chg24": round(chg24, 2), "val24_krw": val24,
            "completed_days": len(completed), "rejects": [],
        }
        if len(completed) >= 3:
            row["chg3"] = round((price / float(completed[-3]["trade_price"]) - 1.0) * 100.0, 2)
        else:
            row["chg3"] = 0.0

        # BTC 대비 상대강도 (Upbit 실시간 24h% − BTC 24h%). 거래소 교차 확인은 아래에서 가점.
        row["rs_pct"] = round(chg24 - float(btc_chg24), 2)
        row["rs_score"], row["rs_venues_n"], row["rs_confirm_n"], row["rs_bonus"] = rs_score(row["rs_pct"], {}, cfg)
        row["rs_venues"] = {}

        if len(completed) >= 5:
            wm = wick_metrics(completed[-5:])
            row.update({"wpi5": wm["wpi5"], "vwpi5": wm["vwpi5"], "wick_status": wm["status"],
                        "lower_days": wm["lower_dominant_days"], "upper_days": wm["upper_dominant_days"]})
        else:
            row.update({"wpi5": 0.0, "vwpi5": 0.0, "wick_status": "NEUTRAL", "lower_days": 0, "upper_days": 0})

        if len(completed) >= 8:
            past = [float(c.get("candle_acc_trade_price", 0.0) or 0.0) for c in completed[-8:-1]]
            avg7 = sum(past) / len(past) if past else 0.0
        else:
            avg7 = 0.0
        row["vol_ratio"] = round(val24 / avg7, 2) if avg7 > 0 else 0.0

        # --- 하드 필터 ---
        if row["completed_days"] < uni["min_completed_days"]:
            row["rejects"].append("NEW_LISTING")
        if val24 < uni["min_daily_value_krw"]:
            row["rejects"].append("LOW_LIQUIDITY")
        if chg24 > sig["max_chg24_pct"]:
            row["rejects"].append("CHG24_HIGH")
        if chg24 < sig["min_chg24_pct"]:
            row["rejects"].append("CHG24_LOW")
        if row.get("chg3", 0.0) > sig["max_chg3_pct"]:
            row["rejects"].append("CHG3_HIGH")
        if row["wpi5"] < sig["min_wpi5"]:
            row["rejects"].append("WPI5_LOW")

        score, parts = score_candidate(row, cfg, sig_weights)
        row["score"] = score
        row["score_parts"] = parts
        rows.append(row)

    # --- 다중 거래소 RS 확인 + 스프레드 필터: 점수 상위 후보만 확인 ---
    check_n = int((sig.get("rs", {}) or {}).get("venue_check_top_n", 20))
    prelim = sorted([r for r in rows if not r["rejects"]], key=lambda r: -r["score"])[:max(14, check_n)]
    if prelim:
        try:
            obs = md.orderbooks([r["market"] for r in prelim])
        except Exception:  # noqa: BLE001
            obs = {}
        for r in prelim:
            # (B) Bithumb·Binance 24h 시세로 상대강도 교차 확인 → 확인 가점 반영 후 재점수
            coin_u = str(r.get("coin", "")).upper()
            v_rs: dict[str, float] = {}
            bh = bithumb_map.get(coin_u)
            if bh is not None and btc_bh is not None:
                v_rs["bithumb"] = round(float(bh["chg24_pct"]) - float(btc_bh), 2)
            bn = binance_map.get(coin_u) if binance_map else None
            if bn is not None and btc_bn is not None:
                v_rs["binance"] = round(float(bn["chg24_pct"]) - float(btc_bn), 2)
            r["rs_venues"] = v_rs
            r["rs_score"], r["rs_venues_n"], r["rs_confirm_n"], r["rs_bonus"] = rs_score(r["rs_pct"], v_rs, cfg)
            r["score"], r["score_parts"] = score_candidate(r, cfg, sig_weights)

            ob = obs.get(r["market"])
            if not ob or not ob.get("orderbook_units"):
                r["spread_pct"] = None
                continue
            u = ob["orderbook_units"][0]
            ask, bid = float(u["ask_price"]), float(u["bid_price"])
            mid = (ask + bid) / 2.0
            r["spread_pct"] = round((ask - bid) / mid * 100.0, 3) if mid > 0 else None
            r["ask1"] = ask
            r["bid1"] = bid
            if r["spread_pct"] is not None and r["spread_pct"] > uni["max_spread_pct"]:
                r["rejects"].append("SPREAD_WIDE")

    # --- v1.3.0 H6: 직전 5분 급등 추격 필터 — 통과 후보 상위 N건의 최근 1분봉 6개로 5분 상승률 측정 ---
    max_pre5 = sig.get("max_pre5m_chg_pct")
    if max_pre5 is not None:
        chase_n = int(sig.get("pre5m_check_top_n", 10))
        chase_cands = sorted([r for r in rows if not r["rejects"]], key=lambda r: -r["score"])[:max(1, chase_n)]
        for r in chase_cands:
            try:
                mins = md.minute_candles(r["market"], count=6)
            except Exception:  # noqa: BLE001
                r["pre5m_chg_pct"] = None
                continue
            closes = [float(c.get("trade_price", 0.0) or 0.0) for c in mins if c.get("trade_price")]
            if len(closes) < 6 or closes[0] <= 0:
                r["pre5m_chg_pct"] = None
                continue
            pre5 = (closes[-1] / closes[0] - 1.0) * 100.0
            r["pre5m_chg_pct"] = round(pre5, 2)
            if pre5 > float(max_pre5):
                r["rejects"].append("PRE5M_SPIKE")

    for r in rows:
        if not r["rejects"] and r["score"] < sig["min_entry_score"]:
            r["rejects"].append("SCORE_LOW")
        r["passed"] = len(r["rejects"]) == 0
    return rows


# --------------------------------------------------------------------------
# 상태(포트폴리오) 초기화 / 평가
# --------------------------------------------------------------------------
def new_state(cfg: dict, now: datetime) -> dict:
    comp = cfg["competition"]
    init = float(comp["initial_capital_krw"])
    return {
        "meta": {
            "agent": cfg["name"], "engine_version": cfg["version"], "mode": cfg.get("mode", "PAPER_ONLY"),
            "competition_start_kst": iso_kst(to_kst(comp["start_kst"])),
            "competition_end_kst": iso_kst(to_kst(comp["end_kst"])),
            "first_run_kst": iso_kst(now), "last_run_kst": None, "runs": 0,
            "initial_capital_krw": init, "target_equity_krw": float(comp["target_equity_krw"]),
            "status": "ACTIVE", "status_reason": None,
            "target_reached_at_kst": None, "eliminated_at_kst": None,
        },
        "cash_krw": init,
        "positions": [],
        "realized_pnl_krw": 0.0,
        "fees_paid_krw": 0.0,
        "slippage_paid_krw": 0.0,
        "peak_equity_krw": init,
        "mdd_pct": 0.0,
        "stats": {"closed_trades": 0, "wins": 0, "losses": 0, "win_rate_pct": None,
                  "gross_win_krw": 0.0, "gross_loss_krw": 0.0, "profit_factor": None},
        "cooldowns": {},
        "last_briefing": {},
        "signal_state": {},
        # v1.3.0: OKX USDT 무기한선물 숏 슬리브
        "perp_positions": [],
        "perp_realized_pnl_krw": 0.0,
        "perp_stats": {"closed_trades": 0, "wins": 0, "losses": 0},
        "perp_fx_krw": None,
        "perp_equity_krw": 0.0,
    }


def load_state(path: Path, cfg: dict, now: datetime) -> dict:
    if path.exists():
        st = json.loads(path.read_text(encoding="utf-8"))
        # 누락 키 보강 (버전 업그레이드 대비)
        base = new_state(cfg, now)
        for k, v in base.items():
            st.setdefault(k, v)
        for k, v in base["meta"].items():
            st["meta"].setdefault(k, v)
        for k, v in base["stats"].items():
            st["stats"].setdefault(k, v)
        return st
    return new_state(cfg, now)


def mark_equity(state: dict, tickers: dict[str, dict]) -> dict:
    """현재가로 평가. 반환: equity, invested, detail list."""
    invested = 0.0
    detail = []
    for p in state["positions"]:
        t = tickers.get(p["market"])
        price = float(t["trade_price"]) if t else float(p.get("last_price", p["entry_price"]))
        p["last_price"] = price
        value = p["qty"] * price
        invested += value
        detail.append({"market": p["market"], "qty": p["qty"], "price": price, "value_krw": value})
    equity = state["cash_krw"] + invested
    return {"equity_krw": equity, "invested_krw": invested, "detail": detail}


def update_risk_levels(p: dict, price: float, cfg: dict) -> None:
    """고점 갱신 + 수익보호/트레일링 손절선 상향."""
    rk = cfg["risk"]
    entry = p["entry_price"]
    p["peak_price"] = max(float(p.get("peak_price", entry)), price)
    gain = (price / entry - 1.0) * 100.0
    peak = p["peak_price"]

    if gain >= rk["profit_lock_trigger_pct"]:
        floor = entry * (1.0 + rk["profit_lock_floor_pct"] / 100.0)
        p["stop_price"] = max(float(p.get("stop_price", 0.0)), floor)

    if gain >= rk["trail_start_gain_pct"] and peak > entry:
        trail = rk["trail_pct"]
        if (peak / entry - 1.0) * 100.0 >= rk["trail_tight_gain_pct"]:
            trail = rk["trail_tight_pct"]
        p["stop_price"] = max(float(p.get("stop_price", 0.0)), peak * (1.0 - trail / 100.0))
    p["stop_price"] = round(float(p.get("stop_price", entry * (1 - rk["hard_stop_pct"] / 100.0))), 8)


def plan_exit(pos: dict, price: float, now: datetime, cfg: dict) -> tuple[float, str] | None:
    """보유 포지션의 청산 판단. (매도비율, 사유) 또는 None."""
    rk = cfg["risk"]
    entry = float(pos["entry_price"])
    gain = (price / entry - 1.0) * 100.0
    stop = float(pos.get("stop_price", entry * (1 - rk["hard_stop_pct"] / 100.0)))
    if price <= stop:
        hard = entry * (1 - rk["hard_stop_pct"] / 100.0) + 1e-9
        return (1.0, "HARD_STOP" if stop <= hard else "TRAIL_STOP")
    if not pos.get("tp1_done") and gain >= rk["tp1_pct"]:
        return (float(rk["tp1_sell_fraction"]), "TAKE_PROFIT_1")
    if not pos.get("tp2_done") and gain >= rk["tp2_pct"]:
        return (float(rk["tp2_sell_fraction"]), "TAKE_PROFIT_2")
    held_h = (to_kst(now) - to_kst(pos["opened_at_kst"])).total_seconds() / 3600.0
    if held_h >= rk["max_hold_hours"] and gain < rk["time_stop_min_gain_pct"]:
        return (1.0, "TIME_STOP")
    return None


# --------------------------------------------------------------------------
# v1.2.0: 장중 1분봉 체결 정확도 (전방 한정)
# --------------------------------------------------------------------------
def minute_ts(c: dict) -> datetime | None:
    """Upbit 분봉의 candle_date_time_kst → KST datetime. 없으면 None."""
    s = c.get("candle_date_time_kst")
    if not s:
        return None
    try:
        return to_kst(str(s))
    except Exception:  # noqa: BLE001
        return None


def select_intrabar_minutes(minutes: list[dict], since: datetime, now: datetime) -> list[tuple[datetime, dict]]:
    """since(직전 회차 시각, 배타) < 분봉 시각 <= now 인 1분봉만 시간순으로 반환. 미래·직전 회차 이전 분봉은 무시."""
    since = to_kst(since)
    now = to_kst(now)
    out: list[tuple[datetime, dict]] = []
    for c in minutes or []:
        ts = minute_ts(c)
        if ts is None:
            continue
        if since < ts <= now:
            out.append((ts, c))
    out.sort(key=lambda x: x[0])
    return out


def evaluate_intrabar(pos: dict, minutes: list[dict], since: datetime, now: datetime,
                      cfg: dict) -> dict | None:
    """보유 포지션의 1분봉을 시간순 순회해 고점·수익보호·트레일링을 갱신하고 손절/익절 트리거를 판정한다.
    - high로 peak_price·+8% 수익보호선(+2%)·트레일링 갱신 (update_risk_levels, pos를 직접 갱신)
    - low <= stop_price 인 첫 분에 손절: 분 시가가 stop 밑이면 시가(갭 체결), 아니면 stop 체결
    - high가 TP1/TP2 목표가 이상인 첫 분에 익절: 체결가 = max(목표가, 분 시가)
    - 같은 분에 손절과 익절이 함께 걸리면 손절을 먼저 적용(보수적).
    반환: 트리거 없으면 None; 있으면 {fraction, reason, price, trigger_kst, fill_basis, intrabar: True}.
    """
    rk = cfg["risk"]
    entry = float(pos["entry_price"])
    tp1_target = entry * (1.0 + float(rk["tp1_pct"]) / 100.0)
    tp2_target = entry * (1.0 + float(rk["tp2_pct"]) / 100.0)
    hard = entry * (1.0 - float(rk["hard_stop_pct"]) / 100.0) + 1e-9
    close_confirm = str((rk.get("intrabar") or {}).get("stop_confirm", "touch")) == "minute_close"

    for ts, c in select_intrabar_minutes(minutes, since, now):
        o = float(c["opening_price"])
        h = float(c["high_price"])
        low = float(c["low_price"])
        cl = float(c.get("trade_price", o))
        pre_stop = float(pos.get("stop_price", entry * (1.0 - float(rk["hard_stop_pct"]) / 100.0)))
        update_risk_levels(pos, h, cfg)   # 분봉 고가로 고점·수익보호·트레일링 갱신
        stop = float(pos.get("stop_price", pre_stop))
        if low <= stop:
            if close_confirm:
                # v1.3.0 H7: 1분봉 종가 확인 — 종가가 손절선 이하일 때만 그 종가에 체결(꼬리 털기 방지)
                if cl <= stop:
                    reason = "HARD_STOP" if stop <= hard else "TRAIL_STOP"
                    return {"fraction": 1.0, "reason": reason, "price": round(cl, 8),
                            "trigger_kst": iso_kst(ts), "fill_basis": "minute_close", "intrabar": True}
            else:
                # 분 시가가 직전 손절선 밑이면 시가(갭 체결), 아니면 손절선 체결
                if o < pre_stop:
                    price, basis = o, "minute_open_gap"
                else:
                    price, basis = stop, "stop_price"
                reason = "HARD_STOP" if stop <= hard else "TRAIL_STOP"
                return {"fraction": 1.0, "reason": reason, "price": round(price, 8),
                        "trigger_kst": iso_kst(ts), "fill_basis": basis, "intrabar": True}
        if not pos.get("tp1_done") and h >= tp1_target:
            price = max(tp1_target, o)
            basis = "minute_open_gap" if o > tp1_target else "tp1_target"
            return {"fraction": float(rk["tp1_sell_fraction"]), "reason": "TAKE_PROFIT_1",
                    "price": round(price, 8), "trigger_kst": iso_kst(ts), "fill_basis": basis, "intrabar": True}
        if not pos.get("tp2_done") and h >= tp2_target:
            price = max(tp2_target, o)
            basis = "minute_open_gap" if o > tp2_target else "tp2_target"
            return {"fraction": float(rk["tp2_sell_fraction"]), "reason": "TAKE_PROFIT_2",
                    "price": round(price, 8), "trigger_kst": iso_kst(ts), "fill_basis": basis, "intrabar": True}
    return None


def evaluate_intrabar_sequence(pos: dict, minutes: list[dict], since: datetime, now: datetime,
                               cfg: dict) -> list[dict]:
    """v1.3.2: 한 회차 1분봉 창을 부분 익절 뒤에도 끝까지 순회한다.

    v1.3.1까지는 evaluate_intrabar가 첫 트리거에서 바로 반환해, TP1(40%) 체결 뒤 같은 창의
    남은 분봉을 고점·트레일링·손절 판정에 쓰지 않았다(103회차 HOLO가 13:23 TP1 뒤 13:29
    고가 56.4를 놓쳐 peak 54.0·트레일 49.68에 머문 사례). 이제 TP1·TP2 같은 부분 익절 뒤에는
    그 트리거 분의 다음 분부터 남은 창을 다시 순회해 고점 갱신·트레일 손절·다음 목표를 계속
    판정한다(같은 분에 손절·익절이 겹치면 evaluate_intrabar가 손절을 먼저 적용하는 원칙은 그대로).
    pos의 tp1_done·tp2_done은 여기서 갱신한다. 반환: 시간순 트리거 목록(최대 3건).
    """
    out: list[dict] = []
    scan_since = since
    for _ in range(3):  # TP1 → TP2 → 손절(또는 TP2 → 손절) 최대 3건
        res = evaluate_intrabar(pos, minutes, scan_since, now, cfg)
        if not res:
            break
        out.append(res)
        if res["reason"] == "TAKE_PROFIT_1":
            pos["tp1_done"] = True
        elif res["reason"] == "TAKE_PROFIT_2":
            pos["tp2_done"] = True
        if res["reason"] in ("TAKE_PROFIT_1", "TAKE_PROFIT_2") and float(res["fraction"]) < 1.0:
            scan_since = to_kst(res["trigger_kst"])
            continue
        break
    return out


def _rotation_band(rc: dict) -> tuple[float, float]:
    """로테이션 수익률 밴드 (하한, 상한) %. v1.2.0은 band_low_pct/band_high_pct, 레거시는 ±band_pct."""
    if "band_low_pct" in rc or "band_high_pct" in rc:
        legacy = float(rc.get("band_pct", 1.5))
        return float(rc.get("band_low_pct", -legacy)), float(rc.get("band_high_pct", legacy))
    band = float(rc.get("band_pct", 1.5))
    return -band, band


def rotation_allowed(n_positions: int, max_pos: int) -> bool:
    """v1.3.1: 로테이션은 슬롯이 '정확히' 가득 찼을 때(len == max_pos)만 허용한다.

    - len == max_pos: 한 슬롯을 팔면 빈 슬롯이 생겨 대기 후보를 교체 매수할 수 있다(정상 로테이션).
    - len > max_pos: 국면 하향(BULL 4→NEUTRAL 3 등)으로 상한을 초과한 상태. 로테이션 매도를 하면
      매도 후에도 슬롯이 가득 차(len == max_pos) 교체 매수가 불가능해, '교체' 없이 손실만 확정하는
      강제 축소가 된다 — 국면 전환 시 기존 보유를 강제 청산하지 않는다는 원칙에 어긋나므로 차단한다.
    - len < max_pos: 여유 슬롯이 있어 일반 신규 진입 루프가 채우므로 로테이션 대상이 아니다.
    """
    return int(n_positions) == int(max_pos)


def plan_rotation(state: dict, passed: list[dict], tickers: dict[str, dict],
                  now: datetime, cfg: dict) -> list[tuple[dict, dict]]:
    """정체·패배 슬롯 로테이션(v1.2.0): (매도할 포지션, 교체 진입할 후보) 쌍 목록.
    - 보유 시간 >= min_hold_hours(24h) 이고 수익률이 band_low_pct(-5.0%)~band_high_pct(+2.0%) 밴드 안
      (레거시 설정: band_low_pct/band_high_pct가 없으면 ±band_pct)
    - 대기 후보(하드필터·점수 통과)가 min_candidate_score(80) 이상
    - 후보 점수 − 보유 진입점수 >= min_score_gap(8) (왕복 비용 0.30% 감안한 보수적 조건)
    - max_rotations_per_run(1) 건 상한 (없으면 무제한 — 레거시)
    호출자(run_cycle)가 슬롯이 가득 찼을 때만 호출한다."""
    rc = (cfg["risk"].get("rotation") or {})
    if not rc.get("enabled", False):
        return []
    band_low, band_high = _rotation_band(rc)
    min_hold = float(rc.get("min_hold_hours", 24.0))
    min_cand = float(rc.get("min_candidate_score", 80.0))
    min_gap = float(rc.get("min_score_gap", 8.0))
    max_per_run = rc.get("max_rotations_per_run")
    max_per_run = int(max_per_run) if max_per_run is not None else None
    held = {p["market"] for p in state["positions"]}
    cooldowns = state.get("cooldowns", {}) or {}
    cands = [c for c in passed
             if c["market"] not in held and c["market"] not in cooldowns
             and float(c.get("score", 0.0)) >= min_cand]
    if not cands:
        return []
    cands.sort(key=lambda c: -float(c.get("score", 0.0)))

    stagnant: list[tuple[dict, float]] = []
    for p in state["positions"]:
        t = tickers.get(p["market"])
        entry = float(p.get("entry_price", 0.0))
        if not t or entry <= 0:
            continue
        px = float(t["trade_price"])
        held_h = (to_kst(now) - to_kst(p["opened_at_kst"])).total_seconds() / 3600.0
        gain = (px / entry - 1.0) * 100.0
        if held_h >= min_hold and band_low <= gain <= band_high:
            stagnant.append((p, held_h))
    stagnant.sort(key=lambda x: (-x[1], float(x[0].get("score", 0.0))))

    out: list[tuple[dict, dict]] = []
    used: set[str] = set()
    for p, _held_h in stagnant:
        if max_per_run is not None and len(out) >= max_per_run:
            break
        for c in cands:
            if c["market"] in used:
                continue
            if float(c.get("score", 0.0)) - float(p.get("score", 0.0)) >= min_gap:
                used.add(c["market"])
                out.append((p, c))
                break
    return out


# --------------------------------------------------------------------------
# v1.3.0: OKX USDT 무기한선물 숏 슬리브 (PAPER ONLY · 공개 API만)
# --------------------------------------------------------------------------
def _perp_sign(side: str) -> float:
    """롱 +1 · 숏 −1."""
    return -1.0 if side == "short" else 1.0


def score_short_candidate(row: dict, cfg: dict, weights: dict | None = None) -> tuple[float, dict]:
    """숏 후보 약세 미러 점수(0~100): 윗꼬리 우위(WPI5 음수) + 거래대금 급증 + 약세 모멘텀 + 유동성 + BTC 대비 약세 RS."""
    sc = cfg["perp"]["short"]
    w = weights or sc.get("weights") or {}
    wpi = float(row.get("wpi5", 0.0) or 0.0)
    wick_n = clamp(-wpi / max(float(sc.get("wick_full_at", 50.0)), 1e-9), 0.0, 1.0)
    if float(row.get("vwpi5", 0.0) or 0.0) < 0:
        wick_n = min(1.0, wick_n + 0.10)
    vol_full = float(cfg["signal"].get("volume_full_ratio", 4.0)) or 4.0
    vol_n = clamp((float(row.get("vol_ratio", 0.0) or 0.0) - 1.0) / max(vol_full - 1.0, 1e-9), 0.0, 1.0)
    ch = float(row.get("chg24", 0.0) or 0.0)
    if -20.0 <= ch <= 0.0:
        mom_n = 0.60 + 0.40 * (-ch) / 20.0
    elif 0.0 < ch <= 5.0:
        mom_n = 0.35
    elif -35.0 <= ch < -20.0:
        mom_n = 0.50
    else:
        mom_n = 0.10
    min_val = float(cfg["signal"].get("min_daily_value_krw", 3e8)) or 3e8
    liq_n = clamp(math.log10(max(float(row.get("val24_krw", 0.0) or 0.0), 1.0) / min_val) / 2.0, 0.0, 1.0)
    rs = float(row.get("rs_pct", 0.0) or 0.0)
    rs_n = clamp((-rs - 5.0) / 15.0, 0.0, 1.0)
    parts = {"wick": wick_n, "volume": vol_n, "momentum": mom_n, "liquidity": liq_n, "rs": rs_n}
    score = 100.0 * sum(float(w.get(k, 0.0)) * parts[k] for k in parts)
    return round(score, 1), {k: round(v, 3) for k, v in parts.items()}


def build_short_candidates(md: MarketData, cfg: dict, scan_rows: list[dict], okx_swaps: dict,
                           okx_tickers: dict, okx_oi: dict) -> list[dict]:
    """현물 스캔 행에서 숏 후보를 고른다: 하드 필터 → OKX 스왑·유동성·스프레드 필터 → 약세 미러 점수순.
    (펀딩비 필터는 네트워크 조회가 필요해 run_cycle에서 적용한다.)"""
    sc = cfg["perp"].get("short") or {}
    if not sc.get("enabled", False):
        return []
    pk = cfg["perp"]
    uni = cfg["universe"]
    out: list[dict] = []
    for r in scan_rows:
        coin = str(r.get("coin", "")).upper()
        sw = (okx_swaps or {}).get(coin)
        if not sw:
            continue
        if int(r.get("completed_days", 0)) < int(uni["min_completed_days"]):
            continue
        if float(r.get("val24_krw", 0.0)) < float(uni["min_daily_value_krw"]):
            continue
        chg24 = float(r.get("chg24", 0.0))
        chg3 = float(r.get("chg3", 0.0))
        if chg24 > float(sc.get("max_chg24_pct", 2.0)) or chg24 < float(sc.get("min_chg24_pct", -20.0)):
            continue
        if chg3 > float(sc.get("max_chg3_pct", 5.0)) or chg3 < float(sc.get("min_chg3_pct", -35.0)):
            continue
        if float(r.get("wpi5", 0.0)) > float(sc.get("max_wpi5", -10.0)):
            continue
        if float(r.get("rs_pct", 0.0)) > float(sc.get("max_rs_pct", -2.0)):
            continue
        if float(r.get("vol_ratio", 0.0)) < float(sc.get("min_vol_ratio", 1.5)):
            continue
        inst = sw["inst_id"]
        tk = (okx_tickers or {}).get(inst)
        oi = (okx_oi or {}).get(inst)
        if not tk or not oi or tk["last"] <= 0 or tk["bid"] <= 0 or tk["ask"] <= 0:
            continue
        mid = (tk["ask"] + tk["bid"]) / 2.0
        spread = (tk["ask"] - tk["bid"]) / mid * 100.0 if mid > 0 else None
        if spread is None or spread > float(pk.get("max_spread_pct", 0.30)):
            continue
        if float(oi["oi_usd"]) < float(pk.get("min_oi_usd", 300000)):
            continue
        vol24_usd = float(tk["vol_ccy24h"]) * tk["last"]
        if vol24_usd < float(pk.get("min_swap_vol24_usd", 300000)):
            continue
        score, parts = score_short_candidate(r, cfg)
        if score < float(sc.get("min_score", 60.0)):
            continue
        c = dict(r)
        c.update({"side": "short", "score_short": score, "score_short_parts": parts, "okx_inst": inst,
                  "okx_ct_val": sw["ct_val"], "okx_lot_sz": sw["lot_sz"], "okx_min_sz": sw["min_sz"],
                  "okx_last": tk["last"], "okx_spread_pct": round(spread, 3),
                  "okx_oi_usd": float(oi["oi_usd"]), "okx_vol24_usd": vol24_usd})
        out.append(c)
    out.sort(key=lambda x: -x["score_short"])
    return out


def perp_liquidation_price(side: str, entry_px: float, size_coin: float, margin_usdt: float,
                           mmr: float, fee_rate: float) -> float:
    """OKX USDT 무기한선물 격리 추정 강제청산가 (OKX 공개 공식).
    Long : (M − F·n·P) / (F·n·(mmr + fee − 1)), Short: (M + F·n·P) / (F·n·(mmr + fee + 1)).
    F·n = size_coin(코인 수량), P = 평균 진입가, M = 격리 증거금."""
    fn = float(size_coin)
    if fn <= 0:
        return 0.0
    sign = 1.0 if side == "short" else -1.0
    den = fn * (mmr + fee_rate + sign)
    num = (margin_usdt + fn * entry_px) if side == "short" else (margin_usdt - fn * entry_px)
    return round(num / den, 10) if den else 0.0


def update_perp_risk(p: dict, px: float, cfg: dict) -> None:
    """perp 포지션 유리한 극단값(숏=저점, 롱=고점)과 수익보호·트레일링 손절선을 갱신.
    숏은 손절선이 위쪽(낮을수록 타이트), 롱은 아래쪽(높을수록 타이트)."""
    pk = cfg["perp"]
    side = p["side"]
    entry = float(p["entry_px_eff_usdt"])
    if entry <= 0 or px <= 0:
        return
    hs = float(pk["hard_stop_pct"]) / 100.0
    default_stop = entry * (1.0 + hs) if side == "short" else entry * (1.0 - hs)
    stop = float(p.get("stop_px_usdt") or default_stop)
    ex = float(p.get("extreme_px_usdt") or entry)
    if side == "short":
        p["extreme_px_usdt"] = min(ex, px)
        gain = (entry - px) / entry * 100.0
        peak_gain = (entry - float(p["extreme_px_usdt"])) / entry * 100.0
    else:
        p["extreme_px_usdt"] = max(ex, px)
        gain = (px / entry - 1.0) * 100.0
        peak_gain = (float(p["extreme_px_usdt"]) / entry - 1.0) * 100.0
    if gain >= float(pk.get("profit_lock_trigger_pct", 5.0)):
        fl = float(pk.get("profit_lock_floor_pct", 0.5)) / 100.0
        floor = entry * (1.0 - fl) if side == "short" else entry * (1.0 + fl)
        stop = min(stop, floor) if side == "short" else max(stop, floor)
    if peak_gain >= float(pk.get("trail_start_gain_pct", 8.0)):
        tr = float(pk.get("trail_pct", 3.0)) / 100.0
        tstop = float(p["extreme_px_usdt"]) * (1.0 + tr) if side == "short" else float(p["extreme_px_usdt"]) * (1.0 - tr)
        stop = min(stop, tstop) if side == "short" else max(stop, tstop)
    p["stop_px_usdt"] = round(stop, 10)


def plan_perp_exit(p: dict, px: float, now: datetime, cfg: dict) -> tuple[float, str] | None:
    """현재가(마크) 기준 perp 청산 판단: (비율, 사유) 또는 None. 숏은 가격 상승이 손실."""
    pk = cfg["perp"]
    side = p["side"]
    entry = float(p["entry_px_eff_usdt"])
    if entry <= 0 or px <= 0:
        return None
    gain = ((entry - px) / entry if side == "short" else (px / entry - 1.0)) * 100.0
    stop = float(p.get("stop_px_usdt") or 0.0)
    hs = float(pk["hard_stop_pct"]) / 100.0
    hard = entry * (1.0 + hs) if side == "short" else entry * (1.0 - hs)
    hit = (px >= stop) if side == "short" else (px <= stop)
    if stop > 0 and hit:
        at_hard = (stop >= hard - 1e-12) if side == "short" else (stop <= hard + 1e-12)
        return (1.0, "HARD_STOP" if at_hard else "TRAIL_STOP")
    if not p.get("tp1_done") and gain >= float(pk["tp1_pct"]):
        return (float(pk["tp1_sell_fraction"]), "TAKE_PROFIT_1")
    held_h = (to_kst(now) - to_kst(p["opened_at_kst"])).total_seconds() / 3600.0
    if held_h >= float(pk["max_hold_hours"]) and gain < float(pk["time_stop_min_gain_pct"]):
        return (1.0, "TIME_STOP")
    return None


def evaluate_perp_intrabar(p: dict, minutes: list[dict], since_ms: int, now_ms: int, cfg: dict) -> dict | None:
    """OKX 1분봉(확정 봉만) 시간순 순회 — 손절은 '1분봉 종가 확인'(꼬리 털기 방지).
    - 유리한 극단값(숏=저가, 롱=고가)으로 수익보호·트레일링 갱신
    - 강제청산가 터치 → LIQUIDATION (전량, liq_px 체결)
    - 종가가 손절선을 넘으면 그 종가에 손절 / 고가(저가)가 TP1 목표가에 닿으면 익절(max/min(목표가, 시가))
    - 같은 분에 손절·익절이 겹치면 손절 우선."""
    pk = cfg["perp"]
    side = p["side"]
    entry = float(p["entry_px_eff_usdt"])
    hs = float(pk["hard_stop_pct"]) / 100.0
    tp = float(pk["tp1_pct"]) / 100.0
    tp1_target = entry * (1.0 - tp) if side == "short" else entry * (1.0 + tp)
    hard = entry * (1.0 + hs) if side == "short" else entry * (1.0 - hs)
    liq = float(p.get("liq_px_usdt") or 0.0)
    for c in minutes:
        ts = int(c["ts"])
        if not (since_ms < ts <= now_ms) or not c.get("confirm", True):
            continue
        o, h, l, cl = float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"])
        update_perp_risk(p, l if side == "short" else h, cfg)
        stop = float(p.get("stop_px_usdt") or 0.0)
        if liq > 0 and ((side == "short" and h >= liq) or (side == "long" and l <= liq)):
            return {"fraction": 1.0, "reason": "LIQUIDATION", "price": round(liq, 10),
                    "trigger_ms": ts, "fill_basis": "liquidation_px", "intrabar": True}
        if stop > 0 and ((side == "short" and cl >= stop) or (side == "long" and cl <= stop)):
            at_hard = (stop >= hard - 1e-12) if side == "short" else (stop <= hard + 1e-12)
            return {"fraction": 1.0, "reason": "HARD_STOP" if at_hard else "TRAIL_STOP",
                    "price": round(cl, 10), "trigger_ms": ts, "fill_basis": "minute_close", "intrabar": True}
        if not p.get("tp1_done"):
            if side == "short" and l <= tp1_target:
                price = min(tp1_target, o)
                basis = "minute_open_gap" if o < tp1_target else "tp1_target"
                return {"fraction": float(pk["tp1_sell_fraction"]), "reason": "TAKE_PROFIT_1",
                        "price": round(price, 10), "trigger_ms": ts, "fill_basis": basis, "intrabar": True}
            if side == "long" and h >= tp1_target:
                price = max(tp1_target, o)
                basis = "minute_open_gap" if o > tp1_target else "tp1_target"
                return {"fraction": float(pk["tp1_sell_fraction"]), "reason": "TAKE_PROFIT_1",
                        "price": round(price, 10), "trigger_ms": ts, "fill_basis": basis, "intrabar": True}
    return None


def evaluate_perp_intrabar_sequence(p: dict, minutes: list[dict], since_ms: int, now_ms: int,
                                    cfg: dict) -> list[dict]:
    """v1.3.2: OKX perp 1분봉도 TP1 부분 익절 뒤 같은 창의 남은 확정 봉을 계속 순회한다.
    (v1.3.1까지는 TP1 트리거에서 멈춰 나머지 창의 극단값·트레일링·손절을 갱신하지 않았다.)
    p의 tp1_done은 여기서 갱신한다. 반환: 시간순 트리거 목록(최대 2건: TP1 → 손절/청산).
    """
    out: list[dict] = []
    scan_since = since_ms
    for _ in range(2):
        res = evaluate_perp_intrabar(p, minutes, scan_since, now_ms, cfg)
        if not res:
            break
        out.append(res)
        if res["reason"] == "TAKE_PROFIT_1":
            p["tp1_done"] = True
        if res["reason"] == "TAKE_PROFIT_1" and float(res["fraction"]) < 1.0:
            scan_since = int(res["trigger_ms"])
            continue
        break
    return out


def settle_perp_funding(pos: dict, history: list, now_ms: int, px_lookup) -> float:
    """OKX funding-rate-history의 실제 정산 펀딩비(realizedRate)로 포지션 펀딩 누계를 갱신.
    펀딩비 = 포지션 명목가치(수량×정산시점 가격) × 요율. 양수 요율이면 롱이 지급·숏이 수취.
    반환: 이번에 추가된 funding_usdt (수취 +, 지급 −)."""
    last = int(pos.get("last_funding_ts_ms") or pos.get("opened_at_ms") or 0)
    sign = _perp_sign(pos["side"])
    added = 0.0
    rows = []
    for x in history or []:
        try:
            rows.append((int(x.get("fundingTime") or 0), float(x.get("realizedRate") or x.get("fundingRate") or 0.0)))
        except (TypeError, ValueError):
            continue
    for ft, rate in sorted(rows):
        if last < ft <= now_ms:
            px = float(px_lookup(ft) or pos["entry_px_eff_usdt"])
            added += -sign * float(pos["size_coin"]) * px * rate
            last = ft
    pos["funding_usdt"] = round(float(pos.get("funding_usdt", 0.0)) + added, 8)
    pos["last_funding_ts_ms"] = last
    return added


def mark_perp(state: dict, marks: dict, fx: float) -> dict:
    """perp 포지션 평가. marks: inst_id → mark px. 평가항 = (증거금 + 미실현 + 펀딩누계) × USDT/KRW."""
    upnl_tot = fund_tot = margin_tot = notional_tot = 0.0
    detail: list[dict] = []
    for p in state.get("perp_positions", []):
        mk = float((marks or {}).get(p["inst_id"]) or p.get("mark_px_usdt") or p["entry_px_eff_usdt"])
        p["mark_px_usdt"] = mk
        sign = _perp_sign(p["side"])
        upnl = sign * (mk - float(p["entry_px_eff_usdt"])) * float(p["size_coin"])
        p["unrealized_usdt"] = round(upnl, 8)
        upnl_tot += upnl
        fund_tot += float(p.get("funding_usdt", 0.0))
        margin_tot += float(p["margin_usdt"])
        notional_tot += float(p["size_coin"]) * mk
        detail.append({"inst_id": p["inst_id"], "coin": p["coin"], "side": p["side"],
                       "mark_px_usdt": mk, "unrealized_usdt": round(upnl, 8),
                       "margin_usdt": float(p["margin_usdt"]), "notional_usd": float(p["size_coin"]) * mk})
    perp_equity_krw = (margin_tot + upnl_tot + fund_tot) * fx
    return {"perp_equity_krw": perp_equity_krw, "margin_usdt": margin_tot, "unrealized_usdt": upnl_tot,
            "funding_usdt": fund_tot, "notional_usd": notional_tot, "notional_krw": notional_tot * fx,
            "detail": detail}


def perp_open(state: dict, cand: dict, px: float, fx: float, margin_krw_cap: float, now: datetime,
              cfg: dict, trades: list, mmr: float | None = None) -> dict | None:
    """OKX USDT 무기한선물 종이 체결(숏/롱 공용). 증거금과 수수료를 현금(KRW)에서 USDT/KRW 환율로 차감.
    margin_krw_cap: 이번 체결에 넣어도 되는 증거금 상한(KRW). 계약 단위로 내림해 수량을 정한다."""
    pk = cfg["perp"]
    side = cand.get("side", "short")
    sign = _perp_sign(side)
    lev = float(pk["leverage"])
    fee_r = float(pk["fee_pct"]) / 100.0
    slip = float(pk["slippage_pct"]) / 100.0
    if fx <= 0 or px <= 0 or margin_krw_cap <= 0:
        return None
    entry_eff = px * (1.0 + sign * slip)          # 숏: px×(1−slip) / 롱: px×(1+slip)
    margin_usdt_cap = margin_krw_cap / fx / (1.0 + fee_r)
    notional_target = margin_usdt_cap * lev
    ct_val = float(cand["okx_ct_val"])
    lot = float(cand.get("okx_lot_sz") or 1.0) or 1.0
    min_sz = float(cand.get("okx_min_sz") or 0.0)
    if ct_val <= 0:
        return None
    contracts = math.floor(notional_target / entry_eff / ct_val / lot) * lot
    contracts = round(contracts, 8)
    if contracts <= 0 or contracts < min_sz:
        return None
    size_coin = round(contracts * ct_val, 10)
    notional = size_coin * entry_eff
    margin_usdt = notional / lev
    fee_usdt = notional * fee_r
    margin_krw = margin_usdt * fx
    fee_krw = fee_usdt * fx
    if margin_krw + fee_krw > float(state["cash_krw"]):
        return None
    mmr_used = float(mmr if mmr is not None else pk.get("default_mmr", 0.0125))
    liq = perp_liquidation_price(side, entry_eff, size_coin, margin_usdt, mmr_used, fee_r)
    hs = float(pk["hard_stop_pct"]) / 100.0
    state["cash_krw"] = float(state["cash_krw"]) - (margin_krw + fee_krw)
    state["fees_paid_krw"] = float(state["fees_paid_krw"]) + fee_krw
    state["slippage_paid_krw"] = float(state["slippage_paid_krw"]) + abs(entry_eff - px) * size_coin * fx
    inst = cand["okx_inst"]
    pos = {
        "venue": pk.get("venue", "okx_usdt_swap"), "inst_id": inst, "coin": cand["coin"], "side": side,
        "contracts": contracts, "ct_val": ct_val, "size_coin": size_coin,
        "entry_px_usdt": round(px, 10), "entry_px_eff_usdt": round(entry_eff, 10), "mark_px_usdt": round(px, 10),
        "leverage": lev, "mmr": mmr_used,
        "margin_usdt": round(margin_usdt, 8), "margin_krw_at_open": round(margin_krw, 2),
        "open_fee_krw": round(fee_krw, 2), "cost_krw": round(margin_krw + fee_krw, 2),
        "liq_px_usdt": liq, "stop_px_usdt": round(entry_eff * (1.0 - sign * hs), 10),
        "extreme_px_usdt": round(entry_eff, 10),
        "funding_usdt": 0.0, "last_funding_ts_ms": int(to_kst(now).timestamp() * 1000),
        "opened_at_ms": int(to_kst(now).timestamp() * 1000),
        "tp1_done": False, "opened_at_kst": iso_kst(now),
        "score": cand.get("score_short", cand.get("score")), "score_short": cand.get("score_short"),
        "chg24": cand.get("chg24"), "wpi5": cand.get("wpi5"), "rs_pct": cand.get("rs_pct"),
        "vol_ratio": cand.get("vol_ratio"), "okx_funding_pct": cand.get("okx_funding_pct"),
        "okx_oi_usd": cand.get("okx_oi_usd"), "okx_spread_pct": cand.get("okx_spread_pct"),
    }
    state.setdefault("perp_positions", []).append(pos)
    rec = {
        "type": "fill", "ts_kst": iso_kst(now), "side": "SHORT_OPEN" if side == "short" else "LONG_OPEN",
        "venue": "okx_swap", "market": "OKX:" + inst, "coin": cand["coin"], "contracts": contracts,
        "qty": round(size_coin, 8), "price_usdt": round(px, 8), "price_krw": round(px * fx, 4),
        "notional_usdt": round(notional, 4), "notional_krw": round(notional * fx, 1),
        "margin_krw": round(margin_krw, 1), "fee_krw": round(fee_krw, 1),
        "slippage_krw": round(abs(entry_eff - px) * size_coin * fx, 1),
        "leverage": lev, "liq_px_usdt": liq, "fx_krw": fx, "reason": "SHORT_ENTRY" if side == "short" else "LONG_ENTRY",
        "intrabar": False, "trigger_kst": iso_kst(now), "fill_basis": "okx_ticker_last",
        "signal": {"score_short": cand.get("score_short"), "chg24": cand.get("chg24"), "wpi5": cand.get("wpi5"),
                   "rs_pct": cand.get("rs_pct"), "vol_ratio": cand.get("vol_ratio"),
                   "okx_funding_pct": cand.get("okx_funding_pct"), "okx_oi_usd": cand.get("okx_oi_usd"),
                   "okx_spread_pct": cand.get("okx_spread_pct")},
    }
    trades.append(rec)
    return rec


def perp_close(state: dict, pos: dict, px: float, fraction: float, fx: float, now: datetime, cfg: dict,
               trades: list, reason: str, note: str = "", intrabar: bool = False,
               trigger_ms: int | None = None, fill_basis: str = "snapshot_mark") -> dict:
    """OKX USDT 무기한선물 종이 청산. 손익 = 방향×(청산가_슬리피지반영 − 진입가_슬리피지반영)×수량 + 펀딩누계 − 청산수수료."""
    pk = cfg["perp"]
    side = pos["side"]
    sign = _perp_sign(side)
    fee_r = float(pk["fee_pct"]) / 100.0
    slip = float(pk["slippage_pct"]) / 100.0
    fraction = clamp(fraction, 0.0, 1.0)
    size_total = float(pos["size_coin"])
    size = size_total if fraction >= 0.999 else size_total * fraction
    if fraction >= 0.999:
        fraction = 1.0
    part = (size / size_total) if size_total > 0 else 0.0
    exit_eff = px * (1.0 - sign * slip)          # 숏 청산(매수): px×(1+slip) / 롱 청산(매도): px×(1−slip)
    entry = float(pos["entry_px_eff_usdt"])
    upnl_usdt = sign * (exit_eff - entry) * size
    fee_usdt = exit_eff * size * fee_r
    funding_part = float(pos.get("funding_usdt", 0.0)) * part
    margin_part = float(pos["margin_usdt"]) * part
    cost_part = float(pos["cost_krw"]) * part
    realized_usdt = upnl_usdt + funding_part - fee_usdt
    proceeds_krw = (margin_part + realized_usdt) * fx
    pnl_krw = proceeds_krw - cost_part
    pnl_pct = (pnl_krw / cost_part * 100.0) if cost_part > 0 else 0.0
    state["cash_krw"] = float(state["cash_krw"]) + proceeds_krw
    state["fees_paid_krw"] = float(state["fees_paid_krw"]) + fee_usdt * fx
    state["slippage_paid_krw"] = float(state["slippage_paid_krw"]) + abs(exit_eff - px) * size * fx
    state["perp_realized_pnl_krw"] = float(state.get("perp_realized_pnl_krw", 0.0)) + pnl_krw
    remaining = size_total - size
    closed = remaining <= max(size_total * 1e-9, 1e-12)
    if closed:
        state["perp_positions"] = [p for p in state.get("perp_positions", []) if p is not pos]
        st = state.setdefault("perp_stats", {"closed_trades": 0, "wins": 0, "losses": 0})
        st["closed_trades"] = int(st.get("closed_trades", 0)) + 1
        if pnl_krw > 0:
            st["wins"] = int(st.get("wins", 0)) + 1
        else:
            st["losses"] = int(st.get("losses", 0)) + 1
    else:
        pos["size_coin"] = round(remaining, 10)
        pos["margin_usdt"] = float(pos["margin_usdt"]) - margin_part
        pos["cost_krw"] = float(pos["cost_krw"]) - cost_part
        pos["funding_usdt"] = round(float(pos.get("funding_usdt", 0.0)) - funding_part, 8)
    rec = {
        "type": "fill", "ts_kst": iso_kst(now),
        "side": ("SHORT_CLOSE" if side == "short" else "LONG_CLOSE"),
        "venue": "okx_swap", "market": "OKX:" + pos["inst_id"], "coin": pos["coin"],
        "qty": round(size, 8), "price_usdt": round(px, 8), "price_krw": round(px * fx, 4),
        "notional_usdt": round(px * size, 4), "notional_krw": round(px * size * fx, 1),
        "fee_krw": round(fee_usdt * fx, 1), "slippage_krw": round(abs(exit_eff - px) * size * fx, 1),
        "funding_usdt": round(funding_part, 8), "upnl_usdt": round(upnl_usdt, 8),
        "pnl_krw": round(pnl_krw, 1), "pnl_pct": round(pnl_pct, 2), "reason": reason,
        "fraction": round(fraction, 4), "closed": closed, "note": note, "fx_krw": fx,
        "intrabar": bool(intrabar),
        "trigger_kst": iso_kst(now) if trigger_ms is None else iso_kst(datetime.fromtimestamp(trigger_ms / 1000.0, KST)),
        "fill_basis": fill_basis,
    }
    trades.append(rec)
    return rec


def apply_status(state: dict, equity: float, now: datetime, cfg: dict) -> None:
    """우승(2배) / 탈진(0원) / 기간종료 상태 전이."""
    comp = cfg["competition"]
    meta = state["meta"]
    if meta["status"] != "ACTIVE":
        return
    target = float(comp["target_equity_krw"])
    if equity <= float(comp["elimination_equity_krw"]):
        meta["status"] = "ELIMINATED"
        meta["status_reason"] = "평가금액 0원 도달"
        meta["eliminated_at_kst"] = iso_kst(now)
    elif equity >= target:
        meta["status"] = "TARGET_REACHED"
        meta["status_reason"] = f"평가금액 {won(equity)} ≥ 목표 {won(target)}"
        meta["target_reached_at_kst"] = iso_kst(now)
    elif to_kst(now) > to_kst(comp["end_kst"]):
        meta["status"] = "ENDED"
        meta["status_reason"] = "대결 기간 종료"


def execute_sell(state: dict, pos: dict, price: float, fraction: float, reason: str,
                 now: datetime, cfg: dict, trades: list, note: str = "",
                 intrabar: bool = False, trigger_kst: str | None = None,
                 fill_basis: str = "snapshot_ticker") -> dict:
    """paper 매도 체결. 수수료+슬리피지 차감 후 현금 반영.
    v1.2.0: 신규 체결 레코드는 intrabar(장중 1분봉 트리거 여부)·trigger_kst·fill_basis를 남긴다."""
    costs = cfg["costs"]
    fee_r = costs["upbit_fee_pct"] / 100.0
    slip_r = costs["slippage_pct"] / 100.0
    fraction = clamp(fraction, 0.0, 1.0)
    qty_total = float(pos["qty"])
    qty = qty_total * fraction
    if fraction >= 0.999:
        qty = qty_total
    gross = qty * price
    fee = gross * fee_r
    slip = gross * slip_r
    proceeds = gross - fee - slip
    cost_part = float(pos["cost_krw"]) * (qty / qty_total) if qty_total > 0 else 0.0
    pnl = proceeds - cost_part
    pnl_pct = (pnl / cost_part * 100.0) if cost_part > 0 else 0.0

    state["cash_krw"] = float(state["cash_krw"]) + proceeds
    state["realized_pnl_krw"] = float(state["realized_pnl_krw"]) + pnl
    state["fees_paid_krw"] = float(state["fees_paid_krw"]) + fee
    state["slippage_paid_krw"] = float(state["slippage_paid_krw"]) + slip

    remaining = qty_total - qty
    closed = remaining <= max(qty_total * 1e-9, 1e-12)
    if closed:
        state["positions"] = [p for p in state["positions"] if p["market"] != pos["market"]]
        st = state["stats"]
        st["closed_trades"] = int(st["closed_trades"]) + 1
        if pnl > 0:
            st["wins"] = int(st["wins"]) + 1
            st["gross_win_krw"] = float(st["gross_win_krw"]) + pnl
        else:
            st["losses"] = int(st["losses"]) + 1
            st["gross_loss_krw"] = float(st["gross_loss_krw"]) + abs(pnl)
        n = st["closed_trades"]
        st["win_rate_pct"] = round(100.0 * st["wins"] / n, 1) if n else None
        st["profit_factor"] = (round(st["gross_win_krw"] / st["gross_loss_krw"], 2)
                               if st["gross_loss_krw"] > 0 else None)
        state.setdefault("cooldowns", {})[pos["market"]] = iso_kst(
            now + timedelta(hours=cfg["signal"]["reentry_cooldown_hours"]))
    else:
        pos["qty"] = remaining
        pos["cost_krw"] = float(pos["cost_krw"]) - cost_part

    rec = {
        "type": "fill", "ts_kst": iso_kst(now), "side": "SELL", "market": pos["market"], "coin": pos["coin"],
        "qty": round(qty, 8), "price_krw": round(price, 6), "notional_krw": round(gross, 1),
        "fee_krw": round(fee, 1), "slippage_krw": round(slip, 1), "proceeds_krw": round(proceeds, 1),
        "pnl_krw": round(pnl, 1), "pnl_pct": round(pnl_pct, 2), "reason": reason,
        "fraction": round(fraction, 4), "closed": closed, "note": note,
        "intrabar": bool(intrabar), "trigger_kst": trigger_kst or iso_kst(now), "fill_basis": fill_basis,
    }
    trades.append(rec)
    return rec


def execute_buy(state: dict, cand: dict, price: float, amount_krw: float, now: datetime,
                cfg: dict, regime: str, trades: list) -> dict:
    """paper 매수 체결. 수수료+슬리피지 차감 후 수량 계산."""
    costs = cfg["costs"]
    fee_r = costs["upbit_fee_pct"] / 100.0
    slip_r = costs["slippage_pct"] / 100.0
    eff = price * (1.0 + fee_r + slip_r)
    qty = amount_krw / eff
    gross = qty * price
    fee = gross * fee_r
    slip = gross * slip_r
    state["cash_krw"] = float(state["cash_krw"]) - amount_krw
    state["fees_paid_krw"] = float(state["fees_paid_krw"]) + fee
    state["slippage_paid_krw"] = float(state["slippage_paid_krw"]) + slip
    rk = cfg["risk"]
    pos = {
        "market": cand["market"], "coin": cand["coin"], "qty": qty,
        "entry_price": round(price, 8), "entry_price_eff": round(eff, 8),
        "cost_krw": round(amount_krw, 1), "opened_at_kst": iso_kst(now),
        "peak_price": price, "stop_price": round(price * (1.0 - rk["hard_stop_pct"] / 100.0), 8),
        "tp1_done": False, "tp2_done": False,
        "score": cand["score"], "vpd": cand["vpd"], "wpi5": cand["wpi5"], "vwpi5": cand["vwpi5"],
        "vol_ratio": cand["vol_ratio"], "chg24": cand["chg24"], "wick_status": cand["wick_status"],
        "rs_pct": cand.get("rs_pct"), "rs_score": cand.get("rs_score"),
        "regime_at_entry": regime, "last_price": price,
    }
    state["positions"].append(pos)
    rec = {
        "type": "fill", "ts_kst": iso_kst(now), "side": "BUY", "market": cand["market"], "coin": cand["coin"],
        "qty": round(qty, 8), "price_krw": round(price, 6), "notional_krw": round(gross, 1),
        "fee_krw": round(fee, 1), "slippage_krw": round(slip, 1), "amount_krw": round(amount_krw, 1),
        "reason": "ENTRY_SIGNAL",
        "intrabar": False, "trigger_kst": iso_kst(now), "fill_basis": "snapshot_ticker",
        "signal": {"score": cand["score"], "vpd": cand["vpd"], "wpi5": cand["wpi5"], "vwpi5": cand["vwpi5"],
                   "vol_ratio": cand["vol_ratio"], "chg24": cand["chg24"], "chg3": cand.get("chg3"),
                   "spread_pct": cand.get("spread_pct"), "regime": regime,
                   "rs_pct": cand.get("rs_pct"), "rs_score": cand.get("rs_score"),
                   "rs_venues": cand.get("rs_venues")},
    }
    trades.append(rec)
    return rec


# --------------------------------------------------------------------------
# 상태 요약 / 브리핑
# --------------------------------------------------------------------------
STRATEGY_SUMMARY_TMPL = (
    "[v{version}] ① {universe_txt} ② 5일 아래꼬리 압력 WPI5(≥20=BULLISH_WICK, VWPI5 양수 가점) "
    "③ 거래대금 급증(24h 거래대금 ÷ 7일 평균) ④ 24h/3일 모멘텀 ⑤ 유동성 ⑥ BTC 대비 상대강도 RS(alt 24h − BTC 24h, Bithumb·Binance 교차 확인 가점)를 "
    "가중합한 0~100 점수(기준 {min_score}점)로 진입. 적용 신호 가중치: {weight_txt}. {stale_txt}"
    "BTC 20일선·3일 수익률로 국면을 나눠 BULL {bull_n}슬롯·슬롯 {bull_slot}%(최대 노출 {bull_exp}%), NEUTRAL {neu_n}슬롯·{neu_slot}%(최대 {neu_exp}%), "
    "BEAR {bear_n}슬롯·{bear_slot}%(최대 {bear_exp}%), CRASH 신규진입 중지+전량 청산. "
    "손절 −{sl}%, +{pl_trig}% 수익보호(손절선 +{pl_floor}%), +{tp1}% 1차 익절 {tp1_frac}%·트레일 {trail}%, "
    "+{tp2}% 2차 익절 {tp2_frac}% ({trail_tight}%로 조임), 보유 {hold_h}시간 내 +{time_gain}% 미달 시 시간손절. "
    "{intrabar_txt}"
    "정체·패배 슬롯 로테이션: 슬롯이 정확히 가득 찼을 때만(보유 = 최대 슬롯; 국면 하향으로 상한 초과 보유면 미발동 — 강제 축소 없음) "
    "보유 {rot_hold}시간 이상·수익률 {rot_low}%~+{rot_high}% 밴드 + 점수 {rot_min}점 이상·보유 진입점수 대비 ≥{rot_gap}점 높은 신규 후보 대기 시 {rot_max_txt} 교체(왕복비용 {rt_cost}% 감안). "
    "스테이블코인·초저유동성(24h {liq}억 미만)·신규상장(완료일봉 {new_d}일 미만)·스프레드 {spread}% 초과 제외. "
    "점수 높은 슬롯은 확신 배수({conv}~1.0)로 비중 확대. 매수·매도 모두 Upbit 수수료 {fee}% + 슬리피지 {slip}% 차감(PAPER 전용, 공개 시세만 사용)."
)


def _same_weights(a: dict, b: dict) -> bool:
    keys = set(a) | set(b)
    return all(abs(float(a.get(k, 0.0)) - float(b.get(k, 0.0))) < 1e-9 for k in keys)


def strategy_summary(cfg: dict) -> str:
    t = cfg["btc_regime"]["table"]
    rk = cfg["risk"]
    s = cfg["signal"]
    u = cfg["universe"]
    c = cfg["costs"]
    stv = s.get("stale_vpd", {}) or {}
    w_fresh = s["weights"]
    w_stale = stv.get("stale_weights") or w_fresh
    rot = rk.get("rotation", {}) or {}
    ib = rk.get("intrabar", {}) or {}

    mode = str(u.get("universe_mode", "vpd_plus_volume") or "vpd_plus_volume")
    if mode == "volume_top":
        universe_txt = (f"24h 거래대금 상위 {int(u.get('top_volume_n', 60))}종목 유니버스"
                        "(스테이블코인·제외코인 제외, VPD≥55 게이트 없음 — VPD는 참고 표시용·가중치 0%)")
    else:
        universe_txt = (f"VPD 상위(≥{u['vpd_min']}) 후보와 24h 거래대금 상위 {u.get('top_volume_extra', 25)}종목을 모아")
    wlabels = [("vpd", "VPD"), ("wick", "WPI5"), ("volume", "거래대금"), ("momentum", "모멘텀"),
               ("liquidity", "유동성"), ("rs", "RS")]
    weight_txt = " · ".join(f"{lab} {float(w_fresh.get(k, 0.0)) * 100:.1f}%" for k, lab in wlabels)
    if _same_weights(w_fresh, w_stale):
        stale_txt = (f"VPD 가중치 {float(w_fresh.get('vpd', 0.0)) * 100:.0f}%라 스캔 신선도({int(float(stv.get('max_age_hours', 18)))}시간 기준)와 "
                     "무관하게 신선/낡음/스캔 없음 프로파일이 모두 같은 가중치를 적용한다. ")
    else:
        stale_txt = (f"VPD 스캔이 {int(float(stv.get('max_age_hours', 18)))}시간 이상 오래되면 VPD 가중치를 "
                     f"{float(w_fresh.get('vpd', 0.0)) * 100:.0f}%→{float(w_stale.get('vpd', 0.0)) * 100:.0f}%로 자동 감가하고 "
                     "그 몫을 실시간 신호(WPI5·거래대금·모멘텀·RS)로 재분배(적용 가중치는 3-1절). ")
    if ib.get("enabled", False):
        if str(ib.get("stop_confirm", "touch")) == "minute_close":
            stop_txt = ("low가 손절선 이하이고 그 분 1분봉 종가가 손절선 이하일 때 그 종가에 손절"
                        "(터치만으로는 털지 않는 H7 종가 확인 — 분 시가가 손절선 아래여도 종가까지 확인 후 그 종가에 체결)")
        else:
            stop_txt = "low가 손절선 이하인 첫 분에 손절(분 시가가 손절선 아래면 시가 체결)"
        intrabar_txt = ("장중 1분봉 체결(전방 한정): 보유 종목은 직전 회차 이후~현재 1분봉을 시간순 순회해 고가(high)로 고점·수익보호·트레일링을 갱신하고, "
                        f"{stop_txt}, high가 TP1/TP2 목표가 이상인 첫 분에 익절(max(목표가, 분 시가)) — "
                        "같은 분에 걸리면 손절 우선. 부분 익절(TP1/TP2) 뒤에도 같은 창의 남은 분봉으로 고점·트레일링·손절·다음 목표를 계속 판정한다. "
                        "분봉 조회 실패 시 경고 로그 후 스냅샷 가격으로 대체. ")
    else:
        intrabar_txt = ""
    band_low, band_high = _rotation_band(rot)
    max_per_run = rot.get("max_rotations_per_run")
    rot_max_txt = f"회차당 최대 {int(max_per_run)}건" if max_per_run is not None else "회차당 건수 제한 없음"
    return STRATEGY_SUMMARY_TMPL.format(
        version=cfg.get("version", ""),
        universe_txt=universe_txt, weight_txt=weight_txt, stale_txt=stale_txt, intrabar_txt=intrabar_txt,
        min_score=s["min_entry_score"],
        bull_n=t["BULL"]["max_positions"], bull_slot=t["BULL"]["slot_pct"], bull_exp=t["BULL"]["max_exposure_pct"],
        neu_n=t["NEUTRAL"]["max_positions"], neu_slot=t["NEUTRAL"]["slot_pct"], neu_exp=t["NEUTRAL"]["max_exposure_pct"],
        bear_n=t["BEAR"]["max_positions"], bear_slot=t["BEAR"]["slot_pct"], bear_exp=t["BEAR"]["max_exposure_pct"],
        sl=rk["hard_stop_pct"], pl_trig=rk["profit_lock_trigger_pct"], pl_floor=rk["profit_lock_floor_pct"],
        tp1=rk["tp1_pct"], tp1_frac=int(rk["tp1_sell_fraction"] * 100), trail=rk["trail_pct"],
        tp2=rk["tp2_pct"], tp2_frac=int(rk["tp2_sell_fraction"] * 100), trail_tight=rk["trail_tight_pct"],
        hold_h=int(rk["max_hold_hours"]), time_gain=rk["time_stop_min_gain_pct"],
        rot_hold=int(float(rot.get("min_hold_hours", 24))), rot_low=f"{band_low:g}", rot_high=f"{band_high:g}",
        rot_min=f"{float(rot.get('min_candidate_score', 80)):.0f}",
        rot_gap=f"{float(rot.get('min_score_gap', 8)):.0f}", rot_max_txt=rot_max_txt,
        rt_cost=f"{float(rot.get('assumed_round_trip_cost_pct', 0.30)):.2f}",
        liq=u["min_daily_value_krw"] / 1e8, new_d=u["min_completed_days"], spread=u["max_spread_pct"],
        conv=rk["conviction_floor"], fee=c["upbit_fee_pct"], slip=c["slippage_pct"],
    ) + _perp_summary_txt(cfg)


def _perp_summary_txt(cfg: dict) -> str:
    pk = cfg.get("perp") or {}
    if not pk.get("enabled", False):
        return ""
    sc = pk.get("short") or {}
    w = sc.get("weights") or {}
    if not sc.get("enabled", False):
        return " OKX 무기한선물 슬리브는 꺼져 있다."
    return (
        f" v1.3.2 멀티 베뉴(v1.3.0 도입) — Upbit 현물과 별도로 OKX USDT 무기한선물 숏 슬리브 운영: 레버리지 {float(pk['leverage']):g}배, "
        f"회당 증거금 평가액의 {float(pk['margin_pct_per_slot']):g}%(최대 {int(pk['max_positions'])}슬롯·총 {float(pk['max_total_margin_pct']):g}%), "
        f"OKX 공개 API만 시세·펀딩비·OI 조회(수수료 {pk['fee_pct']}% + 슬리피지 {pk['slippage_pct']}%, 펀딩비는 funding-rate-history 실측 realizedRate 정산, 강제청산은 OKX 격리 공식). "
        f"숏 신호는 약세 미러 점수(윗꼬리 WPI5 음수 {float(w.get('wick', 0))*100:.0f}% · 거래대금 급증 {float(w.get('volume', 0))*100:.0f}% · 약세 모멘텀 {float(w.get('momentum', 0))*100:.0f}% · 유동성 {float(w.get('liquidity', 0))*100:.0f}% · 약세 RS {float(w.get('rs', 0))*100:.0f}%) ≥{float(sc.get('min_score', 60)):g}점 + "
        f"24h {float(sc.get('min_chg24_pct', -20)):g}~{float(sc.get('max_chg24_pct', 2)):g}% · WPI5≤{float(sc.get('max_wpi5', -10)):g} · RS≤{float(sc.get('max_rs_pct', -2)):g}%p · 거래대금배수≥{float(sc.get('min_vol_ratio', 1.5)):g} · OKX OI≥${float(pk.get('min_oi_usd', 300000)):,.0f} · 24h 거래대금≥${float(pk.get('min_swap_vol24_usd', 300000)):,.0f} · 스프레드≤{float(pk.get('max_spread_pct', 0.3)):g}% · 펀딩비≥{float(sc.get('min_funding_pct', -0.02)):g}%(과도한 음수 펀딩=숏스퀴즈 회피). "
        f"손절은 가격변동 ±{float(pk['hard_stop_pct']):g}%(2배에서 증거금의 ±{float(pk['hard_stop_pct'])*float(pk['leverage']):g}%)을 1분봉 종가 확인으로 집행, +{float(pk['profit_lock_trigger_pct']):g}% 수익보호(진입 +{float(pk['profit_lock_floor_pct']):g}%), +{float(pk['trail_start_gain_pct']):g}%부터 {float(pk['trail_pct']):g}% 트레일, +{float(pk['tp1_pct']):g}% 1차 익절 {float(pk['tp1_sell_fraction'])*100:.0f}%, {float(pk['max_hold_hours']):g}시간 시간손절. "
        f"평가 항등식: 현금 + 현물평가 + (증거금 + 미실현 + 펀딩누계)×USDT/KRW. 기존 현물 보유는 강제 청산하지 않는다."
    )


def describe_decision(rows: list[dict], passed: list[dict], bought: list[dict], sold: list[dict],
                      regime: dict, state: dict, cfg: dict,
                      perp_opened: list[dict] | None = None, perp_closed: list[dict] | None = None) -> str:
    tbl = regime["table"]
    n_pos = len(state["positions"])
    parts = [f"국면 {regime['regime']} → 최대 {tbl['max_positions']}슬롯 / 슬롯 {tbl['slot_pct']}% / 최대노출 {tbl['max_exposure_pct']}% (보유 {n_pos})"]
    if sold:
        parts.append("청산 " + ", ".join(f"{s['coin']} {s['reason']}" for s in sold))
    if bought:
        parts.append("신규 진입 " + ", ".join(f"{b['coin']} {b['amount_krw']/1e4:,.0f}만원" for b in bought))
    if perp_closed:
        parts.append("선물 청산 " + ", ".join(f"{x['coin']} {x['reason']}" for x in perp_closed))
    if perp_opened:
        parts.append("선물 숏 진입 " + ", ".join(f"{b['coin']} {b['notional_krw']/1e4:,.0f}만원({b['leverage']:g}x)" for b in perp_opened))
    if not bought and not sold and not perp_opened and not perp_closed:
        if regime["regime"] == "CRASH":
            parts.append("BTC 급락 국면 — 신규 진입 중지, 현금 대피")
        elif n_pos >= tbl["max_positions"]:
            parts.append("슬롯 가득 참 — 신규 진입 없음")
        elif not passed:
            parts.append("기준 통과 후보 없음 — 관망")
        else:
            parts.append("현금/노출 한도 또는 중복 보유로 신규 진입 없음")
    return " / ".join(parts)


def build_briefing(state: dict, now: datetime, cfg: dict, regime: dict, refs: dict,
                   scan_rows: list[dict], passed: list[dict], trades: list, note: str) -> str:
    comp = cfg["competition"]
    init = float(comp["initial_capital_krw"])
    target = float(comp["target_equity_krw"])
    equity = float(state.get("last_equity_krw", state["cash_krw"]))
    invested = float(state.get("last_invested_krw", 0.0))
    cum_pct = (equity / init - 1.0) * 100.0
    target_progress = equity / target * 100.0 if target else 0.0
    cash_pct = state["cash_krw"] / equity * 100.0 if equity > 0 else 0.0
    st = state["stats"]
    meta = state["meta"]
    start = to_kst(comp["start_kst"])
    end = to_kst(comp["end_kst"])
    days_left = max((end - now).total_seconds() / 86400.0, 0.0)

    L: list[str] = []
    L.append(f"# ⚔️ Jene 모의투자 브리핑 — {fmt_kst(now)}")
    L.append("")
    L.append(f"**누적수익률 {cum_pct:+.2f}% · 평가금액 {won(equity)} (목표 {won(target)}의 {target_progress:.1f}%)**")
    L.append("")
    L.append(f"- 현금 {won(state['cash_krw'])} ({cash_pct:.1f}%) · 보유 {len(state['positions'])}종목 ({invested:,.0f}원, {max(0.0, 100-cash_pct):.1f}%)")
    perp_pos = state.get("perp_positions") or []
    perp_eq_krw = float(state.get("perp_equity_krw") or 0.0)
    if perp_pos or perp_eq_krw > 0:
        p_fx = float(state.get("perp_fx_krw") or 0.0)
        p_margin = sum(float(p["margin_usdt"]) for p in perp_pos) * p_fx
        p_upnl = sum(float(p.get("unrealized_usdt", 0.0)) for p in perp_pos) * p_fx
        p_fund = sum(float(p.get("funding_usdt", 0.0)) for p in perp_pos) * p_fx
        L.append(f"- OKX 무기한선물 {len(perp_pos)}건 · 평가액 {won(perp_eq_krw)} (증거금 {won(p_margin)} · 미실현 {won(p_upnl)} · 펀딩누계 {won(p_fund)}) · USDT/KRW {p_fx:,.2f}")
    L.append(f"- 최대낙폭(MDD) {state.get('mdd_pct', 0.0):.2f}% · 청산거래 {st['closed_trades']}건 · 승률 "
             f"{(str(st['win_rate_pct']) + '%') if st['win_rate_pct'] is not None else '—'} · 실현손익 {won(state['realized_pnl_krw'])}")
    L.append(f"- 누적 비용(수수료+슬리피지) {won(float(state['fees_paid_krw']) + float(state['slippage_paid_krw']))} "
             f"(수수료 {won(state['fees_paid_krw'])} + 슬리피지 {won(state['slippage_paid_krw'])})")
    L.append(f"- 상태: **{meta['status']}** · 대결 기간 {start.strftime('%Y-%m-%d %H:%M')} ~ {end.strftime('%Y-%m-%d %H:%M')} KST "
             f"(남은 {days_left:.1f}일) · 실행 {meta.get('runs', 0)}회차")
    L.append("")
    L.append("## 1. 보유종목과 비율")
    L.append("")
    if state["positions"]:
        L.append("| 종목 | 수량 | 평단가 | 현재가 | 평가액 | 비중 | 손익(비용후) | 손절선 | 고점대비 | 진입점수 |")
        L.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for p in sorted(state["positions"], key=lambda x: -x["qty"] * float(x.get("last_price", x["entry_price"]))):
            price = float(p.get("last_price", p["entry_price"]))
            val = p["qty"] * price
            w = val / equity * 100.0 if equity > 0 else 0.0
            # 비용 후 손익률: 매도 시 수수료·슬리피지 재차감 가정
            cost_r = (cfg["costs"]["upbit_fee_pct"] + cfg["costs"]["slippage_pct"]) / 100.0
            now_net = p["qty"] * price * (1 - cost_r)
            pnl_pct = (now_net / float(p["cost_krw"]) - 1.0) * 100.0 if float(p["cost_krw"]) > 0 else 0.0
            dd = (price / float(p["peak_price"]) - 1.0) * 100.0 if float(p["peak_price"]) > 0 else 0.0
            L.append(f"| {p['coin']} | {p['qty']:,.6f} | {p['entry_price']:,.4f} | {price:,.4f} | {won(val)} | {w:.1f}% | "
                     f"{pnl_pct:+.2f}% | {float(p['stop_price']):,.4f} | {dd:+.1f}% | {p.get('score', 0):.0f} |")
        L.append(f"| **현금** | — | — | — | {won(state['cash_krw'])} | {cash_pct:.1f}% | — | — | — | — |")
    else:
        L.append(f"- 보유 종목 없음 — 현금 100% ({won(state['cash_krw'])})")
    if perp_pos:
        L.append("")
        L.append("### 1-1. OKX USDT 무기한선물 포지션")
        L.append("")
        L.append("| 종목 | 방향 | 계약 | 수량(코인) | 진입가(USDT) | 마크가(USDT) | 명목 | 증거금(원) | 미실현(원) | 손절가 | 청산가 | 점수 |")
        L.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for p in perp_pos:
            mk = float(p.get("mark_px_usdt") or p["entry_px_eff_usdt"])
            notional_krw = float(p["size_coin"]) * mk * p_fx
            L.append(f"| {p['coin']} | {'숏' if p['side'] == 'short' else '롱'} | {float(p['contracts']):,.4f} | {float(p['size_coin']):,.4f} | "
                     f"{float(p['entry_px_eff_usdt']):.8f} | {mk:.8f} | {won(notional_krw)} | {won(float(p['margin_usdt']) * p_fx)} | "
                     f"{won(float(p.get('unrealized_usdt', 0.0)) * p_fx)} | {float(p['stop_px_usdt']):.8f} | {float(p['liq_px_usdt']):.8f} | {float(p.get('score') or 0):.1f} |")
    L.append("")
    L.append("## 2. 이번 회차 매매")
    L.append("")
    if trades:
        for t in trades:
            if "qty" in t and t.get("type") == "fill":
                if t["side"] == "BUY":
                    sig = t.get("signal", {})
                    L.append(f"- **매수** {t['coin']} {t['amount_krw']:,.0f}원 (체결가 {t['price_krw']:,.4f}원, 수량 {t['qty']:,.4f}, "
                             f"score {sig.get('score')}, VPD {sig.get('vpd')}, WPI5 {sig.get('wpi5')}, "
                             f"BTC대비RS {sig.get('rs_pct')}%p, 거래대금배수 {sig.get('vol_ratio')}x)")
                elif t["side"] == "SELL":
                    ib_txt = ""
                    if t.get("intrabar"):
                        ib_txt = f" [장중 1분봉 트리거 {t.get('trigger_kst')}, 체결기준 {t.get('fill_basis')}]"
                    L.append(f"- **매도** {t['coin']} {t['qty']:,.4f}개 @ {t['price_krw']:,.4f}원 — {t['reason']} "
                             f"(실현손익 {t['pnl_krw']:+,.0f}원 / {t['pnl_pct']:+.2f}%){ib_txt}")
                elif t["side"] in ("SHORT_OPEN", "LONG_OPEN"):
                    sig = t.get("signal", {})
                    L.append(f"- **선물 {'숏' if t['side'] == 'SHORT_OPEN' else '롱'} 진입** {t['coin']} {t.get('notional_krw', 0)/1e4:,.0f}만원 "
                             f"({t.get('contracts'):,.4f}계약 · 수량 {t['qty']:,.4f} · 진입 {t['price_usdt']:.8f} USDT · {t.get('leverage'):g}x · 증거금 {t.get('margin_krw', 0):,.0f}원 · "
                             f"청산가 {t.get('liq_px_usdt'):.8f} USDT) — 숏점수 {sig.get('score_short')}, 24h {sig.get('chg24')}%, WPI5 {sig.get('wpi5')}, "
                             f"RS {sig.get('rs_pct')}%p, 펀딩비 {sig.get('okx_funding_pct')}%, OI ${sig.get('okx_oi_usd', 0):,.0f}")
                elif t["side"] in ("SHORT_CLOSE", "LONG_CLOSE"):
                    ib_txt = ""
                    if t.get("intrabar"):
                        ib_txt = f" [장중 OKX 1분봉 트리거 {t.get('trigger_kst')}, 체결기준 {t.get('fill_basis')}]"
                    L.append(f"- **선물 청산** {t['coin']} {t['qty']:,.4f}개 @ {t['price_usdt']:.8f} USDT — {t['reason']} "
                             f"(실현손익 {t['pnl_krw']:+,.0f}원 / {t['pnl_pct']:+.2f}%, 펀딩 {t.get('funding_usdt', 0):+.6f} USDT){ib_txt}")
            else:
                L.append(f"- {t.get('event', 'INFO')}: {t.get('detail', '')}")
    else:
        L.append("- 체결 없음 (관망)")
    L.append("")
    L.append(f"**판단 요약**: {note}")
    L.append("")
    L.append("## 3. 시장 국면 (BTC)")
    L.append("")
    L.append(f"- KRW-BTC {regime['btc_price_krw']:,.0f}원 · 24h {regime['chg24_pct']:+.2f}% · 3일 {regime['chg3_pct']:+.2f}% · "
             f"7일 {regime['chg7_pct']:+.2f}% · 20일선 대비 {regime['ma20_gap_pct']:+.2f}%")
    tbl = regime["table"]
    L.append(f"- 국면 **{regime['regime']}** → 최대 {tbl['max_positions']}슬롯 · 슬롯 {tbl['slot_pct']}% · 최대노출 {tbl['max_exposure_pct']}%")
    if refs.get("binance"):
        b = refs["binance"]
        L.append(f"- 참고 Binance BTCUSDT ${b['btc_usdt']:,.0f} ({b['btc_chg24_pct']:+.2f}%)")
    if refs.get("bithumb"):
        b = refs["bithumb"]
        L.append(f"- 참고 Bithumb BTC {b['btc_krw']:,.0f}원 ({b['btc_chg24_pct']:+.2f}%)")
    L.append("")
    ss = state.get("signal_state") or {}
    if ss:
        L.append(f"### 3-1. 신호 가중치 적용 내역 (v{cfg.get('version', '')})")
        L.append("")
        age = ss.get("vpd_age_hours")
        age_txt = f"{float(age):.1f}시간 경과" if age is not None else "경과 확인 불가"
        prof = ss.get("weight_profile")
        max_age = float(ss.get("vpd_max_age_hours", 18) or 18)
        w = ss.get("applied_weights", {}) or {}
        base_w = ss.get("base_weights", {}) or {}
        same_base = bool(w) and bool(base_w) and _same_weights(w, base_w)
        if prof == "fresh":
            prof_txt = f"**신선(<{max_age:g}시간) → 기본 가중치**"
        elif prof == "stale_vpd" and same_base:
            prof_txt = f"**낡음(≥{max_age:g}시간)이나 VPD 가중치 0% → 기본과 동일 가중치**"
        elif prof == "stale_vpd":
            prof_txt = f"**낡음(≥{max_age:g}시간) → VPD 자동 감가·실시간 신호로 재분배**"
        elif prof == "vpd_unavailable":
            prof_txt = "**VPD 스캔 없음 → VPD 0%·실시간 신호로 재분배**" + (" (기본과 동일)" if same_base else "")
        else:
            prof_txt = str(prof)
        L.append(f"- VPD 스캔 기준: {ss.get('vpd_asof_kst') or '확인 불가'} ({age_txt}) → {prof_txt}")
        ko = {"vpd": "VPD", "wick": "WPI5 아래꼬리", "volume": "거래대금 급증", "momentum": "모멘텀",
              "liquidity": "유동성", "rs": "BTC 상대강도"}
        L.append("- 적용 가중치: " + " · ".join(
            f"{ko.get(k, k)} {float(w[k]) * 100:.1f}%" for k in ["vpd", "wick", "volume", "momentum", "liquidity", "rs"] if k in w))
        bv = ss.get("btc_chg24_by_venue", {}) or {}
        if bv:
            al = ss.get("btc_trend_aligned")
            al_txt = "일치" if al is True else ("불일치" if al is False else "판단 보류")
            L.append("- BTC 24h 추세 다중 거래소 확인(Upbit·Bithumb·Binance, Bitget 제외): "
                     + " · ".join(f"{k} {float(v):+.2f}%" for k, v in bv.items()) + f" → **{al_txt}**")
        L.append("")
    L.append("## 4. 상위 후보 스캔 (점수순)")
    L.append("")
    L.append("| 순위 | 종목 | 점수 | VPD | WPI5 | RS(%p) | 확인 | 상태 | 거래대금(억) | 24h% | 거래대금배수 | 스프레드 | 판정 |")
    L.append("| ---: | --- | ---: | ---: | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: | --- |")
    top_rows = sorted(scan_rows, key=lambda r: -r.get("score", 0))[:10]
    for i, r in enumerate(top_rows, 1):
        verdict = "통과" if r.get("passed") else (",".join(r.get("rejects", [])) or "보류")
        conf = f"{r.get('rs_confirm_n', 0)}/{r.get('rs_venues_n', 0)}" if r.get("rs_venues_n") else "—"
        L.append(f"| {i} | {r['coin']} | {r.get('score', 0):.1f} | {r.get('vpd', 0):.0f} | {r.get('wpi5', 0):.1f} | "
                 f"{r.get('rs_pct', 0):+.1f} | {conf} | {r.get('wick_status', '')} | "
                 f"{r.get('val24_krw', 0)/1e8:,.1f} | {r.get('chg24', 0):+.1f}% | {r.get('vol_ratio', 0):.1f}x | "
                 f"{(str(r.get('spread_pct')) + '%') if r.get('spread_pct') is not None else '—'} | {verdict} |")
    if not top_rows:
        L.append("| — | 후보 없음 | | | | | | | | | | | |")
    L.append("")
    short_top = (ss.get("short_top") or []) if ss else []
    if short_top:
        L.append("### 4-1. OKX USDT 무기한선물 숏 후보 (약세 미러 점수)")
        L.append("")
        L.append("| 순위 | 종목 | 숏점수 | 24h% | RS(%p) | WPI5 | 거래대금배수 | 펀딩비(%) | OI($) | 스프레드(%) | 펀딩필터 |")
        L.append("| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
        for i, r in enumerate(short_top, 1):
            f_txt = "—" if r.get("okx_funding_pct") is None else f"{float(r['okx_funding_pct']):+.4f}"
            L.append(f"| {i} | {r.get('coin')} | {float(r.get('score_short') or 0):.1f} | {float(r.get('chg24') or 0):+.1f}% | "
                     f"{float(r.get('rs_pct') or 0):+.1f} | {float(r.get('wpi5') or 0):.1f} | {float(r.get('vol_ratio') or 0):.1f}x | "
                     f"{f_txt} | ${float(r.get('okx_oi_usd') or 0):,.0f} | {float(r.get('okx_spread_pct') or 0):.3f}% | "
                     f"{'통과' if r.get('funding_ok') else '제외(숏스퀴즈)'} |")
        L.append("")
    L.append("## 5. 매매방식 (요약)")
    L.append("")
    L.append(strategy_summary(cfg))
    L.append("")
    L.append(f"- 스캔 데이터 기준: VPD 스캔 {vpd_asof_str(state)}")
    L.append(f"- 다음 정기 실행: 매일 07:30 KST (그 사이에도 실행하면 손절·트레일링이 갱신됨)")
    L.append(f"- 목표까지 남은 수익: {won(max(target - equity, 0))} ({max(100.0 - cum_pct, 0):.2f}%p) · 탈락(0원)까지 여유 {won(equity)}")
    L.append("")
    return "\n".join(L)


def vpd_asof_str(state: dict) -> str:
    return str(state.get("meta", {}).get("vpd_asof_kst") or "확인 불가")


# --------------------------------------------------------------------------
# 메인 사이클
# --------------------------------------------------------------------------
def run_cycle(cfg: dict, args) -> int:
    out_dir = Path(args.state_dir).resolve() if args.state_dir else BASE_DIR
    now = to_kst(args.as_of) if args.as_of else now_kst()
    state_path = out_dir / cfg["paths"]["state"]
    trades_path = out_dir / cfg["paths"]["trades"]
    equity_path = out_dir / cfg["paths"]["equity_curve"]
    briefing_path = out_dir / cfg["paths"]["briefing"]

    state = load_state(state_path, cfg, now)
    md = MarketData(cfg)

    # ---- 1. 시장 데이터 ----
    markets = md.krw_markets()
    tickers = md.tickers(markets)
    btc_tick = tickers.get("KRW-BTC")
    if not btc_tick:
        print("KRW-BTC 시세를 가져올 수 없습니다.", file=sys.stderr)
        return 2
    btc_candles = md.daily_candles("KRW-BTC", 30)
    btc_completed = btc_candles[:-1]
    btc_price = float(btc_tick["trade_price"])
    regime = compute_btc_regime(cfg, btc_price, btc_tick, btc_completed)
    refs = {"binance": md.binance_ref(), "bithumb": md.bithumb_ref()}
    # v1.1.0: Bithumb·Binance 24h 맵 (BTC 대비 상대강도 교차 확인, 실패 시 Upbit 단독 RS로 진행)
    venue_maps = {"binance": md.binance_24h_map(), "bithumb": md.bithumb_24h_map(),
                  "btc_chg24": {"binance": refs["binance"]["btc_chg24_pct"] if refs.get("binance") else None,
                                "bithumb": refs["bithumb"]["btc_chg24_pct"] if refs.get("bithumb") else None}}

    # ---- 2. 기존 포지션 평가·리스크 갱신 ----
    trades: list[dict] = []
    note_parts: list[str] = []

    # ---- 2-0. v1.3.0: OKX 공개 데이터·USDT/KRW 환율 (실패해도 현물 사이클은 계속) ----
    pk = cfg.get("perp") or {}
    perp_on = bool(pk.get("enabled", False))
    fx_info = md.usdt_krw()
    if fx_info:
        fx = float(fx_info["fx_krw"])
        state["perp_fx_krw"] = fx
    else:
        fx = float(state.get("perp_fx_krw") or 0.0)
    okx_swaps = md.okx_swaps() if perp_on else None
    okx_tickers = md.okx_swap_tickers() if perp_on else None
    okx_oi = md.okx_open_interest() if perp_on else None
    okx_ok = bool(okx_swaps and okx_tickers and okx_oi)
    if perp_on and not okx_ok:
        trades.append({"type": "event", "ts_kst": iso_kst(now), "side": "HOLD", "event": "OKX_DATA_FALLBACK",
                       "detail": "OKX 공개 데이터 일부 조회 실패 — 이번 회차 신규 perp 진입 보류(기존 포지션 평가·청산은 계속)"})

    if state["meta"]["status"] == "ACTIVE":
        # (a) BTC 급락 → 전량 청산
        if regime["regime"] == "CRASH" and cfg["risk"].get("crash_liquidate", True) and state["positions"]:
            for pos in list(state["positions"]):
                px = float(tickers[pos["market"]]["trade_price"]) if pos["market"] in tickers else float(pos.get("last_price", pos["entry_price"]))
                execute_sell(state, pos, px, 1.0, "BTC_CRASH_GUARD", now, cfg, trades, note="BTC 급락 국면 방어 청산")
        else:
            prev_run = parse_kst(state["meta"].get("last_run_kst"))
            ib_cfg = (cfg["risk"].get("intrabar") or {})
            ib_enabled = bool(ib_cfg.get("enabled", False))
            ib_base_count = int(ib_cfg.get("minute_count", 60) or 60)
            for pos in list(state["positions"]):
                t = tickers.get(pos["market"])
                if not t:
                    continue
                px = float(t["trade_price"])
                done_intrabar = False
                # v1.2.0 장중 1분봉 체결(전방 한정): 보유 종목만 직전 회차 이후~현재 분봉을 시간순 순회
                if ib_enabled:
                    since = prev_run if prev_run is not None else (now - timedelta(minutes=ib_base_count))
                    opened = to_kst(pos["opened_at_kst"]) if pos.get("opened_at_kst") else None
                    if opened is not None and opened > since:
                        since = opened
                    gap_min = max(0, int((to_kst(now) - since).total_seconds() // 60) + 1)
                    count = min(200, max(ib_base_count, gap_min + 2))
                    if gap_min + 1 > count:
                        msg = f"{pos['market']} 1분봉 구간({gap_min}분)이 조회 한도 {count}분을 초과 — 최근 {count}분만 검사"
                        print(f"[WARN] {msg}", file=sys.stderr)
                        trades.append({"type": "event", "ts_kst": iso_kst(now), "side": "HOLD",
                                       "event": "INTRABAR_RANGE_CAPPED", "detail": msg})
                    try:
                        minutes = md.minute_candles(pos["market"], count=count, to=now)
                    except Exception as e:  # noqa: BLE001
                        msg = f"{pos['market']} 1분봉 조회 실패 → 스냅샷 가격으로 대체: {e}"
                        print(f"[WARN] {msg}", file=sys.stderr)
                        trades.append({"type": "event", "ts_kst": iso_kst(now), "side": "HOLD",
                                       "event": "INTRABAR_FALLBACK", "detail": msg})
                    else:
                        for res in evaluate_intrabar_sequence(pos, minutes, since, now, cfg):
                            execute_sell(
                                state, pos, res["price"], res["fraction"], res["reason"], now, cfg, trades,
                                note=f"장중 1분봉 트리거 {res['trigger_kst']} ({res['fill_basis']})",
                                intrabar=True, trigger_kst=res["trigger_kst"], fill_basis=res["fill_basis"])
                            done_intrabar = True
                if done_intrabar:
                    continue
                update_risk_levels(pos, px, cfg)
                plan = plan_exit(pos, px, now, cfg)
                if not plan:
                    continue
                fraction, reason = plan
                execute_sell(state, pos, px, fraction, reason, now, cfg, trades)
                if reason == "TAKE_PROFIT_1":
                    pos["tp1_done"] = True
                elif reason == "TAKE_PROFIT_2":
                    pos["tp2_done"] = True

    # ---- 2-1. v1.3.0: OKX 무기한선물 포지션 관리 (펀딩 정산 → 1분봉 종가확인 손절/TP1 → 스냅샷 청산) ----
    perp_marks: dict[str, float] = {}
    if perp_on and state.get("perp_positions"):
        prev_run_perp = parse_kst(state["meta"].get("last_run_kst"))
        since_ms = int(prev_run_perp.timestamp() * 1000) if prev_run_perp is not None else int((now - timedelta(minutes=60)).timestamp() * 1000)
        now_ms = int(to_kst(now).timestamp() * 1000)
        for pos in list(state.get("perp_positions", [])):
            inst = pos["inst_id"]
            mk = md.okx_mark_price(inst)
            if mk is None:
                mk = float(pos.get("mark_px_usdt") or pos["entry_px_eff_usdt"])
            perp_marks[inst] = mk
            mins = md.okx_candles(inst, "1m", 300)
            hist = md.okx_funding_history(inst)
            if hist:
                def _px_lookup(ft, _mins=mins, _fb=float(pos["entry_px_eff_usdt"])):
                    if not _mins:
                        return _fb
                    cs = [c["c"] for c in _mins if c["ts"] <= ft]
                    return cs[-1] if cs else _fb
                added = settle_perp_funding(pos, hist, now_ms, _px_lookup)
                if abs(added) > 0:
                    trades.append({"type": "event", "ts_kst": iso_kst(now), "side": "HOLD", "event": "PERP_FUNDING",
                                   "market": "OKX:" + inst, "coin": pos["coin"],
                                   "funding_usdt": round(added, 8), "funding_krw": round(added * fx, 1),
                                   "detail": f"{pos['coin']} 펀딩 정산 {added:+.6f} USDT ({added * fx:+,.1f}원)"})
            exited = False
            if mins:
                for res in evaluate_perp_intrabar_sequence(pos, mins, since_ms, now_ms, cfg):
                    trig_kst = iso_kst(datetime.fromtimestamp(res["trigger_ms"] / 1000.0, KST))
                    perp_close(state, pos, res["price"], res["fraction"], fx, now, cfg, trades, res["reason"],
                               note=f"OKX 1분봉 트리거 {trig_kst} ({res['fill_basis']})",
                               intrabar=True, trigger_ms=res["trigger_ms"], fill_basis=res["fill_basis"])
                    exited = True
            if exited:
                continue
            update_perp_risk(pos, mk, cfg)
            plan = plan_perp_exit(pos, mk, now, cfg)
            if plan:
                frac, reason = plan
                perp_close(state, pos, mk, frac, fx, now, cfg, trades, reason, fill_basis="snapshot_mark")
                if reason == "TAKE_PROFIT_1":
                    pos["tp1_done"] = True

    # ---- 3. 후보 스캔 ----
    vpd = load_vpd(cfg)
    state["meta"]["vpd_asof_kst"] = vpd.get("asof_kst")
    state["meta"]["engine_version"] = cfg["version"]
    # (A) VPD 스캔 나이에 따라 가중치 결정 (18h 이상 낡으면 VPD 감가·실시간 신호로 재분배)
    sig_state = resolve_signal_weights(cfg, vpd.get("asof_kst"), now, bool(vpd.get("available")))
    weights = sig_state["weights"]
    btc_views = {"upbit": round(float(regime["chg24_pct"]), 2)}
    if refs.get("binance"):
        btc_views["binance"] = round(float(refs["binance"]["btc_chg24_pct"]), 2)
    if refs.get("bithumb"):
        btc_views["bithumb"] = round(float(refs["bithumb"]["btc_chg24_pct"]), 2)
    signal_state = {
        "ts_kst": iso_kst(now), "engine_version": cfg["version"],
        "vpd_asof_kst": vpd.get("asof_kst"), "vpd_age_hours": sig_state["vpd_age_hours"],
        "vpd_stale": sig_state["vpd_stale"], "vpd_max_age_hours": sig_state["vpd_max_age_hours"],
        "weight_profile": sig_state["profile"], "applied_weights": weights,
        "base_weights": dict(cfg["signal"]["weights"]),
        "stale_weights": dict((cfg["signal"].get("stale_vpd") or {}).get("stale_weights") or {}),
        "btc_chg24_by_venue": btc_views,
        "btc_trend_aligned": btc_trend_alignment(btc_views),
    }
    state["signal_state"] = signal_state
    scan_rows = build_candidates(md, cfg, tickers, vpd, now, btc_chg24=regime["chg24_pct"],
                                 venue_maps=venue_maps, weights=weights)
    scan_rows.sort(key=lambda r: -r.get("score", 0))
    passed = [r for r in scan_rows if r.get("passed")]
    if args.scan_only:
        print(f"[scan-only] {fmt_kst(now)} · BTC {regime['regime']} · 후보 {len(scan_rows)} · 기준통과 {len(passed)} · "
              f"가중치 {signal_state['weight_profile']} (VPD {signal_state['vpd_age_hours']}h 경과)")
        print(f"{'coin':10s} {'score':>6s} {'vpd':>4s} {'wpi5':>6s} {'vwpi':>6s} {'rs%p':>7s} {'val24억':>8s} {'24h%':>7s} {'volx':>5s} {'spread':>7s}  status / rejects")
        for r in scan_rows[:30]:
            print(f"{r['coin']:10s} {r['score']:6.1f} {r['vpd']:4.0f} {r['wpi5']:6.1f} {r['vwpi5']:6.1f} {r.get('rs_pct', 0):+7.1f} {r['val24_krw']/1e8:8.1f} "
                  f"{r['chg24']:+7.2f} {r['vol_ratio']:5.1f} {str(r.get('spread_pct')):>7s}  {r['wick_status']} {'OK' if r['passed'] else ','.join(r['rejects'])}")
        return 0

    # ---- 4. 신규 진입 (+ v1.1.0 정체 슬롯 로테이션) ----
    bought: list[dict] = []
    rotated: list[dict] = []
    if state["meta"]["status"] == "ACTIVE" and regime["regime"] != "CRASH":
        tbl = regime["table"]
        max_pos = int(tbl["max_positions"])
        slot_pct = float(tbl["slot_pct"])
        max_exp_pct = float(tbl["max_exposure_pct"])
        rk = cfg["risk"]
        sig = cfg["signal"]
        cooldowns = state.get("cooldowns", {})
        # 만료된 쿨다운 정리
        for m in list(cooldowns):
            if to_kst(cooldowns[m]) <= now:
                cooldowns.pop(m, None)

        # (C) 정체 슬롯 로테이션: 슬롯이 정확히 가득 찼고(len == max_pos) 더 강한 대기 후보가 있을 때만 보수적으로 교체
        #     v1.3.1: 국면 하향으로 상한 초과 보유(len > max_pos)가 된 상태에서는 매도 후 교체 매수가 불가능하므로
        #     로테이션을 발동하지 않는다(강제 축소 없이 기존 청산 규칙으로만 자연 축소).
        if rotation_allowed(len(state["positions"]), max_pos):
            for pos, cand in plan_rotation(state, passed, tickers, now, cfg):
                t = tickers.get(pos["market"])
                if not t:
                    continue
                px = float(t["trade_price"])
                rec = execute_sell(
                    state, pos, px, 1.0, "SLOT_ROTATION", now, cfg, trades,
                    note=(f"정체 슬롯 교체 → {cand['coin']} 대기 "
                          f"(보유 진입점수 {float(pos.get('score', 0.0)):.1f} / 대기 점수 {float(cand['score']):.1f})"))
                rotated.append(rec)

        equity_now = float(state["cash_krw"]) + sum(
            p["qty"] * float(tickers.get(p["market"], {}).get("trade_price", p.get("last_price", p["entry_price"])))
            for p in state["positions"])
        invested_now = equity_now - float(state["cash_krw"])
        held = {p["market"] for p in state["positions"]}

        for cand in passed:
            if len(state["positions"]) >= max_pos:
                break
            m = cand["market"]
            if m in held or m in cooldowns:
                continue
            budget_exp = equity_now * max_exp_pct / 100.0 - invested_now
            cash_avail = float(state["cash_krw"]) - equity_now * rk["min_cash_floor_pct"] / 100.0
            # 점수 기반 확신 배수 (하한 conviction_floor ~ 1.0)
            conv = rk.get("conviction_floor", 0.7) + (1.0 - rk.get("conviction_floor", 0.7)) * clamp(
                (cand["score"] - sig["min_entry_score"]) / max(85.0 - sig["min_entry_score"], 1.0), 0.0, 1.0)
            weight_pct = min(slot_pct * conv, rk["max_single_weight_pct"])
            amount = min(equity_now * weight_pct / 100.0, budget_exp, cash_avail)
            if amount < rk["min_order_krw"]:
                continue
            price = float(tickers[m]["trade_price"])
            rec = execute_buy(state, cand, price, amount, now, cfg, regime["regime"], trades)
            bought.append(rec)
            held.add(m)
            invested_now += amount
            equity_now = float(state["cash_krw"]) + invested_now  # 근사 갱신 (체결 직후)
            # 실제 평가: 현금 + 보유 평가액
            equity_now = float(state["cash_krw"]) + sum(
                p["qty"] * float(tickers.get(p["market"], {}).get("trade_price", p.get("last_price", p["entry_price"])))
                for p in state["positions"])

    # ---- 4-1. v1.3.0: OKX 무기한선물 숏 진입 (현물 진입 후 남은 현금으로만 — 강제 현물 매도 없음) ----
    perp_opened: list[dict] = []
    if perp_on and okx_ok and fx > 0:
        sc_cfg = (pk.get("short") or {})
        shorts = build_short_candidates(md, cfg, scan_rows, okx_swaps, okx_tickers, okx_oi) if sc_cfg.get("enabled", False) else []
        short_ok: list[dict] = []
        for c in shorts[:12]:
            fr = md.okx_funding_rate(c["okx_inst"])
            if fr is None:
                continue
            c["okx_funding_pct"] = round(fr["funding_rate_pct"], 4)
            c["okx_funding_time_ms"] = fr["funding_time_ms"]
            c["funding_ok"] = fr["funding_rate_pct"] >= float(sc_cfg.get("min_funding_pct", -0.02))
            if c["funding_ok"]:
                short_ok.append(c)
        short_top = [{k: c.get(k) for k in ("coin", "score_short", "chg24", "rs_pct", "wpi5", "vol_ratio",
                                           "okx_inst", "okx_funding_pct", "okx_oi_usd", "okx_spread_pct", "funding_ok")}
                     for c in shorts[:5]]
        state.setdefault("signal_state", {})["short_top"] = short_top
        if state["meta"]["status"] == "ACTIVE" and short_ok:
            max_perp = int(pk.get("max_positions", 2))
            for c in short_ok:
                if len(state["perp_positions"]) >= max_perp:
                    break
                if any(p["coin"] == c["coin"] for p in state["perp_positions"]):
                    continue
                spot_val = sum(p["qty"] * float(tickers.get(p["market"], {}).get("trade_price", p.get("last_price", p["entry_price"])))
                               for p in state["positions"])
                pv = mark_perp(state, perp_marks, fx)
                total_eq = float(state["cash_krw"]) + spot_val + pv["perp_equity_krw"]
                margin_used_krw = pv["margin_usdt"] * fx
                room = min(total_eq * float(pk["margin_pct_per_slot"]) / 100.0,
                           total_eq * float(pk["max_total_margin_pct"]) / 100.0 - margin_used_krw)
                cash_avail = float(state["cash_krw"]) - total_eq * float(cfg["risk"]["min_cash_floor_pct"]) / 100.0
                cap = min(room, cash_avail)
                if cap <= 0:
                    break
                mmr = None
                tiers = md.okx_position_tiers(c["okx_inst"].rsplit("-SWAP", 1)[0])
                if tiers:
                    try:
                        t1 = next((t for t in tiers if str(t.get("tier")) == "1"), tiers[0])
                        mmr = float(t1.get("mmr"))
                    except (TypeError, ValueError, IndexError):
                        mmr = None
                rec = perp_open(state, c, float(c["okx_last"]), fx, cap, now, cfg, trades, mmr=mmr)
                if rec:
                    perp_opened.append(rec)
                    perp_marks[c["okx_inst"]] = float(c["okx_last"])

    # ---- 5. 평가·낙폭·상태 ----
    mtm = mark_equity(state, tickers)
    perp_val = (mark_perp(state, perp_marks, fx) if (perp_on and fx > 0) else
                {"perp_equity_krw": 0.0, "margin_usdt": 0.0, "unrealized_usdt": 0.0, "funding_usdt": 0.0,
                 "notional_usd": 0.0, "notional_krw": 0.0, "detail": []})
    equity = mtm["equity_krw"] + perp_val["perp_equity_krw"]
    invested = mtm["invested_krw"]
    state["perp_equity_krw"] = round(perp_val["perp_equity_krw"], 1)
    state["last_equity_krw"] = round(equity, 1)
    state["last_invested_krw"] = round(invested, 1)
    state["peak_equity_krw"] = max(float(state.get("peak_equity_krw", equity)), equity)
    dd = (equity / state["peak_equity_krw"] - 1.0) * 100.0 if state["peak_equity_krw"] > 0 else 0.0
    state["mdd_pct"] = round(min(float(state.get("mdd_pct", 0.0)), dd), 2)

    comp = cfg["competition"]
    target = float(comp["target_equity_krw"])
    meta = state["meta"]
    meta["last_run_kst"] = iso_kst(now)
    meta["runs"] = int(meta.get("runs", 0)) + 1

    if meta["status"] == "ACTIVE":
        apply_status(state, equity, now, cfg)

    sold = [t for t in trades if t["side"] == "SELL"]
    perp_closed = [t for t in trades if t.get("side") in ("SHORT_CLOSE", "LONG_CLOSE")]
    note = describe_decision(scan_rows, passed, bought, sold, regime, state, cfg,
                             perp_opened=perp_opened, perp_closed=perp_closed)
    if not trades:
        trades.append({"type": "decision", "ts_kst": iso_kst(now), "side": "HOLD", "event": "NO_TRADE",
                       "detail": note})

    # ---- 6. 기록 ----
    briefing = build_briefing(state, now, cfg, regime, refs, scan_rows, passed, trades, note)
    state["last_briefing"] = {
        "ts_kst": iso_kst(now), "equity_krw": round(equity, 1),
        "cum_return_pct": round((equity / float(comp["initial_capital_krw"]) - 1.0) * 100.0, 2),
        "cash_krw": round(float(state["cash_krw"]), 1),
        "positions": [{"coin": p["coin"], "weight_pct": round(p["qty"] * float(p.get("last_price", p["entry_price"])) / equity * 100.0, 1) if equity > 0 else 0}
                      for p in state["positions"]],
        "perp_positions": [{"coin": p["coin"], "side": p["side"],
                            "margin_krw": round(float(p["margin_usdt"]) * fx, 1),
                            "unrealized_krw": round(float(p.get("unrealized_usdt", 0.0)) * fx, 1)}
                           for p in state.get("perp_positions", [])],
        "perp_equity_krw": round(perp_val["perp_equity_krw"], 1),
        "perp_fx_krw": fx,
        "btc_regime": regime["regime"], "status": meta["status"], "decision": note,
        "weight_profile": signal_state["weight_profile"], "vpd_stale": signal_state["vpd_stale"],
        "vpd_age_hours": signal_state["vpd_age_hours"], "applied_weights": signal_state["applied_weights"],
        "btc_trend_aligned": signal_state["btc_trend_aligned"],
    }
    eq_row = {
        "ts_kst": iso_kst(now), "equity_krw": round(equity, 1), "cash_krw": round(float(state["cash_krw"]), 1),
        "invested_krw": round(invested, 1),
        "cum_return_pct": round((equity / float(comp["initial_capital_krw"]) - 1.0) * 100.0, 2),
        "drawdown_pct": round(dd, 2), "positions": len(state["positions"]) + len(state.get("perp_positions", [])),
        "btc_price_krw": round(btc_price, 1), "btc_chg24_pct": regime["chg24_pct"],
        "btc_chg3_pct": regime["chg3_pct"], "btc_ma_gap_pct": regime["ma20_gap_pct"],
        "btc_regime": regime["regime"], "note": note,
    }

    if args.dry_run:
        print(briefing)
        print("\n--- DRY-RUN: 파일을 저장하지 않았습니다 ---")
        print(json.dumps({"equity_krw": equity, "cash_krw": state["cash_krw"], "positions": len(state["positions"]),
                          "perp_positions": len(state.get("perp_positions", [])),
                          "trades": len([t for t in trades if t.get('type') == 'fill'])}, ensure_ascii=False))
        return 0

    for t in trades:
        append_jsonl(trades_path, t)
    append_equity_row(equity_path, eq_row)
    atomic_write_json(state_path, state)
    atomic_write_text(briefing_path, briefing + "\n")

    print(f"[{fmt_kst(now)}] Jene paper run 완료 | 등급 {regime['regime']} | 평가액 {won(equity)} "
          f"| 누적 {(equity / float(comp['initial_capital_krw']) - 1.0) * 100.0:+.2f}% | 보유 {len(state['positions'])}종목 "
          f"| 선물 {len(state.get('perp_positions', []))}건 "
          f"| 체결 {len([t for t in trades if t.get('type') == 'fill'])}건 | 상태 {meta['status']} "
          f"| 가중치 {signal_state['weight_profile']} (VPD {signal_state['vpd_age_hours']}h 경과)")
    print(f"저장: {state_path} / {trades_path} / {equity_path} / {briefing_path}")
    return 0


def load_config(path: str | Path = DEFAULT_CONFIG) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Jene 1-week paper trading engine (PAPER ONLY)")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--state-dir", default=None, help="출력 폴더 (기본: jene/)")
    ap.add_argument("--dry-run", action="store_true", help="파일 저장 없이 결과만 출력")
    ap.add_argument("--scan-only", action="store_true", help="후보 스캔만 출력")
    ap.add_argument("--as-of", default=None, help="기준 시각(KST ISO), 테스트용")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    return run_cycle(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
