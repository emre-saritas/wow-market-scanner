-- Market Ladder: the Opportunities tab inside XE Auction (XE's A.RegisterTab: a tab of our own beside XE's, XE's
-- files untouched). Refresh runs XE's full scan, then the engine; the top 5 are listed, a click shows the why.
-- Plain Blizzard widgets only, so an XE look change cannot break it. Never buys: the decision is the player's.

local ML, E = MarketLadder, MarketLadderEngine
local Money = E.Money
local ROW_H, ROWS = 20, 5
local COLS = { -- key, label, x, width, justify
    { "name", "Item", 8, 146, "LEFT" }, { "buy", "Buy <=", 156, 54, "RIGHT" }, { "qty", "Qty", 212, 38, "RIGHT" },
    { "target", "Target", 252, 54, "RIGHT" }, { "net", "Net", 308, 58, "RIGHT" }, { "roi", "ROI", 368, 38, "RIGHT" },
    { "risk", "Risk/Conf", 410, 62, "LEFT" }, { "dec", "", 474, 44, "LEFT" },
}
local DEC_COLOR = { BUY = "|cff33dd33", WATCH = "|cffffcc00", AVOID = "|cffff5555" }

local function Ago(t)
    if not t then return "never" end
    local m = math.floor((time() - t) / 60)
    if m < 60 then return m .. " min ago" end
    return string.format("%.1fh ago", m / 60)
end
local function Clock(t) return t and date("%H:%M", t) or "-" end

