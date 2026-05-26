# How FlowShield Works

## The Problem We're Solving

Imagine a store gets 20 people walking in at the same time, each slowly picking up one item, checking the price, putting it back, and leaving. Individually, each person looks completely normal. But together, they are coordinating to overwhelm the store — a coordinated low-rate bot attack.

Traditional defenses (IP bans, rate limits) fail here because each bot behaves within normal limits. FlowShield detects the *coordination* between bots, not just individual behavior.

---

## The Big Picture

```
Your Browser
     │
     ▼
  Nginx (Port 80)          ← The front door. Every request goes through here.
     │
     ├──► Serves FlowMart website (HTML, CSS, JS, images)
     │
     ├──► Records every request → Redis (silent, instant)
     │
     ├──► Checks if this session should be blocked → enforces limits
     │
     └──► Forwards /api/flowshield/* → Policy Engine
                                            │
                                            └──► Reads/writes Redis

Redis                      ← Shared memory. Every service talks through here.

Correlation Worker         ← Runs every 5 seconds. Decides if bots are present.
     │
     └──► Feeds session data → Clustering Engine

Clustering Engine          ← Runs DBSCAN to classify sessions as bot/human.
     │
     └──► Writes labels → Redis (enforce.lua reads these)
```

---

## The Five Services

### 1. Nginx (Port 80) — The Front Door
Every single HTTP request — whether from a human or a bot — goes through Nginx first. It does three things simultaneously:

- **Serves the website** — HTML, CSS, JavaScript, images served directly, fast.
- **Captures traffic** (capture.lua) — For every request, it silently records: who made it, when, which page, from what IP. This goes into a Redis queue called `capture_stream`. This is fire-and-forget — it never slows down the request.
- **Enforces limits** (enforce.lua) — Checks two things in Redis: is enforcement active? is this session flagged as a bot? If yes to either, it applies rate limits. Bots get 2 requests/minute. Suspicious unverified users get 10/minute. Users with a valid token get 60/minute.

### 2. Policy Engine (Port 8000) — The Brain
A Python service that handles three jobs:

- **Session management** — When your browser first visits, it creates a session for you and issues a signed token (like a temporary ID card). This token proves you are a returning visitor.
- **Per-request scoring** — For every request, it calculates a trust score (0–100) based on: how humanlike your timing is, how varied your browsing paths are, whether you have a valid token, and whether you have tried to access restricted pages.
- **Telemetry** — Receives mouse movement data, scroll depth, cart actions, login events from the browser and stores them in the session record.

### 3. Correlation Worker — The Detective
Runs silently every 5 seconds. This is where the bot detection actually happens.

It reads all active sessions from Redis and groups them by browser fingerprint (a hash of User-Agent + language + encoding headers). Within each group, it computes how *similar* the sessions are to each other using cosine similarity — a mathematical measure of how alike two vectors are.

If a group of 5+ sessions are highly similar to each other (similarity ≥ 0.85) AND they all have low trust scores (< 60), the trust gate fires. This means: a coordinated group of bots has been detected.

When that happens, it sets `enforcement_mode = true` in Redis and Nginx starts throttling.

It also sends a 14-feature summary of every session to the Clustering Engine every cycle.

### 4. Clustering Engine (Port 8001) — The Classifier
This is our teammate's component. It receives session summaries from the Correlation Worker and runs DBSCAN — a clustering algorithm — to classify each session as:

- `suspicious` — likely a bot
- `untrusted` — borderline
- `privileged` — human-like behavior

It writes these labels directly to Redis (one key per session ID). Nginx reads these labels on every request.

### 5. Redis (Port 6379) — Shared Memory
Every service reads and writes to Redis. Nothing talks to each other directly — Redis is the single source of truth. It stores:
- Session data (trust score, request counts, browser signals)
- HMAC tokens
- The `enforcement_mode` flag
- DBSCAN labels
- The capture stream queue

---

## What Happens When You Open the Website

1. **Browser → Nginx**: Request for `/`
2. **Nginx capture.lua**: Silently logs the request to Redis stream (non-blocking)
3. **Nginx enforce.lua**: Checks `enforcement_mode` and DBSCAN label. If neither is flagging, passes through immediately.
4. **Nginx**: Serves `index.html`
5. **Browser runs app.js**: Calls `POST /api/flowshield/session`
6. **Policy Engine**: Creates a session in Redis, issues a signed HMAC token
7. **Browser**: Stores the token in a cookie (`fs_token`)
8. **Browser**: As you browse, it tracks mouse movements, clicks, scroll depth
9. **Browser**: Periodically calls `POST /api/flowshield/telemetry` with this data
10. **Policy Engine**: Stores mouse/cart/login signals in your session record in Redis

---

## What Happens When Bots Attack

