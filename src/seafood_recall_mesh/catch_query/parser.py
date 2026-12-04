"""海产品种俗名归一化、规格区间解析、意图向量构造与履约时点锁定核心算法。"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from seafood_recall_mesh.catch_query.contracts import (
    BuyerGeo,
    CatchQueryRequest,
    NormalizedCatchQuery,
    WeightSpec,
)
from seafood_recall_mesh.core.harbor_store import epoch_to_iso, iso_to_epoch

RANGE_WEIGHT_RE = re.compile(r"(\d{1,5})\s*[-~至到]\s*(\d{1,5})\s*(g|克|斤|kg|公斤)", re.I)
SINGLE_WEIGHT_RE = re.compile(r"(\d{1,5}(?:\.\d+)?)\s*(g|克|斤|kg|公斤)", re.I)
RADIUS_RE = re.compile(r"(\d{2,4}(?:\.\d+)?)\s*(km|公里)", re.I)
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fa5]+")
ASCII_TOKEN_RE = re.compile(r"[a-z0-9_]+", re.I)

GRADE_KEYWORDS = (
    "活鲜",
    "野生",
    "野捕",
    "海捕",
    "特级",
    "满膏",
    "深水网箱",
    "持证养殖",
    "宴席级",
    "刺身级",
    "冰鲜活捕",
    "耐长途",
)

WILD_ONLY_MARKERS = ("只要野捕", "只要海捕", "纯野生", "仅野捕", "野捕优先")

ZONE_HARMONIC = {
    "东海": 0.90,
    "闽东近海": 0.84,
    "黄渤海": 0.52,
    "南海": 0.32,
}


def _unit_to_grams(val: float, unit: str) -> int:
    u = unit.lower()
    if u in {"kg", "公斤"}:
        return int(round(val * 1000.0))
    if u == "斤":
        return int(round(val * 500.0))
    return int(round(val))


def tokenize_seafood_text(text: str) -> tuple[str, ...]:
    """针对中英文混合海产文本提取词项（保留完整词、CJK二元组与ASCII词干）。"""
    cleaned = text.strip().lower()
    if not cleaned:
        return ()
    tokens: list[str] = []
    seen: set[str] = set()
    for seg in ASCII_TOKEN_RE.findall(cleaned):
        if seg not in seen:
            seen.add(seg)
            tokens.append(seg)
    for run in CJK_RUN_RE.findall(cleaned):
        if run not in seen:
            seen.add(run)
            tokens.append(run)
        if len(run) >= 2:
            for idx in range(len(run) - 1):
                bg = run[idx : idx + 2]
                if bg not in seen:
                    seen.add(bg)
                    tokens.append(bg)
        if len(run) >= 3:
            for idx in range(len(run) - 2):
                tg = run[idx : idx + 3]
                if tg not in seen:
                    seen.add(tg)
                    tokens.append(tg)
    return tuple(tokens)


class CatchQueryParser:
    """负责俗名映射、海域识别、规格抽取、履约时点锁定和冷链属性意图向量生成。"""

    def __init__(self, policy_config: dict[str, Any]) -> None:
        self.policy_config = policy_config
        self.species_aliases: dict[str, str] = dict(policy_config.get("species_aliases", {}))
        self.sea_zone_aliases: dict[str, str] = dict(policy_config.get("sea_zone_aliases", {}))
        self.default_as_of_iso: str = str(
            policy_config.get("default_as_of_iso", "2026-06-15T08:00:00Z")
        )
        geo = policy_config.get("default_buyer_geo", {})
        self.default_geo = BuyerGeo(
            lat=float(geo.get("lat", 30.2741)),
            lon=float(geo.get("lon", 120.1551)),
            city=str(geo.get("city", "杭州")),
        )
        self.default_max_delivery_km = float(policy_config.get("default_max_delivery_km", 650.0))
        self._canonical_species_set = sorted(set(self.species_aliases.values()))
        self._canonical_zones_set = sorted(
            set(self.sea_zone_aliases.values()) | {"东海", "黄渤海", "南海", "闽东近海"}
        )

    def _extract_weight_spec(self, text: str) -> WeightSpec:
        m_range = RANGE_WEIGHT_RE.search(text)
        if m_range:
            low_val = _unit_to_grams(float(m_range.group(1)), m_range.group(3))
            high_val = _unit_to_grams(float(m_range.group(2)), m_range.group(3))
            lo, hi = min(low_val, high_val), max(low_val, high_val)
            return WeightSpec(min_g=lo, max_g=hi, target_g=(lo + hi) // 2)
        m_single = SINGLE_WEIGHT_RE.search(text)
        if m_single:
            target = _unit_to_grams(float(m_single.group(1)), m_single.group(2))
            tol = max(80, int(round(target * 0.25)))
            return WeightSpec(min_g=max(10, target - tol), max_g=target + tol, target_g=target)
        return WeightSpec()

    def _extract_species_and_rewrites(
        self, text: str
    ) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...], str]:
        rewrites: list[tuple[str, str]] = []
        found_species: list[str] = []
        rewritten = text
        sorted_aliases = sorted(self.species_aliases.items(), key=lambda kv: -len(kv[0]))
        for alias, canonical in sorted_aliases:
            if alias in rewritten:
                rewrites.append((alias, canonical))
                rewritten = rewritten.replace(alias, canonical)
                if canonical not in found_species:
                    found_species.append(canonical)
        for canonical in self._canonical_species_set:
            if canonical in rewritten and canonical not in found_species:
                found_species.append(canonical)
        return tuple(found_species), tuple(rewrites), rewritten

    def _extract_sea_zones(self, text: str) -> tuple[str, ...]:
        zones: list[str] = []
        for alias, canonical in sorted(self.sea_zone_aliases.items(), key=lambda kv: -len(kv[0])):
            if alias in text and canonical not in zones:
                zones.append(canonical)
        for canonical in self._canonical_zones_set:
            if canonical in text and canonical not in zones:
                zones.append(canonical)
        return tuple(zones)

    def _resolve_as_of(self, raw_ts: str | None) -> tuple[str, int, bool, list[str]]:
        warnings: list[str] = []
        if raw_ts is None or not str(raw_ts).strip():
            ep = iso_to_epoch(self.default_as_of_iso)
            warnings.append("MISSING_AS_OF_FALLBACK_DEFAULT")
            return epoch_to_iso(ep), ep, True, warnings
        try:
            ep = iso_to_epoch(str(raw_ts))
            return epoch_to_iso(ep), ep, False, warnings
        except ValueError:
            ep = iso_to_epoch(self.default_as_of_iso)
            warnings.append("INVALID_AS_OF_FALLBACK_DEFAULT")
            return epoch_to_iso(ep), ep, True, warnings

    def _build_intent_vector(
        self,
        weight_spec: WeightSpec,
        sea_zones: tuple[str, ...],
        grades: tuple[str, ...],
        wild_only: bool,
        max_delivery_km: float,
    ) -> tuple[float, ...]:
        """构造 8 维活鲜冷链属性意图向量，与目录货批 8 维特征空间对齐。"""
        weight_norm = min(1.0, (weight_spec.target_g or 550) / 1300.0)
        salinity_pref = 0.85 if "冷水" in "".join(grades) else 0.80
        oxygen_demand = 0.82 if ("活鲜" in grades or "高氧" in "".join(grades)) else 0.72
        endurance_need = min(1.0, max(0.35, max_delivery_km / 1600.0))
        premium_flag = 0.90 if any(g in grades for g in ("特级", "宴席级", "刺身级")) else 0.65
        wild_pref = 0.98 if (wild_only or "野生" in grades or "海捕" in grades or "野捕" in grades) else 0.35
        zone_code = ZONE_HARMONIC.get(sea_zones[0], 0.70) if sea_zones else 0.70
        freshness_target = 0.90
        raw = [
            weight_norm,
            salinity_pref,
            oxygen_demand,
            endurance_need,
            premium_flag,
            wild_pref,
            zone_code,
            freshness_target,
        ]
        norm = math.sqrt(sum(x * x for x in raw)) or 1.0
        return tuple(round(x / norm, 6) for x in raw)

    def parse(self, req: CatchQueryRequest) -> NormalizedCatchQuery:
        raw_text = (req.raw_query or "").strip()
        warnings: list[str] = []
        if not raw_text:
            warnings.append("EMPTY_RAW_QUERY")
        canonical_species, rewrites, rewritten = self._extract_species_and_rewrites(raw_text)
        sea_zones = self._extract_sea_zones(raw_text)
        weight_spec = self._extract_weight_spec(raw_text)
        grades = tuple(kw for kw in GRADE_KEYWORDS if kw in raw_text)
        inferred_wild_only = req.wild_only or any(marker in raw_text for marker in WILD_ONLY_MARKERS)

        radius_km = req.max_delivery_km
        if radius_km is None:
            m_rad = RADIUS_RE.search(raw_text)
            if m_rad:
                radius_km = float(m_rad.group(1))
            else:
                radius_km = self.default_max_delivery_km
        radius_km = max(10.0, float(radius_km))

        buyer_geo = BuyerGeo(
            lat=self.default_geo.lat if req.buyer_lat is None else float(req.buyer_lat),
            lon=self.default_geo.lon if req.buyer_lon is None else float(req.buyer_lon),
            city=req.buyer_city or self.default_geo.city,
        )
        as_of_ts, as_of_epoch, ts_fallback, ts_warnings = self._resolve_as_of(req.as_of)
        warnings.extend(ts_warnings)

        cleaned_parts = [rewritten]
        if canonical_species:
            cleaned_parts.extend(canonical_species)
        if sea_zones:
            cleaned_parts.extend(sea_zones)
        cleaned_query = " ".join(p for p in cleaned_parts if p).strip()
        tokens = tokenize_seafood_text(cleaned_query)

        intent_vec = self._build_intent_vector(
            weight_spec=weight_spec,
            sea_zones=sea_zones,
            grades=grades,
            wild_only=inferred_wild_only,
            max_delivery_km=radius_km,
        )

        fp_payload = {
            "cleaned": cleaned_query,
            "species": list(canonical_species),
            "zones": list(sea_zones),
            "weight": weight_spec.to_dict(),
            "wild_only": inferred_wild_only,
            "min_order_kg": round(max(0.5, float(req.min_order_kg)), 3),
            "geo": buyer_geo.to_dict(),
            "max_km": round(radius_km, 2),
            "top_k": max(1, int(req.top_k)),
        }
        q_fp = hashlib.sha256(
            json.dumps(fp_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        query_id = req.query_id or f"Q-{q_fp[:10]}"

        return NormalizedCatchQuery(
            query_id=query_id,
            raw_query=raw_text,
            cleaned_query=cleaned_query,
            canonical_species=canonical_species,
            alias_rewrites=rewrites,
            sea_zones=sea_zones,
            grade_preferences=grades,
            tokens=tokens,
            weight_spec=weight_spec,
            wild_only=inferred_wild_only,
            min_order_kg=max(0.5, float(req.min_order_kg)),
            buyer_geo=buyer_geo,
            max_delivery_km=radius_km,
            as_of_ts=as_of_ts,
            as_of_epoch=as_of_epoch,
            ts_fallback_applied=ts_fallback,
            top_k=max(1, int(req.top_k)),
            query_fingerprint=q_fp,
            attribute_intent_vector=intent_vec,
            warnings=tuple(warnings),
        )
