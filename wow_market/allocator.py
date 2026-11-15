"""Capital allocation: pick up to N BUYs within budget, per-item cap and correlation limits."""

from collections import Counter
from dataclasses import replace
from datetime import datetime

from .analyzer import Decision, Opportunity, ScanConfig, analyze, apply_real_sales
from .ingame import InGameData, annotate
from .models import ItemDetail, SharedSales

# shortcut: "nearly identical items" = same class+subclass (e.g. two cloth types); upgrade to an explicit map if needed.
MAX_PER_GROUP = 2


def allocate(
    details: list[ItemDetail],
    cfg: ScanConfig,
    now: datetime,
    market_url: str,
    top: int = 5,
    source_time: datetime | None = None,
    ingame: InGameData | None = None,
    ingame_max_age_hours: float = 2.0,
    real_sales: dict[int, SharedSales] | None = None,
    bw_error: str | None = None,
) -> tuple[list[Opportunity], list[Opportunity]]:
    """Return (selected BUYs, all other analysed opportunities ranked by score)."""
    by_id = {d.item.id: d for d in details}
    real_sales = real_sales or {}
    # The in-game ladder replaces Blackwater's whenever it is newer: buy plans and competing units come from it.
    # An item missing from a newer in-game scan has no listings to buy. Its freshness limit is the in-game one.
    lad_at = ingame.ladder_at if ingame else None
    use_xe = lad_at is not None and (source_time is None or lad_at > source_time)
    xe_cfg = replace(cfg, ladder_max_age_hours=ingame_max_age_hours)

    def evaluate(d: ItemDetail, max_cost: int | None = None) -> Opportunity:
        if use_xe:
            lad = ingame.ladders.get(d.item.id, [])
            cur = d.current.model_copy(update={"units": sum(lvl.units for lvl in lad),
                                              "minimum_ask_copper": lad[0].price if lad else None})
            upd = {"ladder": lad, "current": cur} | ingame.ladder_extras(d.item.id)
            o = analyze(d.model_copy(update=upd), xe_cfg, now, market_url,
                        max_cost=max_cost, source_time=lad_at, history_at=source_time)
            o.ladder_source = "XE"
            if ingame.own_ladders is None:
                o.missing.append("your existing listings not tracked (MarketLadder older than V1.3): not in competition")
        else:
            o = analyze(d, cfg, now, market_url, max_cost=max_cost, source_time=source_time)
        apply_real_sales(o, real_sales.get(d.item.id))
        return annotate(o, ingame, now, ingame_max_age_hours, source_time, bw_error)

    opps = [evaluate(d) for d in details]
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
            o.rejections.append("correlated")
            continue
        room = cfg.budget - spent
        if o.cost > room:
            # Re-plan a smaller position that fits the remaining budget.
            smaller = evaluate(by_id[o.item_id], max_cost=room)
            if smaller.decision is not Decision.BUY:
                o.decision = Decision.WATCH
                o.risks.append("skipped: does not fit the remaining budget")
                o.rejections.append("budget")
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
            o.rejections.append("rank")
    # expected gold adjusted for liquidity and risk, not ROI alone, decides the order of what is left
    others = sorted((o for o in opps if o.item_id not in picked_ids), key=lambda o: o.rank_value, reverse=True)
    return picked, others
