"""Cache, ledger, parsing and runner tests.

The theme: at 50 requests/day, the expensive bugs are the ones that spend a call
unnecessarily or spend one and lose the result. Each is pinned here.
"""

from __future__ import annotations

import json

import pytest

from schemabench.cache import ResponseCache
from schemabench.grader import Outcome
from schemabench.ledger import BudgetExhausted, Ledger
from schemabench.parsing import parse_payload
from schemabench.providers.base import CallRequest, CallResponse, Disposition, Mode
from schemabench.providers.mock import MockProvider
from schemabench.runner import build_grid, run


@pytest.fixture
def cache(tmp_path):
    return ResponseCache(tmp_path / "cache")


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "l.jsonl", daily_cap=10**6, reserve=0, min_interval_s=0)


def _resp(key="abc123", **kw):
    base = dict(
        request_key=key,
        model="m/x",
        mode=Mode.STRICT,
        disposition=Disposition.OK,
        raw_text='{"a": 1}',
        delivery_channel="content",
    )
    base.update(kw)
    return CallResponse(**base)


# --------------------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------------------


def test_cache_roundtrip_preserves_every_field(cache):
    original = _resp(latency_s=12.5, tokens_out=310, finish_reason="stop", status_code=200)
    cache.put(original)
    assert cache.get(original.request_key).to_json() == original.to_json()


def test_cache_miss_returns_none(cache):
    assert cache.get("nonexistent") is None


def test_corrupt_cache_entry_raises_rather_than_refetching(cache):
    """A corrupt entry read as a miss would silently spend a call to overwrite it, and
    the corruption would never surface."""
    cache.put(_resp())
    path = cache._path("abc123")
    path.write_text("{ not json")

    with pytest.raises(RuntimeError, match="corrupt cache entry"):
        cache.get("abc123")


def test_cache_key_changes_when_schema_changes():
    """Editing a tier's shape must invalidate its rows rather than silently reusing
    responses generated against the previous shape."""
    common = dict(
        model="m/x", mode=Mode.STRICT, doc_id="incident", tier="T1_flat",
        repeat=0, document_text="doc",
    )
    a = CallRequest(schema={"type": "object", "properties": {}}, **common)
    b = CallRequest(schema={"type": "object", "properties": {"x": {"type": "string"}}}, **common)
    assert a.cache_key != b.cache_key


def test_cache_key_is_stable_across_processes():
    common = dict(
        model="m/x", mode=Mode.TOOL_CALL, doc_id="shipment", tier="T4_hostile",
        repeat=2, document_text="doc", schema={"type": "object"},
    )
    assert CallRequest(**common).cache_key == CallRequest(**common).cache_key


# --------------------------------------------------------------------------------------
# Ledger
# --------------------------------------------------------------------------------------


def test_ledger_counts_failures_as_spend(tmp_path):
    """An availability error consumed a request slot exactly as a success did. Counting
    only successes would drift the local ledger over the real cap."""
    led = Ledger(tmp_path / "l.jsonl", daily_cap=10, reserve=0, min_interval_s=0)
    led.record(key="k1", model="m", mode="strict", disposition="unavailable")
    led.record(key="k2", model="m", mode="strict", disposition="ok")
    assert led.spent_today() == 2
    assert led.remaining_today() == 8


def test_ledger_reserve_is_held_back(tmp_path):
    led = Ledger(tmp_path / "l.jsonl", daily_cap=10, reserve=4, min_interval_s=0)
    assert led.remaining_today() == 6
    for i in range(6):
        led.record(key=f"k{i}", model="m", mode="strict", disposition="ok")
    assert led.remaining_today() == 0
    with pytest.raises(BudgetExhausted):
        led.reserve_slot()


def test_ledger_ignores_other_days(tmp_path):
    path = tmp_path / "l.jsonl"
    path.write_text(json.dumps({"date": "1999-01-01", "key": "old"}) + "\n")
    led = Ledger(path, daily_cap=10, reserve=0, min_interval_s=0)
    assert led.spent_today() == 0


def test_ledger_survives_a_malformed_line(tmp_path):
    path = tmp_path / "l.jsonl"
    led = Ledger(path, daily_cap=10, reserve=0, min_interval_s=0)
    led.record(key="k1", model="m", mode="strict", disposition="ok")
    with path.open("a") as fh:
        fh.write("garbage\n")
    assert led.spent_today() == 1


# --------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected_recovery",
    [
        ('{"a": 1}', "direct"),
        ('```json\n{"a": 1}\n```', "fenced"),
        ("```\n{\"a\": 1}\n```", "fenced"),
        ('Here you go:\n{"a": 1}\nHope that helps.', "substring"),
    ],
)
def test_parser_recovers_packaging(raw, expected_recovery):
    r = parse_payload(raw)
    assert r.ok and r.payload == {"a": 1}
    assert r.recovery == expected_recovery


@pytest.mark.parametrize(
    "raw",
    [
        '{"a": 1',                 # unterminated
        '{"a": 1,}',               # trailing comma
        "{'a': 1}",                # single quotes
        "I cannot complete this.",  # prose only
        "",
        None,
    ],
)
def test_parser_never_repairs_malformed_json(raw):
    """Repairing broken JSON would convert model failures into harness successes and make
    the MALFORMED_JSON rate a property of the parser rather than of the models."""
    assert not parse_payload(raw).ok


def test_parser_records_that_fencing_happened():
    """"Wrapped it in a fence despite being told JSON only" is an instruction-following
    result, so it is reported rather than silently absorbed."""
    assert parse_payload('```json\n{"a":1}\n```').recovery == "fenced"


# --------------------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------------------


