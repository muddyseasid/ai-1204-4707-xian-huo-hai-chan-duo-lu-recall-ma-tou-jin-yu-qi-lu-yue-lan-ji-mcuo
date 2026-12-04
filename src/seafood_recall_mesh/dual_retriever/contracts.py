"""M2 双路召回契约：鲜活海产货批实体、单路召回候选与双路召回聚合包。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SeafoodLot:
    """码头在售鲜活海产货批元数据。"""

    lot_id: str
    species_canonical: str
    aliases: tuple[str, ...]
    sea_zone: str
    harbor_name: str
    origin_type: str
    gear_type: str
    unit_weight_g: int
    min_order_kg: float
    unit_price_cny: float
    grade_tags: tuple[str, ...]
    lat: float
    lon: float
    max_delivery_km: float
    endurance_hours: float
    min_oxygen_mg_l: float
    tank_id: str
    attr_vector: tuple[float, ...]

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SeafoodLot:
        return cls(
            lot_id=str(raw["lot_id"]),
            species_canonical=str(raw["species_canonical"]),
            aliases=tuple(str(a) for a in raw.get("aliases", ())),
            sea_zone=str(raw["sea_zone"]),
            harbor_name=str(raw["harbor_name"]),
            origin_type=str(raw["origin_type"]),
            gear_type=str(raw["gear_type"]),
            unit_weight_g=int(raw["unit_weight_g"]),
            min_order_kg=float(raw.get("min_order_kg", 5.0)),
            unit_price_cny=float(raw.get("unit_price_cny", 100.0)),
            grade_tags=tuple(str(t) for t in raw.get("grade_tags", ())),
            lat=float(raw["lat"]),
            lon=float(raw["lon"]),
            max_delivery_km=float(raw.get("max_delivery_km", 500.0)),
            endurance_hours=float(raw.get("endurance_hours", 18.0)),
            min_oxygen_mg_l=float(raw.get("min_oxygen_mg_l", 5.5)),
            tank_id=str(raw["tank_id"]),
            attr_vector=tuple(float(v) for v in raw.get("attr_vector", (0.5,) * 8)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "species_canonical": self.species_canonical,
            "aliases": list(self.aliases),
            "sea_zone": self.sea_zone,
            "harbor_name": self.harbor_name,
            "origin_type": self.origin_type,
            "gear_type": self.gear_type,
            "unit_weight_g": self.unit_weight_g,
            "min_order_kg": self.min_order_kg,
            "unit_price_cny": self.unit_price_cny,
            "grade_tags": list(self.grade_tags),
            "lat": self.lat,
            "lon": self.lon,
            "max_delivery_km": self.max_delivery_km,
            "endurance_hours": self.endurance_hours,
            "min_oxygen_mg_l": self.min_oxygen_mg_l,
            "tank_id": self.tank_id,
        }


@dataclass(frozen=True)
class RecallCandidate:
    """单路召回候选记录（保留原始异构尺度分数与召回通道标识）。"""

    lot_id: str
    channel: str
    raw_score: float
    rank: int
    matched_terms: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "channel": self.channel,
            "raw_score": round(float(self.raw_score), 6),
            "rank": self.rank,
            "matched_terms": list(self.matched_terms),
        }


@dataclass(frozen=True)
class DualRecallBundle:
    """词法 BM25F 与属性向量双路召回结果集合。"""

    query_id: str
    lexical_hits: tuple[RecallCandidate, ...]
    vector_hits: tuple[RecallCandidate, ...]
    union_lot_ids: tuple[str, ...]
    catalog_size: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "lexical_count": len(self.lexical_hits),
            "vector_count": len(self.vector_hits),
            "union_count": len(self.union_lot_ids),
            "catalog_size": self.catalog_size,
            "lexical_hits": [c.to_dict() for c in self.lexical_hits],
            "vector_hits": [c.to_dict() for c in self.vector_hits],
        }
