import json
from datetime import timedelta
from pathlib import Path

import pytest

from conftest import MARKET_URL, NOW, make_detail

from wow_market.analyzer import Decision, ScanConfig, analyze, buy_plans, deposit_cost, pick_target
from wow_market.money import net_after_cut
from wow_market.models import ItemDetail, LadderLevel

CFG = ScanConfig()


def L(price, units, listings=1):
    return LadderLevel(price=price, units=units, listings=listings)


def test_buy_plans_respects_cost_qty_and_stacks():
    plans = list(buy_plans([L(50, 20, 4), L(100, 50, 10)], cost_cap=1_600, qty_cap=100))
    # QTY_STEPS inside level 1 in whole stacks of 5 (1, 2, 3 round to 0), level 1 fully (1000c),
    # then 600c left buys 6 units at 100c -> rounded down to one stack of 5
    assert [(q, c, p) for q, c, p, _ in plans] == [(5, 250, 50), (10, 500, 50), (15, 750, 50), (20, 1000, 50), (25, 1500, 100)]
    assert plans[0][3][0].units == 15  # the rest of level 1 stays in the ladder ahead of level 2
    assert plans[-1][3][0].units == 45  # remaining ladder after the partial buy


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
    # trusted buyers = 50% of 30 = 15 vs 50 competing + 20 ours -> coverage 0.21; even undercutting the 50
    # (999c, only our 20 ahead) leaves 15/20 = 0.75x, so no price makes it liquid
    o = analyze(make_detail(conf=30, poss=400, vendor=40), CFG, NOW, MARKET_URL)
    # the price search finds the undercut: 20 at 999c, only liquidity fails (0.75x)
    assert o.quantity == 20 and o.target_price == 999
    assert round(o.liquidity_coverage, 3) == 0.75 and o.liquidity == "LOW"
    # only floor(20 * 0.75) = 15 units sell; 5 are held at vendor 40c; 160c deposit lost times (1 - 0.75)
    assert o.scenarios["base"].units_sold == 15
    assert o.net_profit == net_after_cut(15 * 999, CFG.ah_fee) + 5 * 40 - 10_000 - 40
    c = o.scenarios["conservative"]  # same sold/held split, deposits lost on the 5 held units
    assert c.net_profit == net_after_cut(c.price * 15, CFG.ah_fee) + 5 * 40 - deposit_cost(5, 40, 20, CFG) - 10_000
    assert o.decision is Decision.WATCH and o.rejections == ["liquidity"]
    at_1000 = [op for op in o.quantity_options if op["target"] == 1000]
    assert at_1000 and all(op["coverage"] == 0.214 for op in at_1000)
    assert o.quantity_note.startswith("no plan of 5-20 units passes the risk limits")


def test_undercut_target_when_the_demand_target_is_illiquid():
    # 20 trusted buyers: at 1000c the 50 competing units sell first (0.29x), at 999c only our 20 are listed (1.00x)
    o = analyze(make_detail(conf=40, poss=400, vendor=40), CFG, NOW, MARKET_URL)
    assert (o.decision, o.quantity, o.target_price, o.competing_below_target) == (Decision.BUY, 20, 999, 0)
    assert o.liquidity == "MEDIUM" and o.liquidity_coverage == 1.0
    # 1c lower but no expected deposit loss: the liquid plan also nets most, so nothing bigger was rejected
    assert o.quantity_note.startswith("20 units at 9s 99c selected: best base + conservative net (89s 81c / 89s 81c) of 8 plans")
    assert o.quantity_options[0]["target"] == 999
    assert all("liquidity" in op["fails"] for op in o.quantity_options if op["target"] == 1000)


def test_quantity_picks_best_base_plus_conservative_not_most_base():
    d = make_detail(ladder=((300, 20, 4), (800, 60, 4), (850, 50, 10)), conf=200, poss=300, vendor=5)
    o = analyze(d, CFG, NOW, MARKET_URL)
    chosen = o.quantity_options[0]
    big = next(op for op in o.quantity_options if op["qty"] == 50 and op["target"] == chosen["target"])
    assert o.decision is Decision.BUY and o.quantity == 20 and not big["fails"]
    assert big["net"] > chosen["net"]  # 50 nets most in the base case, but its downside drops more
    assert big["net"] + big["conservative_net"] < chosen["net"] + chosen["conservative_net"]
    assert o.quantity_note.startswith("50 units at 8s 49c nets more (1g 3s 27c) but its conservative net is only")


