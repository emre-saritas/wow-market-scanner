# Changelog

## 10.22.0
- The resale price is now searched together with the quantity: every amount is tried against every undercut price up to the reference price, so a lower price that leaves fewer listings ahead of yours is found when it pays better.
- A moderately falling price (10-20%) no longer blocks a buy by itself: the cautious profit assumes it falls as much again, and the item is only a buy if that still does not lose too much. A steep fall still blocks.
- "No profitable resale price" now says why: no margin under what the market recently paid, the cheapest stack is over Max per item, or too few sales for even one stack.

## 10.21.0
- Expected profit now counts only the units buyers are expected to take in 24 h; the rest are valued at vendor price instead of being counted as sold. Items where many units would sit unsold now show as AVOID instead of WATCH.
- The quantity to buy is the one with the best balance of expected and cautious (conservative) profit, not simply the most expected gold, so a bigger position whose downside grows faster than its gain is no longer picked.

## 10.20.0
- The progress bar under the status line is gone: the line itself still says what is running and how far (e.g. Analysing 12 / 40), without a bar flashing on every live check.

## 10.19.0
- Live tab: every 15 s only the rows on the page you see (about 5) are checked live, as a row click does, instead of a whole-house Quick scan in a loop. Far fewer searches, and each checked item gets its full price ladder, not only its lowest price. XE's Quick scan is back to its own button.

## 10.18.0
- Clicking a row re-analyses only that item (the rest of the list is kept), so the click answers at once instead of running the whole analysis.
- Live tab: while the auction house is open, XE's Quick scan runs again every 15 s (lowest prices only, no full scan) and the list is analysed after each one. It waits while a full scan, a live check or XE's Watch is searching, and stays off after you stop a scan yourself.

## 10.17.0
- A Quick scan updates the tab again when it ends. If the tab was busy at that moment (e.g. analysing a guild update), the Quick scan's prices were dropped and nothing changed until a row click; it now re-analyses as a row click does.

## 10.16.0
- Blackwater history for every item that sold (about 5,700 instead of 774): no fixed top-800 list and no 3g price cap in the package any more.
- "Max per item" box in the tab header: the most gold one flip may cost - type it, press Enter, the list is analysed again. Saved for your account (default 3g).
- Items nobody sells right now are skipped (nothing to buy), unless a Quick scan saw them listed.

## 10.15.0
- The opportunities list has pages (< 1 / 3 >) instead of Show more: 5 rows a page, more when the detail is folded.
- Click a column caption to sort by it (high first, low first, off); right-click Risk, Conf. or Decision to show only one value (the line above the table says what is filtered).
- The detail under the list is a fold header (Details): folded, the list takes its room.

## 10.14.0
- No click per CHECK row: when a Quick scan ends, its cheaper items are checked live one after another by themselves (the status line counts them). If the house does not answer an automatic search, it stops and says so - the CHECK rows stay to click. On a client where XE found the house wants a click per search, nothing runs by itself.

## 10.13.0
- After a Quick scan, up to 5 items listed cheaper than the full scan saw (not your own listings, not already in the list) appear under the opportunities as CHECK rows, biggest drop first. The Quick scan knows only their lowest price, not how many: click the row for a live check, and if the plan holds it becomes BUY.

## 10.12.0
- A Quick scan button beside Refresh (XE's own, any time, no 15 min wait). When it ends the tab is analysed at once: levels bought since the full scan drop out, a cheaper new listing is noted - click that row for a live check.
- Trade plan: "Buy up to (max unit price)" instead of "Unit buy price (max)", plus the average unit cost you actually pay.

## 10.11.0
- The house allows one full scan per 15 min; a Refresh in between only re-analyses the last scan, which looked like nothing happened. The button now says so: "Re-analyse (scan in 8:12)", counting down, then "Refresh Opportunities" again.

## 10.10.0
- Guild live pages arrive every few seconds; each one re-analysed the whole tab, so it sat on "Analysing" and the rows kept reordering. Background updates (Fletch, Quick scan, house closed) now re-analyse at most once every 15 s. A row click and Refresh still update at once.

## 10.9.0
- Full scan read fix: auctions of items whose data was not loaded yet were dropped or counted as one unit, so a click's live check showed more units and the row disappeared. Those rows are now read again once the item loads (up to 5 s); the chat says how many waited.

## 10.8.0
- Falling prices: the target is now capped by the last 24 hours' lowest asks too, so an item whose price has dropped is no longer shown with a target from its older, higher level (it gets a realistic target or drops out).
- WATCH rows say what to do next in the detail ("Next: ..."): skip, wait for the downtrend to end, check live, test small, or buy if gold allows.
- The trade plan shows the break-even sell price: the lowest unit price that gets your cost back after the house cut.
- When a Refresh, Quick scan, guild update or row check turns an item into a BUY, a chat line and a sound tell you (not on login or /reload).

## 10.7.0
- XE's Quick scan updates the Opportunities tab when it finishes: an item whose lowest price is now above the full scan's cheap levels drops those levels (bought or cancelled) and is planned again; a cheaper new listing is shown as a risk note.
- The scan line counts them: "live HH:MM: N pages, N prices, N quick".

## 10.6.0
- A guild member's full scan now updates your Opportunities tab within minutes (Fletch Market 0.8): the best sellers' ladders come with it, so its items can be BUY without a scan of your own.
- Item pages you open in XE Buy are told by Fletch Market itself now; the 1-second extra check is gone.

## 10.5.0
- Guild updates always reach the Opportunities tab: a failed or refused Refresh (house closed, 15-min wait) no longer stops it from updating when Fletch Market brings new prices or item pages.
- Item pages you open in XE Buy update the tab too, a second later.
- The scan line shows what arrived since the scan: "live HH:MM: N pages, N prices".

## 10.4.0
- Guild live ladders: when you or a guild member opens an item's page at the auction house, Fletch Market shares it and the Opportunities tab updates that item at once - no Refresh, no /reload. A fresh page can turn an old scan's WATCH into a BUY.
- The row details say whose page it came from.

## 10.3.0
- First time with no scan of your own: the Opportunities tab fills from Fletch Market's auction data right after login. These are snapshots, so nothing is BUY until you Refresh at the auction house.

## 10.2.0
- After login or /reload the Opportunities tab shows the last scan's results at once, no Refresh needed. Refresh at the auction house for current prices before buying.

## 10.1.0
- 24h sales come from Fletch Market's newer auction snapshots when they are fresher than the bundled history, so demand stays current between releases.

## 10.0.0
- Same as 1.2.1: replaces 9.9.9, an old build published by mistake. Versions continue from 10.x.

## 1.2.1
- Uses Fletch Market's shared prices (optional): a BUY whose cheapest units were bought since the scan becomes WATCH; cheaper new listings are noted. Results are checked again when Fletch prices update and when the auction house closes.
- Clicking a row checks that item live on the auction house and analyses again with its newer prices.

## 1.2.0
- First release on Fletch.
- Opportunities tab in XE Auction with /mladder and an XE Buy <-> Opportunities switch.
