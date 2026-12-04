"""活水充氧池库存校验、冷链 Haversine 半径评估、探头读数 PIT 选读与时效/适温风险分级引擎。"""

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
    TankReadingEvidence,
)

EARTH_RADIUS_KM = 6371.0088
COLD_CHAIN_SPEED_KMH = 68.0

# 风险等级（履约风险由低到高）
RISK_NORMAL = "normal"
RISK_DEMOTED = "demoted"
RISK_REJECTED = "rejected"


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
    """执行码头活水充氧池硬约束校验、探头读数时点选读与严格时点（PIT）历史特征拼装。"""

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        conf = cfg or {}
        self.pit_lookback_days: int = int(conf.get("pit_lookback_days", 90))
        self.survival_prior_alpha: float = float(conf.get("survival_prior_alpha", 8.5))
        self.survival_prior_beta: float = float(conf.get("survival_prior_beta", 1.5))
        self.ctr_prior_alpha: float = float(conf.get("ctr_prior_alpha", 2.0))
        self.ctr_prior_beta: float = float(conf.get("ctr_prior_beta", 18.0))
        # 探头读数时效阈值（小时）：超过即视为陈旧，不能再当作新鲜读数无条件放行
        self.reading_stale_max_hours: float = float(
            conf.get("reading_stale_max_hours", conf.get("tank_stale_max_hours", 18.0))
        )
        # 暂养适温区间与硬上限（摄氏度）
        self.temp_suitable_min_c: float = float(conf.get("water_temp_suitable_min_c", 12.0))
        self.temp_suitable_max_c: float = float(conf.get("water_temp_suitable_max_c", 20.0))
        self.temp_hard_limit_c: float = float(conf.get("water_temp_hard_limit_c", 24.0))
        # 排位惩罚因子（越小惩罚越重）
        self.stale_risk_factor: float = float(conf.get("stale_risk_factor", 0.65))
        self.temp_risk_factor: float = float(conf.get("temp_risk_factor", 0.80))
        # 续航折减系数
        self.stale_endurance_factor: float = float(conf.get("stale_endurance_factor", 0.70))
        self.temp_endurance_factor: float = float(conf.get("temp_endurance_factor", 0.85))
        self.combined_endurance_floor: float = float(conf.get("combined_endurance_floor", 0.55))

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

    def build_reading_evidence(
        self,
        lot: SeafoodLot,
        reading: dict[str, Any] | None,
        query: NormalizedCatchQuery,
    ) -> TankReadingEvidence:
        """基于严格 PIT 选读结果构造探头读数证据，计算时效与适温偏离指标。"""
        as_of_epoch = int(query.as_of_epoch)
        stale_max_seconds = float(self.reading_stale_max_hours) * 3600.0
        if reading is None:
            # 无任何 reading_epoch <= as_of_epoch 的读数：不能凭空放行
            return TankReadingEvidence(
                tank_id=lot.tank_id,
                lot_id=lot.lot_id,
                reading_ts=None,
                reading_epoch=None,
                as_of_ts=query.as_of_ts,
                as_of_epoch=as_of_epoch,
                age_seconds=None,
                stale_max_seconds=stale_max_seconds,
                is_stale=True,
                reading_available=False,
                oxygen_mg_l=0.0,
                water_temp_c=0.0,
                tank_status="missing",
                temp_suitable_min_c=self.temp_suitable_min_c,
                temp_suitable_max_c=self.temp_suitable_max_c,
                temp_deviation_c=0.0,
                temp_in_range=False,
                risk_level=RISK_REJECTED,
                risk_factor=0.0,
            )

        reading_epoch = int(reading["reading_epoch"])
        age_seconds = max(0, as_of_epoch - reading_epoch)
        is_stale = age_seconds > stale_max_seconds
        water_temp = float(reading["water_temp_c"])
        if water_temp < self.temp_suitable_min_c:
            deviation = self.temp_suitable_min_c - water_temp
            in_range = False
        elif water_temp > self.temp_suitable_max_c:
            deviation = water_temp - self.temp_suitable_max_c
            in_range = False
        else:
            deviation = 0.0
            in_range = True

        # 风险因子：正常=1.0；陈旧/适温偏离施加排位惩罚，两者同时命中取更重（乘积）
        risk_factor = 1.0
        if is_stale:
            risk_factor *= self.stale_risk_factor
        if not in_range:
            risk_factor *= self.temp_risk_factor

        hard_temp_breach = water_temp > self.temp_hard_limit_c
        if hard_temp_breach or str(reading["tank_status"]).lower() in {"expired", "offline"}:
            risk_level = RISK_REJECTED
        elif is_stale or not in_range:
            risk_level = RISK_DEMOTED
        else:
            risk_level = RISK_NORMAL

        return TankReadingEvidence(
            tank_id=str(reading["tank_id"]),
            lot_id=lot.lot_id,
            reading_ts=str(reading["reading_ts"]),
            reading_epoch=reading_epoch,
            as_of_ts=query.as_of_ts,
            as_of_epoch=as_of_epoch,
            age_seconds=age_seconds,
            stale_max_seconds=stale_max_seconds,
            is_stale=is_stale,
            reading_available=True,
            oxygen_mg_l=float(reading["oxygen_mg_l"]),
            water_temp_c=water_temp,
            tank_status=str(reading["tank_status"]).lower(),
            temp_suitable_min_c=self.temp_suitable_min_c,
            temp_suitable_max_c=self.temp_suitable_max_c,
            temp_deviation_c=deviation,
            temp_in_range=in_range,
            risk_level=risk_level,
            risk_factor=max(0.0, min(1.0, risk_factor)),
            backfilled=bool(reading.get("backfilled", False)),
        )

    def evaluate_lot(
        self,
        lot: SeafoodLot,
        tank_snapshot: dict[str, Any] | None,
        reading: dict[str, Any] | None,
        query: NormalizedCatchQuery,
        pit_features: PitLotFeatures,
    ) -> LotFulfillmentVerdict:
        """执行活水充氧池溶氧、库存、状态与配送半径硬过滤，并对时效/适温风险分级。"""
        reasons: list[str] = []
        risk_warnings: list[str] = []
        dist_km = haversine_km(lot.lat, lot.lon, query.buyer_geo.lat, query.buyer_geo.lon)
        est_hours = dist_km / COLD_CHAIN_SPEED_KMH
        evidence = self.build_reading_evidence(lot, reading, query)

        if tank_snapshot is None:
            reasons.append("TANK_SNAPSHOT_MISSING")
            avail_kg = 0.0
            tank_id = lot.tank_id
        else:
            avail_kg = float(tank_snapshot["available_kg"])
            tank_id = str(tank_snapshot["tank_id"])
            required_kg = max(lot.min_order_kg, query.min_order_kg)
            if avail_kg < required_kg:
                reasons.append("STOCK_SHORTAGE")

        if not evidence.reading_available:
            # 无满足 PIT 的探头读数：沿用旧读数已不可接受，保守拒绝而非整池下架
            reasons.append("TANK_READING_UNAVAILABLE")
            oxy = 0.0
            status = "missing"
        else:
            oxy = evidence.oxygen_mg_l
            status = evidence.tank_status
            if status == "expired":
                reasons.append("TANK_EXPIRED")
            elif status == "offline":
                reasons.append("TANK_OFFLINE")
            elif status != "active":
                reasons.append("TANK_DEGRADED")
            if oxy < lot.min_oxygen_mg_l:
                reasons.append("OXYGEN_LOW")
            if evidence.water_temp_c > self.temp_hard_limit_c:
                reasons.append("WATER_TEMP_HIGH")
            if evidence.is_stale:
                reasons.append("TANK_READING_STALE")
                risk_warnings.append(
                    f"READING_STALE age={evidence.age_seconds}s > {int(evidence.stale_max_seconds)}s"
                )
            if not evidence.temp_in_range:
                reasons.append("WATER_TEMP_OUT_OF_RANGE")
                risk_warnings.append(
                    f"TEMP_OUT_OF_RANGE temp={evidence.water_temp_c}C deviation={evidence.temp_deviation_c}C"
                )

        effective_radius = min(lot.max_delivery_km, query.max_delivery_km)
        if dist_km > effective_radius:
            reasons.append("OUT_OF_RADIUS")

        # 续航按风险折减：陈旧/适温偏离会缩短可承诺的在途时长，撑不到送达则拒绝
        endurance_factor = 1.0
        if evidence.reading_available:
            if evidence.is_stale:
                endurance_factor *= self.stale_endurance_factor
            if not evidence.temp_in_range:
                endurance_factor *= self.temp_endurance_factor
            endurance_factor = max(self.combined_endurance_floor, endurance_factor)
        else:
            endurance_factor = self.combined_endurance_floor
        adjusted_endurance = lot.endurance_hours * endurance_factor
        if est_hours > lot.endurance_hours:
            reasons.append("ENDURANCE_EXCEEDED")
        elif est_hours > adjusted_endurance:
            reasons.append("ENDURANCE_RISK_EXCEEDED")
            risk_warnings.append(
                f"RISK_ENDURANCE est={est_hours:.2f}h > adjusted={adjusted_endurance:.2f}h"
            )

        # 硬拒绝条件：无读数 / 池状态不可售 / 溶氧不足 / 水温硬超限 / 库存不足 / 半径或续航不达标
        hard_blockers = {
            "TANK_SNAPSHOT_MISSING",
            "TANK_READING_UNAVAILABLE",
            "TANK_EXPIRED",
            "TANK_OFFLINE",
            "TANK_DEGRADED",
            "OXYGEN_LOW",
            "WATER_TEMP_HIGH",
            "STOCK_SHORTAGE",
            "OUT_OF_RADIUS",
            "ENDURANCE_EXCEEDED",
            "ENDURANCE_RISK_EXCEEDED",
        }
        has_hard_block = any(rc in hard_blockers for rc in reasons)
        if not reasons:
            reasons.append("FULFILLABLE_OK")
        fulfillable = not has_hard_block

        if not fulfillable:
            risk_level = RISK_REJECTED
        elif evidence.risk_level == RISK_NORMAL:
            risk_level = RISK_NORMAL
        else:
            # 读数陈旧或适温偏离但仍可履约：保留资格，排位降权（demoted）
            risk_level = RISK_DEMOTED

        return LotFulfillmentVerdict(
            lot_id=lot.lot_id,
            tank_id=tank_id,
            fulfillable=fulfillable,
            reason_codes=tuple(reasons),
            available_kg=avail_kg,
            oxygen_mg_l=oxy,
            tank_status=status,
            distance_km=dist_km,
            estimated_transit_hours=est_hours,
            pit_features=pit_features,
            reading_evidence=evidence,
            risk_level=risk_level,
            risk_factor=evidence.risk_factor if fulfillable else 0.0,
            risk_adjusted_endurance_hours=adjusted_endurance,
            risk_warnings=tuple(risk_warnings),
        )
