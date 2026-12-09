# tests 目录说明

保存独立合成验收与回归测试，不读取官方答案造标签。

**实际交付状态：数据契约、时空、本地指标和提交边界均有独立合成测试；正式任务语义效果与官方隐藏评测仍未覆盖。**

## 先读什么

- [根开发规范](../../AGENTS.md)；[统一进度与待办](../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-19, REQ-20。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：独立合成输入和待验证的源码。
- 输出：测试成功/失败及可定位的断言证据。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../src/b01/data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [src/b01/tools](../../src/b01/tools/docs/README.md) | 承担可追溯的确定性时间与几何计算，保留未确定边界和冲突。 |
| [scripts](../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [outputs](../../outputs/docs/README.md) | 保存检查报告、图表、向量及实际运行证据。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [test_data_contract.py](../test_data_contract.py) | 已实现：精度、版本/来源、别名、缺失/重复/冲突、非法输入和输出保护等数据契约测试。 |
| [test_geometry.py](../test_geometry.py) | 已实现：精确时间窗、UTC、小数精度、简单多边形、边界及冲突观测事实测试。 |
| [test_metrics.py](../test_metrics.py) | 已实现：可手算 Accuracy/Recall/nDCG、非法输入及口径元数据测试。 |
| [test_submission.py](../test_submission.py) | 已实现：三类结果结构、完整覆盖、原子写入、身份 manifest 与失败不落盘测试。 |
| [test_retrieval.py](../test_retrieval.py) | 已实现：索引身份、余弦 Top-K、并列顺序、候选约束、非法向量及官方数组投影测试。 |
| [test_embedding_cache.py](../test_embedding_cache.py) | 已实现：向量缓存中断恢复、批次原子性、版本隔离和同键竞写测试。 |
| [test_task2.py](../test_task2.py) | 已实现：合成发布包的任务二 CLI、逐题 Top-K、向量覆盖、区域模式和数据隔离。 |
| [test_p1_facts.py](../test_p1_facts.py) | 独立合成的插值、断言、持续约束及事件正反例，覆盖缺测、边界和各运动阶段。 |
| [test_p2_timeline.py](../test_p2_timeline.py) | 阶段窗、锚点、顺序、原因码、直线与往返证据、候选边界和缺口的正反例。 |
| [test_p3_task1.py](../test_p3_task1.py) | 本地聊天协议、状态与超时、严格 JSON、并发上限、摘要顺序隔离和失败后断点续跑。 |
| [test_p5_pipeline.py](../test_p5_pipeline.py) | 约束放宽顺序和时窗优先、候选编号校验、重排重试及兜底、任务一保留首份结果。 |
| [test_p23_gateway.py](../test_p23_gateway.py) | 模拟忽略禁用思考的网关，核验解析、严格重试和共享告警。用慢响应测试截止时间和 300 行完整降级。 |
| [test_p7_retrieval.py](../test_p7_retrieval.py) | 连续段、采样缺口、候选重排，以及 P11 低速巡航、长高度波动、跑道起点和原文锚点正反例。 |
| [test_p12_near_miss.py](../test_p12_near_miss.py) | 同一事件链的穷举对照、跨界夹逼、丢失区间和三组单因素放宽范围。 |
| [test_p13_regions.py](../test_p13_regions.py) | 无区内样本的穿越、极短停留、单采样缺口、起点已在区域和三种边界策略。 |
| [test_p14_detection.py](../test_p14_detection.py) | 密集采样的稳高稳速、显式缺测和持续转弯前的巡航边界。 |
| [test_p15_time_windows.py](../test_p15_time_windows.py) | 明确时分在不同策略下保持 UTC、自然时段的换日与起飞锚点、查询图其余部分保持一致。 |
| [test_p16_strictfirst.py](../test_p16_strictfirst.py) | 第十名与逐题 top_k 的区别、严格候选补位与零命中分母。 |
| [test_p17_raw_probe.py](../test_p17_raw_probe.py) | 模型负判可接受，实际秒窗与缺测不被自动修饰。 |
| [test_p18_semantics.py](../test_p18_semantics.py) | 累计去重与切断、首个后序事件、包含转换的原重叠下限。 |
| [test_p31_task1_verify.py](../test_p31_task1_verify.py) | 同一断言图的混合事件区间与观测区间，覆盖结果等价性、零分破并列与拒判。 |
| [test_p31_infer_v3.py](../test_p31_infer_v3.py) | 区分新旧检查点形状，验证 v3 时间解码、缺测、原始弧段重拟合和未定位状态。 |
| `fixtures` | 预留静态合成样本；现有测试主要在临时目录自建数据。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

[Round 019](../../docs/p31_progress/round_019_20261209.md) 扩充 P31 回归，覆盖自适应窗口、缺口内断言、规范名、归并、空地未知和分阶段计数。

[Round 020](../../docs/p31_progress/round_020_20261209.md) 扩充 P31 回归，覆盖最大事件归并、旧窗模式和顺序链重叠分配。

[Round 021](../../docs/p31_progress/round_021_20261209.md) 扩充 P31 回归，覆盖稀疏回退、高度轴限定以及跑道形诊断。

[Round 022](../../docs/p31_progress/round_022_20261209.md) 扩充 P31 回归，覆盖严格回退、阶段补洞、代表限额和逐窗分数回放。

[Round 023](../../docs/p31_progress/round_023_20261209.md) 验证题量参数、P9 名单排序、区域观测与模型事件分流，以及原 C2 留档的 20 题证据逐项一致性。

## 现有代码入口索引

以下是源码导航，名称存在不表示已经接入正式任务管线。

| 位置 / 名称 | 作用 |
| --- | --- |
| [test_data_contract.py](../test_data_contract.py) / `DataContractTests` | Exercise precision, provenance, malformed inputs and release isolation. |
| [test_geometry.py](../test_geometry.py) / `polygon` | Create independent synthetic geometry, never an official question. |
| [test_geometry.py](../test_geometry.py) / `point` | Create observed samples with explicit source rows and missing values. |
| [test_geometry.py](../test_geometry.py) / `trajectory` | Create an isolated synthetic track with a UTC start. |
| [test_geometry.py](../test_geometry.py) / `TemporalTests` | Check precision and explicit time semantics independent of local timezone. |
| [test_geometry.py](../test_geometry.py) / `GeometryTests` | Use analytical polygons, edge cases and metamorphic invariants. |
| [test_metrics.py](../test_metrics.py) / `MetricTests` | Verify local metric definitions with independent synthetic labels and explicit ambiguity policies. |
| [test_submission.py](../test_submission.py) / `SubmissionTests` | Verify official field shapes and atomic local artifacts without creating competition answers. |
| [test_retrieval.py](../test_retrieval.py) / `RetrievalTests` | Verify deterministic cosine ranking and traceability with fictional vectors and IDs. |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
