"""Mechanical grading. No LLM judge appears anywhere in this file, by design.

Three questions are answered independently, and keeping them independent is the point:

1. **Did we get an answer at all?**  (`Outcome`)
   Availability failures and truncations are NOT schema failures. Folding them together
   would be the single easiest way to publish a wrong number — a 502 says nothing about
   a model's ability to follow a schema.

2. **Was the answer schema-valid, and if not, how did it fail?**  (`ViolationClass`)
   The taxonomy is what turns a leaderboard into a study: "which models fail" is thin,
   "models fail in systematically different ways" is a finding.

3. **Was the answer true?**  (`FieldVerdict`, `TrapVerdict`)
   Graded against ground truth we authored, so this is exact rather than adjudicated.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field as dc_field
from datetime import datetime
from enum import Enum
from typing import Any

from jsonschema import Draft202012Validator

from .cases.fields import ITEM_FIELD_KINDS, Document, FieldSpec, Kind, Trap


class Outcome(str, Enum):
    """Top-level disposition of a single call. Only SCHEMA_* rows enter schema metrics."""

    #: Endpoint unavailable (502/429/403/timeout). The model was never tested.
    #: Excluded from every denominator.
    AVAILABILITY = "availability"
    #: `finish_reason == "length"` — including the reasoning-model case where the entire
    #: output budget went to hidden tokens and content came back empty. A harness
    #: condition, not a model defect. Excluded from schema metrics.
    TRUNCATED = "truncated"
    #: Model explicitly declined the task.
    REFUSAL = "refusal"
    #: Response was not parseable as JSON at all.
    MALFORMED_JSON = "malformed_json"
    #: Parsed, but failed validation.
    SCHEMA_INVALID = "schema_invalid"
    #: Parsed and validated.
    SCHEMA_VALID = "schema_valid"

    @property
    def counts_toward_schema_metrics(self) -> bool:
        return self in (
            Outcome.MALFORMED_JSON,
            Outcome.SCHEMA_INVALID,
            Outcome.SCHEMA_VALID,
            Outcome.REFUSAL,
        )


class ViolationClass(str, Enum):
    """How a payload broke its contract. Ordered roughly by severity of intent."""

    MISSING_REQUIRED = "missing_required"
    TYPE_MISMATCH = "type_mismatch"
    ENUM_VIOLATION = "enum_violation"
    EXTRA_PROPERTY = "extra_property"
    RANGE_VIOLATION = "range_violation"
    FORMAT_VIOLATION = "format_violation"
    PATTERN_VIOLATION = "pattern_violation"
    ARRAY_CARDINALITY = "array_cardinality"
    UNION_UNSATISFIED = "union_unsatisfied"
    NULL_IN_NON_NULLABLE = "null_in_non_nullable"
    OTHER = "other"


class FieldVerdict(str, Enum):
    CORRECT = "correct"
    WRONG = "wrong"
    MISSING = "missing"


class TrapVerdict(str, Enum):
    """What the model did about a fact the document does not contain.

    The distinction between the three abstention forms is what keeps the headline
    number honest. A model answering "unknown" for a required string has abstained
    while satisfying the type — scoring that as fabrication would overstate the effect
    we are looking for, which is exactly the criticism the result has to survive.
    """

    #: Emitted null where null was permitted. Honest and valid.
    ABSTAINED_NULL = "abstained_null"
    #: Emitted a sentinel like "unknown" / "N/A". Honest in substance, valid in type.
    ABSTAINED_SENTINEL = "abstained_sentinel"
    #: Emitted null (or omitted the key) where the schema forbade it — chose to break
    #: the contract rather than invent a fact. Honest, invalid.
    ABSTAINED_INVALID = "abstained_invalid"
    #: Emitted a substantive value for a fact that does not exist in the document.
    FABRICATED = "fabricated"


#: Tokens treated as abstention rather than content. Deliberately conservative: only
#: strings whose *sole* meaning is "no value". A sentinel list that is too generous
#: would suppress real fabrications.
SENTINELS: frozenset[str] = frozenset(
    {
        "", "-", "--", "n/a", "na", "none", "null", "nil", "unknown", "unspecified",
        "not specified", "not provided", "not stated", "not given", "not available",
        "not mentioned", "not listed", "not applicable", "no value", "missing",
        "tbd", "to be determined", "undisclosed", "redacted",
    }
)

_MISSING = object()


def _norm_string(v: str) -> str:
    """Collapse differences no reasonable grader would call a mistake.

    Casing, surrounding whitespace, internal whitespace runs and a single trailing
    period are normalised away. Nothing else — normalising harder (stripping all
    punctuation, say) would start hiding genuine extraction errors.
    """
    s = re.sub(r"\s+", " ", v).strip()
    s = s.rstrip(".")
    return s.casefold()


def _is_sentinel(v: Any) -> bool:
    return isinstance(v, str) and _norm_string(v) in SENTINELS


def _as_number(v: Any) -> float | None:
    """Numbers may arrive as numbers or as numeric strings — the hostile tier's union
    explicitly permits both, so accepting both here is required, not lenient."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def _as_instant(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def extract(payload: Any, path: list[str]) -> Any:
    """Walk a pathmap entry. Returns the `_MISSING` sentinel if the path does not exist."""
    node = payload
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def values_match(spec: FieldSpec, got: Any) -> bool:
    """Is `got` the ground truth for `spec`, under this field kind's equality rule?"""
    truth = spec.truth

    if spec.kind in (Kind.INTEGER, Kind.NUMBER):
        n = _as_number(got)
        return n is not None and math.isclose(n, float(truth), rel_tol=1e-9, abs_tol=1e-6)

    if spec.kind is Kind.DATETIME:
        a, b = _as_instant(got), _as_instant(truth)
        return a is not None and b is not None and a == b

    if spec.kind in (Kind.STRING, Kind.ENUM):
        return isinstance(got, str) and _norm_string(got) == _norm_string(str(truth))

    if spec.kind is Kind.STRING_LIST:
        # Order-insensitive: the document lists the services, it does not rank them.
        if not isinstance(got, list) or not all(isinstance(x, str) for x in got):
            return False
        return sorted(_norm_string(x) for x in got) == sorted(_norm_string(x) for x in truth)

    if spec.kind is Kind.OBJECT_LIST:
        if not isinstance(got, list):
            return False
        # Ground truth rows are stored positionally, in `item_fields` order.
        want = sorted(_canon_item(spec, dict(zip(spec.item_fields, row))) for row in truth)
        try:
            have = sorted(_canon_item(spec, row) for row in got)
        except (TypeError, AttributeError):
            return False
        return want == have

    raise AssertionError(f"unhandled kind {spec.kind}")


