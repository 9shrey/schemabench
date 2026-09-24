"""OpenRouter client.

Three call shapes, one prompt. The interesting logic is not the HTTP — it is the
classification of what came back, because the whole study depends on not confusing
"the endpoint was down" with "the model cannot follow a schema".
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

from .base import CallRequest, CallResponse, Disposition, Mode, build_messages

API_URL = "https://openrouter.ai/api/v1/chat/completions"

#: Per-model wall clock. The prior bake-off measured p50 latencies from 10 s to 153 s,
#: so a single global timeout would either cut off the strongest model mid-answer or
#: make a dead endpoint cost three minutes.
DEFAULT_TIMEOUT_S = 240.0

#: HTTP statuses that mean "the model was never tested". Treating any of these as a
#: schema failure would publish a bad afternoon as a model defect.
UNAVAILABLE_STATUSES = frozenset({402, 403, 408, 409, 425, 429, 500, 502, 503, 504})


class MissingAPIKey(RuntimeError):
    """Raised instead of a traceback when no credential is configured."""


def _api_key_from_env() -> str | None:
    """Environment first, then a .env at the repo root."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        return key
    try:
        from dotenv import dotenv_values
    except ImportError:
        return None
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return dotenv_values(os.path.join(root, ".env")).get("OPENROUTER_API_KEY")


class OpenRouterProvider:
    name = "openrouter"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key or _api_key_from_env()
        if not self.api_key:
            raise MissingAPIKey(
                "OPENROUTER_API_KEY is not set.\n"
                "  Put it in the environment, or in a .env file at the repo root:\n"
                "      OPENROUTER_API_KEY=sk-or-...\n"
                "  Nothing needs a key until then — `--provider mock` rehearses the whole "
                "grid offline."
            )
        self.timeout_s = timeout_s
        self._client = client or httpx.Client(timeout=timeout_s)

    # -- request construction ----------------------------------------------------------

    def _body(self, req: CallRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": req.model,
            "messages": build_messages(req.document_text, req.schema),
            "temperature": req.temperature,
            # Generous on purpose: reasoning models can spend their entire output budget
            # on hidden tokens and return empty content with finish_reason=length. That
            # is a harness condition, and a tight budget would have us publish it as a
            # model defect.
            "max_tokens": req.max_tokens,
        }

        if req.mode is Mode.TOOL_CALL:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": "record_extraction",
                        "description": "Record the fields extracted from the document.",
                        "parameters": req.schema,
                    },
                }
            ]
            body["tool_choice"] = {
                "type": "function",
                "function": {"name": "record_extraction"},
            }

        elif req.mode is Mode.STRICT:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "extraction",
                    "strict": True,
                    "schema": req.schema,
                },
            }

        return body

    # -- call --------------------------------------------------------------------------

    def call(self, req: CallRequest) -> CallResponse:
        started = time.monotonic()
        base = {
            "request_key": req.cache_key,
            "model": req.model,
            "mode": req.mode,
        }

        try:
            resp = self._client.post(
                API_URL,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "X-Title": "schemabench",
                },
                json=self._body(req),
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return CallResponse(
                **base,
                disposition=Disposition.UNAVAILABLE,
                error=f"{type(exc).__name__}: {exc}",
                latency_s=round(time.monotonic() - started, 2),
            )

        latency = round(time.monotonic() - started, 2)

        if resp.status_code in UNAVAILABLE_STATUSES:
            return CallResponse(
                **base,
                disposition=Disposition.UNAVAILABLE,
                status_code=resp.status_code,
                error=resp.text[:500],
                latency_s=latency,
            )

        if resp.status_code == 400:
            # A 400 on a TOOL_CALL or STRICT request is the model refusing the mechanism
            # outright — an H4 data point, not a harness bug. The prior bake-off already
            # observed exactly this for ling-3.0-flash-fin on response_format.
            disposition = (
                Disposition.REJECTED_MODE
                if req.mode is not Mode.PROMPT_ONLY
                else Disposition.UNAVAILABLE
            )
            return CallResponse(
                **base,
                disposition=disposition,
                status_code=400,
                error=resp.text[:500],
                latency_s=latency,
            )

        if resp.status_code != 200:
            return CallResponse(
                **base,
                disposition=Disposition.UNAVAILABLE,
                status_code=resp.status_code,
                error=resp.text[:500],
                latency_s=latency,
            )

        try:
            data = resp.json()
        except json.JSONDecodeError:
            return CallResponse(
                **base,
                disposition=Disposition.UNAVAILABLE,
                status_code=200,
                error="response body was not JSON",
                latency_s=latency,
            )

        # OpenRouter surfaces some upstream failures as a 200 with an `error` member.
        if "error" in data and not data.get("choices"):
            return CallResponse(
                **base,
                disposition=Disposition.UNAVAILABLE,
                status_code=200,
                error=json.dumps(data["error"])[:500],
                latency_s=latency,
            )

        return self._parse_choice(req, data, base, latency)

    # -- response interpretation -------------------------------------------------------

    @staticmethod
    def _parse_choice(
        req: CallRequest, data: dict, base: dict, latency: float
    ) -> CallResponse:
        usage = data.get("usage") or {}
        choices = data.get("choices") or []
        if not choices:
            return CallResponse(
                **base,
                disposition=Disposition.UNAVAILABLE,
                status_code=200,
                error="no choices in response",
                latency_s=latency,
            )

        choice = choices[0]
        message = choice.get("message") or {}
        finish = choice.get("finish_reason")
        content = message.get("content")
        tool_calls = message.get("tool_calls") or []

        raw: str | None = None
        channel: str | None = None

        # Prefer the channel we actually asked for; fall back to content. The fallback is
        # not a convenience — a TOOL_CALL request answered in `content` is precisely the
        # "accepted the parameter, ignored it" case H4 is looking for, and it is only
        # visible if we record which channel carried the payload.
        if tool_calls:
            fn = (tool_calls[0] or {}).get("function") or {}
            raw = fn.get("arguments")
            channel = "tool_call"
        elif content:
            raw = content
            channel = "content"

        if finish == "length":
            # Empty content with finish_reason=length is the reasoning-budget trap, not a
            # schema failure. Classified as TRUNCATED either way and excluded downstream.
            return CallResponse(
                **base,
                disposition=Disposition.TRUNCATED,
                raw_text=raw,
                delivery_channel=channel,
                finish_reason=finish,
                status_code=200,
                latency_s=latency,
                tokens_in=usage.get("prompt_tokens"),
                tokens_out=usage.get("completion_tokens"),
            )

        if raw is None:
            return CallResponse(
                **base,
                disposition=Disposition.UNAVAILABLE,
                status_code=200,
                error="empty message with no tool call and no content",
                finish_reason=finish,
                latency_s=latency,
                tokens_in=usage.get("prompt_tokens"),
                tokens_out=usage.get("completion_tokens"),
            )

        return CallResponse(
            **base,
            disposition=Disposition.OK,
            raw_text=raw,
            delivery_channel=channel,
            finish_reason=finish,
            status_code=200,
            latency_s=latency,
            tokens_in=usage.get("prompt_tokens"),
            tokens_out=usage.get("completion_tokens"),
        )
