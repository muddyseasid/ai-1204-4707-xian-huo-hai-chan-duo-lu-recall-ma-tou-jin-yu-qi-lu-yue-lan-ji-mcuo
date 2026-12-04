"""M3 分数校准融合契约：校准后候选记录与融合汇总对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CalibratedCandidate:
    """经过 RRF + 分位数校准与稳定 Softmax 归一化后的融合候选。"""

    lot_id: str
    lexical_raw: float | None
    vector_raw: float | None
    lexical_rank: int | None
    vector_rank: int | None
    lexical_quantile: float
    vector_quantile: float
    rrf_score: float
    fused_score: float
    softmax_prob: float
    channels: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "lexical_raw": None if self.lexical_raw is None else round(self.lexical_raw, 6),
            "vector_raw": None if self.vector_raw is None else round(self.vector_raw, 6),
            "lexical_rank": self.lexical_rank,
            "vector_rank": self.vector_rank,
            "lexical_quantile": round(self.lexical_quantile, 6),
            "vector_quantile": round(self.vector_quantile, 6),
            "rrf_score": round(self.rrf_score, 6),
            "fused_score": round(self.fused_score, 6),
            "softmax_prob": round(self.softmax_prob, 6),
            "channels": list(self.channels),
        }


@dataclass(frozen=True)
class CalibrationResult:
    """单次查询异构分数融合校准结果。"""

    query_id: str
    candidates: tuple[CalibratedCandidate, ...]
    logsumexp_value: float
    softmax_sum: float
    sanitized_nonfinite_count: int
    status: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "candidate_count": len(self.candidates),
            "logsumexp_value": round(self.logsumexp_value, 6),
            "softmax_sum": round(self.softmax_sum, 6),
            "sanitized_nonfinite_count": self.sanitized_nonfinite_count,
            "status": self.status,
            "candidates": [c.to_dict() for c in self.candidates],
        }
