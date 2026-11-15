"""Per-item opportunity analysis: buy plan from the price ladder, a book-justified target price,
scenario P&L and an explainable risk-adjusted score."""

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from .models import ItemDetail, LadderLevel, SharedSales
from .money import format_copper, net_after_cut, roi

# Categories where profit usually depends on a rare buyer showing up.
RARE_BUYER_CLASSES = {"Armor", "Weapon", "Recipe"}
MAX_LADDER_LEVELS = 40
# Quantities tried inside a ladder level besides its full depth: enough to find a smaller position that passes the
# risk limits without trying every unit count (each is rounded down to the level's whole stacks).
QTY_STEPS = (1, 2, 3, 5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000)
# Quantity-dependent BUY rules (checked in _finish too), in the order the optimiser protects them.
QTY_RULES = ("liquidity", "deposit_risk", "roi", "min_profit")

class Decision(StrEnum):
    BUY = "BUY"
    WATCH = "WATCH"
    AVOID = "AVOID"


@dataclass(frozen=True)
class Weights:
    liquidity: float = 0.35
    stability: float = 0.25
    profit: float = 0.20
    competition: float = 0.15
    downside: float = 0.05


@dataclass(frozen=True)
class RiskProfile:
    possible_weight: float  # share of Blackwater's "possible" sales counted as demand
    max_demand_share: float  # our quantity may be at most this share of expected demand
    sales_haircut: float  # share of Blackwater's inferred "confirmed" sales we trust as real buyers
    min_liquidity: str  # weakest liquidity class allowed for BUY
    max_downtrend: float  # max tolerated drop of recent vs prior lowest ask
    max_conservative_loss: float  # max loss in the conservative scenario, as a share of cost


PROFILES = {
    "conservative": RiskProfile(0.0, 0.25, 0.35, "HIGH", 0.05, 0.05),
    "balanced": RiskProfile(0.25, 0.4, 0.5, "MEDIUM", 0.10, 0.15),
    "aggressive": RiskProfile(0.5, 0.6, 0.7, "LOW", 0.20, 0.30),
}
# QUICK FLIP: an alternative reported next to the chosen profile, never the default. It accepts a lower ROI
# (QUICK_FLIP_MIN_ROI instead of --min-roi) only where buyers cover twice the units ahead (HIGH), the price is
# not falling and the conservative case does not lose (max_conservative_loss 0).
QUICK_FLIP = RiskProfile(0.25, 0.4, 0.5, "HIGH", 0.05, 0.0)
QUICK_FLIP_MIN_ROI = 0.10
LIQUIDITY_RANK = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


@dataclass(frozen=True)
class ScanConfig:
    budget: int = 140_000
    reserve: int = 60_000
    max_per_item: int = 30_000
    min_roi: float = 0.20
    min_profit: int = 1_000  # minimum expected net profit per item (10s): ROI alone can rank 85c flips first
    ah_fee: float = 0.05
    # Deposit per auction = max(deposit_min, vendor sell * rate * units), from this account's real 24h posts
    # (XE ledger 2026-11-15: 20% of vendor price, at least 1s). Scaling by units is the conservative reading.
    deposit_rate: float = 0.20
    deposit_min: int = 100
    post_stack: int = 20  # units per posted auction for stackable items
    hold_hours: int = 24
    max_age_hours: float = 3.0
    # Blackwater ladders are hourly snapshots; older than this, competing units are reported UNKNOWN
    ladder_max_age_hours: float = 1.5
    profile: RiskProfile = PROFILES["balanced"]
    weights: Weights = Weights()


@dataclass
class Scenario:
    price: int | None
    units_sold: int
    net_profit: int
    roi: float


