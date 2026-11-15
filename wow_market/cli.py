"""CLI: python -m wow_market scan --capital 20 --risk balanced --hold-hours 24 --top 5"""

import asyncio
import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .analyzer import PROFILES, ScanConfig, Weights
from .client import BlackwaterClient, BlackwaterError
from .ingame import DEFAULT_WOW_DIR, InGameError, find_xe_file, load_xe, realm_key
from .money import format_copper, gold_to_copper
from . import history
from .scan import REALMS, fetch_details, resolve_market, run_scan, source_time_of

app = typer.Typer(add_completion=False, help="WoW Forever auction house opportunity scanner (Blackwater data).")
console = Console()


@app.callback()
def main():
    """Keeps `scan` as an explicit subcommand."""


class Risk(StrEnum):
    conservative = "conservative"
    balanced = "balanced"
    aggressive = "aggressive"


class Fmt(StrEnum):
    table = "table"
    json = "json"
    both = "both"


@app.command()
def scan(
    capital: float = typer.Option(20, help="Total capital in gold."),
    risk: Risk = typer.Option(Risk.balanced),
    hold_hours: int = typer.Option(24, min=1, max=48),
    top: int = typer.Option(5, min=1),
    region: str = typer.Option("eu"),
    faction: str = typer.Option("horde", help="alliance | horde | blackwater"),
    realm: str = typer.Option("normal", help=" | ".join(REALMS)),
    market: str | None = typer.Option(None, help="Explicit market key like eu/2/114 (skips lookup)."),
    min_roi: float = typer.Option(0.20),
    ah_fee: float = typer.Option(0.05),
    deposit_rate: float = typer.Option(0.20, help="Deposit per auction as share of vendor sell price x units."),
    deposit_min: int = typer.Option(100, help="Minimum deposit per auction in copper."),
    post_stack: int = typer.Option(20, min=1, help="Units per posted auction for stackable items."),
    budget_share: float = typer.Option(0.70, help="Share of capital actively invested; rest is reserve."),
    max_item_share: float = typer.Option(0.15, help="Max share of capital per item."),
    max_age_hours: float = typer.Option(3.0, help="Older source data is marked unverified."),
    max_details: int = typer.Option(800, help="Max item detail requests per scan."),
    item_pages: int = typer.Option(4, min=1, max=10, help="Pages of 200 items (by sold value) added to the deals list."),
    min_profit_silver: float = typer.Option(10, help="Minimum expected net profit per item, in silver."),
    ladder_max_age_hours: float = typer.Option(1.5, help="Older Blackwater ladders make competing units UNKNOWN."),
    weights: str = typer.Option("0.35,0.25,0.20,0.15,0.05", help="liquidity,stability,profit,competition,downside"),
    xe_file: Path | None = typer.Option(None, help="XE.lua SavedVariables (default: found under the Forever WTF folder)."),
    no_ingame: bool = typer.Option(False, "--no-ingame", help="Ignore in-game (XE) data."),
    ingame_max_age_hours: float = typer.Option(2.0, help="Older in-game prices are reported but not used."),
    output: Path = typer.Option(Path("opportunities.json")),
    fmt: Fmt = typer.Option(Fmt.both, "--format"),
):
    """Fetch fresh market data and recommend risk-adjusted flips."""
    w = [float(x) for x in weights.split(",")]
    if len(w) != 5 or any(x < 0 for x in w) or sum(w) == 0:
        raise typer.BadParameter("weights needs 5 non-negative numbers", param_hint="--weights")
    total = gold_to_copper(capital)
    budget = round(total * budget_share)
    cfg = ScanConfig(
        budget=budget,
        reserve=total - budget,
        max_per_item=round(total * max_item_share),
        min_roi=min_roi,
        min_profit=round(min_profit_silver * 100),
        ladder_max_age_hours=ladder_max_age_hours,
        ah_fee=ah_fee,
        deposit_rate=deposit_rate,
        deposit_min=deposit_min,
        post_stack=post_stack,
        hold_hours=hold_hours,
        max_age_hours=max_age_hours,
        profile=PROFILES[risk.value],
        weights=Weights(*w),
    )

    ingame, ingame_error = None, "disabled with --no-ingame"
    if not no_ingame:
        path = xe_file or find_xe_file()
        try:
            if path is None:
                raise InGameError(f"XE.lua not found under {DEFAULT_WOW_DIR}; pass --xe-file")
            ingame = load_xe(path, realm_key(region, realm, faction))
        except InGameError as e:
            ingame_error = str(e)
            console.print(f"[yellow]In-game data not used: {e}[/]")

    async def go():
        async with BlackwaterClient() as client:
            try:
                key = market or await resolve_market(client, region, faction, realm)
            except BlackwaterError as e:
                if not (ingame and ingame.ladders):
                    raise
                console.print(f"[yellow]Blackwater unreachable ({e}): in-game data only, no market history.[/]")
                key = None
            return await run_scan(
                cfg, key, top=top, max_details=max_details, item_pages=item_pages, client=client,
                ingame=ingame, ingame_error=ingame_error, ingame_max_age_hours=ingame_max_age_hours,
            )

    report = asyncio.run(go())
    if fmt in (Fmt.json, Fmt.both):
        output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    if fmt in (Fmt.table, Fmt.both):
        render(report, output if fmt is Fmt.both else None)


