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
    assert o.decision is Decision.BUY and not o.rejections
    assert (o.quantity, o.cost, o.max_buy_price, o.target_price) == (20, 10_000, 500, 1000)
    assert o.net_profit == 9_000  # 20000 - 1000 cut - 10000 cost, no expected deposit loss
    assert o.roi == 0.9
    assert o.scenarios["conservative"].price == 999
    assert o.scenarios["conservative"].net_profit == 8_981
    # 150 trusted buyers (50% of 300) vs 50 competing + 20 ours, supply shrinking -> 2.14x
    assert (o.liquidity, round(o.liquidity_coverage, 2)) == ("HIGH", 2.14)
    assert o.competing_below_target == 50 and o.competing_status == "CURRENT"
    assert o.url == f"{MARKET_URL}/item/1"
    assert not o.missing and not o.unverified


def test_expected_deposit_loss_and_low_liquidity():
    # trusted buyers = 50% of 40 = 20 vs 50 competing + 20 ours -> coverage 0.29
    o = analyze(make_detail(conf=40, poss=400, vendor=40), CFG, NOW, MARKET_URL)
    assert o.quantity == 20 and o.target_price == 1000
    assert round(o.liquidity_coverage, 3) == 0.286 and o.liquidity == "LOW"
    assert o.net_profit == 19_000 - 10_000 - 114  # one auction of 20: max(1s, 40c*20%*20)=160c, times (1 - 0.286)
    assert o.decision is Decision.WATCH and "liquidity" in o.rejections


def test_deposit_cost_per_auction_with_minimum():
    from wow_market.analyzer import deposit_cost

    assert deposit_cost(0, 885, 1, CFG) == 0
    assert deposit_cost(1, 885, 1, CFG) == 177  # real: Pilferer's Gloves, 24h post
    assert deposit_cost(5, 87, 20, CFG) == 100  # real: Raptor Flesh x5 -> the 1s minimum
    assert deposit_cost(45, 50, 20, CFG) == 200 + 200 + 100  # two full stacks + a remainder at the minimum
    assert deposit_cost(3, 1000, 1, CFG) == 600  # non-stackable: one auction per unit


def test_deposit_minimum_can_wipe_out_cheap_flips():
    # 20 units bought at 5c, sold at 9c: gross margin ~71c, but if only a third sells the 1s deposit dominates
    o = analyze(make_detail(ladder=((5, 20, 4), (10, 50, 10)), conf=20, poss=200, vendor=1, history=[10] * 72, usual=10),
                CFG, NOW, MARKET_URL)
    assert o.scenarios["conservative"].net_profit < 0
    assert o.decision is not Decision.BUY
    assert {"deposit_risk", "min_profit"} <= set(o.rejections)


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
    o = analyze(make_detail(history=[1000] * 48 + [700] * 24), CFG, NOW, MARKET_URL)
    assert round(o.trend, 6) == -0.3
    assert o.decision is Decision.WATCH
    assert any("trending down" in r for r in o.risks)


def test_rare_buyer_category_needs_sales_evidence():
    o = analyze(make_detail(conf=3, poss=300, class_name="Armor", subclass="Plate"), CFG, NOW, MARKET_URL)
    assert o.decision is not Decision.BUY
    assert any("rare buyers" in r for r in o.risks)


def test_no_profitable_resale_is_avoid():
    # cheapest ask is already at the reference price
    o = analyze(make_detail(ladder=((1000, 20, 2), (1010, 50, 5))), CFG, NOW, MARKET_URL)
    assert o.decision is Decision.AVOID and o.quantity == 0


def test_max_cost_shrinks_position():
    o = analyze(make_detail(), CFG, NOW, MARKET_URL, max_cost=5_000)
    assert (o.quantity, o.cost) == (10, 5_000)  # two stacks of 5 at 5s


def test_real_blackwater_fixture_parses_and_analyses():
    raw = json.loads((Path(__file__).parent / "fixtures_item_14047.json").read_text(encoding="utf-8"))
    d = ItemDetail.model_validate(raw)
    assert d.item.name == "Runecloth" and d.item.sell_price == 400
    assert all(isinstance(lvl.price, int) for lvl in d.ladder)
    o = analyze(d, CFG, d.captured_at, MARKET_URL)
    assert o.lowest_ask == 599 and o.decision in set(Decision)


def _shared(median, high, available=True):
    from wow_market.models import SharedSales

    return SharedSales(available=available, days=30, sales=10, units=200, sellers=4, minimum_sellers=3,
                       low_unit_copper=median - 10, median_unit_copper=median, high_unit_copper=high)


def test_real_sales_support_target():
    from wow_market.analyzer import apply_real_sales

    o = apply_real_sales(analyze(make_detail(), CFG, NOW, MARKET_URL), _shared(1000, 1200))
    assert o.real_sales_ok is True and o.decision is Decision.BUY
    assert any("target supported by real sales" in r for r in o.reasons)


def test_target_above_highest_real_sale_downgrades():
    from wow_market.analyzer import apply_real_sales

    o = apply_real_sales(analyze(make_detail(), CFG, NOW, MARKET_URL), _shared(800, 900))
    assert o.real_sales_ok is False and o.decision is Decision.WATCH


def test_target_above_real_median_is_a_risk_only():
    from wow_market.analyzer import apply_real_sales

    o = apply_real_sales(analyze(make_detail(), CFG, NOW, MARKET_URL), _shared(800, 1500))
    assert o.real_sales_ok is False and o.decision is Decision.BUY
    assert any("above the real sale median" in r for r in o.risks)


def test_unavailable_real_sales_change_nothing():
    from wow_market.analyzer import apply_real_sales

    o = apply_real_sales(analyze(make_detail(), CFG, NOW, MARKET_URL), _shared(800, 900, available=False))
    assert o.real_sales_ok is None and o.decision is Decision.BUY and o.real_sales["available"] is False


def test_rockshard_competing_counts_units_left_at_our_buy_price():
    # Real in-game ladder (2026-11-15): 600 @ 49c, 2537 @ 66c. Buying 200 at 49c leaves 400 at 49c,
    # all cheaper than the 65c target, so they compete; the 66c wall does not.
    d = make_detail(ladder=((49, 600, 3), (66, 2537, 13)), conf=425, poss=6089, history=[78] * 72, usual=78)
    o = analyze(d, CFG, NOW, MARKET_URL, max_cost=200 * 49)
    assert (o.quantity, o.max_buy_price, o.target_price) == (200, 49, 65)
    assert o.competing_below_target == 400
    assert o.liquidity_basis["competing_at_or_below_target"] == 400


def test_old_ladder_makes_competing_unknown():
    o = analyze(make_detail(), CFG, NOW, MARKET_URL, source_time=NOW - timedelta(hours=2))
    assert o.competing_status == "UNKNOWN" and not o.unverified  # 2h: ladder too old, data not yet stale
