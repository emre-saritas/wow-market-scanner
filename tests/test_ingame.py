import asyncio
from datetime import timedelta

import httpx
import pytest
from conftest import MARKET_URL, NOW, make_detail
from test_client import _market_handler

from wow_market.analyzer import Decision, ScanConfig, analyze
from wow_market.client import BlackwaterClient, BlackwaterError
from wow_market.ingame import InGameError, annotate, load_xe, parse_book_record, realm_key
from wow_market.lua import LuaError, parse_saved_variables
from wow_market.scan import run_scan

T = int(NOW.timestamp())
BW_TIME = NOW - timedelta(hours=1)


def test_lua_parser_handles_savedvariables_shapes():
    text = r'''
XEDB = {
["a"] = { 1, 2, 3, }, -- [1]
["d"] = { [1] = "x", [3] = "y" },
["s"] = "q\"uo\\te\n\065",
["n"] = -12.5, ["h"] = 0x10, ["b"] = true, ["z"] = nil,
plain = { ["k"] = { }, },
}
OTHER = nil
'''
    g = parse_saved_variables(text)
    assert g["OTHER"] is None
    x = g["XEDB"]
    assert x["a"] == [1, 2, 3]
    assert x["d"] == {1: "x", 3: "y"}  # sparse keys stay a dict
    assert x["s"] == 'q"uo\\te\nA'
    assert (x["n"], x["h"], x["b"], x["z"]) == (-12.5, 16, True, None)
    assert x["plain"] == {"k": []}


def test_lua_parser_rejects_garbage():
    with pytest.raises(LuaError):
        parse_saved_variables("X = { @ }")


def test_book_record():
    e = parse_book_record(f"1100:{T}:50:3:s:v")
    assert (e.price, e.units, e.listings, e.source, e.flags) == (1100, 50, 3, "s", "v")
    assert e.seen_at == NOW
    assert parse_book_record("broken") is None


def test_realm_key():
    assert realm_key("eu", "normal", "horde") == "EU PvE-Horde"


XE_FILE = f'''
XEDB = {{
["shared"] = {{
 ["Auction"] = {{
  ["book"] = {{ ["EU PvE-Horde"] = {{
    [1] = "500:{T}:70:0:s:", [2] = "3000:{T}:70:0:q:", [3] = "600:{T - 10 * 3600}:70:0:s:", [4] = "bad",
    [7] = "500:{T}:160:0:s:",
  }} }},
  ["scans"] = {{ ["EU PvE-Horde"] = {{ ["t"] = {T - 600}, ["n"] = 3, ["full"] = true, ["secs"] = 9 }} }},
  ["hist"] = {{ ["EU PvE-Horde"] = {{ [7] = "|{T - 7200}:500:6:200:;{T - 3600}:500:6:120:;bad" }} }},
  ["posts"] = {{ ["EU PvE-Horde"] = {{ {{ ["id"] = 1, ["q"] = 5, ["m"] = 90, ["t"] = {T - 3600} }} }} }},
 }},
 ["Money"] = {{
  ["chars"] = {{
   ["Player-1"] = {{ ["faction"] = "Horde", ["realm"] = "CAMWOW EU4 Realm 5 PvE" }},
   ["Player-2"] = {{ ["faction"] = "Alliance", ["realm"] = "CAMWOW EU4 Realm 5 PvE" }},
  }},
  ["rec"] = {{
   ["Player-1"] = {{
    {{ ["s"] = "ah_buy", ["id"] = 1, ["q"] = 10, ["d"] = -500, ["t"] = {T} }},
    {{ ["s"] = "ah_fee", ["d"] = -12, ["t"] = {T} }},
    {{ ["s"] = "ah_sale", ["id"] = 1, ["q"] = 5, ["d"] = 433, ["g"] = 450, ["c"] = 23, ["p"] = 6, ["t"] = {T} }},
    {{ ["s"] = "ah_expired", ["id"] = 1, ["q"] = 5, ["d"] = 0, ["p"] = 6, ["t"] = {T} }},
    {{ ["s"] = "ah_expired", ["id"] = 2, ["q"] = 1, ["d"] = 0, ["p"] = 3, ["t"] = {T} }},
    {{ ["s"] = "ah_expired", ["id"] = 2, ["q"] = 1, ["d"] = 0, ["p"] = 3, ["t"] = {T} }},
    {{ ["s"] = "ah_cancel", ["id"] = 2, ["q"] = 1, ["d"] = 0, ["t"] = {T} }},
    {{ ["s"] = "loot_mob", ["d"] = 99, ["t"] = {T} }},
   }},
   ["Player-2"] = {{ {{ ["s"] = "ah_buy", ["id"] = 1, ["q"] = 99, ["d"] = -9999, ["t"] = {T} }} }},
  }},
 }},
}},
}}
'''


