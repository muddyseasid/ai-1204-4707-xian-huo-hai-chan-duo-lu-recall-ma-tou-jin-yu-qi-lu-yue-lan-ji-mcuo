# 鲜活海产多路召回与码头禁渔期履约拦截引擎 — 工程深度登记

- 领域：AI/ML - 搜索与推荐
- 规模：精简
- 运行形态：CLI/API（纯 Python 3.11 标准库，SQLite WAL 版本化状态持久化）
- 主业务对象与产出：鲜活海产买家检索流 → 校准融合候选池与禁渔活鲜履约过滤单

## 功能模块

| 编号 | 模块名称 | 核心职责 | 核心文件 | 独立测试 |
| --- | --- | --- | --- | --- |
| M1 | 查询解析与时点锁定 (`catch_query`) | 买家品种俗名归一、海域与克重规格解析、冷链意图向量构造与履约时点锁定 | `src/seafood_recall_mesh/catch_query/contracts.py` `src/seafood_recall_mesh/catch_query/parser.py` `src/seafood_recall_mesh/catch_query/service.py` | `tests/test_catch_query.py` |
| M2 | 词法与属性双路召回 (`dual_retriever`) | 多字段加权 BM25F 词法倒排与 8 维活鲜冷链属性余弦向量双路召回 | `src/seafood_recall_mesh/dual_retriever/contracts.py` `src/seafood_recall_mesh/dual_retriever/index_engine.py` `src/seafood_recall_mesh/dual_retriever/service.py` | `tests/test_dual_retriever.py` |
| M3 | 异构分数校准融合 (`score_calibrator`) | RRF 与经验分位数尺度不变融合、极端分数平移不变 LogSumExp 与 Softmax 归一化 | `src/seafood_recall_mesh/score_calibrator/contracts.py` `src/seafood_recall_mesh/score_calibrator/calibrator.py` `src/seafood_recall_mesh/score_calibrator/service.py` | `tests/test_score_calibrator.py` |
| M4 | 禁渔期多令优先级裁决 (`moratorium_fence`) | 半开时间窗 `[start, end)` 判定、多条禁渔/限规格/豁免令顺序无关显式优先级仲裁与重叠检测 | `src/seafood_recall_mesh/moratorium_fence/contracts.py` `src/seafood_recall_mesh/moratorium_fence/fence_engine.py` `src/seafood_recall_mesh/moratorium_fence/service.py` | `tests/test_moratorium_fence.py` |
| M5 | 活水充氧池履约与时点特征 (`oxygen_fulfill`) | 码头活水充氧池探头读数严格 PIT 选读、读数时效/暂养适温风险分级与续航折减、溶氧与库存硬过滤、Haversine 配送半径校验与严格 Point-in-Time 成活率特征回溯 | `src/seafood_recall_mesh/oxygen_fulfill/contracts.py` `src/seafood_recall_mesh/oxygen_fulfill/tank_engine.py` `src/seafood_recall_mesh/oxygen_fulfill/service.py` | `tests/test_oxygen_fulfill.py` `tests/test_tank_reading_risk.py` |
| M6 | 位置去偏重排与版本缓存 (`debiased_fusion`) | 截断 IPS 曝光位置倾向去偏重排、全拦截/零命中防除零安全状态码与策略/库存版本缓存失效 | `src/seafood_recall_mesh/debiased_fusion/contracts.py` `src/seafood_recall_mesh/debiased_fusion/reranker.py` `src/seafood_recall_mesh/debiased_fusion/service.py` | `tests/test_debiased_fusion.py` |
| M7 | 多跳归因与履约审计单 (`harbor_evidence`) | 多跳候选漏斗折损统计、禁渔/缺氧拦截原因码清单与 SHA-256 可复核审计单持久化 | `src/seafood_recall_mesh/harbor_evidence/contracts.py` `src/seafood_recall_mesh/harbor_evidence/auditor.py` `src/seafood_recall_mesh/harbor_evidence/service.py` | `tests/test_harbor_evidence.py` |

## 陷阱登记

