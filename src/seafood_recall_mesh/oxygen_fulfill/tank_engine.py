"""活水充氧池库存校验、冷链 Haversine 半径评估与 Point-in-Time 防穿越特征引擎。"""

from __future__ import annotations

from collections import defaultdict
import math
from typing import Any, Sequence

from seafood_recall_mesh.catch_query.contracts import NormalizedCatchQuery
from seafood_recall_mesh.dual_retriever.contracts import SeafoodLot
from seafood_recall_mesh.oxygen_fulfill.contracts import (
    LotFulfillmentVerdict,
    PitExposureSample,
    PitLotFeatures,
)

EARTH_RADIUS_KM = 6371.0088
COLD_CHAIN_SPEED_KMH = 68.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """计算码头与买家收货地之间的球面大圆距离（公里）。"""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    sin_dphi = math.sin(dphi / 2.0)
    sin_dlam = math.sin(dlam / 2.0)
    a = sin_dphi * sin_dphi + math.cos(phi1) * math.cos(phi2) * sin_dlam * sin_dlam
    a = max(0.0, min(1.0, a))
    return 2.0 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


class OxygenTankEngine:
    """执行码头活水充氧池硬约束校验与严格时点（PIT）历史特征拼装。"""

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        conf = cfg or {}
        self.pit_lookback_days: int = int(conf.get("pit_lookback_days", 90))
        self.survival_prior_alpha: float = float(conf.get("survival_prior_alpha", 8.5))
        self.survival_prior_beta: float = float(conf.get("survival_prior_beta", 1.5))
        self.ctr_prior_alpha: float = float(conf.get("ctr_prior_alpha", 2.0))
        self.ctr_prior_beta: float = float(conf.get("ctr_prior_beta", 18.0))

    def assemble_pit_features(
        self,
        lot_ids: Sequence[str],
        logs: Sequence[dict[str, Any]],
        as_of_ts: str,
        as_of_epoch: int,
    ) -> dict[str, PitLotFeatures]:
        """严格按 event_epoch <= as_of_epoch 回溯聚合历史成活率与曝光特征。"""
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        lookback_floor = as_of_epoch - self.pit_lookback_days * 86400
        for row in logs:
            ep = int(row["event_epoch"])
            # 双重防线：绝不允许任何未来时刻日志渗入当前请求特征
            if ep > as_of_epoch:
                continue
            if self.pit_lookback_days > 0 and ep < lookback_floor:
                continue
            grouped[str(row["lot_id"])].append(row)

        features: dict[str, PitLotFeatures] = {}
        prior_kg_scale = 10.0
        for lot_id in lot_ids:
            lot_logs = sorted(grouped.get(lot_id, ()), key=lambda r: int(r["event_epoch"]))
            dispatched = sum(float(r["dispatched_kg"]) for r in lot_logs)
            survived = sum(float(r["survived_kg"]) for r in lot_logs)
            impressions = sum(int(r["impressions"]) for r in lot_logs)
            clicks = sum(int(r["clicks"]) for r in lot_logs)

            surv_num = survived + self.survival_prior_alpha * prior_kg_scale
            surv_den = dispatched + (self.survival_prior_alpha + self.survival_prior_beta) * prior_kg_scale
            pit_survival = max(0.0, min(1.0, surv_num / max(1e-9, surv_den)))

            ctr_num = clicks + self.ctr_prior_alpha
            ctr_den = impressions + self.ctr_prior_alpha + self.ctr_prior_beta
            pit_ctr = max(0.0, min(1.0, ctr_num / max(1e-9, ctr_den)))

            if dispatched > 0.0:
                weighted_loss = sum(
                    float(r["transit_loss_rate"]) * float(r["dispatched_kg"]) for r in lot_logs
                ) / dispatched
            else:
                weighted_loss = round(1.0 - pit_survival, 6)

            samples = tuple(
                PitExposureSample(
                    event_ts=str(r["event_ts"]),
                    position=max(1, int(r["position"])),
                    impressions=max(0, int(r["impressions"])),
                    clicks=max(0, int(r["clicks"])),
                )
                for r in lot_logs
            )
            latest_ts = str(lot_logs[-1]["event_ts"]) if lot_logs else None
            features[lot_id] = PitLotFeatures(
                lot_id=lot_id,
                as_of_ts=as_of_ts,
                pit_log_count=len(lot_logs),
                pit_latest_event_ts=latest_ts,
                pit_survival_rate=pit_survival,
                pit_raw_ctr=pit_ctr,
                pit_avg_transit_loss=max(0.0, min(1.0, weighted_loss)),
                pit_total_impressions=impressions,
                pit_total_clicks=clicks,
                exposure_samples=samples,
            )
        return features

    def evaluate_lot(
        self,
        lot: SeafoodLot,
        tank_snapshot: dict[str, Any] | None,
        query: NormalizedCatchQuery,
        pit_features: PitLotFeatures,
    ) -> LotFulfillmentVerdict:
        """执行活水充氧池溶氧、库存、状态与配送半径硬过滤。"""
        reasons: list[str] = []
        dist_km = haversine_km(lot.lat, lot.lon, query.buyer_geo.lat, query.buyer_geo.lon)
        est_hours = dist_km / COLD_CHAIN_SPEED_KMH

        if tank_snapshot is None:
            reasons.append("TANK_SNAPSHOT_MISSING")
            avail_kg = 0.0
            oxy = 0.0
            status = "missing"
            tank_id = lot.tank_id
        else:
            avail_kg = float(tank_snapshot["available_kg"])
            oxy = float(tank_snapshot["oxygen_mg_l"])
            status = str(tank_snapshot["tank_status"]).lower()
            tank_id = str(tank_snapshot["tank_id"])
            if status == "expired":
                reasons.append("TANK_EXPIRED")
            elif status != "active":
                reasons.append("TANK_DEGRADED")
            if oxy < lot.min_oxygen_mg_l:
                reasons.append("OXYGEN_LOW")
            required_kg = max(lot.min_order_kg, query.min_order_kg)
            if avail_kg < required_kg:
                reasons.append("STOCK_SHORTAGE")

        effective_radius = min(lot.max_delivery_km, query.max_delivery_km)
        if dist_km > effective_radius:
            reasons.append("OUT_OF_RADIUS")
        if est_hours > lot.endurance_hours:
            reasons.append("ENDURANCE_EXCEEDED")

        if not reasons:
            reasons.append("FULFILLABLE_OK")

        return LotFulfillmentVerdict(
            lot_id=lot.lot_id,
            tank_id=tank_id,
            fulfillable=(reasons == ["FULFILLABLE_OK"]),
            reason_codes=tuple(reasons),
            available_kg=avail_kg,
            oxygen_mg_l=oxy,
            tank_status=status,
            distance_km=dist_km,
            estimated_transit_hours=est_hours,
            pit_features=pit_features,
        )
