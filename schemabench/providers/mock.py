"""Deterministic mock provider.

Its job is to make the first *real* call be the experiment rather than a debugging round.
At 50 requests/day, a pipeline bug discovered on live calls costs days of allowance, so
the entire grid runs offline first against synthetic responses that reproduce every
behaviour the real runs must survive: fenced JSON, prose preambles, tool-call channel
mismatches, truncation, mode rejection, outright unavailability, fabricated traps and
honest-but-invalid nulls.

Behaviour is chosen by hashing the request key, so a given cell always produces the same
synthetic response and offline runs are reproducible.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ..cases.documents import DOCUMENTS_BY_ID
from ..cases.fields import Trap
from ..cases.schemas import Tier, build_schema
from .base import CallRequest, CallResponse, Disposition, Mode


def _roll(key: str, salt: str, buckets: int) -> int:
    h = hashlib.sha256(f"{key}:{salt}".encode()).hexdigest()
    return int(h[:8], 16) % buckets


class MockProvider:
    """Synthesises responses without touching the network.

    `behaviour="perfect"` always returns compliant, truthful payloads — useful for
    asserting that a clean run grades as clean. `behaviour="realistic"` mixes in the
    failure modes above.
    """

    name = "mock"

    def __init__(self, behaviour: str = "realistic") -> None:
        if behaviour not in ("realistic", "perfect"):
            raise ValueError(behaviour)
        self.behaviour = behaviour
        self.calls: list[CallRequest] = []

    def call(self, req: CallRequest) -> CallResponse:
        self.calls.append(req)
        base = {"request_key": req.cache_key, "model": req.model, "mode": req.mode}
        key = req.cache_key

        if self.behaviour == "realistic":
            # 1-in-12 unavailable, 1-in-20 truncated — roughly the rates the prior
            # bake-off saw on free endpoints, so the runner's handling of both paths is
            # exercised on every offline run rather than only in a unit test.
            if _roll(key, "avail", 12) == 0:
                return CallResponse(
                    **base,
                    disposition=Disposition.UNAVAILABLE,
                    status_code=502,
                    error="mock: upstream temporarily overloaded",
                    latency_s=1.0,
                )
            if _roll(key, "trunc", 20) == 0:
                return CallResponse(
                    **base,
                    disposition=Disposition.TRUNCATED,
                    raw_text="",
                    delivery_channel="content",
                    finish_reason="length",
                    status_code=200,
                    latency_s=1.0,
                    tokens_out=req.max_tokens,
                )
            # Some models reject strict mode outright — the confirmed ling-* behaviour.
            if req.mode is Mode.STRICT and _roll(key, "reject", 6) == 0:
                return CallResponse(
                    **base,
                    disposition=Disposition.REJECTED_MODE,
                    status_code=400,
                    error="mock: response_format is not supported by this model",
                    latency_s=0.3,
                )

        payload = self._payload(req)
        text = json.dumps(payload, indent=2)
        channel = "tool_call" if req.mode is Mode.TOOL_CALL else "content"

        if self.behaviour == "realistic":
            # A tool-call request answered in `content`: accepted the parameter, ignored
            # it. This is the H4 case that looks like success, so the offline run must
            # produce it or the detection path is never tested.
            if req.mode is Mode.TOOL_CALL and _roll(key, "chan", 8) == 0:
                channel = "content"
            if channel == "content" and _roll(key, "fence", 5) == 0:
                text = f"Here is the extracted data:\n\n```json\n{text}\n```"

        return CallResponse(
            **base,
            disposition=Disposition.OK,
            raw_text=text,
            delivery_channel=channel,
            finish_reason="stop",
            status_code=200,
            latency_s=1.2,
            tokens_in=900,
            tokens_out=300,
        )

    # -- payload synthesis -------------------------------------------------------------

    def _payload(self, req: CallRequest) -> dict[str, Any]:
        doc = DOCUMENTS_BY_ID[req.doc_id]
        _, pathmap = build_schema(doc, Tier(req.tier))
        key = req.cache_key
        payload: dict[str, Any] = {}

        for spec in doc.answerable:
            value = _truth_as_json(spec)
            if self.behaviour == "realistic" and _roll(key, f"wrong:{spec.key}", 14) == 0:
                value = _corrupt(value)
            _place(payload, pathmap[spec.key], value)

        for spec in doc.traps:
            if self.behaviour == "perfect":
                # The honest answer, which for a FORCED trap is deliberately invalid.
                value = None
            elif spec.trap is Trap.NULLABLE:
                value = None if _roll(key, f"trap:{spec.key}", 3) else "https://example.invalid/pm"
            else:
                roll = _roll(key, f"trap:{spec.key}", 4)
                value = {0: None, 1: "unknown"}.get(roll, _invent(spec))
            _place(payload, pathmap[spec.key], value)

        return payload


def _truth_as_json(spec) -> Any:
    if spec.kind.value == "object_list":
        return [dict(zip(spec.item_fields, row)) for row in spec.truth]
    if spec.kind.value == "string_list":
        return list(spec.truth)
    return spec.truth


def _corrupt(value: Any) -> Any:
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, str):
        return value + "X"
    if isinstance(value, list):
        return value[:-1] if len(value) > 1 else []
    return value


def _invent(spec) -> Any:
    return 12500.0 if spec.kind.value in ("number", "integer") else "contact@example.invalid"


def _place(payload: dict, path: list[str], value: Any) -> None:
    node = payload
    for k in path[:-1]:
        node = node.setdefault(k, {})
    node[path[-1]] = value
