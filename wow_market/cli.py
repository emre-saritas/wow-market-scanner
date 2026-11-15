"""CLI: python -m wow_market scan --capital 20 --risk balanced --hold-hours 24 --top 5"""

import asyncio
import json
from enum import StrEnum
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .analyzer import PROFILES, ScanConfig, Weights
from .client import BlackwaterClient
from .money import format_copper, gold_to_copper
from .scan import REALMS, resolve_market, run_scan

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
    deposit_rate: float = typer.Option(0.15, help="Deposit as share of vendor sell price (unverified)."),
    budget_share: float = typer.Option(0.70, help="Share of capital actively invested; rest is reserve."),
    max_item_share: float = typer.Option(0.15, help="Max share of capital per item."),
    max_age_hours: float = typer.Option(3.0, help="Older source data is marked unverified."),
    max_details: int = typer.Option(150, help="Max item detail requests per scan."),
    weights: str = typer.Option("0.35,0.25,0.20,0.15,0.05", help="liquidity,stability,profit,competition,downside"),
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
        ah_fee=ah_fee,
        deposit_rate=deposit_rate,
        hold_hours=hold_hours,
        max_age_hours=max_age_hours,
        profile=PROFILES[risk.value],
        weights=Weights(*w),
    )

    async def go():
        async with BlackwaterClient() as client:
            key = market or await resolve_market(client, region, faction, realm)
            return await run_scan(cfg, key, top=top, max_details=max_details, client=client)

    report = asyncio.run(go())
    if fmt in (Fmt.json, Fmt.both):
        output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    if fmt in (Fmt.table, Fmt.both):
        render(report, output if fmt is Fmt.both else None)


def render(report: dict, path: Path | None):
    src, st = report["source"], report["stats"]
    console.print(
        f"[bold]{report['market']['name']}[/] ({report['market']['key']})  scan {report['scan_timestamp']}\n"
        f"source auctions_at {src['auctions_at']}  age {src['data_age_hours']}h"
        + ("  [red]STALE[/]" if src["stale"] else "")
        + f"  | {st['candidates_listed']} listed, {st['candidates_detailed']} analysed"
    )
    rows = report["opportunities"] + report["watchlist"][: max(0, 5 - len(report["opportunities"]))]
    t = Table(show_lines=False)
    for col in ("Item", "Lowest", "Max buy", "Target", "Qty", "Cost", "Net profit", "ROI", "Fill 24h", "Competing", "Risk", "Decision"):
        t.add_column(col, justify="left" if col in ("Item", "Decision") else "right")
    for o in rows:
        color = {"BUY": "green", "WATCH": "yellow", "AVOID": "red"}[o["decision"]]
        t.add_row(
            o["name"] + (" [dim](unverified)[/]" if o["unverified"] else ""),
            _c(o["lowest_ask"]),
            _c(o["max_buy_price"]),
            _c(o["target_price"]),
            str(o["quantity"]),
            _c(o["cost"]),
            _c(o["net_profit"]),
            f"{o['roi']:.0%}",
            f"{o['est_fill_24h']:.0%} {o['liquidity']}",
            str(o["competing_below_target"]),
            f"{o['risk_score']} {o['risk_label']}",
            f"[{color}]{o['decision']}[/]",
        )
    console.print(t)
    for o in rows:
        console.print(f"[bold]{o['name']}[/] {o['url']}")
        for r in o["reasons"]:
            console.print(f"  [green]+[/] {r}")
        for r in o["risks"] + [f"missing: {m}" for m in o["missing"]]:
            console.print(f"  [red]-[/] {r}")
    console.print(
        f"Planned spend {_c(st['planned_spend_copper'])} | expected net {_c(st['expected_net_profit_copper'])}"
        + (f" | JSON: {path}" if path else "")
    )
    if not report["opportunities"]:
        console.print("[yellow]No item met all BUY criteria; showing the best WATCH candidates.[/]")


def _c(v) -> str:
    return "-" if v is None else format_copper(v)
