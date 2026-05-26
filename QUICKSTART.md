# FlowShield Quick Start Guide

## Prerequisites

- ✅ Docker installed (`docker --version`)
- ✅ Docker Compose v2 (`docker compose version`)
- ✅ ~8 GB disk space available
- ✅ Port 80 free on your machine

---

## 1. Start the Full Stack (5 Core Services)

From the **project root** directory:

```bash
# Build and start all 5 services (redis, policy_engine, correlation, clustering_engine, nginx)
docker compose up -d --build
```

**First run takes ~2-3 minutes** (building images, downloading dependencies).

Verify all services are healthy:

```bash
docker compose ps
```

**Expected output** (all should show `healthy` or `Up`):
```
NAME                          STATUS
flowshield-redis-1            Up (healthy)
flowshield-policy_engine-1    Up (healthy)
flowshield-clustering_engine-1 Up (healthy)
flowshield-correlation-1      Up
flowshield-nginx-1            Up
```

---

## 2. Verify Services Are Ready

### Quick Health Checks

**Linux/Mac/PowerShell:**
```bash
# Check Nginx is serving
curl -s http://localhost/ | head -20

# Check Policy Engine
curl -s http://localhost:8000/health | python3 -m json.tool

# Check Clustering Engine
curl -s http://localhost:8001/health | python3 -m json.tool
```

**Windows PowerShell (one-liners):**
```powershell
Invoke-WebRequest http://localhost/ | Select-Object -First 20
Invoke-RestMethod http://localhost:8000/health | ConvertTo-Json
Invoke-RestMethod http://localhost:8001/health | ConvertTo-Json
```

All should return 200 OK.

### Check Redis Has Data

```bash
# Confirm session structure is set up
docker compose exec redis redis-cli KEYS "session:*" | head -5

# Should see something like: "session:abc123def456"
```

---

## 3. Open the Website

In your browser, open: **`http://localhost`**

You should see the **FlowMart** e-commerce storefront with:
- Product listings (Aurora Keyboard, Spectra Camera, etc.)
- Category navigation
- Search functionality
- Cart and checkout pages

**👉 Click around a bit** — this generates telemetry signals that train the detection system.

---

## 4. Run the Evaluation Scenarios

### Scenario A: Pure Bot Detection (15 Malicious Bots)

Test that bots are detected and throttled (429 responses).

**Terminal 1** — Watch enforcement activate in real-time:

**Linux/Mac:**
```bash
watch -n 2 'docker compose exec redis redis-cli GET enforcement_mode'
```

**Windows PowerShell (multi-line):**
```powershell
while($true) { docker compose exec redis redis-cli GET enforcement_mode; Start-Sleep -Seconds 2; Clear-Host }
```

**Windows PowerShell (single-line - one-time check):**
```powershell
docker compose exec redis redis-cli GET enforcement_mode
```

**Terminal 2** — Start bots (in a fresh terminal):

```bash
docker compose up --scale bot=15 --scale legit=0 -d
```

**What to expect:**
- ✅ `enforcement_mode` flips to `true` within 60 seconds
- ✅ Bot logs show 429 responses:
  ```powershell
  docker compose logs bot 2>&1 | Select-String "429" | Select-Object -First 10
  ```
- ✅ Rate limit counter grows:
  ```powershell
  docker compose exec redis redis-cli SCAN 0 MATCH "ratelimit:*"
  ```

**Let this run for 2-3 minutes**, then stop bots:

```bash
docker compose down --remove-orphans
docker compose up -d --build  # Restart core services only
```

---

### Scenario B: False Positive Test (10 Legitimate Users, No Bots)

Test that legitimate users are NOT blocked.

**Terminal 1** — Watch for false positives (should be zero):

**Linux/Mac:**
```bash
watch -n 2 'docker compose logs legit | grep -c "429"'
```

**Windows PowerShell (multi-line continuous):**
```powershell
while($true) { (docker compose logs legit 2>&1 | Select-String "429" | Measure-Object).Count; Start-Sleep -Seconds 2; Clear-Host }
```

