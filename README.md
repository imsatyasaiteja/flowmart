# FlowShield

FlowShield is a CS5321 prototype for testing bot detection on a small e-commerce site called FlowMart. The goal is to compare normal browser traffic, naive bots, and evasive bots before adding nginx-based enforcement.

## Background

Modern websites face bot traffic that can overload services, scrape content, or disturb normal users. Simple IP-based rate limiting is often not enough, because attackers can spread requests across multiple clients and keep each client’s request rate low. We apply an idea inspired by the SIFF research paper [1] to defend against such stealthy bot traffic. This is the core idea behind FlowShield.

To test FlowShield, we built a frontend webpage called FlowMart. We also created three bot traffic simulators: naive bot, evasive bot, and distributed swarm bot. These are used to evaluate how well FlowShield mitigates stealthy low-rate DoS attacks inspired by the research paper [2].

The project has three main parts:

- `server.py`: local FlowMart web server, access logger, and clustering-forwarder.
- `clustering-engine/`: FastAPI service that stores session feature vectors and runs clustering.
- `traffic-simulators/`: bot scripts used to generate test traffic.

## FlowMart Frontend

FlowMart is a static e-commerce storefront used to generate realistic web traffic. It is intentionally more complete than a blank test page because detection needs useful behavior signals.

<br>
<img src="./assets/FlowMart.png" width="75%"/>

<br>
<b>Frontend files:</b>

- `index.html`: root HTML shell.
- `app.js`: client-side routing, page rendering, browser telemetry, and session token calls.
- `styles.css`: storefront styling.
- `assets/`: product images and storefront media.

<b>FlowMart includes:</b>

- product, category, search, cart, login, checkout, privacy, and support pages
- protected bait paths for reconnaissance detection
- CSS, JS, PNG, and SVG assets
- browser telemetry for route, timing, click, mouse, and page metadata signals

Real browsers usually load assets, execute `app.js`, send telemetry, move the mouse, click buttons, and follow a shopping-like path. Script bots usually request routes directly, skip assets, and do not send frontend telemetry.

## Walkthrough

Use PowerShell from the project root.

1. Start the clustering engine:

```powershell
cd .\clustering-engine
docker compose up --build
```

2. In another terminal, check the clustering API:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

3. Start FlowMart:

```powershell
cd ..
$env:CLUSTERING_ENGINE_URL="http://127.0.0.1:8000"
python server.py 8080
```

4. Open the site:

```text
http://localhost:8080/
```

Server-side events are written to:

```text
logs/telemetry.jsonl
```

## Local Serving

To run only the FlowMart site without Docker or clustering:

```powershell
python server.py 8080
```

Then open:

```text
http://localhost:8080/
```

The site and bot scripts still work if the clustering engine is offline. In that case, clustering updates are skipped in the background and raw events remain in `logs/telemetry.jsonl`.

## Route Families

Public browsing routes:

- `/`
- `/category/electronics`
- `/category/home-office`
- `/category/travel`
- `/search?q=keyboard`
- `/product/aurora-keyboard`
- `/product/spectra-camera`
- `/product/metro-desk-lamp`
- `/product/terra-daypack`
- `/product/linen-cable-tray`
- `/cart`
- `/login`
- `/checkout`
- `/privacy`
- `/support`

Restricted routes used for reconnaissance detection:

- `/admin`
- `/admin/price-feed`
- `/api/internal/status`
- `/private`
- `/backup`
- `/config`
- `/.git/config`

The local server also serves `/robots.txt`. The naive bot reads it and avoids restricted paths. The evasive bot ignores it and probes restricted paths.

## Route Metadata

`app.js` renders routes and stores page metadata on the `#app` element. These attributes are useful for feature extraction:

- `data-page-type`: route type such as `home`, `category`, `product`, `cart`, `login`, `checkout`, `content`, or `sensitive_feed`
- `data-sensitivity`: `public`, `account`, or `sensitive`
- `data-page-category`: route category such as `electronics`, `home-office`, `travel`, `checkout`, `account`, `internal`, or `support`
- `data-popularity`: rough page popularity score
- `data-depth`: navigation depth score

The frontend also builds a simple semantic route vector from page type, category, sensitivity, popularity, and depth. This can be used later for graph or URL-node features.

## Runtime Flow

1. Browser traffic loads pages, assets, and sends telemetry through `POST /api/flowshield/telemetry`.
2. Script bots send raw `GET` requests and do not execute `app.js`.
3. `server.py` logs both browser and bot traffic to `logs/telemetry.jsonl`.
4. `server.py` converts useful events into session summaries.
5. The summaries are posted to the clustering engine at `POST /update-sessions`.
6. Every 30 seconds, `server.py` triggers clustering through `POST /token-assignment`.

