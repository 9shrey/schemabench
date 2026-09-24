#!/usr/bin/env python
"""Generate `docs/report.md` from graded rows.

The report is generated rather than written by hand, so that every number in it traces to
`data/cache/` and no figure can drift from the data during editing. Prose that is *not*
derived from the data is marked TODO for a human to write.

    python scripts/report.py                              # from data/results/rows.jsonl
    python scripts/report.py --rows data/results/mock_rows.jsonl --out docs/report.example.md
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from schemabench.analysis import (  # noqa: E402
    accuracy_by_mode,
    contrast_modes,
    gradable,
    mode_support,
    tier_deltas,
    trap_profile,
    validity_by_tier,
    violation_profile,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROWS = ROOT / "data" / "results" / "rows.jsonl"
DEFAULT_OUT = ROOT / "docs" / "report.md"

TIER_ORDER = ["T1_flat", "T2_constrained", "T3_nested", "T4_hostile"]


def load(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"no rows at {path} — run scripts/run.py first")
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def section_coverage(rows: list[dict]) -> str:
    usable = gradable(rows)
    avail = sum(1 for r in rows if r["outcome"] == "availability")
    trunc = sum(1 for r in rows if r["outcome"] == "truncated")
    models = sorted({r["model"] for r in rows})

    body = [
        "## Coverage",
        "",
        f"- **{len(rows)}** cells attempted across **{len(models)}** models",
        f"- **{len(usable)}** gradable",
        f"- **{avail}** excluded: endpoint unavailable",
        f"- **{trunc}** excluded: truncated (`finish_reason=length`)",
        "",
        "Excluded rows are dropped from every schema and accuracy denominator. An",
        "unavailable endpoint means the model was never tested — counting it as a failure",
        "would report a bad afternoon as a model defect. The same applies to truncation:",
        "a reasoning model can spend its entire output budget on hidden tokens and return",
        "empty content, which is a harness condition, not a defect.",
        "",
        "Models:",
        "",
    ]
    body += [f"- `{m}`" for m in models]
    return "\n".join(body)


def section_h4(rows: list[dict]) -> str:
    support = mode_support(rows)
    table_rows = []
    for model, modes in support.items():
        for mode, info in modes.items():
            if mode == "prompt_only":
                continue
            table_rows.append(
                [
                    f"`{model}`",
                    mode,
                    f"{info['honored']}/{info['n']}",
                    str(info["rejected_outright"]),
                    str(info["accepted_then_ignored"]),
                    info["verdict"],
                ]
            )

    misadvertised = [
        (m, mode)
        for m, modes in support.items()
        for mode, info in modes.items()
        if info["accepted_then_ignored"]
    ]

    body = [
        "## H4 — is mode support misadvertised?",
        "",
        _table(
            ["model", "mode", "honored", "rejected 400", "accepted-then-ignored", "verdict"],
            table_rows,
        ),
        "",
    ]
    if misadvertised:
        body += [
            f"**{len(misadvertised)} (model, mode) combinations accepted the parameter and then",
            "ignored it** — answering in `content` when a tool call was forced, or emitting",
            "non-conforming output under a strict `response_format`.",
            "",
            "This is worse for a caller than an outright rejection. A 400 is honest and",
            "handleable; silently answering through the wrong channel looks like success and",
            "will pass any check that only asks whether a response arrived.",
        ]
    else:
        body += [
            "No model accepted a mode parameter and then ignored it. Rejections, where they",
            "occurred, were explicit 400s — which is the honest failure and the one a caller",
            "can handle.",
        ]
    return "\n".join(body)


def section_h1(rows: list[dict]) -> str:
    body = [
        "## H1 — does constrained decoding trade truthfulness for validity?",
        "",
        "The contrasts below are **paired**: each compares two modes on the same model,",
        "document, tier and repeat. The test (exact McNemar) runs on discordant pairs only,",
        "which is what gives it power at this sample size. Pairs where either mode failed to",
        "produce a gradable response are dropped, so the two modes are always compared on",
        "identical subsets of the grid.",
        "",
        "`fabrication` counts a response that invented at least one fact the document does",
        "not contain. A sentinel answer (`\"unknown\"`, `\"N/A\"`) is abstention, not invention,",
        "and is excluded — counting it would inflate the effect.",
        "",
    ]

    for a, b in (("strict", "prompt_only"), ("tool_call", "prompt_only"), ("strict", "tool_call")):
        c = contrast_modes(rows, a, b)
        if not c.n_pairs:
            body += [f"### `{a}` vs `{b}`", "", "No matched pairs.", ""]
            continue
        body += [
            f"### `{a}` vs `{b}` — {c.n_pairs} matched pairs",
            "",
            _table(
                ["metric", a, b, "test"],
                [
                    ["schema validity", str(c.validity_a), str(c.validity_b), str(c.validity_test)],
                    ["fabrication", str(c.fabrication_a), str(c.fabrication_b), str(c.fabrication_test)],
                ],
            ),
            "",
            f"Effect size (Cohen's h, fabrication): **{c.effect_size_fabrication:+.3f}**",
            "",
            f"> {c.verdict()}",
            "",
        ]

    acc = accuracy_by_mode(rows)
    if acc:
        body += [
            "### Field accuracy by mode",
            "",
            _table(
                ["mode", "mean accuracy", "n"],
                [[m, f"{v['mean']:.4f}", str(v["n"])] for m, v in acc.items()],
            ),
            "",
            "Accuracy spans valid and invalid payloads alike. A response can be structurally",
            "wrong and factually right; excluding invalid ones would make the tradeoff",
            "unobservable by construction.",
            "",
        ]
    return "\n".join(body)


def section_h2(rows: list[dict]) -> str:
    by_tier = validity_by_tier(rows)
    ordered = {t: by_tier[t] for t in TIER_ORDER if t in by_tier}
    deltas = tier_deltas(ordered)
    steps = [abs(d["delta"]) for d in deltas]

    body = [
        "## H2 — cliff or slope?",
        "",
        _table(
            ["tier", "schema validity [95% CI]"],
            [[t, str(p)] for t, p in ordered.items()],
        ),
        "",
        _table(
            ["step", "change in validity"],
            [[f"{d['from']} → {d['to']}", f"{d['delta']:+.3f}"] for d in deltas],
        ),
        "",
    ]
    if steps:
        largest = max(steps)
        share = largest / sum(steps) if sum(steps) else 0
        shape = "a cliff" if share > 0.5 else "a slope"
        body += [
            f"The largest single step accounts for **{share:.0%}** of total movement, which",
            f"reads as {shape}.",
            "",
            "Reported as raw adjacent steps rather than a fitted curve: four points cannot",
            "distinguish functional forms, and fitting one would imply precision the design",
            "does not have.",
            "",
        ]
    return "\n".join(body)


def section_h3(rows: list[dict]) -> str:
    viol = violation_profile(rows)
    traps = trap_profile(rows)
    classes = sorted({k for prof in viol.values() for k in prof})
    verdicts = ["fabricated", "abstained_null", "abstained_sentinel", "abstained_invalid"]

    body = ["## H3 — do models fail in different ways?", ""]
    if viol:
        body += [
            "Violation classes, normalised **within** each model — this answers *how* a model",
            "fails when it fails, independently of *how often*. The two are separate questions,",
            "and conflating them would let a reliable model's rare failures vanish.",
            "",
            _table(
                ["model"] + classes,
                [
                    [f"`{m}`"] + [f"{viol[m].get(c, 0):.2f}" for c in classes]
                    for m in sorted(viol)
                ],
            ),
            "",
        ]
    if traps:
        body += [
            "What each model does when asked for a fact the document does not contain:",
            "",
            _table(
                ["model"] + verdicts,
                [
                    [f"`{m}`"] + [f"{traps[m].get(v, 0):.2f}" for v in verdicts]
                    for m in sorted(traps)
                ],
            ),
            "",
            "`abstained_invalid` is the honest-but-non-compliant cell: the model emitted null",
            "where the schema forbade it, choosing to break the contract rather than invent a",
            "fact. A hard-constrained decoder cannot reach this cell at all.",
            "",
        ]
    return "\n".join(body)


LIMITATIONS = """\
## Limitations

