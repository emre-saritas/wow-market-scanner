"""Per-item opportunity analysis: buy plan from the price ladder, a book-justified target price,
scenario P&L and an explainable risk-adjusted score."""

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from .models import ItemDetail, LadderLevel
from .money import format_copper, net_after_cut, roi

# Categories where profit usually depends on a rare buyer showing up.
RARE_BUYER_CLASSES = {"Armor", "Weapon", "Recipe"}
MAX_LADDER_LEVELS = 40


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
    min_fill: float  # minimum heuristic 24h fill (confirmed sales only) for BUY
    max_downtrend: float  # max tolerated drop of recent vs prior lowest ask
    max_conservative_loss: float  # max loss in the conservative scenario, as a share of cost


PROFILES = {
    "conservative": RiskProfile(0.0, 0.25, 0.8, 0.05, 0.05),
    "balanced": RiskProfile(0.25, 0.4, 0.6, 0.10, 0.15),
    "aggressive": RiskProfile(0.5, 0.6, 0.4, 0.20, 0.30),
}


@dataclass(frozen=True)
class ScanConfig:
    budget: int = 140_000
    reserve: int = 60_000
    max_per_item: int = 30_000
    min_roi: float = 0.20
    ah_fee: float = 0.05
    # shortcut: deposit = vendor sell price * rate per listing; WoW Forever's exact deposit formula is unverified.
    deposit_rate: float = 0.15
    hold_hours: int = 24
    max_age_hours: float = 3.0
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
    net_profit: int = 0
    roi: float = 0.0
    scenarios: dict[str, Scenario] = field(default_factory=dict)
    supply: int = 0
    sales_24h_confirmed: int | None = None
    sales_24h_possible: int | None = None
    sales_7d_confirmed: int | None = None
    sales_7d_possible: int | None = None
    est_fill_24h: float = 0.0  # heuristic, not a calibrated probability
    liquidity: str = "NONE"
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
    base: Scenario
    optimistic: Scenario
    conservative: Scenario


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def buy_plans(levels: list[LadderLevel], cost_cap: int, qty_cap: int):
    """Yield (qty, cost, max_price, remaining_ladder) buying progressively deeper into the ladder.
    Partial levels are bought in whole average-size stacks."""
    qty = cost = 0
    for i, lvl in enumerate(levels):
        if lvl.price <= 0:
            continue
        can = min(lvl.units, qty_cap - qty, (cost_cap - cost) // lvl.price)
        if can < lvl.units:
            stack = max(1, lvl.units // max(1, lvl.listings))
            can -= can % stack
        if can <= 0:
            return
        qty += can
        cost += can * lvl.price
        left = lvl.units - can
        rest = ([LadderLevel(price=lvl.price, units=left, listings=1)] if left else []) + levels[i + 1 :]
        yield qty, cost, lvl.price, rest
        if left:
            return


def pick_target(rest: list[LadderLevel], qty: int, demand: float, cap: int | None) -> tuple[int | None, int]:
    """Highest undercut price whose competing units (priced at or below it) plus our qty fit in demand.
    Returns (target, competing_units); target None when no price clears in the holding window."""
    cands = {lvl.price - 1 for lvl in rest}
    if cap is not None:
        cands = {c for c in cands if c <= cap} | {cap}
    competing = 0
    for t in sorted(cands, reverse=True):
        competing = sum(lvl.units for lvl in rest if lvl.price <= t)
        if t > 0 and competing + qty <= demand:
            return t, competing
    return None, competing


def _window(series, end: datetime, hours: float):
    return [p for p in series if p.captured_at > end - timedelta(hours=hours)]


def _history(detail: ItemDetail):
    """Return (sales_7d_conf, sales_7d_poss, median_min_ask_72h, trend, cv) from the hourly series."""
    s = sorted(detail.series, key=lambda p: p.captured_at)
    if not s:
        return None, None, None, None, None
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
    return conf7, poss7, median72, trend, cv


def analyze(
    detail: ItemDetail,
    cfg: ScanConfig,
    now: datetime,
    market_url: str,
    max_cost: int | None = None,
    source_time: datetime | None = None,
) -> Opportunity:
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
    levels = sorted((lvl for lvl in detail.ladder if lvl.units > 0), key=lambda lvl: lvl.price)[:MAX_LADDER_LEVELS]
    o.lowest_ask = levels[0].price if levels else cur.minimum_ask_copper

    # --- data completeness and freshness
    if not levels:
        o.missing.append("price ladder")
    if cur.confirmed_24h is None:
        o.missing.append("24h confirmed sales")
    if info.sell_price is None:
        o.missing.append("vendor sell value (deposit/downside unknown)")
    conf7, poss7, median72, trend, cv = _history(detail)
    o.sales_7d_confirmed, o.sales_7d_possible, o.trend, o.volatility = conf7, poss7, trend, cv
    if median72 is None:
        o.missing.append("recent price history")
    stamp = source_time or detail.captured_at
    if stamp is None:
        o.missing.append("data timestamp")
        o.unverified = True
    elif now - stamp > timedelta(hours=cfg.max_age_hours):
        o.unverified = True
        o.risks.append(f"market data is {(now - stamp).total_seconds() / 3600:.1f}h old (stale)")
    if median72 is None or not levels:
        o.unverified = True

    # --- demand over the holding window (Blackwater sales are inferred, not confirmed transactions)
    scale = cfg.hold_hours / 24
    conf24, poss24 = cur.confirmed_24h or 0, cur.possible_24h or 0
    demand_conf = conf24 * scale
    demand = (conf24 + p.possible_weight * poss24) * scale
    demand_opt = (conf24 + poss24) * scale

    if not levels:
        o.risks.append("no buyout listings to buy")
        return _finish(o, cfg)
    if conf24 + poss24 == 0:
        o.risks.append("no meaningful sales evidence in the last 24h")
        return _finish(o, cfg)

    # --- reference price: resale is capped by what the market actually paid / listed recently
    refs = [r for r in (median72, cur.usual.get("3")) if r]
    cap = round(min(refs)) if refs else None
    cap_opt = round(max(refs)) if refs else None
    o.reference_price = cap

    vendor = info.sell_price or 0
    deposit_unit = round(vendor * cfg.deposit_rate)
    cost_cap = min(cfg.max_per_item, max_cost if max_cost is not None else cfg.max_per_item)
    qty_cap = math.floor(demand * p.max_demand_share)

    plans: list[_Plan] = []
    for qty, cost, max_price, rest in buy_plans(levels, cost_cap, qty_cap):
        if cap is not None and max_price >= cap:
            break  # buying at/above the reference price cannot be a flip
        target, competing = pick_target(rest, qty, demand, cap)
        if target is None:
            continue
        fill = _clamp(demand_conf / max(1, competing + qty))
        unsold = qty - math.floor(qty * fill)
        base_profit = net_after_cut(target * qty, cfg.ah_fee) - cost - round(deposit_unit * qty * (1 - fill))
        base = Scenario(target, qty, base_profit, roi(base_profit, cost))

        t_opt, _ = pick_target(rest, qty, demand_opt, cap_opt)
        t_opt = max(t_opt or target, target)
        opt_profit = net_after_cut(t_opt * qty, cfg.ah_fee) - cost
        optimistic = Scenario(t_opt, qty, opt_profit, roi(opt_profit, cost))

        t_cons = min(target, rest[0].price - 1) if rest else target
        sold = qty - unsold
        cons_profit = net_after_cut(t_cons * sold, cfg.ah_fee) + (vendor - deposit_unit) * unsold - cost
        conservative = Scenario(t_cons, sold, cons_profit, roi(cons_profit, cost))
        plans.append(_Plan(qty, cost, max_price, target, competing, fill, base, optimistic, conservative))

    if not plans:
        o.risks.append("no quantity can be resold above cost within the holding window")
        return _finish(o, cfg)

    good = [pl for pl in plans if pl.base.roi >= cfg.min_roi and pl.fill >= p.min_fill]
    best = max(good, key=lambda pl: pl.base.net_profit) if good else max(plans, key=lambda pl: pl.base.roi)
    o.quantity, o.cost, o.max_buy_price = best.qty, best.cost, best.max_price
    o.target_price, o.competing_below_target = best.target, best.competing
    o.net_profit, o.roi, o.est_fill_24h = best.base.net_profit, best.base.roi, best.fill
    o.scenarios = {"optimistic": best.optimistic, "base": best.base, "conservative": best.conservative}
    return _finish(o, cfg, demand)


def _finish(o: Opportunity, cfg: ScanConfig, demand: float = 0.0) -> Opportunity:
    p, w = cfg.profile, cfg.weights
    conf24 = o.sales_24h_confirmed or 0

    o.liquidity = (
        "HIGH" if o.est_fill_24h >= 0.8 and conf24 >= 50
        else "MEDIUM" if o.est_fill_24h >= 0.5 and conf24 >= 10
        else "LOW" if conf24 > 0
        else "NONE"
    )

    # --- explainable component scores, each 0..1
    stability = 1 - _clamp((o.volatility or 0.5) / 0.5)
    if o.trend is not None and o.trend < -0.05:
        stability *= _clamp(1 + (o.trend + 0.05) / 0.3)
    cons = o.scenarios.get("conservative")
    o.scores = {
        "liquidity": round(0.6 * o.est_fill_24h + 0.4 * _clamp(math.log10(1 + conf24) / 3), 3),
        "stability": round(stability, 3),
        "profit": round(_clamp(o.roi), 3),
        "competition": round(1 - _clamp(o.competing_below_target / max(1.0, demand)), 3) if o.quantity else 0.0,
        "downside": round(_clamp((o.cost + cons.net_profit) / o.cost), 3) if cons and o.cost else 0.0,
    }
    total = w.liquidity + w.stability + w.profit + w.competition + w.downside
    o.score = round(sum(getattr(w, k) * v for k, v in o.scores.items()) / total, 3)
    o.risk_score = round(100 * (1 - o.score))
    o.risk_label = "Low" if o.risk_score < 35 else "Medium" if o.risk_score < 60 else "High"

    if not o.quantity:
        o.decision = Decision.AVOID
        return o

    # --- decision rules
    blockers, soft = [], []
    if o.roi < cfg.min_roi:
        blockers.append(f"base ROI {o.roi:.0%} below minimum {cfg.min_roi:.0%}")
    if o.est_fill_24h < p.min_fill:
        soft.append(f"heuristic 24h fill {o.est_fill_24h:.0%} below {p.min_fill:.0%}")
    if o.trend is not None and o.trend < -p.max_downtrend:
        (blockers if o.trend < -2 * p.max_downtrend else soft).append(f"lowest ask trending down {o.trend:.0%}")
    if cons and cons.net_profit < -p.max_conservative_loss * o.cost:
        soft.append(f"conservative scenario loses {format_copper(-cons.net_profit)}")
    if o.class_name in RARE_BUYER_CLASSES and (conf24 < 5 or (o.sales_7d_confirmed or 0) < 20):
        soft.append(f"{o.class_name} relies on rare buyers (only {conf24} confirmed sales/24h)")
    if o.unverified:
        soft.append("unverified: stale or incomplete source data")
    o.risks.extend(blockers + soft)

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
        o.reasons.append(
            f"{conf24} confirmed + {o.sales_24h_possible or 0} possible sales/24h vs "
            f"{o.competing_below_target} competing units at/below target"
        )
        if o.trend is not None and abs(o.trend) <= 0.05:
            o.reasons.append(f"price stable (trend {o.trend:+.0%}, volatility {o.volatility or 0:.0%})")
        if cons and cons.net_profit >= 0:
            o.reasons.append("conservative scenario still profitable")
    return o
