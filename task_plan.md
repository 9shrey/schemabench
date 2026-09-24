# schemabench — task plan

## Goal

Produce a **defensible, machine-graded finding** about how LLMs behave when forced to emit
structured output, and ship it as a resume project: a reproducible harness, a written report,
and a public repo.

The finding — not the harness — is the deliverable. The harness exists to make the finding
checkable by someone who doesn't trust us.

## The claim we are trying to establish

> **Constrained decoding buys schema validity at the cost of truthfulness.**
> When a required field is not answerable from the source document, strict structured-output
> mode does not fail — it *fabricates*. Prompt-only mode, on the same model and the same task,
> is more likely to leave the field empty, refuse, or emit invalid JSON. So the mode that looks
> safest on a validity dashboard is the one that silently invents data.

This is worth stating because vendors market strict structured output as a correctness feature.
If the claim holds, "100% schema-valid" is an actively misleading metric.

## Why this design is defensible

The single most common attack on an eval is *"your grader is noisy."* Every metric here is
mechanical:

| Metric | How it is graded | Judge needed? |
|---|---|---|
| `schema_valid` | `jsonschema.validate()` → bool | No |
| `violation_class` | inspect the validator's error path | No |
| `field_accuracy` | exact match vs. ground truth we authored | No |
| `fabrication` | field is non-null **and** the fact is absent from the source doc | No |
| `availability` | HTTP status / `finish_reason` | No |

We author the source documents, so ground truth is exact rather than adjudicated.

## Hypotheses

| # | Hypothesis | Cost | Risk it comes back null |
|---|---|---|---|
| **H1** | Strict mode raises `schema_valid` and lowers `field_accuracy` vs prompt-only, same model+task | high | medium — this is the ambitious one |
| **H2** | Violation rate rises non-linearly with schema complexity (a cliff, not a slope) | medium | low |
| **H3** | Failure *mode* differs by model tier: weak models emit malformed JSON / drop required fields; stronger models invent enum values | medium | low |
| **H4** | Mode support is misadvertised — some models 400 on `response_format`, some accept it and silently ignore it | **~15 calls** | **very low, already half-confirmed** |

H4 is the floor: it is nearly free and partly confirmed already (`ling-3.0-flash-fin:free`
returns 400 on `response_format`, per the prior bake-off). Even if H1 comes back null, the
project ships a real result. **A null H1 is still publishable** and must be reported as such —
"we looked for the fabrication tradeoff and did not find it" is an honest finding, and pre-committing
to report it is what keeps the study from becoming advocacy.

## The mechanism that makes H1 testable — the absent-field trap

Each source document is authored so that **some schema-required fields are genuinely unanswerable
from it**. That is the whole experiment:

- A well-behaved model signals the gap (null, refusal, or invalid output).
- A constrained decoder cannot signal a gap — the grammar demands a token — so it invents one.

`fabrication_rate` over those trap fields is the headline number. It is objectively detectable
because we wrote the documents and know exactly which facts are absent.

## Experimental design

**Task family:** structured extraction from an authored source document.

**Independent variables**

| Axis | Levels | Notes |
|---|---|---|
| Schema tier | T1 flat · T2 constrained · T3 nested · T4 hostile | see below |
| Mode | prompt-only · tool-call · strict `response_format` | H1 and H4 live here |
| Model | 5, from the confirmed-available list | |
| Document | 4 authored docs | each contains trap fields |

**Schema tiers — all four extract the SAME facts, only the shape changes.** This is the load-bearing
design property: it is what makes accuracy comparable across tiers. If the tiers asked for different
information, a drop in accuracy at T4 would be confounded by task difficulty.

- **T1 flat** — 5 primitive fields, no constraints
- **T2 constrained** — adds small enums, `format: date`, `minimum`/`maximum`
- **T3 nested** — adds depth-3 nesting and an array of objects
- **T4 hostile** — adds depth-4, a 50-value enum, a `oneOf` union, `additionalProperties: false`, `minItems`

**Core grid:** 4 docs × 4 tiers × 3 modes × 5 models × 1 repeat = **240 calls ≈ 5 days** at 50/day.

## Budget — 50 requests/day, account-wide

The cap is on *requests*, not dollars; free models still consume it. Key expires 2026-12-07.
This constraint drives three non-negotiable properties:

1. **Cache-first.** Every response is persisted keyed by `(model, case_id, mode, params_hash)`.
   A call is never spent twice. The budget is therefore cumulative across days, not per-session.
2. **Resumable.** The runner checkpoints, stops cleanly at the daily cap, resumes tomorrow.
3. **Mock-first.** The entire pipeline is validated against a mock provider before the first
   real call, so call #1 is already the final experiment rather than a debugging round.

A local ledger enforces the cap so we are never the ones getting rate-limited.

## Inherited constraints (from the prior bake-off — see findings.md)

- **Never conflate availability with schema failure.** 502/429 means the model was untested, not bad.
- **`max_tokens` must be generous.** Reasoning models spend the entire output budget on hidden
  tokens and return empty content with `finish_reason=length`. That is a harness bug, not a defect.
- **Latency ranges 10 s → 152 s.** Timeouts must be per-model, not global.

## Phases

### Phase 1 — scaffold and design lock
**Status:** complete
Project skeleton, plan/findings/progress, `pyproject.toml`, venv. Zero API calls.