def test_no_plan_names_why_no_quantity_and_price_exists():
    def why(**kw):
        o = analyze(make_detail(**kw), CFG, NOW, MARKET_URL)
        assert o.decision is Decision.AVOID and "no_plan" in o.rejections
        return o.no_plan_reason

    assert why(ladder=((1000, 20, 4),)) == "no_margin"  # cheapest ask = the 1000c reference
    assert why(conf=2, poss=0) == "thin_demand"  # 2 x 40% of a day's sales is under one unit
    assert why(ladder=((500, 400, 1), (1000, 50, 10))) == "over_item_cap"  # one 400-unit auction at 5s > 3g
    healthy = analyze(make_detail(), CFG, NOW, MARKET_URL)
    assert healthy.quantity and healthy.no_plan_reason is None


def test_quick_flip_takes_a_lower_roi_only_on_high_liquidity_without_conservative_loss():
    from dataclasses import replace

    from wow_market.analyzer import QUICK_FLIP, QUICK_FLIP_MIN_ROI

    qf = replace(CFG, profile=QUICK_FLIP, min_roi=QUICK_FLIP_MIN_ROI)
    # 8s 50c buy, 9s 99c relist: ~11% ROI, 1500 trusted buyers for our 20 units and no fresh supply (HIGH)
    liquid = make_detail(ladder=((850, 20, 4), (1000, 50, 10)), conf=3000, new24=0)
    o = analyze(liquid, CFG, NOW, MARKET_URL)
    assert o.decision is not Decision.BUY and "roi" in o.rejections  # balanced: under 20%
    q = analyze(liquid, qf, NOW, MARKET_URL)
    assert q.decision is Decision.BUY and q.liquidity == "HIGH" and 0.10 <= q.roi < 0.20
    assert q.scenarios["conservative"].net_profit >= 0
    # the same margin on MEDIUM liquidity is no quick flip
    thin = analyze(make_detail(ladder=((850, 20, 4), (1000, 50, 10)), conf=60), qf, NOW, MARKET_URL)
    assert thin.decision is not Decision.BUY and "liquidity" in thin.rejections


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
    at_65 = next(op for op in o.quantity_options if op["target"] == 65)
    assert (at_65["qty"], at_65["max_buy"], at_65["competing"]) == (200, 49, 400)
    at_78 = next(op for op in o.quantity_options if op["target"] == 78)
    assert at_78["competing"] == 400 + 2537  # above the 66c wall it competes too


def test_old_ladder_makes_competing_unknown():
    o = analyze(make_detail(), CFG, NOW, MARKET_URL, source_time=NOW - timedelta(hours=2))
    assert o.competing_status == "UNKNOWN" and not o.unverified  # 2h: ladder too old, data not yet stale


# --- V1.3 risk-aware quantity optimisation (scenarios A-G)

KABOB = dict(ladder=((200, 87, 9), (250, 60, 6), (300, 61, 5), (309, 200, 10)), conf=216, poss=165, vendor=50,
             history=[310] * 72, usual=310, new24=300, removed24=500, class_name="Consumable", subclass="Food & Drink")


def test_a_kabob_smaller_quantity_does_not_fix_liquidity_but_a_lower_price_does():
    # 87 at 2s, 121 competing below the 3s 8c target, 216 / 165 inferred sales: 108 trusted buyers
    o = analyze(make_detail(**KABOB), CFG, NOW, MARKET_URL)
    # the 2s units we leave behind still sell before ours: at one price every size has the same coverage
    at_249 = [op for op in o.quantity_options if op["target"] == 249]
    assert len(at_249) >= 4 and len({op["coverage"] for op in at_249}) == 1
    # the next undercut up (2s 99c) already has the 2s 50c level ahead of ours: LOW
    at_299 = next(op for op in o.quantity_options if op["target"] == 299)
    assert at_299["coverage"] < 1 and "liquidity" in at_299["fails"]
    # quantity and price searched together: undercutting the 2s 50c level leaves only ours ahead (MEDIUM),
    # and that pair fails only the 20% ROI minimum (18%)
    assert (o.decision, o.quantity, o.target_price, o.competing_below_target) == (Decision.WATCH, 87, 249, 0)
    assert o.liquidity == "MEDIUM" and o.rejections == ["roi"] and o.scenarios["conservative"].net_profit >= 0
    assert o.quantity_note.startswith("no plan of 9-97 units passes the risk limits; 87 units at 2s 49c comes closest (ROI 18%)")


