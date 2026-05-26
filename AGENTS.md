# AGENTS.md — Playwright Browser Bot Evaluation

## Context

FlowShield is a receiver-controlled bot detection system built on Nginx (OpenResty) + Redis + a Policy Engine + a Correlation Worker + a DBSCAN Clustering Engine. The full stack runs via `docker compose up -d` from the repo root.

This document specifies how to implement Playwright-based browser bot containers for evaluation. These containers spin up as Docker services on the `flowshield_default` network, giving each container a real IP address that Nginx sees as `$remote_addr` — enabling genuine per-IP rate limiting without any header spoofing.

---

## Goal

Build two types of Playwright bot containers and wire them into the evaluation stack:

1. **`bot`** — Malicious bot. Real Chromium, but behaves like a scraper. Should be detected and throttled by FlowShield.
2. **`legit`** — Legitimate user simulation. Real Chromium with human-like behavior. Should NOT be blocked (false positive test).

Run them with:
```bash
docker compose up --scale bot=15 --scale legit=5
```

Each container instance gets its own IP in the Docker network.

---

## What Already Exists (Do Not Touch)

- `nginx/lua/enforce.lua` — enforcement + session-based rate limiting
- `nginx/lua/capture.lua` — traffic capture to Redis stream
- `nginx/nginx.conf` — Nginx config
- `policy_engine/app.py` — session, telemetry, scoring endpoints
- `correlation/worker.py` — cosine clustering, feeds clustering engine
- `clustering-engine/` — teammate's DBSCAN engine, do not modify
- `docker-compose.yaml` — existing 5-service stack
- `traffic-simulators/swarm_bot.py` — urllib-based swarm (no browser)

---

## Files to Create

```
traffic-simulators/
  browser-bot/
    Dockerfile          ← shared base image for both bot types
    bot.py              ← malicious bot behaviour
    legit.py            ← legitimate user behaviour
    requirements.txt    ← playwright==1.44.0
```

Modify:
```
docker-compose.yaml     ← add `bot` and `legit` services
nginx/nginx.conf        ← add per-IP rate limiting zone
nginx/lua/enforce.lua   ← apply per-IP limit at access phase
```

---

## 1. Dockerfile (`traffic-simulators/browser-bot/Dockerfile`)

Use the official Microsoft Playwright Python image — it includes Chromium and all system dependencies pre-installed.

```dockerfile
FROM mcr.microsoft.com/playwright/python:v1.44.0-jammy
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py legit.py ./
```

No CMD — each service in docker-compose.yaml overrides it.

---

## 2. Malicious Bot (`traffic-simulators/browser-bot/bot.py`)

### Behaviour Profile
- Visits product and category pages in a tight fixed loop
- No mouse movement, no scrolling, no clicking
- Fixed inter-request interval with very small jitter (robotic timing)
- Does not add to cart, does not log in, does not reach checkout
- Runs until the container is stopped

### Implementation Notes
- Use `async_playwright` with `browser.new_context()` — each run is one context
- Set `TARGET_URL` from env var (`os.environ.get("TARGET_URL", "http://nginx")`)
- Use `page.goto(url, wait_until="domcontentloaded")` — do not wait for full load
- Sleep between requests: `asyncio.sleep(INTERVAL + random.uniform(-JITTER, JITTER))`
- `INTERVAL = float(os.environ.get("BOT_INTERVAL", "2.0"))` seconds
- `JITTER = float(os.environ.get("BOT_JITTER", "0.1"))` seconds
- Log each request: `print(f"[bot] {url} status={response.status}", flush=True)`
- Wrap the loop in try/except — on 429, log it and sleep 60s before retrying
- Do not close the browser between requests — reuse the same context so cookies persist

### Pages to Visit (loop forever)
```python
ROUTES = [
    "/product/aurora-keyboard",
    "/product/spectra-camera",
    "/product/linen-cable-tray",
    "/category/electronics",
    "/category/furniture",
    "/search?q=keyboard",
    "/search?q=camera",
    "/product/aurora-keyboard",   # repeat product pages — scraper pattern
    "/product/spectra-camera",
]
```

