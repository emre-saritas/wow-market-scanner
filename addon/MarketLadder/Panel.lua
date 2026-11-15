-- Market Ladder: the Opportunities tab inside XE Auction (XE's A.RegisterTab: a tab of our own beside XE's, XE's
-- files untouched), drawn with XE's own UI kit (NS.UI: its themes, rows, captions, scroll, money) so it reads as
-- part of XE. Three parts, top to bottom:
--   Market status: realm, scan / history age, analysed, gold, BUY count, the Refresh button, a progress bar
--   Opportunities: pages of 5 (more when the detail is folded), caption click sorts, right-click filters. Wide: every column. Narrow (XE's 520 window, a small
--     UI Scale): Buy, Target and ROI leave the table for the detail, so the item name stays readable.
--   Detail: the verdict line, Trade plan | Market analysis, then the engine's own reasons, risks and missing data
-- The panel shows what the engine decided; it computes no decision, risk or confidence of its own. It never buys:
-- "Show in XE Buy" only searches XE's list.

local ML = MarketLadder
local NS = _G.XEQoL
local UI = NS and NS.UI
local A = NS and NS.Auction
local M = UI and UI.M

-- WIDE_MIN: every column (534) + the icon (34) + ~160 for the name; XE's docked panel is ~790 wide, its window ~510
local TOP_N, ROW_H, WIDE_MIN = 5, 24, 730
-- left to right; wide = only in the wide layout (the detail always has them)
local COLS = {
    { key = "buy", w = 52, align = "RIGHT", font = "num", color = "text", label = "Buy", wide = true },
    { key = "qty", w = 32, align = "RIGHT", font = "num", color = "text", label = "Qty" },
    { key = "cost", w = 58, align = "RIGHT", font = "num", color = "text", label = "Cost" },
    { key = "target", w = 52, align = "RIGHT", font = "num", color = "text", label = "Target", wide = true },
    { key = "net", w = 58, align = "RIGHT", font = "num", color = "text", label = "Net profit" },
    { key = "roi", w = 34, align = "RIGHT", font = "num", color = "text", label = "ROI", wide = true },
    { key = "comp", w = 48, align = "RIGHT", font = "num", color = "text", label = "Comp." },
    { key = "risk", w = 46, align = "LEFT", font = "small", color = "dim", label = "Risk" },
    { key = "conf", w = 50, align = "LEFT", font = "small", color = "dim", label = "Conf." },
    { key = "dec", w = 46, align = "LEFT", font = "chip", color = "text", label = "Decision" },
}
local GAP = 6                                   -- XE's column gap (UI.lua K.Columns)
local DEC_TOKEN = { BUY = "good", WATCH = "warning", AVOID = "danger" }
local DEC_RAIL = { BUY = "ok", WATCH = "warn", AVOID = "danger" }
-- favourable / neutral / unfavourable, the same three colours for both metrics
local RISK_TOKEN = { LOW = "good", MEDIUM = "dim", HIGH = "warning" }
local CONF_TOKEN = { HIGH = "good", MEDIUM = "dim", LOW = "warning" }
-- right-click filters: the values a caption cycles through (then off)
local FILTER = { risk = { "LOW", "MEDIUM", "HIGH", "UNKNOWN" }, conf = { "HIGH", "MEDIUM", "LOW", "UNKNOWN" }, dec = { "BUY", "WATCH", "CHECK" } }
local RANK = { LOW = 1, MEDIUM = 2, HIGH = 3, AVOID = 1, CHECK = 2, WATCH = 3, BUY = 4 }
-- the engine's rule categories, most important first (wow_market/scan.py REJECTION_ORDER), in plain words
local ORDER = { "no_ladder", "no_sales", "no_plan", "stale_data", "roi", "min_profit", "liquidity", "trend",
    "deposit_risk", "rare_buyer", "no_history", "ladder_unverified", "ladder_truncated", "correlated", "budget", "rank" }
local WHY = {
    no_ladder = "Nothing listed to buy right now", no_sales = "No recent market activity",
    no_plan = "Excess competing inventory: no profitable resale price", stale_data = "Unverified market data (old or incomplete)",
    roi = "Net ROI below minimum", min_profit = "Net profit below minimum", liquidity = "Insufficient liquidity for this quantity",
    trend = "Declining market price", deposit_risk = "High deposit risk if unsold", rare_buyer = "Relies on rare buyers",
    no_history = "No Blackwater history (Live-Only)", ladder_unverified = "Competing stock unverified: scan too old",
    ladder_truncated = "Competing stock incomplete: target past the saved price ladder",
    correlated = "Similar item already selected", budget = "Does not fit the remaining budget",
    rank = "Ranked below the selected BUYs (top 5 limit)",
}
-- a WATCH row's next step; the first group with a category wins (a falling price outranks "buy fewer")
local NEXT = {
    { { "roi", "min_profit", "no_plan" }, "Profit too thin for the risk: skip it." },
    { { "trend" }, "Price is falling: wait for a refresh that no longer shows the downtrend." },
    { { "stale_data", "ladder_unverified", "ladder_truncated", "no_history" },
        "The data cannot confirm it now: click the row for a live check, or Refresh after the scan wait." },
    { { "liquidity", "deposit_risk", "rare_buyer" }, "Small test only: fewer units than planned, listed at the target." },
    { { "correlated", "budget", "rank" }, "Passes every rule, left out only by budget, category or the top 5: buy it if your gold allows." },
}
local ACTIVITY_TIP = "Blackwater infers these from listings that disappeared between its scans: \"higher-confidence\" when a listing vanished well before it ran out, \"possible\" when it could also have been cancelled or expired. They are not auction house transaction records."

local function Hex(token) return "|c" .. NS.ThemeHex(token) end
local function Tok(token, s) return Hex(token) .. s .. "|r" end
-- money: 2 units, 1 from 100g up (gold only), so a big value never runs out of its column
local function Gold(c, units)
    if c == nil then return Tok("faint", "N/A") end
    return UI.MoneyText(c, units or (math.abs(c) >= 1000000 and 1 or 2))
end
local function Num(n) return (rawget(_G, "BreakUpLargeNumbers") or tostring)(n) end
local function Clock(t) return t and date("%H:%M", t) or "--:--" end
local function Age(t)
    if not t then return "never" end
    local m = math.max(0, math.floor((time() - t) / 60))
    if m < 60 then return m .. " min" end
    if m < 48 * 60 then return string.format("%.1f h", m / 60) end
    return math.floor(m / 1440) .. " d"