**Windows PowerShell (single-line - one-time check):**
```powershell
(docker compose logs legit 2>&1 | Select-String "429" | Measure-Object).Count
```

This should stay at `0`.

**Terminal 2** — Start legit users:

```bash
docker compose up --scale bot=0 --scale legit=10 -d
```

**What to expect:**
- ✅ Legit users get 200 OK responses:
  ```powershell
  (docker compose logs legit 2>&1 | Select-String "status=200" | Measure-Object).Count
  ```
- ✅ No 429 responses from legit containers
- ✅ `enforcement_mode` should stay `false` (no threats detected)

**Let this run for 5 minutes**, then check the `false_positive` counter:

**Linux/Mac:**
```bash
# Count 429s from legit (should be ~0)
docker compose logs legit | grep "429" | wc -l

# Count 200s from legit (should be high)
docker compose logs legit | grep "200" | wc -l
```

**Windows PowerShell:**
```powershell
# Count 429s from legit (should be ~0)
(docker compose logs legit 2>&1 | Select-String "429" | Measure-Object).Count

# Count 200s from legit (should be high)
(docker compose logs legit 2>&1 | Select-String "200" | Measure-Object).Count
```

Then stop:

```bash
docker compose down --remove-orphans
docker compose up -d --build
```

---

### Scenario C: Mixed Traffic (Real Evaluation - 15 Bots + 5 Legit)

The realistic scenario: bots attack while legitimate users browse normally.

**Terminal 1** — Monitor enforcement + DBSCAN labels:

**Linux/Mac:**
```bash
# Watch enforcement mode
watch -n 2 'docker compose exec redis redis-cli GET enforcement_mode; echo "---"; docker compose exec redis redis-cli DBSIZE'
```

**Windows PowerShell (multi-line continuous):**
```powershell
while($true) { 
    docker compose exec redis redis-cli GET enforcement_mode
    "---"
    docker compose exec redis redis-cli DBSIZE
    Start-Sleep -Seconds 2
    Clear-Host
}
```

**Windows PowerShell (single-line - one-time check):**
```powershell
echo "Enforcement mode: $(docker compose exec redis redis-cli GET enforcement_mode)"; echo "Redis size: $(docker compose exec redis redis-cli DBSIZE)"
```

**Terminal 2** — Watch correlation worker progress:

```bash
docker compose logs -f correlation --tail=20
```

**Terminal 3** — Start mixed traffic:

```bash
docker compose up --scale bot=15 --scale legit=5 -d
```

**What to expect (over ~5 minutes):**

1. **First 30-60 seconds**: Requests flow normally, no enforcement
   - Traffic captured to Redis stream
   - Correlation worker analyzing...

2. **After ~60 seconds**: `enforcement_mode` flips to `true`
   - Bot IPs get flagged as cluster members
   - DBSCAN labels written to Redis (session_id → "suspicious")

3. **Enforcement active**:
   - ✅ Bot containers log 429s
   - ✅ Legit containers log 200s (no false positives!)
   - ✅ Check per-IP counters: `docker compose exec redis redis-cli SCAN 0 MATCH "ratelimit:ip:*"`

**Let this run for 5-10 minutes** to collect good metrics.

---

## 5. Check Results and Metrics

### Count Detection Success Rate

**Linux/Mac:**
```bash
# How many 429s from bots?
docker compose logs bot 2>&1 | grep "429" | wc -l

# How many requests from bots total?
docker compose logs bot 2>&1 | grep "status=" | wc -l

# Detection rate (higher is better)
BLOCKED=$(docker compose logs bot 2>&1 | grep "429" | wc -l)
TOTAL=$(docker compose logs bot 2>&1 | grep "status=" | wc -l)
echo "Detection rate: $((BLOCKED * 100 / TOTAL))%"
```

**Windows PowerShell:**
```powershell
# How many 429s from bots?
$blocked = (docker compose logs bot 2>&1 | Select-String "429" | Measure-Object).Count
Write-Host "429 responses: $blocked"

# How many requests from bots total?
$total = (docker compose logs bot 2>&1 | Select-String "status=" | Measure-Object).Count
Write-Host "Total requests: $total"

# Detection rate
if ($total -gt 0) {
    $rate = [int]($blocked * 100 / $total)
    Write-Host "Detection rate: $rate%"
}
```

