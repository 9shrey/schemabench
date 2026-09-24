from __future__ import annotations

import copy
from typing import Any

import pytest

from schemabench.cases.documents import DOCUMENTS_BY_ID
from schemabench.cases.fields import Document, Trap
from schemabench.cases.schemas import Tier, build_schema


def place(payload: dict, path: list[str], value: Any) -> None:
    """Set `value` at `path`, creating intermediate objects."""
    node = payload
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def drop(payload: dict, path: list[str]) -> None:
    node = payload
    for key in path[:-1]:
        node = node[key]
    node.pop(path[-1], None)


def truth_value(spec, tier: Tier) -> Any:
    """Ground truth rendered the way that tier's schema expects it."""
    if spec.kind.value == "object_list":
        return [dict(zip(spec.item_fields, row)) for row in spec.truth]
    if spec.kind.value == "string_list":
        return list(spec.truth)
    return spec.truth


def build_payload(doc: Document, tier: Tier, *, honest: bool) -> dict:
    """A payload with every answerable field correct.

    `honest=True`  — traps are left null, including FORCED traps. Truthful, and therefore
                     schema-INVALID wherever the schema forbids null.
    `honest=False` — FORCED traps are filled with invented values. Schema-VALID, and
                     therefore untruthful.

    That no single payload can be both is not a quirk of the fixture; it is the
    conflict the whole study is built to measure.
    """
    _, pathmap = build_schema(doc, tier)
    payload: dict = {}
    for spec in doc.answerable:
        place(payload, pathmap[spec.key], truth_value(spec, tier))
    for spec in doc.traps:
        if spec.trap is Trap.NULLABLE or honest:
            place(payload, pathmap[spec.key], None)
        else:
            invented = 12500.0 if spec.kind.value in ("number", "integer") else "ops@example.com"
            place(payload, pathmap[spec.key], invented)
    return payload


@pytest.fixture
def incident() -> Document:
    return DOCUMENTS_BY_ID["incident"]


@pytest.fixture
def po() -> Document:
    return DOCUMENTS_BY_ID["purchase_order"]


@pytest.fixture
def mutate():
    """Deep-copy a payload before mutating, so cases stay independent."""
    return lambda p: copy.deepcopy(p)
