"""Market data refresh and price selection, against a fake ESI."""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import httpx

from industrytool.catalog.settings import MarketSettingsModel, PriceSide
from industrytool.config import EsiConfig
from industrytool.engine.types import Activity
from industrytool.esi import EsiClient, HttpCache
from industrytool.market.data import (
    REGION_WIDE,
    SELL_LEVELS_KEPT,
    MarketStore,
    sell_levels,
    summarize_orders,
)
from industrytool.store import connect

JITA_44 = 60003760
OTHER_STATION = 60000001


def order(
    type_id: int, price: float, volume: int, buy: bool, location: int = JITA_44
) -> dict[str, Any]:
    return {
        "type_id": type_id,
        "price": price,
        "volume_remain": volume,
        "is_buy_order": buy,
        "location_id": location,
    }


ORDERS = [
    order(34, 4.0, 1000, False),
    order(34, 3.9, 500, False, OTHER_STATION),  # cheaper, but not at the hub
    order(34, 4.5, 100, False),
    order(34, 3.5, 2000, True),
    order(34, 3.7, 10, True, OTHER_STATION),
    order(35, 12.0, 10, False),
]


def test_summarize_orders_by_station_and_region() -> None:
    books = summarize_orders(ORDERS, JITA_44)
    jita = books[(JITA_44, 34)]
    assert (jita.best_sell, jita.best_buy) == (D("4.0"), D("3.5"))
    assert (jita.sell_volume, jita.buy_volume) == (1100, 2000)
    region = books[(REGION_WIDE, 34)]
    assert (region.best_sell, region.best_buy) == (D("3.9"), D("3.7"))
    assert books[(JITA_44, 35)].best_buy is None


def fake_esi(request: httpx.Request) -> httpx.Response:
    headers = {"Expires": "Wed, 01 Jan 2099 00:00:00 GMT"}
    path = request.url.path
    if path == "/markets/prices/":
        return httpx.Response(
            200,
            json=[
                {"type_id": 34, "adjusted_price": 3.1, "average_price": 3.9},
                {"type_id": 35, "adjusted_price": 11.5},
            ],
            headers=headers,
        )
    if path == "/industry/systems/":
        return httpx.Response(
            200,
            json=[
                {
                    "solar_system_id": 30000142,
                    "cost_indices": [
                        {"activity": "manufacturing", "cost_index": 0.1684},
                        {"activity": "researching_time_efficiency", "cost_index": 0.0014},
                        {"activity": "teleporting", "cost_index": 0.5},
                    ],
                }
            ],
            headers=headers,
        )
    if path == "/markets/10000002/orders/":
        return httpx.Response(200, json=ORDERS, headers={**headers, "X-Pages": "1"})
    return httpx.Response(404)


def test_refresh_and_read_prices() -> None:
    cache = HttpCache(":memory:")
    esi = EsiClient(
        EsiConfig(contact="test@example.com"), cache, transport=httpx.MockTransport(fake_esi)
    )
    store = MarketStore(connect(":memory:"), clock=lambda: 1000.0)
    market = MarketSettingsModel()
    report = store.refresh(esi, market)
    assert report.adjusted_prices == 2
    assert report.unknown_activities == ("teleporting",)

    prices = store.prices(market)
    assert prices.adjusted == {34: D("3.1"), 35: D("11.5")}
    assert prices.average == {34: D("3.9")}
    assert prices.cost_indices[30000142][Activity.MANUFACTURING] == D("0.1684")
    assert prices.cost_indices[30000142][Activity.RESEARCH_TIME] == D("0.0014")
    assert prices.buy[34] == D("4.0")  # inputs bought from the lowest Jita 4-4 sell order
    assert prices.sell[34] == D("4.0")
    assert prices.as_of == 1000.0

    buy_side = MarketSettingsModel(input_price=PriceSide.BUY, output_price=PriceSide.BUY)
    prices = store.prices(buy_side)
    assert prices.buy[34] == D("3.5") and 35 not in prices.buy

    region = MarketSettingsModel(station_id=None)
    assert store.prices(region).buy[34] == D("3.9")

    # Sell levels: cheapest first, buy orders left out, per location.
    assert store.sell_levels(market, [34, 35, 99]) == {
        34: ((D("4.0"), 1000), (D("4.5"), 100)),
        35: ((D("12.0"), 10),),
    }
    assert store.sell_levels(region, [34])[34][0] == (D("3.9"), 500)
    esi.close()
    cache.close()


def test_sell_levels_sum_orders_at_one_price_and_keep_the_cheapest() -> None:
    orders = [
        order(34, 5.0, 10, False),
        order(34, 4.0, 1, False),
        order(34, 4.0, 2, False),  # same price: one level of 3
        order(34, 1.0, 99, True),  # a buy order: not on sale
    ]
    assert sell_levels(orders, JITA_44)[(JITA_44, 34)] == [(D("4.0"), 3), (D("5.0"), 10)]
    many = [order(34, float(p), 1, False) for p in range(SELL_LEVELS_KEPT + 5, 0, -1)]
    kept = sell_levels(many, JITA_44)[(JITA_44, 34)]
    assert len(kept) == SELL_LEVELS_KEPT and kept[0][0] == 1
