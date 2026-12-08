-- pmpanel website firewall engine (access phase).
-- Licensed under the Apache License 2.0. See LICENSE and NOTICE.
--
-- The policy is compiled by web/utils/waf/policy.py into RUN/active.json.
-- A per-worker timer reloads it when RUN/active.ver changes, so rule edits
-- take effect without reloading OpenResty.
local cjson = require "cjson.safe"
local ffi = require "ffi"
local bit = require "bit"
local limit_req = require "resty.limit.req"

local RUN = "__PM_WAF_RUN__"
local EVENTS = "__PM_WAF_EVENTS__"
local M = {}

pcall(ffi.cdef, "int inet_pton(int af, const char *src, void *dst);")

local dict_cc = ngx.shared.pm_waf_cc
local dict_ban = ngx.shared.pm_waf_ban
local dict_stat = ngx.shared.pm_waf_stat

local policy, geo, ver = nil, nil, nil
local lengths = {white = {}, black = {}}
local buffer, buffered = {}, 0

local function read(path)
    local f = io.open(path, "r")
    if not f then return nil end
    local data = f:read("*a")
    f:close()
    return data
end

local function prefix_lengths(nets)
    local out = {["4"] = {}, ["6"] = {}}
    for fam, groups in pairs(nets or {}) do
        if out[fam] then
            for len, _ in pairs(groups) do table.insert(out[fam], tonumber(len)) end
            table.sort(out[fam], function(a, b) return a > b end)
        end
    end
    return out
end

function M.load()
    local v = read(RUN .. "/active.ver")
    if v and v == ver and policy then return true end
    local data = read(RUN .. "/active.json")
    if not data then policy = nil; ver = v; return false end
    local p, err = cjson.decode(data)
    if not p then
        ngx.log(ngx.ERR, "pm_waf: invalid policy: ", err)
        return false
    end
    local g = nil
    if p.region and next(p.region) then
        g = cjson.decode(read(RUN .. "/geo.json") or "")
    end
    policy, geo, ver = p, g, v
    lengths.white = prefix_lengths(p.white)
    lengths.black = prefix_lengths(p.black)
    return true
end

local function packed(ip)
    local bytes = ffi.new("uint8_t[16]")
    if ffi.C.inet_pton(2, ip, bytes) == 1 then return bytes, "4", 4 end
    if ffi.C.inet_pton(10, ip, bytes) == 1 then
        if ip:find("^::[fF][fF][fF][fF]:%d") then
            local v4 = ffi.new("uint8_t[16]")
            ffi.copy(v4, bytes + 12, 4)
            return v4, "4", 4
        end
        return bytes, "6", 16
    end
end

local function masked_hex(bytes, n, len)
    local parts = {}
    for i = 0, n - 1 do
        local b = bytes[i]
        local left = len - i * 8
        if left <= 0 then
            b = 0
        elseif left < 8 then
            b = bit.band(b, bit.band(bit.lshift(0xFF, 8 - left), 0xFF))
        end
        parts[i + 1] = string.format("%02x", b)
    end
    return table.concat(parts)
end

local function net_lookup(nets, lens, bytes, fam, n)
    if not bytes or not nets or not nets[fam] then return nil end
    for _, len in ipairs(lens[fam] or {}) do
        local group = nets[fam][tostring(len)]
        local hit = group and group[masked_hex(bytes, n, len)]
        if hit then return hit end
    end
end

local function geo_lookup(bytes, fam, n)
    if not geo or not bytes then return nil end
    local ranges = geo[fam]
    if not ranges or #ranges == 0 then return nil end
    local key = masked_hex(bytes, n, n * 8)
    local lo, hi = 1, #ranges
    while lo <= hi do
        local mid = math.floor((lo + hi) / 2)
        local r = ranges[mid]
        if key < r[1] then hi = mid - 1
        elseif key > r[2] then lo = mid + 1
        else return r[3] end
    end
end

local function today()
    return ngx.today()
end

local function count(name)
    dict_stat:incr(today() .. ":" .. name, 1, 0, 3 * 86400)
    if name == "block" then
        -- per-minute block counter (every blocked request, unlike the sampled event log): attack-peak alerts
        dict_stat:incr("m:" .. math.floor(ngx.time() / 60), 1, 0, 1800)
    end
