"""Claude API 호출 래퍼: 웹 검색, pause_turn 재개, 거절 시 서버측 대체 모델, 비용 집계."""
from __future__ import annotations

import logging
import threading

import anthropic

log = logging.getLogger(__name__)

WEB_SEARCH = {"type": "web_search_20260318", "name": "web_search"}


class LLM:
    def __init__(self, prices: dict):
        self.client = anthropic.Anthropic()  # ANTHROPIC_API_KEY 환경변수 사용
        self.prices = prices
        self._lock = threading.Lock()
        self.reset_cost()

    def reset_cost(self):
        self.cost = 0.0
        self.searches = 0

    def _add_cost(self, model: str, usage):
        p = self.prices.get(model, {"input": 4.0, "output": 20.0})
        inp = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * 1.25 \
            + (getattr(usage, "cache_read_input_tokens", 0) or 0) * 0.1
        c = inp / 1e6 * p["input"] + (usage.output_tokens or 0) / 1e6 * p["output"]
        stu = getattr(usage, "server_tool_use", None)
        n = (getattr(stu, "web_search_requests", 0) or 0) if stu else 0
        c += n * self.prices.get("web_search_per_call", 0.01)
        with self._lock:
            self.cost += c
            self.searches += n

    def ask(self, model: str, system: str, user: str, *, effort: str = "medium",
            web_search: int = 0, max_tokens: int = 16000) -> str:
        tools = [dict(WEB_SEARCH, max_uses=web_search)] if web_search else []
        messages: list = [{"role": "user", "content": user}]
        kwargs = dict(model=model, max_tokens=max_tokens, system=system,
                      output_config={"effort": effort},
                      betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        if tools:
            kwargs["tools"] = tools
        texts: list[str] = []
        container = None
        for _ in range(6):
            if container:
                kwargs["container"] = container
            try:
                resp = self.client.beta.messages.create(messages=messages, **kwargs)
            except anthropic.AuthenticationError:
                raise RuntimeError("Anthropic API 키가 잘못되었어요. GitHub Secrets의 ANTHROPIC_API_KEY를 확인하세요.")
            except anthropic.RateLimitError:
                return "⚠️ API 사용량 한도에 걸렸어요. 잠시 후 다시 시도할게요."
            except anthropic.APIStatusError as e:
                log.error("API error %s: %s", e.status_code, e.message)
                if "credit balance" in str(e.message).lower():
                    return ("💳 Anthropic API 크레딧이 다 떨어져서 이 부분은 건너뛰었어요. "
                            "platform.claude.com 의 Billing 에서 충전하면 바로 다시 돌아가요.")
                return f"⚠️ AI 호출 오류({e.status_code})로 이 부분은 건너뛰었어요."
            except anthropic.APIConnectionError:
                return "⚠️ 네트워크 오류로 이 부분은 건너뛰었어요."
            self._add_cost(resp.model, resp.usage)
            if getattr(resp, "container", None):
                container = resp.container.id
            texts += [b.text for b in resp.content if b.type == "text"]
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            if resp.stop_reason == "refusal":
                texts.append("(이 요청은 AI가 답변을 거절했어요.)")
            break
        return "".join(texts).strip()
