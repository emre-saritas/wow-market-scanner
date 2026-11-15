"""addon/MarketLadder run with Lua 5.1 outside the game: the engine against the Python model, the V1.0 scenarios
and the Refresh flow against a mocked client. Needs lupa, which the project does not depend on:
uv run --with lupa pytest tests/test_addon.py   (skipped without it)"""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import MARKET_URL, NOW, make_detail

from wow_market import history
from wow_market.analyzer import ScanConfig, analyze
from wow_market.ingame import annotate
from wow_market.lua import parse_saved_variables
from wow_market.models import LadderLevel
from wow_market.money import format_copper, net_after_cut

lua51 = pytest.importorskip("lupa.lua51")

ADDON = Path(__file__).resolve().parent.parent / "addon" / "MarketLadder"
TS = int(NOW.timestamp())
KEY = "EU PvE-Horde"


def runtime():
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ADDON / "Engine.lua").read_text(encoding="utf-8"))
    return lua, lua.globals().MarketLadderEngine


def ltable(lua, v):
    if isinstance(v, dict):
        t = lua.table()
        for k, x in v.items():
            t[k] = ltable(lua, x)
        return t
    if isinstance(v, (list, tuple)):
        t = lua.table()
        for i, x in enumerate(v, 1):
            t[i] = ltable(lua, x)
        return t
    return v


def rows(t):
    return [t[i] for i in range(1, len(t) + 1)]


def levels(ladder):
    return [{"p": lvl.price, "u": lvl.units, "n": lvl.listings} for lvl in ladder]


def lua_item(lua, d, ladder=None, live_only=False, tier=None):
    it = {"id": d.item.id, "name": d.item.name, "class": d.item.class_name, "subclass": d.item.subclass_name,
          "vendor": d.item.sell_price, "stackable": d.item.stackable,
          "ladder": levels(ladder if ladder is not None else d.ladder)}
    if d.own_ladder is not None:
        it["own"] = levels(d.own_ladder)
    if d.ladder_cut:
        it["cut"] = d.ladder_cut
    if not live_only:
        it["h"] = history.summarize(d)
    if tier:
        it["tier"] = tier
    return ltable(lua, it)


def lua_cfg(E, lua, **over):
    # the CLI's limits, so results can be compared with Python
    return E.Config(ltable(lua, {"ladder_max_age_hours": 2.0, "history_max_age_hours": 3.0} | over))


def ctx(lua, ladder_at=NOW, hist_at=NOW, warn=None):
    c = {"now": TS, "ladder_at": int(ladder_at.timestamp()) if ladder_at else None,
         "hist_at": int(hist_at.timestamp()) if hist_at else None, "scan_warning": warn}
    return ltable(lua, {k: v for k, v in c.items() if v is not None})


def py_xe(d, ladder_at=NOW, hist_at=NOW):
    """allocator.evaluate with a newer in-game ladder (the same one here), then annotate without XE.lua."""
    o = analyze(d, replace(ScanConfig(), ladder_max_age_hours=2.0), NOW, MARKET_URL, source_time=ladder_at, history_at=hist_at)
    o.ladder_source = "XE"
    return annotate(o, None, NOW, 2.0, hist_at)


CASES = {
    "healthy": {},
    "deep": {"ladder": ((300, 40, 8), (450, 200, 20), (800, 300, 30), (1000, 500, 50))},
    "downtrend": {"history": [1200] * 48 + [900] * 24},
    "volatile": {"history": [600, 1400] * 36},
    "thin": {"conf": 25, "ladder": ((500, 5, 1), (900, 30, 6))},
    "armor": {"class_name": "Armor", "conf": 3, "ladder": ((500, 2, 2), (2000, 3, 3))},
    "no_sales": {"conf": 0, "poss": 0},
    "glut_supply": {"new24": 50000, "removed24": 600},
    "no_inflow": {"new24": 0, "removed24": 0},
    "no_vendor": {"vendor": None},
    "expensive": {"ladder": ((20000, 10, 10), (40000, 10, 10)), "usual": 50000, "history": [50000] * 72},
    "ladder_old": {"captured_at": NOW - timedelta(hours=2.5)},
    # V1.3: a smaller quantity at the same price, and an undercut that makes the position liquid
    "kabob": {"ladder": ((200, 87, 9), (250, 60, 6), (300, 61, 5), (309, 200, 10)), "conf": 216, "poss": 165,
              "vendor": 50, "history": [310] * 72, "usual": 310, "new24": 300, "removed24": 500},
    "kabob_gap": {"ladder": ((200, 87, 9), (300, 20, 2), (309, 200, 10)), "conf": 216, "poss": 165,
                  "vendor": 50, "history": [310] * 72, "usual": 310, "new24": 300, "removed24": 500},
    "undercut": {"conf": 40, "poss": 400, "vendor": 40},
    # the bigger plan nets more but its conservative case is weaker: base + conservative picks the smaller one
    "balance": {"ladder": ((300, 20, 4), (800, 60, 4), (850, 50, 10)), "conf": 200, "poss": 300, "vendor": 5},
}


@pytest.mark.parametrize("name", CASES)
def test_engine_matches_python(name):
    d = make_detail(**CASES[name])
    if name == "no_inflow":  # a series without new/removed counts
        for p in d.series:
            p.new_units = p.removed_units = None
    py = py_xe(d, ladder_at=d.captured_at)
    lua, E = runtime()
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua), ctx(lua, ladder_at=d.captured_at))
    got = (o.decision, o.quantity, o.cost, o.max_buy, o.target, o.competing, o.net, o.liquidity, o.data_confidence,
           sorted(rows(o.rejections)))
    want = (str(py.decision), py.quantity, py.cost, py.max_buy_price, py.target_price, py.competing_below_target,
            py.net_profit, py.liquidity, py.data_confidence, sorted(py.rejections))
    assert got == want
    assert (o.qty_note or "") == py.quantity_note
    assert o.no_plan_reason == py.no_plan_reason
    same = lambda risks: [r for r in risks if not r.startswith("competing units UNKNOWN")]  # worded per source
    assert same(rows(o.risks)) == same(py.risks)
    assert o.roi == pytest.approx(py.roi) and o.score == pytest.approx(py.score, abs=1e-3)


