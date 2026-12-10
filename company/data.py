"""시세, 기술적 지표, 기본 재무 데이터 (퀀트 애널리스트 역할 - AI 비용 없이 코드로 계산)."""
from __future__ import annotations

import logging
import math

import pandas as pd
import yfinance as yf

log = logging.getLogger(__name__)

MARKET = {
    "^GSPC": "S&P500", "^IXIC": "나스닥", "^DJI": "다우", "ES=F": "S&P 선물",
    "NQ=F": "나스닥 선물", "^VIX": "VIX(공포지수)", "^TNX": "미 10년물 금리", "DX-Y.NYB": "달러인덱스",
    "KRW=X": "원/달러",
}


def _fmt(x, nd=2):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x:,.{nd}f}"


def history(tickers: list[str], period: str = "1y") -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    if not tickers:
        return out
    try:
        df = yf.download(tickers, period=period, interval="1d", group_by="ticker",
                         auto_adjust=True, progress=False, threads=True, prepost=False)
    except Exception as e:  # yfinance 는 네트워크 문제를 자주 일으킨다
        log.warning("history download failed: %s", e)
        return out
    for t in tickers:
        try:
            sub = df[t] if isinstance(df.columns, pd.MultiIndex) else df
            sub = sub.dropna(subset=["Close"])
            if len(sub):
                out[t] = sub
        except KeyError:
            continue
    return out


def rsi(close: pd.Series, n: int = 14) -> float:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, float("nan"))
    return float((100 - 100 / (1 + rs)).iloc[-1])


def indicators(df: pd.DataFrame) -> dict:
    c = df["Close"]
    last = float(c.iloc[-1])
    prev = float(c.iloc[-2]) if len(c) > 1 else last
    r = {
        "price": last,
        "chg_1d": (last / prev - 1) * 100,
        "chg_1m": (last / float(c.iloc[-22]) - 1) * 100 if len(c) > 22 else float("nan"),
        "chg_3m": (last / float(c.iloc[-64]) - 1) * 100 if len(c) > 64 else float("nan"),
        "sma20": float(c.rolling(20).mean().iloc[-1]),
        "sma50": float(c.rolling(50).mean().iloc[-1]),
        "sma200": float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 else float("nan"),
        "rsi14": rsi(c),
        "hi52": float(df["High"].max()),
        "lo52": float(df["Low"].min()),
        "vol_ratio": float(df["Volume"].iloc[-1] / df["Volume"].rolling(50).mean().iloc[-1])
        if df["Volume"].rolling(50).mean().iloc[-1] else float("nan"),
        "support20": float(df["Low"].tail(20).min()),
        "resist20": float(df["High"].tail(20).max()),
    }
    r["from_hi52"] = (last / r["hi52"] - 1) * 100
    return r


def fundamentals(ticker: str) -> dict:
    try:
        i = yf.Ticker(ticker).info
    except Exception:
        return {}
    keys = {
        "name": "shortName", "sector": "sector", "mcap": "marketCap", "pe": "trailingPE",
        "fpe": "forwardPE", "peg": "trailingPegRatio", "pb": "priceToBook", "roe": "returnOnEquity",
        "margin": "profitMargins", "rev_growth": "revenueGrowth", "eps_growth": "earningsQuarterlyGrowth",
        "de": "debtToEquity", "fcf": "freeCashflow", "target": "targetMeanPrice",
        "rating": "recommendationKey",
    }
    return {k: i.get(v) for k, v in keys.items()}


def market_snapshot() -> str:
    h = history(list(MARKET), period="1mo")
    lines = []
    for t, label in MARKET.items():
        if t in h and len(h[t]) > 1:
            c = h[t]["Close"]
            lines.append(f"• {label}: {_fmt(float(c.iloc[-1]))} ({(c.iloc[-1] / c.iloc[-2] - 1) * 100:+.2f}%)")
    return "\n".join(lines) or "• 시장 데이터를 가져오지 못했습니다"


