# MarketLadder addon: in-game Opportunities (V1.0)

## What is possible in the client (checked against XE_Economy 4.9.25, Interface 16001)

| Need | How | Limit |
|---|---|---|
| Scan the house on a click | XE's own full scan, `XEQoL.Auction.DumpStart()` (`C_AuctionHouse.ReplicateItems`), called inside the button click | the house allows **one full scan per 15 min** per character; between scans Refresh re-analyses the last scan and says when the next is allowed |
| Every buyout level | `C_AuctionHouse.GetReplicateItemInfo(i)` after XE's `OnDumpDone` callback (the same list XE read; no extra query) | own auctions are left out; 40 levels per item kept |
| A tab inside XE Auction | `XEQoL.Auction.RegisterTab{...}` (XE's extension point for other addons) | XE files untouched; without it a `/mladder` window |
| Gold on hand | `GetMoney()` | budget = min(14 g, gold − 6 g reserve) |
| Item facts for Live-Only | `C_Item.GetItemInfo` (vendor price, class, stack size) | nil until the client cached the item |
| Blackwater history | **no HTTP in addons**; the PC writes `History.lua` into the addon folder (`export-history`), WoW loads it at login or `/reload` | history is as old as the file was at the last login; there is no live link between the PC and the game |

Not used, by design: memory reading, packet capture, client changes, automatic buying or posting.

## Data flow

```
Refresh click -> XE DumpStart (ReplicateItems) -> XE reads, records, calls OnDumpDone
              -> MarketLadder re-reads the replicate list (4000 rows a frame) -> ladders in memory + MarketLadderDB
              -> Engine.lua (150 items a frame) with History.lua -> Allocate -> top 5 in the tab
PC (any time): uv run python -m wow_market export-history -> AddOns/MarketLadder/History.lua (read at next login)
```

- `Engine.lua` is `wow_market/analyzer.py` + `allocator.py` ported 1:1 (same rules, rejection names, rounding).
  It has no game API, so it can be run with Lua 5.1 outside the game. Checked: 0 differences from Python on 785
  live Blackwater items.
- **Full** mode: items in `History.lua` (Blackwater's candidates: affordable, with sales evidence). Buy plan,
  max buy, target and competing units come only from the live ladder; demand, trend, volatility and the
  reference price from the history. An item that is not listed in-game has nothing to buy (`no_ladder`).
- **Live-Only** (no history file, or another realm-faction): every item on the ladder with 2+ levels under the per-item
  cap. Only the ladder gap is shown (buy under the next listing, undercut it), net assumes every unit sells, liquidity
  `UNKNOWN`, confidence LOW, rejection `no_history`, **never BUY**. XE's own "Sells?" estimate filters out slow/glut.
- Incomplete scans: house closed during the read → nothing kept; >1 % unreadable rows or under half the auctions of
  the previous scan → warning on every row, confidence LOW, no BUY. XE's own failure (`OnDumpDone(false)`) is shown;
  the last results stay.

In-game defaults (`Engine.lua: E.Config`, overridable through `MarketLadderDB.config`): 20 g capital, 14 g active,
6 g reserve, 3 g per item, 20 % net ROI, 10 s minimum net, 24 h hold, balanced risk, 5 % cut, deposit
max(1 s, 20 % × vendor × units) per auction. Differences from the CLI: the ladder must be ≤ 30 min old for
competing units (the CLI allows 2 h), the history ≤ 12 h old (the CLI 3 h; the file only refreshes at login).

## Install

1. Copy `addon/MarketLadder` to `C:\Program Files (x86)\World of Warcraft\_forever_\Interface\AddOns\` (replace the
   old copy). It needs XE and XE_Economy enabled.
2. `uv run python -m wow_market export-history` (writes `History.lua` into that folder). Copying the addon again
   replaces it with the empty one: export again after copying.
3. Optional, no clicks afterwards: refresh the history every hour (it is read at your next login):

   ```bash
   schtasks /Create /SC HOURLY /TN "WoW Market History" /TR "cmd /c cd /d C:\Users\emres\Desktop\personal\wow-market-scanner && uv run python -m wow_market export-history"
   ```

## In-game test steps

1. Log in (history is loaded now). Open the Auction House → XE tabs → **Opps**.
   Expect: "No analysis yet" and `History: Blackwater HH:MM (...), N items`.
2. Press **Refresh Opportunities**. Expect: "Full scan: waiting for the house N s" → "Reading the full scan x / y" →
   "Analysing x / y" → a list of up to 5 rows, `Mode: Full`, last scan time, gold and budget.
3. Click each row: the detail shows buy ≤ / qty / target, net and ROI, competing units, Blackwater sales (inferred),
   scenarios, + reasons, − risks, ? missing.
4. Check one BUY in the game's Buy tab: the cheapest price must be ≤ "Buy <=" and the listed units must match. Buying
   is your click; the addon does nothing.
5. Press Refresh again within 15 minutes: expect the yellow "next in N min" note and the same scan re-analysed.
6. Close the house during "Reading": expect "scan incomplete, last results kept".
7. Live-Only: rename `History.lua`, `/reload`, Refresh: expect `Mode: Live-Only`, no BUY, "missing: Blackwater history".
8. `/reload` and run the CLI scan: `MarketLadder.lua` still feeds `uv run python -m wow_market scan` as before.

## Known limits

- History enters the game only at login or `/reload`; the tab shows its age and marks it stale after 12 h.
- One full scan per 15 min (the house's rule); Refresh in between re-uses the last scan.
- Blackwater sales are inferred, not transactions; liquidity is a class, not a probability. Live-Only has no sales
  evidence at all.
- Not ported to the game: Blackwater `/shared` real-sale checks and your own XE ledger results (the CLI still has both).
- The addon was checked with Lua 5.1 and a mocked client (scan, read, incomplete scans, panel build), not in the game:
  `uv run --with lupa pytest tests/test_addon.py` (skipped when lupa is missing).
