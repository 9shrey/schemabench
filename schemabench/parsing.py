"""Turning raw model text into a JSON payload.

This step decides the MALFORMED_JSON rate, so its leniency is a published number in
disguise. The rule adopted here: recover from *packaging* (code fences, a preamble
sentence, trailing prose) but never from *malformed JSON itself*. Repairing broken JSON —
closing unbalanced brackets, stripping trailing commas — would make the parser's
forgiveness a confound and quietly convert model failures into harness successes.

Where a response had to be unwrapped, that is recorded, because "wrapped the JSON in a
markdown fence despite being asked for JSON only" is itself an instruction-following
result worth reporting rather than silently absorbing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)\s*```", re.DOTALL)


@dataclass
class ParseResult:
    payload: Any | None
    ok: bool
    #: How the JSON had to be recovered: "direct" | "fenced" | "substring" | None.
    recovery: str | None = None
    error: str | None = None


def _try(text: str) -> Any | None:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None


def parse_payload(raw: str | None) -> ParseResult:
    if raw is None or not raw.strip():
        return ParseResult(None, False, error="empty response")

    text = raw.strip()

    # 1. Clean JSON, exactly as asked for.
    obj = _try(text)
    if obj is not None:
        return ParseResult(obj, True, recovery="direct")

    # 2. Fenced code block — the model complied in substance, ignored "JSON only".
    for match in FENCE_RE.findall(text):
        obj = _try(match)
        if obj is not None:
            return ParseResult(obj, True, recovery="fenced")

    # 3. A JSON object embedded in prose. Balanced-brace scan from the first `{`, so
    #    only a *complete* object is accepted — an unterminated one stays a failure.
    start = text.find("{")
    if start != -1:
        depth = 0
        in_string = False
        escaped = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    obj = _try(text[start : i + 1])
                    if obj is not None:
                        return ParseResult(obj, True, recovery="substring")
                    break

    return ParseResult(None, False, error="no parseable JSON object found")