def quant_table(tickers: list[str], with_fundamentals: bool = True) -> tuple[str, dict[str, dict]]:
    """종목별 지표 표(텍스트)와 원시 수치를 반환."""
    h = history(tickers)
    rows, raw = [], {}
    for t in tickers:
        if t not in h or len(h[t]) < 30:
            continue
        ind = indicators(h[t])
        if with_fundamentals:
            ind.update(fundamentals(t))
        raw[t] = ind
        trend = "상승" if ind["price"] > ind["sma50"] > (ind["sma200"] if not math.isnan(ind["sma200"]) else 0) else (
            "하락" if ind["price"] < ind["sma50"] else "혼조")
        line = (f"{t} {ind.get('name') or ''} | 가격 {_fmt(ind['price'])} ({ind['chg_1d']:+.1f}%) | "
                f"1M {ind['chg_1m']:+.1f}% 3M {ind['chg_3m']:+.1f}% | 52주고점대비 {ind['from_hi52']:+.1f}% | "
                f"SMA20/50/200 {_fmt(ind['sma20'])}/{_fmt(ind['sma50'])}/{_fmt(ind['sma200'])} 추세:{trend} | "
                f"RSI {ind['rsi14']:.0f} | 거래량비 {_fmt(ind['vol_ratio'], 1)} | "
                f"20일 지지/저항 {_fmt(ind['support20'])}/{_fmt(ind['resist20'])}")
        if with_fundamentals and (ind.get("pe") is not None or ind.get("fpe") is not None):
            pct = lambda v: "-" if v is None else f"{v * 100:.0f}%"
            line += (f" | PER {_fmt(ind.get('pe'), 1)} 선행PER {_fmt(ind.get('fpe'), 1)} PEG {_fmt(ind.get('peg'), 2)} "
                     f"PBR {_fmt(ind.get('pb'), 1)} ROE {pct(ind.get('roe'))} 순이익률 {pct(ind.get('margin'))} "
                     f"매출성장 {pct(ind.get('rev_growth'))} 분기EPS성장 {pct(ind.get('eps_growth'))} "
                     f"부채비율 {_fmt(ind.get('de'), 0)} 애널목표가 {_fmt(ind.get('target'))} ({ind.get('rating') or '-'})")
        rows.append(line)
    return "\n".join(rows), raw


def momentum_screen(universe: list[str], top: int = 5) -> list[str]:
    """유니버스에서 추세가 강한 종목을 고른다: 50/200일선 위 + 3개월 수익률 상위 + RSI 과열 아님."""
    h = history(universe)
    scored = []
    for t, df in h.items():
        if len(df) < 200:
            continue
        ind = indicators(df)
        if ind["price"] > ind["sma50"] > ind["sma200"] and ind["rsi14"] < 75:
            scored.append((ind["chg_3m"] + 0.5 * ind["chg_1m"], t))
    return [t for _, t in sorted(scored, reverse=True)[:top]]


def last_prices(tickers: list[str]) -> dict[str, dict]:
    """가격 감시용 현재가와 전일 종가."""
    out = {}
    if not tickers:
        return out
    try:
        df = yf.download(tickers, period="5d", interval="1m", group_by="ticker",
                         prepost=True, progress=False, threads=True, auto_adjust=False)
        daily = yf.download(tickers, period="5d", interval="1d", group_by="ticker",
                            progress=False, threads=True, auto_adjust=False)
    except Exception as e:
        log.warning("price fetch failed: %s", e)
        return out
    for t in tickers:
        try:
            m = (df[t] if isinstance(df.columns, pd.MultiIndex) else df)["Close"].dropna()
            d = (daily[t] if isinstance(daily.columns, pd.MultiIndex) else daily)["Close"].dropna()
            if not len(m) or len(d) < 2:
                continue
            last = float(m.iloc[-1])
            # 오늘 일봉이 이미 생겼으면 그 전날, 아니면 마지막 일봉이 전일 종가
            today = m.index[-1].date()
            prev_close = float(d.iloc[-2]) if d.index[-1].date() == today else float(d.iloc[-1])
            out[t] = {"price": last, "prev_close": prev_close, "chg": (last / prev_close - 1) * 100}
        except (KeyError, IndexError):
            continue
    return out
