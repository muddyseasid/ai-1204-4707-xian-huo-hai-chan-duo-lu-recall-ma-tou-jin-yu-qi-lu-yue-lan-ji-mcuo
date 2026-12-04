"""M5 活鲜履约契约：时点曝光样本、防穿越成活率特征、单货批充氧履约裁决与汇总报告。"""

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
