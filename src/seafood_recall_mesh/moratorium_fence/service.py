"""M4 禁渔期裁决服务门面：加载/发布通告、检测重叠窗并批量执行货批合规拦截。"""

from __future__ import annotations

from typing import Any, Sequence

from seafood_recall_mesh.catch_query.contracts import NormalizedCatchQuery
from seafood_recall_mesh.core.harbor_store import HarborStore
from seafood_recall_mesh.dual_retriever.contracts import SeafoodLot
from seafood_recall_mesh.moratorium_fence.contracts import (
    FenceBatchReport,
    MoratoriumOrder,
    WindowOverlapConflict,
)
from seafood_recall_mesh.moratorium_fence.fence_engine import (
    adjudicate_lot,
    detect_window_overlaps,
)


class MoratoriumFenceService:
    """海域禁渔期与限规格禁售裁决服务，依托 HarborStore 实现版本持久传播。"""

    def __init__(self, store: HarborStore) -> None:
        self._store = store

    def list_orders(self) -> tuple[MoratoriumOrder, ...]:
        raw_orders = self._store.list_active_moratorium_orders()
        return tuple(MoratoriumOrder.from_dict(item) for item in raw_orders)

    def publish_order(self, order_payload: dict[str, Any]) -> dict[str, Any]:
        """发布或升级禁渔通告，更新 SQLite 版本摘要并返回最新重叠检测结果。"""
        digests = self._store.upsert_moratorium_order(order_payload)
        overlaps = self.inspect_overlaps()
        return {
            "state_digests": digests,
            "overlap_count": len(overlaps),
            "overlap_conflicts": [c.to_dict() for c in overlaps],
        }

    def inspect_overlaps(
        self, orders: Sequence[MoratoriumOrder] | None = None
    ) -> tuple[WindowOverlapConflict, ...]:
        """检查当前生效禁渔通告集合中的所有半开时间窗重叠冲突。"""
        active_orders = self.list_orders() if orders is None else tuple(orders)
        return detect_window_overlaps(active_orders)

    def evaluate_lots(
        self,
        lots: Sequence[SeafoodLot],
        query: NormalizedCatchQuery,
        orders_override: Sequence[MoratoriumOrder] | None = None,
    ) -> FenceBatchReport:
        """在锁定履约时点对候选货批逐一执行禁渔裁决与重叠检测。"""
        active_orders = self.list_orders() if orders_override is None else tuple(orders_override)
        overlaps = detect_window_overlaps(active_orders)
        verdicts = tuple(adjudicate_lot(lot, active_orders, query.as_of_epoch) for lot in lots)
        passed = tuple(v.lot_id for v in verdicts if v.allowed)
        blocked = tuple(v.lot_id for v in verdicts if not v.allowed)
        digests = self._store.get_state_digests()
        return FenceBatchReport(
            as_of_ts=query.as_of_ts,
            policy_digest=digests["policy_digest"],
            passed_lot_ids=passed,
            blocked_lot_ids=blocked,
            verdicts=verdicts,
            overlap_conflicts=overlaps,
        )
