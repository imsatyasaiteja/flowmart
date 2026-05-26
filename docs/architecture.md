# FlowShield Architecture

## Overview

FlowShield detects and throttles coordinated low-rate bot traffic without disrupting legitimate users. It uses receiver-controlled enforcement: traffic is studied passively until a threat cluster is confirmed, then rate limits are activated.

```
Browser
  │
  ▼
┌─────────────────────────────────────────────────────────────┐
│  Nginx :80  (OpenResty)                                     │
│  ├─ Static files: index.html, app.js, styles.css, assets/  │
│  ├─ /robots.txt (inline 200)                                │
│  ├─ /api/flowshield/* → proxy → Policy Engine :8000         │
│  ├─ capture.lua  (ALL requests) → XADD capture_stream       │
│  └─ enforce.lua  (ALL requests) → rate-limit / 429          │
└─────────────────────────────────────────────────────────────┘
         │ XADD (fire-and-forget)          │ HGET/GET (inline)
         ▼                                 ▼
┌────────────────────┐          ┌───────────────────────────┐
│  Redis :6379       │◄────────►│  Policy Engine :8000      │
│  capture_stream    │          │  POST /api/flowshield/    │
│  session:*         │          │       session             │
│  policy:token:*    │          │  POST /api/flowshield/    │
│  enforcement_mode  │          │       telemetry           │
│  correlation:*     │          │  POST /score              │
│  {session_id}(dbs) │          │  POST /token/validate     │
└────────────────────┘          └───────────────────────────┘
         ▲                                 ▲
         │ XREADGROUP                      │ writes session:*
         ▼                                 │
┌────────────────────┐                     │
│  Correlation       │─────────────────────┘
│  Worker            │
│  (5s cycle)        │
│  ├─ cosine cluster │──► enforcement_mode → Redis
│  ├─ 14-feat vector │
│  └─ POST /update-  │──► Clustering Engine :8001
│     sessions       │         │
│     POST /token-   │         ├─ DBSCAN (sklearn)
│     assignment     │         ├─ stores data.parquet
│                    │         └─ writes {session_id}=label → Redis
└────────────────────┘
```

---

## Services

| Service | Port | Description |
|---|---|---|
| `nginx` | 80 | OpenResty entry point, static serving, Lua interception |
| `policy_engine` | 8000 | FastAPI: session creation, telemetry, per-request scoring, tokens |
| `correlation` | — | Background worker: cosine clustering, feeds clustering engine |
| `clustering_engine` | 8001 | Teammate's DBSCAN engine (unchanged) |
| `redis` | 6379 | Sole shared state |

---

## Data Flow

### Per-Request (hot path, < 1ms budget)

1. Browser → Nginx (any request)
2. `capture.lua` fires `ngx.timer.at(0, ...)` — XADD to `capture_stream` (non-blocking)
3. `enforce.lua` reads `enforcement_mode` and `{session_id}` (DBSCAN label) from Redis
4. If neither enforcement system is active → pass through immediately
5. If active: call `/score` on policy engine synchronously, get class (U/P/S), apply rate limit
6. 429 + `Retry-After: 60` if over limit

### Browser Telemetry

1. `app.js` POSTs behavioural signals to `/api/flowshield/telemetry` (existing endpoint)
2. Nginx proxies to `policy_engine:8000/api/flowshield/telemetry`
3. Policy engine stores signals in `session:{id}` hash: `has_mouse_movement`, `added_to_cart`, etc.
4. Raw event appended to `/app/logs/telemetry.jsonl`

### Session Creation

1. `app.js` POSTs to `/api/flowshield/session`
2. Nginx proxies to policy engine
3. Policy engine creates/retrieves Redis session, issues HMAC token
4. Returns `{token, ttlSeconds: 600, class, session_id}` — format matches app.js expectation

### Correlation Cycle (every 5s)

1. Worker reads and acks all new messages from `capture_stream`
2. Loads all `session:*` hashes active in last 5 minutes
3. Groups by `fingerprint` bucket (UA+lang+encoding hash)
4. Cosine similarity clustering (hand-implemented BFS, no sklearn)
5. Trust gate: `cluster_size ≥ 5 AND mean_trust < 60 AND mean_sim ≥ 0.85`
6. If gate fires → writes `correlation:cluster:*` to Redis, sets `enforcement_mode=true`
7. Hysteresis: enforcement stays active 120s after last bot cluster detected
8. Builds 14-feature `SessionData` for each session, POSTs batch to `/update-sessions`
9. Triggers DBSCAN: POST `/token-assignment` on clustering engine
10. Clustering engine writes `{session_id} = "suspicious"|"untrusted"|"privileged"` to Redis

