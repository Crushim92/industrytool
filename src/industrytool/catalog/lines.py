"""What a production line makes along the way: an item's components and reactions.

A line builds its T2 components (the "Construction Components" group) and
every reaction below them, and buys the rest: moon materials, fuel blocks,
minerals, planetary goods. T1 hulls and modules follow the usual build or
buy rules, so they aren't counted here.

With ``composites_only``, the line reacts only what its components use
directly (composites) and buys their inputs (intermediate materials): fewer
kinds of reaction and of moon material to buy, for some profit.

A line always buys its reactions' fuel blocks (and, with ``composites_only``,
the intermediate materials): built, they would be one more job each week
ahead of the reactions, which start only at the weekly reaction login.

Read from the static data only (recipes), so it's quick for every item.
"""

from __future__ import annotations

from industrytool.catalog.static import StaticData
from industrytool.engine.types import Activity

COMPONENT_GROUPS = frozenset({"Construction Components"})
FUEL_GROUPS = frozenset({"Fuel Block"})


class Intermediates:
    """Each item's line intermediates, worked out once per type."""

    def __init__(self, static: StaticData, *, composites_only: bool = False) -> None:
        self.static = static
        self.composites_only = composites_only
        self._below: dict[int, frozenset[int]] = {}
        self._bought: dict[int, frozenset[int]] = {}

    def made_for(self, type_id: int) -> frozenset[int]:
        """Components and reactions a line builds for ``type_id`` (not the item itself)."""
        return self._inputs_below(type_id)

    def bought_for(self, type_id: int) -> frozenset[int]:
        """Buildable inputs a line buys for ``type_id`` instead: fuel blocks, and
        intermediate materials with ``composites_only``."""
        self._inputs_below(type_id)
        return self._bought.get(type_id, frozenset())

    def is_intermediate(self, type_id: int) -> bool:
        producer = self.static.producers.get(type_id)
        if producer is None:
            return False
        info = self.static.types.get(type_id)
        return producer[1] == Activity.REACTION or (
            info is not None and info.group_name in COMPONENT_GROUPS
        )

    def is_reaction(self, type_id: int) -> bool:
        producer = self.static.producers.get(type_id)
        return producer is not None and producer[1] == Activity.REACTION

    def _inputs_below(self, type_id: int) -> frozenset[int]:
        known = self._below.get(type_id)
        if known is not None:
            return known
        self._below[type_id] = frozenset()  # a recipe loop, if any, ends here
        found: set[int] = set()
        bought: set[int] = set()
        producer = self.static.producers.get(type_id)
        if producer is not None:
            bp_id, activity = producer
            spec = self.static.blueprints[bp_id].activities[activity]
            below_reactions = not (self.composites_only and activity == Activity.REACTION)
            for material in spec.materials:
                m = material.type_id
                info = self.static.types.get(m)
                if info is not None and info.group_name in FUEL_GROUPS:
                    bought.add(m)
                elif self.is_intermediate(m):
                    if below_reactions:
                        found.add(m)
                        found |= self._inputs_below(m)
                        bought |= self._bought.get(m, frozenset())
                    else:
                        bought.add(m)
        result = frozenset(found)
        self._below[type_id] = result
        self._bought[type_id] = frozenset(bought)
        return result
