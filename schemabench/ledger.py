"""Local budget ledger — enforce the daily cap ourselves rather than discovering it.

The account allows 50 requests/day and 20/min. Discovering either limit by being
rate-limited is the expensive way: the rejected call still burns wall-clock, the error
is indistinguishable from a genuine upstream outage, and a run that trips the cap
mid-grid leaves the data unbalanced across models.

So the ledger is append-only, counts against the local clock, and refuses to hand out
a slot it cannot account for.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LEDGER = Path(__file__).resolve().parent.parent / "data" / "ledger.jsonl"

#: Account-wide daily request cap for the free tier.
DAILY_CAP = 50
#: Held back from the cap for retries and probes, so a run never consumes the last slot.
RESERVE = 5
#: Provider limit is 20/min; stay comfortably under it.
MIN_SECONDS_BETWEEN_CALLS = 3.5


class BudgetExhausted(RuntimeError):
    """Raised instead of making a call that would exceed the local daily allowance."""


class Ledger:
    def __init__(
        self,
        path: Path | str = DEFAULT_LEDGER,
        *,
        daily_cap: int = DAILY_CAP,
        reserve: int = RESERVE,
        min_interval_s: float = MIN_SECONDS_BETWEEN_CALLS,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.daily_cap = daily_cap
        self.reserve = reserve
        # The per-minute limit belongs to the remote provider, so an offline run against
        # the mock sets this to 0. Leaving it global made a 96-cell offline rehearsal take
        # six minutes of pure sleeping, which defeats the point of rehearsing offline.
        self.min_interval_s = min_interval_s
        self._last_call_at: float | None = None

    @staticmethod
    def _today() -> str:
        # UTC, because the provider's reset is not in the local timezone and guessing
        # wrong would either waste a day's allowance or overrun it.
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _entries_today(self) -> list[dict]:
        if not self.path.exists():
            return []
        today = self._today()
        out = []
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("date") == today:
                out.append(rec)
        return out

    def spent_today(self) -> int:
        return len(self._entries_today())

    def remaining_today(self) -> int:
        return max(0, self.daily_cap - self.reserve - self.spent_today())

    def can_spend(self, n: int = 1) -> bool:
        return self.remaining_today() >= n

    def throttle(self) -> None:
        """Block until the per-minute rate limit permits another call."""
        if self._last_call_at is None or self.min_interval_s <= 0:
            return
        wait = self.min_interval_s - (time.monotonic() - self._last_call_at)
        if wait > 0:
            time.sleep(wait)

    def record(self, *, key: str, model: str, mode: str, disposition: str) -> None:
        """Log a spent request.

        Every attempt that reached the provider is recorded, including failures — an
        availability error consumed a request slot just as a success did, and a ledger
        that only counted successes would drift over the real cap.
        """
        rec = {
            "date": self._today(),
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "key": key,
            "model": model,
            "mode": mode,
            "disposition": disposition,
        }
        with self.path.open("a") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
        self._last_call_at = time.monotonic()

    def reserve_slot(self) -> None:
        if not self.can_spend():
            raise BudgetExhausted(
                f"daily allowance used: {self.spent_today()}/{self.daily_cap} "
                f"(reserve {self.reserve} held back). Resume after the UTC day rolls over."
            )

    def summary(self) -> dict[str, int]:
        return {
            "spent_today": self.spent_today(),
            "remaining_today": self.remaining_today(),
            "daily_cap": self.daily_cap,
            "reserve": self.reserve,
        }
