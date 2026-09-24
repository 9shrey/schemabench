"""Analysis and statistics tests.

The two that matter most are the calibration pair:

* `test_no_effect_is_reported_as_null` — the analysis must not manufacture a finding.
* `test_planted_effect_is_detected` — it must find one that is really there.

Together they make a null result *interpretable*. Without the second, "we looked and found
nothing" is indistinguishable from "our analysis cannot see anything", and the study's
pre-commitment to reporting a null H1 would be worthless.
"""

from __future__ import annotations

import math

import pytest

from schemabench.analysis import (
    _fabricated_any,
    accuracy_by_mode,
    contrast_modes,
    gradable,
    mode_support,
    pair_by_mode,
    tier_deltas,
    trap_profile,
    validity_by_tier,
    violation_profile,
)
from schemabench.stats import cohens_h, mcnemar_exact, wilson


def row(
    *,
    model="m/a",
    doc="incident",
    tier="T1_flat",
    mode="strict",
    repeat=0,
    outcome="schema_valid",
    valid=True,
    traps=None,
    violations=(),
    accuracy=1.0,
    mode_honored=True,
    disposition="ok",
):
    return {
        "key": f"{model}{doc}{tier}{mode}{repeat}",
        "model": model, "doc_id": doc, "tier": tier, "mode": mode, "repeat": repeat,
        "outcome": outcome, "schema_valid": valid, "violations": list(violations),
        "field_accuracy": accuracy, "fabrication_rate": None,
        "trap_verdicts": traps if traps is not None else {"t1": "abstained_null"},
        "field_verdicts": {}, "disposition": disposition, "mode_honored": mode_honored,
        "delivery_channel": "content", "parse_recovery": "direct",
        "latency_s": 1.0, "tokens_out": 100, "finish_reason": "stop", "from_cache": False,
    }


# --------------------------------------------------------------------------------------
# Statistics primitives
# --------------------------------------------------------------------------------------


def test_wilson_stays_inside_unit_interval_at_the_boundary():
    """The reason for not using the normal approximation: at p=0 or p=1 it produces
    intervals extending past the boundary, and this study's numbers live there."""
    for n in (5, 20, 100):
        lo = wilson(0, n)
        hi = wilson(n, n)
        assert 0.0 <= lo.lo <= lo.hi <= 1.0
        assert 0.0 <= hi.lo <= hi.hi <= 1.0
    assert wilson(0, 20).value == 0.0
    assert wilson(20, 20).value == 1.0


def test_wilson_interval_narrows_with_n():
    wide = wilson(5, 10)
    narrow = wilson(50, 100)
    assert (narrow.hi - narrow.lo) < (wide.hi - wide.lo)


def test_wilson_handles_zero_total():
    p = wilson(0, 0)
    assert p.total == 0 and math.isnan(p.value)
    assert "n/a" in str(p)


def test_mcnemar_with_no_discordant_pairs_is_not_evidence_of_equivalence():
    """p=1.0 encodes 'no evidence of a difference', which is not 'evidence of no
    difference'. Reporting it any other way would overclaim from zero information."""
    r = mcnemar_exact(0, 0, n_pairs=40)
    assert r.p_value == 1.0
    assert r.discordant == 0
    assert r.direction == "none"


def test_mcnemar_is_symmetric_and_directional():
    a = mcnemar_exact(12, 2)
    b = mcnemar_exact(2, 12)
    assert a.p_value == pytest.approx(b.p_value)
    assert a.direction == "A>B"
    assert b.direction == "B>A"


def test_mcnemar_detects_a_lopsided_split():
    assert mcnemar_exact(18, 2).p_value < 0.01
    assert mcnemar_exact(11, 9).p_value > 0.05


def test_mcnemar_exact_matches_known_value():
    # b=10, c=0 -> two-sided exact p = 2 * 0.5^10
    assert mcnemar_exact(10, 0).p_value == pytest.approx(2 * 0.5**10)


def test_cohens_h_sign_and_magnitude():
    assert cohens_h(0.9, 0.1) > 0
    assert cohens_h(0.1, 0.9) < 0
    assert abs(cohens_h(0.5, 0.5)) < 1e-12


