import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from conftest import NOW, make_detail

from wow_market.analyzer import ScanConfig
from wow_market.client import BlackwaterClient, BlackwaterError
from wow_market.scan import resolve_market, run_scan


def run(coro):
    return asyncio.run(coro)


def client_for(handler):
    return BlackwaterClient(transport=httpx.MockTransport(handler), backoff=0)


def test_retries_server_errors_then_succeeds():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(200, json={"ok": 1})

    async def go():
        async with client_for(handler) as c:
            return await c.get_json("/x")

    assert run(go()) == {"ok": 1} and len(calls) == 3


def test_client_error_is_not_retried():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(404)

    async def go():
        async with client_for(handler) as c:
            await c.get_json("/missing")

    with pytest.raises(BlackwaterError, match="404"):
        run(go())
    assert len(calls) == 1


def test_gives_up_after_retries():
    async def go():
        async with BlackwaterClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)), retries=2, backoff=0) as c:
            await c.get_json("/x")

    with pytest.raises(BlackwaterError, match="3 attempts"):
        run(go())


def test_in_scan_cache_dedupes_requests():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={})

    async def go():
        async with client_for(handler) as c:
            await c.get_json("/x", {"a": 1})
            await c.get_json("/x", {"a": 1})

    run(go())
    assert len(calls) == 1


def test_resolve_market():
    markets = [{"name": "Horde Auction House · Normal (PvE)", "region": "eu", "ruleset_id": 2, "house_id": 114},
               {"name": "Horde Auction House · PvP", "region": "eu", "ruleset_id": 1, "house_id": 113}]

    async def go():
        async with client_for(lambda r: httpx.Response(200, json=markets)) as c:
            return await resolve_market(c, "eu", "horde", "normal")

    assert run(go()) == "eu/2/114"


def _market_handler(auctions_at, fail_item=None):
    good = make_detail(item_id=7, ladder=((500, 60, 6), (1000, 100, 10)), conf=400, removed24=1200)
    entry = {"item_id": 7, "name": "Item 7", "minimum_ask_copper": 500.0, "confirmed_24h": 100, "possible_24h": 0}

    def handler(req):
        p = req.url.path
        if p.endswith("/summary"):
            return httpx.Response(200, json={"market": {"name": "Horde"}, "auctions_at": auctions_at.isoformat(),
                                             "captured_at": auctions_at.isoformat()})
        if p.endswith("/deals"):
            return httpx.Response(200, json={"items": [entry, {**entry, "item_id": 8, "name": "Item 8"}],
                                             "auction_cut": 0.05})
        if p.endswith("/items"):
            return httpx.Response(200, json={"items": [{**entry, "id": 7}], "total": 1})
        if p.endswith("/items/8") and fail_item:
            return httpx.Response(404)
        if p.endswith("/shared"):
            return httpx.Response(200, json={"available": True, "days": 30, "sales": 12, "units": 300, "sellers": 4,
                                             "minimum_sellers": 3, "low_unit_copper": 900.0,
                                             "median_unit_copper": 1000.0, "high_unit_copper": 1100.0})
        return httpx.Response(200, content=good.model_dump_json())

    return handler


def test_run_scan_end_to_end_with_mocked_api():
    async def go():
        async with client_for(_market_handler(NOW, fail_item=True)) as c:
            return await run_scan(ScanConfig(), "eu/2/114", client=c, now=NOW)

    report = run(go())
    json.dumps(report, default=str)  # must be serialisable
    assert report["source"]["stale"] is False
    assert report["stats"]["candidates_listed"] == 2
    assert report["stats"]["detail_errors"][0]["item_id"] == 8
    # without in-game confirmation nothing is executable; the economics are kept as theoretical
    assert report["opportunities"] == []
    o = report["theoretical"][0]
    assert o["rejections"] == ["unconfirmed"] and o["real_sales_ok"] is True and o["sources"] == "BW +SALES"
    assert report["stats"]["real_sales_available"] == report["stats"]["real_sales_checked"] >= 1
    # unconfirmed is a hard blocker (the buy price cannot be checked in game), so this is no near miss
    f = report["stats"]["funnel"]
    assert f["hard_blocked"] == f["analysed"] and f["soft_only"] == 0 and report["near_misses"] == []
    # QUICK FLIP is reported apart, with its own policy, and buys nothing the in-game ladder has not confirmed
    qf = report["quick_flip"]
    assert qf["policy"] == {"min_roi": 0.10, "min_liquidity": "HIGH", "max_conservative_loss": 0.0, "max_downtrend": 0.05}
    assert qf["buy"] == [] and qf["rejected_any"]["unconfirmed"] >= 1


def test_run_scan_marks_stale_source():
    async def go():
        async with client_for(_market_handler(NOW - timedelta(hours=10))) as c:
            return await run_scan(ScanConfig(), "eu/2/114", client=c, now=NOW)

    report = run(go())
    assert report["source"]["stale"] is True
    assert report["opportunities"] == []
    assert all(o["unverified"] for o in report["watchlist"])
