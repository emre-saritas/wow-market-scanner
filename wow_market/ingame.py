"""In-game data from the XE addon's SavedVariables (XE.lua), used as a second, validating source.

Read-only. Field meanings follow XE's own comments (XE_Economy/Modules/Auction/Book.lua, Buy.lua, Money.lua):
  Auction.book[key][itemID] = "m:t:q:n:s:f"   lowest unit buyout, seen time(), units, listings, source, flags
  Auction.scans[key]       = {t, n, full, secs} last complete scan
  Auction.posts[key]       = [{id, q, m, t}]   your posts (m = unit price)
  Money.rec[character]     = [{s, d, id, q, k, g, c, p, t}] money ledger; s in ah_buy/ah_sale/ah_fee/ah_expired/ah_cancel
  Auction.hist[key][itemID] = "events|t:lowest:listings:units:soon;..."  XE's own price/units points
MarketLadder.lua (addon/MarketLadder in this repo) = the full buyout ladder of XE's last full scan:
  MarketLadderDB[key] = {t, n, items = {[id] = "price:units:listings;..."}, names = {[id] = name},
                         own = {[id] = "price:units:listings;..."}, cut = {[id] = price}, nown = {[id] = auctions}}
  (own: your listings, left out of items; cut: first price level not saved; nown: auctions with no readable seller)
The in-game ladder is the only source of buy plans and competing units; Blackwater supplies the history.
"""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .analyzer import MAX_LADDER_LEVELS, Decision, Opportunity
from .lua import LuaError, parse_saved_variables
from .models import Current, ItemDetail, ItemInfo, LadderLevel, ListEntry, SeriesPoint
from .money import format_copper

DEFAULT_WOW_DIR = Path(r"C:\Program Files (x86)\World of Warcraft\_forever_")
# shortcut: only "PvE" is observed on this account; PvP/RP labels are guesses, the loader lists the real keys on a miss.
RULESET_LABEL = {"normal": "PvE", "pvp": "PvP", "roleplay": "RP"}
OWN_MIN_OUTCOMES = 3  # own results needed before they can override the model's fill estimate


class InGameError(RuntimeError):
    pass


@dataclass
class BookEntry:
    price: int
    seen_at: datetime
    units: int
    listings: int
    source: str
    flags: str


@dataclass
class Outcome:
    bought_units: int = 0
    bought_cost: int = 0
    sold_units: int = 0
    sales: int = 0
    sold_gross: int = 0
    sold_net: int = 0  # after cut, deposit refund excluded
    posts: int = 0
    deposits_paid: int = 0
    deposits_lost: int = 0
    deposits_lost_records: int = 0  # expiries/cancels whose deposit amount XE recorded
    expired: int = 0
    cancelled: int = 0

    @property
    def outcomes(self) -> int:
        return self.sales + self.expired + self.cancelled

    @property
    def sell_through(self) -> float | None:
        return self.sales / self.outcomes if self.outcomes else None

    @property
    def realized_pnl(self) -> int | None:
        """Sales net of cut minus the average purchase cost of the units sold and lost deposits."""
        if not self.sold_units or not self.bought_units:
            return None
        sold = min(self.sold_units, self.bought_units)
        return round(self.sold_net * sold / self.sold_units - self.bought_cost * sold / self.bought_units) - self.deposits_lost

    def to_dict(self) -> dict:
        return asdict(self) | {"sell_through": self.sell_through, "realized_pnl": self.realized_pnl}