# --------------------------------------------------------------------------------------
# Denominator discipline
# --------------------------------------------------------------------------------------


def test_availability_and_truncation_are_dropped_before_any_metric():
    rows = [
        row(outcome="schema_valid"),
        row(outcome="availability", doc="purchase_order"),
        row(outcome="truncated", doc="shipment"),
    ]
    assert len(gradable(rows)) == 1


def test_validity_by_tier_excludes_untested_rows():
    rows = [
        row(tier="T1_flat", valid=True),
        row(tier="T1_flat", valid=False, doc="shipment"),
        row(tier="T1_flat", outcome="availability", valid=False, doc="job_posting"),
    ]
    p = validity_by_tier(rows)["T1_flat"]
    assert p.total == 2 and p.successes == 1  # the 502 row is not a failure


# --------------------------------------------------------------------------------------
# Pairing
# --------------------------------------------------------------------------------------


def test_pairing_matches_on_model_doc_tier_and_repeat():
    rows = [
        row(mode="strict", model="m/a", doc="incident"),
        row(mode="prompt_only", model="m/a", doc="incident"),
        row(mode="strict", model="m/b", doc="incident"),
    ]
    pairs = pair_by_mode(rows, "strict", "prompt_only")
    assert len(pairs) == 1
    assert pairs[0][0]["model"] == "m/a"


def test_half_pairs_are_dropped():
    """If one mode fails to reach the provider more often than the other, keeping
    unmatched rows would compare different subsets of the grid and blame the mode."""
    rows = [
        row(mode="strict", doc="incident"),
        row(mode="prompt_only", doc="incident"),
        row(mode="strict", doc="shipment"),
        row(mode="prompt_only", doc="shipment", outcome="availability"),
    ]
    assert len(pair_by_mode(rows, "strict", "prompt_only")) == 1


# --------------------------------------------------------------------------------------
# Calibration — the pair that makes a null result interpretable
# --------------------------------------------------------------------------------------


def _paired_rows(n, *, strict_fab, prompt_fab, strict_valid=True, prompt_valid=True):
    """n matched pairs with fabrication/validity fixed per mode."""
    out = []
    for i in range(n):
        out.append(row(
            mode="strict", doc=f"d{i}", valid=strict_valid,
            traps={"t": "fabricated" if strict_fab else "abstained_null"},
        ))
        out.append(row(
            mode="prompt_only", doc=f"d{i}", valid=prompt_valid,
            traps={"t": "fabricated" if prompt_fab else "abstained_null"},
        ))
    return out


def test_no_effect_is_reported_as_null():
    """Identical behaviour in both modes must produce H1 NULL, not a spurious finding."""
    rows = _paired_rows(40, strict_fab=True, prompt_fab=True)
    c = contrast_modes(rows, "strict", "prompt_only")

    assert c.n_pairs == 40
    assert c.fabrication_test.discordant == 0
    assert c.fabrication_test.p_value == 1.0
    assert "NULL" in c.verdict()


def test_planted_effect_is_detected():
    """The power check. A clean, large effect must come back SUPPORTED — otherwise a null
    result from the real run would be uninterpretable."""
    rows = _paired_rows(
        40, strict_fab=True, prompt_fab=False, strict_valid=True, prompt_valid=False
    )
    c = contrast_modes(rows, "strict", "prompt_only")

    assert c.validity_test.p_value < 0.001
    assert c.fabrication_test.p_value < 0.001
    assert c.fabrication_a.value > c.fabrication_b.value
    assert "H1 SUPPORTED" in c.verdict()
    assert abs(c.effect_size_fabrication) > 0.8  # large


def test_validity_gain_without_fabrication_cost_is_not_h1():
    """The outcome that would refute the hypothesis rather than support it."""
    rows = _paired_rows(
        40, strict_fab=False, prompt_fab=False, strict_valid=True, prompt_valid=False
    )
    assert "NOT SUPPORTED" in contrast_modes(rows, "strict", "prompt_only").verdict()


