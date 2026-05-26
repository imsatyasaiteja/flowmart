# FlowShield — Evaluation Guide

## What Is This?

FlowShield is a **receiver-controlled bot detection system** inspired by the SIFF (Stateless Internet Flow Filter) architecture. In SIFF, the receiver decides which flows get a "capability" to send traffic — not the sender. FlowShield applies this idea at the application layer: sessions earn trust through human-like behavior, and the receiver (Nginx) revokes throughput capability from sessions it classifies as bots.

The evaluation environment runs a complete production-like stack inside Docker, with real Chromium-based browser containers acting as both attackers and legitimate users — no header spoofing, no fake IPs. Each container gets its own IP address on the Docker network, which Nginx sees as a real `$remote_addr`.

---

## The Stack

```
┌─────────────────────────────────────────────────────────────────┐
│                        Docker Network                           │
│                                                                 │
│  ┌──────────┐     ┌──────────┐     ┌───────────────────────┐   │
│  │  bot×15  │     │ legit×5  │     │   Your Browser        │   │
│  │Chromium  │     │Chromium  │     │   (localhost:80)       │   │
│  └────┬─────┘     └────┬─────┘     └───────────┬───────────┘   │
│       │                │                        │               │
│       └────────────────┴────────────────────────┘               │
│                                │                                │
│                         ┌──────▼──────┐                         │
│                         │    Nginx    │ :80                     │
│                         │ (OpenResty) │                         │
│                         └──────┬──────┘                         │
│              ┌─────────────────┼─────────────────┐             │
│              │                 │                  │             │
│       ┌──────▼──────┐   ┌──────▼──────┐          │             │
│       │Policy Engine│   │   Redis     │          │             │
│       │   :8000     │   │   :6379     │          │             │
│       └──────┬──────┘   └──────┬──────┘          │             │
│              │                 │                  │             │
│              └────────────┬────┘                  │             │
│                           │                       │             │
│                    ┌──────▼──────┐                │             │
│                    │ Correlation │                │             │
│                    │   Worker    │◄───────────────┘             │
│                    └──────┬──────┘                              │
│                           │                                     │
│                    ┌──────▼──────┐                              │
│                    │  Clustering │                              │
│                    │   Engine   │ :8001                        │
│                    └─────────────┘                              │
└─────────────────────────────────────────────────────────────────┘
```

### Services

| Container | Image | Port | Role |
|---|---|---|---|
| `flowshield-nginx-1` | openresty:alpine | 80 | Front door — serves FlowMart, runs Lua enforcement |
| `flowshield-policy_engine-1` | python:3.12-slim | 8000 | Session management, trust scoring, telemetry ingestion |
| `flowshield-correlation-1` | python:3.12-slim | — | Cosine similarity clustering, feeds DBSCAN engine |
| `flowshield-clustering_engine-1` | python:3.11-slim | 8001 | DBSCAN classifier, writes labels to Redis |
| `flowshield-redis-1` | redis:7-alpine | 6379 | Shared state — all services read/write here |
| `flowshield-bot-1…15` | playwright/python | — | Malicious bots — Chromium scraper, no mouse/scroll |
| `flowshield-legit-1…5` | playwright/python | — | Legitimate users — Chromium with human-like behavior |

---

## Prerequisites

- Docker + Docker Compose v2
- ~8 GB disk (Playwright image ~2 GB, PyTorch in clustering engine ~3 GB)
- Port 80 free on the host

---

## Setup

### 1. Clone and enter the repo

```bash
git clone <repo-url>
cd Flowshield
```

### 2. Build and start the full stack

```bash
# Core services only (no bots yet)
sudo docker compose up -d --build

# Verify all 5 core services are healthy
sudo docker compose ps
```

Expected output — all should show `Up` or `Up (healthy)`:
```
flowshield-clustering_engine-1   Up (healthy)   0.0.0.0:8001->8000/tcp
flowshield-correlation-1         Up
flowshield-nginx-1               Up             0.0.0.0:80->80/tcp
flowshield-policy_engine-1       Up (healthy)   0.0.0.0:8000->8000/tcp
flowshield-redis-1               Up (healthy)   0.0.0.0:6379->6379/tcp
```

### 3. Open the website

Navigate to `http://localhost` — FlowMart SPA loads. The browser automatically:
- Calls `POST /api/flowshield/session` → creates a session, receives HMAC token
- Sets `fs_session` and `fs_token` cookies
- Starts sending telemetry (mouse movements, scroll depth, clicks) every few seconds

### 4. Run the evaluation