@app.command("export-history")
def export_history(
    region: str = typer.Option("eu"),
    faction: str = typer.Option("horde", help="alliance | horde | blackwater"),
    realm: str = typer.Option("normal", help=" | ".join(REALMS)),
    market: str | None = typer.Option(None, help="Explicit market key like eu/2/114 (skips lookup)."),
    # (no cap, no limit by default: the game picks with its own Max per item - every item with sales evidence ships)
    max_unit_gold: float | None = typer.Option(None, help="Only items whose lowest unit price is at or under this (gold). Default: all."),
    max_details: int | None = typer.Option(None, help="Max item detail requests. Default: every eligible item."),
    item_pages: int | None = typer.Option(None, min=1, help="Pages of 200 items by value. Default: all of them."),
    addon_dir: Path = typer.Option(DEFAULT_WOW_DIR / "Interface" / "AddOns" / "MarketLadder",
                                   help="The installed MarketLadder addon folder."),
):
    """Write Blackwater history into the in-game addon (History.lua); WoW reads it at the next login or /reload."""
    if not addon_dir.is_dir():
        raise typer.BadParameter(f"{addon_dir} not found: install addon/MarketLadder first", param_hint="--addon-dir")
    key = realm_key(region, realm, faction)

    async def go():
        async with BlackwaterClient() as client:
            m = market or await resolve_market(client, region, faction, realm)
            cap = gold_to_copper(max_unit_gold) if max_unit_gold is not None else None
            got = await fetch_details(client, m, cap, max_details, item_pages)
            return m, got

    now = datetime.now(UTC)
    m, (summary, _, _, _, details, errors) = asyncio.run(go())
    at = source_time_of(summary) or now
    path = addon_dir / "History.lua"
    history.write(path, history.render(details, key, m, at, now))
    console.print(f"History for {len(details)} items ({key}, Blackwater {at.astimezone():%d.%m %H:%M}) -> {path}"
                  + (f" [yellow]({len(errors)} detail errors)[/]" if errors else ""))
    console.print("[dim]WoW reads it at the next login or /reload.[/]")