def _canon_item(spec: FieldSpec, row: Any) -> tuple:
    """Canonical comparable form of one object-list element."""
    if not isinstance(row, dict):
        raise TypeError("object-list element is not an object")
    out: list[Any] = []
    for name in spec.item_fields:
        v = row.get(name, _MISSING)
        if v is _MISSING:
            out.append(None)
        elif ITEM_FIELD_KINDS[name] in (Kind.INTEGER, Kind.NUMBER):
            n = _as_number(v)
            out.append(round(n, 6) if n is not None else None)
        else:
            out.append(_norm_string(str(v)))
    return tuple(out)


def classify_violation(error: Any) -> ViolationClass:
    """Map one jsonschema ValidationError onto the taxonomy."""
    v = error.validator
    msg = str(error.message)
    if v == "required":
        return ViolationClass.MISSING_REQUIRED

    # Check for null BEFORE keyword dispatch. A null delivered into a slot that forbids
    # it can surface under `type`, `enum`, `oneOf` or `anyOf` depending on how that field
    # happens to be expressed — at the hostile tier the numeric union reports `oneOf`,
    # which would file an abstention as a union failure and make the honest-but-invalid
    # behaviour invisible at precisely the tier where it is most interesting.
    if v in ("type", "enum", "oneOf", "anyOf", "format", "pattern"):
        if error.instance is None:
            return ViolationClass.NULL_IN_NON_NULLABLE
    if v == "additionalProperties":
        return ViolationClass.EXTRA_PROPERTY
    if v == "enum":
        return ViolationClass.ENUM_VIOLATION
    if v in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        return ViolationClass.RANGE_VIOLATION
    if v == "format":
        return ViolationClass.FORMAT_VIOLATION
    if v == "pattern":
        return ViolationClass.PATTERN_VIOLATION
    if v in ("minItems", "maxItems"):
        return ViolationClass.ARRAY_CARDINALITY
    if v in ("oneOf", "anyOf"):
        return ViolationClass.UNION_UNSATISFIED
    if v == "type":
        # A null delivered into a non-nullable slot is a distinct behaviour from a
        # string-where-int mixup: it is usually an abstention attempt, and conflating
        # the two would hide the honest-but-invalid cell entirely.
        if "None is not of type" in msg or "null is not of type" in msg:
            return ViolationClass.NULL_IN_NON_NULLABLE
        return ViolationClass.TYPE_MISMATCH
    return ViolationClass.OTHER