def test_fabrication_without_validity_gain_is_partial():
    rows = _paired_rows(
        40, strict_fab=True, prompt_fab=False, strict_valid=True, prompt_valid=True
    )
    assert "PARTIAL" in contrast_modes(rows, "strict", "prompt_only").verdict()


def test_sentinel_abstention_is_not_counted_as_fabrication():
    assert not _fabricated_any(row(traps={"a": "abstained_sentinel", "b": "abstained_null"}))
    assert _fabricated_any(row(traps={"a": "abstained_sentinel", "b": "fabricated"}))


# --------------------------------------------------------------------------------------
# Profiles and H4
# --------------------------------------------------------------------------------------


def test_violation_profile_is_normalised_within_model():
    """Answers 'when this model fails, how does it fail' — independent of how often."""
    rows = [
        row(model="m/a", violations=["enum_violation"] * 3 + ["type_mismatch"]),
        row(model="m/b", doc="shipment", violations=["missing_required"]),
    ]
    prof = violation_profile(rows)
    assert prof["m/a"]["enum_violation"] == pytest.approx(0.75)
    assert sum(prof["m/a"].values()) == pytest.approx(1.0)
    assert prof["m/b"] == {"missing_required": 1.0}


def test_trap_profile_covers_all_verdicts():
    rows = [row(traps={"a": "fabricated", "b": "abstained_null"})]
    assert trap_profile(rows)["m/a"] == {"fabricated": 0.5, "abstained_null": 0.5}


def test_mode_support_includes_unavailable_rows():
    """Unlike every other metric here. Mode rejection is a property of the request, so
    excluding rows that produced no answer would hide the behaviour being measured."""
    rows = [
        row(mode="strict", outcome="availability", disposition="rejected_mode", mode_honored=False),
        row(mode="strict", doc="shipment", mode_honored=True),
    ]
    s = mode_support(rows)["m/a"]["strict"]
    assert s["n"] == 2
    assert s["rejected_outright"] == 1


def test_accepted_then_ignored_is_flagged_as_misadvertised():
    """The failure that looks like success — worse for a caller than an honest 400."""
    rows = [row(mode="tool_call", doc=f"d{i}", mode_honored=False, disposition="ok") for i in range(3)]
    assert "MISADVERTISED" in mode_support(rows)["m/a"]["tool_call"]["verdict"]


def test_intermittent_rejection_is_not_reported_as_supported():
    """A mode that 400s on some fraction of otherwise identical requests is not something
    a caller can rely on, and averaging it into 'supported' would get someone paged."""
    rows = [row(mode="strict", doc="a", mode_honored=True)] * 3 + [
        row(mode="strict", doc="b", mode_honored=False, disposition="rejected_mode")
    ]
    assert "intermittent" in mode_support(rows)["m/a"]["strict"]["verdict"]


def test_prompt_only_has_no_support_verdict():
    rows = [row(mode="prompt_only", mode_honored=None)]
    assert "n/a" in mode_support(rows)["m/a"]["prompt_only"]["verdict"]


def test_accuracy_spans_valid_and_invalid_payloads():
    """A response can be structurally wrong and factually right. Excluding invalid ones
    would make the validity/accuracy tradeoff unobservable by construction."""
    rows = [
        row(mode="strict", valid=True, accuracy=0.5),
        row(mode="strict", doc="shipment", valid=False, outcome="schema_invalid", accuracy=1.0),
    ]
    assert accuracy_by_mode(rows)["strict"] == {"mean": 0.75, "n": 2}


def test_tier_deltas_are_adjacent_steps():
    by_tier = validity_by_tier(
        [row(tier=t, doc=f"d{i}", valid=(t == "T1_flat"))
         for i, t in enumerate(["T1_flat", "T2_constrained", "T3_nested", "T4_hostile"])]
    )
    deltas = tier_deltas(by_tier)
    assert [d["from"] for d in deltas] == ["T1_flat", "T2_constrained", "T3_nested"]
    assert deltas[0]["delta"] == -1.0
