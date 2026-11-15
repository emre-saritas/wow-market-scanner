-- Market Ladder: after XE's full scan (C_AuctionHouse.ReplicateItems) finishes, read the same replicate list, keep
-- every item's buyout ladder and rank flips in-game (Engine.lua). Also saved for the Python scanner:
-- MarketLadderDB[key] = { t, n, items = { [id] = "price:units:listings;..." }, names = { [id] = name } },
-- key = XE's realm-faction key ("EU PvE-Horde"), prices = copper per unit, cheapest first.
-- Your own auctions are left out (you cannot buy them), as XE does. The scan itself is XE's (A.DumpStart): this addon
-- sends no query of its own and never buys or posts. WoW writes the file on /reload, logout or exit.
-- Blackwater history comes from History.lua (written by `python -m wow_market export-history`, read at login).

local MAX_LEVELS, SLICE, ANALYZE_SLICE = 40, 4000, 150
MarketLadderDB = MarketLadderDB or {}
local E = MarketLadderEngine

-- the state the panel reads
local ML = { state = "idle", status = nil, live = nil, result = nil, progress = nil }
MarketLadder = ML

local function Say(msg) print("|cff33ff99MarketLadder|r " .. msg) end

local function Num(v)
    if type(v) ~= "number" then return nil end
    if issecretvalue and issecretvalue(v) then return nil end
    return v
end
local function XE() return _G.XEQoL and _G.XEQoL.Auction end
local function Key()
    local A = XE()
    local ok, k = pcall(A and A.Key or error)
    return ok and type(k) == "string" and k or nil
end
local function Changed() if ML.onChange then pcall(ML.onChange) end end
local function SetState(state, status) ML.state, ML.status = state, status; Changed() end

