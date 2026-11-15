"""Pydantic models for the subset of Blackwater responses the scanner uses."""

from datetime import datetime
from typing import Annotated

from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field


def _to_copper(v):
    # The API sends prices as decimals like 599.0000; we keep int copper.
    return None if v is None else round(float(v))


Copper = Annotated[int, BeforeValidator(_to_copper)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Market(_Model):
    name: str
    region: str
    ruleset_id: int
    house_id: int
    captured_at: datetime | None = None
    auctions_at: datetime | None = None

    @property
    def key(self) -> str:
        return f"{self.region}/{self.ruleset_id}/{self.house_id}"


class ListEntry(_Model):
    """A row from /deals or /items list endpoints."""

    item_id: int = Field(validation_alias=AliasChoices("item_id", "id"))
    name: str | None = None  # (null on some rows deep in /items: 64 of 6455 on 2026-11-16)
    class_name: str | None = None
    units: int = 0
    minimum_ask_copper: Copper | None = None
    confirmed_24h: int | None = None
    possible_24h: int | None = None


class ItemInfo(_Model):
    id: int
    name: str
    quality: str | None = None
    class_name: str | None = None
    subclass_name: str | None = None
    stackable: bool | None = None
    sell_price: Copper | None = None  # vendor sell value


class Current(_Model):
    units: int = 0
    listings: int = 0
    confirmed_24h: int | None = None
    possible_24h: int | None = None
    removed_24h: int | None = None
    minimum_ask_copper: Copper | None = None
    median_ask_copper: Copper | None = None
    usual: dict[str, float | None] = Field(default_factory=dict)


class LadderLevel(_Model):
    price: Copper = Field(validation_alias=AliasChoices("unit_price_copper", "price"))
    units: int
    listings: int = 1


class SeriesPoint(_Model):
    captured_at: datetime
    units: int | None = None
    confirmed: int | None = None
    possible: int | None = None
    minimum_ask_copper: Copper | None = None
    new_units: int | None = None
    removed_units: int | None = None


class SharedSales(_Model):
    """/items/{id}/shared: real sale prices players share from their ledger addon (anonymous, min N sellers)."""

    available: bool = False
    days: int | None = None
    sales: int | None = None
    units: int | None = None
    sellers: int | None = None
    minimum_sellers: int | None = None
    last_at: datetime | None = None
    low_unit_copper: Copper | None = None
    median_unit_copper: Copper | None = None
    high_unit_copper: Copper | None = None


class ItemDetail(_Model):
    item: ItemInfo
    current: Current
    ladder: list[LadderLevel] = Field(default_factory=list)
    series: list[SeriesPoint] = Field(default_factory=list)
    captured_at: datetime | None = None
    # set from the in-game ladder only: price of the first level not saved (None = ladder complete), your own
    # listings (None = not tracked) and auctions whose seller was unreadable (counted in `ladder`)
    ladder_cut: int | None = None
    own_ladder: list[LadderLevel] | None = None
    own_unknown: int = 0
