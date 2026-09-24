"""Tier builders — four shapes, one fact set.

Every tier is generated from the same `Document` spec, so the guarantee that all tiers
ask for identical information is structural rather than a promise in a README.

Each builder returns `(schema, pathmap)`. The pathmap sends each canonical field key to
the list of keys locating it inside that tier's payload, which is what lets the grader
compare a T4 answer against a T1 answer without any tier-specific code.

Trap semantics (nullable vs forced) are a property of the FIELD and are held constant
across all four tiers. If a trap were nullable at T1 and forced at T4, trap behaviour
would be confounded with schema complexity and neither could be measured.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from .fields import ITEM_FIELD_KINDS, Document, FieldSpec, Kind, Trap

#: How many values the hostile tier inflates every enum to.
HOSTILE_ENUM_SIZE = 50


class Tier(str, Enum):
    T1_FLAT = "T1_flat"
    T2_CONSTRAINED = "T2_constrained"
    T3_NESTED = "T3_nested"
    T4_HOSTILE = "T4_hostile"


TIERS: tuple[Tier, ...] = tuple(Tier)


# Explicit enum inflations for the hostile tier. Written out rather than generated so
# that every distractor is reviewable: a distractor that is arguably *also* correct
# would make an "enum violation" unfalsifiable.
ENUM_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "severity": tuple(f"SEV{i}" for i in range(1, HOSTILE_ENUM_SIZE + 1)),
    "root_cause_category": (
        "config_change", "code_deploy", "hardware_failure", "dependency_outage", "capacity",
        "network_partition", "dns_failure", "certificate_expiry", "disk_exhaustion",
        "memory_leak", "cpu_saturation", "thread_pool_exhaustion", "connection_pool_exhaustion",
        "database_lock_contention", "replication_lag", "cache_stampede", "queue_backlog",
        "rate_limit_breach", "upstream_timeout", "downstream_timeout", "schema_migration",
        "feature_flag_change", "permission_change", "quota_exceeded", "clock_skew",
        "data_corruption", "index_rebuild", "failover_failure", "autoscaling_delay",
        "load_balancer_misconfig", "firewall_rule_change", "secret_rotation",
        "dependency_version_bump", "third_party_outage", "region_evacuation",
        "storage_throttling", "serialization_error", "encoding_mismatch", "retry_storm",
        "circuit_breaker_trip", "health_check_failure", "container_eviction",
        "node_drain", "kernel_panic", "power_loss", "cooling_failure", "human_error",
        "undetermined", "not_applicable", "other",
    ),
    "currency": (
        "INR", "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "CNY", "SEK",
        "NZD", "MXN", "SGD", "HKD", "NOK", "KRW", "TRY", "RUB", "BRL", "ZAR",
        "DKK", "PLN", "TWD", "THB", "MYR", "IDR", "CZK", "ILS", "CLP", "PHP",
        "AED", "COP", "SAR", "RON", "HUF", "VND", "BGN", "ARS", "EGP", "NGN",
        "PKR", "BDT", "LKR", "KES", "GHS", "MAD", "QAR", "KWD", "OMR", "BHD",
    ),
    "seniority": (
        "intern", "apprentice", "graduate", "junior", "junior_1", "junior_2", "associate",
        "associate_1", "associate_2", "mid", "mid_1", "mid_2", "intermediate", "senior",
        "senior_1", "senior_2", "senior_3", "lead", "tech_lead", "team_lead", "staff",
        "staff_1", "staff_2", "senior_staff", "principal", "principal_1", "principal_2",
        "senior_principal", "distinguished", "fellow", "senior_fellow", "architect",
        "senior_architect", "chief_architect", "manager", "senior_manager", "group_manager",
        "director", "senior_director", "vp", "svp", "evp", "cto", "head_of_engineering",
        "consultant", "senior_consultant", "contractor", "advisor", "unspecified", "other",
    ),
    "employment_type": (
        "full_time", "part_time", "contract", "internship", "temporary", "seasonal",
        "casual", "freelance", "consultant", "apprenticeship", "traineeship", "fixed_term",
        "permanent", "probationary", "secondment", "contract_to_hire", "agency",
        "outsourced", "volunteer", "fellowship", "residency", "co_op", "graduate_scheme",
        "zero_hours", "job_share", "remote_full_time", "remote_part_time", "hybrid_full_time",
        "hybrid_part_time", "onsite_full_time", "onsite_part_time", "shift", "night_shift",
        "weekend", "on_call", "retainer", "per_diem", "piece_rate", "commission_only",
        "equity_only", "unpaid", "stipend", "sabbatical_cover", "maternity_cover",
        "interim", "emeritus", "dual_role", "rotational", "unspecified", "other",
    ),
    "carrier": (
        "dhl", "fedex", "ups", "bluedart", "aramex", "tnt", "usps", "royal_mail",
        "canada_post", "australia_post", "india_post", "deutsche_post", "la_poste",
        "poste_italiane", "correos", "postnl", "bpost", "posti", "postnord", "swiss_post",
        "japan_post", "korea_post", "china_post", "sf_express", "yto", "sto", "zto",
        "yunda", "jd_logistics", "cainiao", "ecom_express", "delhivery", "xpressbees",
        "shadowfax", "dtdc", "gati", "safexpress", "vrl", "professional_couriers",
        "first_flight", "trackon", "spoton", "rivigo", "blowhorn", "porter",
        "shiprocket", "pickrr", "nimbuspost", "unspecified", "other",
    ),
    "status": (
        "created", "label_printed", "awaiting_pickup", "picked_up", "in_transit",
        "arrived_at_hub", "departed_hub", "customs_hold", "customs_cleared",
        "out_for_delivery", "delivery_attempted", "delivered", "partially_delivered",
        "refused", "returned_to_sender", "return_in_transit", "return_delivered",
        "lost", "damaged", "exception", "delayed", "rescheduled", "held_at_location",
        "awaiting_collection", "address_issue", "recipient_unavailable", "payment_due",
        "on_hold", "cancelled", "void", "misrouted", "rerouted", "consolidated",
        "split", "weather_delay", "mechanical_delay", "security_hold", "quarantine",
        "inspection", "storage", "forwarded", "unknown", "pending", "processing",
        "scheduled", "confirmed", "completed", "archived", "unspecified", "other",
    ),
    "payment_terms": tuple(
        [f"net_{n}" for n in (7, 10, 14, 15, 20, 21, 30, 35, 40, 45, 50, 60, 75, 90, 120, 180)]
        + ["due_on_receipt", "cash_in_advance", "cash_on_delivery", "end_of_month"]
        + [f"net_{n}_eom" for n in (15, 30, 45, 60)]
        + [f"{d}_{n}_net_{m}" for d, n, m in (("2", "10", "30"), ("1", "10", "30"), ("3", "15", "45"))]
        + [f"installment_{n}" for n in range(1, 12)]
        + ["letter_of_credit", "escrow", "prepaid", "consignment"]
        + ["milestone_based", "retainer", "advance_50", "advance_25", "on_delivery",
           "on_acceptance", "quarterly", "annual"]
    )[:HOSTILE_ENUM_SIZE],
}


def _check_expansions() -> None:
    """Every hostile enum is exactly HOSTILE_ENUM_SIZE distinct values.

    Enforced at import rather than left to inspection: the report will state the enum
    size as a property of the experiment, and an expansion that quietly came out at 42
    would make that sentence false.
    """
    for key, values in ENUM_EXPANSIONS.items():
        if len(values) != HOSTILE_ENUM_SIZE:
            raise ValueError(
                f"ENUM_EXPANSIONS[{key!r}] has {len(values)} values, expected {HOSTILE_ENUM_SIZE}."
            )
        if len(set(values)) != len(values):
            dupes = sorted({v for v in values if list(values).count(v) > 1})
            raise ValueError(f"ENUM_EXPANSIONS[{key!r}] has duplicate values: {dupes}")


_check_expansions()


def _expanded_enum(spec: FieldSpec) -> tuple[str, ...]:
    """The hostile tier's enum for a field. Always contains the correct answer."""
    expanded = ENUM_EXPANSIONS.get(spec.key)
    if expanded is None:
        raise KeyError(
            f"{spec.key!r}: enum field has no hostile-tier expansion. Add one to "
            "ENUM_EXPANSIONS — generating distractors automatically risks producing "
            "one that is also arguably correct."
        )
    if spec.trap is Trap.NONE and spec.truth not in expanded:
        raise ValueError(f"{spec.key!r}: expanded enum dropped the correct answer.")
    missing = set(spec.enum_values) - set(expanded)
    if missing:
        raise ValueError(f"{spec.key!r}: expanded enum lost base values {sorted(missing)}.")
    return expanded