-- "price:units:listings;..." -> { {p, u, n}, ... }
local function ParseLadder(rec)
    local out = {}
    for p, u, n in string.gmatch(rec, "(%d+):(%d+):(%d+)") do out[#out + 1] = { p = tonumber(p), u = tonumber(u), n = tonumber(n) } end
    return out
end

-- the last saved scan (before this session's first full scan): from MarketLadderDB
local function LoadSaved(key)
    local db = MarketLadderDB[key]
    if type(db) ~= "table" or type(db.items) ~= "table" then return nil end
    local ladders = {}
    for id, rec in pairs(db.items) do if type(rec) == "string" then ladders[id] = ParseLadder(rec) end end
    return { at = db.t, n = db.n, ladders = ladders, names = db.names or {}, saved = true }
end

------------------------------------------------------------------------
-- Reading the full scan's replicate list
------------------------------------------------------------------------
local reading = false

local function Read(key, startedAt)
    local AH = C_AuctionHouse
    local okN, n = pcall(AH.GetNumReplicateItems)
    n = okN and Num(n) or 0
    if n == 0 then SetState("failed", "The full scan list is empty - nothing to analyse. Last results kept."); return end
    reading = true
    local A = XE()
    local me = UnitName("player")
    local agg, names, i, bad = {}, {}, 0, 0
    local prevN = (ML.live and ML.live.n) or (type(MarketLadderDB[key]) == "table" and MarketLadderDB[key].n) or nil
    local function Mine(owner)
        if type(owner) ~= "string" or (issecretvalue and issecretvalue(owner)) then return false end
        local ok, same = pcall(function() return owner == me end)
        return ok and same == true
    end
    local function Save()
        local items, ladders, count = {}, {}, 0
        for id, levels in pairs(agg) do
            local prices = {}
            for p in pairs(levels) do prices[#prices + 1] = p end
            table.sort(prices)
            local parts, lad = {}, {}
            for j = 1, math.min(#prices, MAX_LEVELS) do
                local l = levels[prices[j]]
                parts[j] = prices[j] .. ":" .. l[1] .. ":" .. l[2]
                lad[j] = { p = prices[j], u = l[1], n = l[2] }
            end
            items[id], ladders[id] = table.concat(parts, ";"), lad
            count = count + 1
        end
        MarketLadderDB[key] = { t = startedAt, n = n, items = items, names = names }
        -- incomplete-scan checks: unreadable rows, or far fewer auctions than the last full scan
        local warn
        if bad > n * 0.01 then warn = string.format("full scan incomplete: %d of %d auctions unreadable", bad, n)
        elseif prevN and n < prevN * 0.5 then warn = string.format("full scan may be incomplete: %d auctions vs %d last time", n, prevN) end
        ML.live = { at = startedAt, n = n, ladders = ladders, names = names, warning = warn }
        reading = false
        ML.Analyze()
    end
    local function Slice()
        -- (the house closed mid-read: the list is gone, what was read is partial - not kept)
        if A and not A.open then reading = false; return SetState("failed", "The auction house closed during the read - scan incomplete, last results kept.") end
        local stop = math.min(n, i + SLICE)
        while i < stop do
            local ok, name, _, count, _, _, _, _, _, _, buyout, _, _, _, owner, _, _, itemID = pcall(AH.GetReplicateItemInfo, i)
            count, buyout, itemID = Num(count) or 1, Num(buyout), Num(itemID)
            if not ok or not itemID then bad = bad + 1
            elseif buyout and buyout > 0 and not Mine(owner) then
                -- unit price rounded to copper: a stack's buyout / its count
                local unit = math.floor(buyout / math.max(1, count) + 0.5)
                local levels = agg[itemID]
                if not levels then levels = {}; agg[itemID] = levels end
                local l = levels[unit]
                if not l then l = { 0, 0 }; levels[unit] = l end
                l[1], l[2] = l[1] + count, l[2] + 1
                if not names[itemID] and type(name) == "string" and not (issecretvalue and issecretvalue(name)) then
                    names[itemID] = name
                end
            end
            i = i + 1
        end
        ML.progress = { "Reading the full scan", i, n }
        Changed()
        if i < n then C_Timer.After(0, Slice) else ML.progress = nil; Save() end
    end
    SetState("reading", "Reading the full scan")
    Slice()
end

------------------------------------------------------------------------
-- History (Blackwater, via History.lua) and item facts
------------------------------------------------------------------------
-- -> history table | nil, why (Live-Only)
function ML.History(key)
    local H = rawget(_G, "MarketLadderHistory")
    if type(H) ~= "table" or type(H.items) ~= "table" then return nil, "no Blackwater history file (run export-history, then log in)" end
    if H.key ~= key then return nil, "Blackwater history is for " .. tostring(H.key) .. ", not " .. tostring(key) end
    return H
end

local GetInfo = (C_Item and C_Item.GetItemInfo) or rawget(_G, "GetItemInfo")
-- vendor price, class, subclass, stackable from the client's item cache (nil while not cached)
local function ItemFacts(id)
    if not GetInfo then return nil end
    local ok, name, _, _, _, _, class, subclass, stack, _, _, sell = pcall(GetInfo, id)
    if not ok or not name then return nil end
    return { name = name, class = class, subclass = subclass, stackable = (Num(stack) or 1) > 1, vendor = Num(sell) }
end

local function Tier(id)
    local A = XE()
    if not (A and A.DemandVerdict) then return nil end
    local ok, res = pcall(A.DemandVerdict, id)
    local t = ok and type(res) == "table" and res.tier or nil
    return (t == "fast" or t == "steady" or t == "slow" or t == "glut") and t or nil
end

------------------------------------------------------------------------
-- Analysis: the ladder through the engine, a slice a frame
------------------------------------------------------------------------
local gen = 0
function ML.Analyze()
    local key = Key()
    if not key then return SetState("failed", "XE_Economy is not ready - open the auction house first.") end
    local lad = ML.live or LoadSaved(key)
    if not lad then return SetState("failed", "No full scan yet - press Refresh at the auction house.") end
    ML.live = lad
    gen = gen + 1
    local myGen = gen
    local H, why = ML.History(key)
    local cfg = E.Config(MarketLadderDB.config)
    -- capital: never more than the gold you carry, the reserve kept back
    local money = Num(GetMoney and GetMoney() or nil)
    if money then cfg.budget = math.max(0, math.min(cfg.budget, money - cfg.reserve)) end
    local now = time()
    local ctx = { now = now, ladder_at = lad.at, hist_at = H and H.at or nil, scan_warning = lad.warning }

    -- Full: the items Blackwater has history for. Live-Only: every item on the ladder at or under the per-item cap.
    local items = {}
    if H then
        for id, h in pairs(H.items) do
            items[#items + 1] = { id = id, name = h.nm or lad.names[id], class = h.cl, subclass = h.sc, vendor = h.v,
                stackable = h.st, ladder = lad.ladders[id] or {}, h = h }
        end
    else
        for id, l in pairs(lad.ladders) do
            if #l >= 2 and l[1].p <= cfg.max_per_item then
                local f = ItemFacts(id) or {}
                items[#items + 1] = { id = id, name = lad.names[id] or f.name, class = f.class, subclass = f.subclass,
                    vendor = f.vendor, stackable = f.stackable, ladder = l, tier = Tier(id) }
            end
        end
    end
    local opps, i = {}, 0
    local function Slice()
        if myGen ~= gen then return end
        local stop = math.min(#items, i + ANALYZE_SLICE)
        while i < stop do
            i = i + 1
            local ok, o = pcall(E.Analyze, items[i], cfg, ctx)
            if ok then opps[#opps + 1] = o end
        end
        ML.progress = { "Analysing", i, #items }
        Changed()
        if i < #items then return C_Timer.After(0, Slice) end
        local picked, others, spent = E.Allocate(items, opps, cfg, ctx)
        local counts = { BUY = #picked, WATCH = 0, AVOID = 0 }
        local rej = {}
        for _, o in ipairs(others) do
            counts[o.decision] = counts[o.decision] + 1
            for _, r in ipairs(o.rejections) do rej[r] = (rej[r] or 0) + 1 end
        end
        ML.progress = nil
        ML.result = {
            at = now, mode = H and "Full" or "Live-Only", why = why, ladder_at = lad.at, auctions = lad.n,
            hist_at = H and H.at or nil, hist_items = H and #items or 0, warning = lad.warning, gold = money,
            budget = cfg.budget, spent = spent, analysed = #opps, counts = counts, rejections = rej,
            top = E.Top(picked, others, cfg.top),
        }
        SetState("done", nil)
    end
    SetState("analysing", "Analysing")
    Slice()
end

------------------------------------------------------------------------
-- Refresh: XE's full scan when the house allows it (once per 15 min), else the last scan analysed again
------------------------------------------------------------------------
function ML.Refresh()
    local A = XE()
    if not (A and A.DumpReady and A.DumpStart) then return SetState("failed", "XE_Economy's full scan is not available.") end
    if reading or ML.state == "analysing" then return end
    ML.waitNote = nil
    if not A.open then return SetState("failed", "Open the auction house to refresh.") end
    local ok, why, left = A.DumpReady()
    if ok then
        local started = A.DumpStart()
        if started then return SetState("scanning", "Full scan asked - the auction house answers in about 10 s") end
        return SetState("failed", "The full scan did not start.")
    end
    if why == "busy" then return SetState("scanning", "A full scan is under way - results follow it") end
    if why == "wait" then
        local m = math.ceil((left or 0) / 60)
        ML.waitNote = string.format("The house allows one full scan per 15 min - next in %d min. Showing the last scan again.", m)
        return ML.Analyze()
    end
    SetState("failed", why == "combat" and "Not in combat." or ("Full scan not possible now (" .. tostring(why) .. ")."))
end

------------------------------------------------------------------------
-- XE's hook: every completed full scan (ours or XE's own button) is read and analysed
------------------------------------------------------------------------
local function Hook()
    local A = XE()
    if not (A and A.Key and A.dump) then return Say("XE_Economy not found: ladders are not recorded") end
    local was = A.OnDumpDone
    A.OnDumpDone = function(ok, why, ...)
        if was then was(ok, why, ...) end
        if ok and not reading then
            ML.waitNote = nil
            local key = Key()
            if key then Read(key, A.dump.startTime or time()) end
        elseif not ok then
            SetState("failed", "Full scan failed (" .. tostring(why) .. ") - last results kept.")
        end
    end
end

local ev = CreateFrame("Frame")
ev:RegisterEvent("PLAYER_LOGIN")
ev:SetScript("OnEvent", Hook)
