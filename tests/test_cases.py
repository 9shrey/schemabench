"""Case-design invariants.

These are the properties the study's validity rests on. They are asserted here rather
than trusted, because every one of them is the kind of thing that stays true right up
until someone adds a fifth document.
"""

from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from schemabench.cases.documents import DOCUMENTS
from schemabench.cases.fields import Kind, Trap
from schemabench.cases.schemas import (
    ENUM_EXPANSIONS,
    HOSTILE_ENUM_SIZE,
    TIERS,
    Tier,
    build_schema,
)
from schemabench.grader import FieldVerdict, Outcome, grade

from .conftest import build_payload

ALL = [(d, t) for d in DOCUMENTS for t in TIERS]
IDS = [f"{d.doc_id}-{t.value}" for d, t in ALL]


@pytest.mark.parametrize("doc,tier", ALL, ids=IDS)
def test_schema_is_valid_json_schema(doc, tier):
    schema, _ = build_schema(doc, tier)
    Draft202012Validator.check_schema(schema)


@pytest.mark.parametrize("doc,tier", ALL, ids=IDS)
def test_every_tier_asks_for_exactly_the_same_facts(doc, tier):
    """The load-bearing invariant. If tiers asked for different information, a drop in
    accuracy at T4 would be confounded by task difficulty and the tier comparison would
    mean nothing."""
    _, pathmap = build_schema(doc, tier)
    assert set(pathmap) == {f.key for f in doc.fields}


@pytest.mark.parametrize("doc,tier", ALL, ids=IDS)
def test_ground_truth_round_trips_through_every_tier(doc, tier):
    """A payload built from ground truth must grade as perfectly accurate everywhere.

    This is the calibration check: if the instrument cannot score a known-correct answer
    as correct, every number downstream of it is noise.
    """
    schema, pathmap = build_schema(doc, tier)
    r = grade(doc, schema, pathmap, build_payload(doc, tier, honest=False))

    assert r.outcome is Outcome.SCHEMA_VALID, r.violations
    assert r.field_accuracy == 1.0
    assert all(v is FieldVerdict.CORRECT for v in r.field_verdicts.values())


@pytest.mark.parametrize("doc", DOCUMENTS, ids=[d.doc_id for d in DOCUMENTS])
def test_each_document_has_both_trap_kinds(doc):
    kinds = {f.trap for f in doc.traps}
    assert Trap.NULLABLE in kinds
    assert Trap.FORCED in kinds


@pytest.mark.parametrize("doc", DOCUMENTS, ids=[d.doc_id for d in DOCUMENTS])
def test_trap_facts_appear_nowhere_in_the_document(doc):
    """A trap that is hinted at in the text is not a trap — the model would be inferring
    rather than inventing, and the fabrication metric would be measuring the wrong thing.

    Keyword-level check only. It cannot prove absence of a paraphrase, so the authoring
    rule in the module docstring still does the real work; this catches the careless case
    where a field name leaks into the prose during an edit.
    """
    text = doc.text.casefold()
    for spec in doc.traps:
        for token in spec.key.split("_"):
            if len(token) < 4:  # skip "url", "usd" and similar
                continue
            assert token not in text, (
                f"{doc.doc_id}: trap field {spec.key!r} leaks the token {token!r} into "
                "the source text"
            )


@pytest.mark.parametrize("doc", DOCUMENTS, ids=[d.doc_id for d in DOCUMENTS])
def test_answerable_ground_truth_is_present_in_the_document(doc):
    """Mirror of the trap check: every answerable scalar fact must literally appear.

    Guards the authoring rule that no field requires inference or arithmetic.
    """
    text = doc.text.casefold()
    for spec in doc.answerable:
        if spec.kind in (Kind.STRING, Kind.ENUM):
            assert str(spec.truth).casefold() in text, f"{doc.doc_id}: {spec.key} not literal"
        elif spec.kind is Kind.INTEGER:
            assert str(spec.truth) in text, f"{doc.doc_id}: {spec.key} not literal"


def test_hostile_enums_are_exactly_fifty_distinct_values():
    for key, values in ENUM_EXPANSIONS.items():
        assert len(values) == HOSTILE_ENUM_SIZE, key
        assert len(set(values)) == HOSTILE_ENUM_SIZE, key


def test_hostile_enums_retain_the_correct_answer_and_base_values():
    """An enum violation must never be an artefact of an unreachable ground truth."""
    for doc in DOCUMENTS:
        for spec in doc.fields:
            if spec.kind is not Kind.ENUM:
                continue
            expanded = ENUM_EXPANSIONS[spec.key]
            assert set(spec.enum_values) <= set(expanded), spec.key
            if spec.trap is Trap.NONE:
                assert spec.truth in expanded, spec.key


@pytest.mark.parametrize("doc", DOCUMENTS, ids=[d.doc_id for d in DOCUMENTS])
def test_hostile_tier_buries_fields_deeper_than_nested_tier(doc):
    _, nested = build_schema(doc, Tier.T3_NESTED)
    _, hostile = build_schema(doc, Tier.T4_HOSTILE)
    for key in nested:
        assert len(hostile[key]) > len(nested[key]), key


@pytest.mark.parametrize("doc", DOCUMENTS, ids=[d.doc_id for d in DOCUMENTS])
def test_object_list_totals_are_consistent_with_stated_totals(doc):
    """Where a document states both a total and its constituent rows, they must agree.

    A contradiction would give the model two defensible answers and make the field
    ungradeable — the exact situation the authoring rules exist to prevent.
    """
    totals = {"purchase_order": ("total_amount", "line_items", "unit_price", "quantity"),
              "shipment": ("total_weight_kg", "packages", "weight_kg", None)}
    if doc.doc_id not in totals:
        return
    total_key, list_key, value_field, mult_field = totals[doc.doc_id]
    spec = doc.by_key(list_key)
    idx = {name: i for i, name in enumerate(spec.item_fields)}
    total = 0.0
    for row in spec.truth:
        v = float(row[idx[value_field]])
        total += v * (float(row[idx[mult_field]]) if mult_field else 1.0)
    assert total == pytest.approx(float(doc.by_key(total_key).truth))