LADDER_FILE = f'''
MarketLadderDB = {{
["EU PvE-Horde"] = {{ ["t"] = {T - 600}, ["n"] = 30,
  ["items"] = {{ [1] = "500:20:4;1000:50:10", [7] = "500:60:6;1000:100:10", [9] = "bad;700:5:1;0:3:1" }},
  ["names"] = {{ [7] = "Item 7" }} }},
}}
'''


@pytest.fixture
def xe(tmp_path):
    p = tmp_path / "XE.lua"
    p.write_text(XE_FILE, encoding="utf-8")
    (tmp_path / "MarketLadder.lua").write_text(LADDER_FILE, encoding="utf-8")
    return load_xe(p, "EU PvE-Horde", now=NOW)


def test_load_ladder_and_hist(xe):
    assert xe.ladder_at == NOW - timedelta(minutes=10) and xe.ladder_error is None
    assert [(lvl.price, lvl.units) for lvl in xe.ladders[7]] == [(500, 60), (1000, 100)]
    assert [(lvl.price, lvl.units) for lvl in xe.ladders[9]] == [(700, 5)]  # malformed / zero-price levels skipped
    assert [p.units for p in xe.hist[7]] == [200, 120]
    e = {x.item_id: x for x in xe.fallback_entries(NOW)}[7]
    assert (e.name, e.units, e.minimum_ask_copper, e.possible_24h) == ("Item 7", 160, 500, 80)


def test_missing_ladder_file_is_reported(tmp_path):
    p = tmp_path / "XE.lua"
    p.write_text(XE_FILE, encoding="utf-8")
    d = load_xe(p, "EU PvE-Horde", now=NOW)
    assert d.ladders == {} and "MarketLadder.lua not found" in d.ladder_error
    assert d.summary(NOW, 2.0)["ladder"]["stale"] is True


def test_load_xe(xe):
    assert sorted(xe.book) == [1, 2, 3, 7]  # the broken record is skipped
    assert xe.last_scan_at == NOW - timedelta(minutes=10) and xe.last_scan_full
    assert xe.recent_posts == {1: 5}
    o1 = xe.outcomes[1]
    assert (o1.bought_units, o1.bought_cost, o1.sold_units, o1.sold_net) == (10, 500, 5, 427)  # other faction ignored
    assert o1.sell_through == 0.5
    assert o1.realized_pnl == 427 - 250 - 6  # net sales - avg cost of sold units - lost deposit
    assert xe.outcomes[2].sell_through == 0.0 and xe.outcomes[2].outcomes == 3
    assert xe.totals.deposits_paid == 12 and xe.totals.deposits_lost == 12


def test_load_xe_missing_realm_lists_keys(tmp_path):
    p = tmp_path / "XE.lua"
    p.write_text(XE_FILE, encoding="utf-8")
    with pytest.raises(InGameError, match="EU PvE-Horde"):
        load_xe(p, "EU PvP-Alliance")


def _buy(item_id=1, **kw):
    o = analyze(make_detail(item_id=item_id, **kw), ScanConfig(), NOW, MARKET_URL, source_time=BW_TIME)
    assert o.decision is Decision.BUY
    return o


def test_ingame_ladder_makes_buy_executable(xe):
    o = _buy(1)
    o.ladder_source = "XE"  # the allocator sets this when the plan came from the in-game ladder
    o = annotate(o, xe, NOW, 2.0, BW_TIME)
    assert (o.sources, o.data_confidence, o.decision) == ("XE ladder", "HIGH", Decision.BUY)


