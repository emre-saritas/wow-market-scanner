"""Scan pipeline: fetch fresh candidates and details, analyse, allocate, build the JSON report."""

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime

from .allocator import allocate
from .analyzer import ScanConfig
from .client import BASE_URL, BlackwaterClient, BlackwaterError
from .models import ListEntry

REALMS = {"normal": "Normal", "pvp": "PvP", "roleplay": "Roleplay"}


async def resolve_market(client: BlackwaterClient, region: str, faction: str, realm: str) -> str:
    want = f"{faction.title()} Auction House · {REALMS[realm.lower()]}"
    for m in await client.markets():
        if m.region == region.lower() and m.name.startswith(want):
            return m.key
    raise BlackwaterError(f"no market found for {region}/{faction}/{realm}")


def pick_candidates(entries: list[ListEntry], max_unit_price: int, limit: int) -> list[ListEntry]:
    """Dedupe and keep affordable items with any sales evidence: half the slots go to the highest
    confirmed traded value, the rest to the most confirmed units (cheap but very liquid items)."""
    seen: dict[int, ListEntry] = {}
    for e in entries:
        seen.setdefault(e.item_id, e)
    ok = [
        e
        for e in seen.values()
        if e.minimum_ask_copper and e.minimum_ask_copper <= max_unit_price and (e.confirmed_24h or 0) + (e.possible_24h or 0) > 0
    ]
    by_value = sorted(ok, key=lambda e: ((e.confirmed_24h or 0) * e.minimum_ask_copper, e.possible_24h or 0), reverse=True)
    by_units = sorted(ok, key=lambda e: (e.confirmed_24h or 0, e.possible_24h or 0), reverse=True)
    picked = {e.item_id: e for e in by_value[: limit // 2]}
    for e in by_units:
        if len(picked) >= limit:
            break
        picked.setdefault(e.item_id, e)
    return list(picked.values())


async def run_scan(
    cfg: ScanConfig,
    market: str,
    top: int = 5,
    max_details: int = 100,
    client: BlackwaterClient | None = None,
    now: datetime | None = None,
) -> dict:
    own = client is None
    client = client or BlackwaterClient()
    try:
        summary = await client.summary(market)
        deals, deals_meta = await client.deals(market)
        valued = await asyncio.gather(*(client.items(market, sort="value", offset=o) for o in (0, 200)))
        entries = deals + [e for page in valued for e in page]
        candidates = pick_candidates(entries, cfg.max_per_item, max_details)
        results = await asyncio.gather(*(client.item(market, c.item_id) for c in candidates), return_exceptions=True)
    finally:
        if own:
            await client.__aexit__(None, None, None)

    details, errors = [], []
    for c, r in zip(candidates, results):
        if isinstance(r, Exception):
            errors.append({"item_id": c.item_id, "name": c.name, "error": str(r)})
        else:
            details.append(r)

    now = now or datetime.now(UTC)
    auctions_at = _parse(summary.get("auctions_at"))
    captured_at = _parse(summary.get("captured_at"))
    market_url = f"{BASE_URL}/m/{market}"
    picked, others = allocate(details, cfg, now, market_url, top=top, source_time=auctions_at or captured_at)

    age_h = (now - auctions_at).total_seconds() / 3600 if auctions_at else None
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
        },
        "config": asdict(cfg),
        "stats": {
            "candidates_listed": len({e.item_id for e in entries}),
            "candidates_detailed": len(details),
            "detail_errors": errors,
            "buy": len(picked),
            "planned_spend_copper": sum(o.cost for o in picked),
            "expected_net_profit_copper": sum(o.net_profit for o in picked),
        },
        "opportunities": [asdict(o) for o in picked],
        "watchlist": [asdict(o) for o in others if o.decision == "WATCH"][:10],
        "avoided_top": [asdict(o) for o in others if o.decision == "AVOID"][:5],
        "notes": [
            "Sales counts are Blackwater's inferred auction movements, not confirmed transactions.",
            "est_fill_24h is a heuristic liquidity estimate, not a calibrated probability.",
            "Deposit uses a configurable vendor-price rate; the exact WoW Forever formula is unverified.",
        ],
    }


def _parse(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None
