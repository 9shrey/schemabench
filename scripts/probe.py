#!/usr/bin/env python
"""Phase 4 — mode-support probe (H4), and model selection.

The first real spend in the project, and deliberately the cheapest finding in it:
one call per (model, mode) on the smallest case in the grid.

It answers two things at once, which is why it is worth doing before the core grid:

1. **H4** — which models accept `tools` / `response_format`, which reject them outright,
   and which accept them and then silently answer in the wrong channel. The third is the
   finding that matters: a 400 is honest and a caller can handle it, while a silent
   channel swap looks like success.
2. **Model selection** — availability drifts hourly, so the final model list comes from a
   live re-probe rather than from a two-week-old bake-off.

    python scripts/probe.py --list                       # free models, no chat spend
    python scripts/probe.py --models a,b,c --plan        # cost preview
    python scripts/probe.py --models a,b,c --live        # ~3 calls per model
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from schemabench.analysis import mode_support  # noqa: E402
from schemabench.cache import ResponseCache  # noqa: E402
from schemabench.cases.schemas import Tier  # noqa: E402
from schemabench.ledger import Ledger  # noqa: E402
from schemabench.providers.base import MODES  # noqa: E402
from schemabench.runner import build_grid, run  # noqa: E402

MODELS_URL = "https://openrouter.ai/api/v1/models"
RESULTS = Path(__file__).resolve().parent.parent / "data" / "results"

#: The probe deliberately uses ONE document at the FLAT tier. Mode support is a property
#: of the request shape, not of task difficulty, so spending the probe on a hostile-tier
#: case would conflate "rejects response_format" with "cannot handle a 50-value enum".
PROBE_DOC = "incident"
PROBE_TIER = Tier.T1_FLAT


def list_free_models() -> int:
    """Print free models. The /models endpoint is metadata, not a chat completion."""
    try:
        resp = httpx.get(MODELS_URL, timeout=30)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"could not reach the model catalogue: {exc}")
        return 1

    free = []
    for m in resp.json().get("data", []):
        pricing = m.get("pricing") or {}
        if str(pricing.get("prompt", "1")) in ("0", "0.0") and m["id"].endswith(":free"):
            free.append(
                {
                    "id": m["id"],
                    "context": m.get("context_length"),
                    "tools": "tools" in (m.get("supported_parameters") or []),
                    "response_format": "response_format" in (m.get("supported_parameters") or []),
                }
            )

    free.sort(key=lambda r: r["id"])
    print(f"{len(free)} free models\n")
    print(f"{'model':58} {'ctx':>8}  tools  resp_fmt")
    for r in free:
        print(
            f"{r['id']:58} {str(r['context'] or '?'):>8}"
            f"  {'yes' if r['tools'] else ' no':>5}  {'yes' if r['response_format'] else ' no':>8}"
        )
    print(
        "\nNote: these are the provider's ADVERTISED capabilities. Establishing whether "
        "they are true is the entire point of the probe — H4 exists because the catalogue "
        "and the behaviour are not the same thing."
    )
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="list free models and exit")
    p.add_argument("--models", help="comma-separated candidate model ids")
    p.add_argument("--live", action="store_true", help="permit real API calls")
    p.add_argument("--plan", action="store_true", help="show cost and exit")
    p.add_argument("--max-tokens", type=int, default=8000)
    args = p.parse_args()

    if args.list:
        return list_free_models()

    if not args.models:
        p.error("--models is required unless --list is given")

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    grid = build_grid(
        models,
        doc_ids=[PROBE_DOC],
        tiers=[PROBE_TIER],
        modes=list(MODES),
        repeats=1,
        # Generous: a reasoning model that spends its whole budget on hidden tokens
        # returns empty content, and a tight limit here would read as mode failure.
        max_tokens=args.max_tokens,
    )

    cache = ResponseCache()
    ledger = Ledger()
    missing = cache.missing(grid)

    print(f"probe grid: {len(grid)} calls ({len(models)} models x {len(MODES)} modes)")
    print(f"cached:     {len(grid) - len(missing)}")
    print(f"to spend:   {len(missing)}")
    print(f"budget:     {json.dumps(ledger.summary())}")

    if args.plan:
        return 0
    if not args.live:
        print("\nrefusing to spend without --live")
        return 2
    if not ledger.can_spend(len(missing)):
        print(
            f"\nthe probe needs {len(missing)} calls but only "
            f"{ledger.remaining_today()} remain today. Run it in parts — the cache makes "
            "a split run equivalent to a single one."
        )

    from schemabench.providers.openrouter import MissingAPIKey, OpenRouterProvider

    try:
        provider = OpenRouterProvider()
    except MissingAPIKey as exc:
        print(f"\n{exc}")
        return 2

    def progress(cell) -> None:
        r = cell.response
        honored = {True: "honored", False: "NOT honored", None: "n/a"}[r.mode_honored]
        detail = f" [{r.status_code}] {(r.error or '')[:70]}" if r.error else ""
        print(
            f"  {cell.request.model:52} {cell.request.mode.value:12} "
            f"{r.disposition.value:14} {honored:11} {r.latency_s}s{detail}"
        )

    report = run(grid, provider, cache=cache, ledger=ledger, on_progress=progress)
    rows = report.rows()

    print(f"\nspent {report.spent}, from cache {report.served_from_cache}")
    if report.stopped_early:
        print(f"stopped early: {report.stopped_early}")

    print("\n=== H4: mode support ===")
    support = mode_support(rows)
    for model, modes in support.items():
        print(f"\n{model}")
        for mode, info in modes.items():
            print(f"  {mode:12} {info['verdict']}")
            if info["accepted_then_ignored"]:
                print(f"    -> accepted then ignored on {info['accepted_then_ignored']}/{info['n']}")

    print("\n=== availability ===")
    for model in sorted({r["model"] for r in rows}):
        rs = [r for r in rows if r["model"] == model]
        up = sum(1 for r in rs if r["disposition"] in ("ok", "rejected_mode"))
        lat = [r["latency_s"] for r in rs if r["latency_s"]]
        med = sorted(lat)[len(lat) // 2] if lat else None
        print(f"  {model:52} reachable {up}/{len(rs)}  median {med}s")

    out = RESULTS / "probe.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"rows": rows, "mode_support": support}, indent=2, sort_keys=True))
    print(f"\nwrote -> {out}")

    print(
        "\nNext: pick 5 models that were reachable, then run the core grid.\n"
        "Prefer models that DISAGREE on mode support — a lineup where every model behaves\n"
        "identically cannot produce an H4 finding, and H4 is the project's floor."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
