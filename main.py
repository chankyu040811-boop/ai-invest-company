"""AI 투자 컴퍼니 - 근무 세션.

GitHub Actions 가 평일 밤 10시(한국시간)에 실행하면 새벽 2시까지 근무한다.
  python main.py            # 근무 세션 (개장 전 회의 → 장중 감시·채팅 → 마감 회의)
  python main.py --hello    # 텔레그램 연결 테스트
  python main.py --meeting  # 회의 한 번만 열고 종료 (테스트용)
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from company import data
from company import state as st
from company.broker import Broker
from company.llm import LLM
from company.meeting import Company, KST
from company.telegram import Telegram

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("main")
NY = ZoneInfo("America/New_York")

HELP = """🏢 AI 투자 컴퍼니 사용법
아무 말이나 보내면 CIO가 긴급 회의를 열어 답해요. 예: "엔비디아 지금 사도 돼?"

/meeting - 투자위원회 정기 회의 다시 열기
/meeting TSLA - 특정 종목으로 위원회 전체 회의
/portfolio - 회사 장부 (보유 종목, 현금, 수익률)
/perf - 누적 성과 vs S&P500
/orders - 대기 중인 주문
/watch TSLA, /unwatch TSLA - 관심 종목
/stop TSLA 240 - 손절가 지정, /target TSLA 300 - 목표가 지정
/deposit 100 - 추가 입금 기록 (달러)
/buy TSLA 0.5 250, /sell TSLA 0.5 260 - 직접 매매 기록 (수동 모드)
/halt - 모든 자동 주문 즉시 정지, /resume - 재개
/mode - 현재 거래 모드
/bye - 오늘 근무 종료

