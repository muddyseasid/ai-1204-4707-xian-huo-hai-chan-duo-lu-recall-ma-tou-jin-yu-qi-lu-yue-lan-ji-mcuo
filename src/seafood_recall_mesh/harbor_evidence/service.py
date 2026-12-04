"""M7 审计与端到端编排服务门面：串联 M1..M6 流水线、落库审计单并提供复核查询。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from seafood_recall_mesh.catch_query.contracts import CatchQueryRequest
from seafood_recall_mesh.catch_query.service import CatchQueryService
from seafood_recall_mesh.core.harbor_store import HarborStore, load_policy_config
from seafood_recall_mesh.debiased_fusion.service import DebiasedFusionService
from seafood_recall_mesh.dual_retriever.service import DualRetrieverService
from seafood_recall_mesh.harbor_evidence.auditor import HarborAuditor, verify_receipt_integrity
from seafood_recall_mesh.harbor_evidence.contracts import (
    HarborAuditReceipt,
    MeshExecutionEnvelope,
)
from seafood_recall_mesh.moratorium_fence.service import MoratoriumFenceService
from seafood_recall_mesh.oxygen_fulfill.service import OxygenFulfillService
from seafood_recall_mesh.score_calibrator.service import ScoreCalibratorService


class HarborEvidenceService:
    """负责多跳履约归因审计单生成与 M1..M7 端到端查询流水线调度。"""

    def __init__(
        self,
        store: HarborStore,
        query_service: CatchQueryService,
        retriever_service: DualRetrieverService,
        calibrator_service: ScoreCalibratorService,
        fence_service: MoratoriumFenceService,
        fulfill_service: OxygenFulfillService,
        fusion_service: DebiasedFusionService,
    ) -> None:
        self.store = store
        self.query_service = query_service
        self.retriever_service = retriever_service
        self.calibrator_service = calibrator_service
        self.fence_service = fence_service
        self.fulfill_service = fulfill_service
        self.fusion_service = fusion_service
        self._auditor = HarborAuditor()

    @classmethod
    def build_default(
        cls,
        db_path: str | Path,
        sample_dir: str | Path | None = None,
        policy_path: str | Path | None = None,
    ) -> HarborEvidenceService:
        """从策略文件与样例目录构造并初始化完整的 M1..M7 引擎实例。"""
        root = Path(__file__).resolve().parents[3]
        sdir = Path(sample_dir) if sample_dir is not None else (root / "sample_data")
        policy = load_policy_config(policy_path)
        store = HarborStore(db_path)
        catalog_file = sdir / "pier_seafood_catalog.json"
        orders_file = sdir / "moratorium_orders_initial.json"
        store.bootstrap_from_files(catalog_file, orders_file)

        q_svc = CatchQueryService(policy)
        r_svc = DualRetrieverService.from_catalog_file(catalog_file, q_svc, policy)
        c_svc = ScoreCalibratorService(policy)
        f_svc = MoratoriumFenceService(store)
        o_svc = OxygenFulfillService(store, policy)
        d_svc = DebiasedFusionService(store, c_svc, policy)
        return cls(
            store=store,
            query_service=q_svc,
            retriever_service=r_svc,
            calibrator_service=c_svc,
            fence_service=f_svc,
            fulfill_service=o_svc,
            fusion_service=d_svc,
        )

    def execute_query(
        self,
        request: CatchQueryRequest | dict[str, Any],
        use_cache: bool = True,
    ) -> MeshExecutionEnvelope:
        """执行从买家检索到可复核履约审计单的完整多跳流水线。"""
        if isinstance(request, dict):
            norm_query = self.query_service.normalize_from_dict(request)
            relevant_ids = tuple(str(x) for x in request.get("relevant_lot_ids", ()))
        else:
            norm_query = self.query_service.normalize(request)
            relevant_ids = request.relevant_lot_ids

        cached_result = None
        cache_status = "CACHE_BYPASS"
        if use_cache:
            cached_result, cache_status = self.fusion_service.lookup_cache(norm_query)

        if cached_result is not None:
            receipt = self._auditor.build_receipt(
                query=norm_query,
                recall_bundle=None,
                calibration=None,
                fence=None,
                fulfillment=None,
                rerank=cached_result,
            )
            self.store.save_audit_receipt(receipt.to_dict())
            return MeshExecutionEnvelope(
                query=norm_query.to_dict(),
                recall_summary={"served_from_cache": True},
                calibration_summary={"served_from_cache": True},
                moratorium_report={"served_from_cache": True, "policy_digest": cached_result.policy_digest},
                fulfillment_report={"served_from_cache": True, "stock_digest": cached_result.stock_digest},
                rerank_result=cached_result.to_dict(),
                audit_receipt=receipt,
            )

        recall_bundle = self.retriever_service.recall(norm_query, limit=max(20, norm_query.top_k * 2))
        calibration = self.calibrator_service.calibrate_bundle(recall_bundle)
        lots_map = self.retriever_service.get_lots_map()
        candidate_lots = [
            lots_map[c.lot_id] for c in calibration.candidates if c.lot_id in lots_map
        ]
        fence_report = self.fence_service.evaluate_lots(candidate_lots, norm_query)
        fulfill_report = self.fulfill_service.evaluate_candidates(
            candidate_lots, norm_query, fence_report=fence_report
        )
        rerank_result = self.fusion_service.rerank_and_cache(
            query=norm_query,
            calibration=calibration,
            fence=fence_report,
            fulfillment=fulfill_report,
            cache_status=cache_status if use_cache else "CACHE_BYPASS",
            relevant_lot_ids=relevant_ids,
            use_cache=use_cache,
        )
        receipt = self._auditor.build_receipt(
            query=norm_query,
            recall_bundle=recall_bundle,
            calibration=calibration,
            fence=fence_report,
            fulfillment=fulfill_report,
            rerank=rerank_result,
        )
        self.store.save_audit_receipt(receipt.to_dict())
        return MeshExecutionEnvelope(
            query=norm_query.to_dict(),
            recall_summary=recall_bundle.to_dict(),
            calibration_summary=calibration.to_dict(),
            moratorium_report=fence_report.to_dict(),
            fulfillment_report=fulfill_report.to_dict(),
            rerank_result=rerank_result.to_dict(),
            audit_receipt=receipt,
        )

    def get_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        return self.store.get_audit_receipt(receipt_id)

    def list_receipts(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.store.list_audit_receipts(limit=limit)

    def verify_receipt(self, receipt: HarborAuditReceipt | dict[str, Any]) -> bool:
        data = receipt.to_dict() if isinstance(receipt, HarborAuditReceipt) else receipt
        return verify_receipt_integrity(data)
