"""회의 진행: 개장 전 정기 회의, 마감 회의, 긴급 회의(텔레그램 질문)."""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import data, personas
from . import state as st

log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))


def now_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M")


def us_open_kst() -> str:
    """미국 정규장 개장 시각(한국시간). 서머타임(3월 둘째 일요일~11월 첫째 일요일)이면 22:30."""
    try:
        from zoneinfo import ZoneInfo
        ny = datetime.now(ZoneInfo("America/New_York")).replace(hour=9, minute=30, second=0)
        return ny.astimezone(KST).strftime("%H:%M")
    except Exception:
        return "23:30"


JSON_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)


def apply_levels(text: str, s: dict) -> str:
    """CIO 답변 끝의 JSON 을 읽어 감시 기준에 반영하고, 대표에게 보낼 본문에서는 지운다."""
    m = JSON_RE.search(text)
    if not m:
        return text
    try:
        for lv in json.loads(m.group(1)).get("levels", []):
            t = str(lv.get("ticker", "")).upper().strip()
            if not t:
                continue
            cur = s["levels"].setdefault(t, {})
            for k in ("action", "buy_below", "target", "stop"):
                if lv.get(k) is not None:
                    cur[k] = lv[k]
            if t not in s["holdings"] and t not in s["watchlist"] and cur.get("action") in ("buy", "add"):
                s["watchlist"].append(t)
    except (ValueError, AttributeError) as e:
        log.warning("levels json parse failed: %s", e)
    return (text[:m.start()] + text[m.end():]).strip()


