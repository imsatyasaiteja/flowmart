-- enforce.lua — token validation + dual enforcement (cosine worker + DBSCAN labels)
-- Runs synchronously in access phase. Fail-open on Redis errors.

local redis = require("resty.redis")
local cjson = require("cjson.safe")

-- Per-class rate limits (requests per minute) during enforcement
-- Assets (CSS/JS/fonts/images) are excluded — bots don't fetch them, browsers always do
local RATE_LIMITS = { U = 10, P = 60, S = 2 }

local function is_asset(path)
    return path:match("%.css$") or path:match("%.js$") or
           path:match("%.png$") or path:match("%.jpe?g$") or
           path:match("%.gif$") or path:match("%.svg$") or
           path:match("%.ico$") or path:match("%.woff2?$") or
           path:match("%.ttf$") or path:match("%.eot$") or
           path:match("%.map$")
end

local function get_redis()
    local r = redis:new()
    r:set_timeouts(50, 50, 50)
    local ok, err = r:connect("redis", 6379)
    if not ok then return nil, err end
    return r, nil
end

local function djb2(s)
    local hash = 5381
    for i = 1, #s do
        hash = ((hash * 33) + string.byte(s, i)) % 0xFFFFFFFF
    end
    return string.format("%08x", hash)
end

local function call_score(session_id, path, method, ua, ip)
    local http = require("resty.http")
    local httpc = http.new()
    httpc:set_timeouts(200, 200, 500)
    local policy_url = ngx.shared.flowshield:get("policy_url") or "http://policy_engine:8000"
    local body = cjson.encode({
        session_id = session_id,
        path       = path,
        method     = method,
        user_agent = ua,
        client_ip  = ngx.var.remote_addr or "",
        ts_ms      = ngx.now() * 1000,
    })
    local res, err = httpc:request_uri(policy_url .. "/score", {
        method  = "POST",
        headers = { ["Content-Type"] = "application/json" },
        body    = body,
    })
    if not res then
        ngx.log(ngx.WARN, "enforce: /score failed: ", err)
        return nil
    end
    return cjson.decode(res.body)
end

-- ── Main ────────────────────────────────────────────────────────────────────

local session_id = ngx.var.cookie_fs_session
local token_id   = ngx.var.cookie_fs_token
local path       = ngx.var.uri or "/"
local method     = ngx.var.request_method or "GET"
local ua         = ngx.var.http_user_agent or ""
local ip         = ngx.var.remote_addr or "0.0.0.0"

if not session_id or session_id == "" then
    session_id = djb2(ip .. "|" .. ua .. "|" .. tostring(math.floor(ngx.now() / 600)))
end

local r, err = get_redis()
if not r then
    ngx.log(ngx.ERR, "enforce: redis unavailable, failing open: ", err)
    return
end

-- ── Read enforcement signals ─────────────────────────────────────────────────

-- Signal 1: our cosine-similarity worker
local enforcement_mode = r:get("enforcement_mode")
local cosine_enforcing = (enforcement_mode == "true")

-- Signal 2: DBSCAN label from clustering engine
local dbscan_label = r:get(session_id)  -- "suspicious", "untrusted", "privileged", nil

local dbscan_flagged = (dbscan_label == "suspicious" or dbscan_label == "untrusted")

-- Score the request (updates session state in Redis, may set cookies)
local score_result = call_score(session_id, path, method, ua, ip)

-- Set session cookie if new
if score_result and score_result.session_id then
    local sid = score_result.session_id
    if not ngx.var.cookie_fs_session or ngx.var.cookie_fs_session == "" then
        ngx.header["Set-Cookie"] = "fs_session=" .. sid ..
            "; Path=/; HttpOnly; SameSite=Strict; Max-Age=600"
        session_id = sid
    end
    if type(score_result.token) == "string" and score_result.token ~= "" and (not token_id or token_id == "") then
        ngx.header["Set-Cookie"] = "fs_token=" .. score_result.token ..
            "; Path=/; HttpOnly; SameSite=Strict; Max-Age=600"
    end
end

-- Only apply restrictions when at least one system is flagging
if not cosine_enforcing and not dbscan_flagged then
    r:set_keepalive(10000, 100)
    return
end

-- ── Determine client class ────────────────────────────────────────────────────

local client_class = "U"

-- DBSCAN flagged → immediately suspicious regardless of token
if dbscan_flagged then
    client_class = "S"
