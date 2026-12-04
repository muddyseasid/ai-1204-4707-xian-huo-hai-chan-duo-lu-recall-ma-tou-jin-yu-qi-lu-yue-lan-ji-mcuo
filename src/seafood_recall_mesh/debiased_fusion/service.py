"""M6 去偏重排服务门面：集成版本化召回缓存校验、陈旧失效重算与防除零评测指标。"""

from __future__ import annotations

from typing import Any, Sequence

from seafood_recall_mesh.catch_query.contracts import NormalizedCatchQuery
from seafood_recall_mesh.core.harbor_store import HarborStore
from seafood_recall_mesh.debiased_fusion.contracts import OfflineMetricsReport, RerankResult
from seafood_recall_mesh.debiased_fusion.reranker import (
    IpsDebiasedReranker,
    compute_ips_ctr,
    evaluate_ranking_metrics,
    examination_propensity,
)
from seafood_recall_mesh.moratorium_fence.contracts import FenceBatchReport
from seafood_recall_mesh.oxygen_fulfill.contracts import (
    FulfillmentBatchReport,
    PitLotFeatures,
)
from seafood_recall_mesh.score_calibrator.contracts import CalibrationResult
from seafood_recall_mesh.score_calibrator.service import ScoreCalibratorService


class DebiasedFusionService:
    """位置倾向去偏重排与版本感知召回缓存服务。"""

    def __init__(
        self,
        store: HarborStore,
        calibrator_service: ScoreCalibratorService,
        policy_config: dict[str, Any] | None = None,
    ) -> None:
        self._store = store
        cfg = (policy_config or {}).get("ips", {})
        self._reranker = IpsDebiasedReranker(calibrator_service=calibrator_service, cfg=cfg)

    def lookup_cache(self, query: NormalizedCatchQuery) -> tuple[RerankResult | None, str]:
        """按查询指纹、履约时刻及最新策略/库存摘要检查缓存，版本漂移时自动失效。"""
        cached_dict, cache_status = self._store.get_recall_cache(
            query_fingerprint=query.query_fingerprint,
            as_of_ts=query.as_of_ts,
        )
        if cached_dict is not None:
            return RerankResult.from_dict(cached_dict, cache_status="CACHE_HIT"), "CACHE_HIT"
        return None, cache_status

    def rerank_and_cache(
        self,
        query: NormalizedCatchQuery,
        calibration: CalibrationResult,
        fence: FenceBatchReport,
        fulfillment: FulfillmentBatchReport,
        cache_status: str = "CACHE_MISS",
        relevant_lot_ids: Sequence[str] = (),
        use_cache: bool = True,
    ) -> RerankResult:
        """执行 IPS 去偏重排，并将结果绑定当前策略与库存版本摘要写入 SQLite 缓存。"""
        digests = self._store.get_state_digests()
        result = self._reranker.rerank(
            query=query,
            calibration=calibration,
            fence=fence,
            fulfillment=fulfillment,
            policy_digest=digests["policy_digest"],
            stock_digest=digests["stock_digest"],
            cache_status=cache_status,
            relevant_lot_ids=relevant_lot_ids,
        )
        if use_cache:
            affected_lot_ids = tuple(v.lot_id for v in fulfillment.verdicts)
            self._store.put_recall_cache(
                query_fingerprint=query.query_fingerprint,
                as_of_ts=query.as_of_ts,
                payload=result.to_dict(),
                affected_lot_ids=affected_lot_ids,
            )
        return result

    def compute_metrics(
        self,
        ranked_lot_ids: Sequence[str],
        relevant_lot_ids: Sequence[str],
        k: int = 10,
    ) -> OfflineMetricsReport:
        """计算防除零离线排序评测指标。"""
        return evaluate_ranking_metrics(ranked_lot_ids, relevant_lot_ids, k=k)

    def ips_estimate(self, pit: PitLotFeatures) -> tuple[float, float]:
        """计算单个货批的截断 IPS 去偏点击率与平均检查倾向。"""
        return compute_ips_ctr(
            pit,
            decay_eta=self._reranker.decay_eta,
            min_propensity_clip=self._reranker.min_propensity_clip,
        )

    def propensity_at(self, position: int) -> float:
        """返回指定展示槽位的检查倾向值。"""
        return examination_propensity(position, decay_eta=self._reranker.decay_eta)
