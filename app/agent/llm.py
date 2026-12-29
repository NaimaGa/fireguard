"""Connection to the language model. Only this file knows the provider's SDK."""

from __future__ import annotations

import logging
import threading

for _name in ("httpx2", "httpcore2", "anthropic"):
    logging.getLogger(_name).setLevel(logging.WARNING)

MAX_TOKENS = 4096


class LLMError(Exception):
    """`code` is safe to show: slow, no_connection, busy, bad_key, no_credit, bad_model or invalid."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ClaudeLLM:
    def __init__(self, api_key: str, model: str, base_url: str | None = None) -> None:
        import anthropic

        self._sdk = anthropic
        self._client = anthropic.Anthropic(api_key=api_key, base_url=base_url, max_retries=0)
        self.model = model
        self._lock = threading.Lock()
        self.input_tokens = self.output_tokens = 0

    def __repr__(self) -> str:
        return f"ClaudeLLM({self.model})"

    def create(self, system: str, tools: list[dict], messages: list[dict], timeout: float, use_tools: bool = True):
        """One answer: an object with `content` blocks and a `stop_reason`."""
        sdk = self._sdk
        try:
            answer = self._client.messages.create(
                model=self.model, max_tokens=MAX_TOKENS, messages=messages, tools=tools, timeout=timeout,
                # The same instructions every time: cached, so they cost less.
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                tool_choice={"type": "auto" if use_tools else "none"},
            )
        except sdk.APITimeoutError:
            raise LLMError("slow") from None
        except sdk.APIConnectionError:
            raise LLMError("no_connection") from None
        except sdk.APIStatusError as error:
            raise LLMError(self._code(error)) from None
        except sdk.AnthropicError:
            raise LLMError("invalid") from None
        with self._lock:
            usage = answer.usage
            self.input_tokens += (usage.input_tokens + (usage.cache_creation_input_tokens or 0)
                                  + (usage.cache_read_input_tokens or 0))
            self.output_tokens += usage.output_tokens
        return answer

    @staticmethod
    def _code(error) -> str:
        status = error.status_code
        if status in (401, 403):
            return "bad_key"
        if status == 402 or "credit balance" in str(error).lower() or "spend limit" in str(error).lower():
            return "no_credit"
        if status == 404:
            return "bad_model"
        return "busy" if status == 429 or status >= 500 else "invalid"
