"""M5 活鲜履约契约：时点曝光样本、防穿越成活率特征、探头读数证据、单货批充氧履约裁决与汇总报告。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PitExposureSample:
    """单条严格满足 event_ts <= as_of_ts 的历史曝光点击样本。"""

    event_ts: str
    position: int
    impressions: int
    clicks: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_ts": self.event_ts,
            "position": self.position,
            "impressions": self.impressions,
            "clicks": self.clicks,
        }


@dataclass(frozen=True)
class PitLotFeatures:
    """严格按请求时刻回溯拼装的货批历史成活率与曝光特征（杜绝未来数据穿越）。"""

    lot_id: str
    as_of_ts: str
    pit_log_count: int
    pit_latest_event_ts: str | None
    pit_survival_rate: float
    pit_raw_ctr: float
    pit_avg_transit_loss: float
    pit_total_impressions: int
    pit_total_clicks: int
    exposure_samples: tuple[PitExposureSample, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "as_of_ts": self.as_of_ts,
            "pit_log_count": self.pit_log_count,
            "pit_latest_event_ts": self.pit_latest_event_ts,
            "pit_survival_rate": round(self.pit_survival_rate, 6),
            "pit_raw_ctr": round(self.pit_raw_ctr, 6),
            "pit_avg_transit_loss": round(self.pit_avg_transit_loss, 6),
            "pit_total_impressions": self.pit_total_impressions,
            "pit_total_clicks": self.pit_total_clicks,
        }


@dataclass(frozen=True)
class TankReadingEvidence:
    """某次召回裁决实际采用的暂养池探头读数证据（严格 Point-in-Time，供审计复核）。

    reading_ts/reading_epoch 为探头采集时刻；as_of_epoch 为锁定的履约时刻。
    仅 reading_epoch <= as_of_epoch 的读数可被采用，晚于查询时刻采集的补报读数
    绝不改变当时的裁决结果。age_seconds 为读数相对查询时刻的滞后时长（>=0）。
    """

    tank_id: str
    lot_id: str
    reading_ts: str | None
    reading_epoch: int | None
    as_of_ts: str
    as_of_epoch: int
    age_seconds: int | None
    stale_max_seconds: float
    is_stale: bool
    reading_available: bool
    oxygen_mg_l: float
    water_temp_c: float
    tank_status: str
    temp_suitable_min_c: float
    temp_suitable_max_c: float
    temp_deviation_c: float
    temp_in_range: bool
    risk_level: str
    risk_factor: float
    backfilled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tank_id": self.tank_id,
            "lot_id": self.lot_id,
            "reading_ts": self.reading_ts,
            "reading_epoch": self.reading_epoch,
            "as_of_ts": self.as_of_ts,
            "as_of_epoch": self.as_of_epoch,
            "age_seconds": self.age_seconds,
            "stale_max_seconds": round(self.stale_max_seconds, 3),
            "is_stale": self.is_stale,
            "reading_available": self.reading_available,
            "oxygen_mg_l": round(self.oxygen_mg_l, 3),
            "water_temp_c": round(self.water_temp_c, 3),
            "tank_status": self.tank_status,
            "temp_suitable_min_c": round(self.temp_suitable_min_c, 3),
            "temp_suitable_max_c": round(self.temp_suitable_max_c, 3),
            "temp_deviation_c": round(self.temp_deviation_c, 3),
            "temp_in_range": self.temp_in_range,
            "risk_level": self.risk_level,
            "risk_factor": round(self.risk_factor, 6),
            "backfilled": self.backfilled,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TankReadingEvidence:
        return cls(
            tank_id=str(raw["tank_id"]),
            lot_id=str(raw["lot_id"]),
            reading_ts=raw.get("reading_ts"),
            reading_epoch=raw.get("reading_epoch"),
            as_of_ts=str(raw["as_of_ts"]),
            as_of_epoch=int(raw["as_of_epoch"]),
            age_seconds=raw.get("age_seconds"),
            stale_max_seconds=float(raw.get("stale_max_seconds", 0.0)),
            is_stale=bool(raw.get("is_stale", False)),
            reading_available=bool(raw.get("reading_available", False)),
            oxygen_mg_l=float(raw.get("oxygen_mg_l", 0.0)),
            water_temp_c=float(raw.get("water_temp_c", 0.0)),
            tank_status=str(raw.get("tank_status", "missing")),
            temp_suitable_min_c=float(raw.get("temp_suitable_min_c", 0.0)),
            temp_suitable_max_c=float(raw.get("temp_suitable_max_c", 0.0)),
            temp_deviation_c=float(raw.get("temp_deviation_c", 0.0)),
            temp_in_range=bool(raw.get("temp_in_range", True)),
            risk_level=str(raw.get("risk_level", "unknown")),
            risk_factor=float(raw.get("risk_factor", 1.0)),
            backfilled=bool(raw.get("backfilled", False)),
        )


@dataclass(frozen=True)
class LotFulfillmentVerdict:
    """单个通过禁渔门禁的货批在活水充氧池库存与冷链配送半径上的履约结论。"""

    lot_id: str
    tank_id: str
    fulfillable: bool
    reason_codes: tuple[str, ...]
    available_kg: float
    oxygen_mg_l: float
    tank_status: str
    distance_km: float
    estimated_transit_hours: float
    pit_features: PitLotFeatures
    reading_evidence: TankReadingEvidence
    risk_level: str = "normal"
    risk_factor: float = 1.0
    risk_adjusted_endurance_hours: float = 0.0
    risk_warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "tank_id": self.tank_id,
            "fulfillable": self.fulfillable,
            "reason_codes": list(self.reason_codes),
            "available_kg": round(self.available_kg, 3),
            "oxygen_mg_l": round(self.oxygen_mg_l, 3),
            "tank_status": self.tank_status,
            "distance_km": round(self.distance_km, 2),
            "estimated_transit_hours": round(self.estimated_transit_hours, 2),
            "risk_level": self.risk_level,
            "risk_factor": round(self.risk_factor, 6),
            "risk_adjusted_endurance_hours": round(self.risk_adjusted_endurance_hours, 2),
            "risk_warnings": list(self.risk_warnings),
            "reading_evidence": self.reading_evidence.to_dict(),
            "pit_features": self.pit_features.to_dict(),
        }


@dataclass(frozen=True)
class FulfillmentBatchReport:
    """活水充氧池履约过滤与 PIT 特征拼装批量结果。"""

    as_of_ts: str
    stock_digest: str
    passed_lot_ids: tuple[str, ...]
    rejected_lot_ids: tuple[str, ...]
    verdicts: tuple[LotFulfillmentVerdict, ...]

    def verdict_by_lot(self) -> dict[str, LotFulfillmentVerdict]:
        return {v.lot_id: v for v in self.verdicts}

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_ts": self.as_of_ts,
            "stock_digest": self.stock_digest,
            "passed_count": len(self.passed_lot_ids),
            "rejected_count": len(self.rejected_lot_ids),
            "passed_lot_ids": list(self.passed_lot_ids),
            "rejected_lot_ids": list(self.rejected_lot_ids),
            "verdicts": [v.to_dict() for v in self.verdicts],
        }
