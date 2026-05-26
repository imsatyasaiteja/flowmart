"""
FlowShield Policy Engine

Endpoints:
  POST /api/flowshield/session   — create session + issue HMAC token (replaces server.py mock)
  POST /api/flowshield/telemetry — ingest browser signals, store in Redis + log to file
  POST /score                    — per-request scoring, called by enforce.lua
  POST /token/validate           — HMAC token validation
  GET  /health
"""

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Optional

import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from scoring.signals import (
    compute_fingerprint,
    compute_trust_score,
    kl_divergence,
    shannon_entropy,
)

app = FastAPI(title="FlowShield Policy Engine")

REDIS_URL    = os.environ.get("REDIS_URL", "redis://localhost:6379")
TOKEN_SECRET = os.environ.get("TOKEN_SECRET", "dev-secret")
SESSION_TTL  = 600
TOKEN_TTL    = 600
TIMING_WINDOW = 20
PATH_WINDOW   = 50
TELEMETRY_LOG = Path(os.environ.get("TELEMETRY_LOG", "/app/logs/telemetry.jsonl"))


@app.on_event("startup")
async def startup() -> None:
    app.state.redis = aioredis.from_url(REDIS_URL, decode_responses=True)


@app.on_event("shutdown")
async def shutdown() -> None:
    await app.state.redis.aclose()


# ── Models ────────────────────────────────────────────────────────────────────

class ScoreRequest(BaseModel):
    session_id: str
    path: str
    method: str
    user_agent: str = ""
    accept_language: str = ""
    accept_encoding: str = ""
    client_ip: str = ""
    ts_ms: float = 0.0


class SessionRequest(BaseModel):
    session_id: Optional[str] = None
    token: Optional[str] = None


class ValidateRequest(BaseModel):
    token_id: str
    session_id: str


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sign(session_id: str, issued_at: int) -> str:
    msg = f"{session_id}:{issued_at}".encode()
    return hmac.new(TOKEN_SECRET.encode(), msg, hashlib.sha256).hexdigest()


def _is_asset(path: str) -> bool:
    return any(path.endswith(ext) for ext in (
        ".css", ".js", ".png", ".jpg", ".jpeg", ".gif",
        ".svg", ".ico", ".woff", ".woff2", ".ttf", ".eot", ".map"
    ))


def _is_restricted(path: str) -> bool:
    restricted = ("/admin", "/api/internal", "/private", "/backup", "/config", "/.git")
    return any(path == r or path.startswith(r + "/") for r in restricted)


async def _get_or_create_session(
    r: aioredis.Redis, session_id: str, client_ip: str, fingerprint: str
) -> dict:
    data = await r.hgetall(f"session:{session_id}")
    if not data:
        now = int(time.time())
        data = {
            "client_ip": client_ip, "first_seen": str(now), "last_seen": str(now),
            "class": "U", "trust_score": "50.0",
            "request_count": "0", "asset_count": "0", "page_count": "0",
            "distinct_paths": "0", "fingerprint": fingerprint,
            "timing_entropy": "0.0", "path_entropy": "0.0", "kl_timing": "0.0",
            "has_mouse_movement": "0", "attempted_restricted_access": "0",
            "forbidden_access_count": "0", "follows_robots_txt": "1",
            "added_to_cart": "0", "logged_in": "0", "checkout_initiated": "0",
        }
        await r.hset(f"session:{session_id}", mapping=data)
        await r.expire(f"session:{session_id}", SESSION_TTL)
    return data


async def _issue_token(r: aioredis.Redis, session_id: str) -> str:
    token_id = secrets.token_hex(16)
    issued_at = int(time.time())
    pipe = r.pipeline()
    pipe.hset(f"policy:token:{token_id}", mapping={
        "session_id": session_id,
        "issued_at": str(issued_at),
        "signature": _sign(session_id, issued_at),
    })
    pipe.expire(f"policy:token:{token_id}", TOKEN_TTL)
    pipe.incr("diag:counter:tokens_issued")
    await pipe.execute()
    return token_id


async def _update_timings(r: aioredis.Redis, session_id: str, ts_ms: float) -> list[float]:
    key = f"session:{session_id}:timings"
    raw_last = await r.lindex(key, 0)
    if raw_last is not None:
        interval = ts_ms - float(raw_last)
        if interval > 0:
            pipe = r.pipeline()
            pipe.lpush(key, str(ts_ms))
            pipe.ltrim(key, 0, TIMING_WINDOW - 1)
            pipe.expire(key, SESSION_TTL)
            await pipe.execute()
    else:
        await r.lpush(key, str(ts_ms))
        await r.expire(key, SESSION_TTL)
    raw_list = await r.lrange(key, 0, -1)
    timestamps = sorted(float(x) for x in raw_list)
    return [timestamps[i+1] - timestamps[i] for i in range(len(timestamps) - 1)]


