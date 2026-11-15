from conftest import MARKET_URL, NOW, make_detail

from wow_market.allocator import allocate
from wow_market.analyzer import Decision, ScanConfig

# 40 units at 5s -> 2g per item (qty capped at 0.4 * 100 demand)
LADDER = ((500, 60, 6), (1000, 100, 10))


def items(n, same_group=False):
    return [make_detail(item_id=i, ladder=LADDER, history=[1000] * 72, usual=1000,
                        subclass="Cloth" if same_group else f"Sub{i}") for i in range(n)]


def test_top_five_within_budget():
    picked, others = allocate(items(7), ScanConfig(), NOW, MARKET_URL)
    assert len(picked) == 5
    assert sum(o.cost for o in picked) <= ScanConfig().budget
    assert all(o.cost <= ScanConfig().max_per_item for o in picked)
    assert all(o.decision is Decision.BUY for o in picked)
    assert all(o.decision is not Decision.BUY for o in others)


def test_correlated_items_limited():
    picked, others = allocate(items(4, same_group=True), ScanConfig(), NOW, MARKET_URL)
    assert len(picked) == 2
    assert any("correlated" in r for o in others for r in o.risks)


def test_position_resized_to_remaining_budget():
    cfg = ScanConfig(budget=30_000)
    picked, _ = allocate(items(2), cfg, NOW, MARKET_URL)
    assert [o.cost for o in picked] == [20_000, 10_000]


def test_never_forces_buys():
    bad = [make_detail(item_id=10 + i, conf=0, poss=0) for i in range(3)]
    picked, others = allocate(items(2) + bad, ScanConfig(), NOW, MARKET_URL)
    assert len(picked) == 2
    assert sum(o.decision is Decision.AVOID for o in others) == 3


def test_empty_market():
    assert allocate([], ScanConfig(), NOW, MARKET_URL) == ([], [])
