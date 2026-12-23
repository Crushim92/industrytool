"""Turn facility and skill settings into engine inputs, using SDE bonus data.

Structures carry their role bonus as a multiplier in the attribute that
``industryModifierSources`` names (e.g. Raitaru strEngMatBonus = 0.99). Rigs
carry a percentage (attributeEngRig*Bonus or RefRig*Bonus) that is scaled by
the rig's hiSec/lowSec/nullSecModifier for the system's security band, and
apply only to the groups and categories of the referenced target filter.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from industrytool.catalog.settings import FacilitySettings, ShipClass, SkillSettings
from industrytool.catalog.static import StaticData
from industrytool.engine.constants import GameConstants
from industrytool.engine.formulas import security_band
from industrytool.engine.types import (
    Activity,
    Bonus,
    Facility,
    Item,
    Kind,
    SecurityBand,
    SkillEffect,
    Skills,
)

# Where a rig keeps its bonus, in the order to look: the first non-zero value
# counts. Thukker rigs carry their own (larger) material bonus besides the
# ordinary one. Source: EveGuru decompile notes (EVEGURU_FINDINGS.md).
_RIG_VALUE_ATTRIBUTES = {
    Kind.MATERIAL: ("attributeThukkerEngRigMatBonus", "RefRigMatBonus", "attributeEngRigMatBonus"),
    Kind.TIME: ("RefRigTimeBonus", "attributeEngRigTimeBonus"),
    Kind.COST: ("attributeEngRigCostBonus",),
}
_SECURITY_ATTRIBUTES = {
    SecurityBand.HIGH: "hiSecModifier",
    SecurityBand.LOW: "lowSecModifier",
    SecurityBand.NULL: "nullSecModifier",
}


class SettingsError(ValueError):
    """A setting names something the SDE does not know, or is not allowed."""


@dataclass(frozen=True)
class ResolvedFacility:
    settings: FacilitySettings
    facility: Facility
    band: SecurityBand
    system_id: int
    notes: tuple[str, ...]  # e.g. rigs that do nothing in this security band


def resolve_facility(
    spec: FacilitySettings,
    static: StaticData,
    cost_indices: Mapping[int, Mapping[Activity, Decimal]],
    constants: GameConstants,
    *,
    alpha_clone: bool = False,
) -> ResolvedFacility:
    system = static.system(spec.system)
    if system is None:
        raise SettingsError(f"facility {spec.name!r}: unknown system {spec.system!r}")
    band = security_band(system.security, constants)
    _check_hulls(spec, band, constants)
    bonuses: list[Bonus] = []
    notes: list[str] = []

    if spec.structure is not None:
        structure_id = static.type_id(spec.structure)
        if structure_id is None:
            raise SettingsError(f"facility {spec.name!r}: unknown structure {spec.structure!r}")
        for ref in static.modifiers.get(structure_id, []):
            value = static.dogma.get(structure_id, {}).get(ref.attribute_id)
            if value is None or value == 1:
                continue
            groups, categories = _filter(static, ref.filter_id)
            bonuses.append(Bonus(ref.activity, ref.kind, value, spec.structure, groups, categories))

    for rig in spec.rigs:
        rig_id = static.type_id(rig)
        if rig_id is None:
            raise SettingsError(f"facility {spec.name!r}: unknown rig {rig!r}")
        security_multiplier = static.attribute(rig_id, _SECURITY_ATTRIBUTES[band])
        if security_multiplier is None:
            notes.append(f"{rig} has no effect in {band.value} sec")
            continue
        for ref in static.modifiers.get(rig_id, []):
            percent = next(
                (
                    v
                    for name in _RIG_VALUE_ATTRIBUTES[ref.kind]
                    if (v := static.attribute(rig_id, name))  # first non-zero
                ),
                None,
            )
            if not percent:
                continue
            groups, categories = _filter(static, ref.filter_id)
            multiplier = 1 + percent / 100 * security_multiplier
            bonuses.append(Bonus(ref.activity, ref.kind, multiplier, rig, groups, categories))

    tax = spec.tax if spec.tax is not None else constants.job_cost.npc_facility_tax
    facility = Facility(
        name=spec.name,
        bonuses=tuple(bonuses),
        facility_tax=tax,
        cost_indices=_cost_indices(cost_indices.get(system.system_id, {}), constants),
        alpha_clone=alpha_clone,
    )
    return ResolvedFacility(spec, facility, band, system.system_id, tuple(notes))


def _cost_indices(
    listed: Mapping[Activity, Decimal], constants: GameConstants
) -> dict[Activity, Decimal]:
    """The system's indices; any ESI doesn't list get the default (0.14%)."""
    default = constants.job_cost.default_cost_index
    return {a: listed.get(a, default) for a in Activity}


def _check_hulls(spec: FacilitySettings, band: SecurityBand, constants: GameConstants) -> None:
    """Refuse hull classes the structure can't build (Capital/Supercapital Shipyard rules)."""
    rules = constants.ship_classes
    kind = spec.structure.split()[-1] if spec.structure else None
    capital = ShipClass.CAPITAL in spec.ship_classes
    if capital and kind is not None and kind not in rules.capital_structures:
        allowed = ", ".join(rules.capital_structures)
        raise SettingsError(
            f"facility {spec.name!r}: a {spec.structure} can't fit a Capital Shipyard; "
            f"capitals need one of {allowed}"
        )
    if ShipClass.SUPERCAPITAL in spec.ship_classes:
        if kind not in rules.supercapital_structures:
            raise SettingsError(
                f"facility {spec.name!r}: supercapitals need a "
                f"{' or '.join(rules.supercapital_structures)} with a Supercapital Shipyard"
            )
        if band != SecurityBand.NULL:
            raise SettingsError(
                f"facility {spec.name!r}: supercapitals can only be built in sovereign null sec"
            )