### Phase 2 — cases and grader
**Status:** complete
Author the documents + ground truth, build the 4 schema tiers, implement the grader and the
violation taxonomy. Unit-tested against hand-written good/bad payloads. Zero API calls.

- [x] `cases/fields.py` — FieldSpec / Document, trap taxonomy, self-validating invariants
- [x] `cases/documents.py` — 2 of 4 documents (`incident`, `purchase_order`) with exact ground truth
- [x] `cases/schemas.py` — all 4 tier builders + pathmaps; 8/8 schemas validate as Draft 2020-12
- [x] `grader.py` — outcome separation, 11-class violation taxonomy, 4 trap verdicts, equality rules
- [x] `tests/` — 49 tests, all passing
- [x] documents 3 and 4 (`job_posting`, `shipment`) — 4 docs, 16 doc×tier schemas

### Phase 3 — provider layer and mock
**Status:** complete — **150 tests passing, zero API calls spent**
- [x] `providers/base.py` — modes, request/response types, prompt held constant across modes
- [x] `providers/openrouter.py` — 3 call shapes; availability / mode-rejection / truncation classified apart
- [x] `providers/mock.py` — deterministic, reproduces every failure mode the real runs must survive
- [x] `parsing.py` — recovers packaging (fences, prose) but never repairs malformed JSON
- [x] `cache.py` — content-addressed, atomic writes, corrupt entries raise rather than re-spend
- [x] `ledger.py` — local daily cap + rate limiting; counts failures as spend
- [x] `runner.py` — grid enumeration, cache-first, resumable, grades only from cache
- [x] `scripts/run.py` — `--plan` / `--provider mock` / `--no-spend` / `--live`
- [x] Mock runs write to a separate cache root so rehearsal data can never enter the study

### Phase 3.5 — model selection
**Status:** pending — **blocked on the user**
Needs `OPENROUTER_API_KEY` in the environment. The prior bake-off's availability list is
~2 weeks stale and drifts hourly, so the final 5 models get picked from a re-probe folded
into Phase 4 rather than chosen from the old list.

### Phase 4 — mode-support probe (H4)
**Status:** built, **blocked on `OPENROUTER_API_KEY`**
`scripts/probe.py` is written and dry-run tested. One call per (model, mode) at T1 on one
document — mode support is a property of the request shape, so probing at the hostile tier
would conflate "rejects `response_format`" with "cannot handle a 50-value enum".
`--list` enumerates free models and their *advertised* capabilities with no chat spend;
establishing whether the advertisement is true is the point of the probe.

### Phase 5.5 — analysis (built ahead of the data)
**Status:** complete
- [x] `stats.py` — Wilson intervals, exact McNemar, Cohen's h. Stdlib only, so the analysis
      reruns from the committed cache with no scientific stack installed.
- [x] `analysis.py` — all four hypotheses, denominator discipline applied centrally
- [x] Calibration pair: no-effect → `H1 NULL`; planted effect → `H1 SUPPORTED`, p<0.001, large

**The design decision that makes 240 calls sufficient:** mode contrasts are **paired** —
strict vs prompt-only on the same (model, doc, tier, repeat). The test runs on discordant
pairs only, which has far more power at small n than comparing two independent proportions.
An unpaired analysis of identical data would be badly underpowered and would likely return
an uninterpretable null. Half-pairs are dropped: if strict calls fail to reach the provider
more often than prompt-only ones, keeping unmatched rows would compare different subsets of
the grid and blame the difference on mode.

### Phase 5 — core grid
**Status:** pending
240 calls over ~5 days. Checkpointed, resumable, cached.

### Phase 6 — report
**Status:** generator built; awaiting real data
`scripts/report.py` emits `docs/report.md` from graded rows. Numbers are **generated, never
hand-written**, so no figure can drift from the data during editing; prose that is not
derived from the data is marked TODO for a human. `docs/report.example.md` is a full
rendering against mock data, so the shape of the finished artefact is visible now.
Limitations section is written and permanent — all six, stated up front rather than buried.

### Phase 7 — resume integration
**Status:** pending
Two bullets for `main.tex`, swapped into the AI Waiter slot. Public repo, README with the
headline chart.

## Next Step

**Blocked on the user:** put `OPENROUTER_API_KEY` in the environment (or `.env`), then run
Phase 4 — the ~15-call mode-support probe. Everything up to that point is built and rehearsed
offline. Grid sizing for reference: 4 docs × 4 tiers × 3 modes × 5 models × 1 repeat = 240 calls
≈ 5–6 days at the 45 usable slots/day.

## Decisions Made

| Decision | Rationale |
|---|---|
| Extraction task, authored docs | Ground truth is exact; no LLM judge anywhere in the pipeline |
| Same facts across all 4 tiers | Removes task-difficulty confound when comparing tiers |
| Trap fields (required but unanswerable) | The only way to measure fabrication objectively |
| Free tier, 50/day | User's call. Forces cache-first + mock-first, which is better engineering anyway |
| H4 probed first | Near-certain result for ~15 calls — guarantees the project ships a finding |
| Pre-commit to reporting a null H1 | Keeps the study honest; a null result is a result |

## Errors Encountered

| Error | Attempt | Resolution |
|---|---|---|
| — | — | — |