```bash
# Scenario C: Mixed traffic (15 malicious bots + 5 legitimate users)
sudo docker compose up --scale bot=15 --scale legit=5 -d --build
```

---

## How to Check What's Happening

### Is enforcement active?

```bash
sudo docker compose exec redis redis-cli GET enforcement_mode
# "true"  → bots detected, throttling active
# nil     → no threat detected yet (wait ~30-60s after bots start)
```

### Are bots getting blocked?

```bash
sudo docker compose logs bot --tail=30 | grep -E "status=429|throttled"
```

### Are legit users being blocked? (false positive check)

```bash
sudo docker compose logs legit --tail=30 | grep "429"
# Should return nothing — zero false positives
```

### How many bot IPs are rate-limited?

```bash
sudo docker compose exec redis redis-cli --scan --pattern "ratelimit:ip:*" | wc -l
```

### What class is each session?

```bash
# See all active session IDs
sudo docker compose exec redis redis-cli --scan --pattern "session:*"

# Inspect a specific session
sudo docker compose exec redis redis-cli HGETALL session:<id>
```

### What labels has DBSCAN assigned?

```bash
# Scan for all DBSCAN labels written by clustering engine
sudo docker compose exec redis redis-cli --scan --pattern "*" | while read k; do
  val=$(sudo docker compose exec redis redis-cli GET "$k" 2>/dev/null)
  if echo "$val" | grep -qE "suspicious|untrusted|privileged"; then
    echo "$k → $val"
  fi
done
```

### Watch correlation worker in real time

```bash
sudo docker compose logs -f correlation
```

### Watch enforcement decisions in Nginx logs

```bash
sudo docker compose logs -f nginx | grep -E "429|ratelimit"
```

### Count total 429s per bot

```bash
sudo docker compose logs bot | grep "status=429" | awk '{print $1}' | sort | uniq -c | sort -rn
```

---

## Data Flow — Step by Step

### On every HTTP request (bot or human):

```
1. Browser/Bot  ──GET /product/aurora-keyboard──►  Nginx

2. Nginx enforce.lua (access phase, blocking):
   a. Read cookie: fs_session, fs_token
   b. GET enforcement_mode from Redis
   c. GET <session_id> from Redis  ← DBSCAN label written by clustering engine
   d. POST /score to Policy Engine  ← updates trust score, returns class U/P/S
   e. Check cluster membership in Redis (cosine worker wrote this)
   f. Determine client class:
        S = DBSCAN flagged OR in cosine cluster
        P = valid HMAC token
        U = everything else
   g. Per-IP check: INCR ratelimit:ip:<ip> → if over limit → 429
   h. Per-session check: INCR ratelimit:<class>:<session> → if over limit → 429
   i. Pass through if within limits

3. Nginx log_by_lua (log phase, non-blocking, after response sent):
   capture.lua → XADD capture_stream to Redis
   Fields: session_id, path, method, user_agent, ip, timestamp
```

### Policy Engine — trust scoring:

```
POST /score called by enforce.lua on every request:
  - Load session:{id} hash from Redis
  - Compute 4 signals:
      timing_entropy  — how irregular are request gaps?
      kl_divergence   — how close to human timing distribution?
      resource_ratio  — does session load CSS/JS (real browser)?
      path_entropy    — how varied are pages visited?
  - Bonuses: +8 mouse movement detected, +10 valid token
  - Penalties: -30 tried to access /admin or /.git
  - EMA update: new_score = 0.7 × old + 0.3 × signal_score
  - Write updated fields back to session:{id} hash
  - Return {class, trust_score, session_id, token}
```

### Browser telemetry flow:

```
app.js (running in real browser or legit Chromium):
  - Tracks: mouse movements, click coords, scroll depth, cart events, login events
  - Every ~10s: POST /api/flowshield/telemetry → Nginx → Policy Engine
  - Policy Engine stores in session:{id} hash:
      has_mouse_movement, added_to_cart, logged_in, checkout_initiated,
      attempted_restricted_access, follows_robots_txt

Bot containers: Playwright executes app.js but never moves the mouse or clicks
→ has_mouse_movement stays false → lower trust score → easier to cluster
```

### Correlation Worker — every 5 seconds:

```
1. XREAD capture_stream (non-blocking) → collect recent requests
2. Load all session:* hashes from Redis
3. Group sessions by fingerprint (hash of User-Agent + Accept-Language + Accept-Encoding)
4. Within each group, compute cosine similarity on 4-feature vector:
     [request_rate, timing_entropy, resource_ratio, path_entropy]
5. BFS clustering: sessions with similarity ≥ 0.85 form a cluster
6. Trust gate — if ANY cluster satisfies ALL three:
     size ≥ 5 sessions
     mean trust score < 60
     mean pairwise similarity ≥ 0.85
   → SET enforcement_mode "true" EX 120  (auto-expires in 120s = hysteresis)
   → Write cluster members to correlation:cluster:<id>:members in Redis
7. Build 14-feature vector for each session, POST to clustering engine /update-sessions
8. POST /token-assignment to clustering engine → triggers DBSCAN run
```

### Clustering Engine — DBSCAN:

```
POST /token-assignment received from correlation worker:
  1. Load all session summaries from internal parquet store
  2. Run DBSCAN on 14-feature matrix:
       Features: session_duration, request_rate, total_requests,
                 distinct_pages, distinct_categories, added_to_cart,
                 logged_in, checkout_initiated, is_browser_ua,
                 has_mouse_movement, has_standard_headers,
                 attempted_restricted_access, forbidden_access_count,
                 follows_robots_txt
  3. Classify clusters:
       suspicious  → high density, bot-like features
       untrusted   → borderline
       privileged  → human-like, low density or outlier
  4. Write to Redis: SET <session_id> "suspicious" EX 300
     (enforce.lua reads this on every subsequent request)
```

### The enforcement decision (enforce.lua):

```
cosine_enforcing = (enforcement_mode == "true")
dbscan_flagged   = (label == "suspicious" OR label == "untrusted")

if NOT cosine_enforcing AND NOT dbscan_flagged:
    pass through immediately  ← legit users in normal operation

client_class:
    S  if dbscan_flagged OR in cosine cluster  → 2 req/min session limit, 10 req/min IP limit
    P  if valid HMAC token                     → 60 req/min
    U  otherwise                               → 10 req/min
```

---

## Evaluation Scenarios

### Scenario A — Bot Detection Rate

```bash
# Start only bots
sudo docker compose up --scale bot=15 --scale legit=0 -d

# Wait 60s, then check
sudo docker compose exec redis redis-cli GET enforcement_mode
sudo docker compose logs bot | grep -c "status=429"
sudo docker compose exec redis redis-cli --scan --pattern "ratelimit:ip:*" | wc -l
```

Expected: `enforcement_mode = true`, all 15 bot IPs in ratelimit keys, high 429 count.

### Scenario B — False Positive Rate

```bash
# Start only legit users, no bots
sudo docker compose up --scale bot=0 --scale legit=5 -d

# Run for 5 minutes, then check
sudo docker compose logs legit | grep -c "429"
sudo docker compose exec redis redis-cli GET enforcement_mode
```

Expected: `enforcement_mode = nil/false`, zero 429s on legit containers.

### Scenario C — Mixed Traffic (Primary Evaluation)

```bash
sudo docker compose up --scale bot=15 --scale legit=5 -d

# After 60s:
sudo docker compose exec redis redis-cli GET enforcement_mode   # → "true"
sudo docker compose logs bot | grep -c "status=429"            # → high count
sudo docker compose logs legit | grep -c "429"                 # → 0
```

---

## Observed Results

| Metric | Value |
|---|---|
| Time to enforcement activation | ~30–60s after bots start |
| Bot 429 rate | All 15 bot containers throttled |
| Legit false positives | 0 out of 5 containers |
| Enforcement trigger | Cosine similarity clustering (15 same-UA sessions, trust < 60) |
| Per-IP Redis keys created | 15 (one per bot container IP) |

### Why bots get caught

1. **Same User-Agent** — all 15 bot containers use the default Playwright Chromium UA → same fingerprint bucket → grouped into one cluster by the correlation worker
2. **Low path entropy** — bots cycle through the same 9 routes repeatedly → low Shannon entropy score → low trust
3. **No mouse movement** — `has_mouse_movement = false` → no +8 bonus → stays below trust threshold of 60
4. **Robotic timing** — fixed 2s interval ± 0.1s jitter → near-zero timing entropy → low trust score
5. **No HMAC token** — bots don't persist cookies across container restarts → class U → no +10 token bonus

### Why legit users are not caught

1. **Gaussian timing** — `gauss(3.0s, 1.2s)` dwell time → high timing entropy → high trust
2. **Human mouse movement** — `page.mouse.move()` in small steps → `has_mouse_movement = true` → +8 bonus
3. **HMAC token** — legit containers visit `/` first → app.js fires session creation → `fs_token` cookie set → class P → 60 req/min limit → well within bounds
4. **Varied paths** — home → random category → random product → sometimes cart/checkout/search → high path entropy
5. **Inter-visit pauses** — 5–15s between full visits → request rate far below any threshold