class Company:
    def __init__(self, cfg: dict, llm, tg, broker=None):
        self.cfg, self.llm, self.tg, self.broker = cfg, llm, tg, broker
        self.m = cfg["models"]
        self.common = personas.COMMON.format(profile=cfg["profile"])

    # ── 공통 자료 ──
    def _portfolio_text(self, s: dict) -> str:
        tickers = list(s["holdings"])
        px = {t: v["price"] for t, v in data.last_prices(tickers).items()} if tickers else {}
        lv = "\n".join(f"• {t}: {v}" for t, v in s["levels"].items()) or "• 없음"
        memo = "\n".join(f"[{m['at']}] {m['text'][:600]}" for m in s["memos"][-3:]) or "없음"
        return (f"[회사 포트폴리오]\n{st.summary(s, px)}\n\n[현재 가격 감시 기준]\n{lv}\n\n"
                f"[최근 회의 결론]\n{memo}")

    def _cost_line(self) -> str:
        krw = self.llm.cost * 1450
        return f"💸 이번 회의 AI 비용: 약 ${self.llm.cost:.2f} (약 {krw:,.0f}원, 웹검색 {self.llm.searches}회)"

    # ── 개장 전 정기 회의 ──
    def opening_meeting(self, s: dict, focus: str | None = None) -> list[dict]:
        """회의를 열고 트레이더가 만든 주문 목록을 반환."""
        self.llm.reset_cost()
        tg = self.tg
        title = f"🏢 투자위원회 {'긴급 회의: ' + focus if focus else '개장 전 정기 회의'} ({now_kst()} KST)"
        tg.send(f"{title}\n미국 정규장 개장: 한국시간 {us_open_kst()}\n회의를 시작합니다. 몇 분 걸려요.")

        # 1) 시장 스냅샷 + 리서치본부 (웹 검색)
        snap = data.market_snapshot()
        tickers = list(dict.fromkeys(list(s["holdings"]) + s["watchlist"] + ([focus] if focus else [])))
        tg.typing()
        research = self.llm.ask(
            self.m["research"], self.common,
            personas.RESEARCH.format(now_kst=now_kst(), tickers=", ".join(tickers) or "없음")
            + f"\n\n[현재 시장 지표]\n{snap}" + (f"\n\n대표가 특히 알고 싶어하는 종목: {focus}" if focus else ""),
            effort="medium", web_search=6)
        cands = []
        mm = re.search(r"CANDIDATES:\s*(.+)", research)
        if mm:
            cands = [c.strip().upper() for c in mm.group(1).split(",") if re.fullmatch(r"[A-Za-z.\-]{1,6}", c.strip())]
            research = research[:mm.start()].strip()
        tg.send(f"📊 시장 지표\n{snap}\n\n{research}")

        # 2) 퀀트 애널리스트 (코드 계산, AI 비용 없음)
        momentum = data.momentum_screen(self.cfg["universe"], top=4)
        all_t = list(dict.fromkeys(tickers + cands[:5] + momentum))[:14]
        quant, _ = data.quant_table(all_t)
        quant_text = (f"[퀀트 데이터] (모멘텀 스크리닝 상위: {', '.join(momentum) or '없음'})\n{quant}")
        port = self._portfolio_text(s)
        brief = f"{research}\n\n{quant_text}\n\n{port}\n\n지금은 한국시간 {now_kst()}."
        if focus:
            brief += f"\n\n이번 회의 안건: 대표가 '{focus}'에 대한 판단을 요청했습니다. 이 종목을 중심으로 의견을 내세요."

        # 3) 투자위원 7명 (병렬)
        tg.typing()

        def legend(key):
            p = personas.LEGENDS[key]
            return self.llm.ask(self.m["committee"], self.common,
                                personas.LEGEND_TASK.format(**p) + "\n\n[회의 자료]\n" + brief,
                                effort="low", max_tokens=8000)

        with ThreadPoolExecutor(max_workers=7) as ex:
            opinions = list(ex.map(legend, personas.LEGENDS))
        one_liners = []
        for key, op in zip(personas.LEGENDS, opinions):
            p = personas.LEGENDS[key]
            m1 = re.search(r"한줄요약[:：]\s*(.+)", op)
            one_liners.append(f"{p['emoji']} {p['name'].replace(' 위원', '')}: {m1.group(1).strip() if m1 else op[:120]}")
        tg.send("🗳 투자위원 의견 요약\n" + "\n".join(one_liners))
        all_ops = "\n\n".join(opinions)

        # 4) CRO 리스크 검토
        cro = self.llm.ask(self.m["committee"], self.common,
                           personas.CRO + "\n\n[회의 자료]\n" + brief + "\n\n[위원 의견]\n" + all_ops,
                           effort="medium", max_tokens=8000)

        # 5) CIO 최종 결론
        tg.typing()
        cio = self.llm.ask(self.m["cio"], self.common,
                           personas.CIO + "\n\n[회의 자료]\n" + brief + "\n\n[위원 의견]\n" + all_ops
                           + "\n\n[CRO 검토]\n" + cro, effort="high")
        cio = apply_levels(cio, s)

        # 6) 트레이딩데스크 실행 계획
        whole = self.broker is not None and self.broker.whole_shares
        qty_rule = ("증권사 API는 소수점 주문이 안 되니 수량은 정수 주로만 정하세요. 1주 가격이 너무 비싸면 다른 종목이나 ETF를 고려하세요."
                    if whole else "소수점 수량 가능 (소수 넷째 자리까지).")
        trader = self.llm.ask(self.m["committee"], self.common,
                              personas.TRADER.format(market_open=us_open_kst(), qty_rule=qty_rule,
                                                     max_order=self.cfg["trading"]["max_order_usd"])
                              + f"\n\n[CIO 결론]\n{cio}\n\n[CRO 검토]\n{cro}\n\n{quant_text}\n\n{port}",
                              effort="low", max_tokens=6000)

        orders = []
        mo = JSON_RE.search(trader)
        if mo:
            try:
                orders = json.loads(mo.group(1)).get("orders", []) or []
            except ValueError:
                log.warning("orders json parse failed")
            trader = (trader[:mo.start()] + trader[mo.end():]).strip()

        tg.send(f"{cro}\n\n{cio}")
        mode = self.broker.mode if self.broker else "manual"
        tail = ("실제로 사고팔면 /buy, /sell 로 알려주세요. 장부에 기록할게요." if mode == "manual"
                else f"주문 모드: {self.broker.label()}. 위 주문은 개장 후 안전장치 검사를 거쳐 처리돼요.")
        tg.send(f"{trader}\n\n{self._cost_line()}\n\n{tail}")
        s["memos"].append({"at": now_kst(), "text": cio + "\n" + trader})
        st.save(s)
        return orders

    # ── 마감 회의 ──
    def closing_meeting(self, s: dict, day_log: list[str], perf: str = ""):
        self.llm.reset_cost()
        port = self._portfolio_text(s)
        tickers = list(dict.fromkeys(list(s["holdings"]) + s["watchlist"]))
        quant, _ = data.quant_table(tickers, with_fundamentals=False) if tickers else ("", {})
        txt = self.llm.ask(
            self.m["cio"], self.common,
            personas.CLOSING.format(now_kst=now_kst())
            + f"\n\n[시장 지표]\n{data.market_snapshot()}\n\n[종목 데이터]\n{quant}\n\n{port}"
            + "\n\n[오늘 장중 알림·주문 기록]\n" + ("\n".join(day_log) or "없음")
            + (f"\n\n[누적 성과]\n{perf}" if perf else ""),
            effort="medium", web_search=3)
        txt = apply_levels(txt, s)
        self.tg.send(f"{txt}\n\n{self._cost_line()}")
        s["memos"].append({"at": now_kst(), "text": txt})
        st.save(s)

    # ── 긴급 회의 (자유 질문) ──
    def quick(self, s: dict, question: str):
        self.llm.reset_cost()
        self.tg.typing()
        found = [w for w in re.findall(r"\b[A-Z]{1,5}\b", question) if w not in {"I", "A", "ETF", "AI", "CEO"}]
        quant = ""
        if found:
            quant, _ = data.quant_table(found[:4])
        txt = self.llm.ask(
            self.m["quick"], self.common,
            personas.QUICK.format(now_kst=now_kst())
            + f"\n\n{self._portfolio_text(s)}\n\n[관련 종목 데이터]\n{quant or '없음'}\n\n[대표의 질문]\n{question}",
            effort="medium", web_search=4)
        txt = apply_levels(txt, s)
        self.tg.send(f"{txt}\n\n{self._cost_line()}")
        st.save(s)