@dataclass
class InGameData:
    path: Path
    realm_key: str
    file_mtime: datetime
    last_scan_at: datetime | None
    last_scan_full: bool
    last_scan_items: int | None
    book: dict[int, BookEntry]
    outcomes: dict[int, Outcome]
    totals: Outcome
    recent_posts: dict[int, int] = field(default_factory=dict)  # item -> units posted in the last 48h
    ledger_from: datetime | None = None
    ledger_to: datetime | None = None
    gold_on_hand: int | None = None
    gold_seen_at: datetime | None = None
    unlabeled_mail_in: tuple[int, int] = (0, 0)  # (records, copper): mail money XE could not attribute
    # MarketLadder addon: per item the buyout ladder of XE's last full scan (other players' auctions only)
    ladder_path: Path | None = None
    ladder_at: datetime | None = None
    ladders: dict[int, list[LadderLevel]] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)
    own_ladders: dict[int, list[LadderLevel]] | None = None  # your listings; None = not tracked (pre-V1.3 file)
    ladder_cuts: dict[int, int] = field(default_factory=dict)  # item -> price of the first level not saved
    own_unknown: dict[int, int] = field(default_factory=dict)  # item -> auctions whose seller was unreadable
    ladder_error: str | None = None
    hist: dict[int, list[SeriesPoint]] = field(default_factory=dict)  # XE's own lowest/units points

    @property
    def sales_tracked(self) -> bool:
        """XE recorded at least one AH sale; until then 0 sales may just mean sale mails are not classified."""
        return self.totals.sales > 0

    def summary(self, now: datetime, max_age_hours: float) -> dict:
        age = (now - self.last_scan_at).total_seconds() / 3600 if self.last_scan_at else None
        ladder_age = (now - self.ladder_at).total_seconds() / 3600 if self.ladder_at else None
        return {
            "source": "XE addon SavedVariables",
            "path": str(self.path),
            "realm_key": self.realm_key,
            "file_modified_at": self.file_mtime.isoformat(),
            "last_scan_at": self.last_scan_at.isoformat() if self.last_scan_at else None,
            "last_scan_full": self.last_scan_full,
            "last_scan_items": self.last_scan_items,
            "scan_age_hours": round(age, 2) if age is not None else None,
            # per-item prices also update when you just browse an item, so this can be newer than the full scan
            "newest_price_at": max((e.seen_at.isoformat() for e in self.book.values()), default=None),
            "stale": age is None or age > max_age_hours,
            "items_in_book": len(self.book),
            "own_results": self.totals.to_dict() | ({} if self.sales_tracked else {"sell_through": None}),
            "own_results_scope": {
                "ledger_from": self.ledger_from.isoformat() if self.ledger_from else None,
                "ledger_to": self.ledger_to.isoformat() if self.ledger_to else None,
                "note": "historical AH activity in XE's ledger (incl. crafting materials), not current capital",
            },
            "gold_on_hand": self.gold_on_hand,
            "gold_seen_at": self.gold_seen_at.isoformat() if self.gold_seen_at else None,
            "sales_tracked": self.sales_tracked,
            "unlabeled_mail_in": {"records": self.unlabeled_mail_in[0], "copper": self.unlabeled_mail_in[1]},
            "deposits_lost_known_records": self.totals.deposits_lost_records,
            "outcomes_unknown_posts": max(0, self.totals.posts - self.totals.outcomes),
            "ladder": {
                "source": "MarketLadder addon (XE full scan)",
                "path": str(self.ladder_path) if self.ladder_path else None,
                "scan_at": self.ladder_at.isoformat() if self.ladder_at else None,
                "age_hours": round(ladder_age, 2) if ladder_age is not None else None,
                "stale": ladder_age is None or ladder_age > max_age_hours,
                "items": len(self.ladders),
                "error": self.ladder_error,
            },
        }

    def fallback_entries(self, now: datetime) -> list[ListEntry]:
        """Candidates from in-game data alone (Blackwater unreachable): every item with an in-game ladder."""
        return [
            ListEntry(item_id=i, name=self.names.get(i, f"item {i}"), units=sum(lvl.units for lvl in lad),
                      minimum_ask_copper=lad[0].price, possible_24h=_vanished_24h(self.hist.get(i, []), now))
            for i, lad in self.ladders.items()
        ]

    def ladder_extras(self, item_id: int) -> dict:
        """ItemDetail fields the in-game ladder adds: its cut, your own listings, unreadable sellers."""
        own = None if self.own_ladders is None else self.own_ladders.get(item_id, [])
        cut = self.ladder_cuts.get(item_id)
        lad = self.ladders.get(item_id, [])
        if own is None and len(lad) >= MAX_LADDER_LEVELS:  # pre-V1.3 file: a full ladder may hide levels above it
            cut = lad[-1].price + 1
        return {"ladder_cut": cut, "own_ladder": own,
                "own_unknown": self.own_unknown.get(item_id, 0)}

    def fallback_detail(self, item_id: int, now: datetime) -> ItemDetail:
        """An ItemDetail from in-game data only: units that vanished between XE's points stand in as 'possible'
        sales (a floor, never confirmed) and XE's lowest-price points as the price history."""
        lad = self.ladders[item_id]
        return ItemDetail(**self.ladder_extras(item_id),
            item=ItemInfo(id=item_id, name=self.names.get(item_id, f"item {item_id}")),
            current=Current(units=sum(lvl.units for lvl in lad), listings=sum(lvl.listings for lvl in lad),
                            possible_24h=_vanished_24h(self.hist.get(item_id, []), now), minimum_ask_copper=lad[0].price),
            ladder=lad, series=self.hist.get(item_id, []), captured_at=self.ladder_at,
        )


