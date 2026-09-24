"""Small-sample statistics, implemented directly rather than pulled in from scipy.

Everything here is exact or closed-form and runs on the standard library, which keeps the
analysis reproducible from the committed cache with no scientific stack installed.

Two choices matter more than the code:

**Wilson intervals, not normal approximation.** At n≈20 per cell with proportions near 0
or 1 — exactly where this study's numbers live — the normal approximation produces
intervals that extend past 0 and 1 and understate uncertainty. Wilson stays inside [0,1]
and behaves at the boundaries.

**Exact McNemar, not a chi-square approximation.** The mode contrasts are *paired*: strict
and prompt_only are run on the same model, document and tier. The chi-square form of
McNemar's test needs a reasonable number of discordant pairs to be valid, and under a
50-request/day budget there may be very few. The exact binomial form is correct at any
count, including zero.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Proportion:
    successes: int
    total: int
    lo: float
    hi: float

    @property
    def value(self) -> float:
        return self.successes / self.total if self.total else float("nan")

    def __str__(self) -> str:
        if not self.total:
            return "n/a (n=0)"
        return f"{self.value:.3f} [{self.lo:.3f}, {self.hi:.3f}] n={self.total}"


def wilson(successes: int, total: int, z: float = 1.96) -> Proportion:
    """Wilson score interval for a binomial proportion (default 95%)."""
    if total == 0:
        return Proportion(0, 0, float("nan"), float("nan"))
    p = successes / total
    denom = 1 + z**2 / total
    centre = (p + z**2 / (2 * total)) / denom
    margin = (z / denom) * math.sqrt(p * (1 - p) / total + z**2 / (4 * total**2))
    return Proportion(successes, total, max(0.0, centre - margin), min(1.0, centre + margin))


def _binom_sf(k: int, n: int, p: float = 0.5) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


@dataclass(frozen=True)
class McNemarResult:
    """Paired comparison of a binary outcome between two conditions.

    `b` and `c` are the discordant counts: b = condition A true / B false,
    c = A false / B true. Concordant pairs carry no information about a difference
    and are deliberately excluded — that exclusion is the source of the extra power.
    """

    b: int
    c: int
    p_value: float
    n_pairs: int

    @property
    def discordant(self) -> int:
        return self.b + self.c

    @property
    def direction(self) -> str:
        if self.b == self.c:
            return "none"
        return "A>B" if self.b > self.c else "B>A"

    def __str__(self) -> str:
        return (
            f"b={self.b} c={self.c} discordant={self.discordant}/{self.n_pairs} "
            f"p={self.p_value:.4f} direction={self.direction}"
        )


def mcnemar_exact(b: int, c: int, n_pairs: int | None = None) -> McNemarResult:
    """Two-sided exact McNemar test on discordant counts."""
    n = b + c
    if n == 0:
        # No pair disagreed. That is not evidence of equivalence, only absence of
        # evidence of difference, and p=1.0 is the honest encoding of it.
        return McNemarResult(b, c, 1.0, n_pairs if n_pairs is not None else 0)
    k = max(b, c)
    p = min(1.0, 2 * _binom_sf(k, n, 0.5))
    return McNemarResult(b, c, p, n_pairs if n_pairs is not None else n)


def paired_counts(pairs: list[tuple[bool, bool]]) -> tuple[int, int, int, int]:
    """Return (a, b, c, d) for a 2x2 paired table.

    a = both true, b = A only, c = B only, d = neither.
    """
    a = sum(1 for x, y in pairs if x and y)
    b = sum(1 for x, y in pairs if x and not y)
    c = sum(1 for x, y in pairs if not x and y)
    d = sum(1 for x, y in pairs if not x and not y)
    return a, b, c, d


def cohens_h(p1: float, p2: float) -> float:
    """Effect size for a difference between two proportions.

    Reported alongside p-values because with 80 pairs a tiny, practically meaningless
    difference can still clear p<0.05, and a benchmark that reports only significance
    invites exactly that misreading.
    """
    return 2 * math.asin(math.sqrt(p1)) - 2 * math.asin(math.sqrt(p2))


def interpret_h(h: float) -> str:
    a = abs(h)
    if a < 0.2:
        return "negligible"
    if a < 0.5:
        return "small"
    if a < 0.8:
        return "medium"
    return "large"
