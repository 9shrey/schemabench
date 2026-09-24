"""Content-addressed response cache.

At 50 requests/day the cache is not an optimisation, it is the budget model. Every
response is written once and read forever, which turns a hard per-day ceiling into a
*cumulative* one: a grid too large for any single day still completes across several,
and a grader bug costs a re-grade rather than a re-spend.

Cached responses are committed to the repository on purpose. They are the study's primary
data, and they are what lets someone reproduce the analysis without an API key.
"""

from __future__ import annotations

import json
from pathlib import Path

from .providers.base import CallRequest, CallResponse

DEFAULT_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache"


class ResponseCache:
    def __init__(self, root: Path | str = DEFAULT_CACHE_DIR) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # Shard by prefix so the directory stays navigable as the grid grows.
        return self.root / key[:2] / f"{key}.json"

    def has(self, key: str) -> bool:
        return self._path(key).exists()

    def get(self, key: str) -> CallResponse | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            return CallResponse.from_json(json.loads(path.read_text()))
        except (json.JSONDecodeError, TypeError, KeyError, ValueError):
            # A corrupt entry must not be silently treated as absent: that would spend a
            # call to overwrite it and hide the corruption. Surface it instead.
            raise RuntimeError(f"corrupt cache entry at {path} — delete it to re-fetch")

    def put(self, response: CallResponse) -> None:
        path = self._path(response.request_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(response.to_json(), indent=2, sort_keys=True))
        tmp.replace(path)  # atomic, so an interrupted run cannot leave a half-written entry

    def missing(self, requests: list[CallRequest]) -> list[CallRequest]:
        return [r for r in requests if not self.has(r.cache_key)]

    def stats(self) -> dict[str, int]:
        files = list(self.root.rglob("*.json"))
        return {"entries": len(files)}
