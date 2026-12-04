"""M7 审计归因契约：漏斗折损统计、拦截原因归因记录、可复核审计单与端到端信封。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FunnelHopStat:
    """检索与履约链路单个环节的候选输入、放行与折损统计。"""

    stage: str
    input_count: int
    output_count: int
    dropped_count: int
    drop_ratio: float
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "input_count": self.input_count,
            "output_count": self.output_count,
            "dropped_count": self.dropped_count,
            "drop_ratio": round(self.drop_ratio, 6),
            "note": self.note,
        }


@dataclass(frozen=True)
class DropAttribution:
    """单个被拦截或过滤货批的归因详情。"""

    lot_id: str
    stage: str
    reason_codes: tuple[str, ...]
    winning_order_id: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "stage": self.stage,
            "reason_codes": list(self.reason_codes),
            "winning_order_id": self.winning_order_id,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class HarborAuditReceipt:
    """带 SHA-256 完整性校验码的码头履约过滤审计单。"""

    receipt_id: str
    query_id: str
    raw_query: str
    as_of_ts: str
    status_code: str
    cache_status: str
    policy_digest: str
    stock_digest: str
    funnel_hops: tuple[FunnelHopStat, ...]
    drop_attributions: tuple[DropAttribution, ...]
    reason_code_counts: dict[str, int]
    overlap_conflict_count: int
    released_lot_ids: tuple[str, ...]
    checksum_sha256: str
    tank_reading_evidence: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "as_of_ts": self.as_of_ts,
            "status_code": self.status_code,
            "cache_status": self.cache_status,
            "policy_digest": self.policy_digest,
            "stock_digest": self.stock_digest,
            "funnel_hops": [h.to_dict() for h in self.funnel_hops],
            "drop_attributions": [d.to_dict() for d in self.drop_attributions],
            "reason_code_counts": dict(self.reason_code_counts),
            "overlap_conflict_count": self.overlap_conflict_count,
            "released_lot_ids": list(self.released_lot_ids),
            "tank_reading_evidence": [dict(e) for e in self.tank_reading_evidence],
            "warnings": list(self.warnings),
            "checksum_sha256": self.checksum_sha256,
        }


@dataclass(frozen=True)
class MeshExecutionEnvelope:
    """完整检索与履约拦截流水线的结构化输出信封。"""

    query: dict[str, Any]
    recall_summary: dict[str, Any]
    calibration_summary: dict[str, Any]
    moratorium_report: dict[str, Any]
    fulfillment_report: dict[str, Any]
    rerank_result: dict[str, Any]
    audit_receipt: HarborAuditReceipt

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "recall_summary": self.recall_summary,
            "calibration_summary": self.calibration_summary,
            "moratorium_report": self.moratorium_report,
            "fulfillment_report": self.fulfillment_report,
            "rerank_result": self.rerank_result,
            "audit_receipt": self.audit_receipt.to_dict(),
        }
