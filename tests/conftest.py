from datetime import UTC, datetime, timedelta

from wow_market.models import ItemDetail

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
MARKET_URL = "https://blackwater.exchange/m/eu/2/114"


def make_detail(
    item_id=1,
    ladder=((500, 20, 4), (1000, 50, 10)),
    conf=300,
    poss=0,
    vendor=100,
    history=None,
    usual=1000,
    class_name="Trade Goods",
    subclass="Cloth",
    captured_at=NOW,
    new24=300,
    removed24=600,
) -> ItemDetail:
    """A healthy liquid item by default: 72h flat at 1000c, supply shrinking (removals exceed new listings).
    history: hourly minimum asks, oldest first, ending at captured_at."""
    history = [1000] * 72 if history is None else history
    end = captured_at or NOW
    series = [
        {"captured_at": (end - timedelta(hours=len(history) - 1 - i)).isoformat(), "minimum_ask_copper": p,
         "confirmed": conf // 24, "possible": poss // 24, "units": 100,
         "new_units": new24 // 24, "removed_units": removed24 // 24}
        for i, p in enumerate(history)
    ]
    return ItemDetail.model_validate(
        {
            "item": {"id": item_id, "name": f"Item {item_id}", "class_name": class_name, "subclass_name": subclass,
                     "sell_price": vendor, "stackable": True},
            "current": {"units": sum(u for _, u, _ in ladder), "listings": sum(n for *_, n in ladder),
                        "confirmed_24h": conf, "possible_24h": poss,
                        "minimum_ask_copper": ladder[0][0] if ladder else None,
                        "usual": {"3": usual} if usual else {}},
            "ladder": [{"unit_price_copper": p, "units": u, "listings": n} for p, u, n in ladder],
            "series": series,
            "captured_at": captured_at.isoformat() if captured_at else None,
        }
    )
