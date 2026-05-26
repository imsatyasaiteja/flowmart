"""
Correlation Worker — 5-second cycle.

Reads capture_stream from Redis → cosine clustering → sets enforcement_mode.
Also builds 14-feature vectors from Redis session hashes and POSTs them to
the clustering engine (/update-sessions), then triggers DBSCAN (/token-assignment).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

import aiohttp
import redis.asyncio as aioredis

from clustering import Session, cluster_sessions, evaluate_trust_gate

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("correlation")

REDIS_URL                = os.environ.get("REDIS_URL", "redis://redis:6379")
CLUSTERING_ENGINE_URL    = os.environ.get("CLUSTERING_ENGINE_URL", "http://clustering_engine:8001")
TRIGGER_DBSCAN           = os.environ.get("TRIGGER_DBSCAN", "true").lower() in {"1", "true", "yes"}
CYCLE_SECONDS            = float(os.environ.get("CYCLE_SECONDS", "5"))
SESSION_ACTIVE_WINDOW    = int(os.environ.get("SESSION_ACTIVE_WINDOW", "300"))  # 5 min
CONSUMER_GROUP           = "correlation_group"
CONSUMER_NAME            = "worker_0"
STREAM_KEY               = "capture_stream"
HYSTERESIS_WINDOW        = 120  # seconds before enforcement deactivates
CLUSTER_TTL              = 600  # Redis key TTL for cluster sets

# Trust gate thresholds (injectable via env)
MIN_CLUSTER_SIZE  = int(os.environ.get("MIN_CLUSTER_SIZE", "5"))
MAX_MEAN_TRUST    = float(os.environ.get("MAX_MEAN_TRUST", "60.0"))
MIN_MEAN_SIM      = float(os.environ.get("MIN_MEAN_SIM", "0.85"))


async def _ensure_consumer_group(r: aioredis.Redis) -> None:
    try:
        await r.xgroup_create(STREAM_KEY, CONSUMER_GROUP, id="0", mkstream=True)
    except aioredis.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise


async def _drain_stream(r: aioredis.Redis) -> list[dict[str, str]]:
    """Read all new + stale pending messages from the stream."""
    entries: list[dict[str, str]] = []

    # Reclaim stale pending messages (>30s old)
    claimed = await r.xautoclaim(STREAM_KEY, CONSUMER_GROUP, CONSUMER_NAME, 30_000, "0-0", count=500)
    msgs = claimed[1] if claimed else []
    for msg_id, fields in msgs:
        entries.append(fields)
        await r.xack(STREAM_KEY, CONSUMER_GROUP, msg_id)

    # New messages (non-blocking — cycle runs on its own timer)
    batch = await r.xreadgroup(CONSUMER_GROUP, CONSUMER_NAME, {STREAM_KEY: ">"}, count=1000)
    if batch:
        for _, messages in batch:
            for msg_id, fields in messages:
                entries.append(fields)
                await r.xack(STREAM_KEY, CONSUMER_GROUP, msg_id)

    return entries


async def _load_active_sessions(r: aioredis.Redis) -> list[tuple[str, dict[str, str]]]:
    """Return (session_id, hash_data) for sessions active in last SESSION_ACTIVE_WINDOW seconds."""
    cutoff = int(time.time()) - SESSION_ACTIVE_WINDOW
    results: list[tuple[str, dict[str, str]]] = []
    async for key in r.scan_iter("session:*"):
        # Skip sub-keys like session:id:timings
        parts = key.split(":")
        if len(parts) != 2:
            continue
        data = await r.hgetall(key)
        if not data:
            continue
        try:
            if int(data.get("last_seen", 0)) >= cutoff:
                results.append((parts[1], data))
        except ValueError:
            continue
    return results


def _build_cosine_sessions(sessions: list[tuple[str, dict[str, str]]]) -> dict[str, list[Session]]:
    """Group sessions by fingerprint bucket, build 4-feature vectors."""
    buckets: dict[str, list[Session]] = {}
    for sid, data in sessions:
        fp = data.get("fingerprint", "unknown")
        first = int(data.get("first_seen", time.time()))
        last  = int(data.get("last_seen", time.time()))
        duration = max(last - first, 1)
        req_count = int(data.get("request_count", 0))

        request_rate   = req_count / (duration / 60.0)
        timing_entropy = float(data.get("timing_entropy", 0.0))
        page_count     = int(data.get("page_count", 1))
        asset_count    = int(data.get("asset_count", 0))
        resource_ratio = asset_count / max(page_count, 1)
        path_entropy   = float(data.get("path_entropy", 0.0))
        trust          = float(data.get("trust_score", 50.0))

        s = Session(
            session_id=sid,
            features=[request_rate, timing_entropy, resource_ratio, path_entropy],
            trust_score=trust,
        )
        buckets.setdefault(fp, []).append(s)
    return buckets


def _build_clustering_payload(sid: str, data: dict[str, str]) -> dict[str, Any]:
    """Build 14-feature SessionData dict for the clustering engine."""
    first    = int(data.get("first_seen", time.time()))
    last     = int(data.get("last_seen", time.time()))
    duration = max(last - first, 1)
    req_count = int(data.get("request_count", 0))

    return {
        "session_id":                sid,
        "session_duration_seconds":  float(duration),
        "request_rate_per_minute":   req_count / (duration / 60.0),
        "total_requests":            req_count,
        "distinct_pages_visited":    int(data.get("distinct_paths", 0)),
        "distinct_categories_visited": int(data.get("distinct_paths", 0)),  # proxy
        "added_to_cart":             data.get("added_to_cart", "0") == "1",
        "logged_in":                 data.get("logged_in", "0") == "1",
        "checkout_initiated":        data.get("checkout_initiated", "0") == "1",
        "is_browser_user_agent":     True,   # all requests arrive via browser-facing Nginx
        "has_mouse_movement":        data.get("has_mouse_movement", "0") == "1",
        "has_standard_headers":      True,
        "attempted_restricted_access": data.get("attempted_restricted_access", "0") == "1",
        "forbidden_access_count":    int(data.get("forbidden_access_count", 0)),
        "follows_robots_txt":        data.get("follows_robots_txt", "1") == "1",
    }


async def _post_sessions_to_clustering_engine(
    http: aiohttp.ClientSession,
    sessions: list[tuple[str, dict[str, str]]],
) -> None:
    if not sessions:
        return
    url = f"{CLUSTERING_ENGINE_URL}/update-sessions"
    timeout = aiohttp.ClientTimeout(total=10)
    errors = 0
    for sid, data in sessions:
        payload = _build_clustering_payload(sid, data)
        try:
            async with http.post(url, json=payload, timeout=timeout) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    log.warning("clustering engine /update-sessions %s returned %d: %s", sid, resp.status, body[:150])
                    errors += 1
        except Exception as exc:
            log.warning("clustering engine /update-sessions %s failed: %s", sid, exc)
            errors += 1
    if errors == 0:
        log.debug("posted %d sessions to clustering engine", len(sessions))


async def _trigger_dbscan(http: aiohttp.ClientSession) -> None:
    url = f"{CLUSTERING_ENGINE_URL}/token-assignment"
    try:
        async with http.post(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                body = await resp.text()
                log.warning("clustering engine /token-assignment returned %d: %s", resp.status, body[:200])
            else:
                log.info("DBSCAN triggered successfully")
    except Exception as exc:
        log.warning("clustering engine /token-assignment failed: %s", exc)


async def _update_enforcement(
    r: aioredis.Redis,
    suspicious_sessions: set[str],
    deact_start: float | None,
) -> tuple[bool, float | None]:
    """
    Set enforcement_mode in Redis. Returns (currently_active, deact_start).
    120s hysteresis: enforcement stays active for 120s after last bot detection.
    """
    currently_active_raw = await r.get("enforcement_mode")
    currently_active = currently_active_raw == "true"

    if suspicious_sessions:
        if not currently_active:
            log.info("enforcement_mode → true (%d suspicious sessions)", len(suspicious_sessions))
            await r.xadd("diag:activation_log", {"event": "activated", "count": str(len(suspicious_sessions))})
        await r.set("enforcement_mode", "true")
        return True, None

    # No suspicious sessions
    if not currently_active:
        return False, None

    # Hysteresis
    now = time.monotonic()
    if deact_start is None:
        deact_start = now

    if now - deact_start >= HYSTERESIS_WINDOW:
        log.info("enforcement_mode → false (hysteresis expired)")
        await r.set("enforcement_mode", "false")
        await r.xadd("diag:activation_log", {"event": "deactivated"})
        return False, None

    return True, deact_start


async def _write_clusters(r: aioredis.Redis, clusters_by_bucket: dict[str, list]) -> set[str]:
    """Write correlation:cluster:* keys to Redis. Returns set of suspicious session IDs."""
    # Clear old cluster keys
    async for key in r.scan_iter("correlation:cluster:*"):
        await r.delete(key)
    await r.delete("correlation:active_clusters")

    suspicious: set[str] = set()
    cid = 0
    for bucket, clusters in clusters_by_bucket.items():
        for cluster in clusters:
            gate = evaluate_trust_gate(
                cluster,
                min_size=MIN_CLUSTER_SIZE,
                max_mean_trust=MAX_MEAN_TRUST,
                min_mean_sim=MIN_MEAN_SIM,
            )
            if gate:
                cluster_key = f"correlation:cluster:{cid}"
                pipe = r.pipeline()
                pipe.sadd("correlation:active_clusters", str(cid))
                pipe.expire("correlation:active_clusters", CLUSTER_TTL)
                pipe.sadd(f"{cluster_key}:members", *cluster.members)
                pipe.set(f"{cluster_key}:mean_sim", str(round(cluster.mean_similarity, 4)))
                pipe.set(f"{cluster_key}:mean_trust", str(round(cluster.mean_trust, 2)))
                pipe.expire(f"{cluster_key}:members", CLUSTER_TTL)
                pipe.expire(f"{cluster_key}:mean_sim", CLUSTER_TTL)
                pipe.expire(f"{cluster_key}:mean_trust", CLUSTER_TTL)
                await pipe.execute()
                suspicious.update(cluster.members)
                cid += 1

    return suspicious


async def run_cycle(
    r: aioredis.Redis,
    http: aiohttp.ClientSession,
    deact_start: float | None,
) -> float | None:
    # 1. Drain stream (consume + ack)
    await _drain_stream(r)

    # 2. Load active sessions from Redis
    active = await _load_active_sessions(r)
    if not active:
        log.debug("cycle: no active sessions")
        return deact_start

    # 3. Cosine clustering per fingerprint bucket
    buckets = _build_cosine_sessions(active)
    clusters_by_bucket: dict[str, list] = {}
    for fp, sessions in buckets.items():
        clusters = cluster_sessions(sessions, sim_threshold=MIN_MEAN_SIM)
        if clusters:
            clusters_by_bucket[fp] = clusters

    # 4. Write cluster sets + determine suspicious sessions
    suspicious = await _write_clusters(r, clusters_by_bucket)

    # 5. Update enforcement_mode with hysteresis
    _, deact_start = await _update_enforcement(r, suspicious, deact_start)

    # 6. Feed clustering engine (14-feature vectors)
    await _post_sessions_to_clustering_engine(http, active)

    # 7. Trigger DBSCAN on clustering engine
    if TRIGGER_DBSCAN:
        await _trigger_dbscan(http)

    log.info(
        "cycle done: sessions=%d suspicious=%d enforcement=%s",
        len(active), len(suspicious),
        "true" if suspicious else "false",
    )

    return deact_start


async def main() -> None:
    log.info("correlation worker starting (redis=%s, clustering=%s)", REDIS_URL, CLUSTERING_ENGINE_URL)
    r = aioredis.from_url(REDIS_URL, decode_responses=True)
    await _ensure_consumer_group(r)
    log.info("consumer group ready")

    connector = aiohttp.TCPConnector(limit=10)
    async with aiohttp.ClientSession(connector=connector) as http:
        deact_start: float | None = None
        while True:
            start = time.monotonic()
            try:
                deact_start = await run_cycle(r, http, deact_start)
            except Exception as exc:
                log.error("cycle error: %s", exc, exc_info=True)
            elapsed = time.monotonic() - start
            await asyncio.sleep(max(0.0, CYCLE_SECONDS - elapsed))


if __name__ == "__main__":
    asyncio.run(main())