async def _update_paths(r: aioredis.Redis, session_id: str, path: str) -> list[str]:
    key = f"session:{session_id}:paths"
    pipe = r.pipeline()
    pipe.lpush(key, path)
    pipe.ltrim(key, 0, PATH_WINDOW - 1)
    pipe.expire(key, SESSION_TTL)
    await pipe.execute()
    return await r.lrange(key, 0, -1)


def _append_telemetry_log(record: dict) -> None:
    try:
        TELEMETRY_LOG.parent.mkdir(parents=True, exist_ok=True)
        with TELEMETRY_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, separators=(",", ":")) + "\n")
    except OSError:
        pass


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/api/flowshield/session")
async def flowshield_session(req: SessionRequest, request: Request) -> JSONResponse:
    """
    Replaces server.py's mock session endpoint.
    Creates a session in Redis and issues a real HMAC token.
    Returns format app.js expects: {token, ttlSeconds, class}
    """
    r: aioredis.Redis = request.app.state.redis

    session_id = req.session_id or secrets.token_hex(16)
    client_ip  = request.client.host if request.client else ""
    ua         = request.headers.get("user-agent", "")
    al         = request.headers.get("accept-language", "")
    ae         = request.headers.get("accept-encoding", "")
    fingerprint = compute_fingerprint(ua, al, ae)

    session = await _get_or_create_session(r, session_id, client_ip, fingerprint)
    current_class = session.get("class", "U")

    token_id = await _issue_token(r, session_id)

    return JSONResponse({
        "token": token_id,
        "ttlSeconds": TOKEN_TTL,
        "class": current_class,
        "session_id": session_id,
    })


@app.post("/api/flowshield/telemetry")
async def flowshield_telemetry(request: Request) -> JSONResponse:
    """
    Receives browser telemetry from app.js.
    Stores behavioural signals in Redis session hash.
    Logs raw event to telemetry.jsonl.
    """
    r: aioredis.Redis = request.app.state.redis

    try:
        payload: dict[str, Any] = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)

    session_id = str(payload.get("session_id", ""))
    if not session_id:
        return JSONResponse({"ok": False, "error": "missing_session_id"}, status_code=400)

    # Extract browser behaviour signals
    has_mouse  = bool(payload.get("has_mouse_movement", False))
    recon      = bool(payload.get("attempted_restricted_access", False))
    forbidden  = int(payload.get("forbidden_access_count", 0))
    robots     = bool(payload.get("follows_robots_txt", True))
    cart       = bool(payload.get("added_to_cart", False))
    logged_in  = bool(payload.get("logged_in", False))
    checkout   = bool(payload.get("checkout_initiated", False))
    distinct_pages = int(payload.get("distinct_pages_visited", 0))

    # Merge into session hash (create session if it doesn't exist yet)
    client_ip   = request.client.host if request.client else ""
    ua          = request.headers.get("user-agent", "")
    fingerprint = compute_fingerprint(ua, "", "")

    session = await _get_or_create_session(r, session_id, client_ip, fingerprint)

    # Take the more alarming value for persistent fields
    updates: dict[str, str] = {
        "has_mouse_movement":         "1" if has_mouse else session.get("has_mouse_movement", "0"),
        "attempted_restricted_access":"1" if recon else session.get("attempted_restricted_access", "0"),
        "forbidden_access_count":     str(max(forbidden, int(session.get("forbidden_access_count", 0)))),
        "follows_robots_txt":         "0" if not robots else session.get("follows_robots_txt", "1"),
        "added_to_cart":              "1" if cart else session.get("added_to_cart", "0"),
        "logged_in":                  "1" if logged_in else session.get("logged_in", "0"),
        "checkout_initiated":         "1" if checkout else session.get("checkout_initiated", "0"),
        "distinct_paths":             str(max(distinct_pages, int(session.get("distinct_paths", 0)))),
        "last_seen":                  str(int(time.time())),
    }

    pipe = r.pipeline()
    pipe.hset(f"session:{session_id}", mapping=updates)
    pipe.expire(f"session:{session_id}", SESSION_TTL)
    await pipe.execute()

    # Log raw event
    _append_telemetry_log({
        "serverTime": time.time(),
        "eventType": "telemetry",
        "session_id": session_id,
        "client_ip": client_ip,
        "payload": payload,
    })

    return JSONResponse({"ok": True})


