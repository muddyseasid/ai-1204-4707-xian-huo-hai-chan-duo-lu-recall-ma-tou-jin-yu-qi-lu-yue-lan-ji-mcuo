"""截断逆倾向加权（IPS）位置去偏重排引擎与零候选防除零离线评测指标。"""

from __future__ import annotations

import math
from typing import Any, Sequence

from seafood_recall_mesh.catch_query.contracts import NormalizedCatchQuery
from seafood_recall_mesh.debiased_fusion.contracts import (
    DebiasedCandidate,
    OfflineMetricsReport,
    RerankResult,
)
from seafood_recall_mesh.moratorium_fence.contracts import FenceBatchReport
from seafood_recall_mesh.oxygen_fulfill.contracts import (
    FulfillmentBatchReport,
    PitLotFeatures,
)
from seafood_recall_mesh.score_calibrator.contracts import CalibrationResult
from seafood_recall_mesh.score_calibrator.service import ScoreCalibratorService


def examination_propensity(position: int, decay_eta: float = 0.85) -> float:
    """计算首屏槽位检查倾向 p(k) = 1 / (1 + eta * ln(k))。"""
    pos = max(1, int(position))
    return 1.0 / (1.0 + max(0.0, float(decay_eta)) * math.log(float(pos)))


def compute_ips_ctr(
    pit: PitLotFeatures,
    decay_eta: float = 0.85,
    min_propensity_clip: float = 0.12,
    prior_alpha: float = 2.0,
    prior_beta: float = 18.0,
) -> tuple[float, float]:
    """基于 PIT 历史曝光日志计算截断逆倾向加权（IPS）去偏点击率及平均曝光倾向。"""
    if not pit.exposure_samples:
        base_ctr = prior_alpha / max(1e-9, prior_alpha + prior_beta)
        return base_ctr, 1.0

    weighted_clicks = 0.0
    total_impressions = 0.0
    propensity_weighted_sum = 0.0
    clip_floor = max(1e-4, float(min_propensity_clip))

    for sample in pit.exposure_samples:
        imp = float(max(0, sample.impressions))
        clk = float(max(0, sample.clicks))
        prop = max(clip_floor, examination_propensity(sample.position, decay_eta=decay_eta))
        inv_weight = 1.0 / prop
        weighted_clicks += clk * inv_weight
        total_impressions += imp
        propensity_weighted_sum += prop * imp

    ips_ctr = (weighted_clicks + prior_alpha) / max(1e-9, total_impressions + prior_alpha + prior_beta)
    avg_prop = (propensity_weighted_sum / total_impressions) if total_impressions > 0.0 else 1.0
    return max(0.0, min(1.0, ips_ctr)), max(clip_floor, min(1.0, avg_prop))


def evaluate_ranking_metrics(
    ranked_lot_ids: Sequence[str],
    relevant_lot_ids: Sequence[str],
    k: int = 10,
) -> OfflineMetricsReport:
    """计算 NDCG@k、MRR、Precision@k 与 Recall@k，严格防御空相关集/空候选 0/0 异常。"""
    top_k = max(1, int(k))
    rel_set = {str(x) for x in relevant_lot_ids if str(x).strip()}
    ranked = [str(x) for x in ranked_lot_ids][:top_k]

    if not rel_set:
        return OfflineMetricsReport(
            metric_status="EMPTY_RELEVANCE_SET",
            k=top_k,
            ndcg_at_k=0.0,
            mrr=0.0,
            precision_at_k=0.0,
            recall_at_k=0.0,
            relevant_count=0,
            ranked_count=len(ranked),
        )
    if not ranked:
        return OfflineMetricsReport(
            metric_status="EMPTY_RANKING_LIST",
            k=top_k,
            ndcg_at_k=0.0,
            mrr=0.0,
            precision_at_k=0.0,
            recall_at_k=0.0,
            relevant_count=len(rel_set),
            ranked_count=0,
        )

    dcg = 0.0
    hits = 0
    mrr = 0.0
    for idx, lot_id in enumerate(ranked):
        if lot_id in rel_set:
            hits += 1
            if mrr == 0.0:
                mrr = 1.0 / float(idx + 1)
            dcg += 1.0 / math.log2(float(idx + 2))

    ideal_hits = min(len(rel_set), top_k)
    idcg = sum(1.0 / math.log2(float(i + 2)) for i in range(ideal_hits))
    ndcg = (dcg / idcg) if idcg > 0.0 else 0.0
    precision = hits / float(len(ranked))
    recall = hits / float(len(rel_set))

    return OfflineMetricsReport(
        metric_status="COMPUTED",
        k=top_k,
        ndcg_at_k=ndcg,
        mrr=mrr,
        precision_at_k=precision,
        recall_at_k=recall,
        relevant_count=len(rel_set),
        ranked_count=len(ranked),
    )