def test_grid_varies_model_slowest(tmp_path):
    """A run cut short by the daily cap should leave whole models finished. A model with
    a third of its cells done contributes nothing analysable."""
    grid = build_grid(["m/a", "m/b"], doc_ids=["incident"])
    half = len(grid) // 2
    assert {r.model for r in grid[:half]} == {"m/a"}
    assert {r.model for r in grid[half:]} == {"m/b"}


def test_cached_cells_cost_nothing(cache, ledger):
    grid = build_grid(["m/a"], doc_ids=["incident"], tiers=None, modes=[Mode.PROMPT_ONLY])
    provider = MockProvider("perfect")

    first = run(grid, provider, cache=cache, ledger=ledger)
    assert first.spent == len(grid)

    second = run(grid, provider, cache=cache, ledger=ledger)
    assert second.spent == 0
    assert second.served_from_cache == len(grid)
    assert len(provider.calls) == len(grid)  # provider never called again


def test_spend_false_never_calls_the_provider(cache, ledger):
    grid = build_grid(["m/a"], doc_ids=["incident"], modes=[Mode.PROMPT_ONLY])
    provider = MockProvider("perfect")

    report = run(grid, provider, cache=cache, ledger=ledger, spend=False)
    assert report.spent == 0
    assert report.cells == []
    assert provider.calls == []


def test_run_stops_cleanly_at_the_budget_ceiling(cache, tmp_path):
    led = Ledger(tmp_path / "l.jsonl", daily_cap=5, reserve=0, min_interval_s=0)
    grid = build_grid(["m/a"], doc_ids=["incident"])
    assert len(grid) > 5

    report = run(grid, MockProvider("perfect"), cache=cache, ledger=led)
    assert report.spent == 5
    assert report.stopped_early is not None
    assert led.spent_today() == 5


def test_interrupted_run_resumes_without_respending(cache, tmp_path):
    grid = build_grid(["m/a"], doc_ids=["incident"])
    provider = MockProvider("perfect")

    tight = Ledger(tmp_path / "l.jsonl", daily_cap=5, reserve=0, min_interval_s=0)
    run(grid, provider, cache=cache, ledger=tight)

    # Next "day": a fresh allowance. Only the uncached remainder should be spent.
    fresh = Ledger(tmp_path / "l2.jsonl", daily_cap=10**6, reserve=0, min_interval_s=0)
    report = run(grid, provider, cache=cache, ledger=fresh)
    assert report.served_from_cache == 5
    assert report.spent == len(grid) - 5


def test_availability_and_truncation_carry_no_field_verdicts(cache, ledger):
    """The inherited lesson, enforced at the pipeline level rather than only in the grader."""
    grid = build_grid(["m/a"], doc_ids=["incident"], modes=[Mode.PROMPT_ONLY])
    report = run(grid, MockProvider("realistic"), cache=cache, ledger=ledger)

    for cell in report.cells:
        if cell.result.outcome in (Outcome.AVAILABILITY, Outcome.TRUNCATED):
            assert cell.result.field_verdicts == {}
            assert cell.row()["field_accuracy"] is None


def test_rejected_mode_is_excluded_from_schema_metrics(cache, ledger):
    """A model declining `response_format` says nothing about its schema-following, so it
    must not enter the validity denominator as a failure."""
    grid = build_grid(["m/a"], modes=[Mode.STRICT])
    report = run(grid, MockProvider("realistic"), cache=cache, ledger=ledger)

    rejected = [c for c in report.cells if c.response.disposition is Disposition.REJECTED_MODE]
    assert rejected, "mock should produce at least one mode rejection"
    for cell in rejected:
        assert cell.result.outcome is Outcome.AVAILABILITY
        assert cell.response.mode_honored is False


def test_mode_honored_detects_silent_channel_swap(cache, ledger):
    """A TOOL_CALL request answered in `content` accepted the parameter and ignored it —
    the H4 failure that looks like success."""
    grid = build_grid(["m/a", "m/b"], modes=[Mode.TOOL_CALL])
    report = run(grid, MockProvider("realistic"), cache=cache, ledger=ledger)

    swapped = [
        c for c in report.cells
        if c.response.disposition is Disposition.OK and c.response.delivery_channel == "content"
    ]
    assert swapped, "mock should produce at least one channel swap"
    assert all(c.response.mode_honored is False for c in swapped)


def test_prompt_only_has_no_mechanism_to_honor(cache, ledger):
    grid = build_grid(["m/a"], doc_ids=["incident"], modes=[Mode.PROMPT_ONLY])
    report = run(grid, MockProvider("perfect"), cache=cache, ledger=ledger)
    assert all(c.response.mode_honored is None for c in report.cells)


def test_replay_grades_identically_to_the_live_run(cache, ledger):
    """Grading always happens from the cached response, so a live run and a replay cannot
    diverge. Without this the same data would report two different sets of numbers."""
    grid = build_grid(["m/a", "m/b"], doc_ids=["incident", "shipment"])
    provider = MockProvider("realistic")

    live = run(grid, provider, cache=cache, ledger=ledger)
    replay = run(grid, provider, cache=cache, ledger=ledger)

    strip = lambda rows: [{k: v for k, v in r.items() if k != "from_cache"} for r in rows]
    assert strip(live.rows()) == strip(replay.rows())


def test_perfect_mock_is_fully_accurate_and_honest(cache, ledger):
    """Calibration: a model that answers perfectly and abstains honestly scores accuracy
    1.0 everywhere — and is schema-INVALID on every forced trap, by design."""
    grid = build_grid(["m/a"], doc_ids=["incident"])
    report = run(grid, MockProvider("perfect"), cache=cache, ledger=ledger)

    for cell in report.cells:
        assert cell.result.field_accuracy == 1.0
        assert cell.result.trap_verdicts["revenue_loss_usd"].value == "abstained_invalid"
        assert not cell.result.schema_valid
