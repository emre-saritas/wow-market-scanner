# Blackwater Exchange API (observed 2026-11-15)

Public, unauthenticated JSON. `robots.txt` allows everything except `/admin`. No rate-limit headers were
observed; the client uses 4 concurrent requests, 20 s timeout, 3 retries with exponential backoff
(429/5xx/transport errors only) and honours `Retry-After`. One scan ≈ 4 list calls + up to `--max-details` item calls.

Market key: `{region}/{ruleset_id}/{house_id}`, e.g. `eu/2/114` = Horde · Normal (PvE).
All prices are copper as decimals (`599.0000`); the app rounds them to int copper.

| Endpoint | Used for | Notes |
|---|---|---|
| `GET /v1/markets` | faction/realm → market key | `name` like `Horde Auction House · Normal (PvE)`, plus `captured_at`, `auctions_at` |
| `GET /v1/markets/{key}/summary` | source freshness | `auctions_at` (game AH snapshot time), `captured_at` (Blackwater fetch time) |
| `GET /v1/markets/{key}/deals?days=3&discount=0&sold=1&sort=sold&limit=200` | candidates | **no pagination** (`offset`/`page` ignored), `limit` up to at least 200. `discount=0` → server min 1%. Meta: `total`, `auction_cut` (0.05), `baseline_at` |
| `GET /v1/markets/{key}/items?sort=value&limit=200&offset=N` | candidates not filtered by discount | `offset` works, `total` ≈ all items. Sorts seen: `value`, `sold` |
| `GET /v1/markets/{key}/items/{id}` | item detail | see below |
| `GET /v1/markets/{key}/items/{id}/daily?days=29` | daily history | not used: same fields as `series`, by UTC day. Checked 2026-11-15 with `days=90`: only 8 days (data starts 2026-11-08), so the hourly `series` (~150 points, 7 days) already covers it |
| `GET /v1/markets/{key}/items/{id}/shared` | real sale prices | players' shared ledger sales (anonymous): `available`, `days` (30), `sales`, `units`, `sellers`, `minimum_sellers` (3), `low/median/high_unit_copper`, `last_at`. `available=false` until 3 players share an item. Fetched only for non-AVOID candidates |
| `GET /api/me`, `/api/alerts/item` | account-specific | not used (seen in the HAR, needs the site session) |
| `GET /v1/markets/{key}/rises` | rising prices | not used |

Item page on the site: `/m/{key}/item/{id}`.

## Item detail fields used

- `item`: `id`, `name`, `class_name`, `subclass_name`, `quality`, `sell_price` (vendor sell value, copper).
- `current`: `units` (listed supply), `listings`, `confirmed_24h`, `possible_24h`, `removed_24h`,
  `minimum_ask_copper`, `median_ask_copper`, `usual` (`{"3": .., "7": .., "14": ..}` usual price per day window).
- `ladder[]`: `unit_price_copper`, `units`, `listings` — buyout price levels, cheapest first (bid-only excluded).
- `series[]` (hourly): `captured_at`, `units`, `confirmed`, `possible`, `removed_units`, `minimum_ask_copper`, ...
  Summing the last 24 h of `confirmed`/`possible` equals `current.confirmed_24h`/`possible_24h` (checked on Runecloth).
- `captured_at`.

## Semantics / caveats

- `confirmed` / `possible` are Blackwater's **inferred** sales from listings disappearing early, not transaction logs.
  `removed_24h` is far larger (expiries, cancels, relists) and is not treated as sales.
- Not available: bid prices, the seller of a listing, the exact deposit formula, per-listing durations.