@dataclass
class Opportunity:
    item_id: int
    name: str
    class_name: str | None
    subclass_name: str | None
    url: str
    decision: Decision = Decision.AVOID
    lowest_ask: int | None = None
    max_buy_price: int | None = None
    quantity: int = 0
    cost: int = 0
    target_price: int | None = None
    competing_below_target: int = 0
    competing_status: str = "CURRENT"  # CURRENT | UNKNOWN (ladder too old or contradicted by newer in-game data)
    competing_own: int = 0  # your existing listings included in competing_below_target
    competing_complete: bool = True  # False: target at/above the cut ladder, competing_below_target is a minimum
    ladder_at: datetime | None = None
    net_profit: int = 0
    roi: float = 0.0
    scenarios: dict[str, Scenario] = field(default_factory=dict)
    supply: int = 0
    sales_24h_confirmed: int | None = None
    sales_24h_possible: int | None = None
    sales_7d_confirmed: int | None = None
    sales_7d_possible: int | None = None
    est_fill_24h: float = 0.0  # min(1, coverage); heuristic for deposit math, not a probability, never displayed
    liquidity: str = "NONE"
    liquidity_coverage: float = 0.0  # trusted buyers / units ahead of and including ours
    liquidity_basis: dict = field(default_factory=dict)
    rejections: list[str] = field(default_factory=list)  # rule categories that kept this from BUY
    reference_price: int | None = None
    trend: float | None = None
    volatility: float | None = None
    vendor_sell: int | None = None
    scores: dict[str, float] = field(default_factory=dict)
    score: float = 0.0
    risk_score: int = 100
    risk_label: str = "High"
    reasons: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unverified: bool = False
    data_captured_at: datetime | None = None
    quantity_note: str = ""  # why this quantity was chosen over the others checked
    no_plan_reason: str | None = None  # thin_demand | over_item_cap | no_margin | no_price_room (with "no_plan")
    quantity_options: list[dict] = field(default_factory=list)  # debug: chosen plan first, then the best others
    real_sales: dict | None = None  # Blackwater /shared (players' real sale prices)
    real_sales_ok: bool | None = None  # do real sales support the target price?
    ladder_source: str = "BW"  # BW | XE (in-game ladder, set by the allocator)
    # set by ingame.annotate
    sources: str = "BW"
    data_confidence: str = "MEDIUM"
    ingame: dict | None = None
    own_history: dict | None = None

    @property
    def rank_value(self) -> float:
        """Executable profit adjusted for liquidity and risk."""
        return self.net_profit * self.est_fill_24h * self.score


