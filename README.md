# WoW Forever AH Opportunity Scanner

On-demand CLI that pulls **fresh** auction data from [Blackwater Exchange](https://blackwater.exchange) and
recommends up to N risk-adjusted flips (BUY / WATCH / AVOID) that should be executable within the holding window.
No database, no server; every run fetches new data (an in-memory cache only dedupes requests inside one scan).

## Run

```bash
uv sync
uv run python -m wow_market scan --capital 20 --risk balanced --hold-hours 24 --top 5
```

On Windows you can also double-click `scan.bat` (or a desktop shortcut to it): same scan, default settings,
window stays open until a key is pressed. Extra options work too: `scan.bat --risk conservative`.

Writes a terminal table and `opportunities.json`. Useful options (`--help` for all):

| Option | Default | Meaning |
|---|---|---|
| `--region/--faction/--realm` | `eu/horde/normal` | resolved through `/v1/markets`; or pass `--market eu/2/114` |
| `--budget-share` | `0.70` | active budget (20 g → 14 g, 6 g reserve) |
| `--max-item-share` | `0.15` | per-item cap (20 g → 3 g) |
| `--min-roi` | `0.20` | minimum base-case net ROI for BUY |
| `--ah-fee` | `0.05` | AH cut on sales |
| `--deposit-rate` | `0.20` | deposit per auction = max(`--deposit-min`, vendor sell × rate × units) |
| `--deposit-min` | `100` | minimum deposit per auction (1s), seen in real 24h posts |
| `--post-stack` | `20` | units per posted auction (non-stackable items: 1) |
| `--weights` | `0.35,0.25,0.20,0.15,0.05` | liquidity, stability, profit, competition, downside |
| `--max-age-hours` | `3` | older source data → `unverified`, never BUY |
| `--max-details` | `800` | item detail requests per scan (a full scan is ~800 requests, ~30-40 s) |
| `--item-pages` | `4` | pages of 200 items by sold value added to the deals list |
| `--min-profit-silver` | `10` | minimum expected net profit per item; ROI alone never makes a BUY |
| `--ladder-max-age-hours` | `1.5` | older Blackwater ladders → competing units `UNKNOWN` |
| `--format` | `both` | `table`, `json`, `both` |

Tests (no network): `uv run pytest`

## How it decides

1. **Candidates**: Deals list (min discount lowered to 1 %) + top 800 items by sold value, deduped, filtered to
   items with a unit price ≤ per-item cap and any 24 h sales evidence. Half the detail slots go to the highest
   confirmed traded value, half to the most confirmed units. The funnel line counts every drop.
2. **Demand** over the hold window = `confirmed_24h + w × possible_24h` (w: 0 / 0.25 / 0.5 for
   conservative / balanced / aggressive). Our quantity is capped at 25 / 40 / 60 % of that demand.
3. **Buy plans** (V1.3 quantity optimisation): walk the price ladder cheapest-first within the per-item cap and
   try every full level plus the counts 1, 2, 3, 5, 10, 15, 20, 30, 50 … 5000 inside a level (whole stacks only).
   Each quantity gets its own cost, max buy price, remaining ladder, target, competing units, liquidity and scenarios.
4. **Target price** (V1.4: searched together with the quantity): every quantity is tried against every relist price
   above its buy price, i.e. an undercut (`level − 1c`) of each level left after our buy and the **reference price**
   itself, which is the ceiling (min of the 72 h median lowest ask, Blackwater's 3-day usual price and the last 24 h's
   median lowest ask, so a falling price is not resold at its older level; a rising one changes nothing). Each
   (quantity, price) pair gets its own competing units, liquidity, sellable units and scenarios; demand is enforced
   by coverage (step 5), not by a fixed fit. Historical prices alone never set the target.
   Competing = every unit left at or below the target after our purchase, including what remains of the level we
   buy from (e.g. 600 @ 49c, we buy 200 → 400 compete), units exactly at the target, and your own existing listings at
   or below it (in-game ladder only: never in the buy plan, counted once; JSON `liquidity_basis` splits other sellers
   / your listings). Only the 40 cheapest price levels are analysed: a target at or past the first level not analysed
   makes competing a minimum (`>=N`, `ladder_truncated`, no BUY); below it the count is exact. So buying fewer units
   of a level does not make ours sell sooner; a lower price that leaves fewer units ahead of ours can. When no pair
   exists, `no_plan_reason` says why: `no_margin` (the cheapest ask is at or above the reference), `over_item_cap` (one
   stack of the cheapest listing costs more than the per-item cap), `thin_demand` (the demand share is under one stack)
   or `no_price_room`. When the ladder is older than `--ladder-max-age-hours` or
   newer in-game data shows a different price or >10 % different listed units, competing is `UNKNOWN`.
5. **Liquidity** (a class, not a probability): `coverage = trusted buyers / (competing + our qty + fresh supply)`.
   Trusted buyers = `confirmed_24h × haircut` (0.35 / 0.5 / 0.7), because Blackwater's sales are inferred.
   Fresh supply = `new listings − (removals − sales)` over 24 h (relist churn cancels out), times the share of
   today's ladder priced at or below our target. HIGH: coverage ≥ 2 and ≥ 100 sales/day; MEDIUM: ≥ 1 and ≥ 20;
   LOW: any sales; NONE. BUY needs HIGH / MEDIUM / LOW for conservative / balanced / aggressive. `liquidity_basis`
   in the JSON lists every input.
6. **P&L**: `net = revenue × (1 − fee) − cost − expected deposit loss`, scenarios:
   - optimistic: all demand incl. all "possible" sales, cap = higher reference price;
   - base: the target above, but only the coverage share (`floor(qty × min(1, coverage))`) sells in the window; the
     units left are held and valued at vendor price;
   - conservative: undercut the cheapest remaining listing, sell only the coverage share, vendor the rest; with a
     moderate downtrend (between the profile's limit and twice it) the price also falls by the trend once more.
7. **Score** (0–1, weights configurable): liquidity (coverage + volume), stability (72 h volatility, 24 h vs prior 48 h
   trend), profit (half ROI, half absolute gold), competition, downside. `risk_score = 100 × (1 − score)`.
8. **Decision**: BUY only if ROI ≥ min, net profit ≥ `--min-profit-silver`, liquidity class high enough, no strong
   downtrend (over twice the profile's limit; a moderate one is priced into the conservative case, step 6),
   conservative loss within limit, data fresh and complete, (Armor/Weapon/Recipe) enough sales, **and**
   the buy plan and competing units come from a fresh in-game ladder. Each failed rule is recorded in `rejections`.
   **Chosen plan**: among the plans that pass the quantity rules (liquidity, conservative loss, ROI, min profit), the
   one with the best cautious balance, base + conservative net (ties: more base net, then the smaller position), not
   the most base gold: a bigger position whose downside grows faster than its gain loses. If none passes, the one closest to passing
   (fewest failed rules, liquidity first), so the item stays WATCH/AVOID. Item rules (trend, stale data, rare buyers)
   apply to every quantity. `quantity_note` explains the choice; `quantity_options` (JSON) lists the chosen plan and the
   five best others.
9. **Allocation**: BUYs ranked by `net profit × coverage × score`, greedy within budget; a position that does not fit is
   re-planned smaller; max 2 items per class+subclass. Fewer than N BUYs is a valid answer.
10. **Output groups**: *Executable* = BUYs confirmed by current data. *Theoretical* = items whose only failures are data
   checks (`price_mismatch`, `unconfirmed`, `ladder_unverified`, `stale_data`): the economics pass, but the cheap
   buy cannot be confirmed now. The funnel shows how many items each rule rejected (any rule and first rule), the
   `no_plan` reasons, and how many items hit a **hard blocker** (`scan.HARD_REJECTIONS`: no plan, a buy price or
   competing stock the current data cannot confirm, an unacceptable loss) versus only **soft risk factors** (ROI,
   profit, liquidity, ...): those are the `near_misses` in the JSON.
11. **QUICK FLIP** (reported apart, never the default): the same scan re-run with ROI ≥ 10 % instead of `--min-roi`,
   but only HIGH liquidity, a downtrend limit of 5 % and no loss in the conservative case. The JSON `quick_flip`
   section and a separate table list its BUYs, spend, expected and conservative net; the in-game panel does not use it.

## Hybrid data: in-game now, Blackwater history

| Question | Source |
|---|---|
| What can I buy now, at what price, how many units; what competes after my buy | **in-game ladder** (MarketLadder addon) |
| Demand, sales speed, trend, volatility, reference price (24 h / 72 h / 7 d) | **Blackwater** history (`series`, `usual`) |
| My own real results (purchases, posts, expiries, deposits) | **XE ledger** (`XE.lua`) |

1. **In-game ladder** (`addon/MarketLadder` in this repo, file `SavedVariables/MarketLadder.lua`). XE (`XE_Economy`)
   already runs the full `C_AuctionHouse.ReplicateItems` scan (whole house, once per 15 min) but keeps only the
   lowest price and total units per item. MarketLadder hooks XE's scan-done callback, reads the same replicate list
   (no query of its own) and saves every buyout level (price, units, auctions; the 40 cheapest per item plus the first price cut off; your own auctions kept apart).
   When this ladder is newer than Blackwater's, it **replaces** Blackwater's ladder for every item: the buy plan,
   max buy price, target and competing units are computed on it (source `XE ladder`, confidence HIGH). An item
   missing from a newer in-game scan has nothing to buy (`no_ladder`). Older than `--ingame-max-age-hours`
   (default 2) → competing `UNKNOWN`, no BUY. A plan on Blackwater's ladder is never executable (`unconfirmed`).
2. **Blackwater unreachable**: the scan continues from the in-game ladder and XE's own scan points (`Auction.hist`:
   units that vanished between scans stand in as a *floor* of "possible" sales). Every item gets `no_history`,
   source `XE only`, confidence LOW, never BUY. Without the ladder file too, the scan fails.
3. **XE price book** (`XE.lua`, found automatically or `--xe-file`): only used when the plan is on Blackwater's
   ladder, to report agreement (`BW+XE ok`), contradiction (`BW!=XE`, → `price_mismatch`) or `BW (XE stale)`.
   - your own results are XE's whole ledger (all AH purchases incl. crafting materials), shown apart from gold on
     hand. XE records sales only from "Auction successful" mails; until it records one, sell-through is
     `unknown`, not 0 %, and unlabeled mail payments are listed as possible sales. Lost deposits are a lower bound
     (only some expiry records carry the amount). With tracked sales, ≥ 3 own auctions far below the model → WATCH.
4. **Blackwater `/shared`**: real sale prices players share. When available, a target above the highest real sale
   → WATCH; at/below the median (+5 %) → confidence up one step. Source column gets `+SALES`.

Table columns `Source` and `Conf` (HIGH / MEDIUM / LOW) show where each decision's data came from; the JSON
`ingame` block has the file path, scan time, age, per-item price comparisons with both timestamps and your results.

### In-game steps

1. XE and XE_Economy must be enabled (they are in this install, Interface 16001). Copy `addon/MarketLadder` into
   `_forever_/Interface/AddOns/` and enable it.
2. Open the Auction House, press XE's **Scan** button and wait until it finishes (~10 s for the full scan).
   Chat shows `MarketLadder saved ladders for N items`.
3. WoW writes SavedVariables only on `/reload`, logout or exit: type `/reload`.
4. Run the scanner; the header shows `in-game ladder (MarketLadder): N items, scan <time> (<age>h)`.
   `--no-ingame` turns all in-game data off (then nothing can be BUY).

## In-game Opportunities tab (V1.0)

The same model runs inside the game: `addon/MarketLadder` adds an **Opportunities** tab to XE Auction. Its
**Refresh Opportunities** button runs XE's full scan, reads every buyout level and lists the top 5 flips on the live
prices, with a click for the reasons. No terminal and no `/reload` in normal use; it never buys or posts.

Blackwater history reaches the game through a file only (addons have no HTTP and read files at login or `/reload`).
Players get it inside the Fletch package (`scripts/publish_addon.py`, every 4 h by a scheduled task; see
`docs/ADDON.md`). For a hand-copied addon:

```bash
uv run python -m wow_market export-history
```

writes `_forever_/Interface/AddOns/MarketLadder/History.lua` (every item with sales evidence, ~5700 items, ~4 min; `--max-unit-gold`, `--max-details`, `--item-pages` narrow it). Without it, or for another
realm-faction, the tab runs **Live-Only** (in-game prices only, never BUY). Install, scheduling, test steps and the
design: [docs/ADDON.md](docs/ADDON.md).

## Limitations

- Sales are Blackwater's inferred auction movements; liquidity is a heuristic class, **not** a calibrated probability.
- The in-game ladder is as old as XE's last full scan (at most every 15 min); buy before it ages.
- Blackwater history currently spans ~7 days (the market's data starts 2026-11-08; `/daily` returns the same
  days), so nothing longer than 7 days is used yet.
- Deposit = 20 % of vendor price per auction, at least 1s, measured from this account's 24h posts (XE ledger); whether it scales with stack size is not proven (one sample says no; the model assumes yes, the costlier reading). The 5 % cut is configurable.
- Prices move between the Blackwater snapshot (`auctions_at`, typically ~1 h old) and your purchase; check the
  live AH before buying and do not pay above `max_buy_price`.
- API endpoints are undocumented and may change: see [docs/API.md](docs/API.md).
