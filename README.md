# WoW Forever AH Opportunity Scanner

On-demand CLI that pulls **fresh** auction data from [Blackwater Exchange](https://blackwater.exchange) and
recommends up to N risk-adjusted flips (BUY / WATCH / AVOID) that should be executable within the holding window.
No database, no server; every run fetches new data (an in-memory cache only dedupes requests inside one scan).

## Run

```bash
uv sync
uv run python -m wow_market scan --capital 20 --risk balanced --hold-hours 24 --top 5
```

Writes a terminal table and `opportunities.json`. Useful options (`--help` for all):

| Option | Default | Meaning |
|---|---|---|
| `--region/--faction/--realm` | `eu/horde/normal` | resolved through `/v1/markets`; or pass `--market eu/2/114` |
| `--budget-share` | `0.70` | active budget (20 g → 14 g, 6 g reserve) |
| `--max-item-share` | `0.15` | per-item cap (20 g → 3 g) |
| `--min-roi` | `0.20` | minimum base-case net ROI for BUY |
| `--ah-fee` | `0.05` | AH cut on sales |
| `--deposit-rate` | `0.15` | deposit = vendor sell price × rate (unverified for WoW Forever) |
| `--weights` | `0.35,0.25,0.20,0.15,0.05` | liquidity, stability, profit, competition, downside |
| `--max-age-hours` | `3` | older source data → `unverified`, never BUY |
| `--max-details` | `150` | item detail requests per scan |
| `--format` | `both` | `table`, `json`, `both` |

Tests (no network): `uv run pytest`

## How it decides

1. **Candidates**: Deals list (min discount lowered to 1 %) + top 400 items by sold value, deduped, filtered to
   items with a unit price ≤ per-item cap and any 24 h sales evidence. Half the detail slots go to the highest
   confirmed traded value, half to the most confirmed units.
2. **Demand** over the hold window = `confirmed_24h + w × possible_24h` (w: 0 / 0.25 / 0.5 for
   conservative / balanced / aggressive). Our quantity is capped at 25 / 40 / 60 % of that demand.
3. **Buy plan**: walk the price ladder cheapest-first (whole stacks on partial levels) within the per-item cap.
4. **Target price**: the highest undercut price (`next level − 1c`) not above the **reference price**
   (min of the 72 h median lowest ask and Blackwater's 3-day usual price) where
   `competing units at/below target + our qty ≤ demand`. Historical prices alone never set the target.
5. **P&L**: `net = revenue × (1 − fee) − cost − expected deposit loss`, scenarios:
   - optimistic: all demand incl. all "possible" sales, cap = higher reference price;
   - base: the target above;
   - conservative: undercut the cheapest remaining listing, sell only the confirmed-demand fill share, vendor the rest.
6. **Score** (0–1, weights configurable): liquidity (fill + volume), stability (72 h volatility, 24 h vs prior 48 h trend),
   profit (ROI), competition (units ahead of us vs demand), downside (conservative recovery). `risk_score = 100 × (1 − score)`.
7. **Decision**: BUY only if ROI ≥ min, heuristic fill ≥ profile minimum, no strong downtrend, conservative loss
   within limit, data fresh and complete, and (Armor/Weapon/Recipe) enough confirmed sales. Otherwise WATCH, or
   AVOID for no sales, no ladder, no profitable plan or negative ROI.
8. **Allocation**: BUYs ranked by `net profit × fill × score`, greedy within budget; a position that does not fit is
   re-planned smaller; max 2 items per class+subclass. Fewer than N BUYs is a valid answer.

## Limitations

- Sales are Blackwater's inferred auction movements; `est_fill_24h` is a heuristic, **not** a calibrated probability.
- The deposit formula and the 5 % cut are configurable assumptions.
- Prices move between the Blackwater snapshot (`auctions_at`, typically ~1 h old) and your purchase; check the
  live AH before buying and do not pay above `max_buy_price`.
- API endpoints are undocumented and may change: see [docs/API.md](docs/API.md).
