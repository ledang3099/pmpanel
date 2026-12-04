-- OP WAF policy engine. Values are inspected in memory and never written to audit logs.
local json = require "cjson.safe"
local ffi = require "ffi"
local bit = require "bit"
local limit = require "resty.limit.req"
local root = "__OP_WAF_RUNTIME__"
ffi.cdef[[
    int inet_pton(int af, const char *src, void *dst);
    int libinjection_sqli(const char *, size_t, char *);
    int libinjection_xss(const char *, size_t);
]]
local lib = ffi.load(root .. "/libinjection.so")
local M = {}

local file = assert(io.open(root .. "/active.json", "r"))
local config = assert(json.decode(file:read("*a")))
file:close()
local sites = config.sites
local inspection_cap = 65536

local function packed(ip)
    local bytes = ffi.new("uint8_t[16]")
    if ffi.C.inet_pton(2, ip, bytes) == 1 then return bytes, 4 end
    if ffi.C.inet_pton(10, ip, bytes) == 1 then
        -- Compare IPv4-mapped IPv6 addresses as IPv4.
        if ip:find("^::ffff:") then
            local mapped = ffi.new("uint8_t[4]")
            ffi.copy(mapped, bytes + 12, 4)
            return mapped, 4
        end
        return bytes, 6
    end
end

local function networks_match(networks, ip, family)
    if not ip then return false end
    for _, entry in ipairs(networks) do
        if entry.family == family then
            local whole = math.floor(entry.prefix / 8)
            local tail = entry.prefix % 8
            local matches = true
            for i = 0, whole - 1 do
                if ip[i] ~= tonumber(entry.address:sub(i * 2 + 1, i * 2 + 2), 16) then
                    matches = false
                    break
                end
            end
            if matches then
                if tail == 0 then return true end
                local octet = tonumber(entry.address:sub(whole * 2 + 1, whole * 2 + 2), 16)
                local shift = 8 - tail
                if bit.rshift(octet, shift) == bit.rshift(ip[whole], shift) then return true end
            end
        end
    end
    return false
end

local function audit(site, ip, path, method, rule, action, field)
    -- Bound disk activity and file size even when every request matches.
    local day = ngx.today()
    local count = ngx.shared.opwaf_audit:incr("events:" .. day, 1, 0, 172800)
    if not count or count > 20000 then return end
    local row = json.encode({time = ngx.time(), site = site, ip = ip, path = path:sub(1, 350),
        method = method, rule = rule, action = action, field = field and field:sub(1, 100) or ""})
    if not row then return end
    local log = io.open(root .. "/events/" .. day .. ".jsonl", "a")
    if log then
        log:write(row .. "\n")
        log:close()
    else
        ngx.log(ngx.ERR, "OP WAF: audit log unavailable")
    end
end

local function exempt(policy, path, rule, field)
    for _, item in ipairs(policy.exceptions) do
        if item.path == path and item.rule == rule and (item.field == "" or item.field == field) then
            return true
        end
    end
    return false
end

local function scan(policy, path, field, value)
    if type(value) ~= "string" or #value == 0 then return nil end
    if #value > 8192 then return "inspection_limit" end
    if policy.sqli and not exempt(policy, path, "sqli", field) then
        local fingerprint = ffi.new("char[8]")
        local result = lib.libinjection_sqli(value, #value, fingerprint)
        if result == 1 then return "sqli" end
        if result < 0 then return "inspection_error" end
    end
    if policy.xss and not exempt(policy, path, "xss", field) then
        local result = lib.libinjection_xss(value, #value)
        if result == 1 then return "xss" end
        if result < 0 then return "inspection_error" end
    end
end

function M.check()
    local site = ngx.var.server_name or ""
    local policy = sites[site]
    if not policy or policy.mode == "off" or ngx.is_subrequest then return nil end
    local path, method = ngx.var.uri or "/", ngx.req.get_method()
    local ip = ngx.var.remote_addr or ""
    local address, family = packed(ip)
    if networks_match(policy.allow, address, family) then return nil end

    local reported = {}
    local function match(rule, code, field)
        if exempt(policy, path, rule, field) then return nil end
        local block = policy.mode == "block" and code ~= nil
        local key = rule .. "\0" .. (field or "")
        if not reported[key] then
            audit(site, ip, path, method, rule, block and "block" or "observe", field)
            reported[key] = true
        end
        return block and code or nil
    end

    local status
    if networks_match(policy.deny, address, family) then
        status = match("ip_deny", 403)
        if status then return status end
    end
    if #policy.methods > 0 then
        local allowed = false
        for _, name in ipairs(policy.methods) do
            if method == name then allowed = true; break end
        end
        if not allowed then
            status = match("method", 403)
            if status then return status end
        end
    end
    if policy.rate > 0 and address and not exempt(policy, path, "rate") then
        local limiter = limit.new("opwaf_rate", policy.rate, policy.burst)
        local key = site .. "\0" .. policy.mode .. "\0" .. tostring(policy.rate) .. ":" .. tostring(policy.burst) .. "\0" .. ip
        local delay, err = limiter:incoming(key, true)
        if not delay then
            status = match(err == "rejected" and "rate" or "rate_unavailable", err == "rejected" and 429 or nil)
            if status then return status end
        end
    end

    local length = tonumber(ngx.var.http_content_length or "")
    if policy.body_limit > 0 and length and length > policy.body_limit then
        status = match("body_size", 413)
        if status then return status end
    end
    if not policy.sqli and not policy.xss then return nil end

    local inspected = 0
    local function check_values(args)
        if not args then return nil end
        for field, item in pairs(args) do
            local values = type(item) == "table" and item or {item}
            for _, value in ipairs(values) do
                inspected = inspected + 1
                if inspected > 256 then return match("inspection_limit") end
                local rule = scan(policy, path, field, value)
                if rule then
                    local code = policy.content_block and (rule == "sqli" or rule == "xss") and 403 or nil
                    local blocked = match(rule, code, field)
                    if blocked then return blocked end
                end
            end
        end
    end

    if #(ngx.var.args or "") <= inspection_cap then
        local args, err = ngx.req.get_uri_args(128)
        if err == "truncated" then match("inspection_limit") end
        status = check_values(args)
        if status then return status end
    else
        match("inspection_limit")
    end

    if policy.inspect_body and (length or ngx.var.http_transfer_encoding) then
        local content_type = (ngx.var.http_content_type or ""):lower():match("^%s*([^;%s]+)")
        if not length or length > inspection_cap then return match("inspection_limit") end
        if length > 0 and content_type == "application/x-www-form-urlencoded" then
            ngx.req.read_body()
            local args, err = ngx.req.get_post_args(128)
            if err then match("inspection_limit") end
            return check_values(args)
        end
    end
end

return M
