"""M4 禁渔期裁决契约：禁渔通告、单货批裁决、窗口重叠冲突与批量裁决报告。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class MoratoriumOrder:
    """海域禁渔/限捕规格/持证豁免通告规则对象（采用半开区间 [start_epoch, end_epoch)）。"""

    order_id: str
    version: int
    title: str
    sea_zone: str
    species_scope: tuple[str, ...]
    origin_scope: tuple[str, ...]
    gear_scope: tuple[str, ...]
    min_weight_g: int | None
    action: str
    reason_code: str
    priority: int
    start_at: str
    end_at: str
    start_epoch: int
    end_epoch: int
    issuer: str = "渔政主管机关"

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MoratoriumOrder:
        return cls(
            order_id=str(raw["order_id"]),
            version=int(raw.get("version", 1)),
            title=str(raw.get("title", raw["order_id"])),
            sea_zone=str(raw["sea_zone"]),
            species_scope=tuple(str(x) for x in raw.get("species_scope", ("*",))),
            origin_scope=tuple(str(x) for x in raw.get("origin_scope", ("*",))),
            gear_scope=tuple(str(x) for x in raw.get("gear_scope", ("*",))),
            min_weight_g=None if raw.get("min_weight_g") is None else int(raw["min_weight_g"]),
            action=str(raw["action"]).upper(),
            reason_code=str(raw.get("reason_code", "MORATORIUM_ZONE_BAN")),
            priority=int(raw["priority"]),
            start_at=str(raw["start_at"]),
            end_at=str(raw["end_at"]),
            start_epoch=int(raw["start_epoch"]),
            end_epoch=int(raw["end_epoch"]),
            issuer=str(raw.get("issuer", "渔政主管机关")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "version": self.version,
            "title": self.title,
            "sea_zone": self.sea_zone,
            "species_scope": list(self.species_scope),
            "origin_scope": list(self.origin_scope),
            "gear_scope": list(self.gear_scope),
            "min_weight_g": self.min_weight_g,
            "action": self.action,
            "reason_code": self.reason_code,
            "priority": self.priority,
            "start_at": self.start_at,
            "end_at": self.end_at,
            "issuer": self.issuer,
        }


@dataclass(frozen=True)
class WindowOverlapConflict:
    """多条或多版本禁渔通告生效时间窗重叠冲突记录。"""

    order_a_key: str
    order_b_key: str
    sea_zone: str
    overlap_species: tuple[str, ...]
    overlap_start_at: str
    overlap_end_at: str
    conflict_kind: str
    winning_order_key: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_a": self.order_a_key,
            "order_b": self.order_b_key,
            "sea_zone": self.sea_zone,
            "overlap_species": list(self.overlap_species),
            "overlap_start_at": self.overlap_start_at,
            "overlap_end_at": self.overlap_end_at,
            "conflict_kind": self.conflict_kind,
            "winning_order": self.winning_order_key,
        }


@dataclass(frozen=True)
class MoratoriumVerdict:
    """单个鲜活货批在指定履约时刻的禁渔合规裁决结果。"""

    lot_id: str
    allowed: bool
    decision_action: str
    reason_code: str
    winning_order_id: str | None
    winning_priority: int
    matched_order_ids: tuple[str, ...] = field(default_factory=tuple)
    explanation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "allowed": self.allowed,
            "decision_action": self.decision_action,
            "reason_code": self.reason_code,
            "winning_order_id": self.winning_order_id,
            "winning_priority": self.winning_priority,
            "matched_order_ids": list(self.matched_order_ids),
            "explanation": self.explanation,
        }


@dataclass(frozen=True)
class FenceBatchReport:
    """整批候选池的禁渔裁决汇总报告（含重叠通告冲突清单）。"""

    as_of_ts: str
    policy_digest: str
    passed_lot_ids: tuple[str, ...]
    blocked_lot_ids: tuple[str, ...]
    verdicts: tuple[MoratoriumVerdict, ...]
    overlap_conflicts: tuple[WindowOverlapConflict, ...]

    def verdict_by_lot(self) -> dict[str, MoratoriumVerdict]:
        return {v.lot_id: v for v in self.verdicts}

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_ts": self.as_of_ts,
            "policy_digest": self.policy_digest,
            "passed_count": len(self.passed_lot_ids),
            "blocked_count": len(self.blocked_lot_ids),
            "passed_lot_ids": list(self.passed_lot_ids),
            "blocked_lot_ids": list(self.blocked_lot_ids),
            "verdicts": [v.to_dict() for v in self.verdicts],
            "overlap_conflicts": [c.to_dict() for c in self.overlap_conflicts],
        }
