-- Market Ladder: after XE's full scan (C_AuctionHouse.ReplicateItems) finishes, read the same replicate list, keep
-- every item's buyout ladder and rank flips in-game (Engine.lua). Also saved for the Python scanner:
-- MarketLadderDB[key] = { t, n, items = { [id] = "price:units:listings;..." }, names = { [id] = name } },
-- key = XE's realm-faction key ("EU PvE-Horde"), prices = copper per unit, cheapest first.
-- Per item only the MAX_LEVELS cheapest prices are kept (the engine's pick_target is quadratic in levels and the file
-- would grow several-fold); cut[id] = the first price not kept, so competition past it is known to be incomplete.
-- Your own auctions are left out of items (you cannot buy them), as XE does, and kept in own[id] (they still compete
-- with what you post); nown[id] = auctions whose seller could not be read (counted as other sellers). The scan itself is XE's (A.DumpStart): this addon
-- sends no query of its own and never buys or posts. WoW writes the file on /reload, logout or exit.
-- A row's click checks that item live (ML.Check: the house's search, as XE Buy's click does): its ladder is replaced in
-- memory with a newer stamp and that item is analysed again (ML.AnalyzeOne). Not saved: the file keeps whole full scans only.
-- Blackwater history comes from History.lua (written by `python -m wow_market export-history`, read at login).

