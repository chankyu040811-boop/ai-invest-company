"""텔레그램 봇 (롱 폴링). 등록된 대표의 채팅방 외에는 응답하지 않는다."""
from __future__ import annotations

import logging
import os
import time

import requests

log = logging.getLogger(__name__)


class Telegram:
    def __init__(self):
        self.token = os.environ["TELEGRAM_BOT_TOKEN"].strip().removeprefix("bot")
        self.chat_id = str(os.environ["TELEGRAM_CHAT_ID"]).strip()
        self.base = f"https://api.telegram.org/bot{self.token}"
        self.offset = None
        self.quiet = False   # True 면 무음 알림
        self.started = time.time() - 120   # 근무 시작 전에 온 오래된 메시지는 무시

    def send(self, text: str) -> bool:
        text = text.strip() or "(빈 메시지)"
        # 텔레그램 한 메시지 최대 4096자
        chunks, cur = [], ""
        for para in text.split("\n"):
            if len(cur) + len(para) + 1 > 3900:
                chunks.append(cur)
                cur = ""
            cur += para + "\n"
        chunks.append(cur)
        ok_all = True
        for c in chunks:
            ok = False
            for _ in range(3):
                try:
                    r = requests.post(f"{self.base}/sendMessage", timeout=30,
                                      data={"chat_id": self.chat_id, "text": c,
                                            "disable_web_page_preview": "true",
                                            "disable_notification": "true" if self.quiet else "false"})
                    if r.ok:
                        ok = True
                        break
                    log.warning("telegram send failed: %s", r.text)
                    if r.status_code == 404:
                        log.error("텔레그램 봇 토큰이 잘못됐어요 (TELEGRAM_BOT_TOKEN 확인)")
                    elif r.status_code in (400, 403):
                        log.error("채팅 ID가 잘못됐거나 봇에게 '시작'을 누르지 않았어요 (TELEGRAM_CHAT_ID 확인)")
                except requests.RequestException as e:
                    log.warning("telegram send error: %s", e)
                time.sleep(2)
            ok_all = ok_all and ok
        return ok_all

    def send_buttons(self, text: str, buttons: list[tuple[str, str]]):
        import json
        kb = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
        try:
            requests.post(f"{self.base}/sendMessage", timeout=30,
                          data={"chat_id": self.chat_id, "text": text, "reply_markup": json.dumps(kb)})
        except requests.RequestException as e:
            log.warning("telegram buttons error: %s", e)

    def answer_button(self, callback_id: str, text: str = ""):
        try:
            requests.post(f"{self.base}/answerCallbackQuery", timeout=10,
                          data={"callback_query_id": callback_id, "text": text[:190]})
        except requests.RequestException:
            pass

    def typing(self):
        try:
            requests.post(f"{self.base}/sendChatAction", timeout=10,
                          data={"chat_id": self.chat_id, "action": "typing"})
        except requests.RequestException:
            pass

    def poll(self, timeout: int = 20) -> list[tuple]:
        """새 이벤트: ("text", 내용) 또는 ("button", 데이터, 콜백ID)."""
        params = {"timeout": timeout, "allowed_updates": '["message","callback_query"]'}
        if self.offset:
            params["offset"] = self.offset
        try:
            r = requests.get(f"{self.base}/getUpdates", params=params, timeout=timeout + 10)
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            log.warning("telegram poll error: %s", e)
            time.sleep(5)
            return []
        msgs = []
        for u in data.get("result", []):
            self.offset = u["update_id"] + 1
            cq = u.get("callback_query")
            if cq:
                if str(cq.get("message", {}).get("chat", {}).get("id")) == self.chat_id:
                    msgs.append(("button", cq.get("data", ""), cq["id"]))
                continue
            m = u.get("message") or {}
            if m.get("date", time.time()) < self.started:
                continue
            if str(m.get("chat", {}).get("id")) != self.chat_id:
                continue  # 모르는 사람의 메시지는 무시
            if m.get("text"):
                msgs.append(("text", m["text"]))
        return msgs