def find_xe_file(wow_dir: Path = DEFAULT_WOW_DIR) -> Path | None:
    files = list(wow_dir.glob("WTF/Account/*/SavedVariables/XE.lua"))
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def realm_key(region: str, realm: str, faction: str) -> str:
    return f"{region.upper()} {RULESET_LABEL[realm.lower()]}-{faction.title()}"


def _ts(v) -> datetime | None:
    return datetime.fromtimestamp(v, UTC) if isinstance(v, (int, float)) and v > 0 else None


def parse_book_record(rec: str) -> BookEntry | None:
    parts = rec.split(":")
    try:
        return BookEntry(int(parts[0]), _ts(int(parts[1])), int(parts[2]), int(parts[3]), parts[4], parts[5] if len(parts) > 5 else "")
    except (ValueError, IndexError, TypeError):
        return None


def parse_ladder(rec: str) -> list[LadderLevel]:
    """'price:units:listings;...' -> ladder, cheapest first; malformed levels are skipped."""
    out = []
    for part in rec.split(";"):
        try:
            p, u, n = (int(x) for x in part.split(":"))
        except ValueError:
            continue
        if p > 0 and u > 0:
            out.append(LadderLevel(price=p, units=u, listings=n))
    return sorted(out, key=lambda lvl: lvl.price)


def parse_hist(rec: str) -> list[SeriesPoint]:
    """XE hist 'events|t:lowest:listings:units:soon;...' -> price/units points, oldest first."""
    out = []
    for part in rec.split("|", 1)[-1].split(";"):
        f = part.split(":")
        try:
            t, low, units = _ts(int(f[0])), int(f[1]), int(f[3])
        except (ValueError, IndexError):
            continue
        if t:
            out.append(SeriesPoint(captured_at=t, minimum_ask_copper=low or None, units=units))
    return sorted(out, key=lambda p: p.captured_at)


def _vanished_24h(points: list[SeriesPoint], now: datetime) -> int:
    """Units that vanished between consecutive XE points (< 48h apart) ending in the last 24h: a floor of
    sales (new listings hide sales), though expiries also look like sales."""
    n = 0
    for a, b in zip(points, points[1:]):
        if b.captured_at > now - timedelta(hours=24) and b.captured_at - a.captured_at < timedelta(hours=48):
            n += max(0, (a.units or 0) - (b.units or 0))
    return n


def _by_id(v) -> dict:
    # the parser turns a table keyed exactly 1..n into a list
    v = dict(enumerate(v, 1)) if isinstance(v, list) else (v or {})
    return {i: x for i, x in v.items() if isinstance(i, int)}