def test_matching_ingame_price_alone_is_not_executable(xe):
    o = annotate(_buy(1), xe, NOW, 2.0, BW_TIME)  # XE lowest 5s <= max buy 5s, but the plan is on Blackwater's ladder
    assert (o.sources, o.data_confidence, o.decision) == ("BW+XE ok", "HIGH", Decision.WATCH)
    assert o.rejections == ["unconfirmed"] and o.competing_status == "CURRENT"
    assert o.ingame["diff_vs_blackwater"] == 0.0 and o.ingame["newer_than_blackwater"]
    assert any("posted 5 units" in r for r in o.risks)


def test_newer_ingame_conflict_downgrades(xe):
    o = annotate(_buy(2), xe, NOW, 2.0, BW_TIME)  # XE 30s > max buy 5s, seen after Blackwater
    assert (o.sources, o.data_confidence, o.decision) == ("BW!=XE", "LOW", Decision.WATCH)
    assert "price_mismatch" in o.rejections and o.competing_status == "UNKNOWN"
    assert o.ingame["diff_vs_blackwater"] == 5.0


def test_older_ingame_conflict_is_only_reported(xe):
    xe.outcomes.pop(2)  # isolate the price check from item 2's poor own results
    o = annotate(_buy(2), xe, NOW, 2.0, NOW + timedelta(minutes=5))  # Blackwater newer than XE
    assert o.sources == "BW!=XE (XE older)" and o.data_confidence == "LOW"
    assert o.decision is Decision.WATCH and "unconfirmed" in o.rejections  # not executable, only theoretical


def test_stale_ingame_is_not_used(xe):
    o = annotate(_buy(3), xe, NOW, 2.0, BW_TIME)  # XE 6s but 10h old
    assert (o.sources, o.decision, o.data_confidence) == ("BW (XE stale)", Decision.WATCH, "MEDIUM")
    assert o.rejections == ["unconfirmed"]


def test_no_ingame_data():
    o = annotate(_buy(1), None, NOW, 2.0, BW_TIME)
    assert (o.sources, o.data_confidence, o.decision) == ("BW", "MEDIUM", Decision.WATCH)
    assert o.rejections == ["unconfirmed"]


def test_poor_own_sell_through_downgrades(xe):
    xe.book[2].price = 400  # make the price check pass so only own results matter
    o = annotate(_buy(2), xe, NOW, 2.0, BW_TIME)
    assert o.decision is Decision.WATCH
    assert any("own sell-through 0%" in r for r in o.risks)
    assert any("deposits" in r for r in o.risks)
    assert o.own_history["expired"] == 2 and o.own_history["sell_through"] == 0.0


def test_run_scan_with_ingame(xe):
    async def go():
        transport = httpx.MockTransport(_market_handler(BW_TIME))  # Blackwater older than the in-game ladder
        async with BlackwaterClient(transport=transport, backoff=0) as c:
            return await run_scan(ScanConfig(), "eu/2/114", client=c, now=NOW, ingame=xe)

    report = asyncio.run(go())
    ig = report["ingame"]
    assert ig["realm_key"] == "EU PvE-Horde" and ig["stale"] is False and ig["ladder"]["items"] == 3
    o = report["opportunities"][0]
    assert (o["sources"], o["decision"], o["data_confidence"], o["ladder_source"]) == ("XE ladder +SALES", "BUY", "HIGH", "XE")
    assert report["source"]["blackwater_error"] is None


def test_run_scan_without_blackwater_uses_ingame_data_only(xe):
    async def go():
        transport = httpx.MockTransport(lambda req: httpx.Response(503))
        async with BlackwaterClient(transport=transport, backoff=0, retries=0) as c:
            return await run_scan(ScanConfig(), "eu/2/114", client=c, now=NOW, ingame=xe)

    report = asyncio.run(go())
    assert "HTTP 503" in report["source"]["blackwater_error"] and report["source"]["stale"] is True
    assert report["opportunities"] == [] and report["stats"]["funnel"]["analysed"] >= 1
    rows = report["watchlist"] + report["avoided_top"]
    assert rows and all("no_history" in o["rejections"] and o["data_confidence"] == "LOW" for o in rows)
    assert all(o["sources"] == "XE only" for o in rows)