def test_a_kabob_becomes_buy_only_when_an_undercut_is_liquid():
    # same item, but only 20 units sit between 2s and the target: undercutting them (2s 99c) leaves only ours ahead
    d = make_detail(**{**KABOB, "ladder": ((200, 87, 9), (300, 20, 2), (309, 200, 10))})
    o = analyze(d, CFG, NOW, MARKET_URL)
    assert (o.decision, o.quantity, o.target_price, o.competing_below_target) == (Decision.BUY, 87, 299, 0)
    assert o.liquidity == "MEDIUM" and o.liquidity_coverage >= 1 and o.scenarios["conservative"].net_profit >= 0
    assert o.roi >= CFG.min_roi and o.net_profit >= CFG.min_profit and not o.rejections
    # the illiquid 3s 8c plan no longer nets most once its unsold units are counted
    assert o.quantity_note.startswith("87 units at 2s 99c selected: best base + conservative net")


def test_b_dynamite_moderate_downtrend_is_priced_into_the_conservative_case():
    # the lowest ask fell 15% (between the 10% balanced limit and twice it): not a rejection by itself; the target is
    # capped by the last 24h's asks (8s 50c) and the conservative case assumes another 15% fall (7s 22c)
    d = make_detail(ladder=((500, 50, 5), (1000, 100, 10)), history=[1000] * 48 + [850] * 24, usual=1000)
    o = analyze(d, CFG, NOW, MARKET_URL)
    assert round(o.trend, 2) == -0.15 and "trend" not in o.rejections
    assert o.target_price == 850 and o.scenarios["conservative"].price == 722
    assert o.decision is Decision.BUY and o.scenarios["conservative"].net_profit > 0
    assert any("conservative case assumes it falls as much again" in r for r in o.risks)
    # bought too close to the falling price, the same trend is no BUY: the margin does not survive it
    thin = analyze(make_detail(ladder=((700, 50, 5), (1000, 100, 10)), history=[1000] * 48 + [850] * 24, usual=1000),
                   CFG, NOW, MARKET_URL)
    assert thin.decision is not Decision.BUY and "roi" in thin.rejections


def test_c_dense_stone_severe_downtrend_never_buy():
    d = make_detail(ladder=((300, 72, 6), (1000, 100, 10)), history=[1000] * 48 + [590] * 24, usual=1000)
    o = analyze(d, CFG, NOW, MARKET_URL)
    assert round(o.trend, 2) == -0.41 and "trend" in o.rejections and o.decision is not Decision.BUY
    assert any(op["qty"] < o.quantity for op in o.quantity_options)


def test_e_more_units_into_a_dearer_level_reprices_cost_and_roi():
    d = make_detail(ladder=((300, 40, 8), (450, 200, 20), (1000, 500, 50)), conf=2000)
    o = analyze(d, CFG, NOW, MARKET_URL)
    opts = {op["qty"]: op for op in o.quantity_options}
    deep = [op for op in o.quantity_options if op["qty"] > 40]
    assert deep and all(op["max_buy"] == 450 and op["cost"] == 40 * 300 + (op["qty"] - 40) * 450 for op in deep)
    assert all(op["roi"] == round(op["net"] / op["cost"], 3) for op in opts.values())
    shallow = [op for op in o.quantity_options if op["qty"] <= 40 and op["target"] == deep[0]["target"]]
    assert all(s["roi"] > deep[0]["roi"] for s in shallow)  # the dearer units dilute the ROI


def test_f_no_safe_quantity_keeps_watch_or_avoid():
    o = analyze(make_detail(**KABOB), CFG, NOW, MARKET_URL)
    assert o.decision is not Decision.BUY and all(op["fails"] for op in o.quantity_options)
    o = analyze(make_detail(ladder=((990, 50, 5), (1000, 50, 5))), CFG, NOW, MARKET_URL)  # no margin at any size
    assert o.decision is Decision.AVOID and all({"roi", "min_profit"} <= set(op["fails"]) for op in o.quantity_options)


