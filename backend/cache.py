"""
SentinelVision Two-Tier Cache & Write-Behind Coalescing Layer
=============================================================
Reduces Neon PostgreSQL load when many users connect concurrently:
  1. L1 In-Process TTL Cache (cachetools): microsecond reads with zero network hops.
  2. L2 Upstash Redis REST (optional via UPSTASH_REDIS_REST_URL / TOKEN): shared
     across multiple API instances and keeps idle Neon Postgres computes suspended.
  3. Org-Scoped Version Keys: atomic cache invalidation & HTTP ETag (304 Not Modified).
  4. Presence Write-Behind Coalescer: absorbs 5-second face tracking pings in memory
     and drains unique visitor timestamps once every 60s for a single bulk UNNEST UPDATE.
  5. Sliding-Window Rate Limiter: protects auth and API routes under high traffic.
"""

import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
from cachetools import TTLCache

from config import settings

logger = logging.getLogger("cache")


class CacheStore:
    """Thread-safe L1 TTL cache + optional Upstash Redis L2 + write coalescer."""

    _ORG_VER_TTL = 259200  # 72 hours

    def __init__(
        self,
        upstash_url: str = "",
        upstash_token: str = "",
        l1_maxsize: int = 8192,
    ) -> None:
        self._upstash_url = upstash_url.rstrip("/")
        self._upstash_token = upstash_token
        self._redis_enabled = bool(self._upstash_url and self._upstash_token)
        self._http: Optional[httpx.Client] = (
            httpx.Client(
                base_url=self._upstash_url,
                headers={"Authorization": f"Bearer {self._upstash_token}"},
                timeout=1.5,
            )
            if self._redis_enabled
            else None
        )

        # L1 store holds (value, expire_monotonic) tuples per key for granular per-key TTL
        self._l1: TTLCache[str, Tuple[Any, float]] = TTLCache(maxsize=l1_maxsize, ttl=86400)
        self._l1_lock = threading.RLock()

        # Tenant version stamps for O(1) cache invalidation + ETag
        self._org_versions: Dict[str, int] = {}

        # Presence dirty buffer: visitor_id -> latest epoch seconds
        self._presence_dirty: Dict[int, float] = {}
        self._presence_lock = threading.Lock()

        # Rate-limit buckets (L1 fallback): bucket_key -> (count, window_reset_monotonic)
        self._rate_limits: Dict[str, Tuple[int, float]] = {}

        logger.info(
            "CacheStore initialized (L1=TTLCache(%d), L2=%s).",
            l1_maxsize,
            "Upstash Redis REST" if self._redis_enabled else "disabled (in-process only)",
        )

    @property
    def backend_name(self) -> str:
        return "l1+upstash_redis" if self._redis_enabled else "l1_memory"

    # ------------------------------------------------------------------
    # L2 Upstash REST helper
    # ------------------------------------------------------------------

    def _redis_cmd(self, *args: Any) -> Optional[Any]:
        if not self._http:
            return None
        try:
            resp = self._http.post("", json=[str(a) for a in args])
            if resp.status_code == 200:
                payload = resp.json()
                return payload.get("result")
        except Exception as exc:
            logger.debug("Upstash Redis command %s fallback to L1: %s", args[0], exc)
        return None

    # ------------------------------------------------------------------
    # Generic JSON cache operations
    # ------------------------------------------------------------------

    def get_json(self, key: str) -> Optional[Any]:
        now = time.monotonic()
        with self._l1_lock:
            entry = self._l1.get(key)
            if entry is not None:
                val, exp = entry
                if now < exp:
                    return val
                self._l1.pop(key, None)

        if self._redis_enabled:
            raw = self._redis_cmd("GET", key)
            if raw is not None:
                try:
                    parsed = json.loads(raw)
                    with self._l1_lock:
                        self._l1[key] = (parsed, now + 10.0)
                    return parsed
                except Exception:
                    return None
        return None

    def set_json(self, key: str, value: Any, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        exp = time.monotonic() + float(ttl_seconds)
        with self._l1_lock:
            self._l1[key] = (value, exp)

        if self._redis_enabled:
            try:
                serialized = json.dumps(value, default=str)
                self._redis_cmd("SET", key, serialized, "EX", int(ttl_seconds))
            except Exception as exc:
                logger.debug("Upstash Redis SET error for %s: %s", key, exc)

    def delete(self, key: str) -> None:
        with self._l1_lock:
            self._l1.pop(key, None)
        if self._redis_enabled:
            self._redis_cmd("DEL", key)

    # ------------------------------------------------------------------
    # Tenant cache versioning & ETag
    # ------------------------------------------------------------------

    def get_org_version(self, org_id: str) -> str:
        if self._redis_enabled:
            val = self._redis_cmd("GET", f"sv:ver:{org_id}")
            if val is not None:
                return str(val)
        with self._l1_lock:
            ver = self._org_versions.get(org_id, 1)
            return str(ver)

    def bump_org_version(self, org_id: str) -> str:
        """Advance tenant version so stale read keys expire lazily & ETags change cleanly."""
        if self._redis_enabled:
            res = self._redis_cmd("INCR", f"sv:ver:{org_id}")
            self._redis_cmd("EXPIRE", f"sv:ver:{org_id}", self._ORG_VER_TTL)
            if res is not None:
                with self._l1_lock:
                    self._org_versions[org_id] = int(res)
                return str(res)
        with self._l1_lock:
            next_ver = self._org_versions.get(org_id, 1) + 1
            self._org_versions[org_id] = next_ver
            return str(next_ver)

    # ------------------------------------------------------------------
    # Presence write-behind coalescer
    # ------------------------------------------------------------------

    def buffer_presence(self, visitor_id: int, ts_epoch: float) -> None:
        """Record a tracked person's heartbeat in RAM instead of hitting Postgres every 5s."""
        if visitor_id <= 0:
            return
        with self._presence_lock:
            prev = self._presence_dirty.get(visitor_id, 0.0)
            if ts_epoch > prev:
                self._presence_dirty[visitor_id] = ts_epoch

    def drain_presence_batch(self, max_items: int = 500) -> List[Tuple[int, float]]:
        """Atomically drain coalesced visitor_id -> epoch timestamps for bulk DB update."""
        with self._presence_lock:
            if not self._presence_dirty:
                return []
            items = list(self._presence_dirty.items())[:max_items]
            for vid, _ in items:
                self._presence_dirty.pop(vid, None)
            return items

    def requeue_presence_batch(self, batch: List[Tuple[int, float]]) -> None:
        """Restore unsaved presence timestamps on transient DB failure."""
        if not batch:
            return
        with self._presence_lock:
            for vid, ts in batch:
                if vid > 0 and ts > self._presence_dirty.get(vid, 0.0):
                    self._presence_dirty[vid] = ts

    def pending_presence_count(self) -> int:
        with self._presence_lock:
            return len(self._presence_dirty)

    # ------------------------------------------------------------------
    # Temporary 72h occurrence ring buffer (for L2 Redis warm storage)
    # ------------------------------------------------------------------

    def push_temp_occurrence(self, org_id: str, event: Dict[str, Any], ttl_seconds: int = 259200) -> None:
        """Push latest occurrence into a 72h-expiring Redis sorted set when L2 is enabled."""
        if not self._redis_enabled:
            return
        try:
            key = f"sv:hot_occ:{org_id}"
            score = time.time()
            member = json.dumps(event, default=str)
            self._redis_cmd("ZADD", key, score, member)
            self._redis_cmd("ZREMRANGEBYSCORE", key, "-inf", score - ttl_seconds)
            self._redis_cmd("EXPIRE", key, ttl_seconds)
        except Exception as exc:
            logger.debug("push_temp_occurrence skipped: %s", exc)

    # ------------------------------------------------------------------
    # Fixed-window rate limiting
    # ------------------------------------------------------------------

    def check_rate_limit(self, key: str, max_requests: int, window_seconds: int) -> bool:
        """Return True if within rate budget, False if limit exceeded."""
        if self._redis_enabled:
            rkey = f"sv:rl:{key}"
            count = self._redis_cmd("INCR", rkey)
            if count is not None:
                if int(count) == 1:
                    self._redis_cmd("EXPIRE", rkey, window_seconds)
                return int(count) <= max_requests

        now = time.monotonic()
        with self._l1_lock:
            count, reset_at = self._rate_limits.get(key, (0, now + window_seconds))
            if now >= reset_at:
                count = 0
                reset_at = now + window_seconds
            count += 1
            self._rate_limits[key] = (count, reset_at)
            return count <= max_requests

    def health(self) -> Dict[str, Any]:
        with self._l1_lock:
            l1_len = len(self._l1)
        return {
            "backend": self.backend_name,
            "l1_entries": l1_len,
            "pending_presence_updates": self.pending_presence_count(),
            "redis_connected": bool(self._redis_cmd("PING") == "PONG") if self._redis_enabled else False,
        }


cache_store = CacheStore(
    upstash_url=settings.UPSTASH_REDIS_REST_URL,
    upstash_token=settings.UPSTASH_REDIS_REST_TOKEN,
)
