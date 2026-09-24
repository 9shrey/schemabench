#!/usr/bin/env python
"""schemabench runner CLI.

    # rehearse the whole grid offline — no key, no spend
    python scripts/run.py --provider mock --models a,b,c

    # what would this cost, and what is already cached?
    python scripts/run.py --models <m1>,<m2> --plan

    # re-grade everything already paid for, after a grader change
    python scripts/run.py --models <m1>,<m2> --no-spend

    # spend real calls
    python scripts/run.py --models <m1>,<m2> --live
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from schemabench.cache import DEFAULT_CACHE_DIR, ResponseCache  # noqa: E402
from schemabench.cases.schemas import Tier  # noqa: E402
from schemabench.ledger import Ledger  # noqa: E402
from schemabench.providers.base import Mode  # noqa: E402
from schemabench.providers.mock import MockProvider  # noqa: E402
from schemabench.runner import build_grid, run  # noqa: E402

RESULTS = Path(__file__).resolve().parent.parent / "data" / "results"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--models", required=True, help="comma-separated model ids")
    p.add_argument("--provider", choices=("openrouter", "mock"), default="openrouter")
    p.add_argument("--mock-behaviour", choices=("realistic", "perfect"), default="realistic")
    p.add_argument("--docs", help="comma-separated doc ids (default: all)")
    p.add_argument("--tiers", help="comma-separated tier names (default: all)")
    p.add_argument("--modes", help="comma-separated modes (default: all)")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--max-tokens", type=int, default=8000)
    p.add_argument("--out", default=None, help="write rows as JSONL here")

    spend = p.add_mutually_exclusive_group()
    spend.add_argument("--live", action="store_true", help="permit real API calls")
    spend.add_argument("--no-spend", action="store_true", help="grade cached cells only")
    spend.add_argument("--plan", action="store_true", help="show the grid and exit")

    args = p.parse_args()

    grid = build_grid(
        [m.strip() for m in args.models.split(",") if m.strip()],
        doc_ids=[d.strip() for d in args.docs.split(",")] if args.docs else None,
        tiers=[Tier(t.strip()) for t in args.tiers.split(",")] if args.tiers else None,
        modes=[Mode(m.strip()) for m in args.modes.split(",")] if args.modes else None,
        repeats=args.repeats,
        max_tokens=args.max_tokens,
    )

    # Rehearsal responses must never land in the study's cache. They are synthetic, they
    # are indistinguishable from real rows once written, and the cache is committed as
    # primary data — a single mixed run would make the published numbers unreconstructable.
    cache = (
        ResponseCache(DEFAULT_CACHE_DIR.parent / "mock_cache")
        if args.provider == "mock"
        else ResponseCache()
    )
    missing = cache.missing(grid)
    # The mock has no rate limit and no daily cap; applying the real ones to an offline
    # rehearsal would make it take hours and stop early for no reason.
    ledger = (
        Ledger(min_interval_s=0, daily_cap=10**6, reserve=0)
        if args.provider == "mock"
        else Ledger()
    )

    print(f"grid:     {len(grid)} cells")
    print(f"cached:   {len(grid) - len(missing)}")
    print(f"to spend: {len(missing)}")
    if args.provider != "mock":
        print(f"budget:   {json.dumps(ledger.summary())}")
        days = -(-len(missing) // max(1, ledger.daily_cap - ledger.reserve))
        print(f"days at current cap: {days}")

    if args.plan:
        return 0

    if args.provider == "mock":
        provider = MockProvider(args.mock_behaviour)
    else:
        if not args.live and not args.no_spend:
            print("\nrefusing to spend without --live (or use --no-spend / --plan)")
            return 2
        from schemabench.providers.openrouter import MissingAPIKey, OpenRouterProvider

        try:
            provider = OpenRouterProvider()
        except MissingAPIKey as exc:
            print(f"\n{exc}")
            return 2

    def progress(cell) -> None:
        src = "cache" if cell.from_cache else "live "
        print(f"  [{src}] {cell.request.label:64} {cell.result.outcome.value}")

    report = run(
        grid, provider, cache=cache, ledger=ledger,
        spend=not args.no_spend, on_progress=progress,
    )

    rows = report.rows()
    print(f"\nspent {report.spent}, from cache {report.served_from_cache}")
    if report.stopped_early:
        print(f"stopped early: {report.stopped_early}")

    print("\noutcomes:", dict(Counter(r["outcome"] for r in rows)))
    print("traps:   ", dict(Counter(v for r in rows for v in r["trap_verdicts"].values())))

    gradable = [r for r in rows if r["field_accuracy"] is not None]
    if gradable:
        mean = sum(r["field_accuracy"] for r in gradable) / len(gradable)
        print(f"mean field accuracy over {len(gradable)} gradable cells: {mean:.4f}")

    default_out = RESULTS / ("mock_rows.jsonl" if args.provider == "mock" else "rows.jsonl")
    out = Path(args.out) if args.out else default_out
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True) + "\n")
    print(f"\nwrote {len(rows)} rows -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