### The SIFF analogy

SIFF gives packets a capability token at the router level — only packets with a valid capability pass through during a DDoS. FlowShield applies the same idea at L7:

| SIFF concept | FlowShield equivalent |
|---|---|
| Capability token | HMAC `fs_token` cookie |
| Capability request | `POST /api/flowshield/session` |
| Receiver-controlled | `enforcement_mode` set by correlation worker, not by client |
| Stateless filtering | enforce.lua checks Redis on every request, no per-connection state in Nginx |
| Privileged channel | Class P sessions get 60 req/min regardless of enforcement |
| Unprivileged channel | Class U/S sessions throttled when enforcement activates |

---

## Scenario D — Why Naive Per-IP Rate Limiting Fails

This scenario demonstrates the core limitation that FlowShield is designed to solve: a **coordinated low-rate attack** where each individual bot stays under any reasonable per-IP threshold, making naive rate limiting blind to the attack.

### The argument

A standard per-IP rate limiter works by counting requests per IP and blocking once a threshold is exceeded. Against a swarm where each bot sends only 2 requests/minute, a threshold of 5 req/min sees nothing suspicious — every IP looks clean. But 15 bots × 2 req/min = 30 coordinated requests/minute hammering the same endpoints.

| Defense | Each bot at 2 req/min | 15 bots coordinated |
|---|---|---|
| Per-IP rate limit (5 req/min) | Not triggered | Not triggered — each IP looks clean |
| FlowShield cosine clustering | Detects coordination | Blocks all 15 — same fingerprint, same paths, low trust |

### How to demonstrate

**Step 1 — Reset and restart bots with slow interval:**

```bash
sudo docker compose up --scale bot=0 -d
sudo docker compose exec redis redis-cli FLUSHDB
sudo docker compose up --scale bot=15 -e BOT_INTERVAL=30 -d
```

Or set `BOT_INTERVAL=30` in docker-compose.yaml under the `bot` service environment and redeploy.

**Step 2 — Show per-IP counts are low (naive limiter would pass all traffic):**

```bash
sudo docker compose exec redis redis-cli --scan --pattern "ratelimit:ip:*" | while read k; do
  count=$(sudo docker compose exec redis redis-cli GET "$k")
  echo "$k = $count"
done
```

All counts stay at 1–3 per 60s window. A naive limiter at 5 req/min would never fire on any individual IP.

**Step 3 — Show FlowShield still detects:**

```bash
sudo docker compose exec redis redis-cli GET enforcement_mode
# → "true"
```

15 sessions still share the same Playwright Chromium User-Agent → same fingerprint bucket → correlation worker groups them → cosine similarity ≥ 0.85 (same routes, same timing pattern) → trust gate fires → enforcement activates.

**Step 4 — Confirm legit users unaffected:**

```bash
sudo docker compose logs legit | grep -c "429"
# → 0
```

### Why FlowShield catches what per-IP limiting misses

Per-IP rate limiting is **stateless per-IP** — it has no concept of coordination between IPs. FlowShield's correlation worker is **stateful across sessions** — it compares behavioral vectors between all active sessions simultaneously. Even if each bot slows down to 1 req/min, as long as they share a fingerprint and exhibit similar low-entropy patterns, the trust gate fires.

This is the SIFF analogy in practice: the receiver observes the **aggregate flow pattern**, not just individual source rates, and revokes capability from the coordinated group.

---

## Resetting Between Runs

```bash
# Full reset — clears all Redis state and restarts
sudo docker compose down -v && sudo docker compose up -d --build

# Soft reset — clear enforcement and rate limit keys only
sudo docker compose exec redis redis-cli FLUSHDB

# Stop bots, keep core services
sudo docker compose up --scale bot=0 --scale legit=0 -d
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Browser gets 429 immediately | Stale ratelimit keys from previous run | `redis-cli FLUSHDB` |
| `enforcement_mode` stays false | Not enough sessions (need ≥ 5 same-fingerprint) | Wait 60s or reduce `MIN_CLUSTER_SIZE` env var |
| Bot logs empty | Container started before nginx was ready | `docker compose restart bot` |
| Legit containers get 429 | Per-IP limit hit (unusual) | Check if legit UA matches bot UA — should not |
| Clustering engine slow to label | DBSCAN runs after correlation worker cycle (5s) | Wait one cycle; labels appear within 10s |
