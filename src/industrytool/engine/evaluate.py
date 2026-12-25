"""Profit for building an item: costs (pooled when given), revenue after fees."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from industrytool.engine.build import BuildPlan, Decision, Flag, surplus_value
from industrytool.engine.constants import GameConstants
from industrytool.engine.formulas import broker_fee_rate, relist_fee_share, sales_tax_rate
from industrytool.engine.pooled import PooledCost
from industrytool.engine.types import Item


@dataclass(frozen=True)
class MarketSettings:
    accounting_level: int = 5
    broker_relations_level: int = 5
    faction_standing: Decimal = Decimal(0)
    corp_standing: Decimal = Decimal(0)
    sell_with_order: bool = True  # False = sell instantly into buy orders (no broker fee)
    # Times a sell order's price is expected to be lowered before it sells (keeping
    # up with undercutting); each pays part of the broker fee again.
    relists_per_sale: Decimal = Decimal(0)
    advanced_broker_relations_level: int = 5
    # Hauling the product to market: ISK per m3 plus a share of its value.
    shipping_per_m3: Decimal = Decimal(0)
    shipping_collateral_rate: Decimal = Decimal(0)
    # Hauling bought materials from market to the build site, ISK per m3.
    shipping_in_per_m3: Decimal = Decimal(0)
    # Flag a sell price above this multiple of CCP's average traded price: thin
    # or manipulated order books make absurd "profits" otherwise.
    max_price_to_average: Decimal = Decimal(3)


@dataclass(frozen=True)
class Evaluation:
    item: Item
    plan: BuildPlan
    quantity: int
    unit_sell_price: Decimal | None
    cost: Decimal | None
    revenue: Decimal | None  # gross
    sales_tax: Decimal | None
    broker_fee: Decimal | None
    shipping: Decimal | None
    profit: Decimal | None
    flags: tuple[Flag, ...]
    # The same build with shared inputs planned once; its cost is ``cost``.
    # None when pooling could not change the tree's cost.
    pooled: PooledCost | None = None

    @property
    def roi(self) -> Decimal | None:
        if self.profit is None or not self.cost:
            return None
        return self.profit / self.cost

    @property
    def excess(self) -> Decimal:
        """Value of what is made beyond the need (whole runs), already in ``cost``."""
        if self.pooled is not None:
            return self.pooled.leftover_value
        return surplus_value(self.plan)

    @property
    def seconds(self) -> Decimal:
        return self.plan.seconds

    @property
    def isk_per_hour(self) -> Decimal | None:
        if self.profit is None or not self.plan.seconds:
            return None
        return self.profit / (self.plan.seconds / 3600)

    @property
    def isk_per_m3(self) -> Decimal | None:
        volume = self.item.volume * self.quantity
        if self.profit is None or not volume:
            return None
        return self.profit / volume


def sale_costs(
    revenue: Decimal, volume: Decimal, market: MarketSettings, constants: GameConstants
) -> tuple[Decimal, Decimal, Decimal]:
    """Sales tax, broker fee and shipping for selling goods worth ``revenue``.

    The broker fee includes the expected relists (``market.relists_per_sale``).
    """
    m = constants.market
    tax = revenue * sales_tax_rate(market.accounting_level, m)
    rate = broker_fee_rate(
        market.broker_relations_level, market.faction_standing, market.corp_standing, m
    )
    relists = market.relists_per_sale * relist_fee_share(market.advanced_broker_relations_level, m)
    broker = revenue * rate * (1 + relists) if market.sell_with_order else Decimal(0)
    shipping = volume * market.shipping_per_m3 + revenue * market.shipping_collateral_rate
    return tax, broker, shipping


def bought_volume(plan: BuildPlan) -> Decimal:
    """m3 of everything bought for this plan, down the whole build tree."""
    total = Decimal(0)
    for node in plan.inputs:
        if node.decision == Decision.BUILD and node.plan is not None:
            total += bought_volume(node.plan)
        else:
            total += node.item.volume * node.quantity
    return total


def evaluate(
    plan: BuildPlan,
    item: Item,
    unit_sell_price: Decimal | None,
    market: MarketSettings,
    constants: GameConstants,
    average_price: Decimal | None = None,
    pooled: PooledCost | None = None,
) -> Evaluation:
    flags = list(plan.flags)
    quantity = plan.units_produced
    for node in plan.inputs:
        flags.extend(f for f in node.flags if f not in flags)
    cost = plan.cost
    volume_in = bought_volume(plan)
    if pooled is not None:
        # The pooled build replaces the tree's per-branch costing.
        cost, volume_in = pooled.cost, pooled.bought_volume
        flags = [f for f in flags if f not in (Flag.INCOMPLETE, Flag.NO_BUY_PRICE)]
        if cost is None:
            flags.append(Flag.INCOMPLETE)
    if unit_sell_price is None:
        flags.append(Flag.NO_SELL_PRICE)
        return Evaluation(
            item,
            plan,
            quantity,
            None,
            cost,
            None,
            None,
            None,
            None,
            None,
            tuple(dict.fromkeys(flags)),
            pooled,
        )

    if average_price and unit_sell_price > average_price * market.max_price_to_average:
        flags.append(Flag.PRICE_OUTLIER)
    revenue = unit_sell_price * quantity
    tax, broker, shipping = sale_costs(revenue, item.volume * quantity, market, constants)
    shipping += volume_in * market.shipping_in_per_m3
    profit = None if cost is None else revenue - tax - broker - shipping - cost
    return Evaluation(
        item,
        plan,
        quantity,
        unit_sell_price,
        cost,
        revenue,
        tax,
        broker,
        shipping,
        profit,
        tuple(dict.fromkeys(flags)),
        pooled,
    )