else
    -- Check cluster membership (cosine worker)
    local active_clusters = r:smembers("correlation:active_clusters")
    if active_clusters and type(active_clusters) == "table" then
        for _, cid in ipairs(active_clusters) do
            local is_member = r:sismember("correlation:cluster:" .. cid .. ":members", session_id)
            if is_member == 1 then
                client_class = "S"
                break
            end
        end
    end

    -- Check token validity for non-suspicious sessions
    if client_class ~= "S" and token_id and token_id ~= "" then
        local token_data = r:hgetall("policy:token:" .. token_id)
        if token_data and type(token_data) == "table" and #token_data > 0 then
            client_class = "P"
        end
    end
end

-- Policy engine may have updated class
if score_result and score_result.class then
    if score_result.class == "S" then client_class = "S" end
end

ngx.req.set_header("X-FlowShield-Class", client_class)
ngx.req.set_header("X-FlowShield-Session", session_id)

-- ── Rate limiting ─────────────────────────────────────────────────────────────

-- Assets never count toward rate limits — every real browser fetches them
if is_asset(path) then
    r:set_keepalive(10000, 100)
    return
end

-- ── Per-IP rate limiting ──────────────────────────────────────────────────────
-- S-class IPs (bot clusters) get a strict cap; others get a loose cap.
-- Runs in Lua (not nginx limit_req) so it stays gated by enforcement_mode.
local ip_key   = "ratelimit:ip:" .. ip
local ip_limit = (client_class == "S") and 10 or 60
local ip_count = r:incr(ip_key)
if ip_count == 1 then r:expire(ip_key, 60) end
if ip_count > ip_limit then
    r:set_keepalive(10000, 100)
    ngx.status = 429
    ngx.header["Retry-After"] = "60"
    ngx.header["X-FlowShield-Class"] = client_class
    ngx.header["Content-Type"] = "text/html; charset=utf-8"
    ngx.say([[<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>429 — Request Throttled | FlowShield</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: #f6f6ef;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    color: #1a1a1a;
  }
  .card {
    background: #fff;
    border-radius: 12px;
    box-shadow: 0 4px 32px rgba(0,0,0,0.10);
    max-width: 520px;
    width: 92%;
    padding: 48px 40px 40px;
    text-align: center;
  }
  .shield { width: 64px; height: 64px; margin: 0 auto 24px; }
  .shield svg { width: 100%; height: 100%; }
  h1 { font-size: 1.6rem; font-weight: 700; margin-bottom: 12px; color: #111; }
  .code { font-size: 0.85rem; font-weight: 600; color: #e05c2a; letter-spacing: 0.05em; margin-bottom: 8px; text-transform: uppercase; }
  p { font-size: 0.97rem; color: #555; line-height: 1.6; margin-bottom: 20px; }
  .meta { background: #f9f9f9; border: 1px solid #e8e8e8; border-radius: 8px; padding: 14px 18px; font-size: 0.82rem; color: #888; text-align: left; margin-bottom: 28px; line-height: 1.8; }
  .meta span { color: #444; font-weight: 500; }
  .btn { display: inline-block; background: #1a1a1a; color: #fff; padding: 12px 32px; border-radius: 6px; font-size: 0.9rem; font-weight: 600; text-decoration: none; cursor: pointer; border: none; transition: background 0.2s; }
  .btn:hover { background: #333; }
  .footer { margin-top: 32px; font-size: 0.75rem; color: #bbb; }
</style>
</head>
<body>
<div class="card">
  <div class="shield">
    <svg viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M32 4L8 14v18c0 13.25 10.4 25.64 24 28.58C45.6 57.64 56 45.25 56 32V14L32 4z" fill="#1a1a1a"/>
      <path d="M22 32l7 7 13-13" stroke="#fff" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>
  </div>
  <div class="code">429 · Too Many Requests (IP limit)</div>
  <h1>Your IP has been temporarily throttled</h1>
  <p>FlowShield detected an unusually high request rate from your IP address. This is an automated protection.</p>
  <div class="meta">
    <div>Session class &nbsp;<span>]] .. client_class .. [[</span></div>
    <div>Retry after &nbsp;&nbsp;&nbsp;<span>60 seconds</span></div>
    <div>Protected by &nbsp;<span>FlowShield / NUS CS5321</span></div>
  </div>
  <button class="btn" onclick="setTimeout(()=>location.reload(),60000);this.textContent='Retrying in 60s…';this.disabled=true;">
    Retry automatically
  </button>
  <div class="footer">Ray ID: ]] .. session_id .. [[</div>
</div>
</body>
</html>]])
    return ngx.exit(429)
end

-- ── Per-session rate limiting ─────────────────────────────────────────────────
local limit = RATE_LIMITS[client_class]
if limit then
    local rl_key = "ratelimit:" .. client_class .. ":" .. session_id
    local count = r:incr(rl_key)
    if count == 1 then r:expire(rl_key, 60) end
    if count > limit then
        r:set_keepalive(10000, 100)
        ngx.status = 429
        ngx.header["Retry-After"] = "60"
        ngx.header["X-FlowShield-Class"] = client_class
        ngx.header["Content-Type"] = "text/html; charset=utf-8"
        ngx.say([[<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>429 — Request Throttled | FlowShield</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: #f6f6ef;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    color: #1a1a1a;
  }
  .card {
    background: #fff;
    border-radius: 12px;
    box-shadow: 0 4px 32px rgba(0,0,0,0.10);
    max-width: 520px;
    width: 92%;
    padding: 48px 40px 40px;
    text-align: center;
  }
  .shield {
    width: 64px;
    height: 64px;
    margin: 0 auto 24px;
  }
  .shield svg { width: 100%; height: 100%; }
  h1 { font-size: 1.6rem; font-weight: 700; margin-bottom: 12px; color: #111; }
  .code { font-size: 0.85rem; font-weight: 600; color: #e05c2a; letter-spacing: 0.05em; margin-bottom: 8px; text-transform: uppercase; }
  p { font-size: 0.97rem; color: #555; line-height: 1.6; margin-bottom: 20px; }
  .meta {
    background: #f9f9f9;
    border: 1px solid #e8e8e8;
    border-radius: 8px;
    padding: 14px 18px;
    font-size: 0.82rem;
    color: #888;
    text-align: left;
    margin-bottom: 28px;
    line-height: 1.8;
  }
  .meta span { color: #444; font-weight: 500; }
  .btn {
    display: inline-block;
    background: #1a1a1a;
    color: #fff;
    padding: 12px 32px;
    border-radius: 6px;
    font-size: 0.9rem;
    font-weight: 600;
    text-decoration: none;
    cursor: pointer;
    border: none;
    transition: background 0.2s;
  }
  .btn:hover { background: #333; }
  .footer { margin-top: 32px; font-size: 0.75rem; color: #bbb; }
  .footer a { color: #bbb; text-decoration: underline; }
</style>
</head>
<body>
<div class="card">
  <div class="shield">
    <svg viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M32 4L8 14v18c0 13.25 10.4 25.64 24 28.58C45.6 57.64 56 45.25 56 32V14L32 4z" fill="#1a1a1a"/>
      <path d="M32 4L8 14v18c0 13.25 10.4 25.64 24 28.58C45.6 57.64 56 45.25 56 32V14L32 4z" fill="url(#sg)" opacity=".18"/>
      <path d="M22 32l7 7 13-13" stroke="#fff" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>
      <defs>
        <linearGradient id="sg" x1="32" y1="4" x2="32" y2="61" gradientUnits="userSpaceOnUse">
          <stop stop-color="#fff"/>
          <stop offset="1" stop-color="#000"/>
        </linearGradient>
      </defs>
    </svg>
  </div>
  <div class="code">429 · Too Many Requests</div>
  <h1>You've been temporarily throttled</h1>
  <p>FlowShield detected an unusual request rate from your session. This is an automated protection — you have not been permanently blocked.</p>
  <div class="meta">
    <div>Session class &nbsp;<span>]] .. client_class .. [[</span></div>
    <div>Retry after &nbsp;&nbsp;&nbsp;<span>60 seconds</span></div>
    <div>Protected by &nbsp;<span>FlowShield / NUS CS5321</span></div>
  </div>
  <button class="btn" onclick="setTimeout(()=>location.reload(),60000);this.textContent='Retrying in 60s…';this.disabled=true;">
    Retry automatically
  </button>
  <div class="footer">
    If you believe this is an error, wait 60 seconds and reload.<br>
    Ray ID: ]] .. session_id .. [[
  </div>
</div>
</body>
</html>]])
        return ngx.exit(429)
    end
end

r:set_keepalive(10000, 100)
