# src/b01/retrieval 目录说明

提供任务二最小可追溯余弦索引与确定性排序核心。

**实际交付状态：内存余弦索引、确定性 Top-K、官方结果转换及可恢复向量缓存已通过合成测试。真实模型批量编码、全量性能和语义效果待验证。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-37, REQ-38。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：有版本的航迹表示、查询表示和必要精确事实。
- 输出：候选航迹及相关性顺序。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [src/b01/representations](../../representations/docs/README.md) | 探索将航迹事实转换为模型可用表示，保持原始数值权威性。 |
| [src/b01/models](../../models/docs/README.md) | 规划模型协议、构建与中枢客户端；权重资产在根 models 或服务器 data 目录。 |
| [src/b01/tasks](../../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/evaluation](../../evaluation/docs/README.md) | 规划严格按官方口径计算指标的评估边界。 |
| [src/b01/submission](../../submission/docs/README.md) | 规划任务结果校验和正式 JSONL 提交生成。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [index.py](../index.py) | 已实现：绑定 stage/数据/模型/表示身份的内存余弦索引，验证维度、有限值、非零向量和唯一 ID。 |
| [ranking.py](../ranking.py) | 已实现：查询身份、候选集合、确定性 Top-K、内部得分证据及任务二官方数组转换。 |
| [embedding_cache.py](../embedding_cache.py) | 已实现：按输入和模型身份复用向量、分批调用编码器、保存已完成批次。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

从工程根目录执行 `python -m unittest tests.test_embedding_cache tests.test_retrieval tests.test_task2 -v`。缓存调用方提供原始包外的独立路径、索引身份和稳定的编码配置 SHA-256。配置应包含影响向量的预处理、提示词、精度和编码参数。调用 `open_embedding_cache` 后，可分别以 `track`、`query` 类型输入精确编码载荷的字节和批量编码函数。返回向量映射可写入现有任务二向量包的 `tracks` 和 `queries` 字段。

当前测试只证明索引/排序契约，不证明 Qwen 航迹—文本语义有效。候选集合只能来自可追溯的精确事实或上游召回，不允许在本模块加入关键词、固定阈值或答案映射。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
