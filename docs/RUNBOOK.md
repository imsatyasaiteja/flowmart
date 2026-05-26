# FlowShield Runbook

## 1. Start the Stack

```bash
# WSL: start Docker daemon first
sudo service docker start

# From repo root
cd /home/amish/NUS/CS5321/Flowshield
docker compose up -d --build
```

## 2. Verify All Services Healthy

```bash
docker compose ps
```

Expected: all 5 services (`redis`, `policy_engine`, `correlation`, `clustering_engine`, `nginx`) showing `healthy` or `running`.

```bash
# Quick health checks
curl -s http://localhost/health              # Nginx → should 200 (static or proxied)
curl -s http://localhost:8000/health        # Policy engine → {"status":"ok"}
curl -s http://localhost:8001/health        # Clustering engine → {"status":"ok"}
```

## 3. Verify SPA Loads

```bash
curl -sI http://localhost/ | head -5
# Expect: HTTP/1.1 200 OK, Content-Type: text/html
```

Open `http://localhost/` in a browser — FlowMart should load with the shop UI.

## 4. Verify Nginx is Handling Traffic

### Check capture stream grows
```bash
docker compose exec redis redis-cli XLEN capture_stream
# Browse a few pages, then run again — number should increase
```

### Check access logs
```bash
docker compose logs nginx --tail=20
```

### Check a session was created in Redis
```bash
docker compose exec redis redis-cli KEYS "session:*"
docker compose exec redis redis-cli HGETALL session:<id>
```

### Check Nginx sets FlowShield cookies
```bash
curl -sv http://localhost/ 2>&1 | grep -i 'set-cookie'
# Should see: fs_session=... after first POST to /api/flowshield/session
```

## 5. Verify Session + Token Issuance

```bash
curl -s -X POST http://localhost/api/flowshield/session \
  -H "Content-Type: application/json" \
  -d '{}' | python3 -m json.tool
# Expect: {token, ttlSeconds: 600, class: "U", session_id: "..."}
```

## 6. Verify Telemetry Ingestion

```bash
curl -s -X POST http://localhost/api/flowshield/telemetry \
  -H "Content-Type: application/json" \
  -d '{"session_id":"<id>","has_mouse_movement":true,"added_to_cart":false}' | python3 -m json.tool
# Expect: {"ok": true}

# Confirm stored in Redis
docker compose exec redis redis-cli HGET session:<id> has_mouse_movement
```

## 7. Run Bot Swarm and Watch Enforcement Activate

```bash
# Terminal 1: watch enforcement_mode
watch -n 2 'docker compose exec redis redis-cli GET enforcement_mode'

# Terminal 2: run swarm (20 bots, 120s)
python3 traffic-simulators/swarm_bot.py \
  --target http://localhost --bots 20 --duration 120 --seed 42

# Enforcement should flip to "true" within ~60s
```

## 8. Verify Rate Limiting (429)

Once enforcement is active:
```bash
# S-class session (cluster member) gets 2 req/min limit
# Spam requests quickly:
for i in $(seq 1 10); do
  curl -sv http://localhost/product/aurora-keyboard \
    -b "fs_session=<suspicious-session-id>" 2>&1 | grep "< HTTP"
done
# Should see 429 after 2-3 requests
```

## 9. Verify DBSCAN Labels Written to Redis

```bash
docker compose exec redis redis-cli KEYS "*"
# Look for plain string keys (not session:* prefixed) — those are DBSCAN labels
# e.g.: "a1b2c3d4" -> "suspicious"

docker compose exec redis redis-cli GET <session_id>
# Returns: "suspicious", "untrusted", "privileged", or (nil)
```

## 10. Check Correlation Worker Logs

```bash
docker compose logs correlation --tail=30
# Shows: "cycle done: sessions=N suspicious=M enforcement=true/false"
```

## 11. Check Telemetry Log

```bash
tail -5 logs/telemetry.jsonl
# JSONL events from browser telemetry POSTs
```

## 12. Reset State Between Runs

```bash
docker compose down -v   # destroys Redis data + named volumes
docker compose up -d     # fresh start (no --build needed unless code changed)
```

---

## Troubleshooting

| Symptom | Check |
|---|---|
| `capture_stream` not growing | `docker compose logs nginx` — Lua error? Redis reachable? |
| `enforcement_mode` never `true` | `docker compose logs correlation` — cycle running? Sessions have enough requests? |
| 429 not returned | Is `enforcement_mode=true`? Is session in `correlation:cluster:*`? |
| Policy engine 500 | `docker compose logs policy_engine` — Redis connection? |
| DBSCAN labels missing | `docker compose logs clustering_engine` — `WRITE_CAPABILITIES_TO_REDIS=true`? Correlation worker calling `/token-assignment`? |
| SPA not loading | Volume mounts in docker-compose.yaml — `index.html`, `app.js`, `styles.css`, `assets/` bound to nginx html root? |
