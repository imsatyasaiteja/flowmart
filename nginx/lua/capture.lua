-- capture.lua — async request capture → Redis stream
-- Fire-and-forget. A failed XADD must never block or delay the request.

local function is_asset(path)
    return path:match("%.css$") or path:match("%.js$") or
           path:match("%.png$") or path:match("%.jpg$") or path:match("%.jpeg$") or
           path:match("%.gif$") or path:match("%.svg$") or path:match("%.ico$") or
           path:match("%.woff2?$") or path:match("%.ttf$") or path:match("%.eot$") or
           path:match("%.map$")
end

local function djb2(s)
    local hash = 5381
    for i = 1, #s do
        hash = ((hash * 33) + string.byte(s, i)) % 0xFFFFFFFF
    end
    return string.format("%08x", hash)
end

local session_id = ngx.var.cookie_fs_session
local ip         = ngx.var.remote_addr or "0.0.0.0"
local ua         = ngx.var.http_user_agent or ""
local path       = ngx.var.uri or "/"
local method     = ngx.var.request_method or "GET"
local ts_ms      = string.format("%.0f", ngx.now() * 1000)

if not session_id or session_id == "" then
    -- Synthesise a stable temporary ID from IP + UA + 10-minute bucket
    session_id = djb2(ip .. "|" .. ua .. "|" .. tostring(math.floor(ngx.now() / 600)))
end

local ua_hash    = djb2(ua)
local asset_flag = is_asset(path) and "1" or "0"

local capture_data = {
    session_id = session_id,
    client_ip  = ip,
    ts_ms      = ts_ms,
    method     = method,
    path       = path,
    ua_hash    = ua_hash,
    is_asset   = asset_flag,
}

ngx.timer.at(0, function(premature, data)
    if premature then return end
    local redis = require("resty.redis")
    local r = redis:new()
    r:set_timeouts(100, 100, 100)
    local ok, err = r:connect("redis", 6379)
    if not ok then
        ngx.log(ngx.WARN, "capture: redis connect failed: ", err)
        return
    end
    r:xadd("capture_stream", "MAXLEN", "~", "100000", "*",
        "session_id", data.session_id,
        "client_ip",  data.client_ip,
        "ts_ms",      data.ts_ms,
        "method",     data.method,
        "path",       data.path,
        "ua_hash",    data.ua_hash,
        "is_asset",   data.is_asset
    )
    r:incr("diag:counter:requests_total")
    r:set_keepalive(10000, 100)
end, capture_data)