### Count False Positive Rate

**Linux/Mac:**
```bash
# How many 429s from legit users? (should be 0 or very low)
docker compose logs legit 2>&1 | grep "429" | wc -l

# How many 200s from legit? (should be high)
docker compose logs legit 2>&1 | grep "200" | wc -l
```

**Windows PowerShell:**
```powershell
# How many 429s from legit users? (should be 0 or very low)
$false_pos = (docker compose logs legit 2>&1 | Select-String "429" | Measure-Object).Count
Write-Host "False positives (429s): $false_pos"

# How many 200s from legit? (should be high)
$success = (docker compose logs legit 2>&1 | Select-String "200" | Measure-Object).Count
Write-Host "Successful requests (200s): $success"
```

### Check DBSCAN Labels in Redis

**Linux/Mac:**
```bash
# See all labels assigned
docker compose exec redis redis-cli SCAN 0 | head -20

# Example: look up a session label
SESSION_ID="abc123def456"
docker compose exec redis redis-cli GET "$SESSION_ID"

# Count how many "suspicious" labels
docker compose exec redis redis-cli SCAN 0 | while read sid; do
  docker compose exec redis redis-cli GET "$sid" 2>/dev/null
done | grep -c "suspicious"
```

**Windows PowerShell:**
```powershell
# See all labels assigned
docker compose exec redis redis-cli SCAN 0

# Example: look up a session label (replace with actual session ID)
docker compose exec redis redis-cli GET "abc123def456"

# Count how many "suspicious" labels
$keys = docker compose exec redis redis-cli KEYS "*" 2>&1 | Select-String -Pattern "^[a-f0-9]{8}" 
$suspicious_count = 0
foreach ($key in $keys) {
    $label = docker compose exec redis redis-cli GET $key.Trim() 2>&1
    if ($label -eq "suspicious") { $suspicious_count++ }
}
Write-Host "Suspicious labels: $suspicious_count"
```

### View Correlation Worker Output

**Linux/Mac:**
```bash
# See the clustering analysis
docker compose logs correlation --tail=50 | grep -E "cluster|enforcement|trust"
```

**Windows PowerShell:**
```powershell
# See the clustering analysis
docker compose logs correlation --tail=50 2>&1 | Select-String "cluster|enforcement|trust"
```

---

## 6. Clean Up and Reset

### Stop All Containers (including bots)

```bash
docker compose down
```

### Stop Everything AND Wipe Redis Data

```bash
docker compose down -v
```

Then restart fresh:

```bash
docker compose up -d --build
```

---

## 7. Typical Timeline for Full Eval

| Time | What Happens |
|---|---|
| T+0s | Bots + legit users start connecting |
| T+30s | Traffic captured, correlation worker analyzing |
| T+45s | Cosine clustering detects bot fingerprint bucket |
| T+60s | `enforcement_mode` flips to `true` |
| T+70s | DBSCAN labels written to Redis |
| T+75s | Bots start getting 429s (rate limited) |
| T+90s | Legit users still getting 200s (no false positives) |
| T+300s | End evaluation, collect metrics |

---

## 8. Troubleshooting

### Services Not Starting?

**Linux/Mac:**
```bash
# Check specific service logs
docker compose logs nginx
docker compose logs policy_engine
docker compose logs redis

# Rebuild everything
docker compose down -v
docker compose up -d --build
```

**Windows PowerShell:**
```powershell
# Check specific service logs
docker compose logs nginx
docker compose logs policy_engine
docker compose logs redis

# Rebuild everything
docker compose down -v; docker compose up -d --build
```

### Nginx returning 502 Bad Gateway?

**Linux/Mac/PowerShell:**
```bash
# Policy engine might not be healthy yet
docker compose logs policy_engine

# Wait a few seconds and retry
sleep 5
curl http://localhost/
```

**Windows PowerShell (one-liner):**
```powershell
Start-Sleep -Seconds 5; Invoke-WebRequest http://localhost/
```

