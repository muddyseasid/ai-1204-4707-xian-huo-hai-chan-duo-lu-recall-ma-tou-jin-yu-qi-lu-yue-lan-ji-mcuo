"""M5 活鲜充氧履约服务门面：更新码头库存快照、补报探头读数并评估候选池履约可行性与 PIT 特征。"""

from __future__ import annotations

from typing import Any, Sequence

from seafood_recall_mesh.catch_query.contracts import NormalizedCatchQuery
from seafood_recall_mesh.core.harbor_store import HarborStore
from seafood_recall_mesh.dual_retriever.contracts import SeafoodLot
from seafood_recall_mesh.moratorium_fence.contracts import FenceBatchReport
from seafood_recall_mesh.oxygen_fulfill.contracts import FulfillmentBatchReport
from seafood_recall_mesh.oxygen_fulfill.tank_engine import OxygenTankEngine


class OxygenFulfillService:
    """码头活水充氧池库存、探头读数 PIT 选读、配送半径过滤与 PIT 特征服务。"""

    def __init__(
        self,
        store: HarborStore,
        policy_config: dict[str, Any] | None = None,
    ) -> None:
        self._store = store
        cfg = (policy_config or {}).get("fulfillment", {})
        self._engine = OxygenTankEngine(cfg)

    def update_tank_stock(self, tank_payload: dict[str, Any]) -> dict[str, Any]:
        """更新码头活水池溶氧量/库存状态，同步追加探头读数并定点失效受影响缓存。"""
        digests = self._store.upsert_tank_stock(tank_payload)
        return {
            "state_digests": digests,
            "tank_id": tank_payload["tank_id"],
            "lot_id": tank_payload["lot_id"],
            "invalidated_cache_rows": digests.get("invalidated_cache_rows", 0),
        }

    def backfill_tank_reading(self, reading_payload: dict[str, Any]) -> dict[str, Any]:
        """补报一笔历史探头读数，仅使引用受影响货批的召回缓存失效重算。"""
        result = self._store.backfill_tank_reading(reading_payload)
        return {
            "state_digests": result,
            "tank_id": reading_payload["tank_id"],
            "lot_id": reading_payload["lot_id"],
            "invalidated_cache_rows": result.get("invalidated_cache_rows", 0),
        }

    def evaluate_candidates(
        self,
        lots: Sequence[SeafoodLot],
        query: NormalizedCatchQuery,
        fence_report: FenceBatchReport | None = None,
    ) -> FulfillmentBatchReport:
        """仅对通过禁渔期裁决的货批执行充氧池库存、冷链半径、PIT 读数风险分级与特征拼装。"""
        if fence_report is not None:
            allowed_set = set(fence_report.passed_lot_ids)
            target_lots = [lot for lot in lots if lot.lot_id in allowed_set]
        else:
            target_lots = list(lots)

        lot_ids = [lot.lot_id for lot in target_lots]
        lookback_sec = self._engine.pit_lookback_days * 86400
        pit_logs = self._store.query_pit_logs(
            lot_ids=lot_ids,
            as_of_epoch=query.as_of_epoch,
            lookback_seconds=lookback_sec,
        )
        pit_map = self._engine.assemble_pit_features(
            lot_ids=lot_ids,
            logs=pit_logs,
            as_of_ts=query.as_of_ts,
            as_of_epoch=query.as_of_epoch,
        )
        stock_map = self._store.get_tank_stock_map()
        # 严格 PIT 选读：只取 reading_epoch <= as_of_epoch 的最近一笔探头读数，
        # 晚于查询时刻采集的补报读数绝不会进入本次裁决
        reading_map = self._store.get_latest_tank_reading_map(query.as_of_epoch)
        verdicts = tuple(
            self._engine.evaluate_lot(
                lot=lot,
                tank_snapshot=stock_map.get(lot.lot_id),
                reading=reading_map.get(lot.lot_id),
                query=query,
                pit_features=pit_map[lot.lot_id],
            )
            for lot in target_lots
        )
        passed = tuple(v.lot_id for v in verdicts if v.fulfillable)
        rejected = tuple(v.lot_id for v in verdicts if not v.fulfillable)
        digests = self._store.get_state_digests()
        return FulfillmentBatchReport(
            as_of_ts=query.as_of_ts,
            stock_digest=digests["stock_digest"],
            passed_lot_ids=passed,
            rejected_lot_ids=rejected,
            verdicts=verdicts,
        )