local function Build(page)
    local P = {}
    local refresh = CreateFrame("Button", nil, page, "UIPanelButtonTemplate")
    refresh:SetSize(150, 22)
    refresh:SetPoint("TOPLEFT", page, "TOPLEFT", 8, -8)
    refresh:SetText("Refresh Opportunities")
    refresh:SetScript("OnClick", function() ML.Refresh() end)
    refresh:SetScript("OnEnter", function(self)
        GameTooltip:SetOwner(self, "ANCHOR_BOTTOM")
        GameTooltip:SetText("Refresh Opportunities")
        GameTooltip:AddLine("Runs XE's full scan (the house allows one per 15 minutes), reads every price level and ranks flips on the live prices. Between scans it analyses the last scan again. It never buys.", 1, 1, 1, true)
        GameTooltip:Show()
    end)
    refresh:SetScript("OnLeave", function() GameTooltip:Hide() end)

    local function Line(anchor, y, font)
        local fs = page:CreateFontString(nil, "OVERLAY", font or "GameFontHighlightSmall")
        fs:SetPoint("TOPLEFT", anchor, "BOTTOMLEFT", 0, y)
        fs:SetPoint("RIGHT", page, "RIGHT", -8, 0)
        fs:SetJustifyH("LEFT")
        fs:SetWordWrap(true)
        return fs
    end
    P.status = page:CreateFontString(nil, "OVERLAY", "GameFontNormalSmall")
    P.status:SetPoint("LEFT", refresh, "RIGHT", 8, 0)
    P.status:SetPoint("RIGHT", page, "RIGHT", -8, 0)
    P.status:SetJustifyH("LEFT")
    P.scan = Line(refresh, -6)
    P.data = Line(P.scan, -2)
    P.money = Line(P.data, -2)

    -- the list: captions and 5 rows
    local head = CreateFrame("Frame", nil, page)
    head:SetPoint("TOPLEFT", P.money, "BOTTOMLEFT", -8, -8)
    head:SetPoint("RIGHT", page, "RIGHT", 0, 0)
    head:SetHeight(16)
    local function Cells(parent, font)
        local c = {}
        for _, col in ipairs(COLS) do
            local fs = parent:CreateFontString(nil, "OVERLAY", font)
            fs:SetPoint("LEFT", parent, "LEFT", col[3], 0)
            fs:SetWidth(col[4])
            fs:SetJustifyH(col[5])
            fs:SetWordWrap(false)
            c[col[1]] = fs
        end
        return c
    end
    for k, fs in pairs(Cells(head, "GameFontNormalSmall")) do
        for _, col in ipairs(COLS) do if col[1] == k then fs:SetText(col[2]) end end
    end
    P.rows = {}
    local prev = head
    for r = 1, ROWS do
        local b = CreateFrame("Button", nil, page)
        b:SetPoint("TOPLEFT", prev, "BOTTOMLEFT", 0, 0)
        b:SetPoint("RIGHT", page, "RIGHT", 0, 0)
        b:SetHeight(ROW_H)
        b:SetHighlightTexture("Interface\\QuestFrame\\UI-QuestTitleHighlight", "ADD")
        b.sel = b:CreateTexture(nil, "BACKGROUND")
        b.sel:SetAllPoints()
        b.sel:SetColorTexture(1, 1, 1, 0.08)
        b.sel:Hide()
        b.cells = Cells(b, "GameFontHighlightSmall")
        b:SetScript("OnClick", function(self) if self.o then P.selected = self.o.id; P.Render() end end)
        P.rows[r] = b
        prev = b
    end
    P.empty = page:CreateFontString(nil, "OVERLAY", "GameFontDisableSmall")
    P.empty:SetPoint("TOPLEFT", P.rows[1], "TOPLEFT", 8, -4)
    P.empty:SetPoint("RIGHT", page, "RIGHT", -8, 0)
    P.empty:SetJustifyH("LEFT")
    P.empty:SetWordWrap(true)

    -- the detail of the selected row: why, what could go wrong, what is missing
    local scroll = CreateFrame("ScrollFrame", nil, page, "UIPanelScrollFrameTemplate")
    scroll:SetPoint("TOPLEFT", P.rows[ROWS], "BOTTOMLEFT", 8, -8)
    scroll:SetPoint("BOTTOMRIGHT", page, "BOTTOMRIGHT", -28, 8)
    local child = CreateFrame("Frame", nil, scroll)
    child:SetSize(440, 10)
    scroll:SetScrollChild(child)
    P.detail = child:CreateFontString(nil, "OVERLAY", "GameFontHighlightSmall")
    P.detail:SetPoint("TOPLEFT", child, "TOPLEFT", 0, 0)
    P.detail:SetJustifyH("LEFT")
    P.detail:SetJustifyV("TOP")
    P.detail:SetWordWrap(true)
    scroll:SetScript("OnSizeChanged", function(self, w)
        child:SetWidth(w); P.detail:SetWidth(w)
        child:SetHeight(math.max(10, P.detail:GetStringHeight()))
    end)
    P.scroll, P.child = scroll, child

    local function Detail(o, res)
        if not o then return "Select a row for its reasons, risks and missing data." end
        local L = {}
        local function add(s) L[#L + 1] = s end
        add((DEC_COLOR[o.decision] or "") .. o.decision .. "|r  " .. o.name .. (o.live_only and "  |cffff9900(Live-Only: no history)|r" or ""))
        add(string.format("Buy %d at <= %s (cost %s), lowest now %s -> relist at %s", o.quantity, Money(o.max_buy), Money(o.cost), Money(o.lowest), Money(o.target)))
        add(string.format("Expected net %s, ROI %.0f%%   Liquidity %s   Risk %s (%d)   Data %s", Money(o.net), o.roi * 100,
            o.liquidity, o.risk_label or "-", o.risk_score or 0, o.data_confidence or "-"))
        add(string.format("Cheaper competing units at/below target: %s   Listed now: %d   Reference price: %s",
            o.competing_status == "CURRENT" and tostring(o.competing) or "UNKNOWN", o.supply or 0, Money(o.reference)))
        if o.conf24 then
            add(string.format("Blackwater (inferred, not confirmed sales): 24h %d confirmed / %d possible, 7d %d / %d",
                o.conf24 or 0, o.poss24 or 0, o.conf7 or 0, o.poss7 or 0))
        end
        local s = o.scenarios
        if s and s.base then
            add(string.format("Scenarios net: optimistic %s, base %s, conservative %s (%d sold)", Money(s.optimistic.net), Money(s.base.net), Money(s.conservative.net), s.conservative.sold))
        end
        for _, r in ipairs(o.reasons) do add("|cff33dd33+|r " .. r) end
        for _, r in ipairs(o.risks) do add("|cffff5555-|r " .. r) end
        for _, m in ipairs(o.missing) do add("|cffff9900?|r missing: " .. m) end
        if #o.rejections > 0 then add("|cff999999rules: " .. table.concat(o.rejections, ", ") .. "|r") end
        return table.concat(L, "\n")
    end

    function P.Render()
        if not page:IsVisible() then return end
        local A = _G.XEQoL and XEQoL.Auction
        local busy = ML.state == "scanning" or ML.state == "reading" or ML.state == "analysing"
        refresh:SetEnabled(not busy)
        local st = ML.status or ""
        if ML.state == "scanning" and A and A.DumpText then st = "Full scan: " .. (A.DumpText() or "waiting for the house") end
        if ML.progress then st = string.format("%s %d / %d", ML.progress[1], ML.progress[2], ML.progress[3]) end
        if ML.state == "failed" then st = "|cffff5555" .. st .. "|r" end
        if ML.waitNote and not busy then st = "|cffffcc00" .. ML.waitNote .. "|r" end
        P.status:SetText(st)

        local res = ML.result
        if not res then
            P.scan:SetText("No analysis yet. Press Refresh at the auction house.")
            local H, why = ML.History(A and A.Key and A.Key() or "?")
            P.data:SetText(H and string.format("History: Blackwater %s (%s), %d items", Clock(H.at), Ago(H.at), H.n or 0)
                or ("History: none - Live-Only (" .. tostring(why) .. ")"))
            P.money:SetText("")
        else
            P.scan:SetText(string.format("Last scan %s (%s), %s auctions - analysed %s%s", Clock(res.ladder_at), Ago(res.ladder_at),
                tostring(res.auctions or "?"), Clock(res.at), res.warning and ("  |cffff5555" .. res.warning .. "|r") or ""))
            if res.mode == "Full" then
                P.data:SetText(string.format("Mode: |cff33dd33Full|r - live in-game prices + Blackwater history %s (%s, %d items)",
                    Clock(res.hist_at), Ago(res.hist_at), res.hist_items))
            else
                P.data:SetText("Mode: |cffff9900Live-Only|r - in-game prices only, no sales history (" .. tostring(res.why) .. "): nothing can be BUY")
            end
            P.money:SetText(string.format("Gold %s - budget %s | analysed %d: BUY %d, WATCH %d, AVOID %d",
                res.gold and Money(res.gold) or "?", Money(res.budget), res.analysed, res.counts.BUY, res.counts.WATCH, res.counts.AVOID))
        end

        local top = res and res.top or {}
        local sel
        for r, b in ipairs(P.rows) do
            local o = top[r]
            b.o = o
            b:SetShown(o ~= nil)
            if o then
                local c = b.cells
                c.name:SetText(o.name)
                c.buy:SetText(Money(o.max_buy))
                c.qty:SetText(tostring(o.quantity))
                c.target:SetText(Money(o.target))
                c.net:SetText(Money(o.net))
                c.roi:SetText(string.format("%.0f%%", o.roi * 100))
                -- (short: "Medium/HIGH" does not fit the column)
                c.risk:SetText(((o.risk_label or "?"):gsub("Medium", "Med")) .. "/" .. (o.data_confidence or "?"):gsub("MEDIUM", "MED"))
                c.dec:SetText((DEC_COLOR[o.decision] or "") .. o.decision .. "|r")
                b.sel:SetShown(P.selected == o.id)
                if P.selected == o.id then sel = o end
            end
        end
        if res and #top == 0 then
            local parts = {}
            for k, v in pairs(res.rejections) do parts[#parts + 1] = { k, v } end
            table.sort(parts, function(a, b) return a[2] > b[2] end)
            local txt = {}
            for j = 1, math.min(6, #parts) do txt[j] = parts[j][1] .. " " .. parts[j][2] end
            P.empty:SetText("No opportunity passed the rules - zero BUY is a valid answer. Most common reasons: " .. (#txt > 0 and table.concat(txt, ", ") or "-"))
        else
            P.empty:SetText("")
        end
        P.detail:SetText(Detail(sel or top[1], res))
        P.child:SetHeight(math.max(10, P.detail:GetStringHeight()))
    end

    ML.onChange = P.Render
    -- the full scan's own seconds tick while it runs
    local acc = 0
    page:HookScript("OnUpdate", function(_, dt)
        acc = acc + dt
        if acc >= 1 then acc = 0; if ML.state == "scanning" or ML.waitNote then P.Render() end end
    end)
    page:HookScript("OnShow", P.Render)
    P.Render()
    return { hint = "Refresh: XE full scan + analysis   Click a row: why   Buying is up to you" }
end

local A = _G.XEQoL and XEQoL.Auction
if A and A.RegisterTab then
    A.RegisterTab({ key = "opportunities", label = "Opportunities", dock = "Opps", after = "prices", builder = Build,
        tip = "Top 5 flips on the live auction house prices, risk-checked against Blackwater history." })
    -- (other addons' tabs beside the house's - Auctionator's - can push XE's docked tabs off the frame: /mladder opens ours)
    SLASH_MARKETLADDER1 = "/mladder"
    SlashCmdList.MARKETLADDER = function() if A.Show then A.Show(false, "opportunities") end end
else
    -- (an XE without tabs from other add-ons: a window of our own, /mladder)
    local f = CreateFrame("Frame", "MarketLadderFrame", UIParent, "BasicFrameTemplateWithInset")
    f:SetSize(540, 520)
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