### Bots/Legit containers won't start?

**Linux/Mac:**
```bash
# Check container logs
docker compose logs bot
docker compose logs legit

# Verify Nginx is listening
docker compose logs nginx | grep "listen 80"

# Rebuild bot image
docker compose build --no-cache browser-bot
```

**Windows PowerShell:**
```powershell
# Check container logs
docker compose logs bot
docker compose logs legit

# Verify Nginx is listening
docker compose logs nginx 2>&1 | Select-String "listen 80"

# Rebuild bot image
docker compose build --no-cache browser-bot
```

### Redis Connection Refused?

**Linux/Mac:**
```bash
# Ensure Redis is running
docker compose ps | grep redis

# Manually restart
docker compose restart redis
sleep 2
docker compose exec redis redis-cli ping
```

**Windows PowerShell:**
```powershell
# Ensure Redis is running
docker compose ps | Select-String redis

# Manually restart
docker compose restart redis; Start-Sleep -Seconds 2; docker compose exec redis redis-cli ping
```

### No Enforcement After 2+ Minutes?

**Linux/Mac:**
```bash
# Check correlation worker is running
docker compose logs correlation | tail -20

# Check if sessions are in Redis
docker compose exec redis redis-cli KEYS "session:*" | wc -l

# Should see hundreds of session keys
```

**Windows PowerShell:**
```powershell
# Check correlation worker is running
docker compose logs correlation --tail=20

# Check if sessions are in Redis
(docker compose exec redis redis-cli KEYS "session:*" | Measure-Object).Count

# Should see hundreds of session keys
```

---

## Quick Commands Reference

### Linux/Mac
```bash
# Start everything
docker compose up -d --build

# Scale bots + legit
docker compose up --scale bot=15 --scale legit=5 -d

# View logs
docker compose logs nginx --tail=50
docker compose logs bot | grep "429"
docker compose logs legit | grep "200"
docker compose logs correlation

# Check enforcement
docker compose exec redis redis-cli GET enforcement_mode

# Count rate-limited IPs
docker compose exec redis redis-cli SCAN 0 MATCH "ratelimit:ip:*" | wc -l

# Stop everything
docker compose down

# Wipe and restart
docker compose down -v && docker compose up -d --build
```

### Windows PowerShell (single-line commands)
```powershell
# Start everything
docker compose up -d --build

# Scale bots + legit
docker compose up --scale bot=15 --scale legit=5 -d

# View logs (last 50 lines)
docker compose logs nginx --tail=50

# Count 429s from bot
(docker compose logs bot 2>&1 | Select-String "429" | Measure-Object).Count

# Count 200s from legit
(docker compose logs legit 2>&1 | Select-String "200" | Measure-Object).Count

# Show correlation logs
docker compose logs correlation --tail=20

# Check enforcement mode
docker compose exec redis redis-cli GET enforcement_mode

# Count rate-limited IPs
(docker compose exec redis redis-cli SCAN 0 MATCH "ratelimit:ip:*" | Measure-Object).Count

# Stop everything
docker compose down

# Wipe and restart (single command)
docker compose down -v; docker compose up -d --build

# Show all redis keys
docker compose exec redis redis-cli KEYS "*"

# Check specific session label
docker compose exec redis redis-cli GET "abc123def456"

# Restart specific service
docker compose restart nginx

# Build only bot image
docker compose build browser-bot
```

---

## Expected Results Summary

| Metric | Scenario A (Bots Only) | Scenario B (Legit Only) | Scenario C (Mixed) |
|---|---|---|---|
| Enforcement activates? | ✅ Yes (within 60s) | ❌ No | ✅ Yes (within 60s) |
| Bot 429 rate | ✅ High (>70%) | N/A | ✅ High (>70%) |
| Legit false positive rate | N/A | ✅ ~0% | ✅ ~0% |
| DBSCAN labels written? | ✅ Yes | ❌ No | ✅ Yes |
| Redis keys grow? | ✅ Yes | ✅ Yes | ✅ Yes |

---

**🎯 You're ready to go! Start with Scenario A, then B, then C for full evaluation.**
