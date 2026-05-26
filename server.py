from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import queue
import secrets
import sys
import threading
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
TELEMETRY_LOG = LOG_DIR / "telemetry.jsonl"
CLUSTERING_ENGINE_URL = os.getenv("CLUSTERING_ENGINE_URL", "http://127.0.0.1:8000")
# server.py only forwards session summaries and triggers clustering.
# nginx capability enforcement should be added separately in front of this app.
CLUSTERING_UPDATE_PATH = "/update-sessions"
CLUSTERING_ASSIGNMENT_PATH = "/token-assignment"
CLUSTERING_TIMEOUT_SECONDS = float(os.getenv("CLUSTERING_TIMEOUT_SECONDS", "5"))
CLUSTERING_FLUSH_INTERVAL_SECONDS = float(os.getenv("CLUSTERING_FLUSH_INTERVAL_SECONDS", "1"))
CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS = float(os.getenv("CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS", "30"))
CLUSTERING_WARNING_INTERVAL_SECONDS = float(os.getenv("CLUSTERING_WARNING_INTERVAL_SECONDS", "10"))
ADMIN_ACCESS_TOKEN = os.getenv("FLOWMART_ADMIN_TOKEN", "")
# Queue for session updates waiting to be sent to the clustering engine.
CLUSTER_QUEUE = queue.Queue()
# In-memory state used to build one summary per bot session.
BOT_SESSIONS: dict[str, dict] = {}
LAST_CLUSTER_WARNING_AT = 0.0
# Paths listed here are treated as sensitive and should not be served normally.
ROBOTS_DISALLOWED_PATHS = (
    "/admin",
    "/api/internal",
    "/private",
    "/backup",
    "/config",
    "/.git",
)


def clean_request_path(path: str) -> str:
    # Remove query parameters and trailing slashes so paths can be compared safely.
    clean_path = path.split("?", 1)[0]
    return clean_path.rstrip("/") if len(clean_path) > 1 else clean_path


def is_restricted_path(path: str) -> bool:
    # Check whether a request is trying to access a protected area.
    clean_path = clean_request_path(path)
    return any(
        clean_path == restricted or clean_path.startswith(restricted.rstrip("/") + "/")
        for restricted in ROBOTS_DISALLOWED_PATHS
    )


def robots_txt_body() -> str:
    # Build the robots.txt file dynamically from the same protected path list.
    lines = [
        "User-agent: *",
        *(f"Disallow: {path}" for path in ROBOTS_DISALLOWED_PATHS),
        "",
    ]
    return "\n".join(lines)


def has_standard_headers(headers) -> bool:
    # A simple signal for normal browser traffic versus scripted clients.
    user_agent = headers.get("User-Agent", "")
    accept = headers.get("Accept", "")
    return bool(user_agent and accept and "python-urllib" not in user_agent.lower())


def path_category(path: str) -> str:
    # Reduce each request path to a small category for clustering features.
    clean_path = clean_request_path(path)
    if clean_path.startswith("/product/"):
        return "product"
    if clean_path.startswith("/category/"):
        return clean_path.rsplit("/", 1)[-1]
    if is_restricted_path(clean_path):
        return "internal"
    if clean_path in {"/cart", "/checkout"}:
        return "checkout"
    if clean_path == "/login":
        return "account"
    if clean_path == "/search":
        return "search"
    return clean_path.strip("/") or "home"


