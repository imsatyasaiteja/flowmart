# Redis Key Schema

## Session State

### `session:{session_id}` — Hash

Written by `policy_engine` on every request scored or telemetry received.

| Field                         | Type        | Description                                  |
|-------------------------------|-------------|----------------------------------------------|
| `client_ip`                   | string      | First-seen IP                                |
| `first_seen`                  | int         | Unix timestamp                               |
| `last_seen`                   | int         | Unix timestamp                               |
| `class`                       | `U`/`P`/`S` | Current classification                       |
| `trust_score`                 | float       | EMA trust, 0–100                             |
| `request_count`               | int         | Total requests                               |
| `asset_count`                 | int         | Requests for static assets                   |
| `page_count`                  | int         | Requests for page paths                      |
| `distinct_paths`              | int         | Unique paths visited                         |
| `fingerprint`                 | string      | SHA256[:16] of UA+lang+encoding              |
| `timing_entropy`              | float       | Shannon entropy of inter-request intervals   |
| `path_entropy`                | float       | Shannon entropy of path sequence             |
| `kl_timing`                   | float       | KL divergence from human timing distribution |
| `has_mouse_movement`          | `0`/`1`     | From browser telemetry                       |
| `attempted_restricted_access` | `0`/`1`     | Tried /admin, /api/internal, etc.            |
| `forbidden_access_count`      | int         | Count of restricted path attempts            |
| `follows_robots_txt`          | `0`/`1`     | Browser telemetry signal                     |
| `added_to_cart`               | `0`/`1`     | Browser telemetry signal                     |
| `logged_in`                   | `0`/`1`     | Browser telemetry signal                     |
| `checkout_initiated`          | `0`/`1`     | Browser telemetry signal                     |

TTL: 600s, refreshed on every update.

### `session:{session_id}:timings` — List

Last 20 request timestamps (ms, newest first). Used to compute `timing_entropy` and `kl_timing`.

### `session:{session_id}:paths` — List

Last 50 request paths (newest first). Used to compute `path_entropy`.

---

## Token State

### `policy:token:{token_id}` — Hash

| Field        | Type   | Description     |
|--------------|--------|-----------------|
| `session_id` | string | Owning session  |
| `issued_at`  | int    | Unix timestamp  |
| `signature`  | string | HMAC-SHA256 hex |

TTL: 600s.

---

## Enforcement

### `enforcement_mode` — String

`"true"` or `"false"`. Written by the correlation worker.
When `"true"`, enforce.lua applies per-class rate limits.

### `{session_id}` — String (DBSCAN label)

Written by the clustering engine when `WRITE_CAPABILITIES_TO_REDIS=true`.
Values: `"suspicious"`, `"untrusted"`, `"privileged"`.
`enforce.lua` reads `r:get(session_id)` to get this label.

---

## Correlation Clusters (cosine worker)

### `correlation:active_clusters` — Set

Set of active cluster IDs (integers as strings).

### `correlation:cluster:{cid}:members` — Set

Session IDs in cluster `cid`.

### `correlation:cluster:{cid}:mean_sim` — String

Mean cosine similarity of the cluster (float).

### `correlation:cluster:{cid}:mean_trust` — String

Mean trust score of the cluster (float).

TTL: 600s on all cluster keys.

---

## Capture Stream

### `capture_stream` — Stream

Written by `capture.lua` (fire-and-forget). Read by correlation worker via XREADGROUP.
MAXLEN ~100000.

Fields per entry: `session_id`, `client_ip`, `ts_ms`, `method`, `path`, `ua_hash`, `is_asset`.

---

## Diagnostics

### `diag:counter:requests_total` — String (integer)

Incremented by `capture.lua` and `policy_engine` (double-counted intentionally for visibility).

### `diag:counter:tokens_issued` — String (integer)

Incremented by `policy_engine` on each token issued.

### `diag:activation_log` — Stream

Events: `{event: "activated", count: N}` and `{event: "deactivated"}`.

### `ratelimit:{class}:{session_id}` — String (integer)

Per-session per-class request counter. EXPIRE 60s. Used by enforce.lua.
