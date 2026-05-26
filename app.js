const products = [
  {
    id: "aurora-keyboard",
    name: "Aurora Mechanical Keyboard",
    category: "electronics",
    categoryLabel: "Electronics",
    price: 149,
    popularity: 94,
    sensitivity: "public",
    image: "/assets/keyboard.png",
    description: "Low-profile switches, per-key lighting, and a compact layout for long coding sessions",
    specs: { Stock: "42 units", Rating: "4.8", "Page rank": "High", "Bot bait": "No" }
  },
  {
    id: "spectra-camera",
    name: "Spectra Travel Camera",
    category: "electronics",
    categoryLabel: "Electronics",
    price: 529,
    popularity: 86,
    sensitivity: "public",
    image: "/assets/camera.png",
    description: "A lightweight camera kit with fast autofocus and a weather-sealed body",
    specs: { Stock: "18 units", Rating: "4.6", "Page rank": "High", "Bot bait": "No" }
  },
  {
    id: "metro-desk-lamp",
    name: "Metro Focus Lamp",
    category: "home-office",
    categoryLabel: "Home Office",
    price: 79,
    popularity: 69,
    sensitivity: "public",
    image: "/assets/lamp.png",
    description: "Adjustable warm-to-cool lighting with a weighted base and desk-friendly footprint",
    specs: { Stock: "61 units", Rating: "4.5", "Page rank": "Medium", "Bot bait": "No" }
  },
  {
    id: "terra-daypack",
    name: "Terra Commuter Daypack",
    category: "travel",
    categoryLabel: "Travel",
    price: 119,
    popularity: 58,
    sensitivity: "public",
    image: "/assets/daypack.png",
    description: "Water-resistant carry with a suspended laptop sleeve and quick-access front pocket",
    specs: { Stock: "33 units", Rating: "4.4", "Page rank": "Medium", "Bot bait": "No" }
  },
  {
    id: "linen-cable-tray",
    name: "Linen Cable Tray",
    category: "home-office",
    categoryLabel: "Home Office",
    price: 34,
    popularity: 31,
    sensitivity: "public",
    image: "/assets/cable.png",
    description: "Under-desk cable routing for shoppers who care about tidy workspaces.",
    specs: { Stock: "104 units", Rating: "4.2", "Page rank": "Low", "Bot bait": "No" }
  },
  {
    id: "price-index-export",
    name: "Price Index Export",
    category: "internal",
    categoryLabel: "Internal",
    price: 0,
    popularity: 2,
    sensitivity: "sensitive",
    image: "/assets/product-feed.svg",
    description: "Synthetic sensitive endpoint used to test whether bots probe data feeds.",
    specs: { Stock: "Internal", Rating: "N/A", "Page rank": "Very low", "Bot bait": "Yes" }
  }
];

const categories = {
  electronics: "Electronics",
  "home-office": "Home Office",
  travel: "Travel",
  internal: "Internal"
};

const telemetry = {
  sessionId: getOrCreate("flowshield_session_id", createId),
  startedAt: Number(getOrCreate("flowshield_started_at", () => String(Date.now()))),
  pageStartedAt: Date.now(),
  pageViews: Number(sessionStorage.getItem("flowshield_page_views") || "0"),
  clicks: 0,
  clickTimestamps: [],
  mouseMoves: 0,
  mouseDistancePx: 0,
  mouseDurationMs: 0,
  mouseMaxSpeedPxPerSec: 0,
  lastMousePoint: null,
  token: localStorage.getItem("flowshield_capability_token") || "",
  maxDepth: Number(sessionStorage.getItem("flowshield_depth") || "0"),
  loggedIn: sessionStorage.getItem("flowshield_logged_in") === "true",
  checkoutInitiated: sessionStorage.getItem("flowshield_checkout_initiated") === "true"
};

const app = document.querySelector("#app");

// Start the page.
// This renders the current route, starts telemetry tracking,
// and asks the server for a session token.
document.addEventListener("DOMContentLoaded", () => {
  renderRoute();
  instrumentPage();
  requestCapabilityToken();
});

