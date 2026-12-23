"""Pydantic models for the SDE records this project reads.

Only the fields we use are declared; unknown fields are ignored so that CCP
adding a field does not break the import. Removing or retyping a field we use
fails validation, which stops the import with the old data still live.
Field names are as served by https://sde.evetech.net (checked 2026-12-16).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Record(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Localized(_Record):
    en: str


class TypeRecord(_Record):
    typeID: int
    groupID: int
    name: Localized
    published: bool
    portionSize: int = 1
    marketGroupID: int | None = None
    metaGroupID: int | None = None
    techLevel: int | None = None
    volume: float | None = None
    packagedVolume: float | None = None
    variationParentTypeID: int | None = None


class GroupRecord(_Record):
    groupID: int
    categoryID: int
    name: Localized
    published: bool


class CategoryRecord(_Record):
    categoryID: int
    name: Localized
    published: bool


class MarketGroupRecord(_Record):
    marketGroupID: int
    name: Localized
    parentGroupID: int | None = None


class MetaGroupRecord(_Record):
    metaGroupID: int
    name: Localized


class Quantity(_Record):
    typeID: int
    quantity: int


class Product(_Record):
    typeID: int
    quantity: int
    probability: float | None = None


class SkillReq(_Record):
    typeID: int
    level: int


class Activity(_Record):
    time: int = 0
    materials: list[Quantity] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)
    skills: list[SkillReq] = Field(default_factory=list)


class BlueprintRecord(_Record):
    blueprintTypeID: int
    maxProductionLimit: int
    activities: dict[str, Activity]


class DogmaValue(_Record):
    attributeID: int
    value: float


class TypeDogmaRecord(_Record):
    typeID: int
    dogmaAttributes: list[DogmaValue] = Field(default_factory=list)


class DogmaAttributeRecord(_Record):
    attributeID: int
    name: str
    defaultValue: float = 0.0


class ModifierRef(_Record):
    dogmaAttributeID: int
    filterID: int | None = None


class ActivityModifiers(_Record):
    material: list[ModifierRef] = Field(default_factory=list)
    time: list[ModifierRef] = Field(default_factory=list)
    cost: list[ModifierRef] = Field(default_factory=list)


class IndustryModifierSourceRecord(_Record):
    """Which dogma attributes of a structure or rig modify which activity.

    Every key other than ``typeID`` is an activity name, so the record is
    parsed by hand in the importer rather than with a fixed field list.
    """

    typeID: int


class TargetFilterRecord(_Record):
    targetFilterID: int
    name: str
    categoryIDs: list[int] = Field(default_factory=list)
    groupIDs: list[int] = Field(default_factory=list)


class SolarSystemRecord(_Record):
    solarSystemID: int
    regionID: int
    name: Localized
    securityStatus: float


class RegionRecord(_Record):
    regionID: int
    name: Localized


class NpcStationRecord(_Record):
    stationID: int
    solarSystemID: int
    typeID: int
