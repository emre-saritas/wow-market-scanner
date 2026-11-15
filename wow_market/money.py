"""Integer copper helpers. All prices inside the app are int copper."""

COPPER_PER_SILVER = 100
COPPER_PER_GOLD = 10_000


def gold_to_copper(gold: float) -> int:
    return round(gold * COPPER_PER_GOLD)


def format_copper(copper: int) -> str:
    sign = "-" if copper < 0 else ""
    copper = abs(copper)
    g, rest = divmod(copper, COPPER_PER_GOLD)
    s, c = divmod(rest, COPPER_PER_SILVER)
    parts = [f"{v}{u}" for v, u in ((g, "g"), (s, "s"), (c, "c")) if v]
    return sign + (" ".join(parts) if parts else "0c")


def net_after_cut(revenue: int, fee: float) -> int:
    """Revenue left after the AH cut; the cut is rounded up so profit is never overstated."""
    fee_bp = round(fee * 10_000)
    cut = -(-revenue * fee_bp // 10_000)
    return revenue - cut


def roi(profit: int, cost: int) -> float:
    return profit / cost if cost > 0 else 0.0