근무: 평일 밤 10시 ~ 미국장 마감 (겨울 06:00, 여름 05:00). 새벽 2시 이후 알림은 무음."""


def next_at(hhmm: str, after: datetime) -> datetime:
    h, m = map(int, hhmm.split(":"))
    dt = after.replace(hour=h, minute=m, second=0, microsecond=0)
    return dt if dt > after else dt + timedelta(days=1)


def market_open_now() -> bool:
    n = datetime.now(NY)
    return n.weekday() < 5 and (9, 30) <= (n.hour, n.minute) < (16, 0)


def orders_release_time(delay_min: int) -> datetime:
    n = datetime.now(NY)
    return n.replace(hour=9, minute=30, second=0, microsecond=0) + timedelta(minutes=delay_min)


class Session:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.mode = cfg["trading"]["mode"]
        st.set_mode(self.mode)
        self.s = st.load()
        if not self.s["trades"] and not self.s["holdings"] and self.mode == "sim":
            self.s["cash"] = self.s["deposits"] = float(cfg["trading"]["sim_start_cash"])
        self.tg = Telegram()
        import os
        if os.environ.get("GITHUB_ACTIONS") and not os.environ.get("PORTFOLIO_KEY"):
            self.tg.send("⚠️ PORTFOLIO_KEY 비밀값이 없어서 장부가 저장되지 않아요. 설치 가이드 3단계를 확인하세요.")
        self.llm = LLM(cfg["prices"])
        self.broker = Broker(cfg, self.s, self.tg)
        self.co = Company(cfg, self.llm, self.tg, self.broker)
        self.day_log: list[str] = []
        self.queued: list[dict] = []
        self.alerted: dict[str, float] = {}
        self.daily_flag: set[str] = set()
        self.peak: dict[str, float] = {}
        self.last_prices: dict[str, float] = {}

    # ── 도우미 ──
    def tickers(self) -> list[str]:
        return list(dict.fromkeys(list(self.s["holdings"]) + self.s["watchlist"] + list(self.s["levels"])
                                  + [o["ticker"] for o in self.s.get("pending", [])]))

    def equity(self) -> float:
        tot = self.s["cash"]
        for t, h in self.s["holdings"].items():
            tot += h["qty"] * self.last_prices.get(t, h["avg"])
        for o in self.s.get("pending", []):   # 가상 계좌에서 묶인 주문 금액
            if o.get("status") == "open" and o["side"] == "buy":
                tot += o["qty"] * o["limit"]
        return tot

    def refresh_prices(self):
        px = data.last_prices(self.tickers())
        self.last_prices.update({t: v["price"] for t, v in px.items()})
        return px

    def perf(self) -> str:
        eh = self.s["equity_history"]
        eq = self.equity()
        dep = self.s["deposits"] or 1
        line = f"총자산 ${eq:,.2f}, 총 입금 ${dep:,.2f} 대비 {(eq / dep - 1) * 100:+.1f}%"
        if eh:
            first = eh[0]
            spy_now = data.last_prices(["SPY"]).get("SPY", {}).get("price")
            if spy_now and first.get("spy"):
                line += (f"\n같은 기간({first['date']}~) S&P500(SPY) {(spy_now / first['spy'] - 1) * 100:+.1f}%"
                         f"\n기록된 거래일 {len(eh)}일")
        return line

    # ── 명령 처리 ──
    def handle_text(self, text: str):
        t = text.strip()
        cmd, *args = t.split()
        cmd = cmd.lower().split("@")[0]
        s = self.s
        try:
            if cmd in ("/start", "/help"):
                self.tg.send(HELP)
            elif cmd == "/meeting":
                orders = self.co.opening_meeting(s, focus=args[0].upper() if args else None)
                self.queue_orders(orders)
            elif cmd == "/portfolio":
                self.refresh_prices()
                self.tg.send(f"📒 회사 장부 ({self.broker.label()})\n" + st.summary(s, self.last_prices))
            elif cmd == "/perf":
                self.refresh_prices()
                self.tg.send("📈 누적 성과\n" + self.perf())
            elif cmd == "/orders":
                pend = [f"• {o['side']} {o['ticker']} {o['qty']:g}주 @ ${o['limit']} ({o.get('status')})"
                        for o in s.get("pending", [])] + [f"• (개장 후 제출 예정) {o['side']} {o['ticker']} {o['qty']:g}주 @ ${o['limit']}"
                                                          for o in self.queued]
                self.tg.send("🧾 대기 주문\n" + ("\n".join(pend) or "없음"))
            elif cmd == "/watch" and args:
                for a in args:
                    if a.upper() not in s["watchlist"]:
                        s["watchlist"].append(a.upper())
                st.save(s)
                self.tg.send("👀 관심 종목: " + ", ".join(s["watchlist"]))
            elif cmd == "/unwatch" and args:
                s["watchlist"] = [w for w in s["watchlist"] if w not in [a.upper() for a in args]]
                st.save(s)
                self.tg.send("👀 관심 종목: " + (", ".join(s["watchlist"]) or "없음"))
            elif cmd in ("/stop", "/target") and len(args) == 2:
                s["levels"].setdefault(args[0].upper(), {})[cmd[1:]] = float(args[1])
                st.save(s)
                self.tg.send(f"✅ {args[0].upper()} {'손절가' if cmd == '/stop' else '목표가'} ${float(args[1]):.2f}")
            elif cmd == "/deposit" and args:
                amt = float(args[0])
                s["deposits"] += amt
                if not self.mode.startswith("kis_"):
                    s["cash"] += amt
                st.save(s)
                self.tg.send(f"💵 ${amt:,.2f} 입금 기록. 총 입금 ${s['deposits']:,.2f}")
            elif cmd in ("/buy", "/sell") and len(args) == 3:
                if self.mode != "manual":
                    self.tg.send("이 명령은 수동 모드에서만 써요. 지금은 " + self.broker.label() + " 모드예요.")
                else:
                    self.tg.send(st.record_trade(s, cmd[1:], args[0], float(args[1]), float(args[2])))
                    st.save(s)
            elif cmd == "/halt":
                s["halted"] = True
                self.queued.clear()
                st.save(s)
                self.tg.send("⛔ 자동 주문을 모두 정지했어요. /resume 으로 재개해요. (이미 증권사에 접수된 주문은 앱에서 취소하세요)")
            elif cmd == "/resume":
                s["halted"] = False
                st.save(s)
                self.tg.send("▶️ 자동 주문을 재개했어요.")
            elif cmd == "/mode":
                self.tg.send(f"⚙️ 거래 모드: {self.broker.label()}\n바꾸려면 GitHub의 config.yaml 에서 trading.mode 를 수정하세요.")
            elif cmd == "/bye":
                self.tg.send("👋 오늘 근무를 마칠게요.")
                return "bye"
            elif cmd.startswith("/"):
                self.tg.send("모르는 명령이에요.\n\n" + HELP)
            else:
                self.co.quick(s, t)
        except (ValueError, IndexError):
            self.tg.send("형식이 잘못됐어요. /help 를 참고하세요.")
        except Exception as e:   # 세션은 죽지 않게
            log.exception("command failed")
            self.tg.send(f"⚠️ 처리 중 오류가 났어요: {e}")

    # ── 주문 ──
    def queue_orders(self, orders: list[dict]):
        for raw in orders:
            o = self.broker.normalize(raw)
            if o:
                self.queued.append(o)
        if market_open_now() and datetime.now(NY) >= orders_release_time(self.cfg["trading"]["order_delay_min"]):
            self.release_orders()

    def release_orders(self):
        if not self.queued:
            return
        self.refresh_prices()
        msgs = []
        for o in self.queued:
            r = self.broker.submit(o, self.last_prices.get(o["ticker"]), self.equity())
            msgs.append(r)
            self.day_log.append(r)
        self.queued.clear()
        self.tg.send("📤 주문 처리 결과\n" + "\n".join(msgs))

    # ── 가격 감시 (AI 비용 없음) ──
    def monitor(self):
        px = self.refresh_prices()
        if not px:
            return
        a = self.cfg["alerts"]
        msgs = []
        if self.mode == "sim":
            msgs += self.broker.sim_fills(self.last_prices)
        for t, v in px.items():
            p, chg = v["price"], v["chg"]
            lv = self.s["levels"].get(t, {})
            held = self.s["holdings"].get(t)
            # 손절
            if held and lv.get("stop") and p <= float(lv["stop"]) and f"stop:{t}" not in self.daily_flag:
                self.daily_flag.add(f"stop:{t}")
                m = f"🚨 {t} 손절가 ${lv['stop']} 도달 (현재 ${p:.2f})"
                if self.cfg["trading"]["auto_stop_loss"] and self.mode != "manual":
                    qty = held["qty"] if not self.broker.whole_shares else float(int(held["qty"]))
                    o = self.broker.normalize({"side": "sell", "ticker": t, "qty": qty, "limit": p * 0.99,
                                               "reason": "손절가 도달"})
                    if o and o["qty"] > 0:
                        m += "\n" + self.broker.submit(o, p, self.equity())
                else:
                    m += " → 매도를 검토하세요."
                msgs.append(m)
            # 목표가
            if lv.get("target") and p >= float(lv["target"]) and f"target:{t}" not in self.daily_flag:
                self.daily_flag.add(f"target:{t}")
                msgs.append(f"🎯 {t} 목표가 ${lv['target']} 도달 (현재 ${p:.2f}). 일부 익절을 고려하세요."
                            )
            # 매수 구간 진입 (관심 종목)
            if not held and lv.get("buy_below") and lv.get("action") in ("buy", "add") \
                    and p <= float(lv["buy_below"]) and f"buyzone:{t}" not in self.daily_flag:
                self.daily_flag.add(f"buyzone:{t}")
                msgs.append(f"🟢 {t} 매수 희망가 ${lv['buy_below']} 이하 진입 (현재 ${p:.2f})")
            # 추적 손절: 매수가 대비 +10% 이상 오르면 고점 대비 -trailing% 로 손절가를 올린다
            if held:
                self.peak[t] = max(self.peak.get(t, 0), p)
                tr = self.cfg["trading"].get("trailing_stop_pct", 10)
                if self.peak[t] >= held["avg"] * (1 + tr / 100):
                    new_stop = round(self.peak[t] * (1 - tr / 100), 2)
                    if new_stop > float(lv.get("stop") or 0):
                        self.s["levels"].setdefault(t, {})["stop"] = new_stop
                        msgs.append(f"🔒 {t} 손절가를 ${new_stop}로 올려 수익을 보호해요 (고점 ${self.peak[t]:.2f})")
            # 급등락
            if abs(chg) >= a["daily_move_pct"] and f"move:{t}:{chg > 0}" not in self.daily_flag:
                self.daily_flag.add(f"move:{t}:{chg > 0}")
                self.alerted[t] = p
                msgs.append(f"{'🚀' if chg > 0 else '📉'} {t} 전일 대비 {chg:+.1f}% (${p:.2f})")
            elif t in self.alerted and abs(p / self.alerted[t] - 1) * 100 >= a["intraday_jump_pct"]:
                msgs.append(f"⚡ {t} 직전 알림 이후 {(p / self.alerted[t] - 1) * 100:+.1f}% 추가 변동 (${p:.2f})")
                self.alerted[t] = p
        if msgs:
            self.day_log += msgs
            self.tg.send("\n".join(msgs))
            st.save(self.s)

    # ── 근무 ──
    def _close_times(self):
        n = datetime.now(NY)
        close = n.replace(hour=16, minute=0, second=0, microsecond=0)
        return (close - timedelta(minutes=self.cfg["schedule"]["closing_before_min"])).astimezone(KST), \
            (close + timedelta(minutes=10)).astimezone(KST)

    def _quiet_now(self) -> bool:
        h, m = map(int, self.cfg["schedule"]["quiet_from"].split(":"))
        now = datetime.now(KST)
        return (h, m) <= (now.hour, now.minute) or now.hour < 9

    def run(self, meeting_only: bool = False, shift: str = "day", scheduled: bool = False):
        """day: 22시 출근 ~ 03:50 (GitHub 한 번 실행은 최대 6시간) / night: 03:50 ~ 미국장 마감."""
        sc = self.cfg["schedule"]
        start = datetime.now(KST)
        closing_at, close_end = self._close_times()
        # 예약 실행이 늦거나 두 번 실행돼도 같은 날 같은 근무조는 한 번만
        today_ny = datetime.now(NY).strftime("%Y-%m-%d")
        done = self.s.setdefault("shift_done", {})
        if scheduled and done.get(shift) == today_ny:
            log.info("%s shift already done today, exiting", shift)
            return
        if scheduled and shift == "day" and datetime.now(NY) >= datetime.now(NY).replace(hour=15, minute=0):
            log.info("too late for a day shift, exiting")
            return
        if not meeting_only:
            done[shift] = today_ny
            st.save(self.s)
        if shift == "day":
            end_at = min(next_at(sc["day_shift_end"], start), close_end)
        else:
            end_at = close_end
            carry = self.s.pop("carry", {})
            self.day_log = carry.get("day_log", [])
            self.alerted = carry.get("alerted", {})
            self.daily_flag = set(carry.get("daily_flag", []))
            self.peak = carry.get("peak", {})
            self.queued = carry.get("queued", [])

        if self.mode.startswith("kis_"):
            self.broker.sync_from_broker()
            if self.s["deposits"] == 500.0 and not self.s["equity_history"]:
                self.refresh_prices()
                self.s["deposits"] = round(self.equity(), 2)
        self.refresh_prices()
        self.tg.quiet = self._quiet_now()
        if shift == "day":
            self.broker.start_day(self.equity())
            self.tg.send(f"🏢 AI 투자 컴퍼니 출근했습니다 ({start:%m/%d %H:%M})\n거래 모드: {self.broker.label()}\n"
                         f"미국장 마감({close_end - timedelta(minutes=10):%H:%M})까지 일하고, 마감 회의는 {closing_at:%H:%M}에 열어요.\n"
                         f"{sc['quiet_from']} 이후 알림은 무음으로 보내요. 궁금한 건 언제든 물어보세요. /help")
            try:
                self.queue_orders(self.co.opening_meeting(self.s))
            except Exception as e:
                log.exception("opening meeting failed")
                self.tg.send(f"⚠️ 개장 전 회의 중 오류: {e}")
            if meeting_only:
                return
        else:
            log.info("night shift started, until %s", end_at)

        closed = False
        bye = False
        next_mon = time.time()
        while datetime.now(KST) < end_at:
            self.tg.quiet = self._quiet_now()
            for ev in self.tg.poll(timeout=20):
                if ev[0] == "button":
                    self.tg.answer_button(ev[2])
                    self.refresh_prices()
                    r = self.broker.on_button(ev[1], lambda t: self.last_prices.get(t), self.equity())
                    self.day_log.append(r)
                    self.tg.send(r)
                elif self.handle_text(ev[1]) == "bye":
                    bye = True
                    end_at = datetime.now(KST)
            if self.queued and market_open_now() and \
                    datetime.now(NY) >= orders_release_time(self.cfg["trading"]["order_delay_min"]):
                self.release_orders()
            if time.time() >= next_mon:
                next_mon = time.time() + sc["monitor_interval_min"] * 60
                try:
                    self.monitor()
                    self.broker.expire_approvals(self.cfg["trading"]["approval_timeout_min"])
                except Exception:
                    log.exception("monitor failed")
            if not closed and datetime.now(KST) >= closing_at:
                closed = True
                try:
                    self.refresh_prices()
                    self.co.closing_meeting(self.s, self.day_log, self.perf())
                except Exception as e:
                    log.exception("closing failed")
                    self.tg.send(f"⚠️ 마감 회의 중 오류: {e}")

        if shift == "day" and not bye and datetime.now(KST) < close_end - timedelta(minutes=5):
            # 야간조에게 인계
            self.s["carry"] = {"day_log": self.day_log, "alerted": self.alerted, "daily_flag": list(self.daily_flag),
                               "peak": self.peak, "queued": self.queued}
            st.save(self.s)
            self._start_night_shift()
            self.tg.send("🌌 야간조로 교대해요. 장 마감까지 계속 감시하고, 마감 회의 결과는 아침에 보실 수 있게 남겨둘게요.")
            return
        self.shutdown()

    def _start_night_shift(self):
        """GitHub Actions 에서 야간조 실행을 바로 예약 (예약 cron 은 지연이 심해서)."""
        import os
        import subprocess
        if not os.environ.get("GITHUB_ACTIONS"):
            return
        r = subprocess.run(["gh", "workflow", "run", "company.yml", "--ref", "main", "-f", "task=night"],
                           capture_output=True, text=True)
        if r.returncode:
            log.warning("night shift dispatch failed: %s", r.stderr)

    def shutdown(self):
        self.s.pop("carry", None)
        if self.mode == "sim":
            self.broker.cancel_stale_sim()
        if self.mode.startswith("kis_"):
            self.broker.sync_from_broker()
        self.refresh_prices()
        spy = data.last_prices(["SPY"]).get("SPY", {}).get("price")
        today = datetime.now(NY).strftime("%Y-%m-%d")
        eh = self.s["equity_history"]
        if not eh or eh[-1]["date"] != today:
            eh.append({"date": today, "equity": round(self.equity(), 2), "spy": spy})
        st.save(self.s)
        self.tg.send(f"☀️ 오늘 근무 끝! 장부\n{st.summary(self.s, self.last_prices)}\n\n오늘 밤 10시에 다시 출근할게요.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hello", action="store_true")
    ap.add_argument("--meeting", action="store_true")
    ap.add_argument("--night", action="store_true", help="야간조 (03:50 ~ 장 마감)")
    ap.add_argument("--scheduled", action="store_true", help="예약 실행 (중복 방지 검사)")
    args = ap.parse_args()
    cfg = yaml.safe_load((Path(__file__).parent / "config.yaml").read_text(encoding="utf-8"))
    if args.hello:
        if not Telegram().send("✅ AI 투자 컴퍼니 텔레그램 연결 성공!\n\n" + HELP):
            sys.exit("텔레그램 메시지 전송 실패 - 위 로그의 안내를 확인하세요")
        return
    Session(cfg).run(meeting_only=args.meeting, shift="night" if args.night else "day",
                    scheduled=args.scheduled)


if __name__ == "__main__":
    sys.exit(main())
