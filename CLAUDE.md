# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

On-demand CLI that pulls fresh WoW Forever auction data from Blackwater Exchange (public, unauthenticated JSON API)
and recommends risk-adjusted flips (BUY / WATCH / AVOID). No database, no server. `README.md` documents every CLI
option and the full decision model; `docs/API.md` documents the undocumented endpoints and their quirks. Project
history and decisions live in `../knowledge-archive/wow-market-scanner.md` (update it when a durable decision changes).

## Commands

```bash
uv sync
uv run python -m wow_market scan --capital 20 --risk balanced --hold-hours 24 --top 5   # live scan, ~800 requests, ~35 s
uv run python -m wow_market scan --help
uv run python -m wow_market export-history                 # Blackwater history -> installed addon's History.lua
uv run python scripts/publish_addon.py --check             # Fletch release with fresh history, not published
uv run pytest                                              # all tests, no network
uv run pytest tests/test_analyzer.py::test_name            # single test
uv run --with lupa pytest                                  # + tests/test_addon.py (Lua 5.1; skipped without lupa)
```

`scan.bat` is a double-click Windows launcher for the same scan (forces UTF-8, passes extra args through).
No linter or formatter is configured. Output goes to the terminal and `opportunities.json` (gitignored).

## Architecture

Pipeline (`scan.py: run_scan`): `client` fetches → `pick_candidates` → `client.item` details → `analyzer.analyze`
per item → `client.shared_sales` only for non-AVOID items → `allocator.allocate` → JSON report → `cli.render`.

- `client.py`: async httpx with a semaphore (4 concurrent), retry/backoff on 429/5xx, and a per-scan in-memory cache.
  `models.py` (pydantic) converts the API's decimal copper strings to `int` copper.
- `analyzer.py`: the per-item model. `ScanConfig` + `PROFILES` (conservative/balanced/aggressive) hold every tunable;
  `analyze` builds the buy plan from the ladder, picks the target price, computes liquidity class, scenarios, score and
  decision. Every failed rule is appended to `Opportunity.rejections` under a fixed category name.
- `allocator.py`: re-runs `analyze`, then applies real-sales (`apply_real_sales`) and in-game checks (`ingame.annotate`),
  ranks BUYs and fills the budget greedily (max 2 per class+subclass, re-plans smaller positions that don't fit).
- Hybrid data split: the **in-game ladder** (`addon/MarketLadder`, a WoW addon in this repo that saves the full ladder
  from XE's `ReplicateItems` scan into `MarketLadder.lua`) is the only source of buy plans and competing units;
  **Blackwater** supplies history (demand, trend, volatility, reference price); the **XE ledger** supplies own results.
  `allocator.evaluate` swaps the in-game ladder into the `ItemDetail` when it is newer than Blackwater's and sets
  `Opportunity.ladder_source = "XE"`; `ingame.annotate` rejects any BUY whose plan is on Blackwater's ladder.
- `ingame.py` + `lua.py`: read `XE.lua` and `MarketLadder.lua` with a small Lua-literal parser (never executes Lua).
  If Blackwater is unreachable, `run_scan` falls back to `InGameData.fallback_entries/fallback_detail` (in-game
  ladder + XE `hist` points), flagged `no_history`, confidence LOW, never BUY.
- In-game V1.0 (`docs/ADDON.md`): `addon/MarketLadder` = `Engine.lua` (pure Lua 5.1 port of `analyzer.analyze` +
  `allocator.allocate`, no game API), `MarketLadder.lua` (Refresh -> XE `A.DumpStart`, `A.OnDumpDone` hook, ladder
  read, analysis in frame slices), `Panel.lua` (Opportunities tab via XE `A.RegisterTab`), `History.lua` (empty stub;
  `export-history` / `wow_market/history.py` writes the real one into the installed addon folder, read at login).
  **A model change in `analyzer.py`/`allocator.py` must be mirrored in `Engine.lua`.** `tests/test_addon.py` runs
  the addon with `lupa.lua51` (engine vs Python parity, V1.0 scenarios, Refresh flow on a mocked client); lupa is not a
  project dependency, so run `uv run --with lupa pytest`. The game itself is untestable here.
- `scan.py` owns the report shape: `REJECTION_ORDER` (funnel "primary" reason) and `DATA_REJECTIONS` (rejections that
  make an item *theoretical* rather than bad). A new rejection category must be added to `REJECTION_ORDER`, and to
  `DATA_REJECTIONS` if it only means "data can't confirm it now".

## Conventions and gotchas

- All money is `int` copper internally; use `money.py` (`gold_to_copper`, `format_copper`, `net_after_cut`, `roi`).
- Time is injected (`now=` parameters) so tests are deterministic; tests use `NOW` and the `make_detail(...)` builder
  in `tests/conftest.py` (defaults to a healthy liquid item) instead of network calls.
- Blackwater sales (`confirmed`/`possible`) are inferred, not transactions; `removed_24h` is not sales. Liquidity is
  a class, never shown as a probability.
- `/deals` ignores `offset`/`page`; `/items?sort=value` paginates with `offset`.
- Windows console is cp1254: keep table labels ASCII (Unicode symbols crashed the terminal).
