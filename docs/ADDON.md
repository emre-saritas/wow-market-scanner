# MarketLadder addon: in-game Opportunities (V1.0)

## What is possible in the client (checked against XE_Economy 4.9.25, Interface 16001)

| Need | How | Limit |
|---|---|---|
| Scan the house on a click | XE's own full scan, `XEQoL.Auction.DumpStart()` (`C_AuctionHouse.ReplicateItems`), called inside the button click | the house allows **one full scan per 15 min** per character; between scans Refresh re-analyses the last scan and says when the next is allowed |
| Every buyout level | `C_AuctionHouse.GetReplicateItemInfo(i)` after XE's `OnDumpDone` callback (the same list XE read; no extra query) | own auctions kept apart (`own`, sold against, never bought); the 40 cheapest levels per item kept, `cut` = first price not kept; `nown` = auctions with an unreadable seller (counted as other sellers); rows with `hasAllInfo` false are read again once the item's data loads (Auctionator's way, up to 5 s) |
| A tab inside XE Auction | `XEQoL.Auction.RegisterTab{...}` (XE's extension point for other addons) | XE files untouched; without it a `/mladder` window |
| Gold on hand | `GetMoney()` | budget = min(14 g, gold − 6 g reserve) |
| Item facts for Live-Only | `C_Item.GetItemInfo` (vendor price, class, stack size) | nil until the client cached the item |
| Blackwater history | **no HTTP in addons**; it rides in the Fletch package: every Fletch release carries a fresh `History.lua` (`scripts/publish_addon.py`), WoW loads it at login or `/reload` | history is as old as the file was at the last login; there is no live link between the PC and the game |
| Guild live ladders | `FletchMarket.GetLadder(id)` with `source = "live"` (an item page you or a guild member opened, or a guild member's full scan, shared by Fletch Market's addon messages) newer than the item's stamp replaces its ladder like a click's check (`MarketLadder.lua: LiveLadder`); `FletchMarket.OnUpdate` re-analyses in any state but busy; the scan line shows `live HH:MM: N pages, N prices` | a full scan's ladders (Fletch Market 0.8+): the ~600 best sellers, first 15 price points, stamped with the scan's start (your own scan's equal our stamp, so ours with 40 levels stays), a target past the cut is `ladder_truncated`; skipped when your scan shows listings of yours on the item (another reader's ladder counts them as buyable); `from = "you"`: your units at each price split off as own |
| A ladder before the first scan | no saved scan of ours -> `FletchMarket.GetLadderItems` / `GetLadder` stand in (`MarketLadder.lua: FletchScan`, `res.source = "Fletch"`), analysed right after login | Blackwater snapshots, the oldest item's time is the stamp: competition UNKNOWN, never BUY; own listings not told apart; only the items Fletch has |
| Fresher 24 h sales | `FletchMarket.GetLadder(id).sold24h` (= Blackwater `confirmed_24h`, Fletch refreshes it every few hours) replaces `c24` when its snapshot is newer than `History.lua` and the realm-faction matches (`MarketLadder.lua: FreshSales`, Lua only) | only `c24`: p24, 7-day, removed/new, trend and cv are not in Fletch's file and stay as old as `History.lua` |
| Between full scans: XE Quick scan | `AUCTION_HOUSE_BROWSE_RESULTS_UPDATED/ADDED` -> `C_AuctionHouse.GetBrowseResults()` (each item's `minPrice`, lowest over its keys within one scan) into `ML.browse`; XE's `OnScanDone` re-analyses (`MarketLadder.lua: QuickTrim`). | browse gives the lowest price only, no levels or sellers: levels under it are dropped (in memory, not saved), a lower price is a risk note only; an item a Quick scan did not see is not treated as gone |

Not used, by design: memory reading, packet capture, client changes, automatic buying or posting.

## Data flow

```
Refresh click -> XE DumpStart (ReplicateItems) -> XE reads, records, calls OnDumpDone
              -> MarketLadder re-reads the replicate list (4000 rows a frame) -> ladders in memory + MarketLadderDB
              -> Engine.lua (50 items a frame) with History.lua -> Allocate -> top 5 in the tab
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

Players: install / update **Market Ladder** in Fletch, then `/reload`. Nothing else: the package carries the
Blackwater history (needs XE and XE_Economy enabled).

Releases (this PC): the repo's `History.lua` is an empty stub; `scripts/publish_addon.py` publishes the committed
addon (`git archive HEAD`) with a fresh `History.lua` written into the package, and refuses when the export failed or
has under 300 items. Versions: a **code release bumps MINOR** in the `.toc` and the post-commit hook publishes it
(`--code`); every **data build bumps PATCH** of what is published. The Task Scheduler task
"MarketLadder history publish" runs `scripts/publish-data.cmd` every 4 h (log: `publish.log`), so the history a
player gets is at most ~4 h older than Blackwater's when they update (the panel calls it stale after 12 h). The PC must
be on; whatever branch is checked out is what ships.

Developing (a copy into AddOns by hand): the copy brings the empty stub, so run
`uv run python -m wow_market export-history` (writes the installed folder's `History.lua`) and `/reload`.

## The panel (V1.4)

Drawn with XE's own UI kit (`XEQoL.UI`: theme colours, `Caps` / `Row` / `Scroll`, money text), on an opaque face so
nothing behind it shows through. It only shows what the engine decided; it computes no decision.

| Part | What it shows |
|---|---|
| Market status | realm (`EU Horde | Normal PvE`), last scan + age, Blackwater history + age, analysed items, gold / budget, BUY count; **Refresh Opportunities** (Ready → Scanning... → Analysing... → back), a progress bar while it runs, one message line (AH closed, no scan yet, failed, 15-min wait, Live-Only, incomplete or old results). During a refresh the previous results stay, marked with their time. |
| Opportunities | pages of 5 (up to 30 + CHECK rows; < 1 / N > pager; more rows a page when Details is folded). Caption click sorts (high first, low first, off; rows without the value last), right-click on Risk / Conf. / Decision filters to one value (cycles, then off). Columns: icon + name in quality colour, Buy, Qty, **Cost** (the engine's total), Target, Net profit (green / red), ROI, **Comp.** (other players' units at/below target from the live scan; `UNKNOWN`, never 0, when the scan is too old), **Risk** and **Conf.** as two columns (`UNKNOWN` when missing), Decision. Narrow (XE's own ~510 window, below 730): Buy, Target and ROI move to the detail so the name stays readable. Hover **Decision**: the engine's rule categories in importance order (`scan.py` REJECTION_ORDER) and its own risk lines. Hover a name: the game's item tooltip; shift-click links. No BUY: "No safe opportunities right now." and the WATCH rows under it. |
| Detail | under XE's fold header **Details** (folded: hidden, the list takes its room); the item link; the verdict line on top (`WATCH - Profit potential exists, but net ROI below minimum.`), built from the engine's categories; **Trade plan** (unit buy price, quantity, total cost, target, net, net ROI) and **Market analysis** (current supply, remaining after purchase, competition at/below target split into other sellers / your existing listings (`>= N` when the target is past the cut ladder: `ladder_truncated`, no BUY), supply data source and age, estimated 24 h activity as "hi-conf / possible", 72 h trend, liquidity, data confidence); then `Quantity:` (why this quantity and price were chosen over the other plans checked), the engine's + reasons, - risks, ? missing. Blackwater's "confirmed" is shown as "higher-confidence inferred" with a tooltip: it is inferred from listing movements, not transactions. A cut ladder shows supply as `>= N`. **Show in XE Buy** opens XE Buy searched for the item. Clicking a row also **checks the item live** (`ML.Check`: one `C_AuctionHouse.SendSearchQuery` from the click, as XE Buy does, sent once more after 3 s, given up after 10 s): its ladder (yours apart; a partial first page = cut past its dearest price) replaces the scan's in memory with its own stamp, only that item is analysed again (`ML.AnalyzeOne`; the budget allocation reruns over the kept results) and Supply data says `Live check HH:MM`. **Live:** every 15 s while the house is open and the tab shown, `LiveCheck` checks the rows on the current page the same way, one search at a time (`ML.AutoCheck(ids, true)`; skipped while a full scan, XE's Quick scan / Watch or a check is under way, or on a click-per-search client). Not saved to the file. If the item is no longer BUY/WATCH it stays selected and says so. |

V1.4 additions: the detail's first line for a WATCH row is **Next:** one action picked from its categories (a
profit/ROI failure or a falling price outranks data gaps, which outrank "small test only" for liquidity / deposit / rare
buyer, which outranks budget/category/top-5), and the trade plan has **Break-even sell price** =
`ceil(cost / qty / (1 - ah_fee))` (deposits are refunded on a sale). After each analysis, every item that became BUY
since the previous result gets one chat line (`BUY <link> - N at <= X, relist at Y`) and one `SOUNDKIT.READY_CHECK`;
the first result of a session (login, `/reload`) is silent.

The selection survives a refresh when the item is still listed. Progress ticks redraw only the status part; the
table is redrawn when a new result arrives, the view changes or an item's icon arrives from the server.

## In-game test steps

1. Log in, open the Auction House → **Opportunities** (the toolbar switch, the Opps tab or `/mladder`).
   Expect: the realm line, `none yet` for the scan, the history time, your gold, "No scan yet".
2. Press **Refresh Opportunities**. Expect the button to read Scanning... then Analysing..., a thin progress bar, and
   then up to 5 rows with icons and quality colours; the facts line filled in.
3. Hover a row: the game's item tooltip. Shift-click: the link in chat. Click: the detail (trade plan, market
   analysis, verdict, reasons). Check that no text overlaps at your UI Scale; try another scale and `/reload`.
4. **Show in XE Buy**: XE Buy opens with the item in its search box. Compare its cheapest price with "Max buy price".
5. Refresh again within 15 minutes: the yellow "next in N min" line, the same scan re-analysed, your row still picked.
6. Close the house: the "Auction house closed" line, the last results stay. Close it during "Reading": "scan
   incomplete", last results kept.
7. Live-Only: rename `History.lua`, `/reload`, Refresh: the Live-Only line, "No safe opportunities right now." and
   WATCH rows marked `live-only`.
8. Hover **Decision** on a WATCH row: the reasons, the main one first. Hover the Comp., Risk and Conf. captions.
9. Narrow vs wide: in XE's own window Buy / Target / ROI leave the table; docked they are back. Nothing overlaps.
10. Docked and in XE's own window (XE option "Show inside the auction house (tabs)" off): nothing behind the panel
   shows through, the Refresh button is at the top right in both.

## Known limits

- History enters the game only at login or `/reload`; the tab shows its age and marks it stale after 12 h.
- One full scan per 15 min (the house's rule); Refresh in between re-uses the last scan.
- Blackwater sales are inferred, not transactions; liquidity is a class, not a probability. Live-Only has no sales
  evidence at all.
- Not ported to the game: Blackwater `/shared` real-sale checks and your own XE ledger results (the CLI still has both).
- The addon was checked with Lua 5.1 and a mocked client (scan, read, incomplete scans, panel build), not in the game:
  `uv run --with lupa pytest tests/test_addon.py` (skipped when lupa is missing).