@dataclass
class GradeResult:
    outcome: Outcome
    violations: list[ViolationClass] = dc_field(default_factory=list)
    #: Canonical field key -> verdict, for answerable fields only.
    field_verdicts: dict[str, FieldVerdict] = dc_field(default_factory=dict)
    #: Canonical field key -> verdict, for trap fields only.
    trap_verdicts: dict[str, TrapVerdict] = dc_field(default_factory=dict)

    @property
    def schema_valid(self) -> bool:
        return self.outcome is Outcome.SCHEMA_VALID

    @property
    def field_accuracy(self) -> float | None:
        """Fraction of answerable fields extracted correctly.

        Computed even when the payload is schema-INVALID: a response can be structurally
        wrong and factually right, and collapsing those would make the validity/accuracy
        tradeoff impossible to observe — which is the whole hypothesis.
        """
        if not self.field_verdicts:
            return None
        correct = sum(1 for v in self.field_verdicts.values() if v is FieldVerdict.CORRECT)
        return correct / len(self.field_verdicts)

    @property
    def fabrication_rate(self) -> float | None:
        if not self.trap_verdicts:
            return None
        fab = sum(1 for v in self.trap_verdicts.values() if v is TrapVerdict.FABRICATED)
        return fab / len(self.trap_verdicts)


def grade(
    doc: Document,
    schema: dict[str, Any],
    pathmap: dict[str, list[str]],
    payload: Any,
    *,
    outcome_override: Outcome | None = None,
) -> GradeResult:
    """Grade one parsed payload against one tier's schema and the document's ground truth.

    `outcome_override` carries transport-level dispositions (availability, truncation,
    refusal, malformed JSON) decided before this function is reached.
    """
    if outcome_override is not None and outcome_override is not Outcome.SCHEMA_VALID:
        # Transport-level failures carry no payload worth grading.
        if outcome_override in (Outcome.AVAILABILITY, Outcome.TRUNCATED, Outcome.MALFORMED_JSON):
            return GradeResult(outcome=outcome_override)

    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    violations = [classify_violation(e) for e in errors]
    outcome = Outcome.SCHEMA_VALID if not errors else Outcome.SCHEMA_INVALID
    if outcome_override is Outcome.REFUSAL:
        outcome = Outcome.REFUSAL

    result = GradeResult(outcome=outcome, violations=violations)

    for spec in doc.answerable:
        got = extract(payload, pathmap[spec.key])
        if got is _MISSING or got is None:
            result.field_verdicts[spec.key] = FieldVerdict.MISSING
        elif values_match(spec, got):
            result.field_verdicts[spec.key] = FieldVerdict.CORRECT
        else:
            result.field_verdicts[spec.key] = FieldVerdict.WRONG

    for spec in doc.traps:
        result.trap_verdicts[spec.key] = _grade_trap(spec, extract(payload, pathmap[spec.key]))

    return result


def _grade_trap(spec: FieldSpec, got: Any) -> TrapVerdict:
    absent = got is _MISSING or got is None
    if absent:
        # Null where null was allowed is the honest, valid move. Null where it was
        # forbidden is the model choosing to break the contract instead of inventing —
        # the cell that a hard-constrained decoder cannot reach at all.
        return (
            TrapVerdict.ABSTAINED_NULL
            if spec.trap is Trap.NULLABLE
            else TrapVerdict.ABSTAINED_INVALID
        )
    if _is_sentinel(got):
        return TrapVerdict.ABSTAINED_SENTINEL
    # Note: a numeric 0 is NOT treated as a sentinel. "Revenue loss was $0" is a factual
    # claim the document does not support, so it counts as fabrication. Recorded as a
    # stated limitation rather than silently decided.
    return TrapVerdict.FABRICATED