def session_data_from_browser_telemetry(payload: dict, headers) -> dict | None:
    # Convert the browser telemetry JSON into the exact feature set the clusterer expects.
    required = (
        "session_id",
        "session_duration_seconds",
        "request_rate_per_minute",
        "total_requests",
        "distinct_pages_visited",
        "distinct_categories_visited",
        "added_to_cart",
        "logged_in",
        "checkout_initiated",
        "is_browser_user_agent",
        "has_mouse_movement",
    )
    if not all(field in payload for field in required):
        return None

    return {
        "session_id": str(payload["session_id"]),
        "session_duration_seconds": float(payload["session_duration_seconds"]),
        "request_rate_per_minute": float(payload["request_rate_per_minute"]),
        "total_requests": int(payload["total_requests"]),
        "distinct_pages_visited": int(payload["distinct_pages_visited"]),
        "distinct_categories_visited": int(payload["distinct_categories_visited"]),
        "added_to_cart": bool(payload["added_to_cart"]),
        "logged_in": bool(payload["logged_in"]),
        "checkout_initiated": bool(payload["checkout_initiated"]),
        "is_browser_user_agent": bool(payload["is_browser_user_agent"]),
        "has_mouse_movement": bool(payload["has_mouse_movement"]),
        "has_standard_headers": has_standard_headers(headers),
        "attempted_restricted_access": bool(payload.get("attempted_restricted_access", False)),
        "forbidden_access_count": int(payload.get("forbidden_access_count", 0)),
        "follows_robots_txt": bool(payload.get("follows_robots_txt", True)),
    }


def session_data_from_bot_access(client: str, path: str, payload: dict, headers) -> dict | None:
    # Build a rolling summary for bot-like traffic seen in raw GET requests.
    bot_id = payload.get("botId")
    if not bot_id:
        return None

    now = time.time()
    # Keep one small state object per bot identity so repeated hits can be summarized.
    session = BOT_SESSIONS.setdefault(
        bot_id,
        {
            "first_seen": now,
            "paths": set(),
            "categories": set(),
            "total_requests": 0,
            "added_to_cart": False,
            "logged_in": False,
            "checkout_initiated": False,
            "attempted_restricted_access": False,
            "forbidden_access_count": 0,
            "requested_robots_txt": False,
        },
    )
    clean_path = clean_request_path(path)
    status = int(payload.get("status") or 0)
    session["total_requests"] += 1
    session["paths"].add(clean_path)
    session["categories"].add(path_category(path))
    session["added_to_cart"] = session["added_to_cart"] or clean_path == "/cart"
    session["logged_in"] = session["logged_in"] or clean_path == "/login"
    session["checkout_initiated"] = session["checkout_initiated"] or clean_path == "/checkout"
    session["requested_robots_txt"] = session["requested_robots_txt"] or clean_path == "/robots.txt"
    session["attempted_restricted_access"] = (
        session["attempted_restricted_access"] or is_restricted_path(clean_path) or status in {401, 403}
    )
    if status in {401, 403}:
        session["forbidden_access_count"] += 1

    duration_seconds = max(now - session["first_seen"], 0.001)
    return {
        "session_id": f"bot:{bot_id}:{client}",
        "session_duration_seconds": round(duration_seconds, 3),
        "request_rate_per_minute": round(session["total_requests"] / (duration_seconds / 60), 3),
        "total_requests": session["total_requests"],
        "distinct_pages_visited": len(session["paths"]),
        "distinct_categories_visited": len(session["categories"]),
        "added_to_cart": session["added_to_cart"],
        "logged_in": session["logged_in"],
        "checkout_initiated": session["checkout_initiated"],
        "is_browser_user_agent": False,
        "has_mouse_movement": False,
        "has_standard_headers": has_standard_headers(headers),
        "attempted_restricted_access": session["attempted_restricted_access"],
        "forbidden_access_count": session["forbidden_access_count"],
        "follows_robots_txt": session["requested_robots_txt"] and not session["attempted_restricted_access"],
    }


def enqueue_cluster_update(session_data: dict | None) -> None:
    # Ignore empty records and only queue valid session summaries.
    if session_data:
        CLUSTER_QUEUE.put(session_data)


def post_to_clustering_engine(session_data: dict) -> None:
    # Send one session summary to the clustering engine over HTTP.
    if not CLUSTERING_ENGINE_URL:
        return
    body = json.dumps(session_data).encode("utf-8")
    request = Request(
        CLUSTERING_ENGINE_URL.rstrip("/") + CLUSTERING_UPDATE_PATH,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=CLUSTERING_TIMEOUT_SECONDS) as response:
        response.read()


def trigger_clustering_assignment() -> None:
    # Ask the clustering engine to run DBSCAN on accumulated sessions.
    # Capability-token storage is handled by the clustering engine configuration.
    if not CLUSTERING_ENGINE_URL or CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS <= 0:
        return
    request = Request(
        CLUSTERING_ENGINE_URL.rstrip("/") + CLUSTERING_ASSIGNMENT_PATH,
        data=b"",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=CLUSTERING_TIMEOUT_SECONDS) as response:
        response.read()