end
local function Pct(x) return x and string.format("%.0f%%", x * 100) or "N/A" end
local function Market(key)
    local region, rules, faction = tostring(key or ""):match("^(%S+) (%S+)%-(%S+)$")
    if not region then return tostring(key or "?") end
    return region .. " " .. faction .. "  " .. Tok("faint", "|") .. "  " .. (rules == "PvE" and "Normal PvE" or rules)
end
-- Blackwater's sales are inferred: the engine's words, said so
local function Wording(s) return (s:gsub("confirmed sales", "higher-confidence inferred sales")) end

-- the engine's values as shown; the formatting is the only work done here
local V = {}
function V.Risk(o) return o.risk_label and o.risk_label:upper() or "UNKNOWN" end
function V.Conf(o) return o.data_confidence or "UNKNOWN" end
-- competing units at or below the target, from the live in-game ladder only: UNKNOWN when it is not current,
-- ">= N" when the target is past the saved (cut) ladder. part: "other" / "own" for the split, nil for the total.
function V.Comp(o, part)
    if (o.quantity or 0) == 0 then return "N/A" end
    if o.competing_status ~= "CURRENT" or o.competing == nil then return "UNKNOWN" end
    local own = o.competing_own or 0
    if part == "own" then return o.own_tracked and Num(own) or "UNKNOWN" end
    local n = part == "other" and o.competing - own or o.competing
    return (o.competing_complete == false and ">= " or "") .. Num(n)
