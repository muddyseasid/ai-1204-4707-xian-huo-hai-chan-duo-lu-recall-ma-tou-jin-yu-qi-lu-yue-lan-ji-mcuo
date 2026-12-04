"""M3 分数校准融合服务门面：暴露校准接口与数值稳定 Softmax/LogSumExp 工具方法。"""

from __future__ import annotations

from typing import Any, Sequence

from seafood_recall_mesh.dual_retriever.contracts import DualRecallBundle
from seafood_recall_mesh.score_calibrator.calibrator import (
    HeteroScoreCalibrator,
    sanitize_scores,
    stable_logsumexp,
    stable_softmax,
)
from seafood_recall_mesh.score_calibrator.contracts import CalibrationResult


class ScoreCalibratorService:
    """异构多路召回分数校准融合服务。"""

    def __init__(self, policy_config: dict[str, Any] | None = None) -> None:
        cfg = (policy_config or {}).get("calibration", {})
        self._calibrator = HeteroScoreCalibrator(cfg)

    def calibrate_bundle(self, bundle: DualRecallBundle) -> CalibrationResult:
        """对双路召回包执行 RRF + 分位数尺度不变融合与稳定 Softmax 归一化。"""
        return self._calibrator.calibrate(bundle)

    def softmax(self, values: Sequence[float], temperature: float = 1.0) -> list[float]:
        """计算数值稳定 Softmax 概率分布。"""
        return stable_softmax(values, temperature=temperature)

    def logsumexp(self, values: Sequence[float], temperature: float = 1.0) -> float:
        """计算平移不变 LogSumExp。"""
        return stable_logsumexp(values, temperature=temperature)

    def sanitize(self, values: Sequence[float]) -> tuple[list[float], int]:
        """清洗 NaN / Inf 分数并返回替换数量。"""
        return sanitize_scores(values)