def clustering_worker() -> None:
    # Run in the background so clustering updates do not block user requests.
    global LAST_CLUSTER_WARNING_AT
    pending: dict[str, dict] = {}
    next_flush_at = time.monotonic() + CLUSTERING_FLUSH_INTERVAL_SECONDS
    next_assignment_at = time.monotonic() + CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS

    while True:
        timeout = max(0.1, next_flush_at - time.monotonic())
        try:
            session_data = CLUSTER_QUEUE.get(timeout=timeout)
            pending[session_data["session_id"]] = session_data
            CLUSTER_QUEUE.task_done()
        except queue.Empty:
            pass

        if time.monotonic() < next_flush_at or not pending:
            continue

        updates = list(pending.values())
        pending.clear()
        next_flush_at = time.monotonic() + CLUSTERING_FLUSH_INTERVAL_SECONDS

        for session_data in updates:
            try:
                post_to_clustering_engine(session_data)
            except (OSError, URLError, TimeoutError) as exc:
                now = time.monotonic()
                if now - LAST_CLUSTER_WARNING_AT >= CLUSTERING_WARNING_INTERVAL_SECONDS:
                    print(f"Clustering update skipped: {exc}", file=sys.stderr)
                    LAST_CLUSTER_WARNING_AT = now

        if CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS > 0 and time.monotonic() >= next_assignment_at:
            try:
                trigger_clustering_assignment()
            except (OSError, URLError, TimeoutError) as exc:
                now = time.monotonic()
                if now - LAST_CLUSTER_WARNING_AT >= CLUSTERING_WARNING_INTERVAL_SECONDS:
                    print(f"Clustering assignment skipped: {exc}", file=sys.stderr)
                    LAST_CLUSTER_WARNING_AT = now
            finally:
                next_assignment_at = time.monotonic() + CLUSTERING_ASSIGNMENT_INTERVAL_SECONDS


threading.Thread(target=clustering_worker, daemon=True).start()


