"""Capital allocation: pick up to N BUYs within budget, per-item cap and correlation limits."""

from collections import Counter
from datetime import datetime

from .analyzer import Decision, Opportunity, ScanConfig, analyze
from .models import ItemDetail

# shortcut: "nearly identical items" = same class+subclass (e.g. two cloth types); upgrade to an explicit map if needed.
MAX_PER_GROUP = 2


def allocate(
    details: list[ItemDetail],
    cfg: ScanConfig,
    now: datetime,
    market_url: str,
    top: int = 5,
    source_time: datetime | None = None,
) -> tuple[list[Opportunity], list[Opportunity]]:
    """Return (selected BUYs, all other analysed opportunities ranked by score)."""
    by_id = {d.item.id: d for d in details}
    opps = [analyze(d, cfg, now, market_url, source_time=source_time) for d in details]
    buys = sorted((o for o in opps if o.decision is Decision.BUY), key=lambda o: o.rank_value, reverse=True)

    picked: list[Opportunity] = []
    groups: Counter = Counter()
    spent = 0
    for o in buys:
        if len(picked) >= top:
            break
        group = (o.class_name, o.subclass_name)
        if groups[group] >= MAX_PER_GROUP:
            o.decision = Decision.WATCH
            o.risks.append("skipped: correlated with already selected items in the same category")
            continue
        room = cfg.budget - spent
        if o.cost > room:
            # Re-plan a smaller position that fits the remaining budget.
            smaller = analyze(by_id[o.item_id], cfg, now, market_url, max_cost=room, source_time=source_time)
            if smaller.decision is not Decision.BUY:
                o.decision = Decision.WATCH
                o.risks.append("skipped: does not fit the remaining budget")
                continue
            opps[opps.index(o)] = o = smaller
        picked.append(o)
        groups[group] += 1
        spent += o.cost

    picked_ids = {o.item_id for o in picked}
    for o in opps:
        if o.decision is Decision.BUY and o.item_id not in picked_ids:
            o.decision = Decision.WATCH
            o.risks.append("not selected: lower risk-adjusted rank or top-N limit reached")
    others = sorted((o for o in opps if o.item_id not in picked_ids), key=lambda o: o.score, reverse=True)
    return picked, others