def test_g_smaller_position_loses_less_gold_but_not_a_smaller_share():
    # (the conservative formula itself: test_expected_deposit_loss_and_low_liquidity)
    o = analyze(make_detail(**KABOB), CFG, NOW, MARKET_URL)
    # below the full 87, 2s units are left: the conservative case undercuts them (1s 99c) and loses
    by_qty = sorted((op for op in o.quantity_options if op["target"] == 249 and op["qty"] < 87), key=lambda op: op["qty"])
    assert len(by_qty) >= 3 and all(op["conservative_net"] < 0 for op in by_qty)
    assert by_qty[0]["conservative_net"] > by_qty[-1]["conservative_net"]
    shares = {round(op["conservative_net"] / op["cost"], 2) for op in by_qty}
    assert len(shares) == 1


# --- V1.3 competition accuracy: own listings and the cut ladder

def test_listings_at_the_target_price_compete():
    rest = [L(100, 10), L(200, 5)]
    assert pick_target(rest, qty=5, demand=100, cap=100) == (100, 10)  # 10 @ 100c sit exactly at the target


def test_own_listings_compete_but_are_never_bought():
    base = analyze(make_detail(), CFG, NOW, MARKET_URL)
    # 30 of yours at 400c (cheaper than any other seller), 40 at 900c, 25 above the target
    own = [L(400, 30, 3), L(900, 40, 2), L(1100, 25, 1)]
    o = analyze(make_detail().model_copy(update={"own_ladder": own}), CFG, NOW, MARKET_URL)
    assert (o.max_buy_price, o.cost) == (base.max_buy_price, base.cost) and o.max_buy_price == 500
    assert o.target_price == base.target_price == 1000
    assert o.competing_below_target == base.competing_below_target + 70 and o.competing_own == 70
    b = o.liquidity_basis
    assert (b["other_sellers_at_or_below_target"], b["your_listings_at_or_below_target"]) == (base.competing_below_target, 70)
    assert any("70 your listings" in r for r in o.reasons)


def test_fresh_supply_is_not_counted_twice_with_listed_stock():
    base = analyze(make_detail(), CFG, NOW, MARKET_URL)
    o = analyze(make_detail().model_copy(update={"own_ladder": [L(900, 40)]}), CFG, NOW, MARKET_URL)
    b = o.liquidity_basis
    # fresh supply is a flow estimate from the other sellers' ladder mix: your listed stock leaves it unchanged
    assert b["fresh_supply_expected_at_or_below_target"] == base.liquidity_basis["fresh_supply_expected_at_or_below_target"]
    units = b["competing_at_or_below_target"] + b["our_quantity"] + b["fresh_supply_expected_at_or_below_target"]
    assert b["coverage"] == pytest.approx(b["trusted_buyers"] / units, abs=2e-3)


def test_target_past_the_cut_ladder_is_incomplete_and_never_buy():
    o = analyze(make_detail().model_copy(update={"ladder_cut": 1000}), CFG, NOW, MARKET_URL)
    assert o.target_price == 1000 and not o.competing_complete
    assert o.decision is Decision.WATCH and o.rejections == ["ladder_truncated"]
    assert any("at least" in r for r in o.risks)


def test_target_below_the_cut_is_exact_and_can_buy():
    base = analyze(make_detail(), CFG, NOW, MARKET_URL)
    o = analyze(make_detail().model_copy(update={"ladder_cut": 1001}), CFG, NOW, MARKET_URL)
    assert o.competing_complete and o.decision is Decision.BUY
    assert o.competing_below_target == base.competing_below_target


def test_more_than_40_levels_cut_the_analysed_ladder():
    # 41 levels: all 40 analysed units are bought, the 1000c target sits on the 41st level (50 units not analysed),
    # so the 0 competing counted is only a minimum
    ladder = tuple((500 + i, 1, 1) for i in range(40)) + ((1000, 50, 10),)
    o = analyze(make_detail(ladder=ladder), CFG, NOW, MARKET_URL)
    assert o.liquidity_basis["ladder_cut_price"] == 1000
    assert (o.quantity, o.target_price, o.competing_below_target) == (40, 1000, 0) and not o.competing_complete
    assert o.decision is Decision.WATCH and o.rejections == ["ladder_truncated"]
