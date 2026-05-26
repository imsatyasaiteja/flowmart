"""
Legitimate user simulation — human-like browsing behaviour.
Visits / first (triggering session creation + HMAC token → class P).
Uses Gaussian think time, mouse movement, scrolling, and natural browse flow.
Should NOT be blocked — false positive test.
"""

import asyncio
import os
import random
import socket

from playwright.async_api import async_playwright

TARGET_URL   = os.environ.get("TARGET_URL", "http://nginx")
THINK_MU     = float(os.environ.get("THINK_TIME_MU", "3.0"))
THINK_SIGMA  = float(os.environ.get("THINK_TIME_SIGMA", "1.2"))
THINK_MIN    = 0.5

HOSTNAME  = socket.gethostname()
RNG_SEED  = int(os.environ.get("LEGIT_SEED", str(abs(hash(HOSTNAME)) % (2**31))))

CATEGORIES = ["electronics", "furniture"]
PRODUCTS   = [
    "aurora-keyboard",
    "spectra-camera",
    "linen-cable-tray",
]
SEARCH_TERMS = ["keyboard", "camera", "desk", "chair", "cable"]


async def think(rng: random.Random):
    t = rng.gauss(THINK_MU, THINK_SIGMA)
    await asyncio.sleep(max(THINK_MIN, t))


async def human_move(page, target_x: float, target_y: float, rng: random.Random, steps: int = 12):
    """Move mouse in small steps toward target — mimics real cursor movement."""
    try:
        cur = await page.evaluate("() => ({x: window.innerWidth/2, y: window.innerHeight/2})")
        cx, cy = cur["x"], cur["y"]
    except Exception:
        cx, cy = 400.0, 300.0

    for i in range(1, steps + 1):
        nx = cx + (target_x - cx) * i / steps + rng.gauss(0, 2)
        ny = cy + (target_y - cy) * i / steps + rng.gauss(0, 2)
        await page.mouse.move(nx, ny)
        await asyncio.sleep(0.02)


async def scroll_page(page, rng: random.Random):
    """Scroll down the page in chunks like a human reading."""
    viewport_h = await page.evaluate("window.innerHeight")
    total      = rng.randint(1, 4)
    for _ in range(total):
        dist = rng.randint(int(viewport_h * 0.3), int(viewport_h * 0.8))
        await page.evaluate(f"window.scrollBy(0, {dist})")
        await asyncio.sleep(rng.uniform(0.4, 1.2))


async def ensure_session(page, rng: random.Random):
    """Always visit home first so app.js fires session creation + sets fs_token cookie."""
    print(f"[legit] → / (session init)", flush=True)
    try:
        await page.goto(TARGET_URL + "/", wait_until="domcontentloaded")
        # Wait briefly for app.js to POST /api/flowshield/session
        await asyncio.sleep(1.5)
        print(f"[legit] session initialised", flush=True)
    except Exception as exc:
        print(f"[legit] session init error: {exc}", flush=True)
    await think(rng)


async def browse_category(page, rng: random.Random):
    cat = rng.choice(CATEGORIES)
    url = TARGET_URL + f"/category/{cat}"
    print(f"[legit] browse category at {url}", flush=True)
    try:
        await page.goto(url, wait_until="domcontentloaded")
        await scroll_page(page, rng)
        await think(rng)
    except Exception as exc:
        print(f"[legit] category error: {exc}", flush=True)


async def browse_product(page, rng: random.Random) -> bool:
    """Returns True if user added to cart."""
    product = rng.choice(PRODUCTS)
    url = TARGET_URL + f"/product/{product}"
    print(f"[legit] view product at {url}", flush=True)
    added = False
    try:
        await page.goto(url, wait_until="domcontentloaded")
        await scroll_page(page, rng)
        await think(rng)

        # 40% chance: click add-to-cart area
        if rng.random() < 0.40:
            vw = await page.evaluate("window.innerWidth")
            vh = await page.evaluate("window.innerHeight")
            tx = rng.uniform(vw * 0.3, vw * 0.7)
            ty = rng.uniform(vh * 0.4, vh * 0.8)
            await human_move(page, tx, ty, rng)
            print(f"[legit] add to cart action at {url}", flush=True)
            added = True
            await think(rng)
    except Exception as exc:
        print(f"[legit] product error: {exc}", flush=True)
    return added


async def maybe_checkout(page, rng: random.Random, added_to_cart: bool):
    if added_to_cart and rng.random() < 0.20:
        url = TARGET_URL + "/checkout"
        print(f"[legit] checkout at {url}", flush=True)
        try:
            await page.goto(url, wait_until="domcontentloaded")
            await scroll_page(page, rng)
            await think(rng)
        except Exception as exc:
            print(f"[legit] checkout error: {exc}", flush=True)


async def maybe_search(page, rng: random.Random):
    if rng.random() < 0.10:
        term = rng.choice(SEARCH_TERMS)
        url = TARGET_URL + f"/search?q={term}"
        print(f"[legit] search '{term}' at {url}", flush=True)
        try:
            await page.goto(url, wait_until="domcontentloaded")
            await scroll_page(page, rng)
            await think(rng)
        except Exception as exc:
            print(f"[legit] search error: {exc}", flush=True)


async def main():
    rng = random.Random(RNG_SEED)

    print(f"[legit] host={HOSTNAME} seed={RNG_SEED} target={TARGET_URL} "
          f"think_time=gauss({THINK_MU}, {THINK_SIGMA})", flush=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page    = await context.new_page()

        # Always init session first — gets HMAC token → class P → won't be false-positived
        await ensure_session(page, rng)

        visit = 0
        while True:
            visit += 1
            print(f"[legit] ── visit {visit} ──────────────", flush=True)

            await browse_category(page, rng)
            added = await browse_product(page, rng)
            await maybe_checkout(page, rng, added)
            await maybe_search(page, rng)

            # Long inter-visit pause — humans leave and come back
            pause = rng.uniform(5, 15)
            print(f"[legit] pause {pause:.1f}s before next visit", flush=True)
            await asyncio.sleep(pause)


if __name__ == "__main__":
    asyncio.run(main())