To inspect the latest clustering labels manually:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/token-assignment
```

Redis writes are disabled by default. Redis can be empty while clustering is working. Capability-token assignment is expected to be connected later through nginx or policy code.

To enable Redis writes later:

```powershell
$env:WRITE_CAPABILITIES_TO_REDIS="true"
```

## Backend Endpoints

FlowMart local server endpoints:

- `GET /*`: serves static files or falls back to `index.html` for SPA routes.
- `GET /robots.txt`: returns restricted paths that crawlers should avoid.
- `POST /api/flowshield/session`: returns a demo browser token.
- `POST /api/flowshield/telemetry`: accepts browser telemetry from `app.js`.

Clustering engine endpoints:

- `GET /health`: health check.
- `POST /update-sessions`: stores or replaces one session feature vector.
- `POST /token-assignment`: runs clustering and returns labels.
- `POST /cluster-sessions`: alias for `POST /token-assignment`.

## Feature Mapping

The clustering feature vector is defined in: 

```text
clustering-engine/core.py
clustering-engine/dataobjects.py
```

Main feature groups:

- Session duration: timestamps from browser telemetry and server-side access events.
- Request volume: total document, asset, telemetry, and bot requests.
- Request rate: requests per minute per browser session or bot identity.
- Distinct pages and categories: unique route paths and route categories.
- Navigation depth: cart, login, checkout, and route depth values.
- Technical fingerprint: User-Agent type, headers, browser telemetry presence, and mouse movement.
- Mouse/click behavior: click count, click frequency, dwell time, mouse movement count, distance, and speed.
- Resource behavior: browsers load CSS, JS, PNG, and SVG files; simple bots usually do not.
- Reconnaissance behavior: restricted access attempts, `401`/`403` counts, and whether `robots.txt` was followed.
- URL metadata: page type, popularity, sensitivity, category, and semantic route vector.

These feature mapping concept is inspired from the paper [3].

Current clustering columns:

```text
session_duration_seconds
request_rate_per_minute
total_requests
distinct_pages_visited
distinct_categories_visited
added_to_cart
logged_in
checkout_initiated
is_browser_user_agent
has_mouse_movement
has_standard_headers
attempted_restricted_access
forbidden_access_count
follows_robots_txt
```

## Run Bot Traffic

Run these from the project root while `server.py` is running.

<b>Naive bot:</b>

```powershell
python .\traffic-simulators\naive_bot.py --base-url http://localhost:8080 --duration 60 --bot-id naive-1
```

Expected behavior:

- stable bot id
- fixed or near-fixed timing
- requests `/robots.txt`
- avoids restricted paths
- uses a script-like User-Agent
- does not load CSS, JS, images, or frontend telemetry

<b>Evasive bot:</b>

```powershell
python .\traffic-simulators\evasive_bot.py --base-url http://localhost:8080 --duration 60 --bot-id evasive-1
```

Expected behavior:

- browser-like User-Agent rotation
- irregular timing
- ignores `robots.txt`
- probes restricted paths
- creates `401` or `403` access events
- does not load CSS, JS, images, or frontend telemetry

To compare with human-like browser traffic:

1. Visit `/`.
2. Browse a category.
3. Open one or two product pages.
4. Pause irregularly.
5. Move the mouse and click buttons.
6. Add an item to cart.
7. Visit `/cart`, `/login`, and `/checkout`.

## Nginx Integration

The nginx work should focus on:

- Preserve access logs with real request paths.
- Use history fallback for FlowMart pages.
- Keep restricted paths visible in logs because they are detection signals.
- Later, nginx can read capability labels from Redis or another policy service.
- For now, clustering labels can be checked directly through `POST /token-assignment`.

Basic static serving fallback:

```nginx
location / {
    root /path/to/FlowShield;
    try_files $uri $uri/ /index.html;
}
```

Useful environment variables:

```powershell
$env:CLUSTERING_ENGINE_URL="http://127.0.0.1:8000"
$env:CLUSTERING_FLUSH_INTERVAL_SECONDS="1"
$env:CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS="30"
$env:CLUSTERING_TIMEOUT_SECONDS="5"
$env:CLUSTERING_WARNING_INTERVAL_SECONDS="10"
```

## Project Map

```text
.
|-- index.html
|-- app.js
|-- styles.css
|-- server.py
|-- logs/
|-- assets/
|-- traffic-simulators/
|   |-- naive_bot.py
|   `-- evasive_bot.py
`-- clustering-engine/
    |-- main.py
    |-- core.py
    |-- dataobjects.py
    |-- Dockerfile
    `-- docker-compose.yml
```

## Troubleshooting

If Redis is empty, that is not automatically a bug. Redis writes are off by default.

If clustering output is empty, generate traffic first:

```powershell
python .\traffic-simulators\naive_bot.py --base-url http://localhost:8080 --duration 30
Invoke-RestMethod -Method Post http://127.0.0.1:8000/token-assignment
```

If logs look stale, restart `server.py` and generate fresh traffic before checking `logs/telemetry.jsonl`.


## References

[1] SIFF Capability: Yaar, Perrig, Song. SIFF: A Stateless Internet Flow Filter to Mitigate DDoS Flooding Attacks. IEEE S&P 2004.

[2] Low rate DoS: Kuzmanovic, A., & Knightly, E. W. (2003). Low-Rate TCP-Targeted Denial of Service Attacks (The Shrew Attack). ACM SIGCOMM.

[3] Graph-based bot detection: Zhao, S., Xue, Z., Qi, Y., Zeng, X., & Yu, Z. (2026). Non-Intrusive Graph-Based Bot Detection for E-Commerce Using Inductive Graph Neural Networks. arXiv.