@app.post("/score")
async def score(req: ScoreRequest, request: Request) -> JSONResponse:
    """Per-request scoring called by enforce.lua."""
    r: aioredis.Redis = request.app.state.redis
    ts_ms = req.ts_ms or time.time() * 1000

    fingerprint = compute_fingerprint(req.user_agent, req.accept_language, req.accept_encoding)
    session = await _get_or_create_session(r, req.session_id, req.client_ip, fingerprint)

    intervals_ms = await _update_timings(r, req.session_id, ts_ms)
    timing_entropy = shannon_entropy([round(i / 1000, 1) for i in intervals_ms])
    kl = kl_divergence(intervals_ms)

    paths = await _update_paths(r, req.session_id, req.path)
    path_entropy = shannon_entropy(paths)

    request_count = int(session.get("request_count", 0)) + 1
    asset_count   = int(session.get("asset_count", 0))
    page_count    = int(session.get("page_count", 0))

    if _is_asset(req.path):
        asset_count += 1
    else:
        page_count += 1

    if _is_restricted(req.path):
        await r.hset(f"session:{req.session_id}", mapping={
            "attempted_restricted_access": "1",
            "forbidden_access_count": str(int(session.get("forbidden_access_count", 0)) + 1),
        })

    resource_ratio = asset_count / max(page_count, 1)

    enforcement_raw = await r.get("enforcement_mode")
    enforcement_active = enforcement_raw == "true"

    # Read browser signals from telemetry (stored by /api/flowshield/telemetry)
    has_mouse  = session.get("has_mouse_movement", "0") == "1"
    recon      = session.get("attempted_restricted_access", "0") == "1"

    # Check token validity
    token_exists = False
    async for key in r.scan_iter("policy:token:*"):
        td = await r.hgetall(key)
        if td.get("session_id") == req.session_id:
            token_exists = True
            break

    current_trust = float(session.get("trust_score", 50.0))
    new_trust = compute_trust_score(
        current_trust=current_trust,
        timing_entropy=timing_entropy,
        kl_timing=kl,
        resource_ratio=resource_ratio,
        path_entropy=path_entropy,
        has_valid_token=token_exists,
        enforcement_active=enforcement_active,
        has_mouse_movement=has_mouse,
        attempted_restricted_access=recon,
    )

    current_class = session.get("class", "U")
    if current_class != "S":
        active_clusters = await r.smembers("correlation:active_clusters")
        for cid in active_clusters:
            if await r.sismember(f"correlation:cluster:{cid}:members", req.session_id):
                current_class = "S"
                break

    now = int(time.time())
    pipe = r.pipeline()
    pipe.hset(f"session:{req.session_id}", mapping={
        "last_seen": str(now), "trust_score": str(new_trust),
        "request_count": str(request_count), "asset_count": str(asset_count),
        "page_count": str(page_count), "timing_entropy": str(round(timing_entropy, 4)),
        "path_entropy": str(round(path_entropy, 4)), "kl_timing": str(round(kl, 4)),
        "class": current_class, "fingerprint": fingerprint,
    })
    pipe.expire(f"session:{req.session_id}", SESSION_TTL)
    await pipe.execute()

    # Issue token for high-trust new sessions during enforcement
    token_str = None
    if enforcement_active and current_class == "U" and new_trust >= 70.0 and not token_exists:
        token_str = await _issue_token(r, req.session_id)

    await r.incr("diag:counter:requests_total")

    return JSONResponse({
        "session_id": req.session_id,
        "class": current_class,
        "trust_score": new_trust,
        "token": token_str,
    })


@app.post("/token/validate")
async def validate_token(req: ValidateRequest, request: Request) -> JSONResponse:
    r: aioredis.Redis = request.app.state.redis
    td = await r.hgetall(f"policy:token:{req.token_id}")
    if not td:
        return JSONResponse({"valid": False, "reason": "not_found"})
    if td.get("session_id") != req.session_id:
        return JSONResponse({"valid": False, "reason": "session_mismatch"})
    issued_at = int(td.get("issued_at", 0))
    expected  = _sign(req.session_id, issued_at)
    if not hmac.compare_digest(td.get("signature", ""), expected):
        return JSONResponse({"valid": False, "reason": "invalid_signature"})
    return JSONResponse({"valid": True})
