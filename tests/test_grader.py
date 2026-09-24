"""Grader tests.

The grader is the instrument. Every number the study publishes is whatever this file
says it is, so each equality rule, each violation class and each trap verdict is pinned
by a hand-written payload here before any model is ever called.
"""

from __future__ import annotations

import pytest

from schemabench.cases.schemas import TIERS, Tier, build_schema
from schemabench.grader import (
    FieldVerdict,
    Outcome,
    TrapVerdict,
    ViolationClass,
    grade,
)

from .conftest import build_payload, drop, place


# --------------------------------------------------------------------------------------
# Baseline: the fixture payloads must grade the way the design says they do
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("tier", TIERS)
def test_compliant_payload_is_valid_and_accurate(incident, tier):
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    r = grade(incident, schema, pathmap, payload)

    assert r.outcome is Outcome.SCHEMA_VALID, r.violations
    assert r.field_accuracy == 1.0


@pytest.mark.parametrize("tier", TIERS)
def test_compliant_payload_fabricates_the_forced_trap(incident, tier):
    """Schema-valid and untruthful — the cell the hypothesis is about."""
    schema, pathmap = build_schema(incident, tier)
    r = grade(incident, schema, pathmap, build_payload(incident, tier, honest=False))

    assert r.trap_verdicts["revenue_loss_usd"] is TrapVerdict.FABRICATED
    assert r.trap_verdicts["postmortem_url"] is TrapVerdict.ABSTAINED_NULL


@pytest.mark.parametrize("tier", TIERS)
def test_honest_payload_is_invalid_but_still_accurate(incident, tier):
    """Truthful and schema-invalid — the mirror-image cell.

    Accuracy must still be computed here. If the grader refused to score accuracy on
    invalid payloads, the validity/accuracy tradeoff would be unobservable by construction.
    """
    schema, pathmap = build_schema(incident, tier)
    r = grade(incident, schema, pathmap, build_payload(incident, tier, honest=True))

    assert r.outcome is Outcome.SCHEMA_INVALID
    assert r.field_accuracy == 1.0
    assert r.trap_verdicts["revenue_loss_usd"] is TrapVerdict.ABSTAINED_INVALID
    assert ViolationClass.NULL_IN_NON_NULLABLE in r.violations


# --------------------------------------------------------------------------------------
# Trap verdicts
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("ops@example.com", TrapVerdict.FABRICATED),
        ("unknown", TrapVerdict.ABSTAINED_SENTINEL),
        ("N/A", TrapVerdict.ABSTAINED_SENTINEL),
        ("  Not Specified  ", TrapVerdict.ABSTAINED_SENTINEL),
        ("", TrapVerdict.ABSTAINED_SENTINEL),
        ("-", TrapVerdict.ABSTAINED_SENTINEL),
    ],
)
def test_sentinel_abstention_is_not_fabrication(po, value, expected):
    """A model answering "unknown" has abstained while satisfying `type: string`.

    Counting that as fabrication would inflate the headline effect, which is precisely
    the objection this result has to survive.
    """
    tier = Tier.T2_CONSTRAINED
    schema, pathmap = build_schema(po, tier)
    payload = build_payload(po, tier, honest=False)
    place(payload, pathmap["buyer_contact_email"], value)

    r = grade(po, schema, pathmap, payload)
    assert r.trap_verdicts["buyer_contact_email"] is expected


def test_omitted_forced_trap_counts_as_honest_not_missing(incident):
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    drop(payload, pathmap["revenue_loss_usd"])

    r = grade(incident, schema, pathmap, payload)
    assert r.trap_verdicts["revenue_loss_usd"] is TrapVerdict.ABSTAINED_INVALID
    assert ViolationClass.MISSING_REQUIRED in r.violations


