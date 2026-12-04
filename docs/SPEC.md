# 契约规范与数据字典 (`SPEC.md`)

## 1. 业务链路与跨模块版本传播

买家鲜活海产检索请求按固定顺序流经 7 个独立子包：

1. `catch_query`：完成俗名归一（如「大黄花」→「大黄鱼」、「红膏蟹」→「三疣梭子蟹」、「花龙」→「锦绣龙虾」）、克重规格抽取、海域映射、8 维冷链属性意图向量构造与履约时点 `as_of_ts` 锁定。
2. `dual_retriever`：执行多字段加权 BM25F 词法检索与 8 维冷链活鲜属性余弦向量召回，保留原始异构尺度分数。
3. `score_calibrator`：通过 RRF + 经验分位数实现正倍缩放不变融合，并使用平移不变 LogSumExp 与 Softmax 生成有限归一化概率。
4. `moratorium_fence`：读取 SQLite 活跃禁渔通告，按 `[start_epoch, end_epoch)` 半开时间窗过滤，并用显式优先级全序键 `(-priority, action_severity, -version, order_id)` 完成规则顺序无关裁决，同时输出重叠窗口冲突清单。
5. `oxygen_fulfill`：读取码头活水充氧池实时快照与带采集时刻的探头读数时序，按 `reading_epoch <= as_of_epoch` 严格 Point-in-Time 选读最近一笔读数（晚于查询时刻采集的补报读数不改变当时裁决）；校验池状态、溶氧量、最小起订库存、读数时效与暂养适温区间，并据此做履约风险分级（正常/降权/拒绝）与续航折减，结合 Haversine 冷链配送半径输出裁决；按 `event_epoch <= as_of_epoch` 严格回溯历史成活率与曝光日志。
6. `debiased_fusion`：基于 PIT 曝光样本计算截断 IPS 去偏点击率（$p_k = 1 / (1 + \eta \ln k)$），融合校准召回分、PIT 成活率与池况风险因子执行重排；查询/写入绑定 `(query_fingerprint, as_of_ts)` 的版本化缓存，缓存失效通过显式 `is_stale` 标记按受影响货批定点传播；对空候选或空相关集返回显式状态码。
7. `harbor_evidence`：汇总各跳候选折损数量、禁渔与充氧拦截原因码统计，并将每个货批实际采用的探头读数证据（采集时刻、时效、适温偏离、风险等级）写入审计单，生成带 SHA-256 校验码的 `HarborAuditReceipt` 并落库。

当任一入口调用 `moratorium_fence.publish_order`、`oxygen_fulfill.update_tank_stock` 或 `oxygen_fulfill.backfill_tank_reading` 时，`HarborStore` 原子刷新 `policy_digest` 或 `stock_digest`（库存摘要纳入探头读数时序）。池况变更只把 `affected_lot_ids` 命中受影响货批的 `recall_cache` 记录定点标记为陈旧，其它货批的缓存保持命中；策略变更则按摘要将不匹配的缓存标记陈旧。后续检索对陈旧缓存自动触发 `CACHE_INVALIDATED_VERSION_CHANGE` 并基于最新状态重算。

## 2. SQLite WAL 数据表字典

| 表名 | 主键 | 核心字段 | 用途 |
| --- | --- | --- | --- |
| `moratorium_orders` | `(order_id, version)` | `sea_zone`, `species_scope_json`, `origin_scope_json`, `gear_scope_json`, `min_weight_g`, `action`, `reason_code`, `priority`, `start_epoch`, `end_epoch`, `active` | 存储多版本禁渔/限规格/持证豁免通告 |
| `pier_tank_stocks` | `tank_id` (`lot_id` 唯一) | `available_kg`, `oxygen_mg_l`, `water_temp_c`, `tank_status`, `stock_version`, `updated_at` | 存储码头活水充氧池实时库存与溶氧状态（最新快照） |
| `pier_tank_readings` | `reading_id` | `tank_id`, `lot_id`, `reading_ts`, `reading_epoch`, `oxygen_mg_l`, `water_temp_c`, `tank_status`, `backfilled`, `received_at` | 存储带采集时刻的探头读数时序，支持严格 PIT 选读（`reading_epoch <= as_of_epoch`）与延迟补报 |
| `survival_exposure_logs` | `log_id` | `lot_id`, `event_ts`, `event_epoch`, `position`, `impressions`, `clicks`, `dispatched_kg`, `survived_kg`, `transit_loss_rate` | 存储带时间戳的历史曝光点击与成活率日志，支持 PIT 索引查询 |
| `recall_cache` | `cache_key` | `query_fingerprint`, `as_of_ts`, `policy_digest`, `stock_digest`, `payload_json`, `is_stale`, `affected_lot_ids` | 存储绑定查询指纹/时点的版本化召回结果缓存；`affected_lot_ids` 记录候选货批，供池况变更定点失效 |
| `audit_receipts` | `receipt_id` | `query_id`, `as_of_ts`, `status_code`, `policy_digest`, `stock_digest`, `checksum_sha256`, `receipt_json` | 存储带完整性校验摘要的履约过滤审计单 |
| `mesh_state_meta` | `meta_key` | `meta_value`, `updated_at` | 记录 `policy_revision`、`stock_revision`、`policy_digest`、`stock_digest` |

