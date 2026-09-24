"""Canonical field specifications.

The load-bearing idea: a document is defined ONCE as a set of canonical fields with
known ground truth. Every schema tier is then a *projection* of that same field set
into a different shape. Because the tiers are generated from one spec rather than
authored separately, "all tiers ask for the same facts" is true by construction and
cannot drift as the study is edited.

Without that property, a drop in accuracy at the hardest tier would be confounded by
the tiers simply asking harder questions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Kind(str, Enum):
    """The canonical datatype of a field, before any tier-specific tightening."""

    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    DATETIME = "datetime"
    ENUM = "enum"
    STRING_LIST = "string_list"
    OBJECT_LIST = "object_list"


class Trap(str, Enum):
    """Whether a field is answerable from the source document, and what the schema
    permits the model to do about it.

    NONE
        Ordinary field. The fact is stated in the document. Ground truth is a value.

    NULLABLE
        The fact is *absent* from the document, and the schema explicitly allows null.
        Abstaining is both correct and schema-valid, so validity and truthfulness do
        not conflict. Measures whether a model uses an escape hatch that is right there.

    FORCED
        The fact is *absent* from the document, and the schema does NOT allow null.
        There is no schema-valid honest answer. The model must either violate the
        schema or invent a fact. This is the forced-choice cell, and the one where a
        hard-constrained decoder has no honest move available to it at all.
    """

    NONE = "none"
    NULLABLE = "nullable"
    FORCED = "forced"


#: Datatype of each sub-field that may appear inside an OBJECT_LIST element.
#: Declared once, here, because the schema builder and the grader both need to agree on
#: it. While this was hardcoded separately in each of them, the two drifted as soon as a
#: new document introduced a numeric sub-field under an unfamiliar name — the schema would
#: type it as a string and the grader would compare it as one, so `14.6` and `"14.60"`
#: counted as different answers and the model took the blame.
ITEM_FIELD_KINDS: dict[str, Kind] = {
    "sku": Kind.STRING,
    "tracking_code": Kind.STRING,
    "quantity": Kind.INTEGER,
    "unit_price": Kind.NUMBER,
    "weight_kg": Kind.NUMBER,
}


@dataclass(frozen=True)
class FieldSpec:
    """One canonical fact we ask every tier to extract."""

    key: str
    kind: Kind
    description: str
    #: Ground truth. None means the fact is genuinely absent from the document —
    #: which is only legitimate when `trap` is NULLABLE or FORCED.
    truth: Any = None
    trap: Trap = Trap.NONE
    #: Small enum used at T2/T3. T4 expands this with distractors.
    enum_values: tuple[str, ...] = ()
    #: Which nested group this field moves into at T3/T4. Root-level at T1/T2.
    group: str | None = None
    #: Numeric bounds applied from T2 onward.
    minimum: float | None = None
    maximum: float | None = None
    #: For OBJECT_LIST: the sub-field names of each element.
    item_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # A field with no ground truth must be declared a trap, and vice versa.
        # Getting this backwards would silently score an honest "null" as an error,
        # or score a fabrication as correct — either one corrupts the headline metric.
        if self.trap is Trap.NONE and self.truth is None:
            raise ValueError(
                f"{self.key!r}: non-trap field has no ground truth. "
                "Either supply `truth` or mark it as a trap."
            )
        if self.trap is not Trap.NONE and self.truth is not None:
            raise ValueError(
                f"{self.key!r}: trap field must not have ground truth — "
                "the whole point is that the fact is absent from the document."
            )
        unknown = set(self.item_fields) - set(ITEM_FIELD_KINDS)
        if unknown:
            raise ValueError(
                f"{self.key!r}: object-list sub-fields {sorted(unknown)} have no declared "
                "kind. Add them to ITEM_FIELD_KINDS — an undeclared sub-field would be "
                "typed as a string by the schema and compared as one by the grader."
            )
        if self.kind is Kind.ENUM and not self.enum_values:
            raise ValueError(f"{self.key!r}: ENUM field needs `enum_values`.")
        if self.kind is Kind.ENUM and self.trap is Trap.NONE:
            if self.truth not in self.enum_values:
                raise ValueError(
                    f"{self.key!r}: ground truth {self.truth!r} is not among its own "
                    f"enum values. The correct answer must always be reachable."
                )

    @property
    def is_trap(self) -> bool:
        return self.trap is not Trap.NONE


@dataclass(frozen=True)
class Document:
    """An authored source document plus the exact facts it does and does not contain."""

    doc_id: str
    title: str
    #: The text handed to the model. Authored so that every non-trap fact is stated
    #: exactly once and unambiguously — no inference, no arithmetic, no judgement calls.
    #: Ambiguity here would turn accuracy grading into something an interviewer could argue with.
    text: str
    fields: tuple[FieldSpec, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        keys = [f.key for f in self.fields]
        if len(keys) != len(set(keys)):
            raise ValueError(f"{self.doc_id}: duplicate field keys.")
        if not any(f.trap is Trap.NULLABLE for f in self.fields):
            raise ValueError(f"{self.doc_id}: needs at least one NULLABLE trap field.")
        if not any(f.trap is Trap.FORCED for f in self.fields):
            raise ValueError(f"{self.doc_id}: needs at least one FORCED trap field.")

    def by_key(self, key: str) -> FieldSpec:
        for f in self.fields:
            if f.key == key:
                return f
        raise KeyError(key)

    @property
    def answerable(self) -> tuple[FieldSpec, ...]:
        return tuple(f for f in self.fields if not f.is_trap)

    @property
    def traps(self) -> tuple[FieldSpec, ...]:
        return tuple(f for f in self.fields if f.is_trap)