| 编号 | 陷阱说明 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-19 | 多条海域禁渔/限捕规格/养殖豁免规则同时命中同一货批，按显式优先级与保守拦截规则仲裁，打乱规则顺序结果严格不变 | `src/seafood_recall_mesh/moratorium_fence/fence_engine.py` | `tests/test_moratorium_fence.py::TestMoratoriumFence::test_trap19_priority_adjudication_order_independent` |
| TRAP-23 | 禁渔期半开时间窗 `[start_at, end_at)` 边界精确判定，休渔首秒生效、开渔首秒 `end_at` 立即放行不误杀 | `src/seafood_recall_mesh/moratorium_fence/fence_engine.py` | `tests/test_moratorium_fence.py::TestMoratoriumFence::test_trap23_half_open_window_opening_second_released` |
| TRAP-25 | 多版本及跨通告禁渔生效时间窗重叠检测与冲突分类标记，首尾相接半开区间不误报 | `src/seafood_recall_mesh/moratorium_fence/fence_engine.py` | `tests/test_moratorium_fence.py::TestMoratoriumFence::test_trap25_overlapping_window_detection_and_adjacent_non_overlap` |
| TRAP-31 | 极端分数（`+/-1e300`、`NaN`、`+/-Inf`）输入下平移不变 LogSumExp 与 Softmax 数值稳定、无溢出且概率和为 1 | `src/seafood_recall_mesh/score_calibrator/calibrator.py` | `tests/test_score_calibrator.py::TestScoreCalibrator::test_trap31_extreme_scores_softmax_and_logsumexp` |
| TRAP-42 | 历史成活率与点击率特征按请求时刻 `event_epoch <= as_of_epoch` 严格 Point-in-Time 回溯，修改未来日志绝不改变当前特征 | `src/seafood_recall_mesh/oxygen_fulfill/tank_engine.py` `src/seafood_recall_mesh/core/harbor_store.py` | `tests/test_oxygen_fulfill.py::TestOxygenFulfill::test_trap42_pit_features_immune_to_future_log_mutations` |
| TRAP-43 | 全禁渔拦截、零候选匹配及空相关集评测指标严防 `0/0` 异常并返回显式业务状态码与指标状态 | `src/seafood_recall_mesh/debiased_fusion/reranker.py` | `tests/test_debiased_fusion.py::TestDebiasedFusion::test_trap43_all_moratorium_blocked_returns_explicit_status_code` |
| TRAP-50 | BM25F 词法分与属性余弦分异构尺度经 RRF/分位数校准融合（放大单路常数倍排序不变）并叠加截断 IPS 缓解首屏位置偏差 | `src/seafood_recall_mesh/score_calibrator/calibrator.py` `src/seafood_recall_mesh/debiased_fusion/reranker.py` | `tests/test_score_calibrator.py::TestScoreCalibrator::test_trap50_scale_invariance_bm25_and_cosine` `tests/test_debiased_fusion.py::TestDebiasedFusion::test_trap50_ips_debiasing_promotes_low_slot_lot_over_top_slot_bias` |
| TRAP-54 | 禁渔通告升级或码头活水池库存/溶氧变更触发 SQLite 版本摘要刷新，自动拒绝陈旧召回缓存并重算 | `src/seafood_recall_mesh/core/harbor_store.py` `src/seafood_recall_mesh/debiased_fusion/service.py` | `tests/test_debiased_fusion.py::TestDebiasedFusion::test_trap54_cache_invalidated_after_moratorium_version_update` |
| TRAP-58 | 探头延迟导致最近读数超过时效阈值时，不再无条件沿用旧读数；健康但陈旧的池况保留召回资格并降权（demoted）而非整池下架，无任何 PIT 读数时保守拒绝 | `src/seafood_recall_mesh/oxygen_fulfill/tank_engine.py` `src/seafood_recall_mesh/core/harbor_store.py` | `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap58_stale_reading_demotes_but_keeps_near_range_supply` `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap58_no_pit_reading_rejects_instead_of_blindly_reusing_old_value` |
| TRAP-59 | 水温偏离暂养适温区间时按履约风险调整召回资格与排位（区间外降权、越过硬上限直接拒绝），并折减可承诺续航避免放出撑不到送达的货 | `src/seafood_recall_mesh/oxygen_fulfill/tank_engine.py` | `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap59_water_temp_out_of_range_demotes_ranking` `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap59_water_temp_hard_limit_rejects` |
| TRAP-60 | 探头读数按 `reading_epoch <= as_of_epoch` 严格 Point-in-Time 选读；晚于查询时刻采集的补报读数绝不改变当时裁决，历史读数补报对更晚查询可见 | `src/seafood_recall_mesh/core/harbor_store.py` `src/seafood_recall_mesh/oxygen_fulfill/service.py` | `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap60_late_backfilled_reading_does_not_change_past_verdict` `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap60_backfilled_past_reading_is_adopted_at_later_query` |
| TRAP-61 | 池况补报仅将 `affected_lot_ids` 命中受影响货批的召回缓存定点标记陈旧并失效重算，不含该货批的查询缓存保持 CACHE_HIT（边界安全 token 匹配，防编号前缀误伤） | `src/seafood_recall_mesh/core/harbor_store.py` | `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap61_backfill_only_invalidates_affected_lot_cache` |
| TRAP-62 | 改判后审计单 `tank_reading_evidence` 可逐货批复核实际采用的探头读数（采集时刻、滞后时长、适温偏离、风险等级、是否补报），且 SHA-256 校验保持一致 | `src/seafood_recall_mesh/harbor_evidence/auditor.py` | `tests/test_tank_reading_risk.py::TestTankReadingPitAndRisk::test_trap62_audit_receipt_records_adopted_reading_evidence` |

## 架构约束与依赖拓扑

- 模块间依赖构成严格有向无环图（DAG）：`catch_query` → `dual_retriever` → `score_calibrator`；`moratorium_fence` → `oxygen_fulfill` → `debiased_fusion` → `harbor_evidence`。
- 跨模块交互仅通过各子包公开门面（`__init__.py`、`contracts.py`、`service.py`），无任何跨包私有算法文件穿透。
- 状态持久化集中于 `src/seafood_recall_mesh/core/harbor_store.py`（SQLite WAL 模式），每次发布禁渔通告或变更充氧池库存都会原子递增版本号并更新 SHA-256 摘要，驱动下游缓存失效与审计单版本追踪。