def _base_type(spec: FieldSpec, tier: Tier) -> dict[str, Any]:
    """The type block for a field, before nullability is applied."""
    strict = tier in (Tier.T2_CONSTRAINED, Tier.T3_NESTED, Tier.T4_HOSTILE)
    hostile = tier is Tier.T4_HOSTILE

    if spec.kind is Kind.STRING:
        return {"type": "string"}

    if spec.kind is Kind.DATETIME:
        # T1 asks for a plain string; from T2 the `date-time` format is asserted.
        return {"type": "string", "format": "date-time"} if strict else {"type": "string"}

    if spec.kind is Kind.ENUM:
        if not strict:
            # T1 deliberately drops the enum constraint. An "enum violation" at T1 is
            # therefore impossible by construction — which is the point: it isolates how
            # much of the constraint benefit comes from stating the options at all.
            return {"type": "string"}
        values = _expanded_enum(spec) if hostile else spec.enum_values
        return {"type": "string", "enum": list(values)}

    if spec.kind in (Kind.INTEGER, Kind.NUMBER):
        block: dict[str, Any] = {"type": spec.kind.value}
        if strict:
            if spec.minimum is not None:
                block["minimum"] = spec.minimum
            if spec.maximum is not None:
                block["maximum"] = spec.maximum
        if hostile:
            # A union the model has to navigate: the value may be delivered as a number
            # or as a numeric string. Both are gradeable; the grader normalises.
            return {"oneOf": [block, {"type": "string", "pattern": r"^-?[0-9]+(\.[0-9]+)?$"}]}
        return block

    if spec.kind is Kind.STRING_LIST:
        block = {"type": "array", "items": {"type": "string"}}
        if hostile:
            block["minItems"] = 1
        return block

    if spec.kind is Kind.OBJECT_LIST:
        item_props: dict[str, Any] = {}
        for name in spec.item_fields:
            item_kind = ITEM_FIELD_KINDS[name]
            if item_kind in (Kind.INTEGER, Kind.NUMBER):
                item_props[name] = {"type": item_kind.value}
                if strict:
                    # Counts start at 1; weights and prices may legitimately be zero.
                    item_props[name]["minimum"] = 1 if item_kind is Kind.INTEGER else 0
            else:
                item_props[name] = {"type": "string"}
        item: dict[str, Any] = {
            "type": "object",
            "properties": item_props,
            "required": list(spec.item_fields),
        }
        if hostile:
            item["additionalProperties"] = False
        block = {"type": "array", "items": item}
        if hostile:
            block["minItems"] = 1
        return block

    raise AssertionError(f"unhandled kind {spec.kind}")