end
-- the engine's rule categories in importance order -> { label, ... }
function V.Reasons(o)
    local has, out = {}, {}
    for _, r in ipairs(o.rejections or {}) do has[r] = true end
    for _, k in ipairs(ORDER) do if has[k] then out[#out + 1] = WHY[k] end end
    return out
end
function V.Next(o)
    if o.decision ~= "WATCH" then return nil end
    local has = {}
    for _, r in ipairs(o.rejections or {}) do has[r] = true end
    for _, g in ipairs(NEXT) do
        for _, k in ipairs(g[1]) do if has[k] then return g[2] end end
    end
    return nil
end
-- lowest unit price that gets the cost back after the house cut (deposits are refunded on a sale)
function V.BreakEven(o, fee)
    if (o.quantity or 0) == 0 or not o.cost or not fee then return nil end
    return math.ceil(o.cost / o.quantity / (1 - fee))
end
-- one line: the decision and its main reason (BUY: what it rests on)
function V.Verdict(o)
    local dec = Tok(DEC_TOKEN[o.decision] or "text", o.decision) .. " - "
    if o.decision == "BUY" then
        local why = { string.lower(o.liquidity or "?") .. " liquidity" }
        if o.trend and math.abs(o.trend) <= 0.05 then why[#why + 1] = "stable price" end
        why[#why + 1] = Pct(o.roi) .. " net ROI"
        local c = o.scenarios and o.scenarios.conservative
        if c and c.net >= 0 then why[#why + 1] = "still profitable if it sells slowly" end
        return dec .. table.concat(why, ", ") .. "."
    end
    local rs = V.Reasons(o)
    local main = rs[1] or "no plan passed the rules"
    local more = #rs > 1 and Tok("faint", string.format("  (+%d more)", #rs - 1)) or ""
    if o.decision == "WATCH" and (o.net or 0) > 0 then
        return dec .. "Profit potential exists, but " .. main:sub(1, 1):lower() .. main:sub(2) .. "." .. more
    end
    return dec .. main .. "." .. more
end

-- item icon / quality / link from the client's cache; an uncached item is asked for and drawn when it arrives
local facts = {}
local GetInfo = (C_Item and C_Item.GetItemInfo) or rawget(_G, "GetItemInfo")
local function Facts(id)
    local f = facts[id]
    if f then return f end
    local ok, _, link, q, _, _, _, _, _, _, icon = pcall(GetInfo, id)
    if ok and link then f = { link = link, q = q, icon = icon }; facts[id] = f; return f end
    if C_Item and C_Item.RequestLoadItemDataByID then pcall(C_Item.RequestLoadItemDataByID, id) end
    return nil
end

-- a mouse zone over a text (a caption, a cell) with a tooltip: lines = { title, line, ... } or a function -> lines
local function TipZone(parent, over, lines)
    local z = CreateFrame("Button", nil, parent)
    z:SetAllPoints(over)
    z:SetScript("OnEnter", function(self)
        local L = type(lines) == "function" and lines(self) or lines
        if not L then return end
        GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
        GameTooltip:SetText(L[1], 1, 1, 1)
        for i = 2, #L do GameTooltip:AddLine(L[i], nil, nil, nil, true) end
        GameTooltip:Show()
    end)
    z:SetScript("OnLeave", function() GameTooltip:Hide() end)
    return z
end

local function Build(page)
    local P = { rows = {}, shown = nil, selected = nil, page = 1, per = TOP_N, sort = nil, filter = {}, folded = false, wide = true, V = V }

    -- an opaque face: nothing of the house's own page or XE's shows through
    local bg = page:CreateTexture(nil, "BACKGROUND", nil, -8)
    bg:SetAllPoints()
    UI.Fill(bg, "bg", 1)

    ------------------------------------------------------------------
    -- Market status
    ------------------------------------------------------------------
    local head = CreateFrame("Frame", nil, page)
    head:SetPoint("TOPLEFT", page, "TOPLEFT", M.pad, -M.pad)
    head:SetPoint("TOPRIGHT", page, "TOPRIGHT", -M.pad, -M.pad)
    head:SetHeight(64)
    P.market = UI.Text(head, "head", "heading")
    P.market:SetPoint("TOPLEFT", head, "TOPLEFT", 0, -2)
    P.market:SetJustifyH("LEFT")
    P.market:SetWordWrap(false)
    P.refresh = UI.Button(head, "Refresh Opportunities", "primary")
    P.refresh:SetPoint("TOPRIGHT", head, "TOPRIGHT", 0, 0)
    P.refresh:SetScript("OnClick", function() ML.Refresh() end)
    UI.Tip(P.refresh, "Refresh Opportunities", "Runs XE's full scan (the house allows one every 15 minutes), reads every price level and ranks the flips on live prices. Between scans it analyses the last scan again. It never buys.", "ANCHOR_BOTTOM")
    -- XE's own Quick scan button (any time, class by class): its label and state are XE's, read each second
    if A.ScanClick and A.ScanButton then
        P.quick = UI.Button(head, "Quick scan")
        P.quick:SetPoint("RIGHT", P.refresh, "LEFT", -6, 0)
        P.quick:SetScript("OnClick", function() A.ScanClick() end)
        UI.Tip(P.quick, "Quick scan", "XE's Quick scan: each item's lowest price now, any time (no 15 min wait). Levels bought since the full scan drop out at once; an item listed cheaper since then says so - click its row for a live check.", "ANCHOR_BOTTOM")
    end
    -- the most gold put into one item: typed here, Enter re-analyses (the history ships every price; this picks)
    P.cap = UI.MoneyBox(head, { small = true })
    P.cap:SetPoint("RIGHT", P.quick or P.refresh, "LEFT", -12, 0)
    P.cap:SetCopper(ML.MaxPerItem())
    P.cap.onEnter = function(c) if c then ML.SetMaxPerItem(c) else P.cap:SetCopper(ML.MaxPerItem()) end end
    P.capLabel = UI.Text(head, "small", "dim")
    P.capLabel:SetPoint("RIGHT", P.cap, "LEFT", -6, 0)
    P.capLabel:SetText("Max per item")
    TipZone(head, P.capLabel, { "Max per item", "The most gold one flip may cost (and the highest unit price it can buy at). Type it and press Enter: the list is analysed again. Saved for this account." })
    P.market:SetPoint("RIGHT", P.capLabel, "LEFT", -8, 0)
    -- the facts: a small caption over each value, in one line
    local FACTS = { { "scan", "Last scan" }, { "hist", "Blackwater history" }, { "analysed", "Analysed" }, { "gold", "Gold / budget" }, { "buy", "BUY" } }
    P.facts = {}
    local prev
    for _, f in ipairs(FACTS) do
        local cell = CreateFrame("Frame", nil, head)
        cell:SetHeight(28)
        if prev then cell:SetPoint("TOPLEFT", prev, "TOPRIGHT", 0, 0) else cell:SetPoint("TOPLEFT", head, "TOPLEFT", 0, -24) end
        cell.cap = UI.Text(cell, "cap", "faint")
        cell.cap:SetPoint("TOPLEFT", cell, "TOPLEFT", 0, 0)
        cell.cap:SetText(string.upper(f[2]))
        cell.val = UI.Text(cell, "body", "text")
        cell.val:SetPoint("TOPLEFT", cell.cap, "BOTTOMLEFT", 0, -2)
        cell.val:SetPoint("RIGHT", cell, "RIGHT", -6, 0)
        cell.val:SetJustifyH("LEFT")
        cell.val:SetWordWrap(false)
        P.facts[f[1]] = cell
        prev = cell
    end
    -- the cells share the width (UI Scale, docked or not): set on every size change
    head:SetScript("OnSizeChanged", function(self, w)
        local each = math.floor((w or 400) / #FACTS)
        for _, f in ipairs(FACTS) do P.facts[f[1]]:SetWidth(each) end
    end)
    P.msg = UI.Text(page, "small", "dim")
    P.msg:SetPoint("TOPLEFT", head, "BOTTOMLEFT", 0, -2)
    P.msg:SetPoint("RIGHT", page, "RIGHT", -M.pad, 0)
    P.msg:SetJustifyH("LEFT")
    P.msg:SetWordWrap(false)
    P.bar = UI.Bar(page, "accent", 3)
    P.bar:SetPoint("TOPLEFT", P.msg, "BOTTOMLEFT", 0, -3)
    P.bar:SetPoint("RIGHT", page, "RIGHT", -M.pad, 0)
    P.bar:Hide()

    ------------------------------------------------------------------
    -- Opportunities
    ------------------------------------------------------------------
    local band = CreateFrame("Frame", nil, page)
    band:SetPoint("TOPLEFT", P.bar, "BOTTOMLEFT", -M.pad, -6)
    band:SetPoint("RIGHT", page, "RIGHT", 0, 0)
    band:SetHeight(20)
    P.banner = UI.Text(band, "body", "textHi")
    P.banner:SetPoint("LEFT", band, "LEFT", M.pad, 0)
    -- the pager: < 1 / 3 >, pages of as many rows as the list has room for
    P.next = UI.Button(band, ">", nil, true)
    P.next:SetPoint("RIGHT", band, "RIGHT", -M.pad, 0)
    P.next:SetScript("OnClick", function() P.Page(1) end)
    P.pageTxt = UI.Text(band, "small", "dim")
    P.pageTxt:SetPoint("RIGHT", P.next, "LEFT", -6, 0)
    P.prev = UI.Button(band, "<", nil, true)
    P.prev:SetPoint("RIGHT", P.pageTxt, "LEFT", -6, 0)
    P.prev:SetScript("OnClick", function() P.Page(-1) end)
    function P.Page(d) P.page = P.page + d; P.Table(true) end
    P.banner:SetPoint("RIGHT", P.prev, "LEFT", -8, 0)
    P.banner:SetJustifyH("LEFT")
    P.banner:SetWordWrap(false)

    P.caps = UI.Caps(page, { name = "Item", icon = true, cols = COLS })
    P.caps:SetPoint("TOPLEFT", band, "BOTTOMLEFT", 0, -2)
    P.caps:SetPoint("RIGHT", page, "RIGHT", -(M.scrollW + 2), 0)
    -- what the less obvious captions mean; every caption sorts on a click, Risk / Conf. / Decision filter on a right-click
    local CAP_TIP = {
        cost = "What the planned quantity costs at the listed prices: the gold you put in.",
        comp = "Units at or below the target price after your purchase (other players' plus your existing listings), from the live in-game scan. UNKNOWN when the scan is too old to count them, >= when the target is past the saved price ladder. Not the same as everything listed.",
        risk = "Price, liquidity and capital-loss risk of the plan (the engine's risk score).",
        conf = "How far the data can be trusted: freshness, verification and source (in-game scan, Blackwater history).",
    }
    function P.Caption()
        for _, c in ipairs(COLS) do
            local s = string.upper(c.label)
            if P.filter[c.key] then s = s .. ":" .. P.filter[c.key]:sub(1, 3) end
            if P.sort and P.sort.key == c.key then s = s .. (P.sort.desc and " v" or " ^") end
            P.caps.cols[c.key]:SetText(s)
        end
    end
    for _, c in ipairs(COLS) do
        local L = { c.label }
        if CAP_TIP[c.key] then L[2] = CAP_TIP[c.key] end
        L[#L + 1] = Tok("dim", "Click: sort (high first, low first, off)." .. (FILTER[c.key] and "  Right-click: show only one value." or ""))
        local z = TipZone(P.caps, P.caps.cols[c.key], L)
        z:RegisterForClicks("LeftButtonUp", "RightButtonUp")
        z:SetScript("OnClick", function(_, button)
            if button == "RightButton" then P.Filter(c.key) else P.Sort(c.key) end
        end)
    end
    function P.Sort(key)
        local s = P.sort
        P.sort = (not s or s.key ~= key) and { key = key, desc = true } or s.desc and { key = key, desc = false } or nil
        P.page = 1; P.Caption(); P.Table(true)
    end
    -- next value of the column's list, after the last one: no filter
    function P.Filter(key)
        local vals, cur, nxt = FILTER[key], P.filter[key], nil
        if not vals then return end
        if not cur then nxt = vals[1] else for i, v in ipairs(vals) do if v == cur then nxt = vals[i + 1] end end end
        P.filter[key] = nxt
        P.page = 1; P.Caption(); P.Table(true)
    end
    P.list = UI.Scroll(page)
    P.list.step = ROW_H * 2
    P.empty = UI.Text(P.list.content, "body", "dim")
    P.empty:SetPoint("TOPLEFT", P.list.content, "TOPLEFT", M.pad, -8)
    P.empty:SetPoint("RIGHT", P.list.content, "RIGHT", -M.pad, 0)
    P.empty:SetJustifyH("LEFT")

    -- the columns placed for the layout: wide every column, narrow without the wide-only ones (the name gets the rest)
    local function Place(f)
        local x = -GAP
        for i = #COLS, 1, -1 do
            local c, fs = COLS[i], f.cols[COLS[i].key]
            local on = P.wide or not c.wide
            fs:SetShown(on)
            if on then
                fs:ClearAllPoints()
                fs:SetPoint("RIGHT", f, "RIGHT", x, 0)
                x = x - c.w - GAP
            end
        end
        f.name:SetPoint("RIGHT", f, "RIGHT", x, 0)
    end
    P.Place = Place

    local function RowClick(r)
        if not r.o then return end
        local f = Facts(r.o.id)
        -- (shift-click: the item's link into the chat box, as everywhere in the game)
        if IsModifiedClick and IsModifiedClick("CHATLINK") and f and ChatEdit_InsertLink then ChatEdit_InsertLink(f.link) return end
        P.selected = r.o.id
        -- its listings now: the scan may be minutes old (the cheap ones bought since); analysed again on the answer
        if ML.Check then ML.Check(r.o.id) end
        P.Table(false)
        P.Detail()
    end
    -- the decision cell's tooltip: why, the main reason first, then the engine's own words
    local function DecisionTip(r)
        local o = r.o
        if not o then return nil end
        local L = { o.decision }
        if o.decision == "BUY" then
            L[2] = V.Verdict(o):gsub("^.- %- ", "")
        else
            for i, w in ipairs(V.Reasons(o)) do L[#L + 1] = i .. ". " .. w end
        end
        local n = 0
        for _, risk in ipairs(o.risks or {}) do
            if n == 4 then break end
            n = n + 1
            L[#L + 1] = Tok("dim", "- " .. Wording(risk))
        end
        return L
    end

    local function Row(i)
        local r = P.rows[i]
        if r then return r end
        r = UI.Row(P.list.content, { icon = true, tall = true, cols = COLS })
        r:SetPoint("TOPLEFT", P.list.content, "TOPLEFT", 0, -(i - 1) * ROW_H)
        r:SetPoint("RIGHT", P.list.content, "RIGHT", 0, 0)
        r:RegisterForClicks("LeftButtonUp")
        r:SetScript("OnClick", RowClick)
        -- the game's own item tooltip
        r.onEnter = function(self)
            if not self.o then return end
            GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
            if not pcall(GameTooltip.SetItemByID, GameTooltip, self.o.id) then GameTooltip:SetText(self.o.name) end
            GameTooltip:Show()
        end
        r.onLeave = function() GameTooltip:Hide() end
        local z = TipZone(r, r.cols.dec, function() return DecisionTip(r) end)
        z:SetScript("OnClick", function() RowClick(r) end)
        z:HookScript("OnEnter", function() r:LockHighlight() end)
        z:HookScript("OnLeave", function() r:UnlockHighlight() end)
        Place(r)
        P.rows[i] = r
        return r
    end

    ------------------------------------------------------------------
    -- Detail
    ------------------------------------------------------------------
    -- XE's own fold header: folded, the detail hides and the list takes its room (more rows per page)
    P.dHead = UI.SectionHeader(page, { fold = true, cols = {} })
    P.dHead:SetTitle("Details")
    P.detail = UI.Scroll(page)
    P.detail:SetPoint("TOPLEFT", P.dHead, "BOTTOMLEFT", 0, -4)
    P.detail:SetPoint("BOTTOMRIGHT", page, "BOTTOMRIGHT", 0, 4)
    function P.Fold(folded)
        P.folded = folded
        P.list:ClearAllPoints(); P.dHead:ClearAllPoints()
        P.list:SetPoint("TOPLEFT", P.caps, "BOTTOMLEFT", 0, 0)
        P.list:SetPoint("RIGHT", page, "RIGHT", 0, 0)
        if folded then
            P.dHead:SetPoint("BOTTOMLEFT", page, "BOTTOMLEFT", 0, 4)
            P.list:SetPoint("BOTTOM", P.dHead, "TOP", 0, 4)
        else
            P.list:SetHeight(ROW_H * TOP_N)
            P.dHead:SetPoint("TOPLEFT", P.list, "BOTTOMLEFT", 0, -4)
        end
        P.dHead:SetPoint("RIGHT", page, "RIGHT", 0, 0)
        P.detail:SetShown(not folded)
    end
    P.dHead.onToggle = function(folded) P.Fold(folded); P.Table(true) end
    P.Fold(false)
    local dc = P.detail.content
    P.dTitle = UI.Text(dc, "head", "textHi")
    P.dTitle:SetPoint("TOPLEFT", dc, "TOPLEFT", M.pad, -4)
    P.dTitle:SetJustifyH("LEFT")
    P.dTitle:SetWordWrap(false)
    P.search = UI.Button(dc, "Show in XE Buy", nil, true)
    P.search:SetPoint("TOPRIGHT", dc, "TOPRIGHT", -M.pad, -2)
    P.search:SetScript("OnClick", function() P.ShowInXE() end)
    UI.Tip(P.search, "Show in XE Buy", "Opens XE Buy searched for this item: its price, the buy bar. Buying stays your click.", "ANCHOR_BOTTOM")
    P.dTitle:SetPoint("RIGHT", P.search, "LEFT", -8, 0)
    -- the verdict: the decision and its main reason, above everything else
    P.verdict = UI.Text(dc, "body", "textHi")
    P.verdict:SetPoint("TOPLEFT", P.dTitle, "BOTTOMLEFT", 0, -6)
    P.verdict:SetPoint("RIGHT", dc, "RIGHT", -M.pad, 0)
    P.verdict:SetJustifyH("LEFT")

    -- two columns of label / value lines
    local function Section(title)
        local s = { lines = {} }
        s.cap = UI.Text(dc, "cap", "faint")
        s.cap:SetText(string.upper(title))
        return s
    end
    P.plan = Section("Trade plan")
    P.mkt = Section("Market analysis")
    local function Line(s, i)
        local l = s.lines[i]
        if l then return l end
        l = { k = UI.Text(dc, "small", "dim"), v = UI.Text(dc, "num", "text") }
        l.k:SetJustifyH("LEFT"); l.v:SetJustifyH("RIGHT")
        l.k:SetWordWrap(false); l.v:SetWordWrap(false)
        -- (a line may explain itself on hover: l.tip)
        l.zone = TipZone(dc, l.k, function() return l.tip end)
        l.zone:ClearAllPoints()
        l.zone:SetPoint("TOPLEFT", l.k, "TOPLEFT")
        l.zone:SetPoint("BOTTOMRIGHT", l.v, "BOTTOMRIGHT")
        s.lines[i] = l
        return l
    end
    P.why = UI.Text(dc, "small", "text")
    P.why:SetJustifyH("LEFT")
    P.why:SetJustifyV("TOP")

    -- lay the detail out for the content's width (it changes with UI Scale and docking)
    local function Lay(s, left, w, top)
        s.cap:ClearAllPoints()
        s.cap:SetPoint("TOPLEFT", dc, "TOPLEFT", left, top)
        local y = top - 14
        for _, l in ipairs(s.lines) do
            l.k:ClearAllPoints(); l.v:ClearAllPoints()
            l.k:SetPoint("TOPLEFT", dc, "TOPLEFT", left, y)
            l.k:SetWidth(w * 0.5)
            l.v:SetPoint("TOPRIGHT", dc, "TOPLEFT", left + w, y)
            l.v:SetWidth(w * 0.5)
            y = y - 15
        end
        return y
    end
    function P.Layout()
        local w = dc:GetWidth() or 400
        local top = -(10 + (P.dTitle:GetStringHeight() or 14) + 6 + (P.verdict:GetStringHeight() or 14) + 8)
        local half = math.floor((w - 3 * M.pad) / 2)
        local y1 = Lay(P.plan, M.pad, half, top)
        local y2 = Lay(P.mkt, 2 * M.pad + half, half, top)
        P.why:ClearAllPoints()
        P.why:SetPoint("TOPLEFT", dc, "TOPLEFT", M.pad, math.min(y1, y2) - 8)
        P.why:SetWidth(math.max(50, w - 2 * M.pad))
        P.detail:SetContentHeight(-math.min(y1, y2) + 16 + (P.why:GetStringHeight() or 0))
    end
    dc:SetScript("OnSizeChanged", function() P.Layout() end)

    -- the table's layout follows the width the list really has (docked or XE's window, UI Scale)
    function P.Resize(w)
        local wide = (w or 0) >= WIDE_MIN
        if wide == P.wide then return end
        P.wide = wide
        Place(P.caps)
        for _, r in ipairs(P.rows) do Place(r) end
    end
    P.list:HookScript("OnSizeChanged", function(_, w, h)
        P.Resize(w)
        -- (folded or unfolded: the page holds the rows that fit, never fewer than the top 5)
        local per = math.max(TOP_N, math.floor((h or 0) / ROW_H))
        if per ~= P.per then P.per = per; P.Table(true) end
    end)

    local function Fill(s, list)
        for i, kv in ipairs(list) do
            local l = Line(s, i)
            l.k:SetText(kv[1]); l.v:SetText(kv[2]); l.tip = kv[3]
            l.k:Show(); l.v:Show(); l.zone:SetShown(kv[3] ~= nil)
        end
        for i = #list + 1, #s.lines do s.lines[i].k:Hide(); s.lines[i].v:Hide(); s.lines[i].zone:Hide() end
    end

    local function Find(id)
        local res = ML.result
        for _, o in ipairs(res and res.list or {}) do if o.id == id then return o end end
        for _, o in ipairs(res and res.check or {}) do if o.id == id then return o end end
        return nil
    end
    P.Find = Find

    -- the detail's two columns, as label / value pairs (the tests read them)
    function P.DetailLines(o)
        local planned = (o.quantity or 0) > 0
        local net = planned and Tok(o.net >= 0 and "good" or "danger", (o.net < 0 and "-" or "") .. UI.MoneyText(math.abs(o.net), 3, nil, true)) or "N/A"
        local plan = {
            { "Buy up to (max unit price)", planned and Gold(o.max_buy, 3) or "N/A",
                { "Buy up to", "The highest unit price you pay: buy every listing from the cheapest up to this price. What you pay on average is the next line." } },
            { "Average unit cost", planned and Gold(math.floor(o.cost / o.quantity + 0.5), 3) or "N/A" },
            { "Quantity", planned and Num(o.quantity) or "N/A" },
            { "Total cost", planned and Gold(o.cost, 3) or "N/A" },
            { "Target sell price", Gold(o.target, 3) },
            { "Break-even sell price", planned and Gold(V.BreakEven(o, ML.result and ML.result.fee), 3) or "N/A",
                { "Break-even", "The lowest unit price that gets your cost back after the house cut. Deposits are refunded when it sells." } },
            { "Expected net profit", net },
            { "Net ROI", planned and Pct(o.roi) or "N/A" },
        }
        -- supply: the live in-game ladder; the saved ladder keeps the 40 cheapest price levels, so a full one is "at least"
        local atLeast = ML.live and ML.live.cut and ML.live.cut[o.id] and ">= " or ""
        local supply = o.supply and (atLeast .. Num(o.supply)) or "UNKNOWN"
        local remaining = o.supply and (atLeast .. Num(math.max(0, o.supply - (o.quantity or 0)))) or "UNKNOWN"
        local res = ML.result
        local src = res and res.ladder_at and ((res.source == "Fletch" and "Fletch Market " or "XE scan ") .. Clock(res.ladder_at) .. ", " .. Age(res.ladder_at)) or "UNKNOWN"
        local c = ML.checks and ML.checks[o.id]
        if o.live_from and o.ladder_at then src = "Live, " .. (o.live_from == "you" and "your" or (tostring(o.live_from) .. "'s")) .. " item page " .. Clock(o.ladder_at) .. ", " .. Age(o.ladder_at) end
        if c and c.state == "searching" then src = Tok("dim", "checking live...")
        elseif c and c.state == "done" then src = "Live check " .. Clock(c.at) .. ", " .. Age(c.at)
        elseif c and c.state == "failed" then src = src .. Tok("warning", " (live check failed)") end
        local activity = o.conf24 and string.format("%s / %s", Num(o.conf24), Num(o.poss24 or 0)) or "UNKNOWN"
        local mkt = {
            { "Current supply (listed)", supply, { "Current supply", "Other players' units listed now in the live in-game scan (your own auctions left out)." } },
            { "Remaining after purchase", remaining },
            { "Competition at/below target", V.Comp(o), { "Competition", "Units at or below your target price after your purchase - the ones that sell before yours: other players' plus your existing listings. UNKNOWN when the scan is too old to count them, >= when the target is past the saved price ladder (no BUY then)." } },
            { "  Other sellers", V.Comp(o, "other") },
            { "  Your existing listings", V.Comp(o, "own"), { "Your existing listings", "Your own auctions at or below the target, from the same scan: never in the buy plan, but they sell before or with what you post. UNKNOWN when the scan predates V1.3 or could not tell sellers apart." } },
            { "Supply data", src },
            { "Est. 24h activity (hi-conf / possible)", activity, { "Estimated 24h market activity", ACTIVITY_TIP } },
            { "Price trend 72h", o.trend and string.format("%+.0f%%", o.trend * 100) or "UNKNOWN" },
            { "Liquidity", o.liquidity or "UNKNOWN" },
            { "Data confidence", V.Conf(o) },
        }
        return plan, mkt
    end

    function P.Detail()
        local o = P.selected and Find(P.selected)
        local has = o ~= nil
        P.search:SetShown(has)
        local chk = ML.checks and P.selected and ML.checks[P.selected]
        if not has and chk then  -- the checked item left the list: say so instead of jumping to another row
            P.dTitle:SetText(Tok("dim", "Checked live"))
            P.verdict:SetText(Tok("dim", chk.state == "searching" and "Checking its listings now..."
                or "Its current listings no longer make it an opportunity (not BUY or WATCH)."))
            P.plan.cap:SetShown(false); P.mkt.cap:SetShown(false)
            Fill(P.plan, {}); Fill(P.mkt, {}); P.why:SetText("")
            return P.Layout()
        end
        P.plan.cap:SetShown(has); P.mkt.cap:SetShown(has)
        if not has then
            P.dTitle:SetText(ML.result and "Select an opportunity" or "")
            P.verdict:SetText(ML.result and Tok("dim", "Click a row for its trade plan and why it got its decision.") or "")
            Fill(P.plan, {}); Fill(P.mkt, {})
            P.why:SetText("")
            return P.Layout()
        end
        local f = Facts(o.id)
        P.dTitle:SetText((f and f.icon and ("|T" .. f.icon .. ":16:16:0:0|t ") or "") .. (f and f.link or o.name))
        P.verdict:SetText(V.Verdict(o))
        local plan, mkt = P.DetailLines(o)
        Fill(P.plan, plan); Fill(P.mkt, mkt)
        local L = {}
        local nxt = V.Next(o)
        if nxt then L[#L + 1] = Tok("warning", "Next: ") .. nxt end
        if o.qty_note then L[#L + 1] = Tok("dim", "Quantity: ") .. o.qty_note end
        for _, r in ipairs(o.reasons) do L[#L + 1] = Tok("good", "+ ") .. Wording(r) end
        for _, r in ipairs(o.risks) do L[#L + 1] = Tok("danger", "- ") .. Wording(r) end
        for _, m in ipairs(o.missing) do L[#L + 1] = Tok("warning", "? ") .. "missing: " .. m end
        if o.conf24 then L[#L + 1] = Tok("faint", "Activity counts are inferred from listing movements between Blackwater's scans, not auction house transactions.") end
        P.why:SetText(table.concat(L, "\n"))
        P.Layout()
    end

    -- XE Buy, searched for the item (XE's own search box; nothing is bought)
    function P.ShowInXE()
        local o = P.selected and Find(P.selected)
        if not (o and A and A.Show) then return end
        A.Show(false, "prices")
        local Pr = A.prices
        if Pr and Pr.SetView then pcall(Pr.SetView, "prices") end
        if Pr and Pr.search and Pr.search.SetText then pcall(Pr.search.SetText, Pr.search, o.name) end
    end

    ------------------------------------------------------------------
    -- Drawing: the status every change (cheap), the table only when the result or the view changed
    ------------------------------------------------------------------
    local function Busy() return ML.state == "scanning" or ML.state == "reading" or ML.state == "analysing" end

    function P.Status()
        local res = ML.result
        local okK, key = pcall(A.Key)
        key = okK and key or nil
        P.market:SetText(Market(key))
        -- the button: Ready / Scanning / Analysing / Complete / Error
        local busy = Busy()
        -- (between full scans a click only re-analyses the last scan: the button says so and when the next one is allowed)
        local wait = A.DumpWaitText and A.DumpWaitText()
        local label = (ML.state == "scanning" or ML.state == "reading") and "Scanning..." or ML.state == "analysing" and "Analysing..."
            or wait and ("Re-analyse (scan in " .. wait .. ")") or "Refresh Opportunities"
        if P.refresh:GetText() ~= label then P.refresh:SetText(label) end
        local open = A and A.open
        P.refresh:SetEnabled(open and not busy and true or false)
        if P.quick then
            local okQ, qLabel, qOn = pcall(A.ScanButton)
            if okQ and qLabel then
                if P.quick:GetText() ~= qLabel then P.quick:SetText(qLabel) end
                P.quick:SetEnabled(qOn and true or false)
            end
        end

        local fc = P.facts
        if res then
            local old = res.ladder_at and time() - res.ladder_at > 30 * 60
            local lv = res.live
            -- (newer than the scan: item pages replace ladders, Fletch prices only check them)
            local liveTxt = (lv and lv.at) and Tok("good", string.format("  live %s: %d pages, %d prices, %d quick", Clock(lv.at), lv.pages, lv.prices, lv.quick or 0)) or ""
            fc.scan.val:SetText((res.source == "Fletch" and "Fletch " or "") .. Clock(res.ladder_at) .. "  " .. Tok(old and "warning" or "dim", Age(res.ladder_at)) .. liveTxt)
            fc.analysed.val:SetText(Num(res.analysed) .. Tok("dim", " items"))
            fc.gold.val:SetText(Gold(res.gold) .. Tok("dim", " / ") .. Gold(res.budget))
            fc.buy.val:SetText(Tok(res.counts.BUY > 0 and "good" or "dim", tostring(res.counts.BUY)) .. Tok("dim", "  of " .. TOP_N))
        else
            fc.scan.val:SetText(Tok("dim", "none yet"))
            fc.analysed.val:SetText(Tok("dim", "-"))
            fc.gold.val:SetText(Gold(GetMoney and GetMoney() or nil))
            fc.buy.val:SetText(Tok("dim", "-"))
        end
        local H = ML.History(key)
        if H then
            local stale = H.at and time() - H.at > 12 * 3600
            fc.hist.val:SetText(Clock(H.at) .. "  " .. Tok(stale and "warning" or "dim", Age(H.at) .. (stale and " old" or "")))
        else
            fc.hist.val:SetText(Tok("warning", "not available"))
        end

        -- the message line: what is happening, else what to know about these results
        local msg, tok = nil, "dim"
        local prog
        if ML.state == "scanning" then
            msg = "Scanning the auction house - " .. ((A.DumpText and A.DumpText()) or "waiting for the house")
            if A.ScanProgress then local d, n = A.ScanProgress(); if d then prog = { d, n } end end
        elseif ML.progress then
            msg = string.format("%s %d / %d", ML.progress[1], ML.progress[2], ML.progress[3])
            prog = { ML.progress[2], ML.progress[3] }
        elseif ML.auto then
            msg = string.format(ML.auto.live and "Live: checking this page's rows %d / %d" or "Quick scan found cheaper listings - checking them live %d / %d", ML.auto.i, ML.auto.n)
            prog = { ML.auto.i, ML.auto.n }
        elseif ML.state == "failed" then
            msg, tok = (ML.status or "The scan failed.") .. (res and "  Showing the results from " .. Clock(res.ladder_at) .. "." or ""), "danger"
        elseif ML.waitNote then
            msg, tok = ML.waitNote, "warning"
        elseif not open then
            msg, tok = "Auction house closed - open it to refresh." .. (res and "  Showing the results from " .. Clock(res.ladder_at) .. "." or ""), "warning"
        elseif not res then
            msg = "No scan yet - press Refresh Opportunities."
        elseif res.warning then
            msg, tok = res.warning .. " - the results are not reliable, refresh.", "danger"
        elseif res.mode ~= "Full" then
            msg, tok = "Live-Only: in-game prices only, no Blackwater history (" .. tostring(res.why) .. ") - nothing can be BUY.", "warning"
        elseif res.ladder_at and time() - res.ladder_at > 30 * 60 then
            msg, tok = "These results are " .. Age(res.ladder_at) .. " old - refresh before buying.", "warning"
        elseif H and H.at and time() - H.at > 12 * 3600 then
            msg, tok = "Blackwater history is " .. Age(H.at) .. " old: items are unverified, nothing can be BUY. Run export-history, then log in.", "warning"
        else
            msg = "Full analysis: live in-game prices, Blackwater history for demand and trend. Buying is your click."
        end
        if busy and res then msg = msg .. "   " .. Tok("faint", "(results below are from " .. Clock(res.ladder_at) .. ")") end
        P.msg:SetText(msg)
        UI.SetTextColor(P.msg, tok)
        P.bar:SetShown(prog ~= nil)
        if prog then P.bar:Set(prog[1], prog[2]) end
    end

    -- one row's cells as shown (the tests read them)
    function P.Cells(o)
        local planned = (o.quantity or 0) > 0
        local dash = Tok("faint", "-")
        local risk, conf = V.Risk(o), V.Conf(o)
        return {
            buy = planned and Gold(o.max_buy) or dash,
            qty = planned and Num(o.quantity) or dash,
            cost = planned and Gold(o.cost) or dash,
            target = Gold(o.target),
            net = planned and Tok(o.net >= 0 and "good" or "danger", (o.net < 0 and "-" or "") .. UI.MoneyText(math.abs(o.net), math.abs(o.net) >= 1000000 and 1 or 2, nil, true)) or dash,
            roi = planned and Pct(o.roi) or dash,
            comp = Tok(V.Comp(o) == "UNKNOWN" and "warning" or "text", V.Comp(o)),
            risk = Tok(RISK_TOKEN[risk] or "faint", risk),
            conf = Tok(CONF_TOKEN[conf] or "faint", conf),
            dec = Tok(DEC_TOKEN[o.decision] or "text", o.decision),
        }
    end

    function P.Table(force)
        local res = ML.result
        if not force and res == P.shown then
            -- (only the selection changed)
            for _, r in ipairs(P.rows) do if r.o then r:SetState(r.o.id == P.selected and "sel" or r.check and "warn" or DEC_RAIL[r.o.decision]) end end
            return
        end
        local fresh = res ~= P.shown
        P.shown = res
        local all = res and res.list or {}
        local isCheck, rows = {}, {}
        for _, o in ipairs(all) do rows[#rows + 1] = o end
        -- (under them: items the Quick scan saw cheaper since the full scan - a click checks them live)
        for _, o in ipairs(res and res.check or {}) do rows[#rows + 1] = o; isCheck[o] = true end
        -- the caption filters, then the caption sort (ties and the default: the engine's order)
        local ft = P.filter
        local val = {
            dec = function(o) return isCheck[o] and "CHECK" or o.decision end, risk = V.Risk, conf = V.Conf,
        }
        local list, at = {}, {}
        for _, o in ipairs(rows) do
            local ok = true
            for key, want in pairs(ft) do if val[key](o) ~= want then ok = false end end
            if ok then list[#list + 1] = o; at[o] = #list end
        end
        local s = P.sort
        if s then
            local planned = function(o) return (o.quantity or 0) > 0 end
            local key = function(o)
                local k = s.key
                if k == "dec" or k == "risk" or k == "conf" then return RANK[val[k](o)] end
                if k == "target" then return o.target end
                if k == "comp" then return o.competing end
                if not planned(o) then return nil end
                return ({ buy = o.max_buy, qty = o.quantity, cost = o.cost, net = o.net, roi = o.roi })[k]
            end
            table.sort(list, function(a, b)
                local x, y = key(a), key(b)
                if x == y or (x == nil and y == nil) then return at[a] < at[b] end
                if x == nil or y == nil then return y == nil end  -- (no value: last either way)
                if s.desc then return x > y end
                return x < y
            end)
        end
        -- the page: P.per rows (the room the list has)
        local pages = math.max(1, math.ceil(#list / P.per))
        P.page = math.max(1, math.min(P.page, pages))
        local view = {}
        for i = (P.page - 1) * P.per + 1, math.min(#list, P.page * P.per) do view[#view + 1] = list[i] end
        local n = #view
        P.view = view  -- (the rows on screen: MarketLadder.lua checks them live every 15 s)
        -- keep the picked item; else the first row
        if fresh then
            local keep = false
            for _, o in ipairs(list) do if o.id == P.selected then keep = true end end
            -- (an item you just checked live stays selected even when it left the list: the detail says so)
            if not keep and not (ML.checks and ML.checks[P.selected]) then P.selected = view[1] and view[1].id or nil end
        end
        for i = 1, n do
            local o, r = view[i], Row(i)
            r.o, r.check = o, isCheck[o]
            local f = Facts(o.id)
            r.icon:SetTexture(f and f.icon or 134400)
            r:SetQuality(f and f.q or nil)
            r.name:SetText(o.name .. (isCheck[o] and Tok("warning", "  cheaper now - click") or o.live_only and Tok("faint", "  live-only") or ""))
            local cells = P.Cells(o)
            if isCheck[o] then cells.dec = Tok("warning", "CHECK") end
            for k, text in pairs(cells) do r.cols[k]:SetText(text) end
            r:SetStriped(i % 2 == 0)
            r:SetState(o.id == P.selected and "sel" or isCheck[o] and "warn" or DEC_RAIL[o.decision])
            r:Show()
        end
        for i = n + 1, #P.rows do P.rows[i].o, P.rows[i].check = nil, nil; P.rows[i]:Hide() end
        P.list:SetContentHeight(math.max(1, n) * ROW_H)

        -- the line above the table
        local paged = pages > 1
        P.prev:SetShown(paged); P.next:SetShown(paged); P.pageTxt:SetShown(paged)
        if paged then
            P.prev:SetEnabled(P.page > 1); P.next:SetEnabled(P.page < pages)
            P.pageTxt:SetText(P.page .. " / " .. pages)
        end
        P.dHead:SetTitle("Details", P.folded and (P.selected and Find(P.selected) or {}).name or nil)
        if next(ft) then
            local f = {}
            for _, c in ipairs(COLS) do if ft[c.key] then f[#f + 1] = c.label .. " " .. ft[c.key] end end
            P.banner:SetText(Tok("accent", "Filter: " .. table.concat(f, ", ")) .. Tok("dim", string.format("  %d of %d rows (right-click a caption to change)", #list, #rows)))
            P.empty:SetText(#list > 0 and "" or "No row matches the filter: right-click the caption to change it.")
        elseif not res then
            P.banner:SetText("")
            P.empty:SetText("Press Refresh Opportunities at the auction house: XE scans the house, then the best 5 flips are listed here.")
        elseif res.counts.BUY == 0 then
            P.banner:SetText(Tok("warning", "No safe opportunities right now.") .. Tok("dim", #all > 0 and "  Worth watching (hover WATCH for why):" or ""))
            P.empty:SetText(#all > 0 and "" or "Nothing worth watching either - zero BUY is a valid answer. Try again after the next scan.")
        else
            P.banner:SetText(Tok("good", res.counts.BUY .. " to buy") .. Tok("dim", "  within your budget, best first"))
            P.empty:SetText("")
        end
        P.empty:SetShown(n == 0)
        P.Detail()
    end

    function P.Render()
        if not page:IsVisible() then return end
        P.Status()
        P.Table(false)
    end

    Place(P.caps)
    ML.onChange = P.Render
    -- the ages and the full scan's seconds tick once a second while shown (status only: no table work)
    local acc = 0
    page:HookScript("OnUpdate", function(_, dt)
        acc = acc + dt
        if acc >= 1 then acc = 0; P.Status() end
    end)
    page:HookScript("OnShow", function() P.Status(); P.Table(true) end)
    -- an item's icon / quality arrived from the server: the table again, at most every 0.2 s
    local ev, queued = CreateFrame("Frame"), false
    ev:RegisterEvent("GET_ITEM_INFO_RECEIVED")
    ev:SetScript("OnEvent", function()
        if queued or not page:IsVisible() then return end
        queued = true
        C_Timer.After(0.2, function() queued = false; P.Table(true) end)
    end)
    P.Status(); P.Table(true)
    ML.panel = P
    return { hint = "Refresh: XE full scan + analysis   Hover WATCH: why   Click a row: detail   Buying is up to you" }
end

if A and A.RegisterTab then
    A.RegisterTab({ key = "opportunities", label = "Opportunities", dock = "Opps", after = "prices", builder = Build,
        tip = "Top 5 flips on the live auction house prices, risk-checked against Blackwater history." })
    -- (other addons' tabs beside the house's - Auctionator's - can push XE's docked tabs off the frame: /mladder opens ours)
    SLASH_MARKETLADDER1 = "/mladder"
    SlashCmdList.MARKETLADDER = function() if A.Show then A.Show(false, "opportunities") end end
    -- docked, those tabs may be off-screen: a switch on XE's toolbar (left of its price chip), XE Buy <-> Opportunities.
    -- In XE's own window the tab row is there, so the switch hides.
    local tb = A.chip and A.chip:GetParent()
    if tb and A.Show and A.Tab and A.Frame then
        local sw = (UI and UI.Button) and UI.Button(tb, "Opportunities") or CreateFrame("Button", nil, tb, "UIPanelButtonTemplate")
        sw:SetSize(110, 22)
        sw:SetScript("OnClick", function()
            A.Show(false, A.Tab() == "opportunities" and "prices" or "opportunities")
        end)
        local function Sync()
            sw:ClearAllPoints()
            sw:SetPoint("RIGHT", A.chip, "LEFT", -6, 0)
            sw:SetText(A.Tab() == "opportunities" and "XE Buy" or "Opportunities")
            sw:SetShown(A.Frame() ~= A.win)
        end
        hooksecurefunc(A, "Refresh", function() pcall(Sync) end)
        sw:Hide()
    end
elseif UI then
    -- (an XE without tabs from other add-ons: a window of our own, /mladder)
    local f = CreateFrame("Frame", "MarketLadderFrame", UIParent, "BasicFrameTemplateWithInset")
    f:SetSize(600, 560)
    f:SetPoint("CENTER")
    f:SetMovable(true); f:EnableMouse(true); f:RegisterForDrag("LeftButton")
    f:SetScript("OnDragStart", f.StartMoving); f:SetScript("OnDragStop", f.StopMovingOrSizing)
    f:Hide()
    local body = CreateFrame("Frame", nil, f)
    body:SetPoint("TOPLEFT", 4, -26); body:SetPoint("BOTTOMRIGHT", -4, 4)
    Build(body)
    SLASH_MARKETLADDER1 = "/mladder"
    SlashCmdList.MARKETLADDER = function() f:SetShown(not f:IsShown()) end
end
