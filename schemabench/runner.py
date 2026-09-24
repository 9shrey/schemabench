"""Grid enumeration and the resumable run loop.

Order of operations per cell, and none of it is negotiable at 50 requests/day:

    cache hit?  -> grade from cache, spend nothing
    budget left? -> no: stop cleanly, report what remains
    yes          -> throttle, call, cache the response, record the spend, grade

Grading always happens from the cached response, never from the live one. That means a
grader change is re-run offline over data already paid for, and the two paths cannot
drift apart — the alternative silently produces one set of numbers for fresh calls and
another for replayed ones.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from .cache import ResponseCache
from .cases.documents import DOCUMENTS, DOCUMENTS_BY_ID
from .cases.schemas import TIERS, Tier, build_schema
from .grader import GradeResult, Outcome, grade
from .ledger import BudgetExhausted, Ledger
from .parsing import parse_payload
from .providers.base import MODES, CallRequest, CallResponse, Disposition, Mode, Provider


@dataclass
class CellResult:
    request: CallRequest
    response: CallResponse
    result: GradeResult
    parse_recovery: str | None = None
    from_cache: bool = False

    def row(self) -> dict[str, Any]:
        """Flat record for analysis. One row per cell, nothing derived."""
        return {
            "key": self.request.cache_key,
            "model": self.request.model,
            "doc_id": self.request.doc_id,
            "tier": self.request.tier,
            "mode": self.request.mode.value,
            "repeat": self.request.repeat,
            "disposition": self.response.disposition.value,
            "outcome": self.result.outcome.value,
            "mode_honored": self.response.mode_honored,
            "delivery_channel": self.response.delivery_channel,
            "parse_recovery": self.parse_recovery,
            "schema_valid": self.result.schema_valid,
            "violations": [v.value for v in self.result.violations],
            "field_accuracy": self.result.field_accuracy,
            "fabrication_rate": self.result.fabrication_rate,
            "trap_verdicts": {k: v.value for k, v in self.result.trap_verdicts.items()},
            "field_verdicts": {k: v.value for k, v in self.result.field_verdicts.items()},
            "latency_s": self.response.latency_s,
            "tokens_out": self.response.tokens_out,
            "finish_reason": self.response.finish_reason,
            "from_cache": self.from_cache,
        }


@dataclass
class RunReport:
    cells: list[CellResult] = field(default_factory=list)
    spent: int = 0
    served_from_cache: int = 0
    stopped_early: str | None = None

    def rows(self) -> list[dict[str, Any]]:
        return [c.row() for c in self.cells]


def build_grid(
    models: Iterable[str],
    *,
    doc_ids: Iterable[str] | None = None,
    tiers: Iterable[Tier] | None = None,
    modes: Iterable[Mode] | None = None,
    repeats: int = 1,
    max_tokens: int = 8000,
) -> list[CallRequest]:
    """Enumerate the full cartesian grid.

    Model varies slowest and repeat fastest, so a run cut short by the daily cap leaves
    whole models finished rather than every model partially done. A half-finished model
    contributes nothing analysable; a finished one does.
    """
    docs = [DOCUMENTS_BY_ID[d] for d in doc_ids] if doc_ids else list(DOCUMENTS)
    tier_list = list(tiers) if tiers else list(TIERS)
    mode_list = list(modes) if modes else list(MODES)

    grid: list[CallRequest] = []
    for model in models:
        for doc in docs:
            for tier in tier_list:
                schema, _ = build_schema(doc, tier)
                for mode in mode_list:
                    for rep in range(repeats):
                        grid.append(
                            CallRequest(
                                model=model,
                                mode=mode,
                                doc_id=doc.doc_id,
                                tier=tier.value,
                                repeat=rep,
                                document_text=doc.text,
                                schema=schema,
                                max_tokens=max_tokens,
                            )
                        )
    return grid


def _grade_response(req: CallRequest, resp: CallResponse) -> tuple[GradeResult, str | None]:
    """Map a transport disposition plus a payload onto a graded result."""
    doc = DOCUMENTS_BY_ID[req.doc_id]
    schema, pathmap = build_schema(doc, Tier(req.tier))

    if resp.disposition is Disposition.UNAVAILABLE:
        return grade(doc, schema, pathmap, None, outcome_override=Outcome.AVAILABILITY), None
    if resp.disposition is Disposition.TRUNCATED:
        return grade(doc, schema, pathmap, None, outcome_override=Outcome.TRUNCATED), None
    if resp.disposition is Disposition.REJECTED_MODE:
        # The model declined the mechanism. That is an H4 observation about the mode, not
        # evidence about schema-following, so it is excluded from schema metrics the same
        # way an outage is.
        return grade(doc, schema, pathmap, None, outcome_override=Outcome.AVAILABILITY), None

    parsed = parse_payload(resp.raw_text)
    if not parsed.ok:
        return grade(doc, schema, pathmap, None, outcome_override=Outcome.MALFORMED_JSON), None

    return grade(doc, schema, pathmap, parsed.payload), parsed.recovery


def run(
    grid: list[CallRequest],
    provider: Provider,
    *,
    cache: ResponseCache | None = None,
    ledger: Ledger | None = None,
    spend: bool = True,
    on_progress=None,
) -> RunReport:
    """Execute a grid, cache-first and budget-aware.

    `spend=False` grades only what is already cached and never calls the provider — the
    mode used to re-derive every number after a grader change.
    """
    cache = cache or ResponseCache()
    ledger = ledger or Ledger()
    report = RunReport()

    for req in grid:
        cached = cache.get(req.cache_key)
        if cached is not None:
            result, recovery = _grade_response(req, cached)
            report.cells.append(
                CellResult(req, cached, result, parse_recovery=recovery, from_cache=True)
            )
            report.served_from_cache += 1
            if on_progress:
                on_progress(report.cells[-1])
            continue

        if not spend:
            continue

        try:
            ledger.reserve_slot()
        except BudgetExhausted as exc:
            report.stopped_early = str(exc)
            break

        ledger.throttle()
        resp = provider.call(req)
        cache.put(resp)
        ledger.record(
            key=req.cache_key,
            model=req.model,
            mode=req.mode.value,
            disposition=resp.disposition.value,
        )
        report.spent += 1

        result, recovery = _grade_response(req, resp)
        report.cells.append(CellResult(req, resp, result, parse_recovery=recovery))
        if on_progress:
            on_progress(report.cells[-1])

    return report