### Environment Variables
| Variable | Default | Description |
|---|---|---|
| `TARGET_URL` | `http://nginx` | Base URL of the target |
| `BOT_INTERVAL` | `2.0` | Seconds between requests |
| `BOT_JITTER` | `0.1` | Random jitter on interval |
| `BOT_SEED` | (container hostname) | RNG seed for route selection |
| `BOT_USER_AGENT` | (Playwright default Chromium UA) | Override UA per container for fingerprint diversity — set via `BOT_UA_SEED` to pick from a pool |

### Fingerprint Diversity
Set `BOT_UA_SEED` (integer) in docker-compose to select a User-Agent from a pool of 8 realistic browser UAs. Containers sharing the same UA form one fingerprint bucket for the correlation worker (intentional — demonstrates SIFF analogy: same-fingerprint swarms detected as coordinated group). Different `BOT_UA_SEED` values let you test DBSCAN catching bots that evade cosine clustering.

---

## 3. Legitimate User (`traffic-simulators/browser-bot/legit.py`)

### Behaviour Profile
- Browses naturally: home → category → product → cart → (sometimes checkout)
- Has real mouse movement via `page.mouse.move()` with smooth curves
- Scrolls pages via `page.evaluate("window.scrollBy(0, distance)")`
- Clicks on product links naturally
- Variable timing — humans are irregular
- Occasionally logs in (simulated)
- Does NOT loop the same pages repeatedly

### Implementation Notes
- Use `async_playwright` with `browser.new_context()`
- `TARGET_URL` from env var
- Mouse movement: move mouse in small steps across the viewport before each click
  ```python
  async def human_move(page, x, y, steps=10):
      for i in range(steps):
          await page.mouse.move(
              current_x + (x - current_x) * i / steps,
              current_y + (y - current_y) * i / steps,
          )
          await asyncio.sleep(0.02)
  ```
- Timing: `await asyncio.sleep(random.gauss(mu=3.0, sigma=1.2))` between actions — Gaussian distribution mimics real human dwell time, clamp to minimum 0.5s
- **Session init**: always visit `/` first so app.js executes, fires `POST /api/flowshield/session`, and sets `fs_session` + `fs_token` cookies. This upgrades the session to class `P` (Privileged) before browsing begins — critical for false-positive testing.
- Routes are SPA client-side — Nginx serves `index.html` for all paths (`try_files $uri /index.html`). `page.goto("/cart")`, `page.goto("/checkout")` etc. all work.
- Session flow per "visit":
  1. Go to `/` (home) — **always first**, wait for session cookie
  2. Pick a random category, click into it
  3. Pick a random product, read the page (scroll down)
  4. 40% chance: add to cart
  5. 20% chance: go to checkout
  6. 10% chance: use search bar
  7. Go back to home, repeat with a long sleep (5–15s between full visits)
- Log actions: `print(f"[legit] {action} at {url}", flush=True)`

### Environment Variables
| Variable | Default | Description |
|---|---|---|
| `TARGET_URL` | `http://nginx` | Base URL of the target |
| `LEGIT_SEED` | (container hostname) | RNG seed for route/action selection |
| `THINK_TIME_MU` | `3.0` | Mean think time between actions (seconds) |
| `THINK_TIME_SIGMA` | `1.2` | Std deviation of think time |

---

## 4. docker-compose.yaml — Add Bot Services

Add these two services to the existing `docker-compose.yaml`. They join the same network as nginx, so each container gets its own IP.

```yaml
  bot:
    build:
      context: ./traffic-simulators/browser-bot
    command: ["python", "-u", "bot.py"]
    environment:
      - TARGET_URL=http://nginx
      - BOT_INTERVAL=2.0
      - BOT_JITTER=0.1
    depends_on:
      nginx:
        condition: service_started
    deploy:
      replicas: 0        # start with 0, scale up manually
    restart: "no"

  legit:
    build:
      context: ./traffic-simulators/browser-bot
    command: ["python", "-u", "legit.py"]
    environment:
      - TARGET_URL=http://nginx
      - THINK_TIME_MU=3.0
      - THINK_TIME_SIGMA=1.2
    depends_on:
      nginx:
        condition: service_started
    deploy:
      replicas: 0
    restart: "no"
```

### Scaling Commands
```bash
# Start 20 bots + 5 legit users
docker compose up --scale bot=20 --scale legit=5 -d

# Stop bots, keep legit running
docker compose up --scale bot=0 --scale legit=5 -d

# Stop everything
docker compose up --scale bot=0 --scale legit=0 -d
```

---

## 5. Per-IP Rate Limiting in Nginx

