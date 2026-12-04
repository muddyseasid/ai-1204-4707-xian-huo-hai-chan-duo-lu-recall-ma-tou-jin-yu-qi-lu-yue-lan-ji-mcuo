"""M2 品种词法 BM25F 倒排与冷链活鲜属性向量双路召回模块。"""

from seafood_recall_mesh.dual_retriever.contracts import (
    DualRecallBundle,
    RecallCandidate,
    SeafoodLot,
)
from seafood_recall_mesh.dual_retriever.service import DualRetrieverService

__all__ = [
    "DualRecallBundle",
    "DualRetrieverService",
    "RecallCandidate",
    "SeafoodLot",
]