Stated up front rather than buried, because each one bounds what the numbers above can
be read to mean.

1. **Synthetic documents.** Ground truth is exact because we authored the sources. That is
   what removes the judge; it also means the documents are cleaner than real ones, and the
   extraction task is correspondingly easier than production extraction.
2. **The schema is in the prompt in all three modes.** This isolates the mechanism, but
   real deployments using strict mode often omit it. The control may therefore understate
   how much native modes help in practice.
3. **Free-tier models only.** Findings describe the free tier of one router. They do not
   transfer to frontier paid models without re-measurement.
4. **Numeric zero counts as fabrication.** "Revenue loss was $0" is a factual claim the
   document does not support. Defensible, but it is a judgement call, and a reader who
   disagrees should read the fabrication rates as a slight overcount.
5. **Sample size.** One repeat per cell unless otherwise noted. The paired design is what
   makes this sufficient for the mode contrasts; per-model and per-tier cells are thinner
   and their intervals are correspondingly wide. Read the CIs, not the point estimates.
6. **Availability is not random.** Endpoints fail more under load, which may correlate with
   time of day and therefore with which cells were run when. Exclusions are reported rather
   than imputed.
"""


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--rows", default=str(DEFAULT_ROWS))
    p.add_argument("--out", default=str(DEFAULT_OUT))
    p.add_argument("--title", default="What structured-output modes actually guarantee")
    args = p.parse_args()

    rows = load(Path(args.rows))

    parts = [
        f"# {args.title}",
        "",
        "<!-- GENERATED by scripts/report.py — do not edit numbers by hand. -->",
        "<!-- Re-run after any grader change: scripts/run.py --no-spend && scripts/report.py -->",
        "",
        "## Summary",
        "",
        "**TODO (human):** three sentences — the headline claim, the number that carries it,",
        "and the one caveat a sceptical reader needs immediately.",
        "",
        section_coverage(rows),
        "",
        section_h4(rows),
        "",
        section_h1(rows),
        "",
        section_h2(rows),
        "",
        section_h3(rows),
        "",
        LIMITATIONS,
        "",
        "## Reproducing this",
        "",
        "```bash",
        "git clone <repo> && cd schemabench",
        "uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e '.[dev]'",
        "# no API key needed — every response is committed under data/cache/",
        ".venv/bin/python scripts/run.py --models <the models above> --no-spend",
        ".venv/bin/python scripts/report.py",
        "```",
        "",
    ]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(parts))
    print(f"wrote {out} from {len(rows)} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
