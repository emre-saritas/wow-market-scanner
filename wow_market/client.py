"""Async client for Blackwater Exchange's public JSON API (see docs/API.md)."""

import asyncio

import httpx

from .models import ItemDetail, ListEntry, Market, SharedSales

BASE_URL = "https://blackwater.exchange"
USER_AGENT = "wow-market-scanner/0.1 (personal, low-frequency)"


class BlackwaterError(RuntimeError):
    pass


class BlackwaterClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        concurrency: int = 4,
        timeout: float = 20.0,
        retries: int = 3,
        backoff: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=timeout, transport=transport, headers={"User-Agent": USER_AGENT}
        )
        self._sem = asyncio.Semaphore(concurrency)
        self._retries = retries
        self._backoff = backoff
        self._cache: dict[str, object] = {}  # per-scan only; a new client is created on every scan

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self._http.aclose()

    async def get_json(self, path: str, params: dict | None = None):
        key = str(self._http.build_request("GET", path, params=params).url)
        if key in self._cache:
            return self._cache[key]
        last_error = "unknown error"
        for attempt in range(self._retries + 1):
            async with self._sem:
                try:
                    resp = await self._http.get(path, params=params)
                except httpx.TransportError as e:
                    resp, last_error = None, f"{type(e).__name__}: {e}"
            if resp is not None:
                if resp.status_code == 200:
                    data = resp.json()
                    self._cache[key] = data
                    return data
                last_error = f"HTTP {resp.status_code}"
                if resp.status_code != 429 and resp.status_code < 500:
                    raise BlackwaterError(f"GET {key} failed: {last_error}")
            if attempt < self._retries:
                delay = self._backoff * 2**attempt
                if resp is not None and resp.headers.get("Retry-After", "").isdigit():
                    delay = max(delay, float(resp.headers["Retry-After"]))
                await asyncio.sleep(delay)
        raise BlackwaterError(f"GET {key} failed after {self._retries + 1} attempts: {last_error}")

    async def markets(self) -> list[Market]:
        return [Market.model_validate(m) for m in await self.get_json("/v1/markets")]

    async def summary(self, market: str) -> dict:
        return await self.get_json(f"/v1/markets/{market}/summary")

    async def deals(self, market: str, days: int = 3, limit: int = 200) -> tuple[list[ListEntry], dict]:
        # discount=0 lowers the server's min discount to 1%, so we don't pre-filter on historical discounts.
        data = await self.get_json(
            f"/v1/markets/{market}/deals", {"days": days, "discount": 0, "sold": 1, "sort": "sold", "limit": limit}
        )
        return [ListEntry.model_validate(i) for i in data["items"]], data

    async def items(self, market: str, sort: str = "value", limit: int = 200, offset: int = 0) -> list[ListEntry]:
        data = await self.get_json(f"/v1/markets/{market}/items", {"sort": sort, "limit": limit, "offset": offset})
        return [ListEntry.model_validate(i) for i in data["items"]]

    async def item(self, market: str, item_id: int) -> ItemDetail:
        return ItemDetail.model_validate(await self.get_json(f"/v1/markets/{market}/items/{item_id}"))

    async def shared_sales(self, market: str, item_id: int) -> SharedSales:
        return SharedSales.model_validate(await self.get_json(f"/v1/markets/{market}/items/{item_id}/shared"))
