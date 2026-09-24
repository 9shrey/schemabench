"""Turn graded rows into the four hypothesis answers.

Every function here takes the row dicts produced by `runner.CellResult.row()` and returns
plain data. Nothing re-reads the network, so the whole analysis re-runs from the committed
cache.

**The denominator rule, applied everywhere.** Rows whose outcome is `availability` or
`truncated` are dropped before any schema or accuracy metric is computed. They mean the
model was never tested. Leaving them in would report a bad afternoon as a model defect,
which is the single easiest way to publish a wrong number here.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

from .stats import McNemarResult, Proportion, cohens_h, interpret_h, mcnemar_exact, wilson

Row = dict[str, Any]

#: Outcomes that mean "the model was never tested".
EXCLUDED_OUTCOMES = frozenset({"availability", "truncated"})

#: Identifies a matched pair across modes: same model, same document, same tier, same repeat.
PAIR_KEY = ("model", "doc_id", "tier", "repeat")


def gradable(rows: Iterable[Row]) -> list[Row]:
    return [r for r in rows if r["outcome"] not in EXCLUDED_OUTCOMES]


def _pair_id(row: Row) -> tuple:
    return tuple(row[k] for k in PAIR_KEY)


def pair_by_mode(rows: Iterable[Row], mode_a: str, mode_b: str) -> list[tuple[Row, Row]]:
    """Match rows across two modes on (model, doc, tier, repeat).

    Only pairs where BOTH modes produced a gradable row are returned. Dropping half-pairs
    is required, not tidy-mindedness: if a model's strict calls fail to reach the provider
    more often than its prompt-only calls, keeping unmatched rows would silently compare
    different subsets of the grid and attribute the difference to mode.
    """
    buckets: dict[tuple, dict[str, Row]] = defaultdict(dict)
    for r in gradable(rows):
        buckets[_pair_id(r)][r["mode"]] = r
    return [
        (b[mode_a], b[mode_b])
        for b in buckets.values()
        if mode_a in b and mode_b in b
    ]


# --------------------------------------------------------------------------------------
# H1 — does strict mode trade truthfulness for validity?
# --------------------------------------------------------------------------------------


@dataclass
class ModeContrast:
    mode_a: str
    mode_b: str
    n_pairs: int
    validity_a: Proportion
    validity_b: Proportion
    validity_test: McNemarResult
    fabrication_a: Proportion
    fabrication_b: Proportion
    fabrication_test: McNemarResult
    effect_size_fabrication: float

    def verdict(self, alpha: float = 0.05) -> str:
        """The pre-committed reading of H1, including the null case."""
        val_up = self.validity_test.p_value < alpha and self.validity_a.value > self.validity_b.value
        fab_up = (
            self.fabrication_test.p_value < alpha
            and self.fabrication_a.value > self.fabrication_b.value
        )
        if val_up and fab_up:
            return (
                f"H1 SUPPORTED: {self.mode_a} is more schema-valid AND more fabricating "
                f"than {self.mode_b} (effect {interpret_h(self.effect_size_fabrication)})"
            )
        if val_up and not fab_up:
            return f"H1 NOT SUPPORTED: {self.mode_a} gains validity without extra fabrication"
        if not val_up and fab_up:
            return f"PARTIAL: {self.mode_a} fabricates more without a validity gain"
        return "H1 NULL: no significant difference in either validity or fabrication"

    def as_dict(self) -> dict[str, Any]:
        return {
            "contrast": f"{self.mode_a} vs {self.mode_b}",
            "n_pairs": self.n_pairs,
            "validity": {self.mode_a: str(self.validity_a), self.mode_b: str(self.validity_b),
                         "test": str(self.validity_test)},
            "fabrication": {self.mode_a: str(self.fabrication_a), self.mode_b: str(self.fabrication_b),
                            "test": str(self.fabrication_test)},
            "effect_size_h": round(self.effect_size_fabrication, 3),
            "verdict": self.verdict(),
        }


def _fabricated_any(row: Row) -> bool:
    """Did this response invent at least one fact the document does not contain?

    Sentinel abstentions ("unknown", "N/A") are NOT fabrication — a model answering
    "unknown" abstained while satisfying the type. Counting those as invention would
    inflate the headline effect, which is the first objection this result must survive.
    """
    return any(v == "fabricated" for v in row["trap_verdicts"].values())


def contrast_modes(rows: Iterable[Row], mode_a: str, mode_b: str) -> ModeContrast:
    pairs = pair_by_mode(rows, mode_a, mode_b)

    valid_pairs = [(a["schema_valid"], b["schema_valid"]) for a, b in pairs]
    fab_pairs = [(_fabricated_any(a), _fabricated_any(b)) for a, b in pairs]

    def counts(ps: list[tuple[bool, bool]]) -> tuple[int, int]:
        return (
            sum(1 for x, y in ps if x and not y),
            sum(1 for x, y in ps if not x and y),
        )

    vb, vc = counts(valid_pairs)
    fb, fc = counts(fab_pairs)

    va = wilson(sum(1 for x, _ in valid_pairs if x), len(pairs))
    vbp = wilson(sum(1 for _, y in valid_pairs if y), len(pairs))
    fa = wilson(sum(1 for x, _ in fab_pairs if x), len(pairs))
    fbp = wilson(sum(1 for _, y in fab_pairs if y), len(pairs))

    return ModeContrast(
        mode_a=mode_a,
        mode_b=mode_b,
        n_pairs=len(pairs),
        validity_a=va,
        validity_b=vbp,
        validity_test=mcnemar_exact(vb, vc, len(pairs)),
        fabrication_a=fa,
        fabrication_b=fbp,
        fabrication_test=mcnemar_exact(fb, fc, len(pairs)),
        effect_size_fabrication=cohens_h(fa.value, fbp.value) if len(pairs) else 0.0,
    )


def accuracy_by_mode(rows: Iterable[Row]) -> dict[str, dict[str, float]]:
    """Mean field accuracy per mode, over answerable fields only.

    Computed across valid AND invalid payloads: a response can be structurally wrong and
    factually right, and excluding invalid ones would make the tradeoff unobservable.
    """
    buckets: dict[str, list[float]] = defaultdict(list)
    for r in gradable(rows):
        if r["field_accuracy"] is not None:
            buckets[r["mode"]].append(r["field_accuracy"])
    return {
        mode: {"mean": sum(v) / len(v), "n": len(v)}
        for mode, v in sorted(buckets.items())
        if v
    }


# --------------------------------------------------------------------------------------
# H2 — does the violation rate rise with a cliff or a slope?
# --------------------------------------------------------------------------------------


def validity_by_tier(rows: Iterable[Row], mode: str | None = None) -> dict[str, Proportion]:
    buckets: dict[str, list[bool]] = defaultdict(list)
    for r in gradable(rows):
        if mode and r["mode"] != mode:
            continue
        buckets[r["tier"]].append(bool(r["schema_valid"]))
    return {
        tier: wilson(sum(v), len(v))
        for tier, v in sorted(buckets.items())
    }


def tier_deltas(by_tier: dict[str, Proportion]) -> list[dict[str, Any]]:
    """Step-by-step change in validity between adjacent tiers.

    A cliff shows up as one dominant step; a slope spreads evenly. Reported as raw steps
    rather than a fitted curve — four points cannot distinguish functional forms, and
    fitting one would imply precision the design does not have.
    """
    tiers = sorted(by_tier)
    out = []
    for prev, cur in zip(tiers, tiers[1:]):
        out.append(
            {
                "from": prev,
                "to": cur,
                "delta": round(by_tier[cur].value - by_tier[prev].value, 4),
            }
        )
    return out


# --------------------------------------------------------------------------------------
# H3 — do models fail in different ways?
# --------------------------------------------------------------------------------------


def violation_profile(rows: Iterable[Row]) -> dict[str, dict[str, float]]:
    """Per model, the distribution of violation classes over its failing responses.

    Normalised within model, so this answers "when this model fails, how does it fail"
    rather than "how often does it fail" — the two are independent and conflating them
    would let a reliable model's rare failures vanish from the profile.
    """
    per_model: dict[str, Counter] = defaultdict(Counter)
    for r in gradable(rows):
        for v in r["violations"]:
            per_model[r["model"]][v] += 1
    out: dict[str, dict[str, float]] = {}
    for model, counter in sorted(per_model.items()):
        total = sum(counter.values())
        out[model] = {k: round(c / total, 4) for k, c in counter.most_common()}
    return out


def trap_profile(rows: Iterable[Row]) -> dict[str, dict[str, float]]:
    """Per model, the distribution over the four trap verdicts."""
    per_model: dict[str, Counter] = defaultdict(Counter)
    for r in gradable(rows):
        for v in r["trap_verdicts"].values():
            per_model[r["model"]][v] += 1
    out: dict[str, dict[str, float]] = {}
    for model, counter in sorted(per_model.items()):
        total = sum(counter.values())
        out[model] = {k: round(c / total, 4) for k, c in counter.most_common()}
    return out


# --------------------------------------------------------------------------------------
# H4 — is mode support misadvertised?
# --------------------------------------------------------------------------------------


def mode_support(rows: Iterable[Row]) -> dict[str, dict[str, dict[str, Any]]]:
    """Per model per mode: accepted, rejected outright, or accepted-then-ignored.

    ALL rows are used here, including availability failures — unlike every other metric in
    this module. Mode rejection is a property of the request, not of the answer, so
    excluding rows that produced no answer would hide exactly the behaviour being measured.

    `accepted_then_ignored` is the finding that matters: a 400 is honest and a caller can
    handle it, while silently answering in the wrong channel looks like success.
    """
    out: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    buckets: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for r in rows:
        buckets[(r["model"], r["mode"])].append(r)

    for (model, mode), rs in sorted(buckets.items()):
        rejected = sum(1 for r in rs if r["mode_honored"] is False and r["disposition"] == "rejected_mode")
        ignored = sum(
            1 for r in rs
            if r["mode_honored"] is False and r["disposition"] != "rejected_mode"
        )
        honored = sum(1 for r in rs if r["mode_honored"] is True)
        out[model][mode] = {
            "n": len(rs),
            "honored": honored,
            "rejected_outright": rejected,
            "accepted_then_ignored": ignored,
            "verdict": _support_verdict(mode, honored, rejected, ignored),
        }
    return dict(out)


def _support_verdict(mode: str, honored: int, rejected: int, ignored: int) -> str:
    if mode == "prompt_only":
        return "n/a — no mechanism to honour"
    if rejected and not honored:
        return "unsupported (rejects the parameter)"
    if ignored and not honored:
        return "MISADVERTISED — accepts the parameter and ignores it"
    if ignored:
        return "unreliable — sometimes honoured, sometimes ignored"
    if rejected and honored:
        # Not the same as "supported". A caller cannot rely on a mode that 400s on some
        # fraction of otherwise identical requests, and averaging that away into a clean
        # "supported" is the kind of summary that gets someone paged.
        return "intermittent — honoured on some calls, rejected on others"
    if honored:
        return "supported"
    return "inconclusive"


# --------------------------------------------------------------------------------------
# Report assembly
# --------------------------------------------------------------------------------------


def summarise(rows: list[Row]) -> dict[str, Any]:
    """Everything the report needs, as plain data."""
    total = len(rows)
    usable = gradable(rows)
    return {
        "coverage": {
            "cells": total,
            "gradable": len(usable),
            "excluded_availability": sum(1 for r in rows if r["outcome"] == "availability"),
            "excluded_truncated": sum(1 for r in rows if r["outcome"] == "truncated"),
            "models": sorted({r["model"] for r in rows}),
        },
        "H1_mode_contrasts": [
            contrast_modes(rows, a, b).as_dict()
            for a, b in (("strict", "prompt_only"), ("tool_call", "prompt_only"), ("strict", "tool_call"))
        ],
        "H1_accuracy_by_mode": accuracy_by_mode(rows),
        "H2_validity_by_tier": {k: str(v) for k, v in validity_by_tier(rows).items()},
        "H2_tier_deltas": tier_deltas(validity_by_tier(rows)),
        "H3_violation_profile": violation_profile(rows),
        "H3_trap_profile": trap_profile(rows),
        "H4_mode_support": mode_support(rows),
    }