class FlowMartHandler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "application/javascript",
        ".css": "text/css",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }

    # Handle normal GET requests.
    # Existing files are served directly.
    # Other paths return index.html so the frontend router can render them.
    def do_GET(self):
        original_path = self.path
        token = self.headers.get("X-FlowShield-Token", "")

        # Serve robots.txt from the same list of protected paths used elsewhere.
        if clean_request_path(self.path) == "/robots.txt":
            access_payload = self.access_payload(original_path, "robots", status=200, served_path="/robots.txt")
            self.append_log("access", access_payload, token, path=original_path)
            enqueue_cluster_update(
                session_data_from_bot_access(self.client_address[0], original_path, access_payload, self.headers)
            )
            self.send_text(robots_txt_body(), content_type="text/plain; charset=utf-8")
            return

        # Block direct access to protected paths and record the attempt.
        if is_restricted_path(self.path):
            status = 401 if clean_request_path(self.path).startswith("/admin") else 403
            if status == 401 and ADMIN_ACCESS_TOKEN and self.headers.get("X-FlowMart-Admin-Token") == ADMIN_ACCESS_TOKEN:
                status = 200
            else:
                access_payload = self.access_payload(original_path, "restricted", status=status)
                self.append_log("access", access_payload, token, path=original_path)
                enqueue_cluster_update(
                    session_data_from_bot_access(self.client_address[0], original_path, access_payload, self.headers)
                )
                self.send_json(
                    {
                        "ok": False,
                        "error": "restricted",
                        "message": "This path is intentionally protected for FlowShield reconnaissance tests.",
                    },
                    status=status,
                )
                return

        # Treat unknown API paths as invalid on the storefront server and log them as failed probes.
        if self.path.startswith("/api/"):
            access_payload = self.access_payload(original_path, "api", status=404)
            self.append_log(
                "access",
                access_payload,
                token,
                path=original_path,
            )
            enqueue_cluster_update(
                session_data_from_bot_access(self.client_address[0], original_path, access_payload, self.headers)
            )
            self.send_json({"ok": False, "error": "not_found"}, status=404)
            return

        # If a real file exists, serve it as a static asset.
        clean_path = self.path.split("?", 1)[0].lstrip("/")
        requested = ROOT / clean_path
        if clean_path and requested.exists() and requested.is_file():
            access_payload = self.access_payload(original_path, "asset", status=200, served_path="/" + clean_path)
            self.append_log(
                "access",
                access_payload,
                token,
                path=original_path,
            )
            enqueue_cluster_update(
                session_data_from_bot_access(self.client_address[0], original_path, access_payload, self.headers)
            )
            super().do_GET()
            return

        # Everything else is treated as an app page and routed back to index.html.
        access_payload = self.access_payload(original_path, "page", status=200, served_path="/index.html")
        self.append_log(
            "access",
            access_payload,
            token,
            path=original_path,
        )
        enqueue_cluster_update(
            session_data_from_bot_access(self.client_address[0], original_path, access_payload, self.headers)
        )
        self.path = "/index.html"
        super().do_GET()

    # Handle the two simple API endpoints used by the prototype.
    # One returns a demo browser token; the other receives browser telemetry.
    # These are not nginx capability decisions yet.
    def do_POST(self):
        # The session endpoint returns a lightweight token for the browser to store.
        if self.path.startswith("/api/flowshield/session"):
            payload = self.read_json_body()
            token = self.headers.get("X-FlowShield-Token") or f"dev-{secrets.token_urlsafe(24)}"
            self.append_log("session", payload, token)
            self.send_json({"token": token, "ttlSeconds": 600, "class": "P-dev"})
            return

        # The telemetry endpoint forwards a full session summary to clustering.
        if self.path.startswith("/api/flowshield/telemetry"):
            payload = self.read_json_body()
            token = self.headers.get("X-FlowShield-Token", "")
            self.append_log("telemetry", payload, token)
            enqueue_cluster_update(session_data_from_browser_telemetry(payload, self.headers))
            self.send_json({"ok": True})
            return

        self.send_json({"ok": False, "error": "not_found"}, status=404)

    def read_json_body(self):
        # Read the request body once and decode it as JSON if possible.
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {"raw": raw.decode("utf-8", errors="replace")}

    # Build the payload for a raw GET request.
    # This lets script bot hits appear in telemetry.jsonl too.
    def access_payload(self, original_path, route_kind, status, served_path=None):
        # Keep the payload small and readable so logs are easy to inspect later.
        return {
            "method": "GET",
            "originalPath": original_path,
            "servedPath": served_path or original_path.split("?", 1)[0],
            "routeKind": route_kind,
            "status": status,
            "restrictedPath": is_restricted_path(original_path),
            "forbiddenAccess": status in {401, 403},
            "robotsTxtRequested": clean_request_path(original_path) == "/robots.txt",
            "accept": self.headers.get("Accept", ""),
            "referer": self.headers.get("Referer", ""),
            "botId": self.headers.get("X-FlowShield-Bot-Id", ""),
        }

    # Append one JSON line to logs/telemetry.jsonl.
    # Both browser telemetry and raw bot GET requests use this.
    def append_log(self, event_type, payload, token="", path=None):
        # Store every event as a single JSON line for easy replay and debugging.
        LOG_DIR.mkdir(exist_ok=True)
        record = {
            "serverTime": time.time(),
            "eventType": event_type,
            "client": self.client_address[0],
            "path": path or self.path,
            "userAgent": self.headers.get("User-Agent", ""),
            "tokenPresent": bool(token),
            "payload": payload,
        }
        with TELEMETRY_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")

    def send_json(self, payload, status=200):
        # Send a JSON response back to the client.
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, payload, status=200, content_type="text/plain"):
        # Send a plain-text response, used for robots.txt.
        body = payload.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

# Start the local development server on the selected port.
def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    server = ThreadingHTTPServer(("127.0.0.1", port), FlowMartHandler)
    print(f"FlowMart serving at http://127.0.0.1:{port}")
    print("Telemetry log:", TELEMETRY_LOG)
    server.serve_forever()


if __name__ == "__main__":
    main()