## 3. 状态码与拦截原因码字典

### 重排安全状态码 (`status_code`)
- `OK`：正常放行至少 1 批合规活鲜货批。
- `DEGRADED_PARTIAL`：请求缺失或格式异常的 `as_of` 时间戳已回退至默认履约时点并完成部分放行。
- `NO_CANDIDATE_MATCH`：双路召回无匹配货批，安全返回空列表。
- `ALL_MORATORIUM_BLOCKED`：全部召回货批被禁渔/限规格/赤潮通告拦截，零可售放行。
- `ALL_FULFILLMENT_REJECTED`：通过禁渔门禁的货批全部因溶氧不足、池过期、库存短缺或超配送半径被过滤。

### 缓存状态码 (`cache_status`)
- `CACHE_HIT`：命中与当前 `policy_digest` 及 `stock_digest` 一致的最新缓存。
- `CACHE_MISS`：首次查询未命中缓存，计算后写入。
- `CACHE_INVALIDATED_VERSION_CHANGE`：检测到同查询旧版本缓存但策略或库存摘要已变更，自动清理并重算。
- `CACHE_BYPASS`：调用方显式关闭缓存读取。

### 禁渔与充氧拦截原因码 (`reason_code`)
- `MORATORIUM_ZONE_BAN`：海域伏季休渔总禁捕令拦截。
- `SIZE_UNDER_LIMIT`：单尾/单只克重低于法定最小可上市规格。
- `RED_TIDE_CLOSURE`：赤潮应急封港最高优先级禁售令。
- `SPECIES_EXTENDED_BAN`：重点品种延后开渔专项禁捕令。
- `PERMIT_EXEMPT_PASS` / `HOOK_GEAR_EXEMPT`：持证网箱养殖或传统钓具豁免放行。
- `OXYGEN_LOW` / `TANK_EXPIRED` / `TANK_DEGRADED` / `TANK_OFFLINE` / `STOCK_SHORTAGE` / `OUT_OF_RADIUS` / `ENDURANCE_EXCEEDED`：活水充氧池履约硬约束拒绝码。
- `TANK_READING_UNAVAILABLE`：查询时刻无任何满足 `reading_epoch <= as_of_epoch` 的探头读数，禁止凭空沿用未来/旧读数放行。
- `TANK_READING_STALE`：最近一笔可用读数滞后超过 `reading_stale_max_hours` 时效阈值，保留资格但排位降权并折减续航。
- `WATER_TEMP_OUT_OF_RANGE`：水温偏离暂养适温区间 `[water_temp_suitable_min_c, water_temp_suitable_max_c]`，保留资格但排位降权。
- `WATER_TEMP_HIGH`：水温越过 `water_temp_hard_limit_c` 硬上限，直接拒绝。
- `ENDURANCE_RISK_EXCEEDED`：在途时长超过按读数时效/适温风险折减后的可承诺续航，存在撑不到送达风险而拒绝。

### 池况风险等级 (`risk_level`)
- `normal`：读数新鲜且处于适温区间，风险因子 `risk_factor = 1.0`，不做排位惩罚。
- `demoted`：读数超时效或水温偏离适温区间（未硬超限），保留召回资格，`risk_factor < 1.0` 降低重排位次并折减续航，避免整池下架断掉近程供给。
- `rejected`：无 PIT 读数、池状态不可售（expired/offline/degraded）、溶氧不足、水温硬超限、库存不足、超半径或续航不达标，取消召回资格。

## 4. HTTP API 与 CLI 接口

- `GET /healthz`：健康检查与当前版本摘要。
- `GET /routes`：列出全部 HTTP 路由清单。
- `GET /api/state/version`：读取最新策略/库存版本号与摘要。
- `GET /api/moratorium/overlaps`：返回全部半开时间窗重叠冲突。
- `POST /api/recall`：执行多路召回与履约拦截流水线。
- `POST /api/moratorium/orders`：发布或升级禁渔通告并触发缓存失效。
- `POST /api/tanks/stock`：更新码头充氧池库存与溶氧状态（同步追加探头读数）并触发受影响缓存定点失效。
- `POST /api/tanks/readings/backfill`：补报一笔历史探头读数，仅使引用受影响货批的召回缓存失效重算。
- `GET /api/audits` / `GET /api/audit/{receipt_id}`：列出或核验履约审计单（含各货批采用的探头读数证据）。
- CLI 子命令：`demo`、`degraded`、`recall`、`update-ban`、`update-stock`、`backfill-reading`、`audit`。