def render(report: dict, path: Path | None):
    src, st = report["source"], report["stats"]
    f = st["funnel"]
    console.print(
        f"[bold]{report['market']['name']}[/] ({report['market']['key']})  scan {_t(report['scan_timestamp'])}\n"
        f"Blackwater snapshot {_t(src['auctions_at'])}  age {src['data_age_hours']}h"
        + ("  [red]STALE[/]" if src["stale"] else "")
        + f"  | {f['listed']} listed, {f['eligible']} eligible, {f['analysed']} analysed"
        + (f"\n[red]Blackwater unreachable: {src['blackwater_error']} - no market history, nothing can be BUY[/]"
           if src.get("blackwater_error") else "")
    )
    ig = report["ingame"]
    if ig.get("realm_key"):
        lad = ig["ladder"]
        console.print(
            f"in-game ladder (MarketLadder): {lad['items']} items, scan {_t(lad['scan_at'])} ({lad['age_hours']}h)"
            + (" [red]STALE - nothing can be BUY[/]" if lad["stale"] and lad["items"] else "")
            if lad["items"] else f"[yellow]in-game ladder not available: {lad['error']} - nothing can be BUY[/]"
        )
        own, scope = ig["own_results"], ig["own_results_scope"]
        st_own = f"{own['sell_through']:.0%}" if own["sell_through"] is not None else "unknown"
        mail_n, mail_c = ig["unlabeled_mail_in"]["records"], ig["unlabeled_mail_in"]["copper"]
        console.print(
            f"in-game XE {ig['realm_key']}: last full scan {_t(ig['last_scan_at'])} ({ig['scan_age_hours']}h"
            + (", [red]STALE - not used[/]" if ig["stale"] else "")
            + f"), newest price {_t(ig['newest_price_at'])}, file written {_t(ig['file_modified_at'])}"
            + f", {ig['items_in_book']} items | price checks {ig['price_checks']}\n"
            "  [dim]WoW writes XE.lua only on /reload, logout or exit: /reload after an in-game scan.[/]\n"
            f"gold on hand {_c(ig['gold_on_hand'])} at {_t(ig['gold_seen_at'])} | "
            f"AH history {_t(scope['ledger_from'])} - {_t(scope['ledger_to'])} (all purchases incl. materials, not capital): "
            f"{own['bought_units']} units bought for {_c(own['bought_cost'])}, {own['posts']} posts, "
            f"{own['expired']} expired, {own['cancelled']} cancelled, {ig['outcomes_unknown_posts']} posts without a known outcome\n"
            f"  sales: {own['sales']} recorded, sell-through {st_own}"
            + ("" if ig["sales_tracked"] else
               f" [yellow](XE recorded no AH sale; {mail_n} unlabeled mail payments, {_c(mail_c)}, may be sales)[/]")
            + f" | deposits lost >= {_c(own['deposits_lost'])} ({ig['deposits_lost_known_records']} of "
            f"{own['expired'] + own['cancelled']} expiries carried an amount)"
        )
    else:
        console.print(f"in-game data: not available ({ig.get('error')})")

    _table("Executable opportunities (confirmed by current data)", report["opportunities"])
    if not report["opportunities"]:
        console.print("[yellow]No executable BUY: nothing passed every rule on a fresh in-game ladder.[/]")
    _table("Theoretical opportunities (economics pass, data cannot confirm them now)", report["theoretical"])
    for o in report["opportunities"] + report["theoretical"]:
        console.print(f"[bold]{o['name']}[/] {o['url']}")
        for r in o["reasons"]:
            console.print(f"  [green]+[/] {r}")
        for r in o["risks"] + [f"missing: {m}" for m in o["missing"]]:
            console.print(f"  [red]-[/] {r}")

    console.print(
        f"[bold]Funnel[/]: {f['listed']} listed -> {f['dropped_unit_price_over_item_cap']} over the per-item price cap, "
        f"{f['dropped_no_sales_evidence']} without sales, {f['dropped_detail_limit']} over the detail limit, "
        f"{f['detail_errors']} fetch errors -> {f['analysed']} analysed -> {f['executable_buy']} executable BUY, "
        f"{f['theoretical']} theoretical, {f['watch']} WATCH, {f['avoid']} AVOID\n"
        f"  rejected by (any rule): {_counts(f['rejected_any'])}\n"
        f"  rejected by (first rule): {_counts(f['rejected_primary'])}\n"
        f"  no_plan because: {_counts(f.get('no_plan_reasons', {}))}\n"
        f"  {f.get('hard_blocked', 0)} hard-blocked, {f.get('soft_only', 0)} failed only soft risk factors (near misses)"
    )
    qf = report.get("quick_flip")
    if qf:
        pol = qf["policy"]
        console.print(
            f"[bold]QUICK FLIP[/] (alternative, not the default: ROI >= {pol['min_roi']:.0%}, liquidity "
            f"{pol['min_liquidity']}, no conservative loss): {len(qf['buy'])} BUY, spend {_c(qf['planned_spend_copper'])}, "
            f"expected net {_c(qf['expected_net_profit_copper'])}, conservative net {_c(qf['conservative_net_copper'])}"
        )
        _table("Quick flip opportunities", qf["buy"])
    console.print(
        f"Planned spend {_c(st['planned_spend_copper'])} | expected net {_c(st['expected_net_profit_copper'])}"
        + (f" | JSON: {path}" if path else "")
    )


def _table(title: str, rows: list[dict]):
    if not rows:
        return
    t = Table(title=title, title_justify="left", show_lines=False)
    cols = ("Item", "Lowest", "Max buy", "Target", "Qty", "Cost", "Net profit", "ROI", "Liquidity", "Competing",
            "Risk", "Source", "Conf", "Decision")
    for col in cols:
        t.add_column(col, justify="left" if col in ("Item", "Liquidity", "Source", "Conf", "Decision") else "right")
    for o in rows:
        color = {"BUY": "green", "WATCH": "yellow", "AVOID": "red"}[o["decision"]]
        competing = ("UNKNOWN" if o["competing_status"] != "CURRENT"
                     else str(o["competing_below_target"]) if o["competing_complete"] else f">={o['competing_below_target']}")
        t.add_row(
            o["name"] + (" [dim](unverified)[/]" if o["unverified"] else ""),
            _c(o["lowest_ask"]), _c(o["max_buy_price"]), _c(o["target_price"]), str(o["quantity"]), _c(o["cost"]),
            _c(o["net_profit"]), f"{o['roi']:.0%}", f"{o['liquidity']} {o['liquidity_coverage']:.1f}x", competing,
            f"{o['risk_score']} {o['risk_label']}", o["sources"], o["data_confidence"], f"[{color}]{o['decision']}[/]",
        )
    console.print(t)


def _counts(d: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in d.items()) or "-"


def _t(iso: str | None) -> str:
    """ISO UTC timestamp -> local wall-clock time, e.g. '15.11 13:36'."""
    return datetime.fromisoformat(iso).astimezone().strftime("%d.%m %H:%M") if iso else "-"


def _c(v) -> str:
    return "-" if v is None else format_copper(v)
