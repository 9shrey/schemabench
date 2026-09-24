# Progress log

## Session 1 — 2026-09-13

### Context
New resume project, chosen to replace the AI Waiter slot in `~/Documents/main.tex`. Picked from a
shortlist because it fixes the portfolio's structural gaps at once: real (non-self-generated)
measurements, a verifiable external result, and a skill (evals) that is scarce rather than
commodity. Topic and budget chosen by the user: **tool-call / schema contract adherence**,
**free tier only (50 req/day)**.

### Done
- Scaffolded `~/Documents/Codes/schemabench`, `git init`.
- Wrote `task_plan.md` — full experimental design, 7 phases, 4 hypotheses.
- Wrote `findings.md` — seeded with inherited OpenRouter facts from the prior bake-off.

### Key design decisions this session
1. **Extraction-from-authored-documents** as the task family, so ground truth is exact and no LLM
   judge appears anywhere. This is the property that makes the finding survive "your grader is noisy."
2. **All four schema tiers extract the same facts.** Removes the task-difficulty confound; a drop
   at T4 is then attributable to shape alone.
3. **Trap fields** — required fields that are genuinely unanswerable from the source document.
   This is the mechanism that makes fabrication objectively measurable, and therefore the mechanism
   that makes H1 testable at all.
4. **H4 probed first** (~15 calls, near-certain result). Guarantees the project ships a finding
   even if the ambitious hypothesis comes back null.
5. **Pre-committed to reporting a null H1.** Stated in the plan before any data exists.

### Open questions
- Final model list — the prior bake-off's availability data is ~2 weeks old and drifts by the hour.
  Needs a re-probe at Phase 4, folded into the H4 calls rather than spent separately.
- Whether `tool-call` and strict `response_format` are distinguishable enough on OpenRouter to be
  separate modes for every provider, or collapse to one for some.