def load_ladder(path: Path, key: str) -> dict:
    """-> {at, ladders, names, own_ladders (None when the file predates own tracking), ladder_cuts, own_unknown}"""
    try:
        g = parse_saved_variables(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, LuaError) as e:
        raise InGameError(f"cannot read {path}: {e}") from e
    db = (g.get("MarketLadderDB") or {}).get(key)
    if not db:
        raise InGameError(f"no MarketLadder data for {key!r} in {path}; run XE's full scan, then /reload")
    def ladders(v):
        return {i: lad for i, rec in _by_id(v).items() if isinstance(rec, str) and (lad := parse_ladder(rec))}

    return {
        "ladder_at": _ts(db.get("t")),
        "ladders": ladders(db.get("items")),
        "names": {i: n for i, n in _by_id(db.get("names")).items() if isinstance(n, str)},
        "own_ladders": ladders(db["own"]) if "own" in db else None,
        "ladder_cuts": {i: c for i, c in _by_id(db.get("cut")).items() if isinstance(c, int) and c > 0},
        "own_unknown": {i: c for i, c in _by_id(db.get("nown")).items() if isinstance(c, int) and c > 0},
    }


def _rows(v) -> list:
    return v if isinstance(v, list) else list(v.values()) if isinstance(v, dict) else []


