#!/usr/bin/env bash
# One day's slice of the core grid.
#
# The grid is 240 calls and the free tier allows 45 usable ones per day, so collection is
# rate-limited rather than effort-limited: roughly five days, and no amount of work compresses
# it. Run this once a day until it reports nothing left to spend.
#
# Safe to run more than once a day. Responses are content-addressed and cached, so a second
# run costs nothing for cells already collected, and an interrupted run loses no progress —
# which matters, because these calls take 20-80s each and a full day's slice runs ~20 minutes.
#
#   ./scripts/daily.sh          # spend today's remaining budget
#   ./scripts/daily.sh --plan   # show what is left, spend nothing
#
# The lineup is fixed here deliberately. It came out of the Phase 4 probe (data/results/
# probe.json) and changing it mid-collection would mean the five models no longer share a
# common set of cells, which is what the paired McNemar analysis depends on.

set -euo pipefail
cd "$(dirname "$0")/.."

MODELS="liquid/lfm-2.5-2.6b:free,\
nex-agi/nex-n2.5-pro:free,\
nvidia/nemotron-3-super-120b-a12b:free,\
nvidia/nemotron-3.5-lightning:free,\
dots-studio/dots-3-note-preview:free"

MODE="${1:---live}"

exec .venv/bin/python -u scripts/run.py \
    "$MODE" \
    --models "$MODELS" \
    --out data/results/rows.jsonl