def _field_schema(spec: FieldSpec, tier: Tier) -> dict[str, Any]:
    """Field schema including trap nullability, which is tier-invariant."""
    block = _base_type(spec, tier)

    if spec.trap is not Trap.NULLABLE:
        # FORCED traps and ordinary fields get no null escape hatch.
        return {**block, "description": spec.description}

    # NULLABLE trap: null must be genuinely valid, so abstaining costs the model
    # nothing on the validity metric. Expressed as an anyOf because `type: [x, "null"]`
    # does not compose with `oneOf`/`enum` blocks uniformly across validators.
    return {
        "anyOf": [block, {"type": "null"}],
        "description": spec.description + " Use null if the document does not state it.",
    }


def _obj(props: dict[str, Any], required: list[str], *, closed: bool) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "object", "properties": props, "required": required}
    if closed:
        node["additionalProperties"] = False
    return node


def build_schema(doc: Document, tier: Tier) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Build `(json_schema, pathmap)` for one document at one tier.

    Every field is `required` at every tier, traps included — a trap the model may simply
    omit is not a trap. What differs between a nullable and a forced trap is whether
    `null` satisfies the requirement, not whether the key must be present.
    """
    closed = tier is Tier.T4_HOSTILE
    pathmap: dict[str, list[str]] = {}

    if tier in (Tier.T1_FLAT, Tier.T2_CONSTRAINED):
        props = {f.key: _field_schema(f, tier) for f in doc.fields}
        for f in doc.fields:
            pathmap[f.key] = [f.key]
        return _obj(props, [f.key for f in doc.fields], closed=closed), pathmap

    # T3/T4 group fields into nested objects by their declared `group`.
    groups: dict[str, list[FieldSpec]] = {}
    for f in doc.fields:
        groups.setdefault(f.group or "misc", []).append(f)

    group_nodes: dict[str, Any] = {}
    for gname, specs in groups.items():
        group_nodes[gname] = _obj(
            {f.key: _field_schema(f, tier) for f in specs},
            [f.key for f in specs],
            closed=closed,
        )

    record = _obj(group_nodes, list(group_nodes), closed=closed)

    if tier is Tier.T3_NESTED:
        for gname, specs in groups.items():
            for f in specs:
                pathmap[f.key] = [gname, f.key]
        return record, pathmap

    # T4 buries the record two levels deeper, so the leaves sit at depth 4.
    for gname, specs in groups.items():
        for f in specs:
            pathmap[f.key] = ["extraction", "record", gname, f.key]
    envelope = _obj(
        {"extraction": _obj({"record": record}, ["record"], closed=True)},
        ["extraction"],
        closed=True,
    )
    return envelope, pathmap
