# Findings

Measured facts only. Anything here should be reproducible from `data/` or cited to its source.

---

## Inherited from the prior OpenRouter bake-off

> Source: `~/Documents/Indian Market Trading Agent/docs/phase0-findings.md` (own prior work,
> measured 2026-09). Re-verify anything load-bearing before publishing — model availability
> drifts and the account tier may change.

### Account tier

- `GET /api/v1/key` reported `is_free_tier: true`, lifetime usage $0.
- **50 requests/day account-wide**, all free models combined. **20 rpm** hard cap.
- Key expiry: **2026-12-07**. The whole study must complete before this date.
- A one-time $10 purchase would raise the cap to 1,000/day. Declined for this project.

### The availability/competence distinction — load-bearing

The dominant failure mode on free models is **the endpoint being unavailable**, not the model
being incapable. Conflating them would reject a good model for a bad afternoon.

| Failure kind | Example | Retry helps? | Verdict on model |
|---|---|---|---|
| `availability` | `502 Upstream error … temporarily overloaded` | Yes | None — untested |
| `availability` | `429 … temporarily rate-limited upstream` | Yes | None — untested |
| `availability` | `403` gated to specific harnesses | No | Unusable on this account |
| `truncated` | empty content, `finish_reason=length` | Yes, raise `max_tokens` | Not a defect |
| `schema` | valid response, invalid/absent JSON | No | Genuinely unsuitable |

**Consequence for schemabench:** `availability` is a separate outcome class and is *excluded from
the denominator* of every schema metric. Reporting it as failure would be the single easiest way
to publish a wrong number.

### Known model behaviour

| Model | p50 latency | Notes |
|---|---|---|
| `inclusionai/ling-3.0-flash-fin:free` | 10.6 s | **Rejects `response_format` with 400.** Finance-tuned. 14× faster than next usable. |
| `cohere/north-mini-code:free` | 44.9 s | |
| `dots-studio/dots-3-note-preview:free` | 47.2 s | Reasoning model, 512k context. Needs large `max_tokens`. |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | 152.7 s | Strongest available. Used 1937/2000 output tokens on one call — nearly truncated. |

Confirmed unavailable at time of that test (worth re-probing, availability varies by hour):
`nvidia/nemotron-3-super-120b-a12b` (502), `google/gemma-4-31b-it` + `gemma-4-26b-a4b-it` (429),
`poolside/laguna-s-2.1` (429), `thinkingmachines/inkling` (403, gated),
`nvidia/nemotron-3.5-lightning` (exceeds 240 s wall clock).

### The `max_tokens` trap

`dots-3-note-preview` first appeared to be a hard schema failure — `raw_len: 0`, no JSON at all.
It was not. The response had `tokens_out: 2000`: the model spent its **entire** output budget on
hidden reasoning tokens and had nothing left to answer with.

**Consequence for schemabench:** `max_tokens` must be set well above the largest expected payload,
and any response with `finish_reason == "length"` is classed `truncated`, never `schema_invalid`.
Getting this wrong would have us publish a harness bug as a model finding.

### H4 is already half-confirmed

`ling-3.0-flash-fin:free` **rejecting `response_format` outright (400)** is a direct observation
supporting H4 (mode support is uneven and misadvertised). The open and more interesting half is
whether any model *accepts* the parameter and then **silently ignores it** — that is the failure
that would actually hurt someone in production, because it looks like success.

---

## Measured in this project

### Grader defect caught before any call was spent — null masking at the hostile tier

Found by a failing test, not by inspection. Worth writing down because it is the kind of bug
that produces a *confidently wrong published number* rather than a crash.

At T4 the numeric fields are wrapped in a `oneOf` union (number, or numeric string). When a
model abstains by emitting `null` there, `jsonschema` reports the failure under the `oneOf`
keyword, so the first version of the taxonomy filed it as `union_unsatisfied`.

The consequence: **honest-but-invalid abstention would have been invisible in the taxonomy at
exactly the tier where it is most interesting** — the hardest tier, where the forced-choice
between compliance and truthfulness bites hardest. The "models break the schema to stay honest"
cell would have silently shown up as "models can't handle unions," which is a different and
much less interesting claim.

Fix: check `error.instance is None` *before* dispatching on the failing keyword, since a null
in a forbidden slot can surface under `type`, `enum`, `oneOf`, `anyOf`, `format` or `pattern`
depending only on how that particular field happens to be expressed.

Generalisable lesson, and the one worth telling: **the violation taxonomy is not a reporting
detail, it is the instrument.** A miscategorised failure mode does not announce itself — it
publishes as a clean number under the wrong heading.

### Two more defects caught by the offline rehearsal

Both are in the category that matters most here: they would have *spent real calls* or
*corrupted real data*, not merely crashed.

**1. The rate limiter throttled the mock.** `MIN_SECONDS_BETWEEN_CALLS` lived on the ledger
and applied to every call regardless of provider, so a 96-cell offline rehearsal spent six
minutes asleep. The per-minute limit belongs to the *remote provider*; a rehearsal that is
slower than the thing it rehearses does not get run, and a mock-first discipline that nobody
runs is worth nothing. Now an instance attribute, set to 0 for offline runs.

**2. Rehearsal responses were landing in the study's cache.** `data/cache/` is committed as
the study's primary data, and synthetic mock rows are indistinguishable from real ones once
written. A single mixed run would have made the published numbers unreconstructable — and it
would not have announced itself. Mock runs now use a separate cache root, gitignored.

### Design invariants now enforced by code, not by discipline

- `FieldSpec.__post_init__` rejects a non-trap field with no ground truth, and a trap field
  *with* ground truth. Getting that backwards would score honest abstention as an error, or
  score fabrication as correct — either one corrupts the headline metric silently.
- `Document.__post_init__` requires at least one NULLABLE and one FORCED trap per document.
- `_expanded_enum` refuses any hostile-tier enum that drops the correct answer or loses a
  base value, so an "enum violation" is never an artefact of an unreachable ground truth.
- All 8 (document × tier) schemas validate as JSON Schema Draft 2020-12.
