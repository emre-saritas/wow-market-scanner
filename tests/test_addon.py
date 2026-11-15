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


def lua_item(lua, d, ladder=None, live_only=False, tier=None):
    lad = [{"p": lvl.price, "u": lvl.units, "n": lvl.listings} for lvl in (ladder if ladder is not None else d.ladder)]
    it = {"id": d.item.id, "name": d.item.name, "class": d.item.class_name, "subclass": d.item.subclass_name,
          "vendor": d.item.sell_price, "stackable": d.item.stackable, "ladder": lad}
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
    assert o.roi == pytest.approx(py.roi) and o.score == pytest.approx(py.score, abs=1e-3)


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
    # demand 500: 400 cheaper + 200 ours does not clear at 65c, so it must undercut the 49c stock -> loss
    d = make_detail(ladder=((49, 600, 30), (66, 300, 10)), conf=500, usual=65, history=[65] * 72, vendor=1,
                    new24=0, removed24=500)
    o = E.Analyze(lua_item(lua, d), lua_cfg(E, lua), ctx(lua))
    assert o.quantity == 200 and o.max_buy == 49 and o.target < 49 and o.decision == "AVOID"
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
local function stub() local s; s = setmetatable({}, { __index = function(_, k)
    if k == "GetStringHeight" or k == "GetFrameLevel" then return function() return 0 end end
    if k == "IsVisible" then return function() return true end end
    if k == "IsShown" then return function() return false end end
    if k == "SetScript" then return function(_, name, f) if name == "OnEvent" then HANDLERS[#HANDLERS + 1] = f end return s end end
    return function() return s end end, __call = function() return s end }); return s end
queue, HANDLERS = {}, {}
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
}
XEQoL = { Auction = { open = true, READY = true, dump = { startTime = 0 }, Key = function() return "EU PvE-Horde" end,
    DumpReady = function() if XEQoL.Auction.READY then return true end return false, "wait", 600 end,
    DumpStart = function() XEQoL.Auction.dump.startTime = NOW; STARTED = true; return true end,
    DumpText = function() return "waiting" end,
    RegisterTab = function(def) registered = def end } }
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


def test_window_fallback_without_xe_tabs():
    _, g = client(tabs=False)
    assert g.SLASH_MARKETLADDER1 == "/mladder"
