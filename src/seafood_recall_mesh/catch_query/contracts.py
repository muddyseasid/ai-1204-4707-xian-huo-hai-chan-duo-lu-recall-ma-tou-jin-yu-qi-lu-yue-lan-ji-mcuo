"""M1 查询解析数据契约：买家请求、规格区间、地理坐标与归一化查询对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BuyerGeo:
    """买家收货地坐标与城市信息。"""

    lat: float
    lon: float
    city: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "lat": round(float(self.lat), 6),
            "lon": round(float(self.lon), 6),
            "city": self.city,
        }


@dataclass(frozen=True)
class WeightSpec:
    """单尾/单只克重规格约束区间（单位：克）。"""

    min_g: int | None = None
    max_g: int | None = None
    target_g: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_g": self.min_g,
            "max_g": self.max_g,
            "target_g": self.target_g,
        }

    def matches_weight(self, unit_weight_g: int) -> bool:
        if self.min_g is not None and unit_weight_g < self.min_g:
            return False
        if self.max_g is not None and unit_weight_g > self.max_g:
            return False
        return True


@dataclass(frozen=True)
class CatchQueryRequest:
    """原始买家鲜活海产检索请求。"""

    raw_query: str
    as_of: str | None = None
    buyer_lat: float | None = None
    buyer_lon: float | None = None
    buyer_city: str = ""
    max_delivery_km: float | None = None
    min_order_kg: float = 5.0
    wild_only: bool = False
    top_k: int = 10
    query_id: str = ""
    relevant_lot_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "as_of": self.as_of,
            "buyer_lat": self.buyer_lat,
            "buyer_lon": self.buyer_lon,
            "buyer_city": self.buyer_city,
            "max_delivery_km": self.max_delivery_km,
            "min_order_kg": self.min_order_kg,
            "wild_only": self.wild_only,
            "top_k": self.top_k,
            "query_id": self.query_id,
        }


@dataclass(frozen=True)
class NormalizedCatchQuery:
    """标准化后的海产检索与履约上下文，包含锁定履约时点与稳定查询指纹。"""

    query_id: str
    raw_query: str
    cleaned_query: str
    canonical_species: tuple[str, ...]
    alias_rewrites: tuple[tuple[str, str], ...]
    sea_zones: tuple[str, ...]
    grade_preferences: tuple[str, ...]
    tokens: tuple[str, ...]
    weight_spec: WeightSpec
    wild_only: bool
    min_order_kg: float
    buyer_geo: BuyerGeo
    max_delivery_km: float
    as_of_ts: str
    as_of_epoch: int
    ts_fallback_applied: bool
    top_k: int
    query_fingerprint: str
    attribute_intent_vector: tuple[float, ...]
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "cleaned_query": self.cleaned_query,
            "canonical_species": list(self.canonical_species),
            "alias_rewrites": [
                {"source": src, "canonical": dst} for src, dst in self.alias_rewrites
            ],
            "sea_zones": list(self.sea_zones),
            "grade_preferences": list(self.grade_preferences),
            "tokens": list(self.tokens),
            "weight_spec": self.weight_spec.to_dict(),
            "wild_only": self.wild_only,
            "min_order_kg": self.min_order_kg,
            "buyer_geo": self.buyer_geo.to_dict(),
            "max_delivery_km": self.max_delivery_km,
            "as_of_ts": self.as_of_ts,
            "as_of_epoch": self.as_of_epoch,
            "ts_fallback_applied": self.ts_fallback_applied,
            "top_k": self.top_k,
            "query_fingerprint": self.query_fingerprint,
            "attribute_intent_vector": [round(v, 4) for v in self.attribute_intent_vector],
            "warnings": list(self.warnings),
        }
