"""RRF/经验分位数尺度不变融合与平移不变 LogSumExp / Softmax 数值稳定算法。"""

from __future__ import annotations

import math
from typing import Any, Sequence

from seafood_recall_mesh.dual_retriever.contracts import DualRecallBundle, RecallCandidate
from seafood_recall_mesh.score_calibrator.contracts import (
    CalibratedCandidate,
    CalibrationResult,
)


def sanitize_scores(scores: Sequence[float]) -> tuple[list[float], int]:
    """将 NaN 与 +/-Inf 清洗为安全有限极值，防止数值污染下游排序。"""
    cleaned: list[float] = []
    nonfinite = 0
    finite_vals = [float(x) for x in scores if math.isfinite(float(x))]
    hi_anchor = max(finite_vals) if finite_vals else 0.0
    lo_anchor = min(finite_vals) if finite_vals else 0.0

    for raw in scores:
        val = float(raw)
        if math.isnan(val):
            cleaned.append(lo_anchor - 10.0)
            nonfinite += 1
        elif math.isinf(val):
            cleaned.append(hi_anchor + 10.0 if val > 0 else lo_anchor - 10.0)
            nonfinite += 1
        else:
            cleaned.append(val)
    return cleaned, nonfinite


def stable_logsumexp(values: Sequence[float], temperature: float = 1.0) -> float:
    """平移不变 LogSumExp：在 +/-1e300 等极端输入下杜绝溢出与 NaN。"""
    if not values:
        return 0.0
    temp = max(1e-9, float(temperature))
    cleaned, _ = sanitize_scores(values)
    max_val = max(cleaned)
    acc = 0.0
    for val in cleaned:
        diff = val - max_val
        if math.isinf(diff) or diff < -745.0 * temp:
            continue
        scaled = diff / temp
        if scaled < -745.0:
            continue
        acc += math.exp(scaled)
    if acc <= 0.0 or not math.isfinite(acc):
        return max_val
    return max_val + temp * math.log(acc)


def stable_softmax(values: Sequence[float], temperature: float = 1.0) -> list[float]:
    """数值稳定 Softmax：先平移减去最大值再按温度缩放，确保所有概率有限且和为 1。"""
    if not values:
        return []
    temp = max(1e-9, float(temperature))
    cleaned, _ = sanitize_scores(values)
    max_val = max(cleaned)
    weights: list[float] = []
    for val in cleaned:
        if val == max_val:
            weights.append(1.0)
            continue
        diff = val - max_val
        if math.isinf(diff) or diff < -745.0 * temp:
            weights.append(0.0)
            continue
        scaled = diff / temp
        if scaled < -745.0:
            weights.append(0.0)
        else:
            weights.append(math.exp(scaled))
    total = sum(weights)
    if total <= 0.0 or not math.isfinite(total):
        uniform = 1.0 / len(cleaned)
        return [uniform for _ in cleaned]
    return [w / total for w in weights]


def _rank_and_quantile_map(
    candidates: Sequence[RecallCandidate],
) -> tuple[dict[str, tuple[int, float, float]], int]:
    """按原始分数重排生成 (严格名次, 经验分位数, 原始分数)，确保严格正倍缩放不变性。"""
    if not candidates:
        return {}, 0
    raw_scores = [c.raw_score for c in candidates]
    cleaned, nonfinite = sanitize_scores(raw_scores)
    paired = [(c.lot_id, sc) for c, sc in zip(candidates, cleaned)]
    # 相同原始分按 lot_id 字典序打破平局，消除不确定性
    paired.sort(key=lambda item: (-item[1], item[0]))
    total = len(paired)
    result: dict[str, tuple[int, float, float]] = {}
    for idx, (lot_id, sc) in enumerate(paired):
        rank = idx + 1
        # 经验分位数落在 (0, 1]：rank=1 -> 1.0, rank=n -> 1/n
        quantile = (total - idx) / float(total)
        result[lot_id] = (rank, quantile, sc)
    return result, nonfinite


