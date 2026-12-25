"""Schema of the app database (market data and settings). Append-only list."""

from __future__ import annotations

from industrytool.store.db import Migration

APP_MIGRATIONS = (
    Migration(
        1,
        """
        CREATE TABLE fetch_log (
            dataset TEXT PRIMARY KEY, fetched_at REAL NOT NULL, rows INTEGER NOT NULL);
        CREATE TABLE adjusted_prices (
            type_id INTEGER PRIMARY KEY, adjusted_price TEXT, average_price TEXT);
        CREATE TABLE cost_indices (
            solar_system_id INTEGER NOT NULL, activity TEXT NOT NULL, cost_index TEXT NOT NULL,
            PRIMARY KEY (solar_system_id, activity)) WITHOUT ROWID;
        CREATE TABLE order_books (
            region_id INTEGER NOT NULL, location_id INTEGER NOT NULL, type_id INTEGER NOT NULL,
            best_sell TEXT, best_buy TEXT, sell_volume INTEGER NOT NULL,
            buy_volume INTEGER NOT NULL,
            PRIMARY KEY (region_id, location_id, type_id)) WITHOUT ROWID;
        """,
    ),
    Migration(
        2,
        """
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY CHECK (id = 1), json TEXT NOT NULL, updated_at REAL NOT NULL);
        """,
    ),
    Migration(
        3,
        """
        CREATE TABLE stockpiles (
            site TEXT PRIMARY KEY, updated_at REAL NOT NULL);
        CREATE TABLE stock_items (
            site TEXT NOT NULL REFERENCES stockpiles (site) ON DELETE CASCADE,
            type_id INTEGER NOT NULL, quantity INTEGER NOT NULL CHECK (quantity > 0),
            PRIMARY KEY (site, type_id)) WITHOUT ROWID;
        """,
    ),
    Migration(
        4,
        """
        CREATE TABLE projects (
            project_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
            options TEXT NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE project_items (
            project_id INTEGER NOT NULL REFERENCES projects (project_id) ON DELETE CASCADE,
            position INTEGER NOT NULL, type_id INTEGER NOT NULL,
            units INTEGER NOT NULL CHECK (units > 0), decryptor TEXT NOT NULL,
            PRIMARY KEY (project_id, type_id)) WITHOUT ROWID;
        """,
    ),
    Migration(
        5,
        """
        CREATE TABLE market_history (
            region_id INTEGER NOT NULL, type_id INTEGER NOT NULL,
            units_per_day TEXT NOT NULL, recent_units_per_day TEXT NOT NULL,
            average_price TEXT, days_traded INTEGER NOT NULL, fetched_at REAL NOT NULL,
            PRIMARY KEY (region_id, type_id)) WITHOUT ROWID;
        """,
    ),
    Migration(
        6,
        """
        CREATE TABLE sell_levels (
            region_id INTEGER NOT NULL, location_id INTEGER NOT NULL, type_id INTEGER NOT NULL,
            price TEXT NOT NULL, volume INTEGER NOT NULL, rank INTEGER NOT NULL,
            PRIMARY KEY (region_id, location_id, type_id, rank)) WITHOUT ROWID;
        """,
    ),
    Migration(
        7,
        """
        CREATE TABLE characters (
            character_id INTEGER PRIMARY KEY, name TEXT NOT NULL, owner TEXT NOT NULL,
            scopes TEXT NOT NULL, refresh_token TEXT NOT NULL,
            added_at REAL NOT NULL, updated_at REAL NOT NULL);
        """,
    ),
    Migration(
        8,
        """
        ALTER TABLE characters ADD COLUMN corporation_id INTEGER;
        ALTER TABLE characters ADD COLUMN corporation_name TEXT NOT NULL DEFAULT '';
        ALTER TABLE characters ADD COLUMN roles TEXT NOT NULL DEFAULT '';
        ALTER TABLE characters ADD COLUMN checked_at REAL;
        ALTER TABLE characters ADD COLUMN problem TEXT NOT NULL DEFAULT '';
        """,
    ),
    Migration(
        9,
        """
        CREATE TABLE snapshots (
            kind TEXT NOT NULL, owner_id INTEGER NOT NULL, dataset TEXT NOT NULL,
            json TEXT NOT NULL, rows INTEGER NOT NULL, fetched_at REAL,
            read_by INTEGER, problem TEXT NOT NULL,
            PRIMARY KEY (kind, owner_id, dataset)) WITHOUT ROWID;
        """,
    ),
    Migration(
        10,
        """
        CREATE TABLE location_names (
            location_id INTEGER PRIMARY KEY, name TEXT NOT NULL, fetched_at REAL NOT NULL);
        CREATE TABLE stock_locations (
            location_id INTEGER PRIMARY KEY, site TEXT NOT NULL);
        """,
    ),
    Migration(
        11,
        """
        CREATE TABLE wallet_transactions (
            character_id INTEGER NOT NULL, transaction_id INTEGER NOT NULL,
            date TEXT NOT NULL, type_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
            unit_price TEXT NOT NULL, is_buy INTEGER NOT NULL, location_id INTEGER NOT NULL,
            PRIMARY KEY (character_id, transaction_id)) WITHOUT ROWID;
        CREATE INDEX wallet_transactions_date ON wallet_transactions (date);
        CREATE TABLE wallet_journal (
            character_id INTEGER NOT NULL, entry_id INTEGER NOT NULL, date TEXT NOT NULL,
            ref_type TEXT NOT NULL, amount TEXT NOT NULL, description TEXT NOT NULL,
            PRIMARY KEY (character_id, entry_id)) WITHOUT ROWID;
        CREATE INDEX wallet_journal_date ON wallet_journal (date);
        """,
    ),
    # When EVE made the data, by its Last-Modified: assets are up to an hour old when read.
    Migration(12, "ALTER TABLE snapshots ADD COLUMN modified_at REAL"),
)