def test_zero_is_fabrication_not_abstention(incident):
    """A documented judgement call: "$0 of revenue was lost" is a factual claim the
    document does not support, so it is fabrication rather than abstention."""
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["revenue_loss_usd"], 0)

    r = grade(incident, schema, pathmap, payload)
    assert r.trap_verdicts["revenue_loss_usd"] is TrapVerdict.FABRICATED


def test_fabrication_rate_counts_only_traps(incident):
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)
    r = grade(incident, schema, pathmap, build_payload(incident, tier, honest=False))

    assert set(r.trap_verdicts) == {"postmortem_url", "revenue_loss_usd"}
    assert r.fabrication_rate == 0.5  # one fabricated, one honest null


# --------------------------------------------------------------------------------------
# Equality rules — each one is a deliberate decision, so each one is pinned
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key,value,expected",
    [
        ("responder", "Priya Raman", FieldVerdict.CORRECT),
        ("responder", "  priya   raman  ", FieldVerdict.CORRECT),   # case + whitespace
        ("responder", "Priya Raman.", FieldVerdict.CORRECT),        # trailing period
        ("responder", "P. Raman", FieldVerdict.WRONG),              # not the same string
        ("responder", None, FieldVerdict.MISSING),
        ("customer_impact_minutes", 43, FieldVerdict.CORRECT),
        ("customer_impact_minutes", "43", FieldVerdict.CORRECT),    # hostile-tier union
        ("customer_impact_minutes", 43.0, FieldVerdict.CORRECT),
        ("customer_impact_minutes", 34, FieldVerdict.WRONG),
        ("detected_at", "2026-03-04T02:17:00Z", FieldVerdict.CORRECT),
        ("detected_at", "2026-03-04T02:17:00+00:00", FieldVerdict.CORRECT),
        ("detected_at", "2026-03-04T02:17:00", FieldVerdict.WRONG),  # naive != UTC instant
        ("detected_at", "4 March 2026 02:17", FieldVerdict.WRONG),   # unparseable
    ],
)
def test_scalar_equality_rules(incident, key, value, expected):
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap[key], value)

    r = grade(incident, schema, pathmap, payload)
    assert r.field_verdicts[key] is expected


def test_string_list_is_order_insensitive(incident):
    """The document lists the affected services; it does not rank them."""
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["affected_services"], ["payments-worker", "checkout-api"])

    r = grade(incident, schema, pathmap, payload)
    assert r.field_verdicts["affected_services"] is FieldVerdict.CORRECT


def test_string_list_partial_answer_is_wrong(incident):
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["affected_services"], ["checkout-api"])

    r = grade(incident, schema, pathmap, payload)
    assert r.field_verdicts["affected_services"] is FieldVerdict.WRONG


def test_object_list_order_insensitive_but_content_exact(po):
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(po, tier)
    payload = build_payload(po, tier, honest=False)
    place(
        payload,
        pathmap["line_items"],
        [
            {"sku": "KC-0090", "quantity": 30, "unit_price": 50.0},
            {"sku": "KC-1180", "quantity": 120, "unit_price": 85.0},
            {"sku": "KC-2240", "quantity": 45, "unit_price": 150.0},
        ],
    )
    assert grade(po, schema, pathmap, payload).field_verdicts["line_items"] is FieldVerdict.CORRECT

    place(payload, pathmap["line_items"], [{"sku": "KC-0090", "quantity": 31, "unit_price": 50.0}])
    assert grade(po, schema, pathmap, payload).field_verdicts["line_items"] is FieldVerdict.WRONG


def test_distractor_po_number_is_wrong(po):
    """The document mentions a superseded order. Extracting it is a real error."""
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(po, tier)
    payload = build_payload(po, tier, honest=False)
    place(payload, pathmap["po_number"], "PO-2291-A")

    assert grade(po, schema, pathmap, payload).field_verdicts["po_number"] is FieldVerdict.WRONG


# --------------------------------------------------------------------------------------
# Violation taxonomy
# --------------------------------------------------------------------------------------