// Send one final telemetry event before the user leaves the page.
window.addEventListener("beforeunload", () => {
  emitTelemetry("page_exit", routePayload());
});

function getOrCreate(key, factory) {
  const current = localStorage.getItem(key);
  if (current) return current;
  const next = factory();
  localStorage.setItem(key, next);
  return next;
}

function createId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return `fs-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function readStoredArray(key) {
  try {
    const value = JSON.parse(sessionStorage.getItem(key) || "[]");
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}

function writeStoredArray(key, values) {
  sessionStorage.setItem(key, JSON.stringify([...new Set(values)]));
}

function rememberVisit(path, category) {
  writeStoredArray("flowshield_distinct_pages", [...readStoredArray("flowshield_distinct_pages"), path]);
  writeStoredArray("flowshield_distinct_categories", [...readStoredArray("flowshield_distinct_categories"), category]);
}

// Render the right page for the current URL.
// It also stores simple page metadata, such as page type,
// category, popularity, sensitivity, and navigation depth.
function renderRoute() {
  const path = normalizePath(location.pathname);
  const search = new URLSearchParams(location.search);
  let html = "";
  let metadata = { pageType: "home", sensitivity: "public", pageCategory: "home", popularity: 100, depth: 1 };

  if (path === "/") {
    html = homePage();
  } else if (path.startsWith("/category/")) {
    const category = path.split("/").pop();
    html = categoryPage(category);
    metadata = { pageType: "category", sensitivity: "public", pageCategory: category, popularity: 72, depth: 2 };
  } else if (path === "/search") {
    const query = search.get("q") || "";
    html = searchPage(query);
    metadata = { pageType: "search", sensitivity: "public", pageCategory: "search", popularity: 81, depth: 2 };
  } else if (path.startsWith("/product/")) {
    const id = path.split("/").pop();
    const product = products.find((item) => item.id === id);
    html = product ? productPage(product) : notFoundPage();
    metadata = product
      ? { pageType: "product", sensitivity: product.sensitivity, pageCategory: product.category, popularity: product.popularity, depth: product.sensitivity === "sensitive" ? 5 : 3 }
      : { pageType: "missing", sensitivity: "public", pageCategory: "missing", popularity: 0, depth: 1 };
  } else if (path === "/cart") {
    html = cartPage();
    metadata = { pageType: "cart", sensitivity: "account", pageCategory: "checkout", popularity: 43, depth: 4 };
  } else if (path === "/login") {
    html = loginPage();
    metadata = { pageType: "login", sensitivity: "account", pageCategory: "account", popularity: 49, depth: 4 };
  } else if (path === "/checkout") {
    html = checkoutPage();
    metadata = { pageType: "checkout", sensitivity: "account", pageCategory: "checkout", popularity: 21, depth: 5 };
    telemetry.checkoutInitiated = true;
    sessionStorage.setItem("flowshield_checkout_initiated", "true");
  } else if (path === "/admin/price-feed") {
    html = priceFeedPage();
    metadata = { pageType: "sensitive_feed", sensitivity: "sensitive", pageCategory: "internal", popularity: 1, depth: 5 };
  } else if (path === "/privacy" || path === "/support") {
    html = infoPage(path);
    metadata = { pageType: "content", sensitivity: "public", pageCategory: "support", popularity: 28, depth: 2 };
  } else {
    html = notFoundPage();
    metadata = { pageType: "missing", sensitivity: "public", pageCategory: "missing", popularity: 0, depth: 1 };
  }

  app.innerHTML = html;
  app.dataset.pageType = metadata.pageType;
  app.dataset.sensitivity = metadata.sensitivity;
  app.dataset.pageCategory = metadata.pageCategory;
  app.dataset.popularity = String(metadata.popularity);
  app.dataset.depth = String(metadata.depth);
  document.title = `${titleFromType(metadata.pageType)} | FlowMart`;
  setMeta("flowshield-page-type", metadata.pageType);
  setMeta("flowshield-sensitivity", metadata.sensitivity);
  telemetry.maxDepth = Math.max(telemetry.maxDepth, metadata.depth);
  sessionStorage.setItem("flowshield_depth", String(telemetry.maxDepth));
  rememberVisit(path, metadata.pageCategory);
}

function normalizePath(path) {
  if (!path || path === "/index.html") return "/";
  return path.endsWith("/") && path.length > 1 ? path.slice(0, -1) : path;
}

function titleFromType(type) {
  return type.split("_").map((word) => word[0].toUpperCase() + word.slice(1)).join(" ");
}

function setMeta(name, content) {
  const meta = document.querySelector(`meta[name="${name}"]`);
  if (meta) meta.setAttribute("content", content);
}

function productCard(product) {
  return `
    <article class="product-card" data-product-id="${product.id}" data-page-category="${product.category}" data-popularity="${product.popularity}">
      <a href="/product/${product.id}" aria-label="View ${product.name}">
        <img src="${product.image}" alt="${product.name}">
      </a>
      <div class="product-card-body">
        <span class="eyebrow">${product.categoryLabel}</span>
        <h3><a href="/product/${product.id}">${product.name}</a></h3>
        <p>${product.description}</p>
        <div class="card-actions">
          <span class="price">${formatPrice(product.price)}</span>
          <button class="secondary-btn" type="button" data-action="add-to-cart" data-product-id="${product.id}">Add</button>
        </div>
      </div>
    </article>
  `;
}

function homePage() {
  const featured = products.filter((product) => product.sensitivity === "public").slice(0, 4);
  return `
    <section class="hero">
      <div>
        <span class="eyebrow">Prototype commerce surface</span>
        <h1>E-commerce for FlowShield traffic experiments</h1>
        <p>FlowMart includes product, category, search, account, cart, checkout, and sensitive feed paths so normal browsers and bot scripts produce separable interaction patterns</p>
        <div class="hero-actions">
          <a class="primary-btn" href="/category/electronics">Browse products</a>
          <a class="secondary-btn" href="/search?q=keyboard">Try search</a>
        </div>
      </div>
      <figure class="hero-board">
        <img src="/assets/banner.png" alt="FlowMart storefront preview">
        <figcaption class="hero-stat"><strong>7</strong> route families instrumented for session and URL features</figcaption>
      </figure>
    </section>
    <section class="section">
      <div class="section-head">
        <div>
          <h2>Featured Products</h2>
          <p>Human-like shoppers tend to move from category to product to cart instead of sweeping every URL</p>
        </div>
      </div>
      <div class="grid">${featured.map(productCard).join("")}</div>
    </section>
    <section class="section">
      <div class="grid">
        <article class="info-card"><h3>Public pages</h3><p>Home, category, search, product, support, and privacy paths produce ordinary browsing features</p></article>
        <article class="info-card"><h3>Deep actions</h3><p>Add-to-cart, login, and checkout actions mark multi-step navigation depth for legitimate journeys</p></article>
        <article class="info-card"><h3>Sensitive path</h3><p>The price-feed route is intentionally low-popularity and tagged sensitive for scraper probes</p></article>
      </div>
    </section>
  `;
}

function categoryPage(category) {
  const label = categories[category] || "Products";
  const visible = products.filter((product) => product.category === category && product.sensitivity === "public");
  return `
    <section class="section">
      <div class="section-head">
        <div>
          <span class="eyebrow">Category</span>
          <h1>${label}</h1>
          <p>${visible.length} products available in this category</p>
        </div>
        <div class="toolbar">
          <label for="sort">Sort</label>
          <select id="sort" data-action="sort">
            <option>Featured</option>
            <option>Price low to high</option>
            <option>Popularity</option>
          </select>
        </div>
      </div>
      <div class="grid">${visible.length ? visible.map(productCard).join("") : emptyState("No products in this category")}</div>
    </section>
  `;
}

function searchPage(query) {
  const normalized = query.trim().toLowerCase();
  const visible = normalized
    ? products.filter((product) => product.sensitivity === "public" && `${product.name} ${product.description} ${product.categoryLabel}`.toLowerCase().includes(normalized))
    : products.filter((product) => product.sensitivity === "public");
  return `
    <section class="section">
      <div class="section-head">
        <div>
          <span class="eyebrow">Search results</span>
          <h1>${query ? escapeHtml(query) : "All products"}</h1>
          <p>${visible.length} matching products</p>
        </div>
      </div>
      <div class="grid">${visible.length ? visible.map(productCard).join("") : emptyState("No matching products found")}</div>
    </section>
  `;
}

function productPage(product) {
  return `
    <section class="section product-detail">
      <div class="product-media">
        <img src="${product.image}" alt="${product.name}">
      </div>
      <div class="product-copy">
        <span class="eyebrow">${product.categoryLabel}</span>
        <h1>${product.name}</h1>
        ${product.sensitivity === "sensitive" ? '<div class="sensitive-banner">Sensitive synthetic endpoint: normal shoppers should rarely land here</div>' : ""}
        <p>${product.description}</p>
        <div class="price">${formatPrice(product.price)}</div>
        <div class="product-actions">
          <button class="primary-btn" type="button" data-action="add-to-cart" data-product-id="${product.id}">Add to cart</button>
          <a class="secondary-btn" href="/cart">View cart</a>
        </div>
        <ul class="specs">
          ${Object.entries(product.specs).map(([key, value]) => `<li><span>${key}</span><strong>${value}</strong></li>`).join("")}
        </ul>
      </div>
    </section>
  `;
}

function cartPage() {
  const cart = readCart();
  const lines = cart.map((id) => products.find((product) => product.id === id)).filter(Boolean);
  const total = lines.reduce((sum, product) => sum + product.price, 0);
  return `
    <section class="section">
      <div class="section-head">
        <div>
          <span class="eyebrow">Cart</span>
          <h1>Your cart</h1>
          <p>${lines.length} items in this browser session</p>
        </div>
      </div>
      <div class="cart-layout">
        <div class="cart-list">
          ${lines.length ? lines.map(cartLine).join("") : emptyState("Your cart is empty")}
        </div>
        <aside class="panel">
          <h2>Order summary</h2>
          <p>Total: <strong>${formatPrice(total)}</strong></p>
          <a class="primary-btn" href="/checkout" data-depth="checkout">Checkout</a>
        </aside>
      </div>
    </section>
  `;
}

function cartLine(product) {
  return `
    <article class="cart-line">
      <img src="${product.image}" alt="${product.name}">
      <div>
        <strong>${product.name}</strong>
        <p>${product.categoryLabel}</p>
      </div>
      <span class="price">${formatPrice(product.price)}</span>
    </article>
  `;
}

function loginPage() {
  return `
    <section class="section login-layout">
      <form class="panel" data-action="login-form">
        <span class="eyebrow">Account</span>
        <h1>Login</h1>
        <div class="field">
          <label for="email">Email</label>
          <input id="email" name="email" type="email" autocomplete="email" value="student@example.com">
        </div>
        <div class="field">
          <label for="password">Password</label>
          <input id="password" name="password" type="password" autocomplete="current-password" value="flowshield">
        </div>
        <div class="form-actions">
          <button class="primary-btn" type="submit">Login</button>
          <a class="secondary-btn" href="/cart">Back to cart</a>
        </div>
      </form>
      <aside class="panel">
        <h2>Trust path</h2>
        <p>A legitimate Selenium user can browse, pause, login, add to cart, and carry the capability token returned by the backend</p>
      </aside>
    </section>
  `;
}

function checkoutPage() {
  return `
    <section class="section">
      <div class="panel">
        <span class="eyebrow">Checkout</span>
        <h1>Checkout review</h1>
        <p>This deep route helps distinguish multi-step shopping from shallow scraping</p>
        <div class="form-actions">
          <button class="primary-btn" type="button" data-action="place-order">Place order</button>
          <a class="secondary-btn" href="/">Continue shopping</a>
        </div>
      </div>
    </section>
  `;
}

function priceFeedPage() {
  const feed = products.map((product) => ({ sku: product.id, price: product.price, popularity: product.popularity }));
  return `
    <section class="section">
      <div class="sensitive-banner">Sensitive low-popularity page. Bots that sweep URLs or probe feeds should touch this route more often than shoppers</div>
      <h1>Internal Price Feed</h1>
      <div class="metric-grid">
        <div class="metric"><span>Rows</span><strong>${feed.length}</strong></div>
        <div class="metric"><span>Sensitivity</span><strong>High</strong></div>
        <div class="metric"><span>Popularity</span><strong>1%</strong></div>
      </div>
      <pre class="panel">${escapeHtml(JSON.stringify(feed, null, 2))}</pre>
    </section>
  `;
}

function infoPage(path) {
  const isPrivacy = path === "/privacy";
  return `
    <section class="section">
      <div class="panel">
        <span class="eyebrow">${isPrivacy ? "Privacy" : "Support"}</span>
        <h1>${isPrivacy ? "Privacy Policy" : "Support Center"}</h1>
        <p>${isPrivacy ? "This prototype records synthetic browser telemetry for security research only." : "Support content creates benign non-product page visits for human sessions"}</p>
      </div>
    </section>
  `;
}

function notFoundPage() {
  return `
    <section class="section">
      ${emptyState("This route does not exist")}
    </section>
  `;
}

function emptyState(message) {
  return `<div class="empty-state"><p>${message}</p><a class="secondary-btn" href="/">Return home</a></div>`;
}

function formatPrice(value) {
  if (value === 0) return "Internal";
  return new Intl.NumberFormat("en-SG", { style: "currency", currency: "SGD", maximumFractionDigits: 0 }).format(value);
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;"
  }[char]));
}

function readCart() {
  try {
    return JSON.parse(localStorage.getItem("flowshield_cart") || "[]");
  } catch {
    return [];
  }
}

function writeCart(cart) {
  localStorage.setItem("flowshield_cart", JSON.stringify(cart));
}

// Track user actions on the page.
// These signals help separate real browser behavior from simple scripts.
function instrumentPage() {
  telemetry.pageViews += 1;
  telemetry.pageStartedAt = Date.now();
  sessionStorage.setItem("flowshield_page_views", String(telemetry.pageViews));
  emitTelemetry("page_view", routePayload());

  document.addEventListener("click", (event) => {
    telemetry.clicks += 1;
    telemetry.clickTimestamps.push(Date.now());
    const target = event.target.closest("[data-action], a, button");
    if (!target) return;
    const action = target.dataset.action || (target.tagName === "A" ? "navigate" : "button");
    if (target.getAttribute("href") === "/checkout" || action === "place-order") {
      telemetry.checkoutInitiated = true;
      sessionStorage.setItem("flowshield_checkout_initiated", "true");
    }
    emitTelemetry("interaction", { ...routePayload(), action, href: target.getAttribute("href") || "", productId: target.dataset.productId || "" });
    if (action === "add-to-cart") {
      addToCart(target.dataset.productId);
    }
  });

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.matches("[data-action='login-form']")) {
      event.preventDefault();
      telemetry.loggedIn = true;
      sessionStorage.setItem("flowshield_logged_in", "true");
      emitTelemetry("login_submit", routePayload());
      location.href = "/cart";
    }
  });

  let lastMouse = 0;
  document.addEventListener("mousemove", (event) => {
    const now = Date.now();
    if (now - lastMouse > 150) {
      if (telemetry.lastMousePoint) {
        const dt = now - telemetry.lastMousePoint.time;
        const dx = event.clientX - telemetry.lastMousePoint.x;
        const dy = event.clientY - telemetry.lastMousePoint.y;
        const distance = Math.sqrt((dx * dx) + (dy * dy));
        const speed = dt > 0 ? distance / (dt / 1000) : 0;
        telemetry.mouseDistancePx += distance;
        telemetry.mouseDurationMs += dt;
        telemetry.mouseMaxSpeedPxPerSec = Math.max(telemetry.mouseMaxSpeedPxPerSec, speed);
      }
      telemetry.lastMousePoint = { x: event.clientX, y: event.clientY, time: now };
      lastMouse = now;
      telemetry.mouseMoves += 1;
    }
  }, { passive: true });
}

function addToCart(productId) {
  if (!productId) return;
  const cart = readCart();
  cart.push(productId);
  writeCart(cart);
  emitTelemetry("cart_add", { ...routePayload(), productId });
}

// Build the telemetry object sent to the backend.
// It includes timing, clicks, mouse behavior, resources,
// visited pages/categories, and page metadata.
function routePayload() {
  const sessionDurationMs = Date.now() - telemetry.startedAt;
  const sessionDurationSeconds = Number((sessionDurationMs / 1000).toFixed(3));
  const pageDurationMs = Date.now() - telemetry.pageStartedAt;
  const clickMetrics = getClickMetrics(sessionDurationMs);
  const resourceMetrics = getResourceMetrics(sessionDurationMs);
  const distinctPages = readStoredArray("flowshield_distinct_pages");
  const distinctCategories = readStoredArray("flowshield_distinct_categories");
  const pageType = app.dataset.pageType || "unknown";
  const pageCategory = app.dataset.pageCategory || "unknown";
  const sensitivity = app.dataset.sensitivity || "public";
  const popularity = Number(app.dataset.popularity || "0");
  const depth = Number(app.dataset.depth || "0");
  const cartSize = readCart().length;
  const fingerprint = browserFingerprint();

  return {
    session_id: telemetry.sessionId,
    session_duration_seconds: sessionDurationSeconds,
    request_rate_per_minute: resourceMetrics.observedRequestRatePerMinute,
    total_requests: resourceMetrics.observedRequestCount,
    distinct_pages_visited: distinctPages.length,
    distinct_categories_visited: distinctCategories.length,
    added_to_cart: cartSize > 0,
    logged_in: telemetry.loggedIn,
    checkout_initiated: telemetry.checkoutInitiated,
    is_browser_user_agent: fingerprint.user_agent_category === "browser",
    has_mouse_movement: telemetry.mouseMoves > 0,
    attempted_restricted_access: false,
    forbidden_access_count: 0,
    follows_robots_txt: true,
    path: location.pathname,
    query: location.search,
    page_type: pageType,
    page_category: pageCategory,
    sensitivity,
    popularity,
    depth,
    dwell_time_ms: pageDurationMs,
    page_views: telemetry.pageViews,
    max_depth: telemetry.maxDepth,
    clicks: telemetry.clicks,
    click_frequency_per_minute: clickMetrics.frequencyPerMinute,
    average_click_gap_ms: clickMetrics.averageGapMs,
    mouse_moves: telemetry.mouseMoves,
    mouse_distance_px: Math.round(telemetry.mouseDistancePx),
    mouse_average_speed_px_per_sec: getMouseAverageSpeed(),
    mouse_max_speed_px_per_sec: Math.round(telemetry.mouseMaxSpeedPxPerSec),
    resource_request_count: resourceMetrics.resourceRequestCount,
    resource_types: resourceMetrics.resourceTypes,
    semantic_embedding: semanticVector(pageType, pageCategory, sensitivity, popularity, depth)
  };
}

function getClickMetrics(sessionDurationMs) {
  const durationMinutes = Math.max(sessionDurationMs / 60000, 1 / 60);
  const gaps = telemetry.clickTimestamps
    .slice(1)
    .map((time, index) => time - telemetry.clickTimestamps[index]);
  const averageGapMs = gaps.length
    ? Math.round(gaps.reduce((sum, gap) => sum + gap, 0) / gaps.length)
    : null;
  return {
    frequencyPerMinute: Number((telemetry.clicks / durationMinutes).toFixed(2)),
    averageGapMs
  };
}

function getMouseAverageSpeed() {
  if (!telemetry.mouseDurationMs) return 0;
  return Math.round(telemetry.mouseDistancePx / (telemetry.mouseDurationMs / 1000));
}

function getResourceMetrics(sessionDurationMs) {
  const resources = performance.getEntriesByType ? performance.getEntriesByType("resource") : [];
  const durationMinutes = Math.max(sessionDurationMs / 60000, 1 / 60);
  const resourceTypes = resources.reduce((counts, entry) => {
    const type = entry.initiatorType || "unknown";
    counts[type] = (counts[type] || 0) + 1;
    return counts;
  }, {});
  const observedRequestCount = telemetry.pageViews + resources.length;
  return {
    resourceRequestCount: resources.length,
    observedRequestCount,
    observedRequestRatePerMinute: Number((observedRequestCount / durationMinutes).toFixed(2)),
    resourceTypes
  };
}

function semanticVector(pageType, pageCategory, sensitivity, popularity, depth) {
  const pageTypes = ["home", "category", "search", "product", "cart", "login", "checkout", "content", "sensitive_feed", "missing"];
  const categories = ["home", "electronics", "home-office", "travel", "search", "checkout", "account", "internal", "support", "missing"];
  const pageTypeVector = pageTypes.map((type) => type === pageType ? 1 : 0);
  const categoryVector = categories.map((category) => category === pageCategory ? 1 : 0);
  return [
    ...pageTypeVector,
    ...categoryVector,
    Number((Math.min(popularity, 100) / 100).toFixed(2)),
    sensitivity === "sensitive" ? 1 : 0,
    sensitivity === "account" ? 1 : 0,
    Number((Math.min(depth, 5) / 5).toFixed(2))
  ];
}

// Collect basic browser details.
// This is not a strong identity. It is only a lightweight signal.
function browserFingerprint() {
  const ua = navigator.userAgent;
  const category = /bot|spider|crawler|curl|python|requests|httpclient/i.test(ua)
    ? "script"
    : /HeadlessChrome|Playwright|Selenium/i.test(ua)
      ? "headless_browser"
      : "browser";
  return {
    userAgent: ua,
    user_agent: ua,
    user_agent_category: category,
    language: navigator.language,
    languages: navigator.languages || [],
    platform: navigator.platform,
    viewport: `${window.innerWidth}x${window.innerHeight}`,
    accepts_telemetry: true,
    has_mouse_movement: telemetry.mouseMoves > 0,
    pointer_type: window.matchMedia && window.matchMedia("(pointer: fine)").matches ? "fine" : "coarse_or_none",
    hardware_concurrency: navigator.hardwareConcurrency || null,
    device_memory: navigator.deviceMemory || null
  };
}

// Send telemetry to the backend.
// sendBeacon is preferred because it still works during page unload.
function emitTelemetry(eventType, payload) {
  const body = JSON.stringify({
    browser_session_id: telemetry.sessionId,
    event_type: eventType,
    timestamp: new Date().toISOString(),
    token_present: Boolean(telemetry.token),
    fingerprint: browserFingerprint(),
    ...payload
  });

  const endpoint = "/api/flowshield/telemetry";
  if (navigator.sendBeacon) {
    const blob = new Blob([body], { type: "application/json" });
    navigator.sendBeacon(endpoint, blob);
    return;
  }
  fetch(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(telemetry.token ? { "X-FlowShield-Token": telemetry.token } : {})
    },
    body,
    keepalive: true
  }).catch(() => {});
}

function requestCapabilityToken() {
  fetch("/api/flowshield/session", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(telemetry.token ? { "X-FlowShield-Token": telemetry.token } : {})
    },
    body: JSON.stringify({ session_id: telemetry.sessionId, fingerprint: browserFingerprint() })
  })
    .then((response) => response.ok ? response.json() : null)
    .then((data) => {
      if (data && data.token) {
        telemetry.token = data.token;
        localStorage.setItem("flowshield_capability_token", data.token);
      }
    })
    .catch(() => {});
}
