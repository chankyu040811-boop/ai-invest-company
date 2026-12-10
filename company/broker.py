"""주문 실행.

모드 (config.yaml 의 trading.mode)
- manual      : 주문하지 않음. AI 가 추천만 하고 대표가 직접 주문 후 /buy, /sell 로 기록.
- sim         : 가상 계좌. AI 가 스스로 가상 주문을 내고 체결 여부를 시세로 판정. 증권사 계좌 불필요.
- kis_paper   : 한국투자증권 '모의투자' 계좌로 자동 주문 (실제 돈 아님).
- kis_approve : 한국투자증권 실계좌. 주문마다 텔레그램 버튼으로 대표 승인을 받아야 실행.
- kis_auto    : 한국투자증권 실계좌. 안전장치 안에서 자동 주문.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone

import requests
import yfinance as yf

from . import state as st

log = logging.getLogger(__name__)

REAL = "https://openapi.koreainvestment.com:9443"
MOCK = "https://openapivts.koreainvestment.com:29443"

# 한국투자증권 해외주식 tr_id (모의 매도는 VTTT1001U 로 규칙이 다르니 주의)
TR = {
    "real": {"buy": "TTTT1002U", "sell": "TTTT1006U", "balance": "TTTS3012R", "psamount": "TTTS3007R"},
    "mock": {"buy": "VTTT1002U", "sell": "VTTT1001U", "balance": "VTTS3012R", "psamount": "VTTS3007R"},
}
YF_EXCH = {"NMS": "NASD", "NGM": "NASD", "NCM": "NASD", "NAS": "NASD", "NASDAQ": "NASD",
           "NYQ": "NYSE", "NYS": "NYSE", "NYSE": "NYSE",
           "ASE": "AMEX", "PCX": "AMEX", "AMEX": "AMEX", "BTS": "AMEX", "NYSEARCA": "AMEX"}


def exchange_of(ticker: str, s: dict) -> str:
    cache = s.setdefault("exch_cache", {})
    if ticker in cache:
        return cache[ticker]
    code = "NASD"
    try:
        code = YF_EXCH.get(yf.Ticker(ticker).fast_info.get("exchange", ""), "NASD")
    except Exception:
        pass
    cache[ticker] = code
    return code


class KIS:
    def __init__(self, mock: bool, s: dict):
        self.mock = mock
        self.base = MOCK if mock else REAL
        self.tr = TR["mock" if mock else "real"]
        self.key = os.environ["KIS_APP_KEY"]
        self.secret = os.environ["KIS_APP_SECRET"]
        acct = os.environ["KIS_ACCOUNT"].replace("-", "").strip()   # 예: 12345678-01
        self.cano, self.prdt = acct[:8], acct[8:10] or "01"
        self.s = s

    def _token(self) -> str:
        # 토큰은 하루 유효, 발급은 분당 1회 제한이라 장부(암호화)에 저장해 재사용
        t = self.s.get("kis_token", {})
        if t.get("mock") == self.mock and t.get("exp", 0) > time.time() + 600:
            return t["token"]
        r = requests.post(f"{self.base}/oauth2/tokenP", timeout=20, json={
            "grant_type": "client_credentials", "appkey": self.key, "appsecret": self.secret})
        d = r.json()
        if "access_token" not in d:
            raise RuntimeError(f"한국투자증권 토큰 발급 실패: {d}")
        self.s["kis_token"] = {"token": d["access_token"], "mock": self.mock,
                               "exp": time.time() + int(d.get("expires_in", 86400))}
        st.save(self.s)
        return d["access_token"]

    def _headers(self, tr_id: str) -> dict:
        return {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {self._token()}",
                "appkey": self.key, "appsecret": self.secret, "tr_id": tr_id, "custtype": "P"}

    def order(self, side: str, ticker: str, qty: int, limit: float) -> tuple[bool, str]:
        body = {"CANO": self.cano, "ACNT_PRDT_CD": self.prdt, "OVRS_EXCG_CD": exchange_of(ticker, self.s),
                "PDNO": ticker, "ORD_QTY": str(int(qty)), "OVRS_ORD_UNPR": f"{limit:.2f}",
                "ORD_SVR_DVSN_CD": "0", "ORD_DVSN": "00"}   # 지정가
        if side == "sell":
            body["SLL_TYPE"] = "00"
        r = requests.post(f"{self.base}/uapi/overseas-stock/v1/trading/order", timeout=20,
                          headers=self._headers(self.tr[side]), json=body)
        d = r.json()
        ok = d.get("rt_cd") == "0"
        return ok, (f"주문번호 {d.get('output', {}).get('ODNO')}" if ok else d.get("msg1", str(d)))

    def balance(self) -> tuple[dict, float | None]:
        """(보유종목, 주문가능 달러) 반환."""
        holdings = {}
        for ex in ("NASD", "NYSE", "AMEX"):
            r = requests.get(f"{self.base}/uapi/overseas-stock/v1/trading/inquire-balance", timeout=20,
                             headers=self._headers(self.tr["balance"]),
                             params={"CANO": self.cano, "ACNT_PRDT_CD": self.prdt, "OVRS_EXCG_CD": ex,
                                     "TR_CRCY_CD": "USD", "CTX_AREA_FK200": "", "CTX_AREA_NK200": ""})
            d = r.json()
            for o in d.get("output1", []) or []:
                q = float(o.get("ovrs_cblc_qty") or 0)
                if q > 0:
                    holdings[o["ovrs_pdno"]] = {"qty": q, "avg": float(o.get("pchs_avg_pric") or 0)}
            time.sleep(0.6 if self.mock else 0.1)   # 모의투자는 초당 호출 제한이 낮다
        cash = None
        try:
            r = requests.get(f"{self.base}/uapi/overseas-stock/v1/trading/inquire-psamount", timeout=20,
                             headers=self._headers(self.tr["psamount"]),
                             params={"CANO": self.cano, "ACNT_PRDT_CD": self.prdt, "OVRS_EXCG_CD": "NASD",
                                     "OVRS_ORD_UNPR": "1", "ITEM_CD": "AAPL"})
            cash = float(r.json().get("output", {}).get("ovrs_ord_psbl_amt") or 0)
        except Exception as e:
            log.warning("psamount failed: %s", e)
        return holdings, cash


class Broker:
    """모드에 따라 주문을 처리하고, 안전장치를 검사한다."""

    def __init__(self, cfg: dict, s: dict, tg):
        self.cfg = cfg["trading"]
        self.mode = self.cfg["mode"]
        self.s, self.tg = s, tg
        self.kis = None
        if self.mode.startswith("kis_"):
            self.kis = KIS(mock=self.mode == "kis_paper", s=s)
        self.s.setdefault("pending", [])     # 승인 대기 / 가상 미체결 주문
        self.s.setdefault("halted", False)
        self.s.setdefault("day", {})
        self._seq = int(time.time())

    @property
    def is_auto(self) -> bool:
        return self.mode in ("sim", "kis_paper", "kis_auto")

    @property
    def whole_shares(self) -> bool:
        return self.mode.startswith("kis_")   # 증권사 API 는 소수점 주문 불가

    def label(self) -> str:
        return {"manual": "수동 (추천만)", "sim": "가상 계좌 시뮬레이션", "kis_paper": "한국투자증권 모의투자",
                "kis_approve": "실계좌 · 버튼 승인", "kis_auto": "실계좌 · 자동"}[self.mode]

    # ── 안전장치 ──
    def start_day(self, equity: float):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.s["day"].get("date") != today:
            self.s["day"] = {"date": today, "start_equity": equity, "orders": 0, "spent": 0.0}

    def check(self, o: dict, price: float | None, equity: float) -> str | None:
        c = self.cfg
        if self.s["halted"]:
            return "거래 정지 상태 (/resume 으로 해제)"
        d = self.s["day"]
        if d.get("orders", 0) >= c["max_orders_per_day"]:
            return f"하루 주문 한도 {c['max_orders_per_day']}건 초과"
        amt = o["qty"] * o["limit"]
        if o["side"] == "buy":
            if amt > c["max_order_usd"]:
                return f"1회 주문 한도 ${c['max_order_usd']} 초과 (${amt:.0f})"
            if amt > self.s["cash"] + 0.01:
                return f"현금 부족 (필요 ${amt:.2f}, 보유 ${self.s['cash']:.2f})"
            start = d.get("start_equity") or equity
            if start and (equity / start - 1) * 100 <= -c["daily_loss_limit_pct"]:
                return f"오늘 손실 {c['daily_loss_limit_pct']}% 도달, 신규 매수 중단"
            h = self.s["holdings"].get(o["ticker"], {"qty": 0, "avg": 0})
            pos = (h["qty"] * (price or o["limit"]) + amt) / max(equity, 1) * 100
            if pos > c["max_position_pct"]:
                return f"한 종목 비중 {c['max_position_pct']}% 초과 ({pos:.0f}%)"
        else:
            h = self.s["holdings"].get(o["ticker"])
            if not h or h["qty"] < o["qty"] - 1e-9:
                return "보유 수량 부족"
        if price and abs(o["limit"] / price - 1) * 100 > c["max_price_gap_pct"]:
            return f"지정가가 현재가(${price:.2f})와 {c['max_price_gap_pct']}% 이상 차이"
        if o["qty"] <= 0:
            return "수량 0"
        return None

    # ── 주문 ──
    def normalize(self, o: dict) -> dict | None:
        try:
            o = {"side": o["side"].lower(), "ticker": o["ticker"].upper().strip(), "qty": float(o["qty"]),
                 "limit": round(float(o["limit"]), 2), "stop": o.get("stop"), "reason": o.get("reason", "")}
        except (KeyError, TypeError, ValueError):
            return None
        if o["side"] not in ("buy", "sell"):
            return None
        if self.whole_shares:
            o["qty"] = float(int(o["qty"]))
        else:
            o["qty"] = round(o["qty"], 4)
        self._seq += 1
        o["id"] = str(self._seq)
        return o

    def submit(self, o: dict, price: float | None, equity: float) -> str:
        """안전장치를 통과하면 모드에 맞게 실행. 결과 메시지를 반환."""
        why = self.check(o, price, equity)
        desc = f"{'매수' if o['side'] == 'buy' else '매도'} {o['ticker']} {o['qty']:g}주 @ ${o['limit']:.2f}"
        if why:
            return f"🛑 {desc} 거절: {why}"
        if self.mode == "manual":
            return f"📝 추천 주문: {desc} (직접 주문 후 /{o['side']} {o['ticker']} {o['qty']:g} 가격 으로 알려주세요)"
        if self.mode == "kis_approve":
            o["status"] = "await"
            self.s["pending"].append(o)
            self.tg.send_buttons(f"🔔 주문 승인 요청\n{desc}\n사유: {o['reason']}\n손절가: {o.get('stop') or '-'}",
                                 [("✅ 승인", f"ok:{o['id']}"), ("❌ 거절", f"no:{o['id']}")])
            return f"🔔 {desc}: 승인 대기"
        return self._execute(o, desc)

    def _execute(self, o: dict, desc: str) -> str:
        self.s["day"]["orders"] = self.s["day"].get("orders", 0) + 1
        if self.mode == "sim":
            o["status"] = "open"
            o["at"] = time.time()
            self.s["pending"].append(o)
            if o["side"] == "buy":
                self.s["cash"] -= o["qty"] * o["limit"]   # 주문 금액 묶어두기
            st.save(self.s)
            return f"🧪 가상 주문 접수: {desc}"
        ok, msg = self.kis.order(o["side"], o["ticker"], int(o["qty"]), o["limit"])
        if ok:
            if o["side"] == "buy":
                self.s["cash"] -= o["qty"] * o["limit"]   # 증권사 잔고와 다시 맞추기 전까지 임시 반영
            if o.get("stop"):
                self.s["levels"].setdefault(o["ticker"], {})["stop"] = float(o["stop"])
            self.s["trades"].append({"t": datetime.utcnow().isoformat(), "side": o["side"], "ticker": o["ticker"],
                                     "qty": o["qty"], "price": o["limit"], "status": "submitted", "msg": msg})
            st.save(self.s)
            return f"✅ 주문 접수: {desc} ({msg}). 체결은 증권사 앱에서 확인하세요."
        return f"⚠️ 주문 실패: {desc} ({msg})"

    def on_button(self, data: str, price_of, equity: float) -> str:
        act, _, oid = data.partition(":")
        o = next((x for x in self.s["pending"] if x["id"] == oid and x.get("status") == "await"), None)
        if not o:
            return "이미 처리됐거나 만료된 주문이에요."
        self.s["pending"].remove(o)
        if act == "no":
            st.save(self.s)
            return f"❌ {o['ticker']} 주문을 취소했어요."
        why = self.check(o, price_of(o["ticker"]), equity)
        if why:
            st.save(self.s)
            return f"🛑 승인했지만 실행 불가: {why}"
        return self._execute(o, f"{'매수' if o['side'] == 'buy' else '매도'} {o['ticker']} {o['qty']:g}주 @ ${o['limit']:.2f}")

    def expire_approvals(self, minutes: int = 30):
        now = time.time()
        for o in list(self.s["pending"]):
            if o.get("status") == "await":
                o.setdefault("asked", now)
                if now - o["asked"] > minutes * 60:
                    self.s["pending"].remove(o)

    def sim_fills(self, prices: dict[str, float]) -> list[str]:
        """가상 계좌: 지정가에 닿으면 체결 처리."""
        msgs = []
        for o in list(self.s["pending"]):
            if o.get("status") != "open":
                continue
            p = prices.get(o["ticker"])
            if p is None:
                continue
            if (o["side"] == "buy" and p <= o["limit"]) or (o["side"] == "sell" and p >= o["limit"]):
                self.s["pending"].remove(o)
                if o["side"] == "buy":
                    self.s["cash"] += o["qty"] * o["limit"]   # 묶어둔 금액 풀고 정식 기록
                msgs.append("🧪 가상 체결: " + st.record_trade(self.s, o["side"], o["ticker"], o["qty"], o["limit"]))
                if o["side"] == "buy" and o.get("stop"):
                    self.s["levels"][o["ticker"]]["stop"] = float(o["stop"])
        if msgs:
            st.save(self.s)
        return msgs

    def cancel_stale_sim(self):
        """장 마감 후 미체결 가상 주문은 취소 (당일 주문)."""
        for o in list(self.s["pending"]):
            if o.get("status") == "open":
                self.s["pending"].remove(o)
                if o["side"] == "buy":
                    self.s["cash"] += o["qty"] * o["limit"]

    def sync_from_broker(self):
        """증권사 실제 잔고로 장부를 맞춘다."""
        if not self.kis:
            return
        try:
            holdings, cash = self.kis.balance()
        except Exception as e:
            log.warning("balance sync failed: %s", e)
            return
        self.s["holdings"] = holdings
        if cash is not None:
            self.s["cash"] = cash
        st.save(self.s)
