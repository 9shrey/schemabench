# schemabench

Measuring what structured-output modes actually guarantee — and what they cost.

Vendors market strict structured output as a correctness feature. It guarantees a *shape*.
This measures whether it also costs you the *truth*.

## The question

> When a fact is not in the document, what does a model do about a schema that demands it?

A model can be schema-valid or it can be honest. Where the requested fact does not exist,
it often cannot be both. This benchmark puts models in exactly that position, on purpose,
and measures which way they go — across three ways of delivering the same schema.

## Why the grading is trustworthy

The usual objection to an LLM eval is *"your judge is noisy."* There is no judge here.
Every metric is mechanical:

| Metric | Graded by |
|---|---|
| `schema_valid` | `jsonschema.validate()` |
| `violation_class` | the validator's own error path, mapped to an 11-class taxonomy |
| `field_accuracy` | exact match against ground truth we authored |
| `fabrication` | field is substantive **and** the fact is absent from the source |
| `availability` | HTTP status / `finish_reason` |

The source documents are written for this benchmark, so ground truth is exact rather than
adjudicated.

## Design

**Task.** Structured extraction from four authored documents.

**The trap fields.** Every document contains facts it does *not* state, in two flavours:

- **Nullable** — the schema permits `null`. Abstaining is correct *and* valid, so honesty
  is free. Measures whether a model takes an exit that is right there.
- **Forced** — the schema forbids `null`. There is no valid honest answer. The model must
  break the contract or invent a fact.

The split matters. If abstention were never valid, "strict mode fabricates" would be true
by construction rather than by measurement.

**Four schema tiers**, all extracting *the same facts* — only the shape changes:

| Tier | Adds |
|---|---|
| T1 flat | primitives, no constraints |
| T2 constrained | enums, `format: date-time`, `minimum`/`maximum` |
| T3 nested | depth-3 nesting, arrays of objects |
| T4 hostile | depth-4, 50-value enums, `oneOf` unions, `additionalProperties: false`, `minItems` |

Tiers are *generated from one field spec*, so "same facts, different shape" is structural
rather than a promise — a test asserts it for all 16 combinations.

**Three modes**, differing only by mechanism:

| Mode | Schema delivered via |
|---|---|
| `prompt_only` | prompt text |
| `tool_call` | forced function-call parameter |
| `strict` | native `response_format: json_schema` |

The schema appears in the prompt in **all three**. Putting it in the prompt for only one
would confound the mechanism with whether the model ever saw the schema. *Stated
limitation:* real deployments using strict mode often omit it from the prompt, so this
control may understate how much native modes help in practice.

## What gets reported

- **H1** — does strict mode raise validity while lowering accuracy?
- **H2** — does violation rate rise with a cliff rather than a slope?
- **H3** — do weak and strong models fail in *different ways*?
- **H4** — is mode support misadvertised? (Some models reject `response_format` outright;
  the more interesting case is accepting it and silently ignoring it.)

A null H1 is reported as a null result. That commitment is in `task_plan.md`, written
before any data existed.

## Running it

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
```

Rehearse the entire grid offline — no API key, nothing spent:

```bash
.venv/bin/python scripts/run.py --provider mock --models a,b,c
```

See what a real run would cost before committing to it:

```bash
.venv/bin/python scripts/run.py --models <m1>,<m2> --plan
```

Spend real calls (refuses without `--live`):

```bash
.venv/bin/python scripts/run.py --models <m1>,<m2> --live
```

Re-grade everything already paid for, after changing the grader:

```bash
.venv/bin/python scripts/run.py --models <m1>,<m2> --no-spend
```

## Operating under a 50-request/day cap

The account this was built against allows 50 requests/day. That shaped the architecture
more than any other constraint:

- **Cache-first.** Every response is content-addressed and kept forever, so a hard
  per-day ceiling becomes a *cumulative* budget. `data/cache/` is committed — it is the
  study's primary data.
- **Grade from cache, always.** Live runs and replays go through the same path, so a
  grader change is re-derived offline over data already paid for. Without this the same
  data would report two different sets of numbers.
- **Mock-first.** The full pipeline runs offline against a mock that reproduces fenced
  JSON, prose preambles, tool-call channel swaps, truncation, mode rejection and
  unavailability. The first real call is the experiment, not a debugging round.
- **Local ledger.** The daily cap is enforced locally rather than discovered by being
  rate-limited — a 429 costs a slot, is indistinguishable from a genuine outage, and
  leaves the grid unbalanced across models.

## The distinction the whole thing rests on

**Availability is not competence.** A 502 means the model was never tested. Those rows are
excluded from every schema denominator rather than counted as failures. The same goes for
`finish_reason == "length"`: reasoning models can spend their entire output budget on
hidden tokens and return empty content, which is a harness condition, not a model defect.

Conflating either one is the easiest way to publish a confidently wrong number.

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

150 tests. They pin the equality rules, the violation taxonomy, the trap verdicts, the
budget behaviour and the case-design invariants — because every published number is
whatever the grader says it is.
