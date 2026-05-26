#!/usr/bin/env python3
"""
Coordinated Swarm Bot simulator.

Spawns N bots that share the same behavioural fingerprint (same UA, similar
timing pattern) to trigger the cosine-similarity trust gate in the correlation
worker.  Each bot runs in its own thread.

Usage:
    python swarm_bot.py --target http://localhost --bots 20 --duration 120 --seed 42
"""

from __future__ import annotations

import argparse
import random
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

BOT_UA = "PriceBot/1.0 (compatible; python-urllib)"

ROUTES = (
    "/product/aurora-keyboard",
    "/product/spectra-camera",
    "/product/linen-cable-tray",
    "/category/electronics",
    "/category/furniture",
    "/search?q=keyboard",
    "/search?q=camera",
)


def _make_request(base_url: str, path: str, session_id: str | None, token_id: str | None) -> None:
    url = urljoin(base_url, path)
    req = Request(url)
    req.add_header("User-Agent", BOT_UA)
    req.add_header("Accept-Language", "en-US,en;q=0.5")
    req.add_header("Accept-Encoding", "gzip, deflate")
    if session_id:
        cookie = f"fs_session={session_id}"
        if token_id:
            cookie += f"; fs_token={token_id}"
        req.add_header("Cookie", cookie)
    try:
        with urlopen(req, timeout=5) as resp:
            resp.read()
    except HTTPError:
        pass
    except URLError:
        pass


def _get_session(base_url: str) -> tuple[str, str]:
    import json
    url = urljoin(base_url, "/api/flowshield/session")
    req = Request(url, data=b"{}", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", BOT_UA)
    try:
        with urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
            return data.get("session_id", ""), data.get("token", "")
    except Exception:
        return "", ""


def _run_bot(bot_id: int, base_url: str, duration: float, interval: float, jitter: float, rng: random.Random) -> None:
    session_id, token_id = _get_session(base_url)
    deadline = time.monotonic() + duration
    routes = list(ROUTES)
    while time.monotonic() < deadline:
        path = rng.choice(routes)
        _make_request(base_url, path, session_id, token_id)
        sleep = interval + rng.uniform(-jitter, jitter)
        time.sleep(max(0.05, sleep))


def main() -> None:
    parser = argparse.ArgumentParser(description="Coordinated swarm bot simulator")
    parser.add_argument("--target", default="http://localhost", help="Base URL of target")
    parser.add_argument("--bots", type=int, default=20, help="Number of concurrent bots")
    parser.add_argument("--duration", type=float, default=120, help="Duration in seconds")
    parser.add_argument("--interval", type=float, default=2.0, help="Mean interval between requests (s)")
    parser.add_argument("--jitter", type=float, default=0.2, help="Timing jitter (s)")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for determinism")
    args = parser.parse_args()

    print(f"Starting {args.bots} bots → {args.target} for {args.duration}s (seed={args.seed})", flush=True)

    threads = []
    for i in range(args.bots):
        rng = random.Random(args.seed + i)
        t = threading.Thread(
            target=_run_bot,
            args=(i, args.target, args.duration, args.interval, args.jitter, rng),
            daemon=True,
        )
        threads.append(t)

    for t in threads:
        t.start()

    try:
        for t in threads:
            t.join()
    except KeyboardInterrupt:
        print("\nInterrupted.", flush=True)
        sys.exit(0)

    print("Swarm complete.", flush=True)


if __name__ == "__main__":
    main()