end

local function record(ev)
    local day = today()
    local n = dict_stat:incr(day .. ":events", 1, 0, 3 * 86400)
    if n and n > (policy.event_limit or 20000) then return end
    local line = cjson.encode(ev)
    if line then
        buffered = buffered + 1
        buffer[buffered] = line
        if buffered >= 200 then M.flush() end
    end
end

function M.flush()
    if buffered == 0 then return end
    local lines = table.concat(buffer, "\n", 1, buffered) .. "\n"
    buffer, buffered = {}, 0
    local f, err = io.open(EVENTS .. "/" .. today() .. ".jsonl", "a")
    if not f then
        ngx.log(ngx.ERR, "pm_waf: event log unavailable: ", err)
        return
    end
    f:write(lines)
    f:close()
end

local function write_stats()
    local out, minutes = {}, {}
    for _, key in ipairs(dict_stat:get_keys(0)) do
        local day, name = key:match("^(%d+%-%d+%-%d+):(%a+)$")
        if day then
            out[day] = out[day] or {}
            out[day][name] = dict_stat:get(key)
        else
            local minute = key:match("^m:(%d+)$")
            if minute then minutes[minute] = dict_stat:get(key) end
        end
    end
    out.minutes = minutes
    local data = cjson.encode(out)
    if not data then return end
    local tmp = EVENTS .. "/.stats.tmp"
    local f = io.open(tmp, "w")
    if not f then return end
    f:write(data)
    f:close()
    os.rename(tmp, EVENTS .. "/stats.json")
end

local started = false

function M.init_worker()
    if started then return end
    started = true
    local ok, err = pcall(M.load)
    if not ok then ngx.log(ngx.ERR, "pm_waf: load failed: ", err) end
    ngx.timer.every(2, function(premature)
        if premature then M.flush(); return end
        local ok2, err2 = pcall(M.load)
        if not ok2 then ngx.log(ngx.ERR, "pm_waf: reload failed: ", err2) end
    end)
    ngx.timer.every(1, function(premature)
        local ok2, err2 = pcall(M.flush)
        if not ok2 then ngx.log(ngx.ERR, "pm_waf: flush failed: ", err2) end
    end)
    -- any worker may write the statistics; a short lock keeps it to one per 5 s
    ngx.timer.every(5, function(premature)
        if not premature and dict_stat:add("stats_lock", 1, 4) then pcall(write_stats) end
    end)
end

local function re_find(subject, pattern)
    if type(subject) ~= "string" or subject == "" then return nil end
    local from, to, err = ngx.re.find(subject, pattern, "ijo")
    if err then
        ngx.log(ngx.ERR, "pm_waf: bad pattern ", pattern, ": ", err)
        return nil
    end
    if from then return subject:sub(from, math.min(to, from + 127)) end
end

local function any_match(list, subject)
    for _, p in ipairs(list or {}) do
        if re_find(subject, p) then return true end
    end
    return false
end

-- Request context and the event/hit helpers ------------------------------

local TARGETS = {
    url = {"uri"}, args = {"args"}, ua = {"ua"}, referer = {"referer"},
    sqli = {"uri", "args"}, xss = {"uri", "args"}, trojan = {"path", "args"},
    upload = {"upload"}, scan = {"path"}, bot = {"ua"},
}
local ORDER = {"ua", "bot", "referer", "scan", "url", "trojan", "sqli", "xss", "args", "upload"}