V13 = {
    "own": {"own_ladder": [LadderLevel(price=400, units=30, listings=3), LadderLevel(price=900, units=40, listings=2)]},
    "cut_past_target": {"ladder_cut": 1000},
    "cut_above_target": {"ladder_cut": 1001},
    "41_levels": {"ladder": [LadderLevel(price=500 + i, units=1) for i in range(40)] + [LadderLevel(price=1000, units=50)]},
}


@pytest.mark.parametrize("name", V13)
def test_v13_engine_competition_matches_python(name):
    d = make_detail().model_copy(update=V13[name])
    py = py_xe(d)
    lua, E = runtime()
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua), ctx(lua))
    got = (o.decision, o.quantity, o.max_buy, o.target, o.competing, o.competing_own, o.competing_complete,
           o.net, sorted(rows(o.rejections)), o.data_confidence)
    want = (str(py.decision), py.quantity, py.max_buy_price, py.target_price, py.competing_below_target,
            py.competing_own, py.competing_complete, py.net_profit, sorted(py.rejections), py.data_confidence)
    assert got == want
    split = f"vs {py.competing_below_target - py.competing_own} other sellers + {py.competing_own} your listings"
    assert any(split in r for r in rows(o.reasons)) == any(split in r for r in py.reasons) == (py.decision != "AVOID")


def test_round_money_and_cut_match_python():
    _, E = runtime()
    for x in (0.5, 1.5, 2.5, -2.5, 2.4999, 7.5000001):
        assert E.round(x) == round(x)
    for c in (0, 5, 105, 10_000, 123_456, -987):
        assert E.Money(c) == format_copper(c)
    for r in (0, 1, 19, 20, 21, 999, 123_457):
        assert E.NetAfterCut(r, 0.05) == net_after_cut(r, 0.05)


def test_scenario_c_cheap_listing_gone():
    """History says ~500c was buyable, but in-game the cheap listings are gone: no BUY."""
    d = make_detail(ladder=((500, 20, 4), (1000, 50, 10)), usual=1000)
    lua, E = runtime()
    live = [LadderLevel(price=1000, units=50, listings=10)]
    o = E.Analyze(lua_item(lua, d, ladder=live), lua_cfg(E, lua), ctx(lua))
    assert o.decision != "BUY" and (o.max_buy is None or o.max_buy >= 1000)
    assert E.Analyze(lua_item(lua, d), lua_cfg(E, lua), ctx(lua)).decision == "BUY"  # control: with the cheap level


def test_scenario_d_competing_stock():
    """600 at 49c, the plan buys 200, target 65c: the 400 cheaper units left count against us."""
    lua, E = runtime()
    rest = ltable(lua, [{"p": 49, "u": 400, "n": 1}, {"p": 66, "u": 300, "n": 10}])
    assert E.PickTarget(rest, 200, 10_000, 65) == (65, 400)
    # demand 500: 400 cheaper + 200 ours do not clear at 65c; relisting under the 49c stock is never tried (a loss)
    d = make_detail(ladder=((49, 600, 30), (66, 300, 10)), conf=500, usual=65, history=[65] * 72, vendor=1,
                    new24=0, removed24=500)
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua), ctx(lua))
    # (every quantity from 20 to 200 is checked; at 65c the units ahead of ours are more than the buyers)
    assert o.max_buy == 49 and o.target == 65 and o.liquidity == "LOW" and o.decision == "AVOID"
    assert "no plan of 20-200 units" in o.qty_note
    # demand 1500 and a 9800c cap (200 units): 65c clears with the 400 cheaper units counted
    d = make_detail(ladder=((49, 600, 30), (66, 300, 10)), conf=1500, usual=65, history=[65] * 72, vendor=1,
                    new24=0, removed24=1500)
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua, max_per_item=9800), ctx(lua))
    assert (o.quantity, o.max_buy, o.target, o.competing) == (200, 49, 65, 400)


def test_scenario_e_no_reliable_target_or_competing():
    lua, E = runtime()
    d = make_detail()
    it = lua_item(lua, d)
    it.h.med, it.h.us3 = None, None  # no reference price
    assert E.Analyze(it, lua_cfg(E, lua), ctx(lua)).decision != "BUY"
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua, ladder_max_age_hours=0.5),
                  ctx(lua, ladder_at=NOW - timedelta(minutes=45)))
    assert o.decision != "BUY" and o.competing_status == "UNKNOWN" and "ladder_unverified" in rows(o.rejections)
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua), ctx(lua, warn="full scan incomplete"))
    assert o.decision != "BUY" and o.data_confidence == "LOW"
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua, history_max_age_hours=12), ctx(lua, hist_at=NOW - timedelta(hours=13)))
    assert o.decision != "BUY" and "stale_data" in rows(o.rejections)


def test_scenario_b_live_only():
    lua, E = runtime()
    d = make_detail(ladder=((500, 20, 4), (1000, 50, 10)))
    o = E.Analyze(lua_item(lua, d, live_only=True, tier="steady"), lua_cfg(E, lua), ctx(lua, hist_at=None))
    assert o.decision == "WATCH" and o.live_only and o.data_confidence == "LOW" and o.liquidity == "UNKNOWN"
    assert o.quantity == 20 and o.target == 999 and "no_history" in rows(o.rejections)
    assert any("Blackwater history" in m for m in rows(o.missing))
    assert E.Analyze(lua_item(lua, d, live_only=True, tier="glut"), lua_cfg(E, lua), ctx(lua)).decision == "AVOID"


