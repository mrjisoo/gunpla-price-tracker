import random
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RotationItem:
    value: Any
    weight: int = 1


class RotationPool:
    """Generic account/proxy rotation pool with blacklist TTL support."""

    def __init__(
        self,
        items: Iterable[Any] = (),
        blacklist_ttl: int = 300,
        name: str = "",
    ) -> None:
        self.name = name
        self.blacklist_ttl = max(0, int(blacklist_ttl))
        self._items: list[RotationItem] = []
        self._blacklist: dict[Any, dict[str, Any]] = {}
        self._cursor: int = 0
        self.set_items(items)

    def set_items(self, items: Iterable[Any]) -> None:
        normalized: list[RotationItem] = []
        seen: set[Any] = set()
        for raw in items:
            item = raw if isinstance(raw, RotationItem) else RotationItem(raw)
            if item.value in seen:
                continue
            seen.add(item.value)
            normalized.append(item)
        self._items = normalized
        # Drop blacklist entries for items removed from the pool.
        self._blacklist = {
            k: v for k, v in self._blacklist.items() if k in seen
        }
        if self._items:
            self._cursor %= len(self._items)
        else:
            self._cursor = 0

    def set_blacklist_ttl(self, ttl: int) -> None:
        self.blacklist_ttl = max(0, int(ttl))

    def _cleanup_blacklist(self, now_ts: float | None = None) -> None:
        ts = time.time() if now_ts is None else now_ts
        expired = [k for k, v in self._blacklist.items() if v["until"] <= ts]
        for k in expired:
            self._blacklist.pop(k, None)

    def available_items(self, exclude: frozenset[Any] | set[Any] = frozenset()) -> list[Any]:
        self._cleanup_blacklist()
        return [
            item.value
            for item in self._items
            if item.value not in self._blacklist and item.value not in exclude
        ]

    def pick(
        self,
        mode: str = "round_robin",
        exclude: frozenset[Any] | set[Any] = frozenset(),
    ) -> Any | None:
        self._cleanup_blacklist()
        if not self._items:
            return None
        available = self.available_items(exclude=exclude)
        if not available:
            return None
        if mode == "random":
            return random.choice(available)
        # Round-robin across the ordered item list while honoring blacklist/exclude.
        total = len(self._items)
        for offset in range(total):
            idx = (self._cursor + offset) % total
            candidate = self._items[idx].value
            if candidate not in self._blacklist and candidate not in exclude:
                self._cursor = (idx + 1) % total
                return candidate
        return available[0]

    def mark_bad(
        self, value: Any, reason: str = "", ttl: int | None = None
    ) -> float:
        ttl_val = self.blacklist_ttl if ttl is None else max(0, int(ttl))
        if ttl_val <= 0:
            self._blacklist.pop(value, None)
            return 0.0
        until = time.time() + ttl_val
        self._blacklist[value] = {"until": until, "reason": str(reason or "")[:160]}
        return until

    def clear_bad(self, value: Any | None = None) -> None:
        if value is None:
            self._blacklist.clear()
        else:
            self._blacklist.pop(value, None)

    def blacklist_status(self) -> dict[Any, dict[str, Any]]:
        now_ts = time.time()
        self._cleanup_blacklist(now_ts)
        return {
            value: {
                "until": info["until"],
                "remaining_seconds": max(1, int(info["until"] - now_ts + 0.999)),
                "reason": info["reason"],
            }
            for value, info in self._blacklist.items()
        }

    def soonest_available_in(self, values: Iterable[Any] | None = None) -> int:
        now_ts = time.time()
        self._cleanup_blacklist(now_ts)
        if values is None:
            candidates = list(self._blacklist.keys())
        else:
            candidates = list(values)
            if any(v not in self._blacklist for v in candidates):
                return 0
        remaining = [
            max(1, int(self._blacklist[v]["until"] - now_ts + 0.999))
            for v in candidates
            if v in self._blacklist
        ]
        return min(remaining) if remaining else 0


def parse_proxy_pool(value: str | list[str] | None) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        raw_items = re.split(r"[,，;\r\n]+", value)
    else:
        raw_items = [str(item) for item in value]
    seen: set[str] = set()
    result: list[str] = []
    for raw in raw_items:
        cleaned = raw.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return result