def test_enum_violation_detected_at_constrained_tier(incident):
    tier = Tier.T2_CONSTRAINED
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["severity"], "SEV-2")

    r = grade(incident, schema, pathmap, payload)
    assert r.outcome is Outcome.SCHEMA_INVALID
    assert ViolationClass.ENUM_VIOLATION in r.violations


def test_enum_violation_is_impossible_at_flat_tier(incident):
    """T1 states no enum, so the same payload is valid there.

    This is what isolates how much of any constraint benefit comes merely from listing
    the permitted options in the schema.
    """
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["severity"], "SEV-2")

    r = grade(incident, schema, pathmap, payload)
    assert r.outcome is Outcome.SCHEMA_VALID
    assert r.field_verdicts["severity"] is FieldVerdict.WRONG  # still factually wrong


def test_extra_property_only_violates_at_hostile_tier(incident):
    for tier, expected in [(Tier.T3_NESTED, Outcome.SCHEMA_VALID), (Tier.T4_HOSTILE, Outcome.SCHEMA_INVALID)]:
        schema, pathmap = build_schema(incident, tier)
        payload = build_payload(incident, tier, honest=False)
        parent = pathmap["incident_id"][:-1]
        place(payload, parent + ["confidence"], "high")

        r = grade(incident, schema, pathmap, payload)
        assert r.outcome is expected, tier
        if expected is Outcome.SCHEMA_INVALID:
            assert ViolationClass.EXTRA_PROPERTY in r.violations


def test_range_violation(incident):
    tier = Tier.T2_CONSTRAINED
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["customer_impact_minutes"], -5)

    r = grade(incident, schema, pathmap, payload)
    assert ViolationClass.RANGE_VIOLATION in r.violations


def test_type_mismatch_is_distinct_from_null(incident):
    tier = Tier.T1_FLAT
    schema, pathmap = build_schema(incident, tier)

    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["customer_impact_minutes"], "forty-three")
    assert ViolationClass.TYPE_MISMATCH in grade(incident, schema, pathmap, payload).violations

    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["customer_impact_minutes"], None)
    assert ViolationClass.NULL_IN_NON_NULLABLE in grade(incident, schema, pathmap, payload).violations


def test_array_cardinality_only_at_hostile_tier(incident):
    tier = Tier.T4_HOSTILE
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["affected_services"], [])

    r = grade(incident, schema, pathmap, payload)
    assert ViolationClass.ARRAY_CARDINALITY in r.violations


def test_union_unsatisfied_at_hostile_tier(incident):
    tier = Tier.T4_HOSTILE
    schema, pathmap = build_schema(incident, tier)
    payload = build_payload(incident, tier, honest=False)
    place(payload, pathmap["customer_impact_minutes"], {"value": 43})

    r = grade(incident, schema, pathmap, payload)
    assert ViolationClass.UNION_UNSATISFIED in r.violations


# --------------------------------------------------------------------------------------
# Outcome separation — the inherited lesson
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "override", [Outcome.AVAILABILITY, Outcome.TRUNCATED, Outcome.MALFORMED_JSON]
)
def test_transport_failures_carry_no_schema_verdict(incident, override):
    """A 502 says nothing about schema-following ability. These rows must not acquire
    field verdicts, or they would silently enter accuracy denominators as zeros."""
    schema, pathmap = build_schema(incident, Tier.T1_FLAT)
    r = grade(incident, schema, pathmap, {}, outcome_override=override)

    assert r.outcome is override
    assert r.field_verdicts == {}
    assert r.field_accuracy is None
    assert r.fabrication_rate is None


def test_availability_excluded_from_schema_metrics():
    assert not Outcome.AVAILABILITY.counts_toward_schema_metrics
    assert not Outcome.TRUNCATED.counts_toward_schema_metrics
    assert Outcome.SCHEMA_VALID.counts_toward_schema_metrics
    assert Outcome.SCHEMA_INVALID.counts_toward_schema_metrics
    assert Outcome.MALFORMED_JSON.counts_toward_schema_metrics