def test_run_scan_without_blackwater_or_ladder_fails(tmp_path):
    p = tmp_path / "XE.lua"
    p.write_text(XE_FILE, encoding="utf-8")
    xe_only = load_xe(p, "EU PvE-Horde", now=NOW)  # no MarketLadder.lua

    async def go():
        async with BlackwaterClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)), backoff=0, retries=0) as c:
            return await run_scan(ScanConfig(), "eu/2/114", client=c, now=NOW, ingame=xe_only)

    with pytest.raises(BlackwaterError):
        asyncio.run(go())


def test_run_scan_without_ingame_reports_why():
    async def go():
        async with BlackwaterClient(transport=httpx.MockTransport(_market_handler(NOW)), backoff=0) as c:
            return await run_scan(ScanConfig(), "eu/2/114", client=c, now=NOW, ingame_error="XE.lua not found")

    assert asyncio.run(go())["ingame"] == {"source": "XE addon SavedVariables", "available": False, "error": "XE.lua not found"}


def test_unknown_ladder_is_not_executable_and_lowers_confidence(xe):
    o = analyze(make_detail(item_id=1), ScanConfig(), NOW, MARKET_URL, source_time=NOW - timedelta(hours=1.7))
    o = annotate(o, xe, NOW, 2.0, NOW - timedelta(hours=1.7))
    assert o.competing_status == "UNKNOWN" and o.sources == "BW+XE ok"
    assert o.decision is Decision.WATCH and o.rejections == ["unconfirmed", "ladder_unverified"]
    assert o.data_confidence == "MEDIUM"  # would be HIGH with a current ladder


def test_ingame_unit_change_makes_ladder_depth_unknown(xe):
    xe.book[1].units = 140  # Blackwater ladder holds 70 units; in-game now twice as many
    o = annotate(_buy(1), xe, NOW, 2.0, BW_TIME)
    assert o.competing_status == "UNKNOWN" and "ladder_unverified" in o.rejections
    assert any("listed units changed" in r for r in o.risks)


def test_zero_recorded_sales_is_not_zero_sell_through(xe):
    xe.totals.sales = 0  # XE never classified a sale mail
    for oc in xe.outcomes.values():
        oc.sales = 0
    s = xe.summary(NOW, 2.0)
    assert s["sales_tracked"] is False and s["own_results"]["sell_through"] is None
    o = annotate(_buy(2), xe, NOW, 2.0, BW_TIME)
    assert "own_results" not in o.rejections and o.own_history["sell_through"] is None


def test_funnel_explains_why_nothing_was_bought():
    async def go():
        async with BlackwaterClient(transport=httpx.MockTransport(_market_handler(NOW)), backoff=0) as c:
            return await run_scan(ScanConfig(), "eu/2/114", client=c, now=NOW)

    f = asyncio.run(go())["stats"]["funnel"]
    assert (f["listed"], f["eligible"], f["executable_buy"]) == (2, 2, 0)
    assert f["rejected_any"] == {"unconfirmed": f["analysed"]} and f["theoretical"] == f["analysed"]


def test_v13_ladder_file_carries_own_listings_cut_and_unknown_sellers(tmp_path):
    p = tmp_path / "XE.lua"
    p.write_text(XE_FILE, encoding="utf-8")
    (tmp_path / "MarketLadder.lua").write_text(LADDER_FILE.replace(
        '["names"]', '["own"] = { [1] = "900:40:2" }, ["cut"] = { [7] = 1200 }, ["nown"] = { [1] = 3 }, ["names"]'),
        encoding="utf-8")
    d = load_xe(p, "EU PvE-Horde", now=NOW)
    assert d.ladder_extras(1) == {"ladder_cut": None, "own_ladder": [d.own_ladders[1][0]], "own_unknown": 3}
    assert (d.own_ladders[1][0].price, d.own_ladders[1][0].units) == (900, 40)
    assert d.ladder_extras(7) == {"ladder_cut": 1200, "own_ladder": [], "own_unknown": 0}


def test_pre_v13_ladder_file_has_own_listings_untracked(xe):
    assert xe.own_ladders is None and xe.ladder_extras(1)["own_ladder"] is None
