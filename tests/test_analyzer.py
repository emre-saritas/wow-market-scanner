import json
from datetime import timedelta
from pathlib import Path

from conftest import MARKET_URL, NOW, make_detail

from wow_market.analyzer import Decision, ScanConfig, analyze, buy_plans, pick_target
from wow_market.models import ItemDetail, LadderLevel

CFG = ScanConfig()


def L(price, units, listings=1):
    return LadderLevel(price=price, units=units, listings=listings)


def test_buy_plans_respects_cost_qty_and_stacks():
    plans = list(buy_plans([L(50, 20, 4), L(100, 50, 10)], cost_cap=1_600, qty_cap=100))
    # level 1 fully (1000c), then 600c left buys 6 units at 100c -> rounded down to one stack of 5
    assert [(q, c, p) for q, c, p, _ in plans] == [(20, 1000, 50), (25, 1500, 100)]
    assert plans[1][3][0].units == 45  # remaining ladder after the partial buy


def test_buy_plans_stops_when_nothing_affordable():
    assert list(buy_plans([L(500, 10)], cost_cap=400, qty_cap=10)) == []


def test_pick_target_undercuts_until_demand_clears():
    rest = [L(80, 30), L(100, 50)]
    # at 99 competing=30 (+qty 20) fits 60; at 100 competing=80 does not
    assert pick_target(rest, qty=20, demand=60, cap=100) == (99, 30)
    assert pick_target(rest, qty=20, demand=10, cap=100) == (None, 0)
    assert pick_target(rest, qty=20, demand=200, cap=90) == (90, 30)


def test_profitable_liquid_item_is_buy():
    o = analyze(make_detail(), CFG, NOW, MARKET_URL)
    assert o.decision is Decision.BUY
    assert (o.quantity, o.cost, o.max_buy_price, o.target_price) == (20, 1000, 50, 100)
    assert o.net_profit == 900  # 2000 - 100 cut - 1000 cost, no expected deposit loss
    assert o.roi == 0.9
    assert o.scenarios["conservative"].price == 99
    assert o.scenarios["conservative"].net_profit == 881
    assert o.url == f"{MARKET_URL}/item/1"
    assert not o.missing and not o.unverified


def test_expected_deposit_loss_and_low_fill():
    # demand = 20 + 0.25*200 = 70; confirmed-only fill = 20/70
    o = analyze(make_detail(conf=20, poss=200, vendor=40), CFG, NOW, MARKET_URL)
    assert o.quantity == 20 and o.target_price == 100
    assert round(o.est_fill_24h, 3) == 0.286
    assert o.net_profit == 1900 - 1000 - 86  # deposit 6c/unit * 20 * (1 - fill)
    assert o.decision is Decision.WATCH
    assert any("fill" in r for r in o.risks)


def test_zero_sales_is_avoid():
    o = analyze(make_detail(conf=0, poss=0), CFG, NOW, MARKET_URL)
    assert o.decision is Decision.AVOID
    assert o.liquidity == "NONE"
    assert any("no meaningful sales" in r for r in o.risks)


def test_missing_ladder_is_avoid_and_reported():
    o = analyze(make_detail(ladder=()), CFG, NOW, MARKET_URL)
    assert o.decision is Decision.AVOID
    assert "price ladder" in o.missing and o.unverified


def test_missing_history_never_buys():
    o = analyze(make_detail(history=[], usual=None), CFG, NOW, MARKET_URL)
    assert "recent price history" in o.missing
    assert o.unverified and o.decision is not Decision.BUY


def test_missing_vendor_value_reported():
    o = analyze(make_detail(vendor=None), CFG, NOW, MARKET_URL)
    assert any("vendor" in m for m in o.missing)


def test_stale_data_is_unverified_watch():
    old = NOW - timedelta(hours=5)
    o = analyze(make_detail(captured_at=old), CFG, NOW, MARKET_URL)
    assert o.unverified and o.decision is Decision.WATCH
    assert any("stale" in r for r in o.risks)


def test_downtrend_blocks_buy():
    o = analyze(make_detail(history=[100] * 48 + [70] * 24), CFG, NOW, MARKET_URL)
    assert round(o.trend, 6) == -0.3
    assert o.decision is Decision.WATCH
    assert any("trending down" in r for r in o.risks)


def test_rare_buyer_category_needs_sales_evidence():
    o = analyze(make_detail(conf=3, poss=300, class_name="Armor", subclass="Plate"), CFG, NOW, MARKET_URL)
    assert o.decision is not Decision.BUY
    assert any("rare buyers" in r for r in o.risks)


def test_no_profitable_resale_is_avoid():
    # cheapest ask is already at the reference price
    o = analyze(make_detail(ladder=((100, 20, 2), (101, 50, 5))), CFG, NOW, MARKET_URL)
    assert o.decision is Decision.AVOID and o.quantity == 0


def test_max_cost_shrinks_position():
    o = analyze(make_detail(), CFG, NOW, MARKET_URL, max_cost=500)
    assert (o.quantity, o.cost) == (10, 500)  # two stacks of 5 at 50c


def test_real_blackwater_fixture_parses_and_analyses():
    raw = json.loads((Path(__file__).parent / "fixtures_item_14047.json").read_text(encoding="utf-8"))
    d = ItemDetail.model_validate(raw)
    assert d.item.name == "Runecloth" and d.item.sell_price == 400
    assert all(isinstance(lvl.price, int) for lvl in d.ladder)
    o = analyze(d, CFG, d.captured_at, MARKET_URL)
    assert o.lowest_ask == 599 and o.decision in set(Decision)
