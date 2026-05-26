#!/usr/bin/env python3
"""
Evasive FlowShield bot traffic simulator.

This keeps the same raw HTTP core as the naive bot, but adds lightweight
evasion behavior:
- User-Agent rotation
- irregular request timing
- route order variation
- ignores robots.txt and probes protected routes

It still does not execute JavaScript or fetch page assets. That means it should
look less obvious than the naive bot to simple timing/header rules, while still
remaining detectable by resource-load ratio and session behavior features.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen


DEFAULT_ROUTES = (
    "/",
    "/category/electronics",
    "/product/aurora-keyboard",
    "/search?q=keyboard",
    "/product/spectra-camera",
    "/category/home-office",
    "/product/linen-cable-tray",
    "/admin",
    "/admin/price-feed",
    "/api/internal/status",
    "/private",
    "/backup",
    "/config",
    "/.git/config",
    "/product/aurora-keyboard",
)

# These paths should stay aligned with server.py's protected path list.
# nginx should preserve/log these attempts because they are detection signals.
RESTRICTED_ROUTE_MARKERS = (
    "/admin",
    "/api/internal",
    "/private",
    "/backup",
    "/config",
    "/.git",
)

DEFAULT_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.4; rv:124.0) Gecko/20100101 Firefox/124.0",
)

ACCEPT_LANGUAGES = (
    "en-SG,en;q=0.9",
    "en-US,en;q=0.9",
    "en-GB,en;q=0.9",
)


# Store all settings for one evasive bot run in one object.
@dataclass(frozen=True)
class BotConfig:
    base_url: str
    routes: tuple[str, ...]
    min_delay_seconds: float
    max_delay_seconds: float
    burst_probability: float
    sensitive_probability: float
    duration_seconds: float
    max_requests: int
    timeout_seconds: float
    bot_id: str
    output_json: bool


# Read command-line options and environment variables.
# This lets us change timing, routes, identity, and output format.
def parse_args() -> BotConfig:
    parser = argparse.ArgumentParser(
        description="Generate evasive single-source bot traffic against FlowMart/FlowShield."
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("TARGET_BASE_URL", "http://localhost:8080"),
        help="Target storefront base URL. Can also be set with TARGET_BASE_URL.",
    )
    parser.add_argument(
        "--route",
        action="append",
        dest="routes",
        help="Route to request. Repeat this option to override the default route pool.",
    )
    parser.add_argument(
        "--min-delay",
        type=float,
        default=float(os.getenv("BOT_MIN_DELAY_SECONDS", "0.4")),
        help="Minimum delay between requests in seconds.",
    )
    parser.add_argument(
        "--max-delay",
        type=float,
        default=float(os.getenv("BOT_MAX_DELAY_SECONDS", "3.5")),
        help="Maximum delay between requests in seconds.",
    )
    parser.add_argument(
        "--burst-probability",
        type=float,
        default=float(os.getenv("BOT_BURST_PROBABILITY", "0.18")),
        help="Probability of a short burst delay instead of normal irregular delay.",
    )
    parser.add_argument(
        "--sensitive-probability",
        type=float,
        default=float(os.getenv("BOT_SENSITIVE_PROBABILITY", "0.18")),
        help="Probability of forcing a sensitive route hit when selecting the next route.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=float(os.getenv("BOT_DURATION_SECONDS", "60")),
        help="How long to run. Use 0 to ignore duration and rely on --max-requests.",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=int(os.getenv("BOT_MAX_REQUESTS", "0")),
        help="Maximum requests to send. Use 0 for unlimited until duration expires.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.getenv("BOT_TIMEOUT_SECONDS", "5")),
        help="Per-request timeout in seconds.",
    )
    parser.add_argument(
        "--bot-id",
        default=os.getenv("BOT_ID", f"evasive-{random.randint(1000, 9999)}"),
        help="Stable identity value sent in headers for log correlation.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=os.getenv("BOT_OUTPUT_JSON", "").lower() in {"1", "true", "yes"},
        help="Print one JSON object per request instead of human-readable lines.",
    )
    args = parser.parse_args()

    routes = tuple(args.routes) if args.routes else DEFAULT_ROUTES
    if not routes:
        raise SystemExit("At least one route is required.")
    if args.min_delay < 0:
        raise SystemExit("--min-delay must be >= 0.")
    if args.max_delay < args.min_delay:
        raise SystemExit("--max-delay must be >= --min-delay.")
    if not 0 <= args.burst_probability <= 1:
        raise SystemExit("--burst-probability must be between 0 and 1.")
    if not 0 <= args.sensitive_probability <= 1:
        raise SystemExit("--sensitive-probability must be between 0 and 1.")
    if args.duration <= 0 and args.max_requests <= 0:
        raise SystemExit("Use a positive --duration or --max-requests.")

    return BotConfig(
        base_url=args.base_url.rstrip("/") + "/",
        routes=routes,
        min_delay_seconds=args.min_delay,
        max_delay_seconds=args.max_delay,
        burst_probability=args.burst_probability,
        sensitive_probability=args.sensitive_probability,
        duration_seconds=args.duration,
        max_requests=args.max_requests,
        timeout_seconds=args.timeout,
        bot_id=args.bot_id,
        output_json=args.json,
    )


# Pick the next route in a less predictable way.
# Product pages are still more likely, but the order is not fixed.
def choose_route(routes: tuple[str, ...], sensitive_probability: float) -> str:
    sensitive_routes = [
        route for route in routes
        if any(route.startswith(marker) for marker in RESTRICTED_ROUTE_MARKERS) or "feed" in route
    ]
    if sensitive_routes and random.random() < sensitive_probability:
        return random.choice(sensitive_routes)

    # Build a weighted route list.
    # Adding a route more times makes it more likely to be selected.
    weighted_routes: list[str] = []
    for route in routes:
        weight = 3 if route.startswith("/product/") else 1
        if any(route.startswith(marker) for marker in RESTRICTED_ROUTE_MARKERS) or "feed" in route:
            weight = 1
        weighted_routes.extend([route] * weight)
    return random.choice(weighted_routes)


# Pick one browser-like User-Agent string for this request.
def choose_user_agent() -> str:
    return random.choice(DEFAULT_USER_AGENTS)


# Pick the delay before the next request.
# Most waits are moderate, but some are short bursts or longer pauses.
def choose_delay(config: BotConfig) -> float:
    if config.max_delay_seconds == 0:
        return 0
    if random.random() < config.burst_probability:
        return random.uniform(0.05, min(0.45, config.max_delay_seconds))

    # Log-normal timing gives many normal waits and a few longer waits.
    sampled = random.lognormvariate(0.25, 0.75)
    scaled = config.min_delay_seconds + sampled
    return max(config.min_delay_seconds, min(config.max_delay_seconds, scaled))


# Send one GET request with browser-like headers.
# The bot still does not load CSS, JavaScript, images, or frontend telemetry.
def make_request(
    base_url: str,
    route: str,
    bot_id: str,
    timeout_seconds: float,
    user_agent: str,
) -> dict:
    url = urljoin(base_url, route.lstrip("/"))
    started = time.perf_counter()
    request = Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": random.choice(ACCEPT_LANGUAGES),
            "Cache-Control": random.choice(("no-cache", "max-age=0")),
            "Connection": "close",
            "X-FlowShield-Bot-Id": bot_id,
        },
        method="GET",
    )

    status = 0
    bytes_read = 0
    error = ""
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            status = response.status
            bytes_read = len(response.read())
    except HTTPError as exc:
        status = exc.code
        bytes_read = len(exc.read())
        error = exc.reason or "http_error"
    except URLError as exc:
        error = str(exc.reason)
    except TimeoutError:
        error = "timeout"

    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return {
        "time": datetime.now(timezone.utc).isoformat(),
        "bot_id": bot_id,
        "route": route,
        "url": url,
        "status": status,
        "bytes": bytes_read,
        "elapsed_ms": elapsed_ms,
        "user_agent": user_agent,
        "error": error,
    }


# Print what happened.
# Use JSON for scripts, or readable text for manual testing.
def print_event(event: dict, output_json: bool) -> None:
    if output_json:
        print(json.dumps(event, separators=(",", ":")), flush=True)
        return

    if "event" in event:
        details = " ".join(
            f"{key}={value}" for key, value in event.items()
            if key not in {"time", "routes"}
        )
        print(f"{event['time']} {details}", flush=True)
        return

    status = event["status"] if event["status"] else "ERR"
    suffix = f" error={event['error']}" if event["error"] else ""
    print(
        f"{event['time']} bot={event['bot_id']} status={status} "
        f"bytes={event['bytes']} elapsed_ms={event['elapsed_ms']} route={event['route']} "
        f"ua={event['user_agent'][:42]!r}{suffix}",
        flush=True,
    )

# Run the evasive bot until duration or max request count is reached.
def main() -> int:
    config = parse_args()
    deadline = time.monotonic() + config.duration_seconds if config.duration_seconds > 0 else None
    sent = 0
    ok = 0
    limited = 0
    blocked = 0
    errors = 0

    print_event(
        {
            "time": datetime.now(timezone.utc).isoformat(),
            "bot_id": config.bot_id,
            "event": "start",
            "base_url": config.base_url,
            "routes": config.routes,
            "min_delay_seconds": config.min_delay_seconds,
            "max_delay_seconds": config.max_delay_seconds,
            "burst_probability": config.burst_probability,
            "sensitive_probability": config.sensitive_probability,
            "duration_seconds": config.duration_seconds,
            "max_requests": config.max_requests,
        },
        config.output_json,
    )

    while True:
        if deadline is not None and time.monotonic() >= deadline:
            break
        if config.max_requests and sent >= config.max_requests:
            break

        route = choose_route(config.routes, config.sensitive_probability)
        user_agent = choose_user_agent()
        event = make_request(
            config.base_url,
            route,
            config.bot_id,
            config.timeout_seconds,
            user_agent,
        )
        print_event(event, config.output_json)
        sent += 1

        status = event["status"]
        if 200 <= status < 300:
            ok += 1
        elif status in {403, 401}:
            blocked += 1
        elif status == 429:
            limited += 1
        else:
            errors += 1

        delay = choose_delay(config)
        if delay:
            time.sleep(delay)

    summary = {
        "time": datetime.now(timezone.utc).isoformat(),
        "bot_id": config.bot_id,
        "event": "summary",
        "sent": sent,
        "ok": ok,
        "rate_limited": limited,
        "blocked": blocked,
        "other_errors": errors,
    }
    print_event(summary, config.output_json)
    return 0 if sent else 2


if __name__ == "__main__":
    sys.exit(main())
