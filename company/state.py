"""회사 장부: 현금, 보유 종목, 관심 종목, 감시 기준, 최근 회의 결론.

공개 저장소에 올라가므로 PORTFOLIO_KEY 로 암호화해 state/company.enc 에 저장한다.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import subprocess
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
ENC = ROOT / "state" / "company.enc"
PLAIN = ROOT / "state" / "company.json"   # 키가 없을 때(로컬 테스트) 사용, git 에는 안 올라감


def set_mode(mode: str):
    """거래 모드마다 장부를 따로 둔다 (가상 계좌와 실계좌가 섞이지 않게)."""
    global ENC, PLAIN
    ENC = ROOT / "state" / f"company-{mode}.enc"
    PLAIN = ROOT / "state" / f"company-{mode}.json"

DEFAULT = {
    "cash": 500.0,
    "deposits": 500.0,          # 총 입금액 (수익률 계산용)
    "holdings": {},             # {"NVDA": {"qty": 1.2, "avg": 120.0}}
    "watchlist": [],
    "levels": {},               # {"NVDA": {"action": "buy", "buy_below":..., "target":..., "stop":...}}
    "trades": [],
    "memos": [],                # 최근 회의 결론 요약
    "equity_history": [],       # 일별 총자산과 S&P500 (성과 비교용)
}


def _fernet() -> Fernet | None:
    key = os.environ.get("PORTFOLIO_KEY", "").strip()
    if not key:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def load() -> dict:
    f = _fernet()
    try:
        if f and ENC.exists():
            return {**DEFAULT, **json.loads(f.decrypt(ENC.read_bytes()))}
        if PLAIN.exists():
            return {**DEFAULT, **json.loads(PLAIN.read_text())}
    except InvalidToken:
        raise RuntimeError("PORTFOLIO_KEY 가 저장된 장부와 맞지 않아요. 키를 바꿨다면 state/company.enc 를 지우세요.")
    return json.loads(json.dumps(DEFAULT))


def save(s: dict, push: bool = True):
    s["memos"] = s["memos"][-6:]
    s["trades"] = s["trades"][-200:]
    data = json.dumps(s, ensure_ascii=False, indent=1).encode()
    f = _fernet()
    ENC.parent.mkdir(exist_ok=True)
    if f:
        ENC.write_bytes(f.encrypt(data))
        if push and os.environ.get("GITHUB_ACTIONS"):
            _git_push()
    else:
        PLAIN.write_bytes(data)


def _git_push():
    cmds = [
        ["git", "config", "user.name", "ai-invest-company"],
        ["git", "config", "user.email", "actions@users.noreply.github.com"],
        ["git", "add", "state/"],
        ["git", "commit", "-m", f"장부 업데이트 {datetime.utcnow():%Y-%m-%d %H:%M} UTC"],
        ["git", "pull", "--rebase", "-X", "theirs"],
        ["git", "push"],
    ]
    for c in cmds:
        r = subprocess.run(c, cwd=ROOT, capture_output=True, text=True)
        if r.returncode and c[1] != "commit":
            log.warning("git %s failed: %s", c[1], r.stderr.strip())


def summary(s: dict, prices: dict[str, float] | None = None) -> str:
    prices = prices or {}
    lines = [f"💵 현금: ${s['cash']:,.2f}"]
    total = s["cash"]
    for t, h in s["holdings"].items():
        p = prices.get(t)
        if p:
            val = h["qty"] * p
            total += val
            lines.append(f"• {t}: {h['qty']:g}주, 평단 ${h['avg']:.2f}, 현재 ${p:.2f} "
                         f"({(p / h['avg'] - 1) * 100:+.1f}%), 평가액 ${val:,.2f}")
        else:
            total += h["qty"] * h["avg"]
            lines.append(f"• {t}: {h['qty']:g}주, 평단 ${h['avg']:.2f}")
    if not s["holdings"]:
        lines.append("• 보유 종목 없음")
    ret = (total / s["deposits"] - 1) * 100 if s["deposits"] else 0
    lines.append(f"📊 총자산 약 ${total:,.2f} (총 입금 ${s['deposits']:,.2f} 대비 {ret:+.1f}%)")
    if s["watchlist"]:
        lines.append("👀 관심 종목: " + ", ".join(s["watchlist"]))
    return "\n".join(lines)


def record_trade(s: dict, side: str, ticker: str, qty: float, price: float) -> str:
    ticker = ticker.upper()
    amt = qty * price
    if side == "buy":
        h = s["holdings"].get(ticker, {"qty": 0.0, "avg": 0.0})
        new_qty = h["qty"] + qty
        h["avg"] = (h["qty"] * h["avg"] + amt) / new_qty
        h["qty"] = round(new_qty, 6)
        s["holdings"][ticker] = h
        s["cash"] -= amt
        lv = s["levels"].setdefault(ticker, {})
        if not lv.get("stop"):
            lv["stop"] = round(price * 0.92, 2)   # 기본 손절 -8%
        lv["action"] = "hold"
    else:
        h = s["holdings"].get(ticker)
        if not h or h["qty"] < qty - 1e-9:
            return f"⚠️ 장부상 {ticker} 보유 수량이 부족해요."
        pnl = (price - h["avg"]) * qty
        h["qty"] = round(h["qty"] - qty, 6)
        s["cash"] += amt
        if h["qty"] <= 1e-6:
            del s["holdings"][ticker]
            s["levels"].pop(ticker, None)
        s["trades"].append({"t": datetime.utcnow().isoformat(), "side": side, "ticker": ticker,
                            "qty": qty, "price": price, "pnl": round(pnl, 2)})
        return f"✅ {ticker} {qty:g}주 매도 기록 (${price:.2f}), 실현손익 ${pnl:+.2f}"
    s["trades"].append({"t": datetime.utcnow().isoformat(), "side": side, "ticker": ticker,
                        "qty": qty, "price": price})
    return f"✅ {ticker} {qty:g}주 매수 기록 (${price:.2f}), 손절 감시가 ${s['levels'][ticker]['stop']}"
