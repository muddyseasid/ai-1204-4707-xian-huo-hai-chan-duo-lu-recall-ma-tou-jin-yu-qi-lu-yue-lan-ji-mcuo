"""M2 双路召回服务门面：加载目录、构建双索引并对外提供统一召回接口。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from seafood_recall_mesh.catch_query.contracts import NormalizedCatchQuery
from seafood_recall_mesh.catch_query.service import CatchQueryService
from seafood_recall_mesh.dual_retriever.contracts import DualRecallBundle, SeafoodLot
from seafood_recall_mesh.dual_retriever.index_engine import DualIndexEngine


class DualRetrieverService:
    """品种词法 BM25F 与活鲜属性向量双路召回服务。"""

    def __init__(
        self,
        lots: list[SeafoodLot],
        query_service: CatchQueryService,
        policy_config: dict[str, Any] | None = None,
    ) -> None:
        cfg = (policy_config or {}).get("bm25f", {})
        self._engine = DualIndexEngine(
            lots=lots,
            tokenizer=query_service.tokenize,
            bm25f_cfg=cfg,
        )

    @classmethod
    def from_catalog_file(
        cls,
        catalog_path: str | Path,
        query_service: CatchQueryService,
        policy_config: dict[str, Any] | None = None,
    ) -> DualRetrieverService:
        with Path(catalog_path).open("r", encoding="utf-8") as fh:
            raw_doc = json.load(fh)
        lots = [SeafoodLot.from_dict(item) for item in raw_doc.get("lots", [])]
        return cls(lots=lots, query_service=query_service, policy_config=policy_config)

    def recall(self, query: NormalizedCatchQuery, limit: int = 20) -> DualRecallBundle:
        """执行词法与属性向量双路召回。"""
        return self._engine.retrieve(query, limit=limit)

    def get_lot(self, lot_id: str) -> SeafoodLot | None:
        """按货批编号查询目录详情。"""
        return self._engine.lots_by_id.get(lot_id)

    def get_lots_map(self) -> dict[str, SeafoodLot]:
        """返回全量货批字典副本。"""
        return dict(self._engine.lots_by_id)