def test_allocate_budget_and_groups():
    lua, E = runtime()
    items = [lua_item(lua, make_detail(item_id=i, subclass="Cloth" if i < 4 else f"S{i}")) for i in range(1, 7)]
    cfg, c = lua_cfg(E, lua), ctx(lua)
    opps = ltable(lua, [E.Analyze(it, cfg, c) for it in items])
    assert all(o.decision == "BUY" for o in rows(opps))
    picked, others, spent = E.Allocate(ltable(lua, items), opps, cfg, c)
    assert len(rows(picked)) == 5 and spent <= cfg.budget
    assert sum(o.subclass == "Cloth" for o in rows(picked)) == 2  # max 2 per class+subclass
    assert any("correlated" in rows(o.rejections) for o in rows(others))
    cfg.budget = 500  # 5s: nothing fits, zero BUY
    opps = ltable(lua, [E.Analyze(it, cfg, c) for it in items])
    picked, others, spent = E.Allocate(ltable(lua, items), opps, cfg, c)
    assert len(rows(picked)) == 0 and spent == 0
    assert all(o.decision == "WATCH" for o in rows(E.Top(picked, others, 5)))


def test_history_file_roundtrip(tmp_path):
    ds = [make_detail(item_id=i) for i in (7, 8)]
    ds[0].item.name = 'Tricky "name" \\ x'
    text = history.render(ds, KEY, "eu/2/114", NOW, NOW)
    p = tmp_path / "History.lua"
    history.write(p, text)
    assert parse_saved_variables(p.read_text(encoding="utf-8"))["MarketLadderHistory"]["items"][7]["nm"] == 'Tricky "name" \\ x'
    lua = lua51.LuaRuntime()
    lua.execute(text)
    H = lua.globals().MarketLadderHistory
    assert H.key == KEY and H.n == 2 and H.at == TS and H["items"][8].c24 == 300 and H["items"][8].st is True


# ---- the in-game glue against a mocked client: Refresh -> XE full scan -> read -> analyse -> panel

CLIENT_MOCK = r"""
-- any frame / widget: every method returns the stub itself (sizes 0, shown, empty text), so the panel builds
local NUM = { GetStringHeight = true, GetFrameLevel = true, GetWidth = true, GetHeight = true, GetVerticalScroll = true }
local function stub() local s; s = setmetatable({}, { __index = function(_, k)
    if NUM[k] then return function() return 0 end end
    if k == "IsVisible" then return function() return true end end
    if k == "IsShown" then return function() return false end end
    if k == "GetText" then return function() return "" end end
    if k == "SetScript" then return function(_, name, f) if name == "OnEvent" then HANDLERS[#HANDLERS + 1] = f elseif name == "OnClick" then CLICKS[#CLICKS + 1] = f end return s end end
    return s end, __call = function() return s end }); return s end
queue, HANDLERS, CLICKS = {}, {}, {}
C_Timer = { After = function(_, f) queue[#queue + 1] = f end }
function flush() while #queue > 0 do table.remove(queue, 1)() end end
CreateFrame = function() return stub() end
UIParent, GameTooltip, SlashCmdList = stub(), stub(), {}
time = function() return NOW end
date = function() return "12:00" end
GetMoney = function() return MONEY end
UnitName = function() return "Me" end
print = function() end
ROWS = {}
C_AuctionHouse = {
    GetNumReplicateItems = function() return #ROWS end,
    GetReplicateItemInfo = function(i) local r = ROWS[i + 1]; if not r then error("bad row") end
        return r.name, nil, r.count, nil, nil, nil, nil, nil, nil, r.buyout, nil, nil, nil, r.owner, nil, nil, r.id end,
    -- one item's search (ML.Check): SEARCH = { rows = { {unitPrice, quantity, containsOwnerItem, numOwnerItems} }, full }
    MakeItemKey = function(id) return { itemID = id } end,
    SendSearchQuery = function(key) SENT = (SENT or 0) + 1; SENT_ID = key.itemID end,
    GetNumCommoditySearchResults = function() return #SEARCH.rows end,
    GetCommoditySearchResultInfo = function(_, i) return SEARCH.rows[i] end,
    HasFullCommoditySearchResults = function() return SEARCH.full ~= false end,
}
SEARCH = { rows = {} }
function fire(event, arg) for _, f in ipairs(HANDLERS) do f(nil, event, arg) end end
XEQoL = { Auction = { open = true, READY = true, dump = { startTime = 0 }, Key = function() return "EU PvE-Horde" end,
    DumpReady = function() if XEQoL.Auction.READY then return true end return false, "wait", 600 end,
    DumpStart = function() XEQoL.Auction.dump.startTime = NOW; STARTED = true; return true end,
    DumpText = function() return "waiting" end,
    RegisterTab = function(def) registered = def end } }
-- XE's UI kit, stubbed: widgets are stubs, text helpers return text
XEQoL.UI = setmetatable({ M = { pad = 8, scrollW = 6 }, MoneyText = function(c, units) return tostring(c) .. "/" .. tostring(units) end },
    { __index = function() return function() return CreateFrame() end end })
XEQoL.ThemeHex = function() return "ffffffff" end
hooksecurefunc = function() end
"""


def client(money=200_000, history_text=None, tabs=True):
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(CLIENT_MOCK)
    g = lua.globals()
    g.MONEY, g.NOW = money, TS
    if not tabs:
        lua.execute("XEQoL.Auction.RegisterTab = nil")
    if history_text:
        lua.execute(history_text)
    for f in ("Engine.lua", "MarketLadder.lua", "Panel.lua"):
        lua.execute((ADDON / f).read_text(encoding="utf-8"))
    lua.execute("for _, f in ipairs(HANDLERS) do f(nil, 'PLAYER_LOGIN') end")
    return lua, g