### Dual Enforcement (enforce.lua)

Two independent signals, both checked:
- **Signal 1** (cosine worker): `enforcement_mode == "true"` + session in cluster
- **Signal 2** (DBSCAN): `r:get(session_id) == "suspicious"` or `"untrusted"`

Enforce if **either** system flags. This gives defence-in-depth.

---

## Trust Classes and Rate Limits

| Class | Meaning | Requests/min |
|---|---|---|
| `U` | Unverified (no token, not in cluster) | 10 |
| `P` | Privileged (valid HMAC token) | 120 |
| `S` | Suspicious (cluster member or DBSCAN label) | 2 |

Rate limits only applied when enforcement is active.

---

## Environment Variables

### policy_engine

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://redis:6379` | Redis connection URL |
| `TOKEN_SECRET` | `dev-secret` | HMAC signing key — **change in production** |
| `TELEMETRY_LOG` | `/app/logs/telemetry.jsonl` | Telemetry log path |

### correlation

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://redis:6379` | Redis connection URL |
| `CLUSTERING_ENGINE_URL` | `http://clustering_engine:8001` | Clustering engine base URL |
| `TRIGGER_DBSCAN` | `true` | Whether to POST /token-assignment after each cycle |
| `CYCLE_SECONDS` | `5` | Cycle interval |
| `SESSION_ACTIVE_WINDOW` | `300` | Seconds before a session is considered inactive |
| `MIN_CLUSTER_SIZE` | `5` | Trust gate: minimum cluster size |
| `MAX_MEAN_TRUST` | `60.0` | Trust gate: max mean trust score |
| `MIN_MEAN_SIM` | `0.85` | Trust gate: min cosine similarity |

### clustering_engine

| Variable | Default | Description |
|---|---|---|
| `WRITE_CAPABILITIES_TO_REDIS` | `false` | Set `true` to enable Redis label writing |
| `REDIS_URL` | `redis://redis:6379` | Redis connection URL |
| `CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS` | `0` | Set `0` to disable self-triggering (correlation worker drives it) |

---

## Quick Start

```bash
# Full stack (5 services)
docker compose up -d

# Verify
curl http://localhost/health          # Nginx → 200
curl http://localhost/                # FlowMart SPA
curl http://localhost:8000/health     # Policy engine → {"status":"ok"}

# Check Redis state
docker compose exec redis redis-cli HGETALL session:<id>
docker compose exec redis redis-cli GET enforcement_mode
docker compose exec redis redis-cli XLEN capture_stream

# Run bot swarm to trigger enforcement
python traffic-simulators/swarm_bot.py \
    --target http://localhost --seed 42 --bots 20 --duration 120

# Watch enforcement activate
watch -n 2 'docker compose exec redis redis-cli GET enforcement_mode'

# Clean state between evaluation runs
docker compose down -v && docker compose up -d
```

---

## Local Dev (without Docker)

The original `server.py` still works for local frontend development:

```bash
# Start Redis separately (or use Docker for Redis only)
docker run -d -p 6379:6379 redis:7-alpine

# Start policy engine
cd policy_engine && uvicorn app:app --port 8000

# Start server.py (serves SPA + proxies API to policy_engine)
python server.py 8080
```

---

## Redis Key Reference

See [redis/SCHEMA.md](../redis/SCHEMA.md) for the complete key schema.

---

## Known Limitations

- Cosine clustering groups by UA fingerprint bucket — attackers rotating UAs evade this signal (DBSCAN provides a second detection path)
- Trust gate requires ≥ 5 bots from the same fingerprint bucket; very small or highly heterogeneous swarms may not trigger it
- `distinct_categories_visited` in the 14-feature vector is proxied from `distinct_paths` (no category taxonomy available from Nginx layer)
- Enforcement is all-or-nothing per session — no per-endpoint granularity
- `server.py` still has the direct browser→server→clustering_engine path active in local dev mode; in Docker, all traffic flows through Nginx