class HeteroScoreCalibrator:
    """结合 RRF 与经验分位数校准双路异构尺度分数，并输出稳定 Softmax 分布。"""

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        conf = cfg or {}
        self.rrf_k: float = max(1.0, float(conf.get("rrf_k", 45.0)))
        self.lexical_weight: float = float(conf.get("lexical_weight", 0.55))
        self.vector_weight: float = float(conf.get("vector_weight", 0.45))
        w_sum = self.lexical_weight + self.vector_weight
        if w_sum <= 0.0:
            self.lexical_weight, self.vector_weight = 0.5, 0.5
        else:
            self.lexical_weight /= w_sum
            self.vector_weight /= w_sum
        self.quantile_blend: float = max(0.0, min(1.0, float(conf.get("quantile_blend", 0.35))))
        self.softmax_temperature: float = max(1e-6, float(conf.get("softmax_temperature", 0.65)))

    def calibrate(self, bundle: DualRecallBundle) -> CalibrationResult:
        if not bundle.lexical_hits and not bundle.vector_hits:
            return CalibrationResult(
                query_id=bundle.query_id,
                candidates=(),
                logsumexp_value=0.0,
                softmax_sum=0.0,
                sanitized_nonfinite_count=0,
                status="EMPTY_CANDIDATES",
            )

        lex_map, lex_nf = _rank_and_quantile_map(bundle.lexical_hits)
        vec_map, vec_nf = _rank_and_quantile_map(bundle.vector_hits)
        all_lot_ids = sorted(set(lex_map) | set(vec_map))

        # 归一化因子：单路满分 RRF 为 1 / (rrf_k + 1)
        rrf_max = 1.0 / (self.rrf_k + 1.0)
        drafts: list[dict[str, Any]] = []

        for lot_id in all_lot_ids:
            lex_entry = lex_map.get(lot_id)
            vec_entry = vec_map.get(lot_id)

            lex_rank = lex_entry[0] if lex_entry else None
            lex_q = lex_entry[1] if lex_entry else 0.0
            lex_raw = lex_entry[2] if lex_entry else None
            lex_rrf = (1.0 / (self.rrf_k + lex_rank)) / rrf_max if lex_rank is not None else 0.0

            vec_rank = vec_entry[0] if vec_entry else None
            vec_q = vec_entry[1] if vec_entry else 0.0
            vec_raw = vec_entry[2] if vec_entry else None
            vec_rrf = (1.0 / (self.rrf_k + vec_rank)) / rrf_max if vec_rank is not None else 0.0

            rrf_combined = self.lexical_weight * lex_rrf + self.vector_weight * vec_rrf
            quantile_combined = self.lexical_weight * lex_q + self.vector_weight * vec_q
            fused = (1.0 - self.quantile_blend) * rrf_combined + self.quantile_blend * quantile_combined

            channels = []
            if lex_rank is not None:
                channels.append("lexical_bm25f")
            if vec_rank is not None:
                channels.append("attribute_vector")

            drafts.append(
                {
                    "lot_id": lot_id,
                    "lexical_raw": lex_raw,
                    "vector_raw": vec_raw,
                    "lexical_rank": lex_rank,
                    "vector_rank": vec_rank,
                    "lexical_quantile": lex_q,
                    "vector_quantile": vec_q,
                    "rrf_score": rrf_combined,
                    "fused_score": fused,
                    "channels": tuple(channels),
                }
            )

        drafts.sort(key=lambda item: (-item["fused_score"], -item["rrf_score"], item["lot_id"]))
        fused_scores = [d["fused_score"] for d in drafts]
        probs = stable_softmax(fused_scores, temperature=self.softmax_temperature)
        lse = stable_logsumexp(fused_scores, temperature=self.softmax_temperature)

        calibrated = tuple(
            CalibratedCandidate(
                lot_id=d["lot_id"],
                lexical_raw=d["lexical_raw"],
                vector_raw=d["vector_raw"],
                lexical_rank=d["lexical_rank"],
                vector_rank=d["vector_rank"],
                lexical_quantile=d["lexical_quantile"],
                vector_quantile=d["vector_quantile"],
                rrf_score=d["rrf_score"],
                fused_score=d["fused_score"],
                softmax_prob=prob,
                channels=d["channels"],
            )
            for d, prob in zip(drafts, probs)
        )
        return CalibrationResult(
            query_id=bundle.query_id,
            candidates=calibrated,
            logsumexp_value=lse,
            softmax_sum=sum(probs),
            sanitized_nonfinite_count=lex_nf + vec_nf,
            status="OK",
        )
