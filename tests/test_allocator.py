from datetime import timedelta
from pathlib import Path

from conftest import MARKET_URL, NOW, make_detail

from wow_market.allocator import allocate
from wow_market.analyzer import Decision, ScanConfig
from wow_market.ingame import BookEntry, InGameData, Outcome, parse_ladder

# 60 units at 5s -> 3g per item (the per-item cap); 200 trusted buyers vs 100 competing + 60 ours -> MEDIUM
LADDER = ((500, 60, 6), (1000, 100, 10))


def items(n, same_group=False):
    return [make_detail(item_id=i, ladder=LADDER, conf=400, removed24=1200,
                        subclass="Cloth" if same_group else f"Sub{i}") for i in range(n)]


BW_TIME = NOW - timedelta(hours=1)


def xe_confirming(ids, ladder="500:60:6;1000:100:10", at=NOW) -> InGameData:
    """A fresh in-game ladder, newer than Blackwater's, for every item: BUY means executable."""
    return InGameData(
        path=Path("XE.lua"), realm_key="EU PvE-Horde", file_mtime=NOW, last_scan_at=at, last_scan_full=True,
        last_scan_items=len(ids), book={i: BookEntry(500, at, 160, 0, "s", "") for i in ids},
        outcomes={}, totals=Outcome(), ladder_at=at, ladders={i: parse_ladder(ladder) for i in ids},
    )


def run(details, cfg=ScanConfig(), ingame="confirm"):
    xe = xe_confirming([d.item.id for d in details]) if ingame == "confirm" else ingame
    return allocate(details, cfg, NOW, MARKET_URL, source_time=BW_TIME, ingame=xe)


def test_top_five_within_budget():
    picked, others = run(items(7))
    assert len(picked) == 5
    assert sum(o.cost for o in picked) <= ScanConfig().budget
    assert all(o.cost <= ScanConfig().max_per_item for o in picked)
    assert all(o.decision is Decision.BUY and o.sources == "XE ladder" for o in picked)
    assert all(o.decision is not Decision.BUY for o in others)


def test_correlated_items_limited():
    picked, others = run(items(4, same_group=True))
    assert len(picked) == 2
    assert any("correlated" in o.rejections for o in others)


def test_position_resized_to_remaining_budget():
    picked, _ = run(items(2), cfg=ScanConfig(budget=45_000))
    assert [o.cost for o in picked] == [30_000, 15_000]


def test_never_forces_buys():
    bad = [make_detail(item_id=10 + i, conf=0, poss=0) for i in range(3)]
    picked, others = run(items(2) + bad)
    assert len(picked) == 2
    assert sum(o.decision is Decision.AVOID for o in others) == 3


def test_nothing_executable_without_ingame_confirmation():
    picked, others = run(items(2), ingame=None)
    assert picked == []
    assert all(o.rejections == ["unconfirmed"] for o in others)


def test_buy_plan_and_competing_come_from_the_ingame_ladder():
    # Blackwater: 60 units at 5s. The newer in-game ladder: 20 at 5s, then 30 at 6s and 100 at 10s.
    xe = xe_confirming([0], ladder="500:20:2;600:30:3;1000:100:10")
    picked, others = run(items(1), ingame=xe)
    o = (picked + others)[0]
    assert (o.ladder_source, o.lowest_ask, o.supply) == ("XE", 500, 150)
    assert o.quantity == 50 and o.max_buy_price == 600  # deeper into the in-game ladder, not Blackwater's 60 @ 5s
    assert (o.target_price, o.competing_below_target) == (1000, 100)  # in-game level left: 100 @ 10s


def test_item_missing_from_newer_ingame_scan_cannot_be_bought():
    picked, others = run(items(1), ingame=xe_confirming([]))  # in-game scan newer, item not listed in it
    assert picked == [] and others[0].decision is Decision.AVOID and others[0].rejections == ["no_ladder"]


def test_stale_ingame_ladder_is_not_executable():
    xe = xe_confirming([0], at=NOW - timedelta(hours=2.5))  # newer than Blackwater, older than the 2h limit
    picked, others = allocate(items(1), ScanConfig(), NOW, MARKET_URL, source_time=NOW - timedelta(hours=2.6), ingame=xe)
    assert picked == [] and "ladder_unverified" in others[0].rejections


def test_blackwater_ladder_never_makes_a_buy():
    xe = xe_confirming([0], at=BW_TIME - timedelta(minutes=5))  # in-game older: Blackwater's ladder is used
    picked, others = run(items(1), ingame=xe)
    assert picked == [] and others[0].ladder_source == "BW" and "unconfirmed" in others[0].rejections


def test_empty_market():
    assert allocate([], ScanConfig(), NOW, MARKET_URL) == ([], [])