def _filter(static: StaticData, filter_id: int | None) -> tuple[frozenset[int], frozenset[int]]:
    if filter_id is None:
        return frozenset(), frozenset()
    groups_cats = static.filters.get(filter_id)
    if groups_cats is None:
        # An unknown filter must not silently widen a rig to every item.
        return frozenset({-1}), frozenset()
    return groups_cats


def ship_class(item: Item, static: StaticData, constants: GameConstants) -> ShipClass:
    name = static.group_names.get(item.group_id, "")
    if name in constants.ship_classes.supercapital_groups:
        return ShipClass.SUPERCAPITAL
    if name in constants.ship_classes.capital_groups:
        return ShipClass.CAPITAL
    return ShipClass.STANDARD


def facility_allows(
    resolved: ResolvedFacility,
    activity: Activity,
    item: Item,
    static: StaticData,
    constants: GameConstants,
) -> bool:
    if activity not in resolved.settings.activities:
        return False
    rules = constants.facility_rules
    if activity == Activity.REACTION:
        if rules.reactions_need_structure and resolved.settings.structure is None:
            return False
        if not rules.reactions_allowed_in_highsec and resolved.band == SecurityBand.HIGH:
            return False
    hull = ship_class(item, static, constants)
    if hull not in resolved.settings.ship_classes and hull != ShipClass.STANDARD:
        return False
    if hull != ShipClass.STANDARD and resolved.band == SecurityBand.HIGH:
        group = static.group_names.get(item.group_id, "")
        if group not in constants.ship_classes.highsec_capital_groups:
            return False
    return True


def resolve_skills(
    settings: SkillSettings, static: StaticData, constants: GameConstants
) -> tuple[Skills, frozenset[int]]:
    """Return skill levels and time effects, and the encryption skill ids."""
    skill_ids = [t.item.type_id for t in static.types.values() if t.item.category_id == 16]
    levels = dict.fromkeys(skill_ids, settings.default_level)
    for name, level in settings.levels.items():
        skill_id = static.type_id(name)
        if skill_id is None:
            raise SettingsError(f"unknown skill {name!r}")
        levels[skill_id] = level

    effects: dict[int, SkillEffect] = {}
    for attr_name, rule in constants.skills.time_effects.items():
        attr_id = static.attribute_ids.get(attr_name)
        if attr_id is None:
            raise SettingsError(f"SDE has no attribute {attr_name!r} (game.yaml skills)")
        for skill_id in skill_ids:
            value = static.dogma.get(skill_id, {}).get(attr_id)
            if value:
                effects[skill_id] = SkillEffect(
                    time_reduction_per_level=-value / 100,
                    activities=frozenset(Activity(a) for a in rule.activities),
                    only_if_required=rule.only_if_required,
                )
    encryption = frozenset(
        s
        for s in skill_ids
        if static.types[s].item.name.endswith(constants.skills.encryption_skill_suffix)
    )
    skills = Skills(levels, effects, dict(settings.implant_time_multipliers))
    return skills, encryption
