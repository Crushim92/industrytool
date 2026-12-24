"""Inventory paste parsing and stockpile storage."""

from __future__ import annotations

from pathlib import Path

import pytest

from industrytool.stock.parse import parse_quantity, parse_stock
from industrytool.store import connect
from industrytool.store.stock_store import StockStore

NAMES = {
    "tritanium": 34,
    "titanium carbide": 16672,
    "100mn afterburner i": 12066,
    "scorpion": 640,
    "widow blueprint": 22431,
    "sense x ray": 999,  # a name containing " x "
}


def resolve(name: str) -> int | None:
    return NAMES.get(name.strip().lower())


def test_quantities() -> None:
    assert parse_quantity("1,234,567") == 1234567
    assert parse_quantity("1.234.567") == 1234567
    assert parse_quantity("1 234 567") == 1234567
    assert parse_quantity("1\u00a0234\u00a0567") == 1234567
    assert parse_quantity("1'234") == 1234
    assert parse_quantity("12 m3") is None
    assert parse_quantity("") is None


def test_hangar_list_view_copy() -> None:
    text = (
        "Tritanium\t4,000,000\tMineral\t\t\t40,000 m3\t15,880,000.00 ISK\n"
        "Titanium Carbide\t12,500\tComposite\t\t\t125 m3\t1.00 ISK\n"
        "Scorpion\t\tBattleship\t\t\t50,000 m3\t200,000,000.00 ISK\n"  # unstacked: 1
        "Tritanium\t1,000\tMineral\t\t\t10 m3\t3.84 ISK\n"  # summed with the first line
    )
    parsed = parse_stock(text, resolve)
    assert parsed.quantities == {34: 4_001_000, 16672: 12_500, 640: 1}
    assert parsed.unknown == []


def test_simple_formats() -> None:
    text = "\n".join(
        [
            "Tritanium 100",
            "Tritanium x 20",
            "3 x Titanium Carbide",
            "100MN Afterburner I 2",
            "Scorpion",
            "Sense X Ray",
            "Titanium Carbide\t7",
            "",
            "   ",
            "Not An Item 5",
        ]
    )
    parsed = parse_stock(text, resolve)
    assert parsed.quantities == {34: 120, 16672: 10, 12066: 2, 640: 1, 999: 1}
    assert parsed.unknown == ["Not An Item 5"]


def test_blueprints_are_listed_not_stocked() -> None:
    parsed = parse_stock(
        "Widow Blueprint\t\tBlueprint\nTritanium 5", resolve, skip=lambda t: t == 22431
    )
    assert parsed.quantities == {34: 5}
    assert parsed.skipped == ["Widow Blueprint"]


def test_stock_store_replace_add_delete(tmp_path: Path) -> None:
    store = StockStore(connect(tmp_path / "app.sqlite3"), clock=lambda: 1000.0)
    store.save("Sotiyo", {34: 100, 16672: 5})
    store.save("Tatara", {34: 7})
    store.save("Sotiyo", {34: 50}, add=True)
    assert store.load("Sotiyo") == {34: 150, 16672: 5}
    store.save("Sotiyo", {640: 1})  # replace
    assert store.load_all() == {"Sotiyo": {640: 1}, "Tatara": {34: 7}}
    assert store.sites() == {"Sotiyo": 1000.0, "Tatara": 1000.0}
    store.delete("Tatara")
    assert store.load_all() == {"Sotiyo": {640: 1}}
    with pytest.raises(ValueError):
        store.save("  ", {34: 1})


def test_project_store(tmp_path: Path) -> None:
    from decimal import Decimal

    from industrytool.catalog.planning import ProjectItem
    from industrytool.store.project_store import ProjectStore

    clock = iter(range(100, 200))
    store = ProjectStore(connect(tmp_path / "app.sqlite3"), clock=lambda: float(next(clock)))
    assert store.current() is None
    first = store.create("Caldari logi")
    store.add(first, [(11985, 4), (11978, 2)])
    store.add(first, [(11985, 1)])  # same item again: units add up
    second = store.create("Other")
    current = store.current()
    assert current is not None and current.project_id == second.project_id
    loaded = store.get(first.project_id)
    assert loaded is not None
    assert loaded.items == [ProjectItem(11985, 5, "best"), ProjectItem(11978, 2, "best")]
    loaded.items[0] = ProjectItem(11985, 4, "Optimized Augmentation Decryptor")
    loaded.sites, loaded.build_all, loaded.confidence = ["Sotiyo"], True, Decimal("95")
    loaded.always_build = [16670, 11399]
    loaded.always_buy = [4051]
    store.save(loaded)  # saving makes it current again
    again = store.current()
    assert again is not None and again.project_id == first.project_id
    assert again.items[0].decryptor == "Optimized Augmentation Decryptor"
    assert (again.sites, again.build_all, again.confidence) == (["Sotiyo"], True, Decimal("95"))
    assert again.always_build == [16670, 11399]
    assert again.always_buy == [4051]
    assert [name for _, name, _ in store.list()] == ["Caldari logi", "Other"]
    store.delete(first.project_id)
    assert [name for _, name, _ in store.list()] == ["Other"]