local MAX_LEVELS, SLICE, ANALYZE_SLICE = 40, 4000, 50  -- 50 items ~7 ms a frame (V1.3 tries ~3x more plans)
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
    local own  -- nil: saved before own listings were tracked
    if type(db.own) == "table" then
        own = {}
        for id, rec in pairs(db.own) do if type(rec) == "string" then own[id] = ParseLadder(rec) end end
    end
    local cut = db.cut
    if not cut then  -- saved before cuts were kept: a full ladder may hide levels above its last price
        cut = {}
        for id, l in pairs(ladders) do if #l >= MAX_LEVELS then cut[id] = l[#l].p + 1 end end
    end
    return { at = db.t, n = db.n, ladders = ladders, names = db.names or {}, own = own, cut = cut,
        nown = db.nown or {}, saved = true }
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
    local agg, mine, nown, names, i, bad = {}, {}, {}, {}, 0, 0
    local prevN = (ML.live and ML.live.n) or (type(MarketLadderDB[key]) == "table" and MarketLadderDB[key].n) or nil
    -- true / false, nil when the seller cannot be read
    local function Mine(owner)
        if type(owner) ~= "string" or (issecretvalue and issecretvalue(owner)) then return nil end
        local ok, same = pcall(function() return owner == me end)
        if not ok then return nil end
        return same == true
    end
    -- { [price] = {units, auctions} } -> "p:u:n;...", { {p, u, n}, ... } (the cheapest `max`), first price dropped
    local function Encode(levels, max)
        local prices = {}
        for p in pairs(levels) do prices[#prices + 1] = p end
        table.sort(prices)
        local parts, lad = {}, {}
        for j = 1, math.min(#prices, max or #prices) do
            local l = levels[prices[j]]
            parts[j] = prices[j] .. ":" .. l[1] .. ":" .. l[2]
            lad[j] = { p = prices[j], u = l[1], n = l[2] }
        end
        return table.concat(parts, ";"), lad, max and prices[max + 1] or nil
    end
    local function Save()
        local items, ladders, cut, ownRec, own = {}, {}, {}, {}, {}
        for id, levels in pairs(agg) do items[id], ladders[id], cut[id] = Encode(levels, MAX_LEVELS) end
        for id, levels in pairs(mine) do ownRec[id], own[id] = Encode(levels) end
        MarketLadderDB[key] = { t = startedAt, n = n, items = items, names = names, own = ownRec, cut = cut, nown = nown }
        -- incomplete-scan checks: unreadable rows, or far fewer auctions than the last full scan
        local warn
        if bad > n * 0.01 then warn = string.format("full scan incomplete: %d of %d auctions unreadable", bad, n)
        elseif prevN and n < prevN * 0.5 then warn = string.format("full scan may be incomplete: %d auctions vs %d last time", n, prevN) end
        ML.live = { at = startedAt, n = n, ladders = ladders, names = names, own = own, cut = cut, nown = nown, warning = warn }
        reading = false
        ML.Analyze()
    end
    -- rows whose item data was not cached (hasAllInfo false): read again once it loads, as Auctionator's full scan does
    -- (read as they were, their count / buyout can be missing: auctions dropped or stacks counted as 1)
    local late, waited = {}, 0
    local Load = C_Item and C_Item.RequestLoadItemDataByID
    -- -> false when the row is deferred
    local function Row(idx, final)
        local ok, name, _, count, _, _, _, _, _, _, buyout, _, _, _, owner, _, _, itemID, all = pcall(AH.GetReplicateItemInfo, idx)
        if ok and Num(itemID) and all == false and not final then
            if Load then pcall(Load, itemID) end
            return false
        end
        count, buyout, itemID = Num(count) or 1, Num(buyout), Num(itemID)
        if not ok or not itemID then bad = bad + 1
        elseif buyout and buyout > 0 then
            -- unit price rounded to copper: a stack's buyout / its count
            local unit = math.floor(buyout / math.max(1, count) + 0.5)
            local own = Mine(owner)
            if own == nil then nown[itemID] = (nown[itemID] or 0) + 1 end
            local into = own and mine or agg
            local levels = into[itemID]
            if not levels then levels = {}; into[itemID] = levels end
            local l = levels[unit]
            if not l then l = { 0, 0 }; levels[unit] = l end
            l[1], l[2] = l[1] + count, l[2] + 1
            if not names[itemID] and type(name) == "string" and not (issecretvalue and issecretvalue(name)) then
                names[itemID] = name
            end
        end
        return true
    end
    local LATE_TRIES = 25  -- every 0.2 s: 5 s at most, then the rest read as they are
    local function Late(try)
        if A and not A.open then reading = false; return SetState("failed", "The auction house closed during the read - scan incomplete, last results kept.") end
        local still = {}
        for _, idx in ipairs(late) do if not Row(idx, try >= LATE_TRIES) then still[#still + 1] = idx end end
        late = still
        if #late > 0 then return C_Timer.After(0.2, function() Late(try + 1) end) end
        if waited > 0 then Say(string.format("full scan: %d auctions waited for item data", waited)) end
        ML.progress = nil
        Save()
    end
    local function Slice()
        -- (the house closed mid-read: the list is gone, what was read is partial - not kept)
        if A and not A.open then reading = false; return SetState("failed", "The auction house closed during the read - scan incomplete, last results kept.") end
        local stop = math.min(n, i + SLICE)
        while i < stop do
            if not Row(i) then late[#late + 1] = i end
            i = i + 1
        end
        ML.progress = { "Reading the full scan", i, n }
        Changed()
        if i < n then return C_Timer.After(0, Slice) end
        waited = #late
        Late(0)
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

-- chat line + sound for each item that became BUY since the last result; none for the first result (login, /reload)
local function AlertNewBuys(prev, picked)
    if not prev then return end
    local was = {}
    for _, o in ipairs(prev.list or {}) do if o.decision == "BUY" then was[o.id] = true end end
    local any = false
    for _, o in ipairs(picked) do
        if not was[o.id] then
            any = true
            local link
            if GetInfo then link = select(3, pcall(GetInfo, o.id)) end
            Say(string.format("BUY %s - %d at <= %s, relist at %s", type(link) == "string" and link or o.name,
                o.quantity, E.Money(o.max_buy), E.Money(o.target)))
        end
    end
    local play, kit = rawget(_G, "PlaySound"), rawget(_G, "SOUNDKIT")
    if any and play and kit and kit.READY_CHECK then pcall(play, kit.READY_CHECK) end
end

local function Tier(id)
    local A = XE()
    if not (A and A.DemandVerdict) then return nil end
    local ok, res = pcall(A.DemandVerdict, id)
    local t = ok and type(res) == "table" and res.tier or nil
    return (t == "fast" or t == "steady" or t == "slow" or t == "glut") and t or nil
end

-- Fletch Market (optional, in-game only, so not in Engine.lua / analyzer.py): the group's newest lowest price.
-- Newer than our full scan and above our cheapest buy level -> those units are gone, the BUY is unconfirmed
-- (stale_data, WATCH); below it -> someone listed cheaper since the scan (a risk note only).
local function FletchCheck(o, key, ladderAt, now)
    local FM = rawget(_G, "FletchMarket")
    if not (o.lowest and o.quantity > 0 and ladderAt and type(FM) == "table" and (tonumber(FM.API_VERSION) or 0) >= 1) then return end
    local okR, ready = pcall(FM.IsReady)
    local okK, fk = pcall(FM.Key)
    if not (okR and ready and okK and fk == key) then return end
    local ok, p = pcall(FM.GetPrice, o.id)
    -- shortcut: `none` / `onlyYours` entries are skipped (meaning unverified in-game), revisit if they prove useful
    if not ok or type(p) ~= "table" or p.none or p.onlyYours then return end
    local price, age = Num(p.price), Num(p.age)
    if not (price and age) or now - age <= ladderAt then return end
    o.live_price_at = now - age
    local seen = string.format("Fletch Market (%s, %d min ago)", tostring(p.source), math.floor(age / 60))
    if price > o.lowest then
        o.rejections[#o.rejections + 1] = "stale_data"
        o.risks[#o.risks + 1] = string.format("%s: lowest is now %s, above our cheapest buy %s - those units are gone, Refresh",
            seen, E.Money(price), E.Money(o.lowest))
        if o.decision == "BUY" then o.decision = "WATCH" end
    elseif price < o.lowest then
        o.risks[#o.risks + 1] = string.format("%s: listed at %s since the scan, below our cheapest buy %s", seen,
            E.Money(price), E.Money(o.lowest))
    end
end

-- Fletch Market's ladders: the newest of a guild member's live item page ("live", addon messages, seconds old) and
-- Blackwater's snapshot ("blackwater", refreshed by Fletch about hourly). sold24h is Blackwater's confirmed_24h.
-- -> FletchMarket.GetLadder for this realm-faction, or nil
local function FletchLadders(key)
    local FM = rawget(_G, "FletchMarket")
    if not (type(FM) == "table" and (tonumber(FM.API_VERSION) or 0) >= 1 and type(FM.GetLadder) == "function") then return nil end
    pcall(FM.GetLadder, 0)  -- loads the load-on-demand FletchMarket_Ladder
    local L = rawget(_G, "FletchMarketLadder")
    if type(L) == "table" and L.key ~= key then return nil end
    return FM.GetLadder
end

-- a Fletch ladder -> others' levels, the reader's own levels when the reader is you (else nil: not told apart), cut
local function FromFletch(f)
    local lv, own = {}, f.from == "you" and {} or nil
    for _, s in ipairs(f.ladder) do
        local p, u = Num(s.price), Num(s.units)
        if p and u then
            local mine = own and math.min(u, Num(s.own) or 0) or 0
            if u > mine then lv[#lv + 1] = { p = p, u = u - mine, n = Num(s.listings) or 1 } end
            if mine > 0 then own[#own + 1] = { p = p, u = mine, n = 1 } end
        end
    end
    local cut = Num(f.cut)
    -- (more price points than these and the next one unknown: just past the dearest, as an old saved scan)
    local last = f.ladder[#f.ladder]
    if not cut and f.complete == false and last and Num(last.price) then cut = last.price + 1 end
    return lv, own, cut
end

-- A guild member (or you) opened this item's page after our scan: its ladder replaces the scan's for this item, with
-- its own stamp, as a click's live check does (ML.Check). Kept out when your scan shows listings of yours on the item:
-- another reader's ladder counts them as buyable.
local function LiveLadder(get, it, ladAt)
    local ok, f = pcall(get, it.id)
    if not (ok and type(f) == "table" and f.source == "live" and type(f.ladder) == "table") then return end
    local seen = Num(f.seen)
    if not seen or seen <= (it.at or ladAt or 0) then return end
    if f.from ~= "you" and it.own and #it.own > 0 then return end
    local lv, own, cut = FromFletch(f)
    it.ladder, it.cut, it.nown, it.at, it.from = lv, cut, nil, seen, f.from
    if own then it.own = own elseif it.own then it.own = {} end
end

-- h with c24 from Fletch when Blackwater's snapshot behind it is newer than History.lua's; a copy, H.items unchanged
local function FreshSales(getLadder, id, h, histAt)
    if not (getLadder and histAt) then return h end
    local ok, f = pcall(getLadder, id)
    if not (ok and type(f) == "table") then return h end
    local sold, seen = Num(f.sold24h), Num(f.seen)
    if f.source ~= "blackwater" then  -- (a live ladder's time is not the sales' time: the snapshot's is in the file)
        local L = rawget(_G, "FletchMarketLadder")
        local e = type(L) == "table" and type(L.items) == "table" and L.items[id] or nil
        seen = type(e) == "table" and Num(e.t) or nil
    end
    if not (sold and seen and seen > histAt) then return h end
    local c = {}
    for k, v in pairs(h) do c[k] = v end
    c.c24 = sold
    return c
end

-- First load (no full scan of ours yet): Fletch's ladders stand in for one, stamped with the oldest snapshot (live
-- ones get their own stamp through LiveLadder). Blackwater's are an hour old or more: competition UNKNOWN, no BUY.
local function FletchScan(key)
    local get, FM = FletchLadders(key), rawget(_G, "FletchMarket")
    if not (get and type(FM.GetLadderItems) == "function") then return nil end
    local ok, ids = pcall(FM.GetLadderItems)
    if not (ok and type(ids) == "table") then return nil end
    local ladders, cut, at = {}, {}, nil
    for _, id in ipairs(ids) do
        local okL, f = pcall(get, id)
        if okL and type(f) == "table" and type(f.ladder) == "table" then
            local lv, _, c = FromFletch(f)
            ladders[id], cut[id] = lv, c
            local t = Num(f.seen)
            if t and (not at or t < at) then at = t end  -- the oldest snapshot: the conservative stamp
        end
    end
    if not at then return nil end
    return { at = at, ladders = ladders, names = {}, cut = cut, nown = {}, source = "Fletch" }
end

-- XE's Quick scan (browse searches, class by class) and any other browse: each item's lowest unit price now, no
-- ladder. ML.browse[id] = { p, at }; within one scan the lowest over the item's keys (suffix variants).
ML.browse = {}
local function Browsed()
    local AH = C_AuctionHouse
    if not (type(AH) == "table" and AH.GetBrowseResults) then return end
    local ok, list = pcall(AH.GetBrowseResults)
    if not (ok and type(list) == "table") then return end
    local A, now = XE(), time()
    local since = (A and A.ScanStartedTime and A.ScanStartedTime()) or now
    for _, e in ipairs(list) do
        local key = type(e) == "table" and e.itemKey or nil
        local id, p = type(key) == "table" and Num(key.itemID) or nil, Num(type(e) == "table" and e.minPrice or nil)
        if id and p and p > 0 then
            local b = ML.browse[id]
            if not b or b.at < since or p < b.p then ML.browse[id] = { p = p, at = now } end
        end
    end
end

-- a browse newer than the item's ladder: its levels under the lowest price now are gone (bought or cancelled), the
-- rest stand with the ladder's stamp. A lower price is a new listing of unknown units: a risk note only.
-- shortcut: an item a complete Quick scan did not see is not treated as gone (a category scan sees only part)
local function QuickTrim(it, ladAt)
    local b = ML.browse[it.id]
    if not (b and b.at > (it.at or ladAt or 0)) then return end
    local function Keep(t)
        local out = {}
        for _, l in ipairs(t) do if l.p >= b.p then out[#out + 1] = l end end
        return out, #out < #t
    end
    local gone, goneOwn
    it.ladder, gone = Keep(it.ladder)
    if it.own then it.own, goneOwn = Keep(it.own) end
    it.quick = { p = b.p, at = b.at, gone = gone or goneOwn }
end

local function QuickNote(o, q)
    local seen = string.format("Quick scan (%d min ago)", math.floor((time() - q.at) / 60))
    if q.gone then
        o.risks[#o.risks + 1] = string.format("%s: lowest is now %s - the full scan's cheaper levels are gone", seen, E.Money(q.p))
    end
    if o.lowest and q.p < o.lowest then
        o.risks[#o.risks + 1] = string.format("%s: listed at %s since the full scan, below our cheapest buy %s", seen,
            E.Money(q.p), E.Money(o.lowest))
    end
end

-- Items not in the list whose Quick scan price is under the scan's cheapest other-seller level (and not your own
-- listing): units of unknown size, so never BUY from this alone - the row's click checks it live. Biggest drop first.
local CHECK_MAX = 5
local function QuickCandidates(items, opps, list)
    local shown, byId, out = {}, {}, {}
    for _, o in ipairs(list) do shown[o.id] = true end
    for _, it in ipairs(items) do byId[it.id] = it end
    for _, o in ipairs(opps) do
        local it = byId[o.id]
        local q = it and it.quick
        local first = it and it.ladder[1] and it.ladder[1].p
        if q and not shown[o.id] and (not first or q.p < first) then
            local mine = false
            for _, l in ipairs(it.own or {}) do if l.p == q.p then mine = true end end
            -- (nobody else listed it at the full scan: a new listing, ranked after the measured drops)
            if not mine then o.quick_drop = first and 1 - q.p / first or 0; out[#out + 1] = o end
        end
    end
    table.sort(out, function(a, b) return a.quick_drop > b.quick_drop end)
    for i = #out, CHECK_MAX + 1, -1 do out[i] = nil end
    return out
end

------------------------------------------------------------------------
-- Analysis: the ladder through the engine, a slice a frame
------------------------------------------------------------------------
local gen = 0
-- what one analysis works from: the ladder, the history, the config with today's gold -> run | nil (state failed)
local function Prepare()
    local key = Key()
    if not key then return SetState("failed", "XE_Economy is not ready - open the auction house first.") end
    local lad = ML.live or LoadSaved(key) or FletchScan(key)
    if not lad then return SetState("failed", "No full scan yet - press Refresh at the auction house.") end
    ML.live = lad
    local H, why = ML.History(key)
    local cfg = E.Config(MarketLadderDB.config)
    -- capital: never more than the gold you carry, the reserve kept back
    local money = Num(GetMoney and GetMoney() or nil)
    if money then cfg.budget = math.max(0, math.min(cfg.budget, money - cfg.reserve)) end
    local now = time()
    return { key = key, lad = lad, H = H, why = why, cfg = cfg, money = money, now = now, getLadder = FletchLadders(key),
        ctx = { now = now, ladder_at = lad.at, hist_at = H and H.at or nil, scan_warning = lad.warning } }
end

-- one item as the engine takes it -> item | nil (not analysed)
-- Full: the items Blackwater has history for. Live-Only: every item on the ladder at or under the per-item cap.
local function Item(run, id)
    local lad, H, it = run.lad, run.H, nil
    if H then
        local h = H.items[id]
        if not h then return nil end
        h = FreshSales(run.getLadder, id, h, H.at)
        it = { id = id, name = h.nm or lad.names[id], class = h.cl, subclass = h.sc, vendor = h.v,
            stackable = h.st, ladder = lad.ladders[id] or {}, h = h }
    else
        local l = lad.ladders[id]
        if not (l and #l >= 2 and l[1].p <= run.cfg.max_per_item) then return nil end
        local f = ItemFacts(id) or {}
        it = { id = id, name = lad.names[id] or f.name, class = f.class, subclass = f.subclass,
            vendor = f.vendor, stackable = f.stackable, ladder = l, tier = Tier(id) }
    end
    it.own, it.cut, it.nown = lad.own and (lad.own[id] or {}) or nil, lad.cut and lad.cut[id], lad.nown and lad.nown[id]
    it.at = lad.checked and lad.checked[id]
    if run.getLadder then LiveLadder(run.getLadder, it, lad.at) end
    QuickTrim(it, lad.at)
    -- (history now ships every item with sales: one nobody sells now has nothing to buy - not analysed, unless a
    -- Quick scan saw it listed since)
    if #it.ladder == 0 and not it.quick then return nil end
    return it
end

local function Analyse1(run, it)
    local ok, o = pcall(E.Analyze, it, run.cfg, run.ctx)
    if not ok then return nil end
    o.live_from = it.from
    if it.quick then QuickNote(o, it.quick) end
    FletchCheck(o, run.key, it.at or run.lad.at, run.now)
    return o
end

local Finish
function ML.Analyze()
    local run = Prepare()
    if not run then return end
    gen = gen + 1
    local myGen = gen
    local items, histN = {}, 0
    for id in pairs(run.H and run.H.items or run.lad.ladders) do
        histN = histN + 1
        items[#items + 1] = Item(run, id)
    end
    local opps, i = {}, 0
    local function Slice()
        if myGen ~= gen then return end
        local stop = math.min(#items, i + ANALYZE_SLICE)
        while i < stop do
            i = i + 1
            opps[#opps + 1] = Analyse1(run, items[i])
        end
        ML.progress = { "Analysing", i, #items }
        Changed()
        if i < #items then return C_Timer.After(0, Slice) end
        Finish(run, items, opps, histN)
    end
    SetState("analysing", "Analysing")
    Slice()
end

-- one item analysed again (its row's live check), the rest kept from the last analysis; allocation runs again since
-- the budget is shared. An analysis under way or none yet: the whole list instead.
function ML.AnalyzeOne(id)
    local last = ML.last
    if not last or ML.state == "analysing" or last.lad ~= ML.live then return ML.Analyze() end
    local run = Prepare()
    if not run then return end
    gen = gen + 1  -- (a background analysis queued behind this one starts from the new data)
    local it = Item(run, id)
    local o = it and Analyse1(run, it)
    local items, opps = {}, {}
    for _, x in ipairs(last.items) do if x.id ~= id then items[#items + 1] = x end end
    for _, x in ipairs(last.opps) do if x.id ~= id then opps[#opps + 1] = x end end
    if o then items[#items + 1] = it; opps[#opps + 1] = o end
    Finish(run, items, opps, last.histN)
end

Finish = function(run, items, opps, histN)
    local H, why, cfg, ctx, lad, now, money = run.H, run.why, run.cfg, run.ctx, run.lad, run.now, run.money
    -- (kept as the engine gave them: Allocate rejects into its opps - decision, rejections, risks - and swaps
    -- smaller plans in, so a later AnalyzeOne must not start from those)
    local kept = {}
    for i, o in ipairs(opps) do
        local c = {}
        for k, v in pairs(o) do c[k] = v end
        c.rejections, c.risks = { unpack(o.rejections) }, { unpack(o.risks) }
        kept[i] = c
    end
    ML.last = { items = items, opps = kept, histN = histN, lad = lad }
    local picked, others, spent = E.Allocate(items, opps, cfg, ctx)
    -- (what arrived after the full scan: guild/own item pages and Fletch prices, so the tab shows it is current)
    local live = { pages = 0, prices = 0, quick = 0 }
    for _, it in ipairs(items) do
        if it.from then live.pages = live.pages + 1; live.at = math.max(live.at or 0, it.at) end
        if it.quick then live.quick = live.quick + 1; live.at = math.max(live.at or 0, it.quick.at) end
    end
    for _, o in ipairs(opps) do
        if o.live_price_at then live.prices = live.prices + 1; live.at = math.max(live.at or 0, o.live_price_at) end
    end
    local counts = { BUY = #picked, WATCH = 0, AVOID = 0 }
    local rej = {}
    for _, o in ipairs(others) do
        counts[o.decision] = counts[o.decision] + 1
        for _, r in ipairs(o.rejections) do rej[r] = (rej[r] or 0) + 1 end
    end
    ML.progress = nil
    AlertNewBuys(ML.result, picked)
    local list = E.Top(picked, others, 30)
    local check = QuickCandidates(items, opps, list)
    ML.result = {
        at = now, mode = H and "Full" or "Live-Only", why = why, ladder_at = lad.at, auctions = lad.n, source = lad.source,
        hist_at = H and H.at or nil, hist_items = H and histN or 0, warning = lad.warning, gold = money,
        budget = cfg.budget, fee = cfg.ah_fee, spent = spent, analysed = #opps, counts = counts, rejections = rej, live = live,
        top = E.Top(picked, others, cfg.top),
        list = list,    -- the panel's "show more" (the same order, further down)
        check = check,  -- cheaper since the full scan (Quick scan): click for a live check
    }
    SetState("done", nil)
    -- (a Quick scan just ended: its cheaper items are checked live one by one, no click each)
    if ML.autoAfter and #check > 0 then
        ML.autoAfter = nil
        local ids = {}
        for _, o in ipairs(check) do ids[#ids + 1] = o.id end
        ML.AutoCheck(ids)
    end
    ML.autoAfter = nil
end

-- the most gold put into one item (the panel's box), saved per account; the engine's default until set
function ML.MaxPerItem()
    local c = type(MarketLadderDB.config) == "table" and MarketLadderDB.config.max_per_item
    return c or E.Config().max_per_item
end
function ML.SetMaxPerItem(copper)
    if type(copper) ~= "number" or copper <= 0 then return end
    if type(MarketLadderDB.config) ~= "table" then MarketLadderDB.config = {} end
    MarketLadderDB.config.max_per_item = math.floor(copper)
    if not reading and ML.live then ML.Analyze() end
end

------------------------------------------------------------------------
-- Check: one item's listings now (C_AuctionHouse.SendSearchQuery from the row's click, as XE Buy does)
------------------------------------------------------------------------
local CHECK_WAIT, CHECK_RESEND = 10, 3
ML.checks = {}  -- [id] = { state = "searching" | "done" | "failed", at = time() }

-- the search results now held for `id` -> others' levels, your levels, price of the first level not held | nil
local function SearchLadder(id, key, kind)
    local AH = C_AuctionHouse
    local lv, own, full, n = {}, {}, true, 0
    local function Add(t, p, u)
        if not (p and p > 0 and u > 0) then return end
        local l = t[p]
        if not l then l = { p = p, u = 0, n = 0 }; t[p] = l end
        l.u, l.n = l.u + u, l.n + 1
    end
    local function Row(r, price)
        local q = Num(r.quantity) or 1
        -- (a row holding yours: numOwnerItems of it are yours; how many unknown -> the whole row)
        local mine = r.containsOwnerItem and math.min(q, Num(r.numOwnerItems) or q) or 0
        Add(lv, price, q - mine); Add(own, price, mine)
    end
    if kind == "commodity" then
        local ok, c = pcall(AH.GetNumCommoditySearchResults, id); n = ok and Num(c) or 0
        for i = 1, n do
            local okR, r = pcall(AH.GetCommoditySearchResultInfo, id, i)
            if okR and type(r) == "table" then Row(r, Num(r.unitPrice)) end
        end
        if AH.HasFullCommoditySearchResults then local okF, f = pcall(AH.HasFullCommoditySearchResults, id); full = not okF or f ~= false end
    else
        -- (Forever groups identical auctions: a row's buyout is one unit's price, its quantity how many - XE Buy)
        local ok, c = pcall(AH.GetNumItemSearchResults, key); n = ok and Num(c) or 0
        for i = 1, n do
            local okR, r = pcall(AH.GetItemSearchResultInfo, key, i)
            if okR and type(r) == "table" then Row(r, Num(r.buyoutAmount)) end
        end
        if AH.HasFullItemSearchResults then local okF, f = pcall(AH.HasFullItemSearchResults, key); full = not okF or f ~= false end
    end
    local function List(t)
        local out = {}
        for _, l in pairs(t) do out[#out + 1] = l end
        table.sort(out, function(a, b) return a.p < b.p end)
        return out
    end
    local ladder = List(lv)
    -- (only the first page came back: what lies past its dearest price is not known)
    local cut = (not full and ladder[#ladder]) and ladder[#ladder].p + 1 or nil
    return ladder, List(own), cut
end

local function Answered(id, key, kind)
    local c = ML.checks[id]
    if not (c and c.state == "searching") then return end
    local lad = ML.live
    if not lad or reading then c.state = "failed"; return Changed() end
    local ladder, own, cut = SearchLadder(id, key, kind)
    c.state, c.at = "done", time()
    lad.ladders[id] = ladder
    lad.checked = lad.checked or {}; lad.checked[id] = c.at
    lad.cut = lad.cut or {}; lad.cut[id] = cut
    lad.nown = lad.nown or {}; lad.nown[id] = nil
    if lad.own then lad.own[id] = own end
    ML.AnalyzeOne(id)  -- (only this item: the rest has not changed)
end

local function Send(id)
    local AH = C_AuctionHouse
    local okK, key = pcall(AH.MakeItemKey, id)
    if not okK or type(key) ~= "table" then return false end
    local so = type(Enum) == "table" and Enum.AuctionHouseSortOrder
    local sorts = (type(so) == "table" and so.Price) and { { sortOrder = so.Price, reverseSort = false } } or {}
    local ok, res = pcall(AH.SendSearchQuery, key, sorts, false)
    return ok and res ~= false
end

-- -> true when the search went out (call it from a click: the house takes searches from the player's actions)
function ML.Check(id)
    local A, AH = XE(), C_AuctionHouse
    if not (A and A.open and ML.live and type(AH) == "table" and AH.SendSearchQuery and AH.MakeItemKey) then return false end
    if reading then return false end
    local c = { state = "searching" }
    ML.checks[id] = c
    if not Send(id) then c.state = "failed"; Changed(); return false end
    Changed()
    -- (no answer in 3 s: the house drops searches right after a full scan - XE Buy's finding: sent once more)
    C_Timer.After(CHECK_RESEND, function() if ML.checks[id] == c and c.state == "searching" then Send(id) end end)
    C_Timer.After(CHECK_WAIT, function() if ML.checks[id] == c and c.state == "searching" then c.state = "failed"; Changed() end end)
    return true
end

-- Quick scan's CHECK items, live-checked one at a time (the house answers one search at a time). Not on a client
-- that XE found wants a click per search; the first unanswered one stops it: the rows stay to click.
-- ML.auto = { i, n, live } while it runs (live: the 15 s check of the rows on screen, LiveCheck)
local function NeedsClick()
    local A = XE()
    local ok, d = pcall(A and A.DB or error)
    return ok and type(d) == "table" and d.scanClick and true or false
end
function ML.AutoCheck(ids, live)
    if ML.auto or NeedsClick() then return end
    ML.auto = { i = 0, n = #ids, live = live }
    local function Next()
        local id = table.remove(ids, 1)
        if not id then ML.auto = nil; return Changed() end
        ML.auto.i = ML.auto.i + 1
        if not ML.Check(id) then ML.auto = nil; return Changed() end
        local c = ML.checks[id]
        local function Wait()
            if c.state == "searching" then return C_Timer.After(0.5, Wait) end
            if c.state == "failed" then
                ML.auto = nil
                if live then return Changed() end  -- (the next round tries again; no chat line every 15 s)
                Say("the house did not answer an automatic search - click the CHECK rows to check them")
                return Changed()
            end
            C_Timer.After(0.5, Next)
        end
        C_Timer.After(0.5, Wait)
    end
    Changed()
    Next()
end

-- (a page opened elsewhere, e.g. XE Buy: Fletch Market 0.8+ stores it as your live ladder and fires OnUpdate)
local chk = CreateFrame("Frame")
for _, e in ipairs({ "COMMODITY_SEARCH_RESULTS_UPDATED", "COMMODITY_SEARCH_RESULTS_ADDED", "ITEM_SEARCH_RESULTS_UPDATED", "ITEM_SEARCH_RESULTS_ADDED",
        "AUCTION_HOUSE_BROWSE_RESULTS_UPDATED", "AUCTION_HOUSE_BROWSE_RESULTS_ADDED" }) do
    pcall(chk.RegisterEvent, chk, e)
end
chk:SetScript("OnEvent", function(_, event, arg)
    if event:find("^COMMODITY") then
        local id = Num(arg)
        if id then Answered(id, nil, "commodity") end
    elseif event:find("^AUCTION_HOUSE_BROWSE") then
        Browsed()
    elseif type(arg) == "table" and Num(arg.itemID) then
        Answered(arg.itemID, arg, "item")
    end
end)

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
-- Fletch Market's prices changed: the shown results are checked again (no new scan)
-- After login / /reload: the last saved scan is analysed without a Refresh (no scan sent, the house need not be open)
local function Busy() return reading or ML.state == "scanning" or ML.state == "reading" or ML.state == "analysing" end

local function AutoAnalyze()
    if ML.result or Busy() then return end
    local key = Key()
    if key and (type(MarketLadderDB[key]) == "table" or FletchLadders(key)) then ML.Analyze() end
end

-- (any state but busy: a "failed" Refresh message must not block the guild's updates)
-- Background updates (guild pages arrive every few seconds) are coalesced: one analysis per RECHECK_GAP at most,
-- else the tab never leaves "Analysing" and its rows keep reordering. Clicks and Refresh still analyse at once.
local RECHECK_GAP, lastRecheck, queued = 15, 0, false
local function Recheck(now)
    if not ML.result then return AutoAnalyze() end
    if now then
        -- (as a row's check does: an analysis under way restarts with the new data - gen; only a full scan being
        -- read is left alone, its own analysis follows. Busy() here dropped the Quick scan's results silently)
        if not reading then lastRecheck = time(); ML.Analyze() end
        return
    end
    if queued then return end
    queued = true
    C_Timer.After(math.max(1, lastRecheck + RECHECK_GAP - time()), function()
        queued = false
        if Busy() then return end
        lastRecheck = time()
        ML.Analyze()
    end)
end

-- Live: every LIVE_EVERY s the rows on the tab's page (at most a page, ~5) are checked live one by one, as a row's
-- click does: each answer replaces that item's ladder and re-analyses it alone (AnalyzeOne). A handful of searches,
-- no whole-house scan. Only while the house is open and the tab shown, and nothing else searches (a full scan, XE's
-- Quick scan or Watch, a check under way), not on a client that wants a click per search.
local LIVE_EVERY = 15
local function LiveCheck()
    local A, P = XE(), ML.panel
    if not (A and A.open and ML.result and P and P.view and #P.view > 0 and P.list and P.list:IsVisible()) then return end
    if Busy() or ML.auto or (A.ScanActive and A.ScanActive()) or (A.Dumping and A.Dumping()) then return end
    for _, c in pairs(ML.checks) do if c.state == "searching" then return end end
    local ids = {}
    for _, o in ipairs(P.view) do ids[#ids + 1] = o.id end
    ML.AutoCheck(ids, true)
end

local function Hook(_, event)
    if event == "AUCTION_HOUSE_CLOSED" then return Recheck() end
    -- (a moment after login: XE's realm key is known by then; Fletch's OnUpdate below tries again)
    C_Timer.After(1, AutoAnalyze)
    local FM = rawget(_G, "FletchMarket")
    if type(FM) == "table" and FM.OnUpdate then pcall(FM.OnUpdate, function() Recheck() end) end
    local A = XE()
    if not (A and A.Key and A.dump) then return Say("XE_Economy not found: ladders are not recorded") end
    -- (XE's Quick scan finished: its lowest prices are in ML.browse, the results are analysed again)
    local wasScan = A.OnScanDone
    A.OnScanDone = function(...)
        if wasScan then wasScan(...) end
        ML.autoAfter = true
        Recheck(true)  -- (the player asked for it: at once, not after the background gap)
    end
    if C_Timer.NewTicker then C_Timer.NewTicker(LIVE_EVERY, LiveCheck) end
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
ev:RegisterEvent("AUCTION_HOUSE_CLOSED")
ev:SetScript("OnEvent", Hook)
