"""Hangar stock from ESI asset lists."""

from __future__ import annotations

from typing import Any

from industrytool.stock.assets import hangar_stock, is_dockable
from industrytool.store import connect
from industrytool.store.location_store import LocationStore

STATION, STRUCTURE, SYSTEM = 60003760, 1035466617946, 30000142


def asset(
    item_id: int,
    location_id: int,
    type_id: int,
    quantity: int = 1,
    flag: str = "Hangar",
    singleton: bool = False,
) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "location_id": location_id,
        "location_flag": flag,
        "type_id": type_id,
        "quantity": quantity,
        "is_singleton": singleton,
    }


def test_items_count_where_their_outermost_container_sits() -> None:
    character = [
        asset(1, STATION, 34, 1000),
        asset(2, STATION, 17366, singleton=True),  # a container: itself not counted
        asset(3, 2, 34, 500),  # inside it
        asset(4, 3_000, 35, 7),  # in a container inside the container...
        asset(3_000, 2, 17366, singleton=True),
        asset(5, STRUCTURE, 587, singleton=True),  # an assembled ship
        asset(6, 5, 2048, 1, flag="LoSlot0"),  # fitted
        asset(7, 5, 2048, 3, flag="Cargo"),  # cargo: counted
        asset(8, SYSTEM, 34, 99),  # in space
        asset(9, 10, 34, 1),  # a loop: ignored
        asset(10, 9, 34, 1),
    ]
    corporation = [
        asset(20, STRUCTURE, 27, singleton=True, flag="OfficeFolder"),
        asset(21, 20, 34, 5, flag="CorpSAG1"),
    ]
    stock = hangar_stock([character, corporation])
    assert stock == {STATION: {34: 1500, 35: 7}, STRUCTURE: {2048: 3, 34: 5}}


def test_dockable_places() -> None:
    assert is_dockable(STATION) and is_dockable(STRUCTURE)
    assert not is_dockable(SYSTEM)


def test_location_store() -> None:
    store = LocationStore(connect(":memory:"), clock=lambda: 5.0)
    store.set_name(STATION, "Jita IV - Moon 4")
    store.set_name(STRUCTURE, "")
    assert store.names() == {STATION: ("Jita IV - Moon 4", 5.0), STRUCTURE: ("", 5.0)}
    store.set_sites({STATION: "Jita", STRUCTURE: ""})
    assert store.sites() == {STATION: "Jita"}
    store.set_sites({})
    assert store.sites() == {}