def auctions(ladders):
    return [{"id": i, "name": f"Item {i}", "count": u // n, "buyout": p * (u // n), "owner": "Other"}
            for i, levels in ladders.items() for p, u, n in levels for _ in range(n)]


def full_scan(lua, g, rows_):
    g.ROWS = ltable(lua, rows_)
    g.MarketLadder.Refresh()
    assert g.STARTED
    g.XEQoL.Auction.OnDumpDone(True)
    lua.eval("flush")()
    return g.MarketLadder


def test_refresh_full_mode_end_to_end():
    text = history.render([make_detail(item_id=i, subclass=f"S{i}") for i in (1, 2, 3)], KEY, "eu/2/114", NOW, NOW)
    lua, g = client(history_text=text)
    assert g.registered.key == "opportunities"
    g.registered.builder(lua.eval("CreateFrame")())
    own = {"id": 1, "name": "Item 1", "count": 1, "buyout": 1, "owner": "Me"}  # own auction: never a buy
    ml = full_scan(lua, g, auctions({1: [(500, 20, 4), (1000, 50, 10)], 2: [(500, 20, 4), (1000, 50, 10)],
                                     9: [(5, 10, 1)]}) + [own])
    assert ml.state == "done", ml.status
    r = ml.result
    assert r.mode == "Full" and r.hist_items == 3 and r.auctions == 30
    top = rows(r.top)
    assert [o.decision for o in top] == ["BUY", "BUY"]  # item 3 is not listed in-game: no_ladder AVOID
    assert top[0].max_buy == 500 and top[0].lowest == 500
    assert g.MarketLadderDB[KEY]["items"][1].startswith("500:20:4;1000:50:10")
    # Refresh within the house's 15 minutes: no new scan, the last one again with the wait said
    g.STARTED, g.XEQoL.Auction.READY = False, False
    ml.Refresh()
    lua.eval("flush")()
    assert not g.STARTED and ml.waitNote and ml.result.mode == "Full"


def test_fletch_sold24h_replaces_older_history_c24():
    text = history.render([make_detail(item_id=i, subclass=f"S{i}") for i in (1, 2)], KEY, "eu/2/114", NOW, NOW)
    lua, g = client(history_text=text)
    # item 1: Fletch's snapshot is newer than History.lua -> its sold24h wins; item 2: older -> History's c24 stays
    lua.execute("""FletchMarket = { API_VERSION = 1, GetLadder = function(id)
        FletchMarketLadder = { key = "EU PvE-Horde" }
        if id == 1 then return { source = "blackwater", sold24h = 777, seen = NOW + 60 } end
        if id == 2 then return { source = "blackwater", sold24h = 5, seen = NOW - 60 } end end }""")
    r = full_scan(lua, g, auctions({1: [(500, 20, 4), (1000, 50, 10)], 2: [(500, 20, 4), (1000, 50, 10)]})).result
    conf = {o.id: o.conf24 for o in rows(r.list)}
    assert conf == {1: 777, 2: 300}
    assert g.MarketLadderHistory["items"][1].c24 == 300  # the loaded history itself is untouched
    # another realm-faction's ladders are ignored
    lua.execute('FletchMarket.GetLadder = function() FletchMarketLadder = { key = "EU PvE-Alliance" }; return { source = "blackwater", sold24h = 1, seen = NOW + 60 } end; FletchMarketLadder = nil')
    g.MarketLadder.Analyze()
    lua.eval("flush")()
    assert {o.id: o.conf24 for o in rows(g.MarketLadder.result.list)} == {1: 300, 2: 300}


def test_login_analyses_the_saved_scan_without_refresh():
    text = history.render([make_detail(item_id=1)], KEY, "eu/2/114", NOW, NOW)
    saved = 'MarketLadderDB = { ["EU PvE-Horde"] = { t = NOW - 3600, n = 14, items = { [1] = "500:20:4;1000:50:10" } } }'
    lua, g = client(history_text=text + "\n" + saved)
    lua.eval("flush")()
    r = g.MarketLadder.result
    assert r and r.mode == "Full" and r.ladder_at == TS - 3600 and r.analysed == 1
    assert not g.STARTED  # no scan was asked
    assert rows(r.list)[0].decision != "BUY"  # an hour-old scan: competition unverified


def test_first_load_uses_fletch_ladders():
    text = history.render([make_detail(item_id=i) for i in (1, 2)], KEY, "eu/2/114", NOW, NOW)
    lua, g = client(history_text=text)  # no MarketLadderDB: never scanned
    lua.execute("""FletchMarketLadder = { key = "EU PvE-Horde" }
    FletchMarket = { API_VERSION = 1, GetLadderItems = function() return { 1 } end, GetLadder = function(id)
        if id ~= 1 then return nil end
        return { seen = NOW - 3600, sold24h = 300, ladder = { { price = 500, units = 20, listings = 4 }, { price = 1000, units = 50, listings = 10 } } } end }""")
    lua.eval("flush")()
    r = g.MarketLadder.result
    assert r and r.source == "Fletch" and r.ladder_at == TS - 3600 and r.mode == "Full"
    o = {o.id: o for o in rows(r.list)}
    assert o[1].lowest == 500 and o[1].decision != "BUY"  # an hour-old snapshot never gives a BUY
    assert not g.STARTED
    # a real scan replaces it
    ml = full_scan(lua, g, auctions({1: [(500, 20, 4), (1000, 50, 10)]}))
    assert ml.result.source is None and ml.result.ladder_at == TS


def test_guild_live_ladder_replaces_an_old_scan():
    text = history.render([make_detail(item_id=i, subclass=f"S{i}") for i in (1, 2, 3)], KEY, "eu/2/114", NOW, NOW)
    # our scan is an hour old; we have a listing of our own on item 3
    saved = ('MarketLadderDB = { ["EU PvE-Horde"] = { t = NOW - 3600, n = 30, own = { [3] = "900:5:1" }, items = {'
             ' [1] = "500:20:4;1000:50:10", [2] = "500:20:4;1000:50:10", [3] = "500:20:4;1000:50:10" } } }')
    lua, g = client(history_text=text + "\n" + saved)
    lua.execute("""FletchMarketLadder = { key = "EU PvE-Horde", items = {} }
    local steps = { { price = 500, units = 20, listings = 4, own = 0 }, { price = 1000, units = 50, listings = 10, own = 10 } }
    FletchMarket = { API_VERSION = 1, GetLadder = function(id)
        if id == 1 then return { source = "live", from = "Ali-Realm", seen = NOW - 60, complete = true, ladder = steps } end
        if id == 2 then return { source = "live", from = "you", seen = NOW - 60, complete = false, ladder = steps } end
        if id == 3 then return { source = "live", from = "Ali-Realm", seen = NOW - 60, complete = true, ladder = steps } end end }""")
    lua.eval("flush")()
    o = {o.id: o for o in rows(g.MarketLadder.result.list)}
    # item 1: Ali's minute-old page -> current competition, the old scan no longer blocks a BUY
    assert o[1].ladder_at == TS - 60 and o[1].live_from == "Ali-Realm" and o[1].competing_status == "CURRENT"
    assert "ladder_unverified" not in list(o[1].rejections.values())
    # item 2: your own page -> your 10 units at 1000 are yours, not buyable; cut just past the dearest (incomplete)
    assert o[2].live_from == "you" and o[2].ladder_at == TS - 60
    assert o[1].supply == 70 and o[2].supply == 60
    # item 3: your listing would sit in Ali's ladder as buyable -> the old scan is kept
    assert o[3].live_from is None and o[3].ladder_at == TS - 3600


def test_fletch_updates_reach_the_tab_after_a_failed_refresh():
    text = history.render([make_detail(item_id=1)], KEY, "eu/2/114", NOW, NOW)
    saved = 'MarketLadderDB = { ["EU PvE-Horde"] = { t = NOW - 3600, n = 14, items = { [1] = "500:20:4;1000:50:10" } } }'
    fletch = """FletchMarketLadder = { key = "EU PvE-Horde", items = {} }
    LIVE = nil
    FletchMarket = { API_VERSION = 1, OnUpdate = function(f) LISTENER = f end,
        GetLadder = function(id) if id == 1 then return LIVE end end }"""
    lua, g = client(history_text=text + "\n" + saved + "\n" + fletch)
    lua.eval("flush")()
    ml = g.MarketLadder
    assert ml.result.ladder_at == TS - 3600 and ml.result.live.at is None
    g.XEQoL.Auction.open = False
    ml.Refresh()  # "Open the auction house to refresh." - must not block what the guild sends
    assert ml.state == "failed"
    lua.execute("""LIVE = { source = "live", from = "Ali-Realm", seen = NOW - 60, complete = true,
        ladder = { { price = 500, units = 20, listings = 4, own = 0 }, { price = 1000, units = 50, listings = 10, own = 0 } } }""")
    g.LISTENER()
    lua.eval("flush")()
    r = ml.result
    assert ml.state == "done" and r.live.pages == 1 and r.live.at == TS - 60
    assert rows(r.list)[0].live_from == "Ali-Realm"
    # a guild member's full scan (Fletch 0.8: first 15 price points, cut = the first price not sent)
    lua.execute('LIVE = { source = "live", from = "Veli-Realm", seen = NOW - 30, complete = false, cut = 600,'
                ' ladder = { { price = 500, units = 20, listings = 4, own = 0 } } }')
    g.LISTENER()
    lua.eval("flush")()
    o = rows(ml.result.list)[0]
    assert o.live_from == "Veli-Realm" and o.ladder_at == TS - 30
    assert "ladder_truncated" in list(o.rejections.values()) and o.decision != "BUY"  # target past the cut


def test_refresh_live_only_and_gold_cap():
    lua, g = client(money=70_000)  # 7g on hand, 6g reserve -> 1g budget
    r = full_scan(lua, g, auctions({1: [(500, 20, 4), (1000, 50, 10)]})).result
    assert r.mode == "Live-Only" and r.budget == 10_000
    assert all(o.decision != "BUY" for o in rows(r.top))


def test_incomplete_scan_is_flagged():
    lua, g = client(history_text=history.render([make_detail(item_id=1)], KEY, "eu/2/114", NOW, NOW))
    g.ROWS = ltable(lua, auctions({1: [(500, 20, 4), (1000, 50, 10)]}))
    g.MarketLadder.Refresh()
    lua.execute("C_AuctionHouse.GetNumReplicateItems = function() return #ROWS + 20 end")  # 20 rows unreadable
    g.XEQoL.Auction.OnDumpDone(True)
    lua.eval("flush")()
    r = g.MarketLadder.result
    assert "incomplete" in r.warning and all(o.decision != "BUY" for o in rows(r.top))


def test_house_closed_mid_read_keeps_nothing():
    lua, g = client()
    g.ROWS = ltable(lua, auctions({i: [(500, 20, 4)] for i in range(1, 1500)}))  # more than one 4000-row slice
    g.MarketLadder.Refresh()
    g.XEQoL.Auction.OnDumpDone(True)
    g.XEQoL.Auction.open = False
    lua.eval("flush")()
    ml = g.MarketLadder
    assert ml.state == "failed" and "closed" in ml.status and ml.result is None


def test_panel_draws_results_and_keeps_the_selection():
    ds = [make_detail(item_id=i, subclass=f"S{i}") for i in range(1, 9)]
    lua, g = client(history_text=history.render(ds, KEY, "eu/2/114", NOW, NOW))
    lua.execute("""
        XEQoL.Auction.Show = function(_, key) SHOWN = key end
        XEQoL.Auction.prices = { SetView = function() end, search = { SetText = function(_, t) SEARCHED = t end } }
    """)
    g.registered.builder(lua.eval("CreateFrame")())
    P = g.MarketLadder.panel
    ladders = {i: [(500, 20, 4), (1000, 50, 10)] for i in range(1, 9)}
    full_scan(lua, g, auctions(ladders))
    res = g.MarketLadder.result
    assert len(rows(res.top)) == 5 and len(rows(res["list"])) == 8  # 5 BUY + 3 over the top-N limit as WATCH
    same = lua.eval("rawequal")  # (lupa wrappers of one Lua table are not ==)
    assert same(P.shown, res) and P.selected == res.top[1].id
    # pick the third, a new scan keeps it selected
    P.selected = res.top[3].id
    g.XEQoL.Auction.READY, g.NOW = True, TS + 1
    full_scan(lua, g, auctions(ladders))
    assert P.selected == res.top[3].id and same(P.shown, g.MarketLadder.result)
    # page 2 of 2 (5 rows a page), then sort and filter by caption
    P.Page(1)
    assert P.page == 2 and P.rows[3].o is not None and P.rows[3].o.id == res["list"][8].id
    P.Page(1)
    assert P.page == 2  # clamped
    P.Sort("net")
    nets = [P.rows[i].o.net for i in range(1, 6)]
    assert P.page == 1 and nets == sorted(nets, reverse=True)
    P.Sort("net")
    assert not P.sort.desc and [P.rows[i].o.net for i in range(1, 6)] == sorted(nets)
    P.Sort("net")
    assert P.sort is None
    P.Filter("dec")
    assert P.filter.dec == "BUY" and all(P.rows[i].o.decision == "BUY" for i in range(1, 6))
    P.Filter("dec")
    assert P.filter.dec == "WATCH" and P.rows[1].o.decision == "WATCH"
    P.Filter("dec"); P.Filter("dec")
    assert P.filter.dec is None
    P.dHead.onToggle(True)  # fold the detail: no error, the list keeps its rows
    assert P.folded and P.detail is not None
    # XE Buy searched for the picked item (nothing bought)
    P.ShowInXE()
    assert g.SHOWN == "prices" and g.SEARCHED == f"Item {res.top[3].id}"


def test_panel_without_buy_lists_watch():
    lua, g = client(money=70_000)  # Live-Only and a 1g budget: no BUY
    g.registered.builder(lua.eval("CreateFrame")())
    full_scan(lua, g, auctions({1: [(500, 20, 4), (1000, 50, 10)]}))
    res = g.MarketLadder.result
    assert res.counts.BUY == 0 and [o.decision for o in rows(res["list"])] == ["WATCH"]
    assert g.MarketLadder.panel.selected == 1


def test_docked_switch_goes_both_ways():
    """Docked, XE's tabs can be off the frame (Auctionator's tabs): the toolbar switch reaches ours and back."""
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(CLIENT_MOCK)
    lua.execute("""
        local A, tb = XEQoL.Auction, CreateFrame()
        A.chip = { GetParent = function() return tb end }
        A.win, A.panel, A.tab, HOOKS = {}, {}, "prices", {}
        A.Tab = function() return A.tab end
        A.Frame = function() return A.panel end   -- docked
        A.Show = function(_, key) A.tab = key end
        A.Refresh = function() end
        hooksecurefunc = function(_, _, f) HOOKS[#HOOKS + 1] = f end
    """)
    for f in ("Engine.lua", "MarketLadder.lua", "Panel.lua"):
        lua.execute((ADDON / f).read_text(encoding="utf-8"))
    g = lua.globals()
    assert len(rows(g.HOOKS)) == 1 and len(rows(g.CLICKS)) == 1  # the switch, synced on XE's Refresh
    click = g.CLICKS[1]
    click()
    assert g.XEQoL.Auction.tab == "opportunities"
    click()
    assert g.XEQoL.Auction.tab == "prices"
    g.HOOKS[1]()  # its sync runs without error


def test_window_fallback_without_xe_tabs():
    _, g = client(tabs=False)
    assert g.SLASH_MARKETLADDER1 == "/mladder"


# ---- V1.2 panel: what each cell and line says for the cases the panel must handle

def panel_with(lua, g, ds, ladders, hist_at=NOW, money=200_000):
    g.MONEY = money
    lua.execute(history.render(ds, KEY, "eu/2/114", hist_at, NOW))
    g.registered.builder(lua.eval("CreateFrame")())
    full_scan(lua, g, auctions(ladders))
    return g.MarketLadder.panel, g.MarketLadder.result


def test_v12_buy_row_shows_cost_competition_risk_and_confidence():
    lua, g = client()
    P, res = panel_with(lua, g, [make_detail(item_id=1)], {1: [(500, 20, 4), (1000, 50, 10)]})
    o = res.top[1]
    assert o.decision == "BUY"
    c = P.Cells(o)
    assert f"{o.cost}/2" in c.cost  # the engine's cost, 2 money units
    assert c.comp.endswith(f"{o.competing}|r") and o.competing_status == "CURRENT"
    assert "HIGH" in c.conf and o.risk_label.upper() in c.risk
    assert P.V.Verdict(o).count("BUY") == 1 and "liquidity" in P.V.Verdict(o)
    plan, mkt = P.DetailLines(o)
    labels = [kv[1] for kv in rows(mkt)]
    assert labels[:3] == ["Current supply (listed)", "Remaining after purchase", "Competition at/below target"]
    m = rows(mkt)
    assert m[0][2] == "70" and m[1][2] == str(70 - o.quantity)  # listed now (both levels) vs left after the purchase
    assert (labels[3], labels[4]) == ("  Other sellers", "  Your existing listings")
    assert m[3][2] == str(o.competing) and m[4][2] == "0"  # no own auction in this scan: none compete
    assert m[5][2].startswith("XE scan")  # data freshness / source of the supply
    assert "hi-conf" in labels[6] and rows(mkt)[6][3] is not None  # activity: inferred wording + tooltip


def test_v12_watch_only_reasons_in_importance_order():
    lua, g = client()
    # falling price (trend) and too little margin: WATCH, main reason first
    d = make_detail(item_id=1, history=[1200] * 48 + [1000] * 24, ladder=((850, 20, 4), (1000, 50, 10)))
    P, res = panel_with(lua, g, [d], {1: [(850, 20, 4), (1000, 50, 10)]})
    o = res["list"][1]
    assert res.counts.BUY == 0 and o.decision != "BUY"
    reasons = rows(P.V.Reasons(o))
    order = [r for r in ["Net ROI below minimum", "Net profit below minimum", "Declining market price"] if r in reasons]
    assert reasons[: len(order)] == order and reasons
    assert reasons[0] in P.V.Verdict(o) or reasons[0][1:] in P.V.Verdict(o)


def test_no_plan_reason_in_plain_words():
    lua, g = client()
    P, _ = panel_with(lua, g, [make_detail(item_id=1)], {1: [(500, 20, 4), (1000, 50, 10)]})
    E = g.MarketLadderEngine
    o = E.Analyze(lua_item(lua, make_detail(ladder=((1000, 20, 4),))), lua_cfg(E, lua), ctx(lua))
    assert o.no_plan_reason == "no_margin"
    assert rows(P.V.Reasons(o))[0].startswith("No margin: the cheapest listing is at or above")


def test_v12_no_opportunities_at_all():
    lua, g = client()
    P, res = panel_with(lua, g, [make_detail(item_id=1, conf=0, poss=0)], {1: [(500, 20, 4)]})
    assert len(rows(res["list"])) == 0 and res.counts.BUY == 0 and P.selected is None
    P.Detail()  # nothing selected: no error


def test_v12_unknown_confidence_and_competition_never_zero():
    lua, g = client()
    P, _ = panel_with(lua, g, [make_detail(item_id=1)], {1: [(500, 20, 4), (1000, 50, 10)]})
    E = g.MarketLadderEngine
    stale = E.Analyze(lua_item(lua, make_detail()), lua_cfg(E, lua, ladder_max_age_hours=0.5),
                      ctx(lua, ladder_at=NOW - timedelta(minutes=45)))
    assert stale.quantity > 0 and P.V.Comp(stale) == "UNKNOWN"
    nothing = E.Analyze(lua_item(lua, make_detail(), ladder=[], live_only=True), lua_cfg(E, lua), ctx(lua))
    assert nothing.data_confidence is None and P.V.Conf(nothing) == "UNKNOWN" and P.V.Comp(nothing) == "N/A"


def test_v12_long_names_and_huge_gold():
    lua, g = client(money=10_000_000_000)  # 1,000,000 g
    d = make_detail(item_id=1)
    d.item.name = "An Exceptionally Long Item Name That Would Never Fit In The Column Of The Table"
    P, res = panel_with(lua, g, [d], {1: [(500, 20, 4), (1000, 50, 10)]}, money=10_000_000_000)
    assert res.top[1].name.startswith("An Exceptionally")
    o = res.top[1]
    o.cost, o.max_buy = 123_456_789, 2_000_000  # forced: 12,345 g
    c = P.Cells(o)
    assert c.cost.endswith("/1") and c.buy.endswith("/1")  # gold only from 100 g up: fits its column
    P.Table(True)


def test_v12_stale_blackwater_history():
    lua, g = client()
    P, res = panel_with(lua, g, [make_detail(item_id=1)], {1: [(500, 20, 4), (1000, 50, 10)]},
                        hist_at=NOW - timedelta(hours=13))
    o = res["list"][1]
    assert res.counts.BUY == 0 and "Unverified market data (old or incomplete)" in rows(P.V.Reasons(o))


def test_v12_refresh_keeps_old_results_shown():
    lua, g = client()
    P, res = panel_with(lua, g, [make_detail(item_id=1)], {1: [(500, 20, 4), (1000, 50, 10)]})
    g.STARTED, g.XEQoL.Auction.READY = False, True
    g.MarketLadder.Refresh()
    same = lua.eval("rawequal")
    assert g.MarketLadder.state == "scanning" and same(g.MarketLadder.result, res) and same(P.shown, res)
    P.Status()


def test_v12_layout_narrow_and_wide():
    lua, g = client()
    P, _ = panel_with(lua, g, [make_detail(item_id=1)], {1: [(500, 20, 4), (1000, 50, 10)]})
    P.Resize(510)   # XE's own window
    assert P.wide is False
    P.Resize(790)   # docked in the auction house
    assert P.wide is True


def test_v13_scan_keeps_own_listings_cut_and_unknown_sellers():
    text = history.render([make_detail(item_id=i, subclass=f"S{i}") for i in (1, 2)], KEY, "eu/2/114", NOW, NOW)
    lua, g = client(history_text=text)
    g.registered.builder(lua.eval("CreateFrame")())
    mine = [{"id": 1, "name": "Item 1", "count": 10, "buyout": 9000, "owner": "Me"}] * 2  # 20 of yours at 900c
    unknown = [{"id": 1, "name": "Item 1", "count": 1, "buyout": 2000}]  # seller unreadable: counted as other
    deep = {2: [(500 + i, 1, 1) for i in range(40)] + [(1000, 50, 10)]}  # 41 price levels
    ml = full_scan(lua, g, auctions({1: [(500, 20, 4), (1000, 50, 10)]} | deep) + mine + unknown)
    db = g.MarketLadderDB[KEY]
    assert db.own[1] == "900:20:2" and db.nown[1] == 1 and db.cut[2] == 1000 and db.cut[1] is None
    assert db["items"][1] == "500:20:4;1000:50:10;2000:1:1" and len(db["items"][2].split(";")) == 40
    by_id = {o.id: o for o in rows(ml.result.list)}
    o1 = by_id[1]
    assert o1.competing_own == 20 and o1.max_buy == 500  # yours compete, never bought
    P = ml.panel
    assert (P.V.Comp(o1, "own"), P.V.Comp(o1, "other")) == ("20", str(o1.competing - 20))
    o2 = by_id[2]
    assert o2.decision == "WATCH" and "ladder_truncated" in rows(o2.rejections) and P.V.Comp(o2).startswith(">= ")


def check_client():
    """A full scan of item 1 (BUY: 20 @ 500c under 50 @ 1000c), then the clock 10 min on."""
    text = history.render([make_detail(item_id=1)], KEY, "eu/2/114", NOW, NOW)
    lua, g = client(history_text=text)
    g.registered.builder(lua.eval("CreateFrame")())
    ml = full_scan(lua, g, auctions({1: [(500, 20, 4), (1000, 50, 10)]}))
    assert ml.result.top[1].decision == "BUY" and ml.result.top[1].max_buy == 500
    g.NOW = TS + 600
    return lua, g, ml


def test_v13_click_checks_live_and_the_cheap_listings_are_gone():
    # the screenshot's case: the scan's cheap units were bought since; the house now has 444 at 1149c, 10 of them yours
    lua, g, ml = check_client()
    P = ml.panel
    assert ml.Check(1) and g.SENT_ID == 1
    assert "checking live" in rows(P.DetailLines(ml.result.top[1])[1])[5][2]
    g.SEARCH = ltable(lua, {"rows": [{"unitPrice": 1149, "quantity": 434},
                                     {"unitPrice": 1149, "quantity": 10, "containsOwnerItem": True, "numOwnerItems": 10}]})
    lua.eval("fire")("COMMODITY_SEARCH_RESULTS_UPDATED", 1)
    lua.eval("flush")()
    lad = ml.live
    assert [(l.p, l.u) for l in rows(lad.ladders[1])] == [(1149, 434)] and [(l.p, l.u) for l in rows(lad.own[1])] == [(1149, 10)]
    assert lad.checked[1] == TS + 600 and lad.cut[1] is None
    # nothing under the reference price is left: no longer an opportunity, the detail says so instead of another row
    assert all(o.id != 1 for o in rows(ml.result.list)) and P.selected == 1
    P.Detail()


def test_v13_click_check_keeps_buy_with_a_fresh_stamp_and_a_partial_page_cut():
    lua, g, ml = check_client()
    assert ml.Check(1)
    g.SEARCH = ltable(lua, {"rows": [{"unitPrice": 500, "quantity": 20}, {"unitPrice": 1000, "quantity": 50}], "full": False})
    lua.eval("fire")("COMMODITY_SEARCH_RESULTS_UPDATED", 1)
    lua.eval("flush")()
    o = ml.result.top[1]
    assert o.ladder_at == TS + 600 and ml.live.cut[1] == 1001  # only the first page: past 1000c unknown
    assert o.decision == "BUY" and o.competing_complete is True and o.target < 1001
    assert rows(ml.panel.DetailLines(o)[1])[5][2].startswith("Live check")


def quick_scan(lua, g, prices):
    g.BROWSE = ltable(lua, [{"itemKey": {"itemID": i}, "minPrice": p, "totalQuantity": 1} for i, p in prices])
    lua.execute("C_AuctionHouse.GetBrowseResults = function() return BROWSE end")
    lua.eval("fire")("AUCTION_HOUSE_BROWSE_RESULTS_UPDATED")
    g.XEQoL.Auction.OnScanDone(g.NOW)
    lua.eval("flush")()


def test_quick_scan_drops_the_gone_cheap_levels():
    lua, g, ml = check_client()
    quick_scan(lua, g, [(1, 1200), (1, 1000)])  # two keys of item 1: the lowest stands
    assert ml.browse[1].p == 1000 and ml.result.live.quick == 1 and ml.result.live.at == TS + 600
    assert [(l.p, l.u) for l in rows(ml.live.ladders[1])] == [(500, 20), (1000, 50)]  # the saved scan is untouched
    # the 500c units are gone: nothing under the reference price is left, no longer an opportunity
    assert all(o.id != 1 or o.decision != "BUY" for o in rows(ml.result.list))


def test_quick_scan_cheaper_listing_is_a_risk_note_and_older_browse_is_ignored():
    lua, g, ml = check_client()
    quick_scan(lua, g, [(1, 400)])
    o = ml.result.top[1]
    assert o.decision == "BUY" and o.max_buy == 500
    assert any("listed at" in r and "Quick scan" in r for r in rows(o.risks))
    # a click check after it is newer: the browse no longer applies
    g.NOW = TS + 700
    assert ml.Check(1)
    g.SEARCH = ltable(lua, {"rows": [{"unitPrice": 500, "quantity": 20}, {"unitPrice": 1000, "quantity": 50}]})
    lua.eval("fire")("COMMODITY_SEARCH_RESULTS_UPDATED", 1)
    lua.eval("flush")()
    assert ml.result.live.quick == 0 and not any("Quick scan" in r for r in rows(ml.result.top[1].risks))


def test_v13_click_check_without_answer_fails_and_keeps_the_scan():
    lua, g, ml = check_client()
    assert ml.Check(1)
    lua.eval("flush")()  # the resend, then the wait runs out: no answer
    assert ml.checks[1].state == "failed" and g.SENT == 2
    assert ml.result.top[1].decision == "BUY" and ml.live.checked is None
    assert "live check failed" in rows(ml.panel.DetailLines(ml.result.top[1])[1])[5][2]
