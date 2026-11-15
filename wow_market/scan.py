"""Scan pipeline: fetch fresh candidates and details, analyse, allocate, build the JSON report."""

import asyncio
from collections import Counter
from dataclasses import asdict, replace
from datetime import UTC, datetime

from .allocator import allocate
from .analyzer import QUICK_FLIP, QUICK_FLIP_MIN_ROI, Decision, ScanConfig, analyze
from .client import BASE_URL, BlackwaterClient, BlackwaterError
from .ingame import InGameData
from .models import ListEntry

REALMS = {"normal": "Normal", "pvp": "PvP", "roleplay": "Roleplay"}
# Rejections that only mean "the data cannot confirm it right now": such items are theoretical, not bad.
DATA_REJECTIONS = {"price_mismatch", "unconfirmed", "ladder_unverified", "ladder_truncated", "stale_data"}
# Order used to name one primary reason per item in the funnel.
REJECTION_ORDER = [
    "no_ladder", "no_sales", "no_plan", "price_mismatch", "stale_data", "roi", "min_profit", "liquidity", "trend",
    "deposit_risk", "rare_buyer", "real_sales", "own_results", "no_history", "unconfirmed", "ladder_unverified", "ladder_truncated",
    "correlated", "budget", "rank",
]
# Hard blockers: no buy plan at all, a buy price or competing stock the current data cannot confirm, or an
# unacceptable loss (deposit_risk; trend only lands here when the drop is over twice the profile's limit).
# Every other rejection is a soft risk factor; an item whose rejections are all soft is a near miss.
HARD_REJECTIONS = {"no_ladder", "no_sales", "no_plan", "no_history", "price_mismatch", "unconfirmed", "ladder_unverified",
                   "ladder_truncated", "stale_data", "deposit_risk", "trend"}


async def resolve_market(client: BlackwaterClient, region: str, faction: str, realm: str) -> str:
    want = f"{faction.title()} Auction House · {REALMS[realm.lower()]}"
    for m in await client.markets():
        if m.region == region.lower() and m.name.startswith(want):
            return m.key
    raise BlackwaterError(f"no market found for {region}/{faction}/{realm}")