1. **20 bots** start hitting `http://localhost` — each making ~1 request every 2 seconds
2. **capture.lua** logs every bot request to `capture_stream`
3. **Correlation Worker** wakes up every 5 seconds, reads all sessions
4. It notices: 20 sessions all have the same fingerprint (same User-Agent), very similar request patterns (same pages, same timing), and all have low trust scores
5. **Trust gate fires**: cluster size (20) ≥ 5 ✓, mean trust < 60 ✓, similarity ≥ 0.85 ✓
6. Worker writes these 20 session IDs to `correlation:cluster:0:members` in Redis
7. Worker sets `enforcement_mode = true` in Redis
8. **Simultaneously**: Worker sends all 20 session summaries to Clustering Engine
9. Clustering Engine runs DBSCAN, labels them `suspicious`, writes to Redis
10. **Next request from any bot**: enforce.lua reads `enforcement_mode = true` + DBSCAN label `suspicious` → class `S` → 2 req/min limit → **429 block page**
11. **Your browser** (legitimate user): Not in the cluster, has a valid token → class `P` → 60 req/min → browsing works normally

---

## The Three Session Classes

| Class | Who | Limit |
|---|---|---|
| **U** — Unverified | No token, not flagged | 10 req/min |
| **P** — Privileged | Has a valid HMAC token | 60 req/min |
| **S** — Suspicious | In a bot cluster or DBSCAN-flagged | 2 req/min |

Limits only apply when enforcement is active. Asset requests (CSS, JS, images, fonts) are **never** counted — every real browser fetches these, bots typically don't.

---

## The Trust Score

Every session has a trust score from 0 to 100. It starts at 50 and updates on every request using an exponential moving average (recent behavior matters more than old behavior).

Four signals feed into it:

| Signal | What it measures | High score means |
|---|---|---|
| Timing entropy | How varied are the gaps between requests? | Human-like irregular timing |
| KL divergence | How close is the timing to real human patterns? | Matches human browsing rhythm |
| Resource ratio | Do you load assets (CSS/JS) alongside pages? | Real browser behavior |
| Path entropy | How varied are the pages you visit? | Genuine exploration, not scraping |

Bonuses and penalties on top:
- **+8** for detected mouse movement
- **+10** for having a valid token (during enforcement)
- **−30** for attempting to access restricted paths (`/admin`, `/.git`, etc.)

---

## The HMAC Token (Your ID Card)

When you first visit, the Policy Engine creates a token: a random 32-character ID signed with HMAC-SHA256. It is stored in Redis with a 10-minute expiry and sent to your browser as a cookie (`fs_token`).

On every subsequent request, Nginx checks this token against Redis. If it is valid, your session is upgraded to class `P` (Privileged). Bots running without a real browser session won't have this token, keeping them at class `U` or `S`.

---

## The Hysteresis (Graceful Shutdown)

Once enforcement activates, it does not turn off the moment bots stop. The Correlation Worker keeps enforcement on for **120 seconds** after the last bot cluster is detected. This prevents bots from sneaking back in by briefly pausing.

---

## The Block Page

When a session hits its rate limit, instead of a raw error, it receives a proper block page — similar to what Cloudflare shows — with:
- The reason for the block
- The session class that was applied
- A countdown that automatically retries after 60 seconds
- A Ray ID (your session ID) for tracing

---

## Dual Detection (Why Two Systems?)

FlowShield uses two independent detection methods on purpose:

| System | Method | Strength |
|---|---|---|
| Correlation Worker | Cosine similarity on request patterns | Fast (5s), catches coordinated same-fingerprint swarms |
| Clustering Engine | DBSCAN on 14 behavioral features | Catches bots with varied fingerprints, uses browser behavior signals |

Enforcement activates if **either** system flags a session. A bot that evades one detector will likely be caught by the other.

---

## Data Flow Summary

```
Browser mouse/clicks/cart → POST /api/flowshield/telemetry
                                        │
                                        ▼
                                  Policy Engine
                                        │ stores in Redis session hash
                                        ▼
                                      Redis
                                        │
                        ┌───────────────┘
                        │  every 5 seconds
                        ▼
                 Correlation Worker
                        │
                        ├── cosine similarity → enforcement_mode → Redis
                        │
                        └── 14-feature vector → Clustering Engine
                                                        │
                                                  DBSCAN labels
                                                        │
                                                        ▼
                                                      Redis
                                                        │
                                              enforce.lua reads label
                                              on every request
```

---

## Running It

```bash
# Start everything
cd ~/NUS/CS5321/Flowshield
sudo service docker start
docker compose up -d

# Open the shop
# http://localhost

# Simulate a bot swarm
python3 traffic-simulators/swarm_bot.py --target http://localhost --bots 20 --duration 300 --seed 42

# Watch enforcement activate in real time
docker logs -f flowshield-correlation-1

# Check what Redis knows about a session
docker compose exec redis redis-cli HGETALL session:<id>

# Reset everything between tests
docker compose down -v && docker compose up -d
```
