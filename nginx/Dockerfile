FROM openresty/openresty:1.25.3.1-alpine
# opm requires perl; lua-resty-http is needed for policy engine calls from enforce.lua
RUN apk add --no-cache perl curl && opm get ledgetech/lua-resty-http
