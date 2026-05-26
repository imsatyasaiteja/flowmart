"""
Malicious bot — scraper behaviour.
Visits product/category pages in a tight fixed loop. No mouse, no scroll, no cart.
Detected by FlowShield via cosine similarity clustering (same UA → same fingerprint bucket)
and DBSCAN (low path entropy, no telemetry signals).
"""

import asyncio
import os
import random
import socket

from playwright.async_api import async_playwright

TARGET_URL = os.environ.get("TARGET_URL", "http://nginx")
INTERVAL   = float(os.environ.get("BOT_INTERVAL", "2.0"))
JITTER     = float(os.environ.get("BOT_JITTER", "0.1"))
UA_SEED    = os.environ.get("BOT_UA_SEED", None)

# Hostname used as RNG seed so each container picks a deterministic-but-unique start offset
HOSTNAME = socket.gethostname()
RNG_SEED = int(os.environ.get("BOT_SEED", str(abs(hash(HOSTNAME)) % (2**31))))

# Pool of real browser UAs — BOT_UA_SEED selects one, enabling fingerprint diversity.
# Containers sharing the same seed share the same UA → same fingerprint bucket →
# detected as coordinated swarm (SIFF analogy). Different seeds test DBSCAN path.
UA_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.4; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
]

ROUTES = [
    "/product/aurora-keyboard",
    "/product/spectra-camera",
    "/product/linen-cable-tray",
    "/category/electronics",
    "/category/furniture",
    "/search?q=keyboard",
    "/search?q=camera",
    "/product/aurora-keyboard",   # repeat — scraper pattern
    "/product/spectra-camera",
]


async def main():
    rng = random.Random(RNG_SEED)

    ua = None
    if UA_SEED is not None:
        ua = UA_POOL[int(UA_SEED) % len(UA_POOL)]

    print(f"[bot] host={HOSTNAME} seed={RNG_SEED} ua={'custom' if ua else 'playwright-default'} "
          f"target={TARGET_URL} interval={INTERVAL}s jitter={JITTER}s", flush=True)

    async with async_playwright() as p:
        launch_kwargs = {}
        if ua:
            launch_kwargs["user_agent"] = ua

        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(**launch_kwargs)
        page    = await context.new_page()

        route_idx = rng.randint(0, len(ROUTES) - 1)

        while True:
            url = TARGET_URL + ROUTES[route_idx % len(ROUTES)]
            route_idx += 1
            try:
                response = await page.goto(url, wait_until="domcontentloaded")
                status = response.status if response else "?"
                print(f"[bot] {url} status={status}", flush=True)

                if status == 429:
                    print(f"[bot] throttled — sleeping 60s", flush=True)
                    await asyncio.sleep(60)
                    continue

            except Exception as exc:
                print(f"[bot] error {url}: {exc}", flush=True)

            await asyncio.sleep(INTERVAL + rng.uniform(-JITTER, JITTER))


if __name__ == "__main__":
    asyncio.run(main())
