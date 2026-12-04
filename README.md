> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 鲜活海产多路召回与码头禁渔期履约拦截引擎 (`seafood_recall_mesh`)

纯 Python 3.11 标准库实现的鲜活海产搜索召回与码头履约合规引擎，围绕「鲜活海产买家检索流 → 校准融合候选池与禁渔活鲜履约过滤单」构建 7 个物理隔离的业务子包与 SQLite WAL 版本化状态存储。

## 核心能力

1. **查询解析与时点锁定 (`catch_query`)**：处理海产地方俗名归一、海域/规格范围提取、配送半径解析与履约请求时点锁定。
2. **双路召回索引 (`dual_retriever`)**：基于多字段加权 BM25F 词法倒排与 8 维活鲜冷链属性余弦向量双路召回候选货批。
3. **异构分数校准与数值稳定融合 (`score_calibrator`)**：采用 RRF 与经验分位数校准消除异构量纲敏感性，并通过平移不变 LogSumExp/Softmax 防止极端分数溢出。
4. **海域禁渔期与多令优先级裁决 (`moratorium_fence`)**：支持半开时间窗 `[start, end)` 精确开渔放行、多条禁渔/限规格/养殖豁免令的顺序无关显式优先级裁决，以及跨版本生效窗重叠冲突检测。
5. **码头活水充氧池履约与防穿越特征 (`oxygen_fulfill`)**：对带采集时刻的探头读数按 `reading_epoch <= as_of_epoch` 严格 Point-in-Time 选读，校验读数时效与暂养适温区间并做风险分级（正常/降权/拒绝）与续航折减，结合溶氧量、可用活鲜重量、冷链配送半径输出裁决，并严格回溯历史成活率与曝光特征。
6. **位置倾向去偏重排与版本缓存失效 (`debiased_fusion`)**：引入截断逆倾向加权（IPS）缓解首屏曝光位置偏差，融合池况风险因子调整排位，对全拦截/零命中返回显式安全状态码；禁渔令变更按摘要失效缓存，池况补报仅定点失效引用受影响货批的缓存。
7. **多跳漏斗归因与履约审计单 (`harbor_evidence`)**：追踪各环节候选折损原因码，并将每个货批实际采用的探头读数证据写入审计单，生成带 SHA-256 校验摘要的可复核审计单并持久化至 SQLite WAL。

## 快速运行

无需安装任何第三方依赖，直接使用 Python 3.11+ 运行：

```bash
# 1. 运行标准场景演示（双路召回 + 禁渔裁决 + 缓存命中 + 版本更新自动失效）
PYTHONPATH=src python3 -m seafood_recall_mesh.cli demo

# 2. 运行脏数据与降级场景演示（全禁渔拦截、溶氧告警、未来数据防穿越、重叠通告检测）
PYTHONPATH=src python3 -m seafood_recall_mesh.cli degraded

# 3. 执行单次买家检索
PYTHONPATH=src python3 -m seafood_recall_mesh.cli recall --query "东海 大黄花 500-900g 活鲜" --as-of "2026-06-15T08:00:00Z"

# 3.1 补报一笔历史探头读数（仅定点失效引用该货批的召回缓存，不波及其它查询）
PYTHONPATH=src python3 -m seafood_recall_mesh.cli backfill-reading \
  --tank-id TANK-ND-B2 --lot-id LOT-ND-002 \
  --reading-ts 2026-06-15T07:50:00Z --oxygen-mg-l 7.0 --water-temp-c 17.5

# 4. 启动 HTTP 诊断与业务 API 服务（默认端口 8000）
PYTHONPATH=src python3 -m seafood_recall_mesh.server --host 0.0.0.0 --port 8000

# 5. 运行全量单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

## 容器运行

```bash
docker compose up --build
curl http://127.0.0.1:18207/healthz
curl http://127.0.0.1:18207/routes
```

## 文档索引

- 深度设计与陷阱登记：[docs/DEPTH.md](docs/DEPTH.md)
- 模块契约与数据字典：[docs/SPEC.md](docs/SPEC.md)