@dataclass
class _Plan:
    qty: int
    cost: int
    max_price: int
    target: int | None
    competing: int
    fill: float
    coverage: float
    inflow: float
    base: Scenario
    optimistic: Scenario
    conservative: Scenario
    liquidity: str = "NONE"
    fails: list[str] = field(default_factory=list)  # failed QTY_RULES


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def buy_plans(levels: list[LadderLevel], cost_cap: int, qty_cap: int):
    """Yield (qty, cost, max_price, remaining_ladder) for each candidate quantity, cheapest units first: the
    QTY_STEPS counts and every full level, up to the caps. Partial levels are bought in whole average-size stacks."""
    qty = cost = 0
    for i, lvl in enumerate(levels):
        if lvl.price <= 0:
            continue
        stack = max(1, lvl.units // max(1, lvl.listings))
        can = min(lvl.units, qty_cap - qty, (cost_cap - cost) // lvl.price)
        if can < lvl.units:
            can -= can % stack
        if can <= 0:
            return
        parts = sorted({(s - qty) - (s - qty) % stack for s in QTY_STEPS if qty < s < qty + can} - {0})
        for n in parts + [can]:
            left = lvl.units - n
            rest = ([LadderLevel(price=lvl.price, units=left, listings=1)] if left else []) + levels[i + 1 :]
            yield qty + n, cost + n * lvl.price, lvl.price, rest
        qty += can
        cost += can * lvl.price
        if can < lvl.units:
            return


def deposit_cost(units: int, vendor: int, stack: int, cfg: ScanConfig) -> int:
    """Deposits for posting `units` in auctions of `stack` units (lost if unsold, refunded on sale)."""
    if units <= 0:
        return 0
    full, rest = divmod(units, max(1, stack))
    per = lambda n: max(cfg.deposit_min, round(vendor * cfg.deposit_rate * n))  # noqa: E731
    return full * per(stack) + (per(rest) if rest else 0)


def _units_at_or_below(levels, t: int) -> int:
    return sum(lvl.units for lvl in levels if lvl.price <= t)


def pick_target(rest: list[LadderLevel], qty: int, demand: float, cap: int | None,
                own: list[LadderLevel] = ()) -> tuple[int | None, int]:
    """Highest undercut price whose competing units (priced at or below it) plus our qty fit in demand.
    Competing = other sellers left after our buy + your existing listings (`own`: never bought, only sold against).
    Returns (target, competing_units); target None when no price clears in the holding window."""
    cands = {lvl.price - 1 for lvl in rest}
    if cap is not None:
        cands = {c for c in cands if c <= cap} | {cap}
    competing = 0
    for t in sorted(cands, reverse=True):
        competing = _units_at_or_below(rest, t) + _units_at_or_below(own, t)
        if t > 0 and competing + qty <= demand:
            return t, competing
    return None, competing


def target_prices(rest: list[LadderLevel], max_price: int, cap: int | None) -> list[int]:
    """Relist prices worth checking for a buy whose dearest unit costs max_price, highest first: an undercut of
    each level left after the buy and the reference price, all above max_price and at most the reference."""
    cands = {lvl.price - 1 for lvl in rest}
    if cap is not None:
        cands = {c for c in cands if c <= cap} | {cap}
    return sorted((c for c in cands if c > max_price), reverse=True)


def _no_plan_reason(levels, cost_cap, qty_cap, demand, first_max, cap, share) -> tuple[str, str]:
    """Why no (quantity, price) pair exists: one category and a sentence."""
    if qty_cap < 1:
        return "thin_demand", f"expected demand {demand:.1f} units in the window: {share:.0%} of it is under one unit"
    if first_max is None:
        stack = max(1, levels[0].units // max(1, levels[0].listings))
        if cost_cap // levels[0].price < min(stack, levels[0].units):
            return "over_item_cap", (f"one stack ({stack}) of the cheapest listing at {format_copper(levels[0].price)}"
                                     f" costs more than the per-item cap {format_copper(cost_cap)}")
        return "thin_demand", f"one stack ({stack}) is more than the {qty_cap} units demand allows"
    if cap is not None and first_max >= cap:
        return "no_margin", (f"cheapest ask {format_copper(first_max)} is at or above the reference price "
                             f"{format_copper(cap)}: nothing to buy under what the market recently paid")
    return "no_price_room", "no relist price above the buy price: the whole ladder would be bought and no reference caps it"


def _window(series, end: datetime, hours: float):
    return [p for p in series if p.captured_at > end - timedelta(hours=hours)]


def _history(detail: ItemDetail):
    """Return (sales_7d_conf, sales_7d_poss, median_min_ask_72h, trend, cv, new_units_24h, removed_units_24h,
    median_min_ask_24h)."""
    s = sorted(detail.series, key=lambda p: p.captured_at)
    if not s:
        return None, None, None, None, None, None, None, None
    end = s[-1].captured_at
    week = _window(s, end, 168)
    conf7 = sum(p.confirmed or 0 for p in week)
    poss7 = sum(p.possible or 0 for p in week)
    asks72 = [p.minimum_ask_copper for p in _window(s, end, 72) if p.minimum_ask_copper]
    recent = [p.minimum_ask_copper for p in _window(s, end, 24) if p.minimum_ask_copper]
    prior = [
        p.minimum_ask_copper
        for p in s
        if end - timedelta(hours=72) < p.captured_at <= end - timedelta(hours=24) and p.minimum_ask_copper
    ]
    median72 = round(statistics.median(asks72)) if asks72 else None
    trend = statistics.median(recent) / statistics.median(prior) - 1 if len(recent) >= 3 and len(prior) >= 3 else None
    cv = statistics.pstdev(asks72) / statistics.mean(asks72) if len(asks72) >= 3 else None
    day = _window(s, end, 24)
    new24 = sum(p.new_units or 0 for p in day) if any(p.new_units is not None for p in day) else None
    removed24 = sum(p.removed_units or 0 for p in day) if any(p.removed_units is not None for p in day) else None
    median24 = round(statistics.median(recent)) if len(recent) >= 3 else None
    return conf7, poss7, median72, trend, cv, new24, removed24, median24


def analyze(
    detail: ItemDetail,
    cfg: ScanConfig,
    now: datetime,
    market_url: str,
    max_cost: int | None = None,
    source_time: datetime | None = None,
    history_at: datetime | None = None,
) -> Opportunity:
    """source_time: when the ladder was captured. history_at: when the history was, if it came from elsewhere."""
    info, cur = detail.item, detail.current
    p = cfg.profile
    o = Opportunity(
        item_id=info.id,
        name=info.name,
        class_name=info.class_name,
        subclass_name=info.subclass_name,
        url=f"{market_url}/item/{info.id}",
        supply=cur.units,
        sales_24h_confirmed=cur.confirmed_24h,
        sales_24h_possible=cur.possible_24h,
        vendor_sell=info.sell_price,
        data_captured_at=detail.captured_at,
    )
    levels = sorted((lvl for lvl in detail.ladder if lvl.units > 0), key=lambda lvl: lvl.price)
    # Only the cheapest MAX_LADDER_LEVELS are analysed (the addon saves no more): competing is exact below the cut.
    cuts = [c for c in (detail.ladder_cut, levels[MAX_LADDER_LEVELS].price if len(levels) > MAX_LADDER_LEVELS else None) if c]
    cut = min(cuts) if cuts else None
    levels = levels[:MAX_LADDER_LEVELS]
    own = sorted((lvl for lvl in detail.own_ladder or [] if lvl.units > 0), key=lambda lvl: lvl.price)
    if detail.own_unknown:
        o.missing.append(f"own listings: {detail.own_unknown} auctions with an unreadable seller counted as other sellers")
    o.lowest_ask = levels[0].price if levels else cur.minimum_ask_copper

    # --- data completeness and freshness
    if not levels:
        o.missing.append("price ladder")
    if cur.confirmed_24h is None:
        o.missing.append("24h confirmed sales")
    if info.sell_price is None:
        o.missing.append("vendor sell value (deposit/downside unknown)")
    conf7, poss7, median72, trend, cv, new24, removed24, median24 = _history(detail)
    o.sales_7d_confirmed, o.sales_7d_possible, o.trend, o.volatility = conf7, poss7, trend, cv
    if median72 is None:
        o.missing.append("recent price history")
    stamp = source_time or detail.captured_at
    o.ladder_at = stamp
    if stamp is None or now - stamp > timedelta(hours=cfg.ladder_max_age_hours):
        o.competing_status = "UNKNOWN"
    if stamp is None:
        o.missing.append("data timestamp")
        o.unverified = True
    elif now - stamp > timedelta(hours=cfg.max_age_hours):
        o.unverified = True
        o.risks.append(f"market data is {(now - stamp).total_seconds() / 3600:.1f}h old (stale)")
    if history_at is not None and now - history_at > timedelta(hours=cfg.max_age_hours):
        o.unverified = True
        o.risks.append(f"Blackwater history is {(now - history_at).total_seconds() / 3600:.1f}h old (stale)")
    if median72 is None or not levels:
        o.unverified = True

    # --- demand over the holding window (Blackwater sales are inferred, not confirmed transactions)
    scale = cfg.hold_hours / 24
    conf24, poss24 = cur.confirmed_24h or 0, cur.possible_24h or 0
    demand = (conf24 + p.possible_weight * poss24) * scale
    demand_opt = (conf24 + poss24) * scale
    trusted = conf24 * p.sales_haircut * scale  # buyers we count on: inferred sales are not transactions
    # Net fresh supply: new listings not offset by non-sale removals (cancel/relist churn cancels out).
    removed = cur.removed_24h if cur.removed_24h is not None else removed24
    if new24 is None or removed is None:
        o.missing.append("new listing / removal counts (supply inflow unknown)")
        net_inflow = 0.0
    else:
        net_inflow = max(0, new24 - (removed - conf24)) * scale
    ladder_units = sum(lvl.units for lvl in levels)

    if not levels:
        o.risks.append("no buyout listings to buy")
        return _finish(o, cfg, reject="no_ladder")
    if conf24 + poss24 == 0:
        o.risks.append("no meaningful sales evidence in the last 24h")
        return _finish(o, cfg, reject="no_sales")

    # --- reference price: resale is capped by what the market actually paid / listed recently
    refs = [r for r in (median72, cur.usual.get("3")) if r]
    # the last 24h's asks cap it too, so a falling price is not resold at its older level (only lowers the cap)
    cap = round(min(refs + [median24] if median24 else refs)) if refs else None
    cap_opt = round(max(refs)) if refs else None
    o.reference_price = cap

    vendor = info.sell_price or 0
    stack = cfg.post_stack if info.stackable is not False else 1

    def deposits(units: int) -> int:
        return deposit_cost(units, vendor, stack, cfg)

    cost_cap = min(cfg.max_per_item, max_cost if max_cost is not None else cfg.max_per_item)
    qty_cap = math.floor(demand * p.max_demand_share)

    def inflow_at(t: int) -> float:
        # share of fresh supply expected at or below our price, using today's ladder as the price mix
        return net_inflow * sum(lvl.units for lvl in levels if lvl.price <= t) / max(1, ladder_units)

    def coverage_at(t: int, competing: int, qty: int) -> float:
        return trusted / max(1.0, competing + qty + inflow_at(t))

    falling = trend is not None and -2 * p.max_downtrend <= trend < -p.max_downtrend

    def make_plan(qty, cost, max_price, rest, target, competing, t_opt) -> _Plan:
        inflow = inflow_at(target)
        coverage = coverage_at(target, competing, qty)
        fill = _clamp(coverage)
        unsold = qty - math.floor(qty * fill)
        sold = qty - unsold
        # only the units trusted buyers cover sell in the window; the rest are held, valued at vendor price
        base_profit = (net_after_cut(target * sold, cfg.ah_fee) + vendor * unsold - cost
                       - round(deposits(qty) * (1 - fill)))
        base = Scenario(target, sold, base_profit, roi(base_profit, cost))

        t_opt = max(t_opt or target, target)
        opt_profit = net_after_cut(t_opt * qty, cfg.ah_fee) - cost
        optimistic = Scenario(t_opt, qty, opt_profit, roi(opt_profit, cost))

        t_cons = min(target, rest[0].price - 1) if rest else target
        if falling:  # a moderate downtrend is a risk, not a verdict: the cautious case assumes it falls as much again
            t_cons = math.floor(t_cons * (1 + trend))
        cons_profit = net_after_cut(t_cons * sold, cfg.ah_fee) + vendor * unsold - deposits(unsold) - cost
        conservative = Scenario(t_cons, sold, cons_profit, roi(cons_profit, cost))
        return _Plan(qty, cost, max_price, target, competing, fill, coverage, inflow, base, optimistic, conservative)

    # Quantity and target price are searched together: every quantity against every relist price above its buy
    # price, i.e. an undercut of each level left after our buy, and the reference price itself (the ceiling).
    # Each pair gets its own competing units, liquidity, sellable units and scenarios; the quantity rules and the
    # base + conservative balance pick among them, so demand is enforced by coverage instead of a fixed fit.
    plans: list[_Plan] = []
    first_max = None
    for qty, cost, max_price, rest in buy_plans(levels, cost_cap, qty_cap):
        first_max = max_price if first_max is None else first_max
        if cap is not None and max_price >= cap:
            break  # buying at/above the reference price cannot be a flip
        t_opt, _ = pick_target(rest, qty, demand_opt, cap_opt, own)
        for t in target_prices(rest, max_price, cap):
            comp = _units_at_or_below(rest, t) + _units_at_or_below(own, t)
            plans.append(make_plan(qty, cost, max_price, rest, t, comp, t_opt))

    if not plans:
        o.no_plan_reason, why = _no_plan_reason(levels, cost_cap, qty_cap, demand, first_max, cap, p.max_demand_share)
        o.risks.append(why)
        return _finish(o, cfg)

    for pl in plans:
        pl.liquidity = liquidity_class(round(pl.coverage, 3), conf24)  # rounded as _finish sees it
        pl.fails = _qty_fails(pl, cfg)
    safe = [pl for pl in plans if not pl.fails]
    # Best cautious balance (base + conservative net, i.e. their mean) among the quantities that pass every quantity
    # rule; max conservative alone would always pick the smallest position whenever the conservative case loses.
    # When none passes, the one closest to passing (fewest failed rules, liquidity first). Ties keep the smaller one.
    best = (max(safe, key=lambda pl: (_balance(pl), pl.base.net_profit)) if safe
            else min(plans, key=lambda pl: (len(pl.fails), [c in pl.fails for c in QTY_RULES], -pl.base.net_profit)))
    o.quantity_note = _quantity_note(best, plans, bool(safe))
    others = sorted((pl for pl in plans if pl is not best), key=lambda pl: -pl.base.net_profit)[:5]
    o.quantity_options = [_option(pl) for pl in [best, *others]]
    o.quantity, o.cost, o.max_buy_price = best.qty, best.cost, best.max_price
    o.target_price, o.competing_below_target = best.target, best.competing
    o.competing_own = _units_at_or_below(own, best.target)
    o.competing_complete = cut is None or best.target < cut
    o.net_profit, o.roi, o.est_fill_24h = best.base.net_profit, best.base.roi, best.fill
    o.scenarios = {"optimistic": best.optimistic, "base": best.base, "conservative": best.conservative}
    o.liquidity_coverage = round(best.coverage, 3)
    o.liquidity_basis = {
        "confirmed_24h": conf24, "possible_24h": poss24, "sales_haircut": p.sales_haircut,
        "trusted_buyers": round(trusted, 1), "competing_at_or_below_target": best.competing,
        "other_sellers_at_or_below_target": best.competing - o.competing_own,
        "your_listings_at_or_below_target": o.competing_own if detail.own_ladder is not None else None,
        "competing_complete": o.competing_complete, "ladder_cut_price": cut, "our_quantity": best.qty,
        "new_units_24h": new24, "removed_units_24h": removed, "net_fresh_supply_24h": round(net_inflow, 1),
        "fresh_supply_expected_at_or_below_target": round(best.inflow, 1), "coverage": round(best.coverage, 3),
        "note": "coverage = trusted buyers / (competing + ours + fresh supply below us); a heuristic, not a probability",
    }
    return _finish(o, cfg, demand)


def _balance(pl: _Plan) -> int:
    return pl.base.net_profit + pl.conservative.net_profit


def _qty_fails(pl: _Plan, cfg: ScanConfig) -> list[str]:
    """The quantity-dependent BUY rules this plan fails, in QTY_RULES order (the same tests as _finish)."""
    p = cfg.profile
    fails = []
    if LIQUIDITY_RANK[pl.liquidity] < LIQUIDITY_RANK[p.min_liquidity]:
        fails.append("liquidity")
    if pl.conservative.net_profit < -p.max_conservative_loss * pl.cost:
        fails.append("deposit_risk")
    if pl.base.roi < cfg.min_roi:
        fails.append("roi")
    if pl.base.net_profit < cfg.min_profit:
        fails.append("min_profit")
    return fails


def _why(pl: _Plan) -> str:
    words = {
        "liquidity": f"liquidity {pl.liquidity} ({pl.coverage:.2f}x)",
        "deposit_risk": f"conservative loss {format_copper(-pl.conservative.net_profit)}",
        "roi": f"ROI {pl.base.roi:.0%}",
        "min_profit": f"net {format_copper(pl.base.net_profit)}",
    }
    return ", ".join(words[c] for c in pl.fails)


def _quantity_note(best: _Plan, plans: list[_Plan], safe: bool) -> str:
    top = max(plans, key=lambda pl: pl.base.net_profit)
    span = f"{plans[0].qty}-{plans[-1].qty}" if len(plans) > 1 else str(plans[0].qty)
    if safe:
        note = (f"{_at(best)} selected: best base + conservative net ({format_copper(best.base.net_profit)} / "
                f"{format_copper(best.conservative.net_profit)}) of {len(plans)} plans checked ({span} units) within the "
                f"liquidity, conservative-loss, ROI and profit limits")
        if top is best:
            return note
        if top.fails:
            return f"{_at(top)} rejected ({_why(top)}); {note}"
        return (f"{_at(top)} nets more ({format_copper(top.base.net_profit)}) but its conservative net is only "
                f"{format_copper(top.conservative.net_profit)}; {note}")
    note = f"no plan of {span} units passes the risk limits; {_at(best)} comes closest ({_why(best)})"
    return note if top is best else f"{note}; {_at(top)} would net most but fails {_why(top)}"


def _at(pl: _Plan) -> str:
    return f"{pl.qty} units at {format_copper(pl.target)}"


def _option(pl: _Plan) -> dict:
    return {"qty": pl.qty, "cost": pl.cost, "max_buy": pl.max_price, "target": pl.target, "competing": pl.competing,
            "net": pl.base.net_profit, "roi": round(pl.base.roi, 3), "conservative_net": pl.conservative.net_profit,
            "liquidity": pl.liquidity, "coverage": round(pl.coverage, 3), "fails": pl.fails}


def apply_real_sales(o: Opportunity, s: SharedSales | None) -> Opportunity:
    """Check the target price against real sale prices players shared (when Blackwater has enough sellers)."""
    if s is None:
        return o
    o.real_sales = s.model_dump(mode="json")
    if not (s.available and o.target_price and s.median_unit_copper):
        return o
    src = f"real sales: median {format_copper(s.median_unit_copper)}, {s.units} units in {s.sales} sales by {s.sellers} players ({s.days}d)"
    if s.high_unit_copper and o.target_price > s.high_unit_copper:
        o.real_sales_ok = False
        o.risks.append(f"target {format_copper(o.target_price)} is above the highest real sale; {src}")
        o.rejections.append("real_sales")
        if o.decision is Decision.BUY:
            o.decision = Decision.WATCH
    elif o.target_price <= s.median_unit_copper * 1.05:
        o.real_sales_ok = True
        o.reasons.append(f"target supported by {src}")
    else:
        o.real_sales_ok = False
        o.risks.append(f"target {format_copper(o.target_price)} is above the real sale median; {src}")
    return o


def liquidity_class(coverage: float, conf24: int) -> str:
    """HIGH: trusted buyers cover twice the units ahead of and including ours, on real volume."""
    if coverage >= 2 and conf24 >= 100:
        return "HIGH"
    if coverage >= 1 and conf24 >= 20:
        return "MEDIUM"
    return "LOW" if conf24 > 0 else "NONE"


def _finish(o: Opportunity, cfg: ScanConfig, demand: float = 0.0, reject: str | None = None) -> Opportunity:
    p, w = cfg.profile, cfg.weights
    conf24 = o.sales_24h_confirmed or 0
    o.liquidity = liquidity_class(o.liquidity_coverage, conf24) if o.quantity else ("LOW" if conf24 else "NONE")

    # --- explainable component scores, each 0..1
    # (a volatility of exactly 0 is the most stable price, not unknown)
    stability = 1 - _clamp((0.5 if o.volatility is None else o.volatility) / 0.5)
    if o.trend is not None and o.trend < -0.05:
        stability *= _clamp(1 + (o.trend + 0.05) / 0.3)
    cons = o.scenarios.get("conservative")
    o.scores = {
        "liquidity": round(0.6 * _clamp(o.liquidity_coverage / 2) + 0.4 * _clamp(math.log10(1 + conf24) / 3), 3),
        "stability": round(stability, 3),
        # half ROI, half absolute gold (reaching 0.5 x the per-item cap in profit scores full)
        "profit": round(0.5 * _clamp(o.roi) + 0.5 * _clamp(o.net_profit / (cfg.max_per_item / 2)), 3),
        "competition": round(1 - _clamp(o.competing_below_target / max(1.0, demand)), 3) if o.quantity else 0.0,
        "downside": round(_clamp((o.cost + cons.net_profit) / o.cost), 3) if cons and o.cost else 0.0,
    }
    total = w.liquidity + w.stability + w.profit + w.competition + w.downside
    o.score = round(sum(getattr(w, k) * v for k, v in o.scores.items()) / total, 3)
    o.risk_score = round(100 * (1 - o.score))
    o.risk_label = "Low" if o.risk_score < 35 else "Medium" if o.risk_score < 60 else "High"

    if not o.quantity:
        o.decision = Decision.AVOID
        o.rejections.append(reject or "no_plan")
        return o

    # --- decision rules; each failure is (category, message) so the scan can report why nothing was bought
    blockers, soft = [], []
    if o.roi < cfg.min_roi:
        blockers.append(("roi", f"base ROI {o.roi:.0%} below minimum {cfg.min_roi:.0%}"))
    if o.net_profit < cfg.min_profit:
        blockers.append(("min_profit", f"expected net {format_copper(o.net_profit)} below minimum {format_copper(cfg.min_profit)}"))
    if LIQUIDITY_RANK[o.liquidity] < LIQUIDITY_RANK[p.min_liquidity]:
        soft.append(("liquidity", f"liquidity {o.liquidity} (coverage {o.liquidity_coverage:.2f}x) below {p.min_liquidity}"))
    if o.trend is not None and o.trend < -2 * p.max_downtrend:
        blockers.append(("trend", f"lowest ask trending down {o.trend:.0%}"))
    elif o.trend is not None and o.trend < -p.max_downtrend:
        # priced into the conservative scenario (analyze), which the deposit_risk rule then judges
        o.risks.append(f"lowest ask trending down {o.trend:.0%}: the conservative case assumes it falls as much again")
    if cons and cons.net_profit < -p.max_conservative_loss * o.cost:
        soft.append(("deposit_risk", f"conservative scenario (unsold units + lost deposits) loses {format_copper(-cons.net_profit)}"))
    if o.class_name in RARE_BUYER_CLASSES and (conf24 < 5 or (o.sales_7d_confirmed or 0) < 20):
        soft.append(("rare_buyer", f"{o.class_name} relies on rare buyers (only {conf24} confirmed sales/24h)"))
    if not o.competing_complete:
        soft.append(("ladder_truncated", f"competition incomplete: target is past the saved price ladder "
                     f"(cheapest {MAX_LADDER_LEVELS} levels), at least {o.competing_below_target} units compete"))
    if o.unverified:
        soft.append(("stale_data", "unverified: stale or incomplete source data"))
    o.risks.extend(m for _, m in blockers + soft)
    o.rejections.extend(c for c, _ in blockers + soft)

    if o.roi < 0 or (blockers and o.roi < cfg.min_roi / 2):
        o.decision = Decision.AVOID
    elif blockers or soft:
        o.decision = Decision.WATCH
    else:
        o.decision = Decision.BUY

    if o.decision is not Decision.AVOID:
        o.reasons.append(
            f"buy {o.quantity} at <= {format_copper(o.max_buy_price)}, relist at {format_copper(o.target_price)}"
            f" (reference {format_copper(o.reference_price) if o.reference_price else 'n/a'})"
        )
        b = o.liquidity_basis
        o.reasons.append(
            f"liquidity {o.liquidity}: {b['trusted_buyers']} trusted buyers ({p.sales_haircut:.0%} of {conf24} inferred sales) "
            f"vs {o.competing_below_target - o.competing_own} other sellers + {o.competing_own} your listings at/below target"
            f" + {o.quantity} ours + "
            f"~{b['fresh_supply_expected_at_or_below_target']:.0f} fresh supply"
        )
        if o.trend is not None and abs(o.trend) <= 0.05:
            o.reasons.append(f"price stable (trend {o.trend:+.0%}, volatility {o.volatility or 0:.0%})")
        if cons and cons.net_profit >= 0:
            o.reasons.append("conservative scenario still profitable")
    return o