class IpsDebiasedReranker:
    """融合校准召回分、IPS 去偏点击率与 PIT 成活率的重排引擎。"""

    def __init__(
        self,
        calibrator_service: ScoreCalibratorService,
        cfg: dict[str, Any] | None = None,
    ) -> None:
        conf = cfg or {}
        self._calibrator = calibrator_service
        self.decay_eta: float = float(conf.get("decay_eta", 0.85))
        self.min_propensity_clip: float = float(conf.get("min_propensity_clip", 0.12))
        self.fusion_weight: float = float(conf.get("fusion_weight", 0.50))
        self.ips_weight: float = float(conf.get("ips_weight", 0.30))
        self.survival_weight: float = float(conf.get("survival_weight", 0.20))
        w_total = self.fusion_weight + self.ips_weight + self.survival_weight
        if w_total > 0.0:
            self.fusion_weight /= w_total
            self.ips_weight /= w_total
            self.survival_weight /= w_total
        self.rerank_temperature: float = max(1e-6, float(conf.get("rerank_temperature", 0.55)))

    def rerank(
        self,
        query: NormalizedCatchQuery,
        calibration: CalibrationResult,
        fence: FenceBatchReport,
        fulfillment: FulfillmentBatchReport,
        policy_digest: str,
        stock_digest: str,
        cache_status: str,
        relevant_lot_ids: Sequence[str] = (),
    ) -> RerankResult:
        warnings = list(query.warnings)
        if fence.overlap_conflicts:
            warnings.append(f"MORATORIUM_WINDOW_OVERLAPS:{len(fence.overlap_conflicts)}")

        if not calibration.candidates:
            metrics = evaluate_ranking_metrics((), relevant_lot_ids, k=query.top_k)
            return RerankResult(
                query_id=query.query_id,
                as_of_ts=query.as_of_ts,
                status_code="NO_CANDIDATE_MATCH",
                cache_status=cache_status,
                policy_digest=policy_digest,
                stock_digest=stock_digest,
                ranked=(),
                metrics=metrics,
                status_message="双路召回无匹配货批，已安全返回空结果集",
                warnings=tuple(warnings),
            )

        if not fence.passed_lot_ids:
            metrics = evaluate_ranking_metrics((), relevant_lot_ids, k=query.top_k)
            return RerankResult(
                query_id=query.query_id,
                as_of_ts=query.as_of_ts,
                status_code="ALL_MORATORIUM_BLOCKED",
                cache_status=cache_status,
                policy_digest=policy_digest,
                stock_digest=stock_digest,
                ranked=(),
                metrics=metrics,
                status_message="全部候选货批命中禁渔期或限规格禁售令，零可售放行",
                warnings=tuple(warnings),
            )

        if not fulfillment.passed_lot_ids:
            metrics = evaluate_ranking_metrics((), relevant_lot_ids, k=query.top_k)
            return RerankResult(
                query_id=query.query_id,
                as_of_ts=query.as_of_ts,
                status_code="ALL_FULFILLMENT_REJECTED",
                cache_status=cache_status,
                policy_digest=policy_digest,
                stock_digest=stock_digest,
                ranked=(),
                metrics=metrics,
                status_message="通过禁渔门禁的货批均未满足活水溶氧/库存/配送半径约束",
                warnings=tuple(warnings),
            )

        cal_by_lot = {c.lot_id: c for c in calibration.candidates}
        fulfill_by_lot = fulfillment.verdict_by_lot()
        drafts: list[dict[str, Any]] = []

        for lot_id in fulfillment.passed_lot_ids:
            cal = cal_by_lot.get(lot_id)
            fv = fulfill_by_lot.get(lot_id)
            if cal is None or fv is None:
                continue
            ips_ctr, avg_prop = compute_ips_ctr(
                fv.pit_features,
                decay_eta=self.decay_eta,
                min_propensity_clip=self.min_propensity_clip,
            )
            base_score = (
                self.fusion_weight * cal.fused_score
                + self.ips_weight * ips_ctr
                + self.survival_weight * fv.pit_features.pit_survival_rate
            )
            # 池况风险（读数陈旧/适温偏离）只降排位、不取消资格：风险因子 ∈ (0,1]
            final_score = base_score * max(1e-9, fv.risk_factor)
            drafts.append(
                {
                    "lot_id": lot_id,
                    "fused_score": cal.fused_score,
                    "raw_pit_ctr": fv.pit_features.pit_raw_ctr,
                    "ips_debiased_ctr": ips_ctr,
                    "avg_propensity": avg_prop,
                    "pit_survival_rate": fv.pit_features.pit_survival_rate,
                    "risk_level": fv.risk_level,
                    "risk_factor": fv.risk_factor,
                    "final_score": final_score,
                    "distance_km": fv.distance_km,
                    "available_kg": fv.available_kg,
                }
            )

        drafts.sort(key=lambda d: (-d["final_score"], -d["ips_debiased_ctr"], d["lot_id"]))
        top_drafts = drafts[: query.top_k]
        probs = self._calibrator.softmax(
            [d["final_score"] for d in top_drafts],
            temperature=self.rerank_temperature,
        )

        ranked = tuple(
            DebiasedCandidate(
                lot_id=d["lot_id"],
                final_rank=idx + 1,
                fused_score=d["fused_score"],
                raw_pit_ctr=d["raw_pit_ctr"],
                ips_debiased_ctr=d["ips_debiased_ctr"],
                avg_propensity=d["avg_propensity"],
                pit_survival_rate=d["pit_survival_rate"],
                final_score=d["final_score"],
                final_prob=prob,
                distance_km=d["distance_km"],
                available_kg=d["available_kg"],
                risk_level=d["risk_level"],
                risk_factor=d["risk_factor"],
            )
            for idx, (d, prob) in enumerate(zip(top_drafts, probs))
        )
        metrics = evaluate_ranking_metrics(
            [c.lot_id for c in ranked],
            relevant_lot_ids,
            k=query.top_k,
        )
        status_code = "DEGRADED_PARTIAL" if query.ts_fallback_applied else "OK"
        msg = (
            "已采用默认履约时刻完成去偏重排"
            if query.ts_fallback_applied
            else f"已完成 IPS 位置去偏重排并放行 {len(ranked)} 批活鲜"
        )
        return RerankResult(
            query_id=query.query_id,
            as_of_ts=query.as_of_ts,
            status_code=status_code,
            cache_status=cache_status,
            policy_digest=policy_digest,
            stock_digest=stock_digest,
            ranked=ranked,
            metrics=metrics,
            status_message=msg,
            warnings=tuple(warnings),
        )