local function arg_values(tbl, out)
    if not tbl then return end
    for k, v in pairs(tbl) do
        if #out >= 200 then return end
        if type(v) == "table" then
            for _, item in ipairs(v) do
                if type(item) == "string" then out[#out + 1] = item:sub(1, 8192) end
            end
        elseif type(v) == "string" then
            out[#out + 1] = v:sub(1, 8192)
        end
        if type(k) == "string" and #k > 0 then out[#out + 1] = k:sub(1, 512) end
    end
end

local function body_data(limit)
    ngx.req.read_body()
    local data = ngx.req.get_body_data()
    if data then return data:sub(1, limit) end
    local file = ngx.req.get_body_file()
    if file then
        local f = io.open(file, "rb")
        if f then
            data = f:read(limit)
            f:close()
            return data
        end
    end
end

local function gather(ctx, sp, name)
    if ctx[name] ~= nil then return ctx[name] end
    local value
    if name == "args" then
        value = {}
        local args = ngx.req.get_uri_args(100)
        arg_values(args, value)
        if sp.body and ctx.method == "POST" then
            local ctype = (ngx.var.http_content_type or ""):lower()
            local len = tonumber(ngx.var.http_content_length or "") or 0
            if len > 0 and len <= 65536 and ctype:find("application/x-www-form-urlencoded", 1, true) then
                ngx.req.read_body()
                arg_values(ngx.req.get_post_args(100), value)
            end
        end
    elseif name == "upload" then
        value = {}
        local ctype = (ngx.var.http_content_type or ""):lower()
        local len = tonumber(ngx.var.http_content_length or "") or 0
        if sp.body and ctype:find("multipart/form-data", 1, true) and len > 0 and len <= 64 * 1024 * 1024 then
            local data = body_data(1048576)
            if data then
                local it = ngx.re.gmatch(data, [[filename\*?="?([^"\r\n;]{1,255})]], "ijo")
                while it do
                    local m = it()
                    if not m then break end
                    local fname = m[1]:gsub("^.*[/\\]", "")
                    value[#value + 1] = fname
                    if #value >= 50 then break end
                end
            end
        end
    end
    ctx[name] = value
    return value
end

local function subjects(ctx, sp, target)
    if target == "args" or target == "upload" then return gather(ctx, sp, target) end
    return {ctx[target]}
end

local function hit(ctx, sp, rtype, id, mode, matched, level, extra)
    local block = mode == "block" and sp.mode ~= "observe"
    count(block and "block" or "log")
    local throttle = extra and extra.throttle
    if not throttle or dict_cc:add("ev:" .. throttle, 1, 60) then
        record({
            time = ngx.time(), site = ctx.site, ip = ctx.ip, method = ctx.method,
            uri = ctx.raw_uri:sub(1, 512), rule_id = id or "", rule_type = rtype,
            action = (extra and extra.action) or (block and "block" or "log"), level = level or "medium",
            ua = (ctx.ua or ""):sub(1, 256), referer = (ctx.referer or ""):sub(1, 256),
            country = ctx.country or "", matched = tostring(matched or ""):sub(1, 128),
        })
    end
    if block then return (extra and extra.status) or policy.status or 403 end
end

local function banned(ip)
    local value = dict_ban:get(ip)
    if not value then return false end
    local epoch, ts = value:match("^(%d+):(%d+)$")
    if tonumber(epoch) ~= (policy.ban_epoch or 0) then return false end
    local un = policy.unban and policy.unban[ip]
    if un and un >= tonumber(ts) then return false end
    return true
end

local function check()
    if not policy or not policy.on or ngx.is_subrequest then return nil end
    local site = ngx.var.server_name or ""
    local sp = policy.sites[site]
    if not sp and policy.alias then
        -- subdirectory bindings have their own server block: use the parent site's policy
        local parent = policy.alias[site]
        if parent then
            site = parent
            sp = policy.sites[parent]
        end
    end
    if not sp then return nil end
    count("req")
    local ip = ngx.var.remote_addr or ""
    local bytes, fam, n = packed(ip)
    local raw = ngx.var.request_uri or "/"
    local ctx = {
        site = site, ip = ip, method = ngx.req.get_method(), raw_uri = raw,
        uri = ngx.unescape_uri(raw), path = ngx.var.uri or "/",
        ua = ngx.var.http_user_agent or "", referer = ngx.var.http_referer or "",
    }

    if net_lookup(policy.white, lengths.white, bytes, fam, n) then return nil end

    if sp.mode ~= "observe" and banned(ip) then
        count("block")
        return 429
    end

    local black = net_lookup(policy.black, lengths.black, bytes, fam, n)
    if black and (black[3] == 0 or black[3] > ngx.time()) then
        local s = hit(ctx, sp, "ip_black", black[1], black[2], ip, "high", {throttle = "b:" .. ip})
        if s then return s end
    end

    if geo then
        local cc = geo_lookup(bytes, fam, n)
        ctx.country = cc
        local rule = cc and policy.region[cc]
        if rule then
            local s = hit(ctx, sp, "region", rule[1], rule[2], cc, "medium", {throttle = "r:" .. ip})
            if s then return s end
        end
    end

    if sp.empty_ua and ctx.ua == "" then
        local s = hit(ctx, sp, "ua", "strict_empty_ua", "block", "(empty)", "low")
        if s then return s end
    end
    if sp.methods then
        local m = ctx.method
        if m ~= "GET" and m ~= "POST" and m ~= "HEAD" and m ~= "OPTIONS" and m ~= "PUT"
                and m ~= "DELETE" and m ~= "PATCH" then
            local s = hit(ctx, sp, "url", "strict_method", "block", m, "low")
            if s then return s end
        end
    end

    if any_match(sp.exempt, ctx.path) then return nil end
    local static = policy.static ~= "" and re_find(ctx.path, policy.static)

    -- CC: requests per window per site and IP; over the limit bans the IP
    if sp.cc and bytes and not static and not any_match(policy.cc_exempt, ctx.path) then
        -- an unban (single IP or all) starts a fresh count
        local key = "c:" .. site .. ":" .. ip .. ":" .. (policy.ban_epoch or 0) .. ":" .. ((policy.unban or {})[ip] or 0)
        local total = dict_cc:incr(key, 1, 0, sp.cc.window)
        if total and total > sp.cc.limit then
            local observe = sp.mode == "observe"
            local action = sp.cc.ban == 0 and "block" or "ban"
            if action == "ban" and not observe then
                dict_ban:set(ip, (policy.ban_epoch or 0) .. ":" .. ngx.time(), sp.cc.ban)
                dict_cc:delete(key)  -- counting restarts when the ban ends
            end
            local s = hit(ctx, sp, "cc", "cc", "block", tostring(sp.cc.ban), "high",
                {status = 429, action = observe and "log" or action, throttle = "cc:" .. ip})
            if s then return s end
        end
    end

    if sp.rate and bytes and not static then
        local lim = limit_req.new("pm_waf_limit", sp.rate.rate, sp.rate.burst)
        local delay, err = lim:incoming("g:" .. site .. ":" .. ip, true)
        if not delay and err == "rejected" then
            local s = hit(ctx, sp, "rate", "rate", "block", sp.rate.rate .. "r/s", "medium",
                {status = 429, throttle = "rt:" .. ip})
            if s then return s end
        end
    end

    if sp.freq and bytes then
        for _, r in ipairs(policy.freq or {}) do
            if re_find(ctx.path, r.p) then
                local lim = limit_req.new("pm_waf_limit", r.rate, r.burst)
                local delay, err = lim:incoming("f:" .. r.id .. ":" .. ip, true)
                if not delay and err == "rejected" then
                    local s = hit(ctx, sp, "freq", r.id, r.m, ctx.path, "medium",
                        {status = 429, throttle = "f:" .. r.id .. ":" .. ip})
                    if s then return s end
                end
            end
        end
    end

    if static then return nil end
    local rules = policy.rules or {}
    for _, rtype in ipairs(ORDER) do
        local list = rules[rtype]
        if list then
            for _, target in ipairs(TARGETS[rtype]) do
                for _, subject in ipairs(subjects(ctx, sp, target)) do
                    for _, r in ipairs(list) do
                        local matched = re_find(subject, r.p)
                        if matched then
                            local s = hit(ctx, sp, rtype, r.id, r.m, matched, r.lv)
                            if s then return s end
                        end
                    end
                end
            end
        end
    end
end

function M.check()
    -- another plugin's init_worker fragment may have failed before ours ran
    if not started then
        local ok, err = pcall(M.init_worker)
        if not ok then ngx.log(ngx.ERR, "pm_waf: late init failed: ", err) end
    end
    if not policy then
        local ok = pcall(M.load)
        if not ok then return nil end
    end
    local ok, status = pcall(check)
    if not ok then
        ngx.log(ngx.ERR, "pm_waf: inspection failed: ", status)
        return nil
    end
    return status
end

return M
