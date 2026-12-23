"""Command line entry point: ``industrytool <command>``."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from industrytool.catalog.catalog import Catalog
from industrytool.catalog.settings import Settings
from industrytool.catalog.static import StaticData
from industrytool.config import Config, load_config, load_game_constants
from industrytool.engine.build import Decision, Node
from industrytool.esi import EsiClient, HttpCache
from industrytool.market.data import MarketStore
from industrytool.sde import SdeSync
from industrytool.store import connect

DEFAULT_CONFIG = Path("config/config.yaml")


def _isk(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value:,.2f}"


def _duration(seconds: Decimal) -> str:
    s = int(seconds)
    days, rem = divmod(s, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    return (f"{days}d " if days else "") + f"{hours:02}:{minutes:02}:{secs:02}"


def _load_settings(path: Path | None) -> Settings:
    if path is None:
        return Settings()
    return Settings.model_validate_json(path.read_text(encoding="utf-8"))


def cmd_sde(cfg: Config, args: argparse.Namespace) -> int:
    sync = SdeSync(cfg)
    try:
        if args.action == "status":
            state = sync.load_state()
            live = state.live_release or "none"
            print(f"live release:  {live} (build {state.live_build_number})")
            print(f"last seen:     {state.seen_release or 'never checked'}")
            for entry in state.schema_changes[-5:]:
                print(f"schema change: {entry}")
            return 0
        if args.action == "check":
            result, _ = sync.check()
            print(f"latest {result.latest_release}, live {result.live_release or 'none'}")
            print("changed tables: " + (", ".join(result.changed_tables) or "none"))
            return 0
        result = sync.update(force=args.force)
        print(f"SDE live release: {result.live_release}")
        return 0
    finally:
        sync.close()


def _esi(cfg: Config) -> tuple[EsiClient, HttpCache]:
    cache = HttpCache(cfg.storage.database_path.with_name("http_cache.sqlite3"))
    return EsiClient(cfg.esi, cache), cache


def cmd_prices(cfg: Config, args: argparse.Namespace) -> int:
    settings = _load_settings(args.settings)
    esi, cache = _esi(cfg)
    store = MarketStore(connect(cfg.storage.database_path))
    try:
        report = store.refresh(esi, settings.market)
    finally:
        esi.close()
        cache.close()
    print(
        f"adjusted prices: {report.adjusted_prices}, systems with indices: "
        f"{report.cost_index_systems}, order book types: {report.order_types}"
    )
    return 0


def _print_node(node: Node, depth: int, max_depth: int) -> None:
    pad = "  " * depth
    cost = _isk(node.cost)
    tag = node.decision.value
    flags = f"  [{', '.join(node.flags)}]" if node.flags else ""
    print(f"{pad}{node.quantity:>12,} x {node.item.name:<45} {tag:<5} {cost:>20}{flags}")
    if node.decision == Decision.BUILD and node.plan and depth < max_depth:
        p = node.plan
        print(
            f"{pad}    {p.runs} runs, ME {p.me} TE {p.te}, {_duration(p.seconds)}, "
            f"job cost {_isk(p.job.total)}"
        )
        for child in p.inputs:
            _print_node(child, depth + 1, max_depth)


def cmd_cost(cfg: Config, args: argparse.Namespace) -> int:
    settings = _load_settings(args.settings)
    static = StaticData(cfg.storage.sde_dir / "sde.sqlite3")
    store = MarketStore(connect(cfg.storage.database_path))
    catalog = Catalog(static, settings, store.prices(settings.market), load_game_constants())
    type_id = static.type_id(args.item)
    if type_id is None:
        hits = static.search(args.item, 10)
        if len(hits) == 1:
            type_id = hits[0].item.type_id
        else:
            print("not found; did you mean: " + ", ".join(h.item.name for h in hits))
            return 1
    result = catalog.evaluate(type_id, args.runs)
    if result is None or result.evaluation is None:
        print(f"{args.item}: cannot be built")
        return 1
    ev = result.evaluation
    plan = ev.plan
    print(f"{result.info.item.name}: {plan.runs} runs -> {ev.quantity} units")
    print(f"blueprint: {plan.blueprint_description}, ME {plan.me} TE {plan.te}")
    print(f"facility:  {plan.facility}, job time {_duration(plan.seconds)}")
    if result.invention:
        inv = result.invention
        print(
            f"invention: {inv.decryptor.name}, chance {inv.chance:.2%}, "
            f"{inv.runs_per_success} runs/success, cost/run {_isk(inv.cost_per_run)}"
        )
    print()
    for child in plan.inputs:
        _print_node(child, 0, args.depth)
    print()
    print(f"materials+jobs cost: {_isk(ev.cost)}")
    print(
        f"  job cost (top):    {_isk(plan.job.total)}  (EIV {_isk(plan.job.eiv)}, "
        f"system {_isk(plan.job.system_cost)}, tax {_isk(plan.job.facility_tax)}, "
        f"SCC {_isk(plan.job.scc_surcharge)})"
    )
    print(f"  blueprint cost:    {_isk(plan.blueprint_cost)}")
    print(f"revenue:             {_isk(ev.revenue)}  (unit {_isk(ev.unit_sell_price)})")
    print(f"sales tax / broker:  {_isk(ev.sales_tax)} / {_isk(ev.broker_fee)}")
    print(f"profit:              {_isk(ev.profit)}")
    if ev.roi is not None:
        print(f"ROI:                 {ev.roi:.1%}")
    print(f"ISK/hour:            {_isk(ev.isk_per_hour)}")
    if result.alternatives:
        print("decryptors:")
        for d, profit in sorted(
            result.alternatives, key=lambda a: a[1] or Decimal("-1e30"), reverse=True
        ):
            print(f"  {d.name:<35} {_isk(profit)}")
    if ev.flags:
        print("flags: " + ", ".join(ev.flags))
    return 0


def cmd_serve(cfg: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from industrytool.web.app import create_app

    # Serving on a specific address (e.g. a LAN IP) means answering to that name too.
    hosts = [*args.allow_host]
    if args.host not in ("0.0.0.0", "::"):
        hosts.append(args.host)
    uvicorn.run(
        create_app(cfg, allowed_hosts=hosts), host=args.host, port=args.port, log_level="info"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="industrytool")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sde = sub.add_parser("sde", help="static data: check for or import a new release")
    sde.add_argument("action", choices=["status", "check", "update"])
    sde.add_argument("--force", action="store_true", help="rebuild even if nothing changed")

    prices = sub.add_parser("prices", help="refresh prices and cost indices from ESI")
    prices.add_argument("--settings", type=Path)

    cost = sub.add_parser("cost", help="cost and profit of building an item")
    cost.add_argument("item")
    cost.add_argument("--runs", type=int, default=1)
    cost.add_argument("--depth", type=int, default=1, help="tree levels to print")
    cost.add_argument("--settings", type=Path)

    serve = sub.add_parser("serve", help="run the web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--allow-host",
        action="append",
        default=[],
        metavar="NAME",
        help="also answer to this host name or IP (localhost always works); repeatable",
    )

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.Formatter.converter = time.gmtime
    if not args.config.exists():
        print(
            f"{args.config} not found: copy config/config.example.yaml there and set esi.contact",
            file=sys.stderr,
        )
        return 2
    cfg = load_config(args.config)
    handlers = {"sde": cmd_sde, "prices": cmd_prices, "cost": cmd_cost, "serve": cmd_serve}
    return handlers[args.command](cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
