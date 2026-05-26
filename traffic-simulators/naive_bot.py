#!/usr/bin/env python3
"""
Naive Bot Traffic simulator.

This program behaves like a naive bot:
- one stable source identity
- fixed or near-fixed request interval
- repeated product route hits
- fetches robots.txt and avoids disallowed routes
- no CSS/JS/image fetching
- script-like user agent and sparse headers

It can be detected easily by applying "IP-level rate limiting only" rules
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
from typing import Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

# Default routes for the naive bot.
# The list repeats product pages on purpose, but avoids robots.txt disallows.
# This gives nginx a clean "obvious bot, no reconnaissance" baseline.
DEFAULT_ROUTES = (
    "/product/aurora-keyboard",
    "/product/spectra-camera",
    "/product/aurora-keyboard",
    "/product/linen-cable-tray",
    "/category/electronics",
    "/search?q=keyboard",
)

# Store all settings for one bot run in one object.
@dataclass(frozen=True)
class BotConfig:
    base_url: str
    routes: tuple[str, ...]
    interval_seconds: float
    jitter_seconds: float
    duration_seconds: float
    max_requests: int
    timeout_seconds: float
    bot_id: str
    output_json: bool
    respect_robots_txt: bool

# Read command-line options and environment variables.
# This lets us change the target, timing, routes, and output format.
def parse_args() -> BotConfig:
    parser = argparse.ArgumentParser(
        description="Generate naive single-source bot traffic against FlowMart/FlowShield."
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
        help="Route to request. Repeat this option to override the default route cycle.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=float(os.getenv("BOT_INTERVAL_SECONDS", "0.75")),
        help="Base delay between requests in seconds.",
    )
    parser.add_argument(
        "--jitter",
        type=float,
        default=float(os.getenv("BOT_JITTER_SECONDS", "0.05")),
        help="Uniform +/- jitter added to the base interval. Use 0 for perfectly fixed timing.",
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
        default=os.getenv("BOT_ID", f"naive-{random.randint(1000, 9999)}"),
        help="Stable identity value sent in headers for log correlation.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=os.getenv("BOT_OUTPUT_JSON", "").lower() in {"1", "true", "yes"},
        help="Print one JSON object per request instead of human-readable lines.",
    )
    parser.add_argument(
        "--ignore-robots",
        action="store_true",
        default=os.getenv("BOT_IGNORE_ROBOTS", "").lower() in {"1", "true", "yes"},
        help="Do not fetch or follow robots.txt disallow rules.",
    )
    args = parser.parse_args()

    routes = tuple(args.routes) if args.routes else DEFAULT_ROUTES
    if not routes:
        raise SystemExit("At least one route is required.")
    if args.interval < 0:
        raise SystemExit("--interval must be >= 0.")
    if args.jitter < 0:
        raise SystemExit("--jitter must be >= 0.")
    if args.duration <= 0 and args.max_requests <= 0:
        raise SystemExit("Use a positive --duration or --max-requests.")

    return BotConfig(
        base_url=args.base_url.rstrip("/") + "/",
        routes=routes,
        interval_seconds=args.interval,
        jitter_seconds=args.jitter,
        duration_seconds=args.duration,
        max_requests=args.max_requests,
        timeout_seconds=args.timeout,
        bot_id=args.bot_id,
        output_json=args.json,
        respect_robots_txt=not args.ignore_robots,
    )


def parse_robots_disallows(body: str) -> tuple[str, ...]:
    disallows: list[str] = []
    applies_to_all = False
    for raw_line in body.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            applies_to_all = value == "*"
        elif key == "disallow" and applies_to_all and value:
            disallows.append(value)
    return tuple(disallows)


def is_disallowed(route: str, disallows: tuple[str, ...]) -> bool:
    path = "/" + route.lstrip("/")
    path = path.split("?", 1)[0].rstrip("/") or "/"
    return any(path == rule.rstrip("/") or path.startswith(rule.rstrip("/") + "/") for rule in disallows)


def fetch_robots_txt(config: BotConfig) -> tuple[tuple[str, ...], dict]:
    # The naive bot models a crawler that checks robots.txt before browsing.
    url = urljoin(config.base_url, "robots.txt")
    started = time.perf_counter()
    request = Request(
        url,
        headers={
            "User-Agent": "FlowShieldNaiveBot/1.0 Python-urllib",
            "Accept": "text/plain,*/*;q=0.1",
            "Connection": "close",
            "X-FlowShield-Bot-Id": config.bot_id,
        },
        method="GET",
    )
    status = 0
    body = ""
    error = ""
    try:
        with urlopen(request, timeout=config.timeout_seconds) as response:
            status = response.status
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        status = exc.code
        body = exc.read().decode("utf-8", errors="replace")
        error = exc.reason or "http_error"
    except URLError as exc:
        error = str(exc.reason)
    except TimeoutError:
        error = "timeout"

    event = {
        "time": datetime.now(timezone.utc).isoformat(),
        "bot_id": config.bot_id,
        "event": "robots_txt",
        "url": url,
        "status": status if status else "ERR",
        "disallow_count": 0,
        "error": error,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    disallows = parse_robots_disallows(body) if status == 200 else ()
    event["disallow_count"] = len(disallows)
    return disallows, event

# Return routes one by one in a fixed loop.
# This is what makes the naive bot's route order predictable.
def route_cycle(routes: Iterable[str]) -> Iterable[str]:
    items = tuple(routes)
    index = 0
    while True:
        yield items[index % len(items)]
        index += 1

# Send one GET request.
# The bot does not load CSS, JavaScript, images, or browser telemetry.
def make_request(base_url: str, route: str, bot_id: str, timeout_seconds: float) -> dict:
    url = urljoin(base_url, route.lstrip("/"))
    started = time.perf_counter()
    request = Request(
        url,
        headers={
            "User-Agent": "FlowShieldNaiveBot/1.0 Python-urllib",
            "Accept": "text/html,*/*;q=0.1",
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
        "error": error,
    }

# Wait before the next request.
# Small jitter makes the timing near-fixed, but not perfectly identical.
def sleep_before_next_request(interval_seconds: float, jitter_seconds: float) -> None:
    if interval_seconds <= 0:
        return
    offset = random.uniform(-jitter_seconds, jitter_seconds) if jitter_seconds else 0
    time.sleep(max(0, interval_seconds + offset))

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
        f"bytes={event['bytes']} elapsed_ms={event['elapsed_ms']} route={event['route']}{suffix}",
        flush=True,
    )


def main() -> int:
    config = parse_args()
    active_routes = config.routes
    if config.respect_robots_txt:
        disallows, robots_event = fetch_robots_txt(config)
        skipped_routes = tuple(route for route in config.routes if is_disallowed(route, disallows))
        active_routes = tuple(route for route in config.routes if not is_disallowed(route, disallows))
        robots_event["skipped_routes"] = skipped_routes
        print_event(robots_event, config.output_json)
        if not active_routes:
            raise SystemExit("robots.txt disallowed all configured routes.")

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
            "routes": active_routes,
            "interval_seconds": config.interval_seconds,
            "jitter_seconds": config.jitter_seconds,
            "duration_seconds": config.duration_seconds,
            "max_requests": config.max_requests,
            "respect_robots_txt": config.respect_robots_txt,
        },
        config.output_json,
    )

    for route in route_cycle(active_routes):
        if deadline is not None and time.monotonic() >= deadline:
            break
        if config.max_requests and sent >= config.max_requests:
            break

        event = make_request(config.base_url, route, config.bot_id, config.timeout_seconds)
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

        sleep_before_next_request(config.interval_seconds, config.jitter_seconds)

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
