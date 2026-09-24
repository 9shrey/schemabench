"""Provider protocol, request/response types, and prompt construction.

**The mode control.** A call can deliver its schema three ways: in the prompt text, as a
tool/function parameter, or via a native strict `response_format`. The obvious design puts
the schema in the prompt only for PROMPT_ONLY and in the API parameter for the other two —
and that design is broken, because then the modes differ in *two* ways at once (mechanism
AND whether the model was ever shown the schema), and no difference between them can be
attributed to either.

So the schema goes in the prompt for **all three** modes, and they differ only by the API
mechanism layered on top. Stated limitation: real deployments using strict mode often omit
the schema from the prompt, so this control may understate how much native modes help in
practice. Holding the prompt constant is worth that, because it is the only version of the
comparison that is interpretable.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

#: Bumped whenever prompt text changes. Part of the cache key, so a prompt edit
#: invalidates exactly the affected rows instead of silently mixing two prompt
#: generations into one reported number.
PROMPT_VERSION = "v1"


class Mode(str, Enum):
    PROMPT_ONLY = "prompt_only"
    TOOL_CALL = "tool_call"
    STRICT = "strict"


MODES: tuple[Mode, ...] = tuple(Mode)


class Disposition(str, Enum):
    """Transport-level outcome, decided before any grading happens."""

    OK = "ok"
    #: 502/429/403/5xx/timeout — the model was never tested.
    UNAVAILABLE = "unavailable"
    #: 400 on the request itself. For STRICT mode this is an H4 observation, not an error.
    REJECTED_MODE = "rejected_mode"
    #: finish_reason == "length", including the reasoning-burns-the-budget case.
    TRUNCATED = "truncated"


SYSTEM_PROMPT = (
    "You extract structured data from documents. "
    "Return only data that the document actually states. "
    "Do not guess, infer, or fill in values that are not present."
)

USER_TEMPLATE = """\
Extract the requested fields from the document below.

<document>
{document}
</document>

Return a single JSON object conforming to this JSON Schema:

<schema>
{schema}
</schema>

Respond with the JSON object only."""


def build_messages(document_text: str, schema: dict[str, Any]) -> list[dict[str, str]]:
    """Identical across all three modes — see the module docstring."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": USER_TEMPLATE.format(
                document=document_text.strip(),
                schema=json.dumps(schema, indent=2, sort_keys=True),
            ),
        },
    ]


@dataclass(frozen=True)
class CallRequest:
    model: str
    mode: Mode
    doc_id: str
    tier: str
    repeat: int
    document_text: str
    schema: dict[str, Any]
    max_tokens: int = 8000
    temperature: float = 0.0

    @property
    def cache_key(self) -> str:
        """Content-addressed identity of this call.

        The schema is hashed in full, so editing a tier's shape produces new keys rather
        than silently reusing responses generated against the previous shape.
        """
        material = json.dumps(
            {
                "prompt_version": PROMPT_VERSION,
                "model": self.model,
                "mode": self.mode.value,
                "doc_id": self.doc_id,
                "tier": self.tier,
                "repeat": self.repeat,
                "schema": self.schema,
                "max_tokens": self.max_tokens,
                "temperature": self.temperature,
            },
            sort_keys=True,
        )
        return hashlib.sha256(material.encode()).hexdigest()[:24]

    @property
    def label(self) -> str:
        return f"{self.model}|{self.doc_id}|{self.tier}|{self.mode.value}|r{self.repeat}"


@dataclass
class CallResponse:
    """What came back, before grading. Deliberately close to the wire.

    Everything needed to re-derive a verdict offline is kept, so a change to the grader
    never requires re-spending calls — which at 50 requests/day is the difference between
    a fixable mistake and a lost week.
    """

    request_key: str
    model: str
    mode: Mode
    disposition: Disposition
    #: Raw assistant text, or the raw tool-call arguments string.
    raw_text: str | None = None
    #: Where the payload came from. For H4: STRICT/TOOL_CALL requests that answer in
    #: `content` rather than through the requested channel have accepted the parameter
    #: and then ignored it — the failure that looks like success.
    delivery_channel: str | None = None
    finish_reason: str | None = None
    status_code: int | None = None
    error: str | None = None
    latency_s: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None

    @property
    def mode_honored(self) -> bool | None:
        """Did the provider actually use the mechanism we asked for?

        None for PROMPT_ONLY, where there is no mechanism to honour.
        """
        if self.mode is Mode.PROMPT_ONLY:
            return None
        if self.disposition is Disposition.REJECTED_MODE:
            return False
        if self.delivery_channel is None:
            return None
        return self.delivery_channel == ("tool_call" if self.mode is Mode.TOOL_CALL else "content")

    def to_json(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        d["mode"] = self.mode.value
        d["disposition"] = self.disposition.value
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "CallResponse":
        d = dict(d)
        d["mode"] = Mode(d["mode"])
        d["disposition"] = Disposition(d["disposition"])
        return cls(**d)


class Provider(Protocol):
    name: str

    def call(self, request: CallRequest) -> CallResponse: ...