### nginx/nginx.conf — Add Rate Limit Zone

Inside the `http {}` block, before the `server {}` block, add:

```nginx
# Per-IP rate limiting — applied during enforcement only (controlled by enforce.lua)
# Separate zones for bot (strict) and general (loose) limits
limit_req_zone $binary_remote_addr zone=per_ip_strict:10m rate=5r/m;
limit_req_zone $binary_remote_addr zone=per_ip_loose:10m  rate=30r/m;
```

Do NOT use `limit_req` in location blocks directly — keep enforcement in Lua so it stays consistent with the session-based logic and the `enforcement_mode` flag.

### nginx/lua/enforce.lua — Apply Per-IP Limit

Add a per-IP check after the session class is determined. This runs only when enforcement is active (already gated by the existing early-return check).

Add this block just before the session-based rate limit block:

```lua
-- ── Per-IP rate limiting (enforcement active) ─────────────────────────────
local ip_key = "ratelimit:ip:" .. ip
local ip_limit = (client_class == "S") and 10 or 60   -- S-class IPs get stricter IP cap
local ip_count = r:incr(ip_key)
if ip_count == 1 then r:expire(ip_key, 60) end
if ip_count > ip_limit then
    r:set_keepalive(10000, 100)
    ngx.status = 429
    ngx.header["Retry-After"] = "60"
    ngx.header["X-FlowShield-Class"] = client_class
    ngx.header["Content-Type"] = "text/html; charset=utf-8"
    ngx.say(block_page(client_class, session_id))   -- reuse existing block page
    return ngx.exit(429)
end
```

**Note**: Refactor the block page HTML into a local function `block_page(class, sid)` at the top of enforce.lua so it can be reused by both rate limit checks without duplication.

---

## 6. Evaluation Scenarios

### Scenario A — Bot Detection Rate
```bash
docker compose up --scale bot=15 --scale legit=0 -d
# Wait 60s for enforcement to activate
# Check: how many bot IPs are getting 429?
docker compose exec redis redis-cli --scan --pattern "ratelimit:ip:*" | wc -l
```

### Scenario B — False Positive Rate
```bash
docker compose up --scale bot=0 --scale legit=10 -d
# Run for 5 minutes
# Check: are any legit containers being blocked?
docker compose logs legit | grep "429" | wc -l
```

### Scenario C — Mixed Traffic (Real Evaluation)
```bash
docker compose up --scale bot=15 --scale legit=5 -d
# Run for 10 minutes
# Metrics:
#   - enforcement_mode flips to true → bots detected
#   - legit containers still getting 200s → no false positives
#   - DBSCAN labels for bot IPs → "suspicious"
#   - DBSCAN labels for legit IPs → "privileged"
```

### Checking Results
```bash
# See which IPs are rate-limited
docker compose exec redis redis-cli --scan --pattern "ratelimit:ip:*"

# See DBSCAN labels per session
docker compose exec redis redis-cli --scan --pattern "session:*" | while read k; do
  sid=$(echo $k | cut -d: -f2)
  label=$(docker compose exec redis redis-cli GET $sid)
  echo "$sid → $label"
done

# Watch correlation worker in real time
docker logs -f flowshield-correlation-1

# Count 429s from bot containers
docker compose logs bot | grep -c "429"

# Count 429s from legit containers (should be ~0)
docker compose logs legit | grep -c "429"
```

---

## Key Design Decisions

**Why one Dockerfile, two scripts?**
Both bots use the same Chromium install. Splitting into separate images would double the build time for no benefit. The `command:` override in docker-compose.yaml selects the behaviour.

**Why not `limit_req` in nginx.conf directly?**
`limit_req` always enforces regardless of `enforcement_mode`. We only want rate limiting when FlowShield has decided to enforce. Keeping the logic in Lua keeps it consistent with the session-based limiter.

**Why Gaussian timing for legit users?**
Human dwell time on web pages follows a roughly log-normal distribution. Gaussian with sigma=1.2s approximates this well enough for the evaluation without requiring a full empirical model.

**Why `wait_until="domcontentloaded"` for bots?**
Bots don't care about images/fonts loading. `domcontentloaded` fires as soon as the HTML is parsed — faster, more realistic for a scraper, and means app.js still executes (telemetry flows).

**Why `replicas: 0` by default?**
Prevents bot containers from starting automatically on `docker compose up -d`. Must be explicitly scaled.
