-- Market Ladder engine: the scanner's opportunity model (wow_market/analyzer.py + allocator.py) in plain Lua 5.1,
-- no game API, so the in-game panel ranks flips on the live ladder and the repo's tests can run it outside the game.
-- Keep it in step with analyzer.py: same rules, same rejection categories, same numbers.
--
-- Item input: { id, name, class, subclass, vendor (copper|nil), stackable (bool|nil), tier (XE "Sells?" or nil),
--   ladder = { {p = unit copper, u = units, n = listings}, ... } (other players' buyouts, any order),
--   h = Blackwater history (History.lua record, see wow_market/history.py) or nil = Live-Only }
-- Context: { now, ladder_at, hist_at, scan_warning } (unix seconds). All money is integer copper.

local E = {}
MarketLadderEngine = E

local MAX_LEVELS = 40
local RARE_BUYER = { Armor = true, Weapon = true, Recipe = true }
local LIQ_RANK = { NONE = 0, LOW = 1, MEDIUM = 2, HIGH = 3 }
-- quantities tried inside a ladder level besides its full depth (analyzer.QTY_STEPS), in whole stacks
local QTY_STEPS = { 1, 2, 3, 5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000 }
local QTY_RULES = { "liquidity", "deposit_risk", "roi", "min_profit" }

E.PROFILES = {
    conservative = { possible_weight = 0.0, max_demand_share = 0.25, sales_haircut = 0.35, min_liquidity = "HIGH", max_downtrend = 0.05, max_conservative_loss = 0.05 },
    balanced = { possible_weight = 0.25, max_demand_share = 0.4, sales_haircut = 0.5, min_liquidity = "MEDIUM", max_downtrend = 0.10, max_conservative_loss = 0.15 },
    aggressive = { possible_weight = 0.5, max_demand_share = 0.6, sales_haircut = 0.7, min_liquidity = "LOW", max_downtrend = 0.20, max_conservative_loss = 0.30 },
}

-- V1.0 defaults: 20g capital, 14g active, 6g reserve, 3g per item, 20% net ROI, 24h hold (README: Decision model)
function E.Config(over)
    local c = {
        budget = 140000, reserve = 60000, max_per_item = 30000, min_roi = 0.20, min_profit = 1000, ah_fee = 0.05,
        deposit_rate = 0.20, deposit_min = 100, post_stack = 20, hold_hours = 24,
        max_age_hours = 3.0,         -- older ladder: unverified
        ladder_max_age_hours = 0.5,  -- older ladder: competing units UNKNOWN (a full scan runs every 15 min at most)
        history_max_age_hours = 12,  -- older Blackwater history: unverified (it only reaches the game at login / reload)
        top = 5, max_per_group = 2, risk = "balanced",
        weights = { liquidity = 0.35, stability = 0.25, profit = 0.20, competition = 0.15, downside = 0.05 },
    }
    for k, v in pairs(over or {}) do c[k] = v end
    c.profile = E.PROFILES[c.risk] or E.PROFILES.balanced
    return c
end

-- Python's round(): halves go to the even neighbour (keeps the numbers identical to analyzer.py)
local function round(x)
    local f = math.floor(x)
    local d = x - f
    if d > 0.5 or (d == 0.5 and f % 2 == 1) then return f + 1 end
    return f
end
E.round = round
local function clamp(x, lo, hi) lo, hi = lo or 0, hi or 1; return math.max(lo, math.min(hi, x)) end

function E.Money(c)
    if c == nil then return "-" end
    local sign = c < 0 and "-" or ""
    c = math.abs(c)
    local g, s, cp = math.floor(c / 10000), math.floor(c % 10000 / 100), c % 100
    local parts = {}
    if g > 0 then parts[#parts + 1] = g .. "g" end
    if s > 0 then parts[#parts + 1] = s .. "s" end
    if cp > 0 then parts[#parts + 1] = cp .. "c" end
    return sign .. (#parts > 0 and table.concat(parts, " ") or "0c")
end
local Money = E.Money
local function Pct(x) return string.format("%.0f%%", x * 100) end

-- revenue after the house cut, the cut rounded up (money.py net_after_cut)
function E.NetAfterCut(revenue, fee)
    local bp = round(fee * 10000)
    return revenue - math.ceil(revenue * bp / 10000)
end
local NetAfterCut = E.NetAfterCut
local function Roi(profit, cost) return cost > 0 and profit / cost or 0 end

-- candidate quantities, cheapest units first: QTY_STEPS and every full level up to the caps -> { qty, cost, max, rest }
-- (analyzer.buy_plans); a partial level in whole average-size stacks
function E.BuyPlans(levels, costCap, qtyCap)
    local out, qty, cost = {}, 0, 0
    for i, l in ipairs(levels) do
        if l.p > 0 then
            local stack = math.max(1, math.floor(l.u / math.max(1, l.n)))
            local can = math.min(l.u, qtyCap - qty, math.floor((costCap - cost) / l.p))
            if can < l.u then can = can - can % stack end
            if can <= 0 then return out end
            local parts, seen = {}, {}
            for _, st in ipairs(QTY_STEPS) do
                if st > qty and st < qty + can then
                    local n = (st - qty) - (st - qty) % stack
                    if n > 0 and not seen[n] then seen[n] = true; parts[#parts + 1] = n end
                end
            end
            table.sort(parts)
            parts[#parts + 1] = can
            for _, n in ipairs(parts) do
                local left = l.u - n
                local rest = {}
                if left > 0 then rest[1] = { p = l.p, u = left, n = 1 } end
                for j = i + 1, #levels do rest[#rest + 1] = levels[j] end
                out[#out + 1] = { qty = qty + n, cost = cost + n * l.p, max = l.p, rest = rest }
            end
            qty, cost = qty + can, cost + can * l.p
            if can < l.u then return out end
        end
    end
    return out
end

-- deposits for posting `units` in auctions of `stack` units (lost when unsold, refunded on sale)
function E.DepositCost(units, vendor, stack, cfg)
    if units <= 0 then return 0 end
    stack = math.max(1, stack)
    local full, rest = math.floor(units / stack), units % stack
    local function per(n) return math.max(cfg.deposit_min, round(vendor * cfg.deposit_rate * n)) end
    return full * per(stack) + (rest > 0 and per(rest) or 0)
end

local function UnitsAtOrBelow(levels, t)
    local n = 0
    for _, l in ipairs(levels or {}) do if l.p <= t then n = n + l.u end end
    return n
end

-- the highest undercut whose competing units (at or below it) plus ours fit in demand -> target | nil, competing
-- competing = other sellers left after our buy + your existing listings (`own`: never bought, only sold against)
function E.PickTarget(rest, qty, demand, cap, own)
    local seen, cands = {}, {}
    local function add(c) if not seen[c] then seen[c] = true; cands[#cands + 1] = c end end
    for _, l in ipairs(rest) do if cap == nil or l.p - 1 <= cap then add(l.p - 1) end end
    if cap ~= nil then add(cap) end
    table.sort(cands, function(a, b) return a > b end)
    local competing = 0
    for _, t in ipairs(cands) do
        competing = UnitsAtOrBelow(rest, t) + UnitsAtOrBelow(own, t)
        if t > 0 and competing + qty <= demand then return t, competing end
    end
    return nil, competing
end

-- relist prices worth checking for a buy whose dearest unit costs max, highest first (analyzer.target_prices)
function E.TargetPrices(rest, max, cap)
    local seen, out = {}, {}
    local function add(c) if c > max and not seen[c] then seen[c] = true; out[#out + 1] = c end end
    for _, l in ipairs(rest) do if cap == nil or l.p - 1 <= cap then add(l.p - 1) end end
    if cap ~= nil then add(cap) end
    table.sort(out, function(a, b) return a > b end)
    return out
end

function E.LiquidityClass(coverage, conf24)
    if coverage >= 2 and conf24 >= 100 then return "HIGH" end
    if coverage >= 1 and conf24 >= 20 then return "MEDIUM" end
    return conf24 > 0 and "LOW" or "NONE"
end

-- -> levels cheapest first (at most `max`), price of the first level dropped | nil
local function Levels(ladder, max)
    local lv = {}
    for _, l in ipairs(ladder or {}) do if l.u > 0 then lv[#lv + 1] = l end end
    table.sort(lv, function(a, b) return a.p < b.p end)
    local cut = max and lv[max + 1] and lv[max + 1].p or nil
    for i = #lv, (max or #lv) + 1, -1 do lv[i] = nil end
    return lv, cut
end

local function Reject(o, cat, msg)
    o.rejections[#o.rejections + 1] = cat
    if msg then o.risks[#o.risks + 1] = msg end
    if o.decision == "BUY" then o.decision = "WATCH" end
end

local function Hours(s) return s / 3600 end

local function Finish(o, cfg, demand, reject)
    local p, w = cfg.profile, cfg.weights
    local conf24 = o.conf24 or 0
    if o.quantity > 0 then o.liquidity = E.LiquidityClass(o.coverage, conf24) else o.liquidity = conf24 > 0 and "LOW" or "NONE" end

    local stability = 1 - clamp((o.volatility or 0.5) / 0.5)
    if o.trend ~= nil and o.trend < -0.05 then stability = stability * clamp(1 + (o.trend + 0.05) / 0.3) end
    local cons = o.scenarios and o.scenarios.conservative
    local s = {
        liquidity = 0.6 * clamp(o.coverage / 2) + 0.4 * clamp(math.log10(1 + conf24) / 3),
        stability = stability,
        profit = 0.5 * clamp(o.roi) + 0.5 * clamp(o.net / (cfg.max_per_item / 2)),
        competition = o.quantity > 0 and (1 - clamp(o.competing / math.max(1, demand or 0))) or 0,
        downside = (cons and o.cost > 0) and clamp((o.cost + cons.net) / o.cost) or 0,
    }
    local total, sum = 0, 0
    for k, v in pairs(s) do s[k] = round(v * 1000) / 1000; total = total + w[k]; sum = sum + w[k] * s[k] end
    o.scores = s
    o.score = round(sum / total * 1000) / 1000
    o.risk_score = round(100 * (1 - o.score))
    o.risk_label = o.risk_score < 35 and "Low" or o.risk_score < 60 and "Medium" or "High"

    if o.quantity == 0 then
        o.decision = "AVOID"
        o.rejections[#o.rejections + 1] = reject or "no_plan"
        return o
    end

    local blockers, soft = {}, {}
    local function add(t, c, m) t[#t + 1] = { c, m } end
    if o.roi < cfg.min_roi then add(blockers, "roi", "base ROI " .. Pct(o.roi) .. " below minimum " .. Pct(cfg.min_roi)) end
    if o.net < cfg.min_profit then add(blockers, "min_profit", "expected net " .. Money(o.net) .. " below minimum " .. Money(cfg.min_profit)) end
    if LIQ_RANK[o.liquidity] < LIQ_RANK[p.min_liquidity] then
        add(soft, "liquidity", string.format("liquidity %s (coverage %.2fx) below %s", o.liquidity, o.coverage, p.min_liquidity))
    end
    if o.trend ~= nil and o.trend < -2 * p.max_downtrend then
        add(blockers, "trend", "lowest ask trending down " .. Pct(o.trend))
    elseif o.trend ~= nil and o.trend < -p.max_downtrend then
        -- priced into the conservative scenario (Analyze), which the deposit_risk rule then judges
        o.risks[#o.risks + 1] = "lowest ask trending down " .. Pct(o.trend) .. ": the conservative case assumes it falls as much again"
    end
    if cons and cons.net < -p.max_conservative_loss * o.cost then
        add(soft, "deposit_risk", "conservative scenario (unsold units + lost deposits) loses " .. Money(-cons.net))
    end
    if RARE_BUYER[o.class or ""] and (conf24 < 5 or (o.conf7 or 0) < 20) then
        add(soft, "rare_buyer", string.format("%s relies on rare buyers (only %d confirmed sales/24h)", o.class, conf24))
    end
    if o.competing_complete == false then
        add(soft, "ladder_truncated", string.format("competition incomplete: target is past the saved price ladder (cheapest %d levels), at least %d units compete",
            MAX_LEVELS, o.competing))
    end
    if o.unverified then add(soft, "stale_data", "unverified: stale or incomplete source data") end
    for _, t in ipairs({ blockers, soft }) do
        for _, b in ipairs(t) do o.rejections[#o.rejections + 1] = b[1]; o.risks[#o.risks + 1] = b[2] end
    end

    if o.roi < 0 or (#blockers > 0 and o.roi < cfg.min_roi / 2) then o.decision = "AVOID"
    elseif #blockers > 0 or #soft > 0 then o.decision = "WATCH"
    else o.decision = "BUY" end

    if o.decision ~= "AVOID" then
        o.reasons[#o.reasons + 1] = string.format("buy %d at <= %s, relist at %s (reference %s)", o.quantity, Money(o.max_buy),
            Money(o.target), o.reference and Money(o.reference) or "n/a")
        local b = o.basis
        o.reasons[#o.reasons + 1] = string.format("liquidity %s: %s trusted buyers (%s of %d inferred sales) vs %d other sellers + %d your listings at/below target + %d ours + ~%.0f fresh supply",
            o.liquidity, tostring(b.trusted), Pct(p.sales_haircut), conf24, o.competing - (o.competing_own or 0), o.competing_own or 0, o.quantity, b.inflow)
        if o.trend ~= nil and math.abs(o.trend) <= 0.05 then
            o.reasons[#o.reasons + 1] = string.format("price stable (trend %+.0f%%, volatility %.0f%%)", o.trend * 100, (o.volatility or 0) * 100)
        end
        if cons and cons.net >= 0 then o.reasons[#o.reasons + 1] = "conservative scenario still profitable" end
    end
    return o
end

-- the quantity-dependent BUY rules a plan fails, in QTY_RULES order (analyzer._qty_fails)
local function QtyFails(pl, cfg)
    local p, f = cfg.profile, {}
    if LIQ_RANK[pl.liquidity] < LIQ_RANK[p.min_liquidity] then f[#f + 1] = "liquidity" end
    if pl.conservative.net < -p.max_conservative_loss * pl.cost then f[#f + 1] = "deposit_risk" end
    if pl.base.roi < cfg.min_roi then f[#f + 1] = "roi" end
    if pl.base.net < cfg.min_profit then f[#f + 1] = "min_profit" end
    return f
end

-- fewer failed rules, then failing the earlier rules less (liquidity first), then more expected gold
local function CloserToSafe(a, b)
    if #a.fails ~= #b.fails then return #a.fails < #b.fails end
    local fa, fb = {}, {}
    for _, c in ipairs(a.fails) do fa[c] = true end
    for _, c in ipairs(b.fails) do fb[c] = true end
    for _, c in ipairs(QTY_RULES) do
        if (fa[c] or false) ~= (fb[c] or false) then return not fa[c] end
    end
    return a.base.net > b.base.net
end

local function Why(pl)
    local w = {
        liquidity = string.format("liquidity %s (%.2fx)", pl.liquidity, pl.coverage),
        deposit_risk = "conservative loss " .. Money(-pl.conservative.net),
        roi = "ROI " .. Pct(pl.base.roi),
        min_profit = "net " .. Money(pl.base.net),
    }
    local out = {}
    for _, c in ipairs(pl.fails) do out[#out + 1] = w[c] end
    return table.concat(out, ", ")
end

local function Balance(pl) return pl.base.net + pl.conservative.net end  -- analyzer._balance
local function At(pl) return pl.qty .. " units at " .. Money(pl.target) end

-- why this quantity (analyzer._quantity_note, same text)
local function QtyNote(best, top, plans, safe)
    local span = #plans > 1 and (plans[1].qty .. "-" .. plans[#plans].qty) or tostring(plans[1].qty)
    if safe then
        local note = string.format("%s selected: best base + conservative net (%s / %s) of %d plans checked (%s units) within the liquidity, conservative-loss, ROI and profit limits",
            At(best), Money(best.base.net), Money(best.conservative.net), #plans, span)
        if top == best then return note end
        if #top.fails > 0 then return string.format("%s rejected (%s); %s", At(top), Why(top), note) end
        return string.format("%s nets more (%s) but its conservative net is only %s; %s",
            At(top), Money(top.base.net), Money(top.conservative.net), note)
    end
    local note = string.format("no plan of %s units passes the risk limits; %s comes closest (%s)", span, At(best), Why(best))
    if top == best then return note end
    return string.format("%s; %s would net most but fails %s", note, At(top), Why(top))
end

-- why no (quantity, price) pair exists -> category, sentence (analyzer._no_plan_reason)
local function NoPlanReason(levels, costCap, qtyCap, demand, firstMax, cap, share)
    if qtyCap < 1 then
        return "thin_demand", string.format("expected demand %.1f units in the window: %.0f%% of it is under one unit", demand, share * 100)
    end
    if firstMax == nil then
        local l = levels[1]
        local stack = math.max(1, math.floor(l.u / math.max(1, l.n)))
        if math.floor(costCap / l.p) < math.min(stack, l.u) then
            return "over_item_cap", string.format("one stack (%d) of the cheapest listing at %s costs more than the per-item cap %s",
                stack, Money(l.p), Money(costCap))
        end
        return "thin_demand", string.format("one stack (%d) is more than the %d units demand allows", stack, qtyCap)
    end
    if cap ~= nil and firstMax >= cap then
        return "no_margin", string.format("cheapest ask %s is at or above the reference price %s: nothing to buy under what the market recently paid",
            Money(firstMax), Money(cap))
    end
    return "no_price_room", "no relist price above the buy price: the whole ladder would be bought and no reference caps it"
end

-- Live-Only: no history, so no demand, no reference price and no sales evidence. What the ladder alone shows is the
-- gap: buy under the next competitor and undercut it. Never BUY: without sales nothing says it sells in 24h.
local function LiveOnly(o, it, levels, cfg, maxCost)
    o.live_only, o.liquidity, o.data_confidence = true, "UNKNOWN", "LOW"
    o.missing[#o.missing + 1] = "Blackwater history (sales, reference price, trend): Live-Only"
    o.rejections[#o.rejections + 1] = "no_history"
    if it.tier == "slow" or it.tier == "glut" then
        o.risks[#o.risks + 1] = "XE Sells? says " .. it.tier .. " (your own scans)"
        return o
    end
    local costCap = math.min(cfg.max_per_item, maxCost or cfg.max_per_item)
    local best
    for _, pl in ipairs(E.BuyPlans(levels, costCap, math.huge)) do
        local nxt = pl.rest[1]
        if nxt and nxt.p > pl.max then
            local target = nxt.p - 1
            local net = NetAfterCut(target * pl.qty, cfg.ah_fee) - pl.cost
            if not best or net > best.net then best = { pl = pl, target = target, net = net } end
        end
    end
    if not best then
        o.rejections[#o.rejections + 1] = "no_plan"
        o.risks[#o.risks + 1] = "no price gap in the ladder to resell into"
        return o
    end
    local pl = best.pl
    o.quantity, o.cost, o.max_buy, o.target, o.competing = pl.qty, pl.cost, pl.max, best.target, 0
    o.net, o.roi = best.net, Roi(best.net, pl.cost)
    local stack = it.stackable == false and 1 or cfg.post_stack
    local dep = E.DepositCost(pl.qty, it.vendor or 0, stack, cfg)
    o.reasons[#o.reasons + 1] = string.format("ladder gap: buy %d at <= %s, undercut the next listing at %s", pl.qty, Money(pl.max), Money(best.target + 1))
    o.risks[#o.risks + 1] = "net assumes every unit sells: no sales history, so no sell-through or liquidity estimate"
    o.risks[#o.risks + 1] = "deposits at risk if unsold: " .. Money(dep)
    if it.tier then o.reasons[#o.reasons + 1] = "XE Sells? " .. it.tier .. " (your own scans: a floor, not sales)"
    else o.risks[#o.risks + 1] = "XE Sells? unknown" end
    if o.roi >= cfg.min_roi and o.net >= cfg.min_profit then o.decision = "WATCH" end
    return o
end

-- one item -> opportunity (analyzer.analyze + the in-game parts of ingame.annotate)
function E.Analyze(it, cfg, ctx, maxCost)
    local h, now = it.h, ctx.now
    local p = cfg.profile
    local o = {
        id = it.id, name = it.name or ("item " .. it.id), class = it.class, subclass = it.subclass, decision = "AVOID",
        quantity = 0, cost = 0, competing = 0, competing_status = "CURRENT", net = 0, roi = 0, fill = 0, coverage = 0,
        liquidity = "NONE", rejections = {}, reasons = {}, risks = {}, missing = {}, scores = {}, score = 0,
        vendor = it.vendor, sources = h and "XE ladder" or "XE only", ladder_at = it.at or ctx.ladder_at,
    }
    -- only the cheapest MAX_LEVELS are analysed (and saved): competing is exact below the cut
    local levels, cut = Levels(it.ladder, MAX_LEVELS)
    if it.cut and (cut == nil or it.cut < cut) then cut = it.cut end
    local own = it.own and Levels(it.own) or {}
    if it.own == nil then o.missing[#o.missing + 1] = "your existing listings not tracked (MarketLadder older than V1.3): not in competition"
    elseif (it.nown or 0) > 0 then
        o.missing[#o.missing + 1] = string.format("own listings: %d auctions with an unreadable seller counted as other sellers", it.nown)
    end
    o.lowest = levels[1] and levels[1].p or nil
    o.supply = 0
    for _, l in ipairs(levels) do o.supply = o.supply + l.u end
    if #levels == 0 then o.missing[#o.missing + 1] = "price ladder" end

    -- freshness: the ladder is the in-game full scan, the history what Blackwater had when it was exported
    local stamp = it.at or ctx.ladder_at  -- it.at: the item checked live after the scan (ML.Check)
    if stamp == nil or Hours(now - stamp) > cfg.ladder_max_age_hours then o.competing_status = "UNKNOWN" end
    if stamp == nil then
        o.missing[#o.missing + 1] = "data timestamp"; o.unverified = true
    elseif Hours(now - stamp) > cfg.max_age_hours then
        o.unverified = true
        o.risks[#o.risks + 1] = string.format("market data is %.1fh old (stale)", Hours(now - stamp))
    end
    if ctx.scan_warning then o.unverified = true; o.risks[#o.risks + 1] = ctx.scan_warning end

    if not h then
        if #levels == 0 then o.rejections[#o.rejections + 1] = "no_ladder"; return o end
        return LiveOnly(o, it, levels, cfg, maxCost)
    end

    o.conf24, o.poss24, o.conf7, o.poss7 = h.c24, h.p24, h.c7, h.p7
    o.trend, o.volatility = h.tr, h.cv
    if h.c24 == nil then o.missing[#o.missing + 1] = "24h confirmed sales" end
    if it.vendor == nil then o.missing[#o.missing + 1] = "vendor sell value (deposit/downside unknown)" end
    if h.med == nil then o.missing[#o.missing + 1] = "recent price history" end
    if ctx.hist_at ~= nil and Hours(now - ctx.hist_at) > cfg.history_max_age_hours then
        o.unverified = true
        o.risks[#o.risks + 1] = string.format("Blackwater history is %.1fh old (stale)", Hours(now - ctx.hist_at))
    end
    if h.med == nil or #levels == 0 then o.unverified = true end

    -- demand over the holding window (Blackwater sales are inferred, not transactions)
    local scale = cfg.hold_hours / 24
    local conf24, poss24 = h.c24 or 0, h.p24 or 0
    local demand = (conf24 + p.possible_weight * poss24) * scale
    local demandOpt = (conf24 + poss24) * scale
    local trusted = conf24 * p.sales_haircut * scale
    local netInflow = 0
    if h.nw == nil or h.rm == nil then
        o.missing[#o.missing + 1] = "new listing / removal counts (supply inflow unknown)"
    else
        netInflow = math.max(0, h.nw - (h.rm - conf24)) * scale
    end
    local ladderUnits = o.supply

    local function done(reject, d)
        Finish(o, cfg, d or 0, reject)
        if o.quantity > 0 and o.competing_status ~= "CURRENT" then
            local at = stamp and string.format(" (%.0f min old)", (now - stamp) / 60) or ""
            Reject(o, "ladder_unverified", "competing units UNKNOWN: in-game ladder" .. at .. " is not current")
        end
        if o.unverified then o.data_confidence = "LOW"
        elseif o.competing_status ~= "CURRENT" or o.competing_complete == false then o.data_confidence = "MEDIUM"
        else o.data_confidence = "HIGH" end
        return o
    end

    if #levels == 0 then o.risks[#o.risks + 1] = "no buyout listings to buy"; return done("no_ladder") end
    if conf24 + poss24 == 0 then o.risks[#o.risks + 1] = "no meaningful sales evidence in the last 24h"; return done("no_sales") end

    -- the resale price is capped by what the market paid / listed recently
    local refs = {}
    for _, r in ipairs({ h.med or false, h.us3 or false }) do if r and r ~= 0 then refs[#refs + 1] = r end end
    local cap, capOpt
    if #refs > 0 then
        capOpt = round(math.max(unpack(refs)))
        -- the last 24h's asks cap it too, so a falling price is not resold at its older level (only lowers the cap)
        if h.m24 and h.m24 ~= 0 then refs[#refs + 1] = h.m24 end
        cap = round(math.min(unpack(refs)))
    end
    o.reference = cap

    local vendor = it.vendor or 0
    local stack = it.stackable == false and 1 or cfg.post_stack
    local function deposits(u) return E.DepositCost(u, vendor, stack, cfg) end
    local costCap = math.min(cfg.max_per_item, maxCost or cfg.max_per_item)
    local qtyCap = math.floor(demand * p.max_demand_share)

    -- share of fresh supply expected at or below our price, using today's ladder as the price mix
    local function inflowAt(t)
        local below = 0
        for _, l in ipairs(levels) do if l.p <= t then below = below + l.u end end
        return netInflow * below / math.max(1, ladderUnits)
    end
    local function coverageAt(t, competing, qty) return trusted / math.max(1, competing + qty + inflowAt(t)) end
    local falling = o.trend ~= nil and o.trend >= -2 * p.max_downtrend and o.trend < -p.max_downtrend
    local function makePlan(pl, target, competing, tOpt)
        local rest = pl.rest
        local inflow = inflowAt(target)
        local coverage = coverageAt(target, competing, pl.qty)
        local fill = clamp(coverage)
        local unsold = pl.qty - math.floor(pl.qty * fill)
        local sold = pl.qty - unsold
        -- only the units trusted buyers cover sell in the window; the rest are held, valued at vendor price
        local baseNet = NetAfterCut(target * sold, cfg.ah_fee) + vendor * unsold - pl.cost
            - round(deposits(pl.qty) * (1 - fill))
        tOpt = math.max(tOpt or target, target)
        local optNet = NetAfterCut(tOpt * pl.qty, cfg.ah_fee) - pl.cost
        local tCons = rest[1] and math.min(target, rest[1].p - 1) or target
        -- a moderate downtrend is a risk, not a verdict: the cautious case assumes it falls as much again
        if falling then tCons = math.floor(tCons * (1 + o.trend)) end
        local consNet = NetAfterCut(tCons * sold, cfg.ah_fee) + vendor * unsold - deposits(unsold) - pl.cost
        return {
            qty = pl.qty, cost = pl.cost, max = pl.max, target = target, competing = competing, fill = fill,
            coverage = coverage, inflow = inflow,
            base = { price = target, sold = sold, net = baseNet, roi = Roi(baseNet, pl.cost) },
            optimistic = { price = tOpt, sold = pl.qty, net = optNet, roi = Roi(optNet, pl.cost) },
            conservative = { price = tCons, sold = sold, net = consNet, roi = Roi(consNet, pl.cost) },
        }
    end

    -- quantity and target price searched together (analyzer.analyze): every quantity against every relist price above
    -- its buy price; coverage, the quantity rules and the base + conservative balance pick among the pairs
    local plans, firstMax = {}, nil
    for _, pl in ipairs(E.BuyPlans(levels, costCap, qtyCap)) do
        firstMax = firstMax or pl.max
        if cap ~= nil and pl.max >= cap then break end
        local rest = pl.rest
        local tOpt = E.PickTarget(rest, pl.qty, demandOpt, capOpt, own)
        for _, t in ipairs(E.TargetPrices(rest, pl.max, cap)) do
            plans[#plans + 1] = makePlan(pl, t, UnitsAtOrBelow(rest, t) + UnitsAtOrBelow(own, t), tOpt)
        end
    end
    if #plans == 0 then
        o.no_plan_reason, o.risks[#o.risks + 1] = NoPlanReason(levels, costCap, qtyCap, demand, firstMax, cap, p.max_demand_share)
        return done(nil)
    end

    -- best base + conservative net (then base) among the quantities that pass every quantity rule; none does: the one
    -- closest to passing (fewest failed rules, liquidity first). The first plan wins ties, as Python's max()/min().
    local best, top, anySafe = nil, nil, false
    for _, pl in ipairs(plans) do
        pl.liquidity = E.LiquidityClass(round(pl.coverage * 1000) / 1000, conf24)
        pl.fails = QtyFails(pl, cfg)
        if #pl.fails == 0 then anySafe = true end
        if not top or pl.base.net > top.base.net then top = pl end
    end
    for _, pl in ipairs(plans) do
        if anySafe then
            if #pl.fails == 0 and (not best or Balance(pl) > Balance(best)
                or (Balance(pl) == Balance(best) and pl.base.net > best.base.net)) then best = pl end
        elseif not best or CloserToSafe(pl, best) then best = pl end
    end
    o.qty_note = QtyNote(best, top, plans, anySafe)
    o.quantity, o.cost, o.max_buy, o.target, o.competing = best.qty, best.cost, best.max, best.target, best.competing
    o.competing_own = UnitsAtOrBelow(own, best.target)
    o.competing_complete = cut == nil or best.target < cut
    o.own_tracked = it.own ~= nil
    o.net, o.roi, o.fill = best.base.net, best.base.roi, best.fill
    o.scenarios = { optimistic = best.optimistic, base = best.base, conservative = best.conservative }
    o.coverage = round(best.coverage * 1000) / 1000
    o.basis = { trusted = round(trusted * 10) / 10, inflow = round(best.inflow * 10) / 10, net_inflow = round(netInflow * 10) / 10 }
    return done(nil, demand)
end

-- liquidity- and risk-adjusted expected gold (Opportunity.rank_value)
function E.Rank(o) return o.net * o.fill * o.score end

local function ByRank(a, b)
    local ra, rb = E.Rank(a), E.Rank(b)
    if ra ~= rb then return ra > rb end
    if a.net ~= b.net then return a.net > b.net end
    return a.id < b.id
end

-- the budget (allocator.allocate): the best BUYs that fit, at most max_per_group per class+subclass; the rest ranked
function E.Allocate(items, opps, cfg, ctx)
    local byId = {}
    for _, it in ipairs(items) do byId[it.id] = it end
    local buys = {}
    for _, o in ipairs(opps) do if o.decision == "BUY" then buys[#buys + 1] = o end end
    table.sort(buys, ByRank)
    local picked, groups, spent, pickedIds = {}, {}, 0, {}
    for _, o in ipairs(buys) do
        if #picked >= cfg.top then break end
        local g = (o.class or "") .. "/" .. (o.subclass or "")
        if (groups[g] or 0) >= cfg.max_per_group then
            Reject(o, "correlated", "skipped: correlated with already selected items in the same category")
        else
            local room = cfg.budget - spent
            if o.cost > room then
                local smaller = E.Analyze(byId[o.id], cfg, ctx, room)
                if smaller.decision ~= "BUY" then
                    Reject(o, "budget", "skipped: does not fit the remaining budget")
                    o = nil
                else
                    for i, x in ipairs(opps) do if x == o then opps[i] = smaller end end
                    o = smaller
                end
            end
            if o then
                picked[#picked + 1] = o
                pickedIds[o.id] = true
                groups[g] = (groups[g] or 0) + 1
                spent = spent + o.cost
            end
        end
    end
    local others = {}
    for _, o in ipairs(opps) do
        if not pickedIds[o.id] then
            if o.decision == "BUY" then Reject(o, "rank", "not selected: lower risk-adjusted rank or top-N limit reached") end
            others[#others + 1] = o
        end
    end
    table.sort(others, ByRank)
    return picked, others, spent
end

-- the panel's list: the picked BUYs, then the best WATCH (with history before Live-Only), up to cfg.top
function E.Top(picked, others, n)
    local out = {}
    for _, o in ipairs(picked) do out[#out + 1] = o end
    for _, liveOnly in ipairs({ false, true }) do
        for _, o in ipairs(others) do
            if #out >= n then return out end
            if o.decision == "WATCH" and (o.live_only == true) == liveOnly then out[#out + 1] = o end
        end
    end
    return out
end

return E