### Built (Phases 1–2, zero API calls)
- `pyproject.toml`, venv on 3.12, `.gitignore` (cache IS committed — it is the study's data).
- `cases/fields.py`, `cases/documents.py` (2 docs), `cases/schemas.py` (4 tier builders).
- `grader.py` — outcome separation, 11-class violation taxonomy, 4 trap verdicts.
- `tests/` — **49 tests, all passing.**

### Notable
- A failing test caught a taxonomy defect that would have published a wrong number rather than
  crashing: null abstention at T4 was being filed as `union_unsatisfied`. See `findings.md`.
- The trap design was corrected mid-design: an earlier version made trap fields required and
  non-nullable only, which makes "strict mode fabricates" true by construction. Splitting traps
  into NULLABLE (abstention is valid) and FORCED (abstention is invalid) is what makes the
  hypothesis falsifiable instead of tautological.

### Session 1 continued — Phases 2 and 3 complete

**Built, still zero API calls spent:**
- Documents 3 and 4 (`job_posting`, `shipment`). 4 docs × 4 tiers = 16 schemas, all valid
  Draft 2020-12. Each document carries a distractor (a superseded PO/requisition/shipment id)
  and at least one nullable + one forced trap.
- `providers/` — base types with the prompt held constant across modes, OpenRouter client,
  deterministic mock. `parsing.py`, `cache.py`, `ledger.py`, `runner.py`, `scripts/run.py`.
- **150 tests passing** (was 49).

**Offline rehearsal of the full pipeline, 144 cells, 3 mock models:**
outcomes `{schema_valid: 63, schema_invalid: 53, availability: 22, truncated: 6}`;
all four trap verdicts exercised; `mode_honored=False` fired for both mode rejection and
silent channel swap; replay re-graded 144/144 identically at zero spend.

**Three defects found, all of the "would have cost real calls or corrupted real data" kind:**
1. Grader filed null abstention at T4 as `union_unsatisfied` — would have published the
   honest-but-invalid cell under the wrong heading.
2. The ledger's rate limiter throttled the mock, making the offline rehearsal take 6 minutes.
   A mock-first discipline nobody runs is worth nothing.
3. Mock responses were writing into the study's committed cache, where they are
   indistinguishable from real data.

**Refactor:** object-list sub-field types were hardcoded separately in the schema builder and
the grader. They drifted the moment `shipment` introduced `weight_kg` — the schema typed it as
a string and the grader compared it as one, so `14.6` and `"14.60"` would have counted as
different answers and the model would have taken the blame. Now declared once in
`ITEM_FIELD_KINDS` and enforced in `FieldSpec.__post_init__`.

### Session 1 continued — analysis built ahead of the data (Phase 5.5)

Built while blocked on the API key, because the analysis design determines whether the
budget is even sufficient — better to know that before spending, not after.

- `stats.py` — Wilson intervals (the normal approximation breaks at p≈0/1, which is exactly
  where these numbers live), exact McNemar (the chi-square form needs more discordant pairs
  than this budget may produce), Cohen's h. Standard library only.
- `analysis.py` — all four hypotheses. Denominator discipline applied in one place.
- `scripts/probe.py` — Phase 4, dry-run tested, waiting on a key.
- **175 tests** (was 150).

**The finding that changed the plan: the mode contrasts are paired.** strict vs prompt_only
runs on the same (model, doc, tier, repeat), so the test operates on discordant pairs only.
That has far more power at small n than comparing two independent proportions — it is what
makes 240 calls enough to conclude anything. An unpaired analysis of the same data would
likely have returned an uninterpretable null, and the natural reading of that would have
been "no effect exists" rather than "we could not have seen one".

**The calibration pair, which is what makes a null result publishable:**
- no planted effect → `H1 NULL` (the analysis does not manufacture findings)
- planted effect → `H1 SUPPORTED`, p<0.001, Cohen's h > 0.8

Without the second test, "we looked and found nothing" is indistinguishable from "our
analysis cannot see anything", and the pre-commitment to reporting a null H1 would be empty.

**Two more fixes:** a model rejecting 5/16 strict calls was being reported as "supported" —
now "intermittent", because a mode that 400s on some fraction of identical requests is not
something a caller can rely on. And a missing API key raised a traceback; now a clean
message pointing at `--provider mock`.

### Report generator (Phase 6 machinery)
`scripts/report.py` renders the whole report from graded rows — every number generated, none
hand-written, so a figure cannot drift from the data while the prose is edited. Verified by
producing `docs/report.example.md` from 240 mock rows: all four hypothesis sections render,
including the cliff-vs-slope share calculation and the H3 normalised profiles.

The Limitations section is written and permanent (synthetic documents, schema-in-prompt
control, free-tier only, zero-as-fabrication, thin per-cell n, non-random availability).

**175 tests still green.** Total: ~4,900 LOC, zero API calls spent across the whole project.

## Phase 4 — the probe (2026-09-15)

Key supplied; first real spend in the project. 24 calls across 8 candidate models x 3 modes.

### H4 is confirmed, and the catalogue is wrong in *both* directions

| model | advertises | actually did |
|---|---|---|
| `dots-studio/dots-3-note-preview` | tools: **yes** | HTTP **200**, empty message — no tool call, no content |
| `nvidia/nemotron-3.5-lightning` | response_format: **no** | strict mode **honored** |

The first is the dangerous one. A 400 is honest and a caller can branch on it; a 200 with an
empty body is indistinguishable from success at the transport layer and only shows up as a
parse failure much later, by which point the blame has landed on the model's competence rather
than on the channel. The second is the opposite error and costs a caller a guarantee they could
have had — trusting the catalogue, they would never attempt strict mode at all.

So capability has to be **probed, not read**, which is what H4 claims and what the probe now
demonstrates on real data rather than on the prior bake-off's inherited notes.

### Availability attrition is high enough to be a design constraint

**3 of 8 hand-picked candidates were unusable at probe time** — both Gemma models 429
rate-limited, `thinkingmachines/inkling` failing in 0.12s (instant, not a timeout). 37.5%
attrition on a list chosen deliberately for this study, inside one session. This is why model
selection comes from a live re-probe rather than a two-week-old bake-off, and the Limitations
section's "non-random availability" caveat now has a number attached to it.

### Lineup for the core grid

Five survived, and they disagree, which is what H4 needs:

| model | role |
|---|---|
| `liquid/lfm-2.5-2.6b` | 2.6B — the small-model contrast for fabrication |
| `nex-agi/nex-n2.5-pro` | clean baseline, all modes honored |
| `nvidia/nemotron-3-super-120b-a12b` | 120B MoE — the size contrast |
| `nvidia/nemotron-3.5-lightning` | catalogue mismatch, conservative direction |
| `dots-studio/dots-3-note-preview` | catalogue mismatch, optimistic direction |

**Known hole:** `dots-studio` cannot do tool_call, so it contributes 32 cells rather than 48
and has no prompt-only↔tool-call pair. The unavailability is itself the datum, so it stays in —
but the report must say so rather than averaging over the gap.

## Phase 5 — the core grid (running)

240 cells, 15 already cached from the probe. **225 to spend, ~5 days at 45 usable calls/day.**
Collection is rate-limited, not effort-limited. `scripts/daily.sh` runs one day's slice; it is
idempotent, because responses are content-addressed and an interrupted run loses nothing.

Two interruptions already proved that out: the probe was killed twice mid-flight by session
teardown and resumed at zero additional cost, 9 of 24 and then 24 of 24 already cached.

### Next
Run `./scripts/daily.sh` once a day until it reports nothing left to spend, then Phase 6
(`scripts/report.py` renders the whole report from graded rows) and Phase 7 (resume bullet,
into the Agentic Workflow Assistant slot).

**Rotate the API key when collection finishes** — it was pasted into a chat transcript and is
sitting in plaintext at `~/.claude/projects/-home-shrey-Documents-Codes-resume-fixes/*.jsonl`.

Nothing is committed yet; `git init` only, all files untracked.