def pick_candidates(entries: list[ListEntry], max_unit_price: int | None, limit: int | None) -> tuple[list[ListEntry], dict]:
    """Dedupe and keep affordable items with any sales evidence: half the slots go to the highest
    confirmed traded value, the rest to the most confirmed units (cheap but very liquid items).
    max_unit_price / limit None: no price cap / every eligible item (the in-game history export).
    Returns (candidates, funnel counts)."""
    seen: dict[int, ListEntry] = {}
    for e in entries:
        seen.setdefault(e.item_id, e)
    affordable = [e for e in seen.values() if e.minimum_ask_copper
                  and (max_unit_price is None or e.minimum_ask_copper <= max_unit_price)]
    ok = [e for e in affordable if (e.confirmed_24h or 0) + (e.possible_24h or 0) > 0]
    funnel = {
        "listed": len(seen),
        "dropped_unit_price_over_item_cap": len(seen) - len(affordable),
        "dropped_no_sales_evidence": len(affordable) - len(ok),
        "eligible": len(ok),
    }
    if limit is None:
        funnel["dropped_detail_limit"] = 0
        return ok, funnel
    by_value = sorted(ok, key=lambda e: ((e.confirmed_24h or 0) * e.minimum_ask_copper, e.possible_24h or 0), reverse=True)
    by_units = sorted(ok, key=lambda e: (e.confirmed_24h or 0, e.possible_24h or 0), reverse=True)
    picked = {e.item_id: e for e in by_value[: limit // 2]}
    for e in by_units:
        if len(picked) >= limit:
            break
        picked.setdefault(e.item_id, e)
    funnel["dropped_detail_limit"] = len(ok) - len(picked)
    return list(picked.values()), funnel


async def fetch_details(client: BlackwaterClient, market: str, max_unit_price: int | None, max_details: int | None,
                        item_pages: int | None):
    """Blackwater's summary, candidates and their details -> (summary, deals_meta, entries, funnel, details, errors).
    item_pages None: every page of /items (until a short one)."""
    summary = await client.summary(market)
    deals, deals_meta = await client.deals(market)
    if item_pages is None:
        valued, page = [], None
        while page is None or len(page) == 200:
            page = await client.items(market, sort="value", offset=200 * len(valued))
            valued.append(page)
    else:
        valued = await asyncio.gather(*(client.items(market, sort="value", offset=200 * i) for i in range(item_pages)))
    entries = deals + [e for page in valued for e in page]
    candidates, funnel = pick_candidates(entries, max_unit_price, max_details)
    results = await asyncio.gather(*(client.item(market, c.item_id) for c in candidates), return_exceptions=True)
    details, errors = [], []
    for c, r in zip(candidates, results):
        if isinstance(r, Exception):
            errors.append({"item_id": c.item_id, "name": c.name, "error": str(r)})
        else:
            details.append(r)
    return summary, deals_meta, entries, funnel, details, errors


def source_time_of(summary: dict) -> datetime | None:
    return _parse(summary.get("auctions_at")) or _parse(summary.get("captured_at"))


async def run_scan(
    cfg: ScanConfig,
    market: str | None,
    top: int = 5,
    max_details: int = 800,
    item_pages: int = 4,
    client: BlackwaterClient | None = None,
    now: datetime | None = None,
    ingame: InGameData | None = None,
    ingame_error: str | None = None,
    ingame_max_age_hours: float = 2.0,
) -> dict:
    own = client is None
    client = client or BlackwaterClient()
    now = now or datetime.now(UTC)
    market_url = f"{BASE_URL}/m/{market}"
    errors, real_sales, bw_error = [], {}, None
    try:
        if market is None:
            raise BlackwaterError("market lookup failed")
        summary, deals_meta, entries, funnel, details, errors = await fetch_details(
            client, market, cfg.max_per_item, max_details, item_pages)
        auctions_at = _parse(summary.get("auctions_at"))
        source_time = source_time_of(summary)

        # Real player sale prices only for items still in play, to keep the request count low.
        live = [d.item.id for d in details
                if analyze(d, cfg, now, market_url, source_time=source_time).decision is not Decision.AVOID]
        shared = await asyncio.gather(*(client.shared_sales(market, i) for i in live), return_exceptions=True)
        for i, s in zip(live, shared):
            if isinstance(s, Exception):
                errors.append({"item_id": i, "endpoint": "shared", "error": str(s)})
            else:
                real_sales[i] = s
    except BlackwaterError as e:
        # Blackwater down: keep analysing from the in-game ladder and XE's own points, flagged as history-less.
        if not (ingame and ingame.ladders):
            raise
        bw_error = str(e)
        summary, deals_meta, source_time, auctions_at = {}, {}, None, None
        entries = ingame.fallback_entries(now)
        candidates, funnel = pick_candidates(entries, cfg.max_per_item, max_details)
        details = [ingame.fallback_detail(c.item_id, now) for c in candidates]
    finally:
        if own:
            await client.__aexit__(None, None, None)

    def run(c: ScanConfig):
        return allocate(details, c, now, market_url, top=top, source_time=source_time, ingame=ingame,
                        ingame_max_age_hours=ingame_max_age_hours, real_sales=real_sales, bw_error=bw_error)

    picked, others = run(cfg)
    qf_cfg = replace(cfg, profile=QUICK_FLIP, min_roi=QUICK_FLIP_MIN_ROI)
    qf_picked, qf_others = run(qf_cfg)

    age_h = (now - auctions_at).total_seconds() / 3600 if auctions_at else None
    analysed = picked + others
    theoretical = [o for o in others if o.decision == "WATCH" and o.rejections and set(o.rejections) <= DATA_REJECTIONS]
    funnel |= {
        "detail_errors": sum("endpoint" not in e for e in errors),
        "analysed": len(analysed),
        "executable_buy": len(picked),
        "theoretical": len(theoretical),
        "watch": sum(o.decision == "WATCH" for o in others),
        "avoid": sum(o.decision == "AVOID" for o in others),
        # an item can fail several rules: "any" counts each, "primary" names the first in REJECTION_ORDER
        "rejected_any": {c: n for c in REJECTION_ORDER if (n := sum(c in o.rejections for o in others))},
        "rejected_primary": {c: n for c in REJECTION_ORDER
                             if (n := sum(next((r for r in REJECTION_ORDER if r in o.rejections), None) == c for o in others))},
        "no_plan_reasons": dict(Counter(o.no_plan_reason for o in others if o.no_plan_reason).most_common()),
        "hard_blocked": sum(bool(HARD_REJECTIONS & set(o.rejections)) for o in others),
        "soft_only": sum(bool(o.rejections) and not HARD_REJECTIONS & set(o.rejections) for o in others),
    }
    near_miss = [o for o in others if o.rejections and not HARD_REJECTIONS & set(o.rejections)]
    ingame_section = (
        ingame.summary(now, ingame_max_age_hours) | {
            "model_vs_own": [
                {"item_id": o.item_id, "name": o.name, "model_liquidity": o.liquidity,
                 "model_coverage": o.liquidity_coverage,
                 "own_sell_through": o.own_history["sell_through"], "own_auctions": o.own_history["sales"]
                 + o.own_history["expired"] + o.own_history["cancelled"]}
                for o in analysed if o.own_history and o.own_history["sell_through"] is not None
            ],
            "price_checks": {s: sum(o.sources == s for o in analysed) for s in sorted({o.sources for o in analysed})},
        }
        if ingame else {"source": "XE addon SavedVariables", "available": False, "error": ingame_error}
    )
    return {
        "scan_timestamp": now.isoformat(),
        "market": {"key": market, "name": summary.get("market", {}).get("name"), "url": market_url},
        "source": {
            "auctions_at": summary.get("auctions_at"),
            "captured_at": summary.get("captured_at"),
            "deals_baseline_at": deals_meta.get("baseline_at"),
            "auction_cut_reported": deals_meta.get("auction_cut"),
            "data_age_hours": round(age_h, 2) if age_h is not None else None,
            "stale": age_h is None or age_h > cfg.max_age_hours,
            "blackwater_error": bw_error,  # set when Blackwater was unreachable and only in-game data was used
        },
        "ingame": ingame_section,
        "config": asdict(cfg),
        "stats": {
            "candidates_listed": len({e.item_id for e in entries}),
            "candidates_detailed": len(details),
            "funnel": funnel,
            "detail_errors": errors,
            "real_sales_checked": len(real_sales),
            "real_sales_available": sum(s.available for s in real_sales.values()),
            "buy": len(picked),
            "planned_spend_copper": sum(o.cost for o in picked),
            "expected_net_profit_copper": sum(o.net_profit for o in picked),
        },
        "opportunities": [asdict(o) for o in picked],  # executable: confirmed by current data
        "theoretical": [asdict(o) for o in theoretical[:top]],  # economics pass, data cannot confirm them now
        "watchlist": [asdict(o) for o in others if o.decision == "WATCH" and o not in theoretical][:10],
        "avoided_top": [asdict(o) for o in others if o.decision == "AVOID"][:5],
        # passed every hard check, failed only soft risk factors (ROI, profit, liquidity, ...): ranked by rank_value
        "near_misses": [asdict(o) for o in near_miss[:10]],
        # QUICK FLIP, reported apart and never the default: lower ROI only with HIGH liquidity and no conservative loss
        "quick_flip": {
            "policy": {"min_roi": QUICK_FLIP_MIN_ROI, "min_liquidity": QUICK_FLIP.min_liquidity,
                       "max_conservative_loss": QUICK_FLIP.max_conservative_loss, "max_downtrend": QUICK_FLIP.max_downtrend},
            "buy": [asdict(o) for o in qf_picked],
            "also_main_buy": sorted({o.item_id for o in qf_picked} & {o.item_id for o in picked}),
            "planned_spend_copper": sum(o.cost for o in qf_picked),
            "expected_net_profit_copper": sum(o.net_profit for o in qf_picked),
            "conservative_net_copper": sum(o.scenarios["conservative"].net_profit for o in qf_picked),
            "rejected_any": {c: n for c in REJECTION_ORDER if (n := sum(c in o.rejections for o in qf_others))},
            "watch_top": [asdict(o) for o in qf_others if o.decision == "WATCH"][:5],
        },
        "notes": [
            "Sales counts are Blackwater's inferred auction movements, not confirmed transactions.",
            "Liquidity is a class (HIGH/MEDIUM/LOW/NONE) from coverage = trusted buyers / units ahead of and including ours;"
            " it is not a probability. liquidity_basis lists its inputs.",
            "Executable BUY needs a buy plan and competing units from a fresh in-game ladder (MarketLadder addon); a plan on Blackwater's ladder is theoretical at best.",
            "Deposit per auction = max(1s, 20% of vendor price x units), measured from real 24h posts; stack scaling is unproven.",
            "Blackwater supplies the history (demand, trend, volatility, reference price); in-game data supplies current prices and quantities.",
        ],
    }


def _parse(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None