def load_xe(path: Path, key: str, now: datetime | None = None) -> InGameData:
    now = now or datetime.now(UTC)
    try:
        g = parse_saved_variables(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as e:
        raise InGameError(f"cannot read {path}: {e}") from e
    shared = (g.get("XEDB") or {}).get("shared") or {}
    auction, money = shared.get("Auction") or {}, shared.get("Money") or {}
    books = auction.get("book") or {}
    if key not in books:
        raise InGameError(f"no XE price book for {key!r} in {path}; found {sorted(books) or 'none'}")

    raw = books[key]
    # the parser turns a table keyed exactly 1..n into a list; item ids are still its 1-based keys
    raw = dict(enumerate(raw, 1)) if isinstance(raw, list) else raw
    book = {}
    for item_id, rec in raw.items():
        e = parse_book_record(rec) if isinstance(rec, str) else None
        if e and e.seen_at and isinstance(item_id, int):
            book[item_id] = e
    scan = (auction.get("scans") or {}).get(key) or {}

    recent = {}
    for p in _rows((auction.get("posts") or {}).get(key)):
        t = _ts(p.get("t"))
        if isinstance(p.get("id"), int) and t and now - t <= timedelta(hours=48):
            recent[p["id"]] = recent.get(p["id"], 0) + (p.get("q") or 0)

    # The ledger is per character; keep characters of this key's faction and ruleset ("CAMWOW EU4 Realm 5 PvE").
    ruleset, faction = key.split(" ", 1)[1].split("-")
    chars = money.get("chars") or {}
    mine = [c for c, info in chars.items() if info.get("faction") == faction and str(info.get("realm", "")).endswith(ruleset)]
    outcomes: dict[int, Outcome] = {}
    totals = Outcome()
    stamps, mail_n, mail_c = [], 0, 0
    for c in mine:
        for r in _rows((money.get("rec") or {}).get(c)):
            s = r.get("s")
            if isinstance(r.get("t"), (int, float)):
                stamps.append(r["t"])
            if s == "mail_in" and not (r.get("w") or r.get("n")):
                mail_n, mail_c = mail_n + 1, mail_c + (r.get("d") or 0)
            if not isinstance(s, str) or not s.startswith("ah_"):
                continue
            targets = [totals] + ([outcomes.setdefault(r["id"], Outcome())] if isinstance(r.get("id"), int) else [])
            for o in targets:
                _add(o, s, r)

    hist_raw = (auction.get("hist") or {}).get(key) or {}
    hist_raw = dict(enumerate(hist_raw, 1)) if isinstance(hist_raw, list) else hist_raw
    hist = {i: parse_hist(h) for i, h in hist_raw.items() if isinstance(i, int) and isinstance(h, str)}

    ladder_path = path.with_name("MarketLadder.lua")
    lad, ladder_error = {}, None
    if ladder_path.exists():
        try:
            lad = load_ladder(ladder_path, key)
        except InGameError as e:
            ladder_error = str(e)
    else:
        ladder_error = f"{ladder_path} not found: install addon/MarketLadder, run XE's full scan, then /reload"

    return InGameData(
        path=path,
        realm_key=key,
        file_mtime=datetime.fromtimestamp(path.stat().st_mtime, UTC),
        last_scan_at=_ts(scan.get("t")),
        last_scan_full=bool(scan.get("full")),
        last_scan_items=scan.get("n"),
        book=book,
        outcomes=outcomes,
        totals=totals,
        recent_posts=recent,
        ledger_from=_ts(min(stamps)) if stamps else None,
        ledger_to=_ts(max(stamps)) if stamps else None,
        gold_on_hand=sum(chars[c].get("money") or 0 for c in mine) if mine else None,
        gold_seen_at=_ts(max((chars[c].get("seen") or 0 for c in mine), default=0)),
        unlabeled_mail_in=(mail_n, mail_c),
        ladder_path=ladder_path if ladder_path.exists() else None,
        **lad,
        ladder_error=ladder_error,
        hist=hist,
    )


def _add(o: Outcome, s: str, r: dict):
    d, q, k, p = r.get("d") or 0, r.get("q") or 0, r.get("k") or 1, r.get("p") or 0
    if s == "ah_buy":
        o.bought_units += q
        o.bought_cost += -d
    elif s == "ah_sale":
        o.sales += k
        o.sold_units += q
        o.sold_gross += r.get("g") or (d - p + (r.get("c") or 0))
        o.sold_net += d - p
    elif s == "ah_fee":
        o.posts += k
        o.deposits_paid += -d
    elif s in ("ah_expired", "ah_cancel"):
        o.deposits_lost += p
        o.deposits_lost_records += 1 if "p" in r else 0
        if s == "ah_expired":
            o.expired += k
        else:
            o.cancelled += k


def annotate(
    o: Opportunity,
    data: InGameData | None,
    now: datetime,
    max_age_hours: float,
    bw_time: datetime | None,
    bw_error: str | None = None,
) -> Opportunity:
    """Label where an opportunity's data came from and enforce: only a fresh in-game ladder makes it executable.
    o.ladder_source is set by the allocator: "XE" when the buy plan came from the in-game ladder."""
    who = "in-game" if o.ladder_source == "XE" else "Blackwater"
    if o.ladder_source == "XE":
        o.sources = "XE ladder" if bw_error is None else "XE only"
    else:
        o.sources = "BW"
        if data is not None:
            _check_price(o, data, now, max_age_hours, bw_time)
    if data is not None:
        _check_own_results(o, data)
    if bw_error is not None:
        # history (demand, trend, volatility) comes from XE's own scan points: a floor, too thin to buy on
        _reject(o, "no_history", f"Blackwater unreachable ({bw_error}): no market history, XE scan points only")
    # Executable = buy plan and competing units from a fresh in-game ladder; Blackwater prices never make a BUY.
    if o.quantity and o.ladder_source != "XE" and "price_mismatch" not in o.rejections:
        at = f" from {o.ladder_at.astimezone():%H:%M}" if o.ladder_at else ""
        _reject(o, "unconfirmed", f"buy plan uses Blackwater's ladder{at}, not a fresh in-game ladder ({o.sources})")
    if o.quantity and o.competing_status != "CURRENT":
        _reject(o, "ladder_unverified", f"competing units UNKNOWN: {who} ladder from "
                f"{o.ladder_at.astimezone():%H:%M} is not current" if o.ladder_at else "competing units UNKNOWN")
    if o.unverified or o.sources.startswith("BW!=XE") or bw_error is not None:
        o.data_confidence = "LOW"
    elif o.sources in ("BW+XE ok", "XE ladder"):
        o.data_confidence = "HIGH"
    else:
        o.data_confidence = "MEDIUM"
    if (o.competing_status != "CURRENT" or not o.competing_complete) and o.data_confidence == "HIGH":
        o.data_confidence = "MEDIUM"
    # real player sales (Blackwater /shared) move confidence one step; they never override a LOW
    if o.real_sales_ok and o.data_confidence == "MEDIUM":
        o.data_confidence = "HIGH"
    elif o.real_sales_ok is False and o.data_confidence == "HIGH":
        o.data_confidence = "MEDIUM"
    if (o.real_sales or {}).get("available"):
        o.sources += " +SALES"
    return o


def _check_price(o: Opportunity, data: InGameData, now, max_age_hours, bw_time):
    e = data.book.get(o.item_id)
    if e is None:
        o.sources = "BW (no XE price)"
        return
    age_h = (now - e.seen_at).total_seconds() / 3600
    diff = (e.price - o.lowest_ask) / o.lowest_ask if o.lowest_ask else None
    newer = bw_time is None or e.seen_at > bw_time
    o.ingame = {
        "source": f"XE price book ({'scan' if e.source == 's' else e.source})",
        "lowest_buyout": e.price,
        "units": e.units,
        "seen_at": e.seen_at.isoformat(),
        "age_hours": round(age_h, 2),
        "newer_than_blackwater": newer,
        "blackwater_lowest": o.lowest_ask,
        "blackwater_at": bw_time.isoformat() if bw_time else None,
        "diff_vs_blackwater": round(diff, 4) if diff is not None else None,
    }
    if age_h > max_age_hours:
        o.sources = "BW (XE stale)"
        o.risks.append(f"in-game price is {age_h:.1f}h old, not used")
        return
    limit = o.max_buy_price or o.lowest_ask
    # XE keeps the lowest price and the item's total listed units, not a ladder: q is not "units at that price"
    seen = f"XE lowest {format_copper(e.price)} ({e.units} listed in total) at {e.seen_at.astimezone():%H:%M}"
    if newer and o.supply and abs(e.units - o.supply) > 0.1 * o.supply:
        o.competing_status = "UNKNOWN"
        o.risks.append(f"listed units changed since Blackwater ({o.supply} -> {e.units} in-game): ladder depth not current")
    bw = f"Blackwater {format_copper(o.lowest_ask)} at {bw_time.astimezone():%H:%M}" if bw_time and o.lowest_ask else "Blackwater"
    if limit and (e.units == 0 or e.price > limit):
        if newer:
            o.sources = "BW!=XE"
            o.competing_status = "UNKNOWN"
            _reject(o, "price_mismatch", f"in-game lowest is above max buy: {seen} vs {bw}" if e.units
                    else f"none listed in-game at {e.seen_at.astimezone():%H:%M}")
        else:
            o.sources = "BW!=XE (XE older)"
            o.risks.append(f"older in-game price disagrees: {seen} vs {bw}")
    else:
        o.sources = "BW+XE ok"
        o.reasons.append(f"in-game price confirms the buy: {seen}")


def _check_own_results(o: Opportunity, data: InGameData):
    oc = data.outcomes.get(o.item_id)
    posted = data.recent_posts.get(o.item_id, 0)
    if posted:
        o.risks.append(f"you posted {posted} units in the last 48h (your own listings compete)")
    if oc is None:
        return
    o.own_history = oc.to_dict()
    if not data.sales_tracked:
        o.own_history["sell_through"] = None  # 0 recorded sales is not evidence of 0 sales
        return
    st = oc.sell_through
    if st is not None and oc.outcomes >= OWN_MIN_OUTCOMES and st < o.est_fill_24h - 0.3:
        _reject(o, "own_results", f"your own sell-through {st:.0%} ({oc.outcomes} auctions) is far below the model's liquidity estimate")
    elif st is not None:
        o.reasons.append(f"your own sell-through {st:.0%} over {oc.outcomes} auctions")
    if oc.deposits_lost:
        o.risks.append(f"you lost {format_copper(oc.deposits_lost)} in deposits on unsold listings")


def _reject(o: Opportunity, category: str, message: str):
    o.rejections.append(category)
    o.risks.append(message)
    if o.decision is Decision.BUY:
        o.decision = Decision.WATCH
